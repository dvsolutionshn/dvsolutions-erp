"""Independent strict four-file overlay/deploy checks; local fixtures only."""
import ast
from contextlib import nullcontext
import hashlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from deploy import deploy_pwa_patient_fixes_release as deployment
from deploy import pwa_patient_fixes_overlay as overlay


COMMIT = "b" * 40
REPO = Path(__file__).resolve().parents[1]


def write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)


def snapshot(root):
    return {path.relative_to(root).as_posix(): path.read_bytes() for path in root.rglob("*") if path.is_file()}


def source(value):
    return ('PRIVATE_GLOBAL = "preserve"\n'
        f'def _mobile_pwa_patients_payload(request):\n    return "{value}"\n\n'
        'def pc_and_fiscal():\n    return "unchanged"\n')


def module_source(value="old"):
    names = ("_parameters", "panel_response", "patients_payload", "contacts_payload",
             "quick_products_payload", "inventory_payload", "invoice_rows", "invoices_payload")
    result = 'from core.clinical_permissions import datos_paciente_limitados\nCOMPANIES = {"hospital_mia"}\nDEFAULT_PAGE_SIZE = 25\n'
    for name in names:
        returned = value if name in {"_parameters", "panel_response", "patients_payload"} else "preserve"
        result += f'\ndef {name}():\n    return "{returned}"\n'
    return result


class PatientFixesOverlayTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="pwa-patient-overlay-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        template = "".join(f"line-{index}\n" for index in range(30))
        self.base = {name: template.encode() for name in overlay.RUNTIME_FILES}
        self.base["crm/views.py"] = source("old").encode()
        self.base["crm/mobile_pwa_panels.py"] = module_source().encode()
        self.target = {name: value.replace(b"line-2\n", b"new-2\n").replace(b"line-25\n", b"new-25\n")
                       for name, value in self.base.items()}
        self.target["crm/views.py"] = source("new").encode()
        self.target["crm/mobile_pwa_panels.py"] = (module_source("new") + '\ndef patient_only_reader():\n    return []\n').encode()
        self.active = self.root / "active"
        for name, value in self.base.items():
            write(self.active / name, value)
        write(self.active / "core/private_policy.py", b"PRESERVE_PRIVATE = True\n")
        update = patch.object(overlay, "_git_file", side_effect=lambda repo, commit, name:
                              (self.base if commit == overlay.BASE_COMMIT else self.target)[name])
        self.git = update.start()
        self.addCleanup(update.stop)

    def test_build_preserves_private_active_views_templates_and_exact_four_files(self):
        active = source("old").replace('PRIVATE_GLOBAL = "preserve"', 'PRIVATE_GLOBAL = "active-only"')
        active += '\ndef active_private_route():\n    return "preserve"\n'
        write(self.active / "crm/views.py", active.encode())
        name = "crm/templates/crm/agenda_mobile.html"
        write(self.active / name, b"PRIVATE_ACTIVE_TEMPLATE\n"+self.base[name])
        before = snapshot(self.active)
        files = overlay.build_overlay(self.active, self.root, COMMIT)
        self.assertEqual(set(files), set(overlay.RUNTIME_FILES))
        self.assertEqual(len(files), 4)
        self.assertEqual(snapshot(self.active), before)
        self.assertIn(b'PRIVATE_GLOBAL = "active-only"', files["crm/views.py"])
        self.assertIn(b"def active_private_route", files["crm/views.py"])
        self.assertTrue(files[name].startswith(b"PRIVATE_ACTIVE_TEMPLATE\n"))

    def test_apply_is_idempotent_and_unrelated_files_remain_unchanged(self):
        files = overlay.build_overlay(self.active, self.root, COMMIT)
        overlay.apply_overlay(self.active, files)  # Temporary inactive fixture only.
        once = snapshot(self.active)
        overlay.apply_overlay(self.active, files)
        self.assertEqual(snapshot(self.active), once)
        self.assertEqual(overlay.build_overlay(self.active, self.root, COMMIT), files)
        self.assertEqual((self.active / "core/private_policy.py").read_bytes(), b"PRESERVE_PRIVATE = True\n")

    def test_original_module_readers_constants_and_import_bindings_are_protected(self):
        old = self.base["crm/mobile_pwa_panels.py"].decode()
        new = self.target["crm/mobile_pwa_panels.py"].decode()
        vectors = [new.replace('return "preserve"', 'return "changed"', 1),
            new.replace("DEFAULT_PAGE_SIZE = 25", "DEFAULT_PAGE_SIZE = 100"),
            new.replace('COMPANIES = {"hospital_mia"}', 'COMPANIES = {"all"}'),
            new.replace("import datos_paciente_limitados", "import pacientes_solo_tarjetas as datos_paciente_limitados"),
            new + "\nunreviewed_side_effect()\n",
            new.replace("from core.clinical_permissions import datos_paciente_limitados\n", "")
                + "\nfrom core.clinical_permissions import datos_paciente_limitados\n",
            new + "\ndef patient_unreviewed_default(value=unreviewed_side_effect()):\n    return value\n",
            new + "\n@unreviewed_decorator\ndef patient_unreviewed_decorated():\n    return []\n"]
        for index, target in enumerate(vectors):
            with self.subTest(vector=index), self.assertRaises(overlay.OverlayError):
                overlay.patch_panel_module(old, old, target)

    def test_unknown_active_panel_module_is_not_replaced_even_if_ast_matches(self):
        name = "crm/mobile_pwa_panels.py"
        write(self.active / name, self.base[name]+b"\n# unreviewed active edit\n")
        before = snapshot(self.active)
        with self.assertRaises(overlay.OverlayError):
            overlay.build_overlay(self.active, self.root, COMMIT)
        self.assertEqual(snapshot(self.active), before)

    def test_view_changes_outside_helper_and_partial_or_ambiguous_template_fail_closed(self):
        with self.assertRaises(overlay.OverlayError):
            overlay.patch_views(source("old"), source("old"), source("new").replace('return "unchanged"', 'return "changed"'))
        name = "crm/templates/crm/agenda_mobile.html"
        for value in (self.base[name].replace(b"line-2\n", b"new-2\n"), self.base[name]*2):
            write(self.active / name, value)
            before = snapshot(self.active)
            with self.assertRaises(overlay.OverlayError):
                overlay.build_overlay(self.active, self.root, COMMIT)
            self.assertEqual(snapshot(self.active), before)

    def test_invalid_payloads_commit_and_missing_files_fail_before_writes(self):
        for value in (None, "branch", "A"*40, "a"*39):
            with self.assertRaises(overlay.OverlayError):
                overlay.build_overlay(self.active, self.root, value)
        self.git.assert_not_called()
        files = overlay.build_overlay(self.active, self.root, COMMIT)
        before = snapshot(self.active)
        for value in ({**files, "../outside.py": b"BAD=1\n"},
                      {**files, "crm/views.py": b"not python source"},
                      {name: content for name, content in files.items() if name != "crm/mobile_pwa_panels.py"}):
            with self.assertRaises(overlay.OverlayError):
                overlay.apply_overlay(self.active, value)
            self.assertEqual(snapshot(self.active), before)


