"""Independent local-only safety checks for the product presentation release."""
from contextlib import nullcontext
from email.message import Message
import io
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import Mock, patch

from deploy import deploy_mobile_product_creation_release as deployment
from deploy import mobile_product_creation_overlay as overlay


COMMIT = "b" * 40


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(value)


def snapshot(root):
    return {path.relative_to(root).as_posix(): path.read_bytes()
            for path in root.rglob("*") if path.is_file()}


def management_source(*, updated=False, foreign_edit=False):
    module = "from django.db.models import " + ("F, Q" if updated else "Q") + "\n"
    module += "SCOPE = {'hospital_mia', 'medical_spa', 'luque_aestetic', 'serviciosmedicos'}\n"
    module += "def authorization():\n    return " + ("False" if foreign_edit else "True") + "\n"
    if updated:
        module += "\ndef _contexto_lotes_producto_app(request, empresa, producto_original=None):\n    return {'mobile_product_lot_rows': []}\n"
    module += "\ndef render_gestion_producto_app(request, empresa, form, producto_original=None, delete_form=None):\n"
    module += "    contexto = {'original': True"
    if updated:
        module += ", 'mobile_product_is_service': bool(form['tipo_item'].value() == 'servicio' and form['unidad_medida'].value() and not form['unidad_medida'].errors), **_contexto_lotes_producto_app(request, empresa, producto_original)"
    module += "}\n    return contexto\n"
    return module.encode()


FORM = b"""{% load static %}
<link href="{% static 'facturacion/mobile_product_management.css' %}">
<script src="{% static 'facturacion/mobile_product_form.js' %}"></script>
<script src="{% static 'facturacion/mobile_product_scanner.js' %}"></script>
<form data-product-scanner-src="{% static 'facturacion/vendor/zxing-browser-0.2.1.min.js' %}">
old product body
</form>
"""


class MobileProductCreationOverlayTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="product-overlay-qa-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.active = self.root / "active"
        self.active.mkdir()
        self.base = {name: b"old presentation\n" for name in overlay.EXISTING_FILES}
        self.base["facturacion/mobile_product_management.py"] = management_source()
        self.base["facturacion/templates/facturacion/mobile_product_form.html"] = FORM
        self.target = {name: (value.replace(b"old presentation", b"new presentation")
                             .replace(b"old product body", b"new product body"))
                       for name, value in self.base.items()}
        self.target["facturacion/mobile_product_management.py"] = management_source(updated=True)
        self.target.update({name: ("/* reviewed " + name + " */\n").encode() for name in overlay.NEW_FILES})
        for name, value in self.base.items():
            write(self.active / name, value)
        write(self.active / "core/private_policy.py", b"PRIVATE_ACCESS_RULES = True\n")
        update = patch.object(overlay, "_git_file", side_effect=lambda repo, commit, name:
                              (self.base if commit == overlay.BASE_COMMIT else self.target)[name])
        self.git = update.start()
        self.addCleanup(update.stop)

    def test_exact_ten_files_no_mutations_during_build(self):
        before = snapshot(self.active)
        files = overlay.build_overlay(self.active, self.root, COMMIT)
        self.assertEqual(len(files), 10)
        self.assertEqual(set(files), set(overlay.RUNTIME_FILES))
        self.assertEqual(snapshot(self.active), before)
        self.assertEqual((self.active / "core/private_policy.py").read_bytes(), b"PRIVATE_ACCESS_RULES = True\n")
        self.assertIn(COMMIT.encode(), files["facturacion/templates/facturacion/mobile_product_form.html"])

    def test_apply_roundtrip_is_idempotent_and_preserves_unrelated_source(self):
        files = overlay.build_overlay(self.active, self.root, COMMIT)
        overlay.apply_overlay(self.active, files)
        once = snapshot(self.active)
        overlay.apply_overlay(self.active, files)
        self.assertEqual(snapshot(self.active), once)
        self.assertEqual(overlay.build_overlay(self.active, self.root, COMMIT), files)
        self.assertEqual((self.active / "core/private_policy.py").read_bytes(), b"PRIVATE_ACCESS_RULES = True\n")

    def test_unknown_active_changes_fail_closed_without_writes(self):
        for name in overlay.EXISTING_FILES:
            original = (self.active / name).read_bytes()
            write(self.active / name, original + b"\n# unknown active edit\n")
            before = snapshot(self.active)
            with self.subTest(name=name), self.assertRaises(overlay.OverlayError):
                overlay.build_overlay(self.active, self.root, COMMIT)
            self.assertEqual(snapshot(self.active), before)
            write(self.active / name, original)

    def test_unknown_existing_new_asset_never_overwritten(self):
        name = overlay.NEW_FILES[0]
        write(self.active / name, b"PRIVATE_ASSET_MUST_REMAIN\n")
        before = snapshot(self.active)
        with self.assertRaises(overlay.OverlayError):
            overlay.build_overlay(self.active, self.root, COMMIT)
        self.assertEqual(snapshot(self.active), before)

    def test_authorization_changes_in_management_module_rejected(self):
        self.target["facturacion/mobile_product_management.py"] = management_source(updated=True, foreign_edit=True)
        before = snapshot(self.active)
        with self.assertRaises(overlay.OverlayError):
            overlay.build_overlay(self.active, self.root, COMMIT)
        self.assertEqual(snapshot(self.active), before)

    def test_invalid_commit_rejected_before_git_or_filesystem_writes(self):
        before = snapshot(self.active)
        for commit in (None, "main", "a" * 39, "A" * 40, "../" + "a" * 40):
            with self.subTest(commit=commit), self.assertRaises(overlay.OverlayError):
                overlay.build_overlay(self.active, self.root, commit)
        self.git.assert_not_called()
        self.assertEqual(snapshot(self.active), before)

    def test_invalid_payload_paths_missing_files_and_invalid_python_are_atomic(self):
        files = overlay.build_overlay(self.active, self.root, COMMIT)
        before = snapshot(self.active)
        variants = [
            {**files, "../outside.py": b"OUTSIDE=1\n"},
            {name: content for name, content in files.items() if name != overlay.RUNTIME_FILES[0]},
            {**files, "facturacion/mobile_product_management.py": b"invalid python !!!"},
        ]
        for values in variants:
            with self.assertRaises(overlay.OverlayError):
                overlay.apply_overlay(self.active, values)
            self.assertEqual(snapshot(self.active), before)

    def test_versioned_template_references_exactly_four_local_paths(self):
        text = FORM.decode()
        result = overlay.version_product_template(text, COMMIT)
        self.assertEqual(result.count("facturacion/product-creation/" + COMMIT + "/"), 4)
        self.assertNotIn("https://", result)
        self.assertEqual(overlay.version_product_template(result, COMMIT), result)
        for invalid in ("main", "a" * 39, "A" * 40):
            with self.assertRaises(overlay.OverlayError):
                overlay.version_product_template(text, invalid)

    def test_missing_or_ambiguous_static_reference_rejected(self):
        text = FORM.decode()
        for value in (text.replace("mobile_product_form.js", "unknown.js"), text + text):
            with self.assertRaises(overlay.OverlayError):
                overlay.version_product_template(value, COMMIT)

    def test_symlinked_runtime_target_is_rejected(self):
        external = self.root / "outside.js"
        write(external, b"PRIVATE_EXTERNAL_ASSET = True\n")
        link = self.active / overlay.NEW_FILES[0]
        link.parent.mkdir(parents=True, exist_ok=True)
        try:
            link.symlink_to(external)
        except OSError:
            self.skipTest("Symbolic links require platform privileges; rechecked on Linux")
        before = external.read_bytes()
        with self.assertRaises(overlay.OverlayError):
            overlay.build_overlay(self.active, self.root, COMMIT)
        self.assertEqual(external.read_bytes(), before)


class MobileProductCreationDeploymentTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="product-release-qa-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.live, self.releases, self.backups, self.dropins = [self.root/name for name in ("source", "releases", "backups", "service.d")]
        self.active = self.releases / "previous"
        for path in (self.live, self.active, self.backups, self.dropins):
            path.mkdir(parents=True)
        self.env = self.root / "synthetic.env"
        write(self.env, b"SYNTHETIC_ONLY=1\n")
        self.files = {name: ("# reviewed " + name + "\n").encode() for name in overlay.RUNTIME_FILES}
        for name in overlay.EXISTING_FILES:
            write(self.active / name, b"# original source\n")
        for name in deployment.CODE_ROOTS:
            write(self.active / name / "private_preserved.py", b"PRIVATE_ACTIVE_SOURCE = True\n")
        self.values = {"WorkingDirectory": str(self.active), "MainPID": "1234", "User": "synthetic", "Group": "synthetic"}
        for name, value in (("LIVE", self.live), ("RELEASES", self.releases), ("BACKUPS", self.backups), ("ENV_FILE", self.env)):
            self.mock(name, value)
        self.mock("deployment_lock", return_value=nullcontext())
        self.mock("property_value", side_effect=lambda name: self.values[name])
        self.mock("state", return_value="active")
        self.mock("process_cwd", return_value=self.active)
        self.mock("healthy", return_value=True)
        self.mock("http_status", side_effect=lambda path: 403 if "whatsapp" in path else 302)
        self.mock("choose_dropin", return_value=self.dropins / "z-app-search-test.conf")
        self.build = self.mock("build_overlay", return_value=self.files)
        self.copy = self.mock("copy_release", side_effect=lambda source, destination: shutil.copytree(source, destination))
        self.apply = self.mock("apply_overlay", side_effect=lambda destination, files: [write(destination/name, content) for name, content in files.items()])
        self.check = self.mock("source_check")
        self.activate = self.mock("activate_pwa", return_value=dict.fromkeys(deployment.CHECK_ROUTES, 302))
        self.shared = self.root / "shared-static"
        self.shared.mkdir()
        self.verify_static = self.mock("verify_shared_static", return_value=(self.shared, {}))
        self.publish = self.mock("publish_static", return_value={"prefix": "facturacion/product-creation/" + COMMIT, "created": True, "files": {}})
        self.public_check = self.mock("check_public_static")
        self.mock("build_opener", side_effect=AssertionError("No real HTTPS requests in deployment test"))
        self.mock("run", side_effect=AssertionError("No actual process in deployment test"))
        real_snapshot = deployment.code_snapshot
        self.mock("code_snapshot", side_effect=lambda root: {key.replace("\\", "/"): value for key, value in real_snapshot(root).items()})
        self.mock_os = patch.object(deployment.os, "geteuid", return_value=0, create=True)
        self.mock_os.start()
        self.addCleanup(self.mock_os.stop)
        process = patch.object(deployment.subprocess, "run", side_effect=AssertionError("No external process"))
        process.start()
        self.addCleanup(process.stop)
        disk = patch.object(deployment.shutil, "disk_usage", return_value=shutil._ntuple_diskusage(10**10, 0, 10**10))
        disk.start()
        self.addCleanup(disk.stop)
        self.output = io.StringIO()
        stdout = patch("sys.stdout", self.output)
        stdout.start()
        self.addCleanup(stdout.stop)

    def mock(self, name, *args, **kwargs):
        update = patch.object(deployment, name, *args, **kwargs)
        result = update.start()
        self.addCleanup(update.stop)
        return result

    def test_dry_run_is_read_only_and_does_not_publish_static(self):
        before = snapshot(self.active)
        deployment.deploy(COMMIT, dry_run=True)
        self.assertEqual(json.loads(self.output.getvalue())["status"], "REVIEWED_OVERLAY_READY")
        self.copy.assert_not_called()
        self.apply.assert_not_called()
        self.check.assert_not_called()
        self.publish.assert_not_called()
        self.public_check.assert_not_called()
        self.activate.assert_not_called()
        self.assertEqual(snapshot(self.active), before)
        self.assertEqual(list(self.backups.iterdir()), [])


class MobileProductCreationStaticPublicationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="product-static-qa-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.shared = self.root / "staticfiles"
        self.shared.mkdir()
        self.files = {name: ("/* reviewed " + name + " */\n").encode() for name in overlay.RUNTIME_FILES}
        write(self.shared / "facturacion/mobile_product_management.css", b"OLD_SHARED_CSS_MUST_STAY\n")
        write(self.shared / "other/untouched.css", b"OTHER_SHARED_ASSET_MUST_STAY\n")
        self.prefix = "facturacion/product-creation/" + COMMIT

    def test_publishes_only_new_versioned_assets_and_keeps_global_static_untouched(self):
        before = snapshot(self.shared)
        result = deployment.publish_static(self.shared, COMMIT, self.files)
        self.assertTrue(result["created"])
        after = snapshot(self.shared)
        for name, value in before.items():
            self.assertEqual(after[name], value)
        added = set(after) - set(before)
        self.assertEqual(len(added), 7)
        self.assertTrue(all(name.startswith(self.prefix + "/") for name in added))
        self.assertEqual({after[name] for name in added}, {self.files[name] for name in overlay.STATIC_FILES})

    def test_identical_versioned_assets_are_idempotent(self):
        deployment.publish_static(self.shared, COMMIT, self.files)
        before = snapshot(self.shared)
        result = deployment.publish_static(self.shared, COMMIT, self.files)
        self.assertFalse(result["created"])
        self.assertEqual(snapshot(self.shared), before)

    def test_modified_versioned_file_is_not_replaced(self):
        deployment.publish_static(self.shared, COMMIT, self.files)
        relative = next(iter(overlay.STATIC_FILES.values()))
        write(self.shared / self.prefix / relative, b"OPERATOR_ASSET_CHANGE\n")
        before = snapshot(self.shared)
        with self.assertRaises(deployment.DeploymentError):
            deployment.publish_static(self.shared, COMMIT, self.files)
        self.assertEqual(snapshot(self.shared), before)

    def test_extra_file_in_existing_version_is_preserved_and_blocks_republication(self):
        deployment.publish_static(self.shared, COMMIT, self.files)
        write(self.shared / self.prefix / "operator-extra.js", b"PRIVATE_OPERATOR_ADDITION\n")
        before = snapshot(self.shared)
        with self.assertRaises(deployment.DeploymentError):
            deployment.publish_static(self.shared, COMMIT, self.files)
        self.assertEqual(snapshot(self.shared), before)

    def test_invalid_commit_never_writes_static(self):
        before = snapshot(self.shared)
        for commit in (None, "main", "A" * 40, "a" * 39, "../escape"):
            with self.subTest(commit=commit), self.assertRaises((deployment.DeploymentError, overlay.OverlayError)):
                deployment.publish_static(self.shared, commit, self.files)
        self.assertEqual(snapshot(self.shared), before)

    def test_symlinked_namespace_is_not_followed(self):
        external = self.root / "external"
        external.mkdir()
        link = self.shared / "facturacion/product-creation"
        link.parent.mkdir(exist_ok=True)
        try:
            link.symlink_to(external, target_is_directory=True)
        except OSError:
            self.skipTest("Symbolic links require platform privileges; rechecked on Linux")
        with self.assertRaises(deployment.DeploymentError):
            deployment.publish_static(self.shared, COMMIT, self.files)
        self.assertEqual(list(external.iterdir()), [])

    def fake_public_opener(self, *, status=200, change_body=False, mime_override=None, connection_error=None):
        assets = {relative: self.files[source] for source, relative in overlay.STATIC_FILES.items()}
        opener = Mock()

        def open_fake(url, timeout):
            if connection_error:
                raise connection_error
            base = "https://dvsolutionshn.com/static/" + self.prefix + "/"
            self.assertTrue(url.startswith(base))
            self.assertEqual(timeout, 10)
            relative = url.removeprefix(base)
            content = assets[relative] + (b"unreviewed" if change_body else b"")
            mime = mime_override or ("text/css" if relative.endswith(".css") else "application/javascript" if relative.endswith(".js") else "text/plain")
            headers = Message()
            headers["Content-Type"] = mime
            response = Mock(status=status, headers=headers)
            response.read.side_effect = lambda limit: content[:limit]
            response.__enter__ = Mock(return_value=response)
            response.__exit__ = Mock(return_value=False)
            return response

        opener.open.side_effect = open_fake
        return opener

    def test_public_static_requires_exact_https_bytes_for_all_seven_assets(self):
        opener = self.fake_public_opener()
        with patch.object(deployment, "build_opener", return_value=opener):
            deployment.check_public_static(COMMIT, self.files)
        self.assertEqual(opener.open.call_count, 7)

    def test_public_static_redirect_or_changed_body_blocks_activation(self):
        for settings in ({"status": 302}, {"change_body": True}):
            with self.subTest(settings=settings), patch.object(deployment, "build_opener", return_value=self.fake_public_opener(**settings)):
                with self.assertRaises(deployment.DeploymentError):
                    deployment.check_public_static(COMMIT, self.files)

    def test_public_static_wrong_mime_or_connection_error_is_safely_rejected(self):
        for settings in ({"mime_override": "text/html"}, {"connection_error": OSError("private response details must not be echoed")}):
            with self.subTest(settings=settings), patch.object(deployment, "build_opener", return_value=self.fake_public_opener(**settings)):
                with self.assertRaises(deployment.DeploymentError) as failure:
                    deployment.check_public_static(COMMIT, self.files)
                self.assertNotIn("private response details", str(failure.exception))


