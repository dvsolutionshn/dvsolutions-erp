"""Local-only overlay/deploy checks for the two-file APP name-label fix."""
from contextlib import nullcontext
import io
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from deploy import deploy_mobile_professional_names_release as deployment
from deploy import mobile_professional_names_overlay as overlay


COMMIT = "d" * 40
OLD = '''PRIVATE_SETTING = "baseline"
def web_calendar(request):
    return "UNCHANGED_WEB"

def invoice_rules():
    return "UNCHANGED_FISCAL"

def agenda_mobile(request, empresa_slug):
    empresa = authorized_company(request, empresa_slug)
    empresa_agenda = authorized_agenda(request, empresa)
    form, objeto = _formulario_agenda(request, empresa, empresa_agenda)
    return form, objeto
'''
NEW = '''PRIVATE_SETTING = "baseline"
def web_calendar(request):
    return "UNCHANGED_WEB"

def invoice_rules():
    return "UNCHANGED_FISCAL"

def agenda_mobile(request, empresa_slug):
    empresa = authorized_company(request, empresa_slug)
    empresa_agenda = authorized_agenda(request, empresa)
    form, objeto = _formulario_agenda(request, empresa, empresa_agenda)
    from .mobile_professional_names import respetar_nombre_profesional_app
    respetar_nombre_profesional_app(form, empresa)
    return form, objeto
'''
HELPER = b"def respetar_nombre_profesional_app(form, empresa):\n    return False\n"


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(value)


def snapshot(root):
    return {path.relative_to(root).as_posix(): path.read_bytes()
            for path in root.rglob("*") if path.is_file()}


class ProfessionalNamesOverlayTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="professional-label-overlay-qa-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.active = self.root / "active"
        write(self.active / overlay.VIEW_FILE, OLD.encode())
        write(self.active / "crm/forms.py", b"PRIVATE_FORM_LABELS_MUST_STAY = True\n")
        write(self.active / "core/private_policy.py", b"PRIVATE_PERMISSIONS_MUST_STAY = True\n")
        self.git = patch.object(overlay, "_git_file", side_effect=lambda repo, commit, name:
            HELPER if name == overlay.HELPER_FILE else (OLD if commit == overlay.BASE_COMMIT else NEW).encode())
        self.git_mock = self.git.start()
        self.addCleanup(self.git.stop)

    def test_build_is_two_files_read_only_and_preserves_active_private_code(self):
        private = OLD.replace('PRIVATE_SETTING = "baseline"', 'PRIVATE_SETTING = "operator-value"')
        private += '\ndef private_source_route():\n    return "PRESERVE"\n'
        write(self.active / overlay.VIEW_FILE, private.encode())
        before = snapshot(self.active)
        files = overlay.build_overlay(self.active, self.root, COMMIT)
        self.assertEqual(set(files), set(overlay.RUNTIME_FILES))
        self.assertEqual(len(files), 2)
        self.assertIn(b'PRIVATE_SETTING = "operator-value"', files[overlay.VIEW_FILE])
        self.assertIn(b"def private_source_route", files[overlay.VIEW_FILE])
        self.assertEqual(snapshot(self.active), before)

    def test_apply_and_build_are_idempotent_and_do_not_change_shared_form(self):
        files = overlay.build_overlay(self.active, self.root, COMMIT)
        overlay.apply_overlay(self.active, files)
        once = snapshot(self.active)
        overlay.apply_overlay(self.active, files)
        self.assertEqual(snapshot(self.active), once)
        self.assertEqual(overlay.build_overlay(self.active, self.root, COMMIT), files)
        self.assertEqual((self.active / "crm/forms.py").read_bytes(), b"PRIVATE_FORM_LABELS_MUST_STAY = True\n")

    def test_changes_to_web_fiscal_or_existing_authorization_are_rejected(self):
        for target in (
            NEW.replace('return "UNCHANGED_WEB"', 'return "CHANGED"'),
            NEW.replace('return "UNCHANGED_FISCAL"', 'return "CHANGED"'),
            NEW.replace("empresa = authorized_company(request, empresa_slug)", "empresa = unrestricted_company(empresa_slug)"),
        ):
            with self.assertRaises(overlay.OverlayError):
                overlay.patch_views(OLD, OLD, target)

    def test_missing_ambiguous_or_partial_hook_fails_closed(self):
        for active in (
            OLD.replace(overlay.POINT, ""),
            OLD.replace(overlay.POINT, overlay.POINT * 2),
            OLD.replace(overlay.POINT, overlay.POINT + "    from .mobile_professional_names import respetar_nombre_profesional_app\n"),
        ):
            with self.assertRaises(overlay.OverlayError):
                overlay.patch_views(active, OLD, NEW)

    def test_existing_unfamiliar_helper_never_overwritten(self):
        write(self.active / overlay.HELPER_FILE, b"PRIVATE_LABEL_POLICY = True\n")
        before = snapshot(self.active)
        with self.assertRaises(overlay.OverlayError):
            overlay.build_overlay(self.active, self.root, COMMIT)
        self.assertEqual(snapshot(self.active), before)

    def test_invalid_commit_rejected_before_git(self):
        for commit in (None, "main", "A" * 40, "a" * 39, "../escape"):
            with self.assertRaises(overlay.OverlayError):
                overlay.build_overlay(self.active, self.root, commit)
        self.git_mock.assert_not_called()

    def test_payload_paths_missing_files_and_invalid_python_fail_before_writes(self):
        files = overlay.build_overlay(self.active, self.root, COMMIT)
        before = snapshot(self.active)
        for values in (
            {**files, "../outside.py": b"BAD = True\n"},
            {overlay.VIEW_FILE: files[overlay.VIEW_FILE]},
            {**files, overlay.HELPER_FILE: b"invalid python !!!"},
        ):
            with self.assertRaises(overlay.OverlayError):
                overlay.apply_overlay(self.active, values)
            self.assertEqual(snapshot(self.active), before)

    def test_symlinked_helper_is_not_followed(self):
        outside = self.root / "outside.py"
        write(outside, b"OUTSIDE_MUST_STAY = True\n")
        try:
            (self.active / overlay.HELPER_FILE).symlink_to(outside)
        except OSError:
            self.skipTest("Symbolic links require platform privileges; rechecked on Linux")
        with self.assertRaises(overlay.OverlayError):
            overlay.build_overlay(self.active, self.root, COMMIT)
        self.assertEqual(outside.read_bytes(), b"OUTSIDE_MUST_STAY = True\n")


class ProfessionalNamesDeploymentTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="professional-label-deployment-qa-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.live, self.releases, self.backups, self.dropins = [self.root/name for name in ("source", "releases", "backups", "service.d")]
        self.active = self.releases / "previous"
        for path in (self.live, self.active, self.backups, self.dropins):
            path.mkdir(parents=True)
        self.env = self.root / "synthetic.env"
        write(self.env, b"SYNTHETIC_ONLY=1\n")
        self.files = {overlay.VIEW_FILE: NEW.encode(), overlay.HELPER_FILE: HELPER}
        write(self.active / overlay.VIEW_FILE, OLD.encode())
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
        self.mock("build_overlay", return_value=self.files)
        self.copy = self.mock("copy_release", side_effect=lambda source, destination: shutil.copytree(source, destination))
        self.mock("apply_overlay", side_effect=lambda destination, files: [write(destination/name, content) for name, content in files.items()])
        self.check = self.mock("source_check")
        self.activate = self.mock("activate_pwa", return_value=dict.fromkeys(deployment.CHECK_ROUTES, 302))
        self.mock("run", side_effect=AssertionError("No external process in deployment fixture"))
        patch_root = patch.object(deployment.os, "geteuid", return_value=0, create=True)
        patch_root.start()
        self.addCleanup(patch_root.stop)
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

    def test_dry_run_does_not_copy_activate_or_create_backups(self):
        before = snapshot(self.active)
        deployment.deploy(COMMIT, dry_run=True)
        self.assertEqual(json.loads(self.output.getvalue())["status"], "REVIEWED_OVERLAY_READY")
        self.copy.assert_not_called()
        self.check.assert_not_called()
        self.activate.assert_not_called()
        self.assertEqual(snapshot(self.active), before)
        self.assertEqual(list(self.backups.iterdir()), [])

    def test_success_changes_only_two_candidate_files_and_preserves_original(self):
        before = snapshot(self.active)
        deployment.deploy(COMMIT)
        result = json.loads(self.output.getvalue())
        self.assertEqual(result["status"], "DEPLOY_OK")
        self.assertEqual(set(result["changed_files"]), set(overlay.RUNTIME_FILES))
        self.assertEqual(snapshot(self.active), before)
        candidate = Path(result["release"])
        for name, content in before.items():
            if name not in self.files:
                self.assertEqual((candidate / name).read_bytes(), content)
        self.activate.assert_called_once()
        for flag in ("migrations", "collectstatic", "shared_static_changed", "professional_data_rewritten", "account_or_permission_change", "web_or_fiscal_logic_changed"):
            self.assertFalse(result[flag])

    def test_failed_source_check_prevents_activation(self):
        self.check.side_effect = deployment.DeploymentError("Synthetic source check failure")
        with self.assertRaises(deployment.DeploymentError):
            deployment.deploy(COMMIT)
        self.activate.assert_not_called()

    def test_concurrent_pid_change_prevents_activation(self):
        self.check.side_effect = lambda *args: self.values.update(MainPID="9876")
        with self.assertRaises(deployment.DeploymentError):
            deployment.deploy(COMMIT)
        self.activate.assert_not_called()

    def test_unrelated_active_change_during_copy_prevents_activation(self):
        def copy(source, destination):
            shutil.copytree(source, destination)
            write(self.active / "core/private_preserved.py", b"OPERATOR_CONCURRENT_EDIT = True\n")
        self.copy.side_effect = copy
        with self.assertRaises(deployment.DeploymentError):
            deployment.deploy(COMMIT)
        self.activate.assert_not_called()
