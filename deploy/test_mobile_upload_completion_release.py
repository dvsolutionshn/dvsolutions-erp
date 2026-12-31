"""Pure synthetic checks for the narrow APP upload completion publication."""
from contextlib import ExitStack, nullcontext
import hashlib
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch

from deploy import deploy_mobile_surgery_uploads_release as common
from deploy import deploy_mobile_upload_completion_release as profile_release
from deploy import mobile_upload_completion_nginx as nginx
from deploy import mobile_upload_completion_overlay as overlay
from deploy import mobile_surgery_uploads_nginx as previous_nginx
from deploy.test_mobile_surgery_uploads_release import COMMIT, NGINX, snapshot, write


VIEW_BEFORE = '''PRIVATE_GRID_DOCTOR_NAME = "newer-active-release"
def pc_view(request):
    return "UNCHANGED_PC"

def subir_documento_clinico_paciente(request, empresa_slug, paciente_id):
    empresa = authorized_company(request, empresa_slug)
    return "ORIGINAL_DOCUMENT"

def subir_examen_paciente(request, empresa_slug, paciente_id):
    empresa = authorized_company(request, empresa_slug)
    return "ORIGINAL_EXAM"

def subir_consentimiento_paciente(request, empresa_slug, paciente_id):
    empresa = authorized_company(request, empresa_slug)
    return "ORIGINAL_CONSENT"

def fiscal_view(request):
    return "UNCHANGED_FISCAL"
'''
VIEW_AFTER = VIEW_BEFORE
for _kind in ("DOCUMENT", "EXAM", "CONSENT"):
    VIEW_AFTER = VIEW_AFTER.replace(
        '    return "ORIGINAL_' + _kind + '"\n',
        '    from . import mobile_annex_uploads\n'
        '    if is_authorized_app(request, empresa):\n'
        '        return mobile_annex_uploads.synthetic_handler(request)\n'
        '    return ("ORIGINAL_' + _kind + '")\n',
    )