class MobileProductCreationAdditionalDeploymentTests(unittest.TestCase):
    # Share fixture setup without inheriting and rerunning its dry-run test.
    setUp = MobileProductCreationDeploymentTests.setUp
    mock = MobileProductCreationDeploymentTests.mock

    def test_success_changes_only_ten_candidate_files_and_keeps_original_active_copy(self):
        before = snapshot(self.active)
        deployment.deploy(COMMIT)
        result = json.loads(self.output.getvalue())
        self.assertEqual(result["status"], "DEPLOY_OK")
        self.assertEqual(set(result["changed_files"]), set(overlay.RUNTIME_FILES))
        candidate = Path(result["release"])
        for name, content in before.items():
            if name not in self.files:
                self.assertEqual((candidate/name).read_bytes(), content)
        self.assertEqual(snapshot(self.active), before)
        self.publish.assert_called_once()
        self.activate.assert_called_once()
        for flag in ("migrations", "account_or_permission_change", "web_or_fiscal_logic_changed"):
            self.assertFalse(result[flag])

    def test_source_failure_blocks_activation_and_static_publication(self):
        self.check.side_effect = deployment.DeploymentError("synthetic preflight failure")
        with self.assertRaises(deployment.DeploymentError):
            deployment.deploy(COMMIT)
        self.publish.assert_not_called()
        self.activate.assert_not_called()

    def test_concurrent_active_pid_change_blocks_activation(self):
        self.check.side_effect = lambda *args: self.values.update(MainPID="9876")
        with self.assertRaises(deployment.DeploymentError):
            deployment.deploy(COMMIT)
        self.activate.assert_not_called()

    def test_unrelated_active_source_change_during_copy_blocks_activation(self):
        def copy(source, destination):
            shutil.copytree(source, destination)
            write(self.active / "core/private_preserved.py", b"OPERATOR_CONCURRENT_CHANGE = True\n")
        self.copy.side_effect = copy
        with self.assertRaises(deployment.DeploymentError):
            deployment.deploy(COMMIT)
        self.publish.assert_not_called()
        self.activate.assert_not_called()
