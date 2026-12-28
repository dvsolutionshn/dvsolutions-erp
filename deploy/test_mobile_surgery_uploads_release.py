"""Pure local checks: scoped surgery upload overlay and Nginx policy patch."""
from pathlib import Path
from contextlib import ExitStack, nullcontext
import io
import re
import tempfile
import unittest
from unittest.mock import Mock, patch

from deploy import mobile_surgery_uploads_nginx as nginx
from deploy import mobile_surgery_uploads_overlay as overlay
from deploy import deploy_mobile_surgery_uploads_release as release


COMMIT = "e" * 40
SLUGS = ("hospital_mia", "medical_spa", "luque_aestetic", "serviciosmedicos")
NGINX = '''server {
    listen 80;
    server_name dvsolutionshn.com www.dvsolutionshn.com;
    return 301 https://$host$request_uri;
}

server {
    listen 443 ssl;
    server_name dvsolutionshn.com www.dvsolutionshn.com;
    client_max_body_size 25M;
    ssl_certificate /synthetic/tls/fullchain.pem;
    ssl_certificate_key /synthetic/tls/privkey.pem;

    location /static/ {
        alias /synthetic/staticfiles/;
    }

    location / {
        # Keep original proxy settings and literal quoted braces { untouched }.
        add_header X-Synthetic "literal {not a location}";
        proxy_pass http://127.0.0.1:8001;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_request_buffering on;
        proxy_read_timeout 180;
        proxy_connect_timeout 180;
        proxy_send_timeout 180;
    }
}
'''
OLD_VIEW = '''PRIVATE_STATE = "keep"
def web_calendar(request):
    return "ORIGINAL_WEB"

def agenda_mobile(request, empresa_slug):
    empresa = guarded_company(request, empresa_slug)
    empresa_agenda = guarded_agenda(request, empresa)
    form, objeto = _formulario_agenda(request, empresa, empresa_agenda)
    from .mobile_professional_names import respetar_nombre_profesional_app
    respetar_nombre_profesional_app(form, empresa)
    return form, objeto

def fiscal_logic():
    return "UNCHANGED_FISCAL"
'''
NEW_VIEW = OLD_VIEW.replace(
    "    respetar_nombre_profesional_app(form, empresa)\n",
    "    respetar_nombre_profesional_app(form, empresa)\n"
    "    from .mobile_surgery_uploads import configurar_subida_cirugia_app\n"
    "    configurar_subida_cirugia_app(form, empresa)\n",
)
OLD_TEMPLATE = 'PRIVATE_TEMPLATE_BEFORE\n{% include "clinica/includes/patient_document_script.html" %}\nPRIVATE_TEMPLATE_AFTER\n'
NEW_TEMPLATE = OLD_TEMPLATE.replace(
    '{% include "clinica/includes/patient_document_script.html" %}\n',
    '{% include "clinica/includes/patient_document_script.html" %}\n'
    '{% if form.surgery_upload_max_bytes %}{% include "crm/mobile_surgery_uploads.html" %}{% endif %}\n',
)
PARTIAL = b"{% load static %}<script src=\"{% static 'crm/mobile_surgery_uploads.js' %}\" defer></script>\n"


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(value)


def snapshot(root):
    return {path.relative_to(root).as_posix(): path.read_bytes()
            for path in root.rglob("*") if path.is_file()}