class CompletionNginxTests(unittest.TestCase):
    def setUp(self):
        self.before = previous_nginx.patch_nginx(NGINX)

    def test_upgrade_changes_only_old_markers_and_single_scoped_limit(self):
        expected = self.before.replace(previous_nginx.BEGIN, nginx.BEGIN).replace(previous_nginx.END, nginx.END)
        expected = expected.replace("client_max_body_size 201M;", "client_max_body_size 501M;")
        result = nginx.patch_nginx(self.before)
        self.assertEqual(result, expected)
        self.assertEqual(result.count("client_max_body_size 501M;"), 1)
        self.assertEqual(result.count("client_max_body_size 25M;"), 1)
        self.assertEqual(nginx.MAX_FILES_BYTES, 524288000)
        self.assertEqual(nginx.BODY_LIMIT, "501M")

    def test_upgrade_is_idempotent(self):
        result = nginx.patch_nginx(self.before)
        self.assertEqual(nginx.patch_nginx(result), result)

    def test_unmarked_proxy_is_not_silently_upgraded(self):
        with self.assertRaises(nginx.OverlayError):
            nginx.patch_nginx(NGINX)

    def test_missing_repeated_or_reordered_old_markers_fail_closed(self):
        for source in (self.before.replace(previous_nginx.BEGIN, ""), self.before.replace(previous_nginx.END, ""),
                       self.before + self.before,
                       self.before.replace(previous_nginx.BEGIN, "SYNTHETIC_BEGIN").replace(previous_nginx.END, previous_nginx.BEGIN).replace("SYNTHETIC_BEGIN", previous_nginx.END)):
            with self.subTest(source=source[:40]), self.assertRaises(nginx.OverlayError):
                nginx.patch_nginx(source)

    def test_changed_old_app_limit_pc_limit_or_proxy_is_rejected(self):
        for source in (self.before.replace("201M;", "202M;"), self.before.replace("25M;", "30M;"),
                       self.before.replace("proxy_pass http://127.0.0.1:8001;", "proxy_pass http://127.0.0.1:8002;", 1),
                       self.before.replace("hospital_mia|medical_spa", "hospital_mia|outside_scope")):
            with self.subTest(source=source[:40]), self.assertRaises(nginx.OverlayError):
                nginx.patch_nginx(source)

    def test_new_block_tampering_or_partial_markers_is_rejected(self):
        result = nginx.patch_nginx(self.before)
        for source in (result.replace("501M;", "502M;"), result.replace(nginx.BEGIN, ""), result.replace(nginx.END, ""),
                       result + result, result.replace("25M;", "30M;")):
            with self.subTest(source=source[:40]), self.assertRaises(nginx.OverlayError):
                nginx.patch_nginx(source)

    def test_mixed_old_and_new_marker_blocks_are_rejected(self):
        with self.assertRaises(nginx.OverlayError):
            nginx.patch_nginx(nginx.patch_nginx(self.before) + self.before)

    def test_live_verification_uses_only_thirteen_header_only_synthetic_probes(self):
        with patch.object(previous_nginx, "header_probe", side_effect=lambda route, size, status:
                          {"path": route, "declared_bytes": size, "status": status, "body_bytes_sent": 0}) as probe:
            results = nginx.verify_live_limits()
        self.assertEqual(probe.call_count, 13)
        self.assertEqual(sum(row["status"] == 100 for row in results), 4)
        self.assertEqual(sum(row["status"] == 413 for row in results), 9)
        self.assertTrue(all(row["body_bytes_sent"] == 0 for row in results))
        for slug in previous_nginx.SLUGS:
            self.assertIn({"path": f"/{slug}/dashboard/citas/app/", "declared_bytes": 524288000 + 65536,
                           "status": 100, "body_bytes_sent": 0}, results)
            self.assertIn({"path": f"/{slug}/dashboard/citas/app/", "declared_bytes": 501 * 1024 * 1024 + 1,
                           "status": 413, "body_bytes_sent": 0}, results)

    def test_transient_probe_failure_repeats_policy_not_a_form_or_file(self):
        clock, attempts = [0.0], [0]

        def probe(route, size, expected):
            attempts[0] += 1
            if attempts[0] == 1:
                raise nginx.OverlayError("Previous synthetic worker")
            return {"path": route, "declared_bytes": size, "status": expected, "body_bytes_sent": 0}

        with patch.object(previous_nginx, "header_probe", side_effect=probe), patch.object(
            nginx.time, "monotonic", side_effect=lambda: clock[0],
        ), patch.object(nginx.time, "sleep", side_effect=lambda delay: clock.__setitem__(0, clock[0] + delay)) as sleep:
            result = nginx.verify_live_limits()
        self.assertEqual(attempts[0], 14)
        self.assertEqual(len(result), 13)
        sleep.assert_called_once_with(.25)

    def test_permanent_probe_failure_has_bounded_retry_window(self):
        clock = [0.0]
        with patch.object(previous_nginx, "header_probe", side_effect=nginx.OverlayError("Synthetic wrong policy")) as probe, patch.object(
            nginx.time, "monotonic", side_effect=lambda: clock[0],
        ), patch.object(nginx.time, "sleep", side_effect=lambda delay: clock.__setitem__(0, clock[0] + delay)):
            with self.assertRaises(nginx.OverlayError):
                nginx.verify_live_limits()
        self.assertLessEqual(probe.call_count, 21)
        self.assertLessEqual(clock[0], 5)


class CompletionOverlayTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="mobile-completion-overlay-qa-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.active = self.root / "active"
        self.old = {
            overlay.VIEW_FILE: VIEW_BEFORE.encode(),
            overlay.SURGERY_HELPER: b"MAX_FILES_BYTES = 200 * 1024 * 1024\n",
            overlay.SURGERY_SCRIPT: b"/* synthetic original surgery */\n",
            overlay.SURGERY_TEMPLATE: b"{% load static %}<script src=\"{% static 'crm/mobile_surgery_uploads.js' %}\"></script>\n",
            overlay.ANNEX_SCRIPT: b"/* synthetic original annexes */\n",
            overlay.ANNEX_FORM: b"PRIVATE_FORM_BEFORE\n{{ form }}\nPRIVATE_FORM_AFTER\n",
            overlay.ANNEX_BASE: b"{% load static %}<script src=\"{% static 'clinica/mobile_annexes.js' %}\"></script>\n",
        }
        self.desired = {**self.old,
            overlay.VIEW_FILE: VIEW_AFTER.encode(),
            overlay.SURGERY_HELPER: b"MAX_FILES_BYTES = 500 * 1024 * 1024\n",
            overlay.SURGERY_SCRIPT: b"/* synthetic fixed surgery */\n",
            overlay.ANNEX_HELPER: b"MAX_FILES_BYTES = 2 * 1024 * 1024\n",
            overlay.ANNEX_SCRIPT: b"/* synthetic multiple annexes */\n",
            overlay.ANNEX_FORM: self.old[overlay.ANNEX_FORM] + b"APP_BATCH_HINT\n",
        }
        for name, value in self.old.items():
            write(self.active / name, value)
        write(self.active / "clinica/forms.py", b"SHARED_FORM_MUST_STAY = True\n")
        self.git = patch.object(overlay, "_git_file", side_effect=lambda _repo, commit, name:
                                (self.old if commit == overlay.BASE_COMMIT else self.desired)[name])
        self.git_mock = self.git.start()
        self.addCleanup(self.git.stop)

    def test_exact_eight_runtime_paths_exclude_pc_forms_models_fiscal_and_media(self):
        self.assertEqual(set(overlay.RUNTIME_FILES), {
            "crm/mobile_surgery_uploads.py", "crm/static/crm/mobile_surgery_uploads.js", "crm/templates/crm/mobile_surgery_uploads.html",
            "clinica/views.py", "clinica/mobile_annex_uploads.py", "clinica/static/clinica/mobile_annexes.js",
            "clinica/templates/clinica/mobile_annex_form.html", "clinica/templates/clinica/mobile_annex_base.html"})
        self.assertEqual(overlay.FUNCTIONS, {"subir_documento_clinico_paciente", "subir_examen_paciente", "subir_consentimiento_paciente"})

    def test_build_is_read_only_and_versions_both_static_references(self):
        before = snapshot(self.active)
        result = overlay.build_overlay(self.active, self.root, COMMIT)
        self.assertEqual(set(result), set(overlay.RUNTIME_FILES))
        self.assertEqual(snapshot(self.active), before)
        for name in (overlay.SURGERY_TEMPLATE, overlay.ANNEX_BASE):
            self.assertIn(overlay.static_prefix(COMMIT).encode(), result[name])

    def test_preserves_newer_private_grid_pc_fiscal_and_inside_callback_extras(self):
        current = VIEW_BEFORE.replace('    empresa = authorized_company(request, empresa_slug)\n',
                                     '    empresa = authorized_company(request, empresa_slug)\n    preserve_private_guard(request)\n')
        current += '\ndef private_callback(request):\n    return "CURRENT_ACTIVE_EXTRA"\n'
        write(self.active / overlay.VIEW_FILE, current.encode())
        result = overlay.build_overlay(self.active, self.root, COMMIT)[overlay.VIEW_FILE].decode()
        self.assertEqual(result.count("preserve_private_guard(request)"), 3)
        self.assertIn('PRIVATE_GRID_DOCTOR_NAME = "newer-active-release"', result)
        self.assertIn('return "UNCHANGED_PC"', result)
        self.assertIn('return "UNCHANGED_FISCAL"', result)
        self.assertIn('return "CURRENT_ACTIVE_EXTRA"', result)

    def test_apply_and_rebuild_are_idempotent_without_shared_form_change(self):
        result = overlay.build_overlay(self.active, self.root, COMMIT)
        overlay.apply_overlay(self.active, result)
        first = snapshot(self.active)
        overlay.apply_overlay(self.active, result)
        self.assertEqual(snapshot(self.active), first)
        self.assertEqual(overlay.build_overlay(self.active, self.root, COMMIT), result)
        self.assertEqual((self.active / "clinica/forms.py").read_bytes(), b"SHARED_FORM_MUST_STAY = True\n")

    def test_public_changes_outside_three_callbacks_are_rejected(self):
        for source in (VIEW_AFTER.replace('return "UNCHANGED_PC"', 'return "ALTERED_PC"'),
                       VIEW_AFTER.replace('return "UNCHANGED_FISCAL"', 'return "ALTERED_FISCAL"')):
            with self.subTest(source=source[:20]), self.assertRaises(overlay.OverlayError):
                overlay.patch_views(VIEW_BEFORE, VIEW_BEFORE, source)

    def test_missing_callback_ambiguous_anchor_or_partial_hook_fail_closed(self):
        for current in (VIEW_BEFORE.replace("def subir_examen_paciente", "def different_view"),
                        VIEW_BEFORE.replace('    return "ORIGINAL_EXAM"\n', '    return "ORIGINAL_EXAM"\n' * 2),
                        VIEW_BEFORE.replace('    return "ORIGINAL_EXAM"\n', '    from . import mobile_annex_uploads\n    return "ORIGINAL_EXAM"\n')):
            with self.subTest(current=current[:20]), self.assertRaises(overlay.OverlayError):
                overlay.patch_views(current, VIEW_BEFORE, VIEW_AFTER)

    def test_existing_different_new_helper_is_never_overwritten(self):
        write(self.active / overlay.ANNEX_HELPER, b"OPERATOR_HELPER = True\n")
        before = snapshot(self.active)
        with self.assertRaises(overlay.OverlayError):
            overlay.build_overlay(self.active, self.root, COMMIT)
        self.assertEqual(snapshot(self.active), before)

    def test_private_changes_to_whole_replaced_resources_fail_closed(self):
        for name in (overlay.SURGERY_HELPER, overlay.SURGERY_SCRIPT, overlay.ANNEX_SCRIPT, overlay.ANNEX_FORM):
            with self.subTest(name=name):
                original = (self.active / name).read_bytes()
                (self.active / name).write_bytes(original + b"PRIVATE_OPERATOR_CHANGE\n")
                before = snapshot(self.active)
                with self.assertRaises(overlay.OverlayError):
                    overlay.build_overlay(self.active, self.root, COMMIT)
                self.assertEqual(snapshot(self.active), before)
                (self.active / name).write_bytes(original)

    def test_versioning_preserves_other_template_bytes_and_accepts_old_surgery_prefix(self):
        surgery = self.old[overlay.SURGERY_TEMPLATE].decode().replace("'crm/mobile_surgery_uploads.js'",
                   "'crm/surgery-uploads/" + overlay.BASE_COMMIT + "/mobile_surgery_uploads.js'")
        write(self.active / overlay.SURGERY_TEMPLATE, ("PRIVATE_TEMPLATE_EXTRA\n" + surgery).encode())
        result = overlay.build_overlay(self.active, self.root, COMMIT)
        self.assertTrue(result[overlay.SURGERY_TEMPLATE].startswith(b"PRIVATE_TEMPLATE_EXTRA\n"))

    def test_unknown_or_duplicate_static_references_fail_closed(self):
        original = self.old[overlay.SURGERY_TEMPLATE].decode()
        for source in (original * 2, original.replace("crm/mobile_surgery_uploads.js", "crm/surgery-uploads/unknown/mobile_surgery_uploads.js")):
            with self.subTest(source=source[:20]), self.assertRaises(overlay.OverlayError):
                overlay.version_reference(source, "mobile_surgery_uploads.js", COMMIT)

    def test_desired_base_templates_cannot_carry_unrelated_edits(self):
        self.desired[overlay.ANNEX_BASE] += b"UNREVIEWED_TEMPLATE_CHANGE\n"
        with self.assertRaises(overlay.OverlayError):
            overlay.build_overlay(self.active, self.root, COMMIT)

    def test_invalid_commit_is_rejected_before_git(self):
        for commit in (None, "main", "A" * 40, "a" * 39, "../escape"):
            with self.subTest(commit=commit), self.assertRaises(overlay.OverlayError):
                overlay.build_overlay(self.active, self.root, commit)
        self.git_mock.assert_not_called()

    def test_invalid_python_empty_bytes_path_escape_or_missing_payload_rejected_before_write(self):
        files = overlay.build_overlay(self.active, self.root, COMMIT)
        before = snapshot(self.active)
        for payload in ({**files, "../escape.py": b"BAD = True\n"},
                        {name: value for name, value in files.items() if name != overlay.ANNEX_SCRIPT},
                        {**files, overlay.ANNEX_HELPER: b"invalid python !!!"},
                        {**files, overlay.ANNEX_SCRIPT: b""}):
            with self.subTest(payload=list(payload)), self.assertRaises(overlay.OverlayError):
                overlay.apply_overlay(self.active, payload)
            self.assertEqual(snapshot(self.active), before)