class PatientFixesActualSourceTests(unittest.TestCase):
    def test_observed_active_source_overlay_roundtrip_preserves_private_code(self):
        observed = REPO.parent.parent / "pwa-performance-20261223/dvsolutions/tmp/pwa_doctor_audit_20261223/active_source"
        if not (observed / "crm/views.py").is_file():
            self.skipTest("Optional validated code-only active source clone unavailable")
        base = {name: subprocess.check_output(["git", "-C", str(REPO), "show", f"{overlay.BASE_COMMIT}:{name}"])
                for name in overlay.RUNTIME_FILES}
        target = {name: (REPO / name).read_bytes() for name in overlay.RUNTIME_FILES}
        original = {name: (observed / name).read_bytes() for name in overlay.RUNTIME_FILES}
        with tempfile.TemporaryDirectory(prefix="pwa-patient-actual-") as temporary:
            root = Path(temporary).resolve()
            for name, value in original.items():
                write(root / name, value)
            write(root / "core/private_policy.py", b"PRIVATE_POLICY_UNTOUCHED = True\n")
            with patch.object(overlay, "_git_file", side_effect=lambda repo, commit, name:
                              (base if commit == overlay.BASE_COMMIT else target)[name]):
                files = overlay.build_overlay(root, REPO, COMMIT)
                self.assertEqual(overlay._without_helper(overlay.decode(original["crm/views.py"])),
                                 overlay._without_helper(overlay.decode(files["crm/views.py"])))
                for name in overlay.RUNTIME_FILES[2:]:
                    self.assertEqual(overlay.patch_text(overlay.decode(files[name]), overlay.decode(target[name]),
                        overlay.decode(base[name])), overlay.decode(original[name]))
                overlay.apply_overlay(root, files)
                self.assertEqual(overlay.build_overlay(root, REPO, COMMIT), files)
                self.assertEqual((root / "core/private_policy.py").read_bytes(), b"PRIVATE_POLICY_UNTOUCHED = True\n")
        self.assertEqual({name: (observed / name).read_bytes() for name in overlay.RUNTIME_FILES}, original)


class PatientFixesDeploymentTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="pwa-patient-release-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.live, self.releases, self.backups, self.dropins = [self.root/name for name in ("source", "releases", "backups", "service.d")]
        self.active = self.releases / "previous"
        for path in (self.live, self.active, self.backups, self.dropins):
            path.mkdir(parents=True)
        self.env = self.root / "synthetic.env"
        write(self.env, b"SYNTHETIC_ONLY=1\n")
        self.files = {name: ("# reviewed " + name + "\n").encode() for name in overlay.RUNTIME_FILES}
        for name in self.files:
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
        self.copy = self.mock("copy_release", side_effect=lambda source, dest: shutil.copytree(source, dest))
        self.apply = self.mock("apply_overlay", side_effect=lambda dest, files: [write(dest/name, content) for name, content in files.items()])
        self.check = self.mock("source_check")
        self.activate = self.mock("activate_pwa", return_value=dict.fromkeys(deployment.CHECK_ROUTES, 302))
        self.mock("run", side_effect=AssertionError("No actual process in deployment test"))
        real = deployment.code_snapshot
        self.mock("code_snapshot", side_effect=lambda root: {key.replace("\\", "/"): value for key, value in real(root).items()})
        root = patch.object(deployment.os, "geteuid", return_value=0, create=True)
        root.start()
        self.addCleanup(root.stop)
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

    def test_dry_run_does_not_copy_check_activate_or_create_backups(self):
        before = snapshot(self.active)
        deployment.deploy(COMMIT, dry_run=True)
        self.assertEqual(json.loads(self.output.getvalue())["status"], "REVIEWED_OVERLAY_READY")
        self.copy.assert_not_called()
        self.check.assert_not_called()
        self.activate.assert_not_called()
        self.assertEqual(snapshot(self.active), before)
        self.assertEqual(list(self.backups.iterdir()), [])

    def test_success_preserves_all_14_roots_and_only_changes_four_inactive_files(self):
        before = snapshot(self.active)
        deployment.deploy(COMMIT)
        result = json.loads(self.output.getvalue())
        self.assertEqual(result["status"], "DEPLOY_OK")
        self.assertEqual(set(result["changed_files"]), set(overlay.RUNTIME_FILES))
        for flag in ("migrations", "shared_static_changed", "account_or_permission_change", "web_or_fiscal_logic_changed"):
            self.assertFalse(result[flag])
        candidate = Path(result["release"])
        for name, content in before.items():
            if name not in self.files:
                self.assertEqual((candidate/name).read_bytes(), content)
        self.assertEqual(snapshot(self.active), before)
        self.activate.assert_called_once()

    def test_any_unreviewed_code_root_change_during_copy_blocks_activation(self):
        for number, name in enumerate(deployment.CODE_ROOTS):
            def copy(source, destination):
                shutil.copytree(source, destination)
                write(self.active/name/"private_preserved.py", f"OPERATOR_CHANGE_{number}=True\n".encode())
            self.copy.side_effect = copy
            with self.subTest(root=name), self.assertRaises(deployment.DeploymentError):
                deployment.deploy(COMMIT)
        self.activate.assert_not_called()

    def test_failed_source_check_or_concurrent_pid_change_stops_before_activation(self):
        self.check.side_effect = deployment.DeploymentError("synthetic preflight failed")
        with self.assertRaises(deployment.DeploymentError):
            deployment.deploy(COMMIT)
        self.check.side_effect = lambda *args: self.values.update(MainPID="9876")
        with self.assertRaises(deployment.DeploymentError):
            deployment.deploy(COMMIT)
        self.activate.assert_not_called()