class SurgeryNginxPatchTests(unittest.TestCase):
    def test_adds_only_scoped_201m_body_margin_and_keeps_original_bytes(self):
        result = nginx.patch_nginx(NGINX)
        self.assertEqual(nginx.MAX_FILES_BYTES, 200 * 1024 * 1024)
        self.assertEqual(nginx.BODY_LIMIT, "201M")
        self.assertEqual(result.count("client_max_body_size 201M;"), 1)
        self.assertEqual(result.count("client_max_body_size 25M;"), 1)
        start = result.index(nginx.BEGIN)
        end = result.index(nginx.END) + len(nginx.END)
        self.assertEqual(result[:start] + result[end:], NGINX)
        old_default = next(node for node in nginx._blocks(NGINX) if node["header"] == "location /")
        body = NGINX[old_default["open"] + 1:old_default["end"] - 1]
        self.assertEqual(result.count(body), 2)

    def test_location_regex_matches_only_four_exact_app_uris(self):
        regex = re.compile(nginx.LOCATION.removeprefix("location ~ "))
        for slug in SLUGS:
            self.assertIsNotNone(regex.fullmatch(f"/{slug}/dashboard/citas/app/"))
            for path in (f"/{slug}/dashboard/citas/", f"/{slug}/dashboard/citas/app/extra",
                         f"/{slug}/dashboard/facturacion/", f"/{slug}/dashboard/citas/app"):
                self.assertIsNone(regex.fullmatch(path))
        self.assertIsNone(regex.fullmatch("/outside_upload_scope/dashboard/citas/app/"))

    def test_patch_is_idempotent_and_rejects_modified_or_partial_marker_blocks(self):
        once = nginx.patch_nginx(NGINX)
        self.assertEqual(nginx.patch_nginx(once), once)
        for source in (once.replace("client_max_body_size 201M;", "client_max_body_size 250M;"),
                       once.replace(nginx.END, ""), once.replace(nginx.BEGIN, ""), once + once):
            with self.assertRaises(nginx.OverlayError):
                nginx.patch_nginx(source)

    def test_quoted_and_comment_braces_do_not_create_fake_blocks(self):
        quoted = NGINX.replace('"literal {not a location}"', '"literal \\\" {still-not-a-block} \\\""')
        result = nginx.patch_nginx(quoted)
        self.assertIn('"literal \\\" {still-not-a-block} \\\""', result)
        self.assertEqual(len([node for node in nginx._blocks(result) if node["header"].startswith("location ~ ")]), 1)

    def test_malformed_ambiguous_non_https_or_changed_original_limit_is_rejected(self):
        for source in (NGINX[:-2], NGINX + NGINX, NGINX.replace("listen 443 ssl;", "listen 8443 ssl;"),
                       NGINX.replace("client_max_body_size 25M;", "client_max_body_size 30M;"),
                       NGINX.replace("location / {", "location /wrong/ {"),
                       NGINX.replace("proxy_pass http://127.0.0.1:8001;", "proxy_pass http://127.0.0.1:8002;")):
            with self.subTest(source=source[:30]), self.assertRaises(nginx.OverlayError):
                nginx.patch_nginx(source)

    def test_apex_domain_must_be_present_as_an_exact_server_name_token(self):
        for names in ("other.dvsolutionshn.com", "www.dvsolutionshn.com", "evil-dvsolutionshn.com", "unrelated.example"):
            source = NGINX.replace("server_name dvsolutionshn.com www.dvsolutionshn.com;", "server_name " + names + ";")
            with self.subTest(names=names), self.assertRaises(nginx.OverlayError):
                nginx.patch_nginx(source)

    def test_existing_special_app_location_or_unreviewed_proxy_directives_are_rejected(self):
        for source in (NGINX.replace("    location / {", "    location ~ ^/hospital_mia/dashboard/citas/app/$ {}\n    location / {"),
                       NGINX.replace("        proxy_read_timeout 180;", "        include /synthetic/custom-policy;"),
                       NGINX.replace("        proxy_read_timeout 180;", "        rewrite ^ /changed break;")):
            with self.assertRaises(nginx.OverlayError):
                nginx.patch_nginx(source)

    def test_original_25m_must_belong_to_selected_https_server_not_another_block(self):
        source = NGINX.replace("    client_max_body_size 25M;\n", "")
        source = source.replace("    listen 80;", "    listen 80;\n    client_max_body_size 25M;")
        with self.assertRaises(nginx.OverlayError):
            nginx.patch_nginx(source)

    def test_new_app_location_buffers_requests_even_when_default_inherits_buffering(self):
        source = NGINX.replace("        proxy_request_buffering on;\n", "")
        result = nginx.patch_nginx(source)
        self.assertEqual(result.count("proxy_request_buffering on;"), 1)
        default = next(node for node in nginx._blocks(result) if node["header"] == "location /")
        self.assertNotIn("proxy_request_buffering", result[default["open"]:default["end"]])
        with self.assertRaises(nginx.OverlayError):
            nginx.patch_nginx(NGINX.replace("proxy_request_buffering on;", "proxy_request_buffering off;"))

    def test_live_limit_verification_uses_only_thirteen_fixed_header_only_probes(self):
        with patch.object(nginx, "header_probe", side_effect=lambda path, length, status:
                          {"path": path, "declared_bytes": length, "status": status, "body_bytes_sent": 0}) as probe:
            results = nginx.verify_live_limits()
        self.assertEqual(len(results), 13)
        self.assertEqual(probe.call_count, 13)
        self.assertTrue(all(row["body_bytes_sent"] == 0 for row in results))
        self.assertEqual(sum(row["status"] == 100 for row in results), 4)
        self.assertEqual(sum(row["status"] == 413 for row in results), 9)

    def test_live_verification_retries_transient_worker_error_then_checks_whole_policy(self):
        clock = [100.0]
        attempts = [0]

        def probe(path, length, expected):
            attempts[0] += 1
            if attempts[0] == 1:
                raise nginx.OverlayError("Previous worker retained the old body limit")
            return {"path": path, "declared_bytes": length, "status": expected, "body_bytes_sent": 0}

        def advance(seconds):
            self.assertGreater(seconds, 0)
            self.assertLessEqual(seconds, .25)
            clock[0] += seconds

        with patch.object(nginx, "header_probe", side_effect=probe) as mocked, patch.object(
            nginx.time, "monotonic", side_effect=lambda: clock[0],
        ), patch.object(nginx.time, "sleep", side_effect=advance) as sleep:
            results = nginx.verify_live_limits()
        self.assertEqual(mocked.call_count, 14)
        self.assertEqual(sleep.call_count, 1)
        self.assertEqual(len(results), 13)
        self.assertEqual(len({(row["path"], row["declared_bytes"]) for row in results}), 13)
        self.assertEqual(sum(row["status"] == 100 for row in results), 4)
        self.assertEqual(sum(row["status"] == 413 for row in results), 9)
        self.assertTrue(all(row["body_bytes_sent"] == 0 for row in results))

    def test_live_verification_permanent_error_stops_with_bounded_retry_window(self):
        clock = [0.0]

        def advance(seconds):
            self.assertGreater(seconds, 0)
            self.assertLessEqual(seconds, .25)
            clock[0] += seconds

        with patch.object(nginx, "header_probe", side_effect=nginx.OverlayError("Unchanged wrong limit")) as probe, patch.object(
            nginx.time, "monotonic", side_effect=lambda: clock[0],
        ), patch.object(nginx.time, "sleep", side_effect=advance) as sleep:
            with self.assertRaises(nginx.OverlayError):
                nginx.verify_live_limits()
        self.assertGreaterEqual(probe.call_count, 1)
        self.assertLessEqual(probe.call_count, 21)
        self.assertLessEqual(sleep.call_count, 20)
        self.assertLessEqual(clock[0], 5.0)

    def test_header_probe_sends_no_body_credentials_or_patient_identifiers(self):
        stream, connection, context = Mock(), Mock(), Mock()
        stream.__enter__ = Mock(return_value=stream)
        stream.__exit__ = Mock(return_value=False)
        connection.__enter__ = Mock(return_value=connection)
        connection.__exit__ = Mock(return_value=False)
        context.wrap_socket.return_value = stream
        stream.recv.return_value = b"HTTP/1.1 100 Continue\r\n\r\n"
        with patch.object(nginx.ssl, "create_default_context", return_value=context), patch.object(
            nginx.socket, "create_connection", return_value=connection,
        ):
            result = nginx.header_probe("/hospital_mia/dashboard/citas/app/", nginx.MAX_FILES_BYTES + 65536, 100)
        request = stream.sendall.call_args.args[0]
        self.assertEqual(stream.sendall.call_count, 1)
        self.assertTrue(request.endswith(b"\r\n\r\n"))
        self.assertEqual(request.partition(b"\r\n\r\n")[2], b"")
        self.assertNotIn(b"Cookie:", request)
        self.assertNotIn(b"Authorization:", request)
        self.assertIn(b"Expect: 100-continue", request)
        self.assertEqual(result["body_bytes_sent"], 0)

    def test_probe_rejects_unknown_routes_before_opening_a_connection(self):
        with patch.object(nginx.socket, "create_connection", side_effect=AssertionError("No network for invalid probe")) as connect:
            for path in ("/", "/hospital_mia/pacientes/123/", "/outside/dashboard/facturacion/"):
                with self.assertRaises(nginx.OverlayError):
                    nginx.header_probe(path, 100, 100)
        connect.assert_not_called()


class SurgeryUploadOverlayTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="surgery-upload-overlay-qa-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.active = self.root / "active"
        self.base = {overlay.VIEW_FILE: OLD_VIEW.encode(), overlay.AGENDA_TEMPLATE: OLD_TEMPLATE.encode()}
        self.target = {overlay.VIEW_FILE: NEW_VIEW.encode(), overlay.AGENDA_TEMPLATE: NEW_TEMPLATE.encode(),
                       overlay.HELPER_FILE: b"def configurar_subida_cirugia_app(form, empresa):\n    return False\n",
                       overlay.PARTIAL: PARTIAL, overlay.SCRIPT: b"window.SYNTHETIC_UPLOAD_POLICY = true;\n"}
        for name, value in self.base.items():
            write(self.active / name, value)
        write(self.active / "crm/forms.py", b"SHARED_UPLOAD_FORM_MUST_STAY = True\n")
        self.git = patch.object(overlay, "_git_file", side_effect=lambda repo, commit, name:
                                (self.base if commit == overlay.BASE_COMMIT else self.target)[name])
        self.git_mock = self.git.start()
        self.addCleanup(self.git.stop)

    def test_build_five_files_preserves_private_source_and_is_read_only(self):
        private = OLD_VIEW.replace('PRIVATE_STATE = "keep"', 'PRIVATE_STATE = "operator-value"')
        private += '\ndef private_route():\n    return "PRIVATE_UNCHANGED"\n'
        write(self.active / overlay.VIEW_FILE, private.encode())
        write(self.active / overlay.AGENDA_TEMPLATE, b"OPERATOR_BEFORE\n" + self.base[overlay.AGENDA_TEMPLATE])
        before = snapshot(self.active)
        files = overlay.build_overlay(self.active, self.root, COMMIT)
        self.assertEqual(len(files), 5)
        self.assertEqual(set(files), set(overlay.RUNTIME_FILES))
        self.assertIn(b'PRIVATE_STATE = "operator-value"', files[overlay.VIEW_FILE])
        self.assertTrue(files[overlay.AGENDA_TEMPLATE].startswith(b"OPERATOR_BEFORE\n"))
        self.assertIn(overlay.static_prefix(COMMIT).encode(), files[overlay.PARTIAL])
        self.assertEqual(snapshot(self.active), before)

    def test_apply_and_build_are_idempotent_without_changing_shared_forms(self):
        files = overlay.build_overlay(self.active, self.root, COMMIT)
        overlay.apply_overlay(self.active, files)
        first = snapshot(self.active)
        overlay.apply_overlay(self.active, files)
        self.assertEqual(snapshot(self.active), first)
        self.assertEqual(overlay.build_overlay(self.active, self.root, COMMIT), files)
        self.assertEqual((self.active / "crm/forms.py").read_bytes(), b"SHARED_UPLOAD_FORM_MUST_STAY = True\n")

    def test_target_changes_outside_hook_or_partial_repeated_hooks_fail_closed(self):
        for source in (NEW_VIEW.replace('return "ORIGINAL_WEB"', 'return "CHANGED"'),
                       NEW_VIEW.replace("guarded_company(request, empresa_slug)", "unrestricted_company(empresa_slug)")):
            with self.assertRaises(overlay.OverlayError):
                overlay.patch_views(OLD_VIEW, OLD_VIEW, source)
        for active in (OLD_VIEW.replace(overlay.POINT, overlay.POINT * 2),
                       OLD_VIEW.replace(overlay.POINT, overlay.POINT + "    from .mobile_surgery_uploads import configurar_subida_cirugia_app\n")):
            with self.assertRaises(overlay.OverlayError):
                overlay.patch_views(active, OLD_VIEW, NEW_VIEW)

    def test_template_changes_outside_include_are_rejected(self):
        with self.assertRaises(overlay.OverlayError):
            overlay.patch_agenda_template(OLD_TEMPLATE, OLD_TEMPLATE, NEW_TEMPLATE.replace("PRIVATE_TEMPLATE_BEFORE", "CHANGED"))

    def test_existing_unfamiliar_new_helper_is_never_overwritten(self):
        write(self.active / overlay.HELPER_FILE, b"OPERATOR_PRIVATE_HELPER = True\n")
        before = snapshot(self.active)
        with self.assertRaises(overlay.OverlayError):
            overlay.build_overlay(self.active, self.root, COMMIT)
        self.assertEqual(snapshot(self.active), before)

    def test_invalid_commit_rejected_before_git(self):
        for value in (None, "main", "A" * 40, "a" * 39, "../escape"):
            with self.assertRaises(overlay.OverlayError):
                overlay.build_overlay(self.active, self.root, value)
        self.git_mock.assert_not_called()

    def test_payload_path_missing_file_or_invalid_python_rejected_before_write(self):
        files = overlay.build_overlay(self.active, self.root, COMMIT)
        before = snapshot(self.active)
        for values in ({**files, "../outside.py": b"BAD=1\n"},
                       {name: value for name, value in files.items() if name != overlay.SCRIPT},
                       {**files, overlay.HELPER_FILE: b"invalid python !!!"}):
            with self.assertRaises(overlay.OverlayError):
                overlay.apply_overlay(self.active, values)
            self.assertEqual(snapshot(self.active), before)


class SurgeryUploadRestorationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="surgery-upload-release-qa-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.previous = self.root / "previous"
        self.candidate = self.root / "candidate"
        self.dropin = self.root / "override.conf"
        self.site = self.root / "nginx.conf"
        self.site.write_bytes(b"ORIGINAL_CONFIG\n")
        self.expected_override = f"# Commit {COMMIT}\n[Service]\nWorkingDirectory={self.candidate}\n"
        self.dropin.write_text(self.expected_override, encoding="utf-8")

    def restore(self, **kwargs):
        return release.restore_publication(
            self.candidate, self.previous, self.dropin, COMMIT,
            nginx_written=kwargs.pop("nginx_written", True),
            original_nginx=b"ORIGINAL_CONFIG\n", desired_nginx=b"NEW_CONFIG\n", **kwargs,
        )

    def test_proxy_restoration_failure_still_attempts_app_restoration(self):
        with patch.object(release, "_atomic_config", side_effect=release.DeploymentError("Concurrent operator edit")), patch.object(
            release, "rollback_app",
        ) as app, patch.object(release, "run") as run:
            with self.assertRaisesRegex(release.DeploymentError, "App restaurada: True.*False"):
                self.restore()
        app.assert_called_once_with(self.candidate, self.previous, self.dropin, COMMIT)
        run.assert_not_called()

    def test_app_restoration_failure_does_not_prevent_successful_proxy_restoration(self):
        with patch.object(release, "_atomic_config") as config, patch.object(
            release, "rollback_app", side_effect=release.DeploymentError("Other app release active"),
        ) as app, patch.object(release, "run") as run, patch.object(release, "NGINX_SITE", self.site):
            with self.assertRaisesRegex(release.DeploymentError, "App restaurada: False.*True"):
                self.restore()
        config.assert_called_once_with(self.site, b"ORIGINAL_CONFIG\n", b"NEW_CONFIG\n")
        app.assert_called_once()
        self.assertEqual(run.call_count, 2)
        self.assertEqual(run.call_args_list[-1].args[1], ["systemctl", "reload", "nginx"])

    def test_nginx_test_or_reload_failure_still_attempts_app_restoration(self):
        for fail_at in (1, 2):
            sequence = [None] * (fail_at - 1) + [release.DeploymentError("Proxy restoration not healthy")]
            with self.subTest(fail_at=fail_at), patch.object(release, "_atomic_config"), patch.object(
                release, "run", side_effect=sequence,
            ), patch.object(release, "rollback_app") as app:
                with self.assertRaisesRegex(release.DeploymentError, "App restaurada: True.*False"):
                    self.restore()
                app.assert_called_once()

    def test_no_proxy_write_means_no_proxy_restoration_or_restart(self):
        with patch.object(release, "_atomic_config") as config, patch.object(release, "rollback_app") as app, patch.object(
            release, "run",
        ) as run:
            self.restore(nginx_written=False)
        config.assert_not_called()
        run.assert_not_called()
        app.assert_called_once()

    def test_successful_restoration_checks_and_reloads_original_proxy_then_app(self):
        events = []
        with patch.object(release, "_atomic_config", side_effect=lambda *args: events.append("config")), patch.object(
            release, "run", side_effect=lambda *args: events.append(args[1]),
        ), patch.object(release, "rollback_app", side_effect=lambda *args: events.append("app")):
            self.restore()
        self.assertEqual(events, ["config", ["nginx", "-t"], ["systemctl", "reload", "nginx"], "app"])

    def test_atomic_config_rejects_concurrent_operator_changes_without_writes(self):
        before = snapshot(self.root)
        with self.assertRaises(release.DeploymentError):
            release._atomic_config(self.site, b"RESTORE\n", b"STALE_EXPECTED\n")
        self.assertEqual(snapshot(self.root), before)

    def test_rollback_refuses_other_active_release_without_mutating_override(self):
        before = snapshot(self.root)
        with patch.object(release, "property_value", return_value=str(self.root / "operator-release")), patch.object(
            release, "run",
        ) as run:
            with self.assertRaises(release.DeploymentError):
                release.rollback_app(self.candidate, self.previous, self.dropin, COMMIT)
        self.assertEqual(snapshot(self.root), before)
        run.assert_not_called()

    def test_rollback_refuses_modified_override_without_restarting(self):
        self.dropin.write_text(self.expected_override + "# operator change\n", encoding="utf-8")
        before = snapshot(self.root)
        with patch.object(release, "property_value", return_value=str(self.candidate)), patch.object(release, "run") as run:
            with self.assertRaises(release.DeploymentError):
                release.rollback_app(self.candidate, self.previous, self.dropin, COMMIT)
        self.assertEqual(snapshot(self.root), before)
        run.assert_not_called()

    def test_rollback_already_healthy_previous_release_does_not_remove_override(self):
        with patch.object(release, "property_value", return_value=str(self.previous)), patch.object(
            release, "healthy", return_value=True,
        ), patch.object(release, "run") as run:
            release.rollback_app(self.candidate, self.previous, self.dropin, COMMIT)
        self.assertEqual(self.dropin.read_text(encoding="utf-8"), self.expected_override)
        run.assert_not_called()

    def test_rollback_removes_only_owned_override_then_verifies_previous_release(self):
        with patch.object(release, "property_value", side_effect=[str(self.candidate), str(self.previous)]), patch.object(
            release, "healthy", return_value=True,
        ), patch.object(release, "run") as run:
            release.rollback_app(self.candidate, self.previous, self.dropin, COMMIT)
        self.assertFalse(self.dropin.exists())
        self.assertEqual([call.args[1] for call in run.call_args_list],
                         [["systemctl", "daemon-reload"], ["systemctl", "restart", release.WEB]])

    def test_dry_run_has_no_copy_static_publication_activation_or_config_mutation(self):
        roots = {name: self.root / name.lower() for name in ("RELEASES", "BACKUPS", "LIVE")}
        for path in roots.values():
            path.mkdir()
        active = roots["RELEASES"] / "active"
        active.mkdir()
        self.site.write_text(NGINX, encoding="utf-8")
        environment = self.root / "environment.conf"
        environment.write_text("SYNTHETIC=true\n", encoding="utf-8")
        enabled = Mock()
        enabled.is_symlink.return_value = True
        enabled.resolve.return_value = self.site
        values = {"WorkingDirectory": str(active), "MainPID": "12345"}
        before = snapshot(self.root)
        with ExitStack() as stack:
            for name, value in roots.items():
                stack.enter_context(patch.object(release, name, value))
            for name, value in {"NGINX_SITE": self.site, "NGINX_ENABLED": enabled, "ENV_FILE": environment}.items():
                stack.enter_context(patch.object(release, name, value))
            stack.enter_context(patch.object(release.os, "geteuid", return_value=0, create=True))
            stack.enter_context(patch.object(release, "deployment_lock", return_value=nullcontext()))
            stack.enter_context(patch.object(release, "property_value", side_effect=lambda name: values[name]))
            stack.enter_context(patch.object(release, "inside", side_effect=lambda path, parent: path))
            stack.enter_context(patch.object(release, "process_cwd", return_value=active))
            stack.enter_context(patch.object(release, "state", return_value="active"))
            stack.enter_context(patch.object(release, "healthy", return_value=True))
            stack.enter_context(patch.object(release, "run"))
            stack.enter_context(patch.object(release, "code_snapshot", return_value={}))
            stack.enter_context(patch.object(release, "build_overlay", return_value={name: b"synthetic" for name in overlay.RUNTIME_FILES}))
            stack.enter_context(patch.object(release, "_static_directory"))
            mutations = [stack.enter_context(patch.object(release, name))
                         for name in ("copy_release", "apply_overlay", "source_check", "_publish_script", "activate_pwa", "_atomic_config")]
            stack.enter_context(patch("sys.stdout", new=io.StringIO()))
            release.deploy(COMMIT, dry_run=True)
        for mutation in mutations:
            mutation.assert_not_called()
        self.assertEqual(snapshot(self.root), before)