class ProfileRunnerTests(unittest.TestCase):
    def test_actual_profile_has_exact_scope_and_fixed_limits(self):
        self.assertEqual(set(profile_release.RUNTIME_FILES), set(overlay.RUNTIME_FILES))
        self.assertEqual(profile_release.STATIC_FILES, overlay.STATIC_FILES)
        self.assertEqual(profile_release.MAX_FILES_BYTES, 524288000)
        self.assertEqual(profile_release.BODY_LIMIT, "501M")
        self.assertEqual(profile_release.TAG, "mobile-upload-completion")

    def test_actual_profile_delegates_only_to_common_runner_with_its_own_profile(self):
        with patch.object(common, "deploy", return_value="SYNTHETIC_RESULT") as deploy:
            self.assertEqual(profile_release.deploy(COMMIT, dry_run=True), "SYNTHETIC_RESULT")
        deploy.assert_called_once_with(COMMIT, dry_run=True, profile=profile_release)

    def test_actual_profile_static_helpers_supply_both_assets_and_same_commit_prefix(self):
        active, files = Path("synthetic-active"), {name: b"synthetic" for name in overlay.RUNTIME_FILES}
        with patch.object(common, "_static_directory", return_value="SYNTHETIC_DIRECTORY") as directory, patch.object(
            common, "_publish_script", return_value="SYNTHETIC_ASSETS",
        ) as publish:
            self.assertEqual(profile_release.static_directory(active, COMMIT), "SYNTHETIC_DIRECTORY")
            self.assertEqual(profile_release.publish_static(active, COMMIT, files), "SYNTHETIC_ASSETS")
        directory.assert_called_once_with(active, COMMIT, prefix=overlay.static_prefix(COMMIT))
        publish.assert_called_once_with(active, COMMIT, files, static_files=overlay.STATIC_FILES, prefix=overlay.static_prefix(COMMIT))

    def test_runtime_check_is_metadata_only_compilable_and_retains_previous_source_checks(self):
        candidate = Path("synthetic-candidate")
        with patch.object(common, "previous_source_check") as previous, patch.object(
            common, "run", return_value="MOBILE_UPLOAD_COMPLETION_RUNTIME_OK",
        ) as run:
            profile_release.source_check(candidate, "synthetic-user", "synthetic-group", COMMIT)
        previous.assert_called_once_with(candidate, "synthetic-user", "synthetic-group")
        self.assertEqual(run.call_count, 1)
        command = run.call_args.args[1]
        self.assertEqual(command[0], "systemd-run")
        self.assertEqual(command[-2], "-c")
        code = command[-1]
        compile(code, "synthetic-source-check", "exec")
        self.assertIn("connection.execute_wrapper(guard)", code)
        self.assertIn("surgery.MAX_FILES_BYTES==500*1024*1024", code)
        self.assertIn("annex.MAX_FILES_BYTES==2*1024*1024", code)
        self.assertIn(overlay.static_prefix(COMMIT), code)
        self.assertNotIn("field.clean([file])==200", code)
        self.assertNotIn("requests.", code)
        self.assertNotIn("objects.create(", code)

    def test_runtime_check_requires_success_marker(self):
        with patch.object(common, "previous_source_check"), patch.object(common, "run", return_value="SYNTHETIC_NO_MARKER"):
            with self.assertRaises(common.DeploymentError):
                profile_release.source_check(Path("synthetic-candidate"), "user", "group", COMMIT)

    def test_profile_dry_run_is_read_only_and_uses_only_selected_policy(self):
        with tempfile.TemporaryDirectory(prefix="mobile-completion-profile-qa-") as temporary:
            root = Path(temporary).resolve()
            roots = {name: root / name.lower() for name in ("RELEASES", "BACKUPS", "LIVE")}
            for directory in roots.values():
                directory.mkdir()
            active = roots["RELEASES"] / "active"
            active.mkdir()
            site, environment = root / "nginx.conf", root / "synthetic.conf"
            site.write_text(previous_nginx.patch_nginx(NGINX), encoding="utf-8")
            environment.write_text("SYNTHETIC=true\n", encoding="utf-8")
            enabled = Mock()
            enabled.is_symlink.return_value = True
            enabled.resolve.return_value = site
            files = {"synthetic/runtime-" + str(index) + ".js": b"synthetic" for index in range(8)}
            profile = SimpleNamespace(
                RUNTIME_FILES=tuple(files), MAX_FILES_BYTES=500 * 1024 * 1024,
                BODY_LIMIT="501M", TAG="mobile-upload-completion",
                build_overlay=Mock(return_value=files), apply_overlay=Mock(), source_check=Mock(),
                patch_nginx=Mock(side_effect=lambda value: value.replace("201M;", "501M;")),
                verify_live_limits=Mock(), static_directory=Mock(), publish_static=Mock(),
            )
            properties = {"WorkingDirectory": str(active), "MainPID": "12345"}
            before = snapshot(root)
            output = io.StringIO()
            with ExitStack() as stack:
                for name, value in {**roots, "NGINX_SITE": site, "NGINX_ENABLED": enabled, "ENV_FILE": environment}.items():
                    stack.enter_context(patch.object(common, name, value))
                stack.enter_context(patch.object(common.os, "geteuid", return_value=0, create=True))
                stack.enter_context(patch.object(common, "deployment_lock", return_value=nullcontext()))
                stack.enter_context(patch.object(common, "property_value", side_effect=lambda name: properties[name]))
                stack.enter_context(patch.object(common, "inside", side_effect=lambda path, _parent: path))
                stack.enter_context(patch.object(common, "process_cwd", return_value=active))
                stack.enter_context(patch.object(common, "state", return_value="active"))
                stack.enter_context(patch.object(common, "healthy", return_value=True))
                run = stack.enter_context(patch.object(common, "run"))
                stack.enter_context(patch.object(common, "code_snapshot", return_value={}))
                mutations = [stack.enter_context(patch.object(common, name)) for name in
                             ("copy_release", "apply_overlay", "source_check", "_publish_script", "activate_pwa", "_atomic_config")]
                forbidden_defaults = [stack.enter_context(patch.object(common, name, side_effect=AssertionError("Legacy policy selected")))
                                      for name in ("build_overlay", "patch_nginx", "verify_live_limits", "_static_directory")]
                stack.enter_context(patch("sys.stdout", output))
                common.deploy(COMMIT, dry_run=True, profile=profile)
            result = json.loads(output.getvalue())
            self.assertEqual(result["max_files_bytes"], 524288000)
            self.assertEqual(result["nginx_multipart_envelope"], "501M")
            self.assertEqual(result["changed_files"], sorted(files))
            self.assertIs(result["activated"], False)
            self.assertEqual(snapshot(root), before)
            profile.build_overlay.assert_called_once_with(active, roots["LIVE"], COMMIT)
            profile.static_directory.assert_called_once_with(active, COMMIT)
            profile.patch_nginx.assert_called_once()
            for mutation in mutations + forbidden_defaults + [profile.apply_overlay, profile.source_check, profile.publish_static, profile.verify_live_limits]:
                mutation.assert_not_called()
            self.assertEqual(run.call_count, 1)
            self.assertEqual(run.call_args.args[1], ["nginx", "-t"])


class ImmutableAssetTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="mobile-completion-assets-qa-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.shared = self.root / "staticfiles"
        self.shared.mkdir()
        self.destination = self.shared / "clinica" / "mobile-uploads" / COMMIT
        self.prefix = "clinica/mobile-uploads/" + COMMIT + "/"
        self.assets = {"crm/static/crm/mobile_surgery_uploads.js": "mobile_surgery_uploads.js",
                       "clinica/static/clinica/mobile_annexes.js": "mobile_annexes.js"}
        self.files = {name: ("/* synthetic " + target + " */\n").encode() for name, target in self.assets.items()}

    def static_directory(self, prefix):
        active, link = MagicMock(), Mock()
        active.__truediv__.return_value = link
        link.is_symlink.return_value = True
        link.resolve.return_value = self.shared
        with patch.object(common, "LIVE", self.root):
            return common._static_directory(active, COMMIT, prefix=prefix)

    def test_static_directory_accepts_only_two_reviewed_commit_prefix_families(self):
        for family in ("crm/surgery-uploads/", "clinica/mobile-uploads/"):
            with self.subTest(family=family):
                self.assertEqual(self.static_directory(family + COMMIT + "/"), self.shared / family / COMMIT)

    def test_static_directory_rejects_path_traversal_other_families_and_other_commit(self):
        for prefix in ("../escape/" + COMMIT + "/", "clinica/other-uploads/" + COMMIT + "/",
                       "clinica/mobile-uploads/" + "a" * 40 + "/", "clinica/mobile-uploads/" + COMMIT + "/nested/"):
            with self.subTest(prefix=prefix), self.assertRaises(common.DeploymentError):
                self.static_directory(prefix)
        self.assertEqual(list(self.shared.iterdir()), [])

    def test_static_directory_rejects_a_symlinked_output_parent(self):
        with patch.object(Path, "is_symlink", autospec=True, side_effect=lambda path: path == self.shared / "clinica"):
            with self.assertRaises(common.DeploymentError):
                self.static_directory(self.prefix)

    def publish(self, *, files=None, assets=None, response_change=None):
        files, assets = files or self.files, assets or self.assets
        expected = {name: files[source] for source, name in assets.items()}
        opener = Mock()

        def open_synthetic(url, timeout):
            self.assertEqual(timeout, 10)
            self.assertTrue(url.startswith("https://dvsolutionshn.com/static/" + self.prefix))
            name = url.rsplit("/", 1)[-1]
            response = Mock()
            response.__enter__ = Mock(return_value=response)
            response.__exit__ = Mock(return_value=False)
            response.status = 200
            response.headers.get_content_type.return_value = "application/javascript"
            response.read.return_value = expected[name]
            if response_change:
                response_change(response)
            return response

        opener.open.side_effect = open_synthetic
        with patch.object(common, "_static_directory", return_value=self.destination), patch.object(common, "build_opener", return_value=opener):
            return common._publish_script(self.root, COMMIT, files, static_files=assets, prefix=self.prefix), opener

    def test_two_assets_publish_in_one_immutable_prefix_and_verify_exact_bytes(self):
        result, opener = self.publish()
        self.assertEqual(set(path.name for path in self.destination.iterdir()), set(self.assets.values()))
        self.assertEqual(result, {"prefix": self.prefix, "files": {
            name: hashlib.sha256(self.files[source]).hexdigest() for source, name in self.assets.items()}})
        self.assertEqual(opener.open.call_count, 2)

    def test_identical_assets_are_idempotent(self):
        first, _ = self.publish()
        before = snapshot(self.root)
        second, _ = self.publish()
        self.assertEqual(first, second)
        self.assertEqual(snapshot(self.root), before)

    def test_changed_existing_asset_is_never_overwritten(self):
        self.publish()
        first = self.destination / "mobile_annexes.js"
        first.write_bytes(b"OPERATOR_CHANGE\n")
        before = snapshot(self.root)
        with self.assertRaises(common.DeploymentError):
            self.publish()
        self.assertEqual(snapshot(self.root), before)

    def test_unexpected_extra_asset_is_never_removed(self):
        self.publish()
        (self.destination / "operator.js").write_bytes(b"PRIVATE_EXTRA\n")
        before = snapshot(self.root)
        with self.assertRaises(common.DeploymentError):
            self.publish()
        self.assertEqual(snapshot(self.root), before)

    def test_duplicate_output_filenames_fail_before_any_write(self):
        before = snapshot(self.root)
        with self.assertRaises(common.DeploymentError):
            self.publish(assets={source: "duplicate.js" for source in self.assets})
        self.assertEqual(snapshot(self.root), before)

    def test_unsafe_asset_filenames_fail_before_any_write(self):
        for name in ("../escape.js", "nested/file.js", "nested\\file.js", ".", "..", ""):
            with self.subTest(name=name):
                before = snapshot(self.root)
                with self.assertRaises(common.DeploymentError):
                    self.publish(assets={next(iter(self.assets)): name})
                self.assertEqual(snapshot(self.root), before)

    def test_http_verification_rejects_different_bytes_status_or_mime(self):
        for mutate in (lambda response: setattr(response, "status", 404),
                       lambda response: setattr(response.read, "return_value", b"CHANGED"),
                       lambda response: setattr(response.headers.get_content_type, "return_value", "text/html")):
            with self.subTest(mutate=mutate), self.assertRaises(common.DeploymentError):
                self.publish(response_change=mutate)


if __name__ == "__main__":
    unittest.main()
