"""Maintenance activation checks with mocks only; never calls a real service."""
from contextlib import ExitStack, contextmanager, nullcontext
import io
import json
from pathlib import Path
import shutil
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from deploy import deploy_app_day_tap_release as release


class DayTapReleaseTests(unittest.TestCase):
    @contextmanager
    def _deployment_fixture(self, *, already_active=False):
        """Exercise real local snapshots while replacing every service boundary."""
        with tempfile.TemporaryDirectory() as temporary, ExitStack() as patches:
            root = Path(temporary).resolve()
            roots = {name: root / name.lower() for name in ("LIVE", "RELEASES", "BACKUPS", "DROPINS")}
            for directory in roots.values():
                directory.mkdir()
            active = roots["RELEASES"] / "current"
            active.mkdir()
            payload = {name: ("reviewed " + name).encode() for name in release.RUNTIME_FILES}
            for name, desired in payload.items():
                path = active / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(desired if already_active else b"previous template")
            for name in ("core/unchanged.py", "facturacion/unchanged.py", "core/unpublished_device_flags.py"):
                path = active / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("VALUE = 1\n", encoding="utf-8")
            environment = root / "synthetic.env"
            environment.write_text("SYNTHETIC_TEST=1\n", encoding="utf-8")

            def copy_candidate(source, destination):
                shutil.copytree(source, destination)

            def apply_candidate(destination, files, repository):
                self.assertEqual(repository, roots["LIVE"])
                for name, content in files.items():
                    path = destination / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(content)

            real_code_snapshot = release.code_snapshot

            def linux_code_snapshot(directory):
                # The actual deploy is Linux-only; keep its POSIX keys on Windows QA.
                return {name.replace("\\", "/"): digest for name, digest in real_code_snapshot(directory).items()}

            service_values = {
                "WorkingDirectory": str(active), "MainPID": "1234",
                "User": "synthetic-app", "Group": "synthetic-group",
            }
            mocks = SimpleNamespace(
                copy=MagicMock(side_effect=copy_candidate),
                overlay=MagicMock(side_effect=apply_candidate),
                django=MagicMock(),
                activate=MagicMock(),
                run=MagicMock(side_effect=AssertionError("No real subprocess is allowed in this test.")),
            )
            replacements = {
                **roots,
                "ENV_FILE": environment,
                "deployment_lock": MagicMock(return_value=nullcontext()),
                "property_value": MagicMock(side_effect=service_values.__getitem__),
                "process_cwd": MagicMock(return_value=active),
                "state": MagicMock(return_value="active"),
                "healthy": MagicMock(return_value=True),
                "http_status": MagicMock(return_value=302),
                "build_overlay": MagicMock(return_value=payload),
                "code_snapshot": linux_code_snapshot,
                "choose_dropin": MagicMock(return_value=roots["DROPINS"] / "z-app-search-synthetic.conf"),
                "copy_release": mocks.copy,
                "apply_overlay": mocks.overlay,
                "django_day_tap_check": mocks.django,
                "activate_day_tap": mocks.activate,
                "run": mocks.run,
            }
            patches.enter_context(patch.object(release.os, "geteuid", return_value=0, create=True))
            for name, value in replacements.items():
                patches.enter_context(patch.object(release, name, value))
            yield SimpleNamespace(root=root, roots=roots, active=active, payload=payload, mocks=mocks)

    def test_non_root_stops_before_service_access(self):
        with patch.object(release.os, "geteuid", return_value=1, create=True), patch.object(release, "property_value") as service:
            with self.assertRaises(release.DeploymentError):
                release.deploy()
            service.assert_not_called()

    def test_unsafe_directory_stops_before_reading_service(self):
        unsafe = MagicMock()
        unsafe.is_symlink.return_value = True
        with patch.object(release.os, "geteuid", return_value=0, create=True), patch.object(release, "LIVE", unsafe), patch.object(release, "property_value") as service:
            with self.assertRaises(release.DeploymentError):
                release.deploy()
            service.assert_not_called()

    def test_candidate_checks_compile_templates_without_business_requests(self):
        with patch.object(release, "run", return_value="APP_DAY_TAP_RUNTIME_OK") as run:
            release.django_day_tap_check(Path("/safe/copy"), "dvsolutions", "www-data")
            self.assertEqual(run.call_count, 2)
            calls = str(run.call_args_list)
            self.assertIn("--property=WorkingDirectory=" + str(Path("/safe/copy")), run.call_args_list[0].args[1])
            self.assertIn("mobile_calendar_gestures.html", calls)
            self.assertNotIn("mobile_calendar_media.html", calls)
            for slug in ("hospital_mia", "medical_spa", "luque_aestetic", "serviciosmedicos", "outside_clinic"):
                self.assertIn(slug, calls)
            compile(run.call_args_list[1].args[1][-1], "<day-tap-runtime-check>", "exec")
            for forbidden in ("migrate", "collectstatic", ".save(", "RequestFactory", "Client("):
                self.assertNotIn(forbidden, calls)

    def test_real_fragment_renders_for_four_clinics_and_empty_outside_without_database(self):
        from django.template import Context, Engine

        repository = Path(__file__).resolve().parent.parent
        template = Engine(dirs=[repository / "crm/templates"]).get_template("crm/mobile_calendar_gestures.html")
        for slug in ("hospital_mia", "medical_spa", "luque_aestetic", "serviciosmedicos"):
            with self.subTest(company=slug):
                rendered = template.render(Context({"empresa": SimpleNamespace(slug=slug)}))
                self.assertIn('id="mobileCalendarGestures"', rendered)
        for slug in ("outside_clinic", "", "hospital_mia_fake"):
            with self.subTest(outside_company=slug):
                self.assertEqual(template.render(Context({"empresa": SimpleNamespace(slug=slug)})).strip(), "")

    def test_all_eight_app_and_web_routes_unchanged_after_activation(self):
        routes = {path: 302 for path in release.CHECK_ROUTES}
        self.assertEqual(len(routes), 8)
        with patch.object(release, "activate") as activate, patch.object(release, "http_status", return_value=302) as status:
            self.assertEqual(release.activate_day_tap(Path("/new"), Path("/old"), Path("/unused"), "active", 405, routes), routes)
            self.assertEqual(status.call_count, 8)
            self.assertEqual(activate.call_args.kwargs["commit"], release.FIX_COMMIT)

    def test_route_failure_restores_only_own_override(self):
        with tempfile.TemporaryDirectory() as temp:
            dropin = Path(temp) / "own.conf"
            dropin.write_text(f"# Commit {release.FIX_COMMIT}\n[Service]\nWorkingDirectory={Path('/new')}\n", encoding="utf-8")
            other = Path(temp) / "other.conf"
            other.write_text("preserve", encoding="utf-8")
            with patch.object(release, "activate"), patch.object(release, "http_status", return_value=500), patch.object(release, "run") as run, patch.object(release, "healthy", return_value=True), patch.object(release, "property_value", return_value="/old"):
                with self.assertRaisesRegex(release.DeploymentError, "restaurada: True"):
                    release.activate_day_tap(Path("/new"), Path("/old"), dropin, "active", 405, {p: 302 for p in release.CHECK_ROUTES})
                self.assertFalse(dropin.exists())
                self.assertEqual(other.read_text(), "preserve")
                self.assertEqual(run.call_count, 2)

    def test_concurrent_override_change_is_not_removed(self):
        with tempfile.TemporaryDirectory() as temp:
            dropin = Path(temp) / "own.conf"
            dropin.write_text("another deployment", encoding="utf-8")
            with patch.object(release, "activate"), patch.object(release, "http_status", return_value=500), patch.object(release, "run") as run:
                with self.assertRaisesRegex(release.DeploymentError, "override cambio"):
                    release.activate_day_tap(Path("/new"), Path("/old"), dropin, "active", 405, {p: 302 for p in release.CHECK_ROUTES})
                run.assert_not_called()
                self.assertTrue(dropin.exists())

    def test_already_active_does_not_copy_backup_or_restart(self):
        with self._deployment_fixture(already_active=True) as fixture, patch("sys.stdout", new_callable=io.StringIO) as output:
            original_code = release.code_snapshot(fixture.active)
            release.deploy()
            result = json.loads(output.getvalue())
            self.assertEqual(result["status"], "ALREADY_ACTIVE")
            self.assertEqual(result["release"], str(fixture.active))
            self.assertEqual(result["app_day_tap_commit"], release.FIX_COMMIT)
            fixture.mocks.copy.assert_not_called()
            fixture.mocks.overlay.assert_not_called()
            fixture.mocks.django.assert_not_called()
            fixture.mocks.activate.assert_not_called()
            fixture.mocks.run.assert_not_called()
            self.assertEqual(release.code_snapshot(fixture.active), original_code)
            self.assertEqual(list(fixture.roots["RELEASES"].iterdir()), [fixture.active])
            self.assertEqual(list(fixture.roots["BACKUPS"].iterdir()), [])
            self.assertEqual(list(fixture.roots["DROPINS"].iterdir()), [])

    def test_concurrent_active_code_change_during_copy_stops_before_preflight(self):
        with self._deployment_fixture() as fixture:
            def copy_then_change_active(source, destination):
                shutil.copytree(source, destination)
                (fixture.active / "core/unchanged.py").write_text("VALUE = 2\n", encoding="utf-8")

            fixture.mocks.copy.side_effect = copy_then_change_active
            with self.assertRaisesRegex(release.DeploymentError, "codigo activo cambio durante la copia"):
                release.deploy()
            fixture.mocks.copy.assert_called_once()
            fixture.mocks.overlay.assert_not_called()
            fixture.mocks.django.assert_not_called()
            fixture.mocks.activate.assert_not_called()
            fixture.mocks.run.assert_not_called()
            self.assertEqual((fixture.active / "core/unchanged.py").read_text(encoding="utf-8"), "VALUE = 2\n")
            self.assertEqual(list(fixture.roots["BACKUPS"].iterdir()), [])

    def test_candidate_change_outside_single_template_cannot_activate(self):
        with self._deployment_fixture() as fixture:
            original_code = release.code_snapshot(fixture.active)

            def mutate_candidate(candidate, user, group):
                (candidate / "facturacion/unchanged.py").write_text("VALUE = 99\n", encoding="utf-8")

            fixture.mocks.django.side_effect = mutate_candidate
            with self.assertRaisesRegex(release.DeploymentError, "fuera del template"):
                release.deploy()
            fixture.mocks.copy.assert_called_once()
            fixture.mocks.overlay.assert_called_once()
            fixture.mocks.django.assert_called_once()
            fixture.mocks.activate.assert_not_called()
            fixture.mocks.run.assert_not_called()
            self.assertEqual(release.code_snapshot(fixture.active), original_code)
            self.assertEqual(list(fixture.roots["BACKUPS"].iterdir()), [])
            self.assertEqual(list(fixture.roots["DROPINS"].iterdir()), [])

    def test_failed_django_preflight_never_activates_or_changes_active_code(self):
        with self._deployment_fixture() as fixture:
            original_code = release.code_snapshot(fixture.active)
            fixture.mocks.django.side_effect = release.DeploymentError("synthetic Django preflight failure")
            with self.assertRaisesRegex(release.DeploymentError, "synthetic Django preflight failure"):
                release.deploy()
            fixture.mocks.copy.assert_called_once()
            fixture.mocks.overlay.assert_called_once()
            fixture.mocks.django.assert_called_once()
            fixture.mocks.activate.assert_not_called()
            fixture.mocks.run.assert_not_called()
            self.assertEqual(release.code_snapshot(fixture.active), original_code)
            self.assertEqual(list(fixture.roots["BACKUPS"].iterdir()), [])
            self.assertEqual(list(fixture.roots["DROPINS"].iterdir()), [])

    def test_active_code_change_after_preflight_stops_before_activation(self):
        with self._deployment_fixture() as fixture:
            def change_active_after_preflight(candidate, user, group):
                (fixture.active / "core/unchanged.py").write_text("VALUE = 3\n", encoding="utf-8")

            fixture.mocks.django.side_effect = change_active_after_preflight
            with self.assertRaisesRegex(release.DeploymentError, "version activa cambio"):
                release.deploy()
            fixture.mocks.copy.assert_called_once()
            fixture.mocks.overlay.assert_called_once()
            fixture.mocks.django.assert_called_once()
            fixture.mocks.activate.assert_not_called()
            fixture.mocks.run.assert_not_called()
            self.assertEqual((fixture.active / "core/unchanged.py").read_text(encoding="utf-8"), "VALUE = 3\n")
            self.assertEqual(list(fixture.roots["BACKUPS"].iterdir()), [])
            self.assertEqual(list(fixture.roots["DROPINS"].iterdir()), [])


    def test_successful_deploy_preserves_active_only_code_and_one_template_manifest(self):
        with self._deployment_fixture() as fixture, patch("sys.stdout", new_callable=io.StringIO) as output:
            original_code = release.code_snapshot(fixture.active)
            fixture.mocks.activate.return_value = {path: 302 for path in release.CHECK_ROUTES}
            release.deploy()
            result = json.loads(output.getvalue())
            self.assertEqual(result["status"], "DEPLOY_OK")
            self.assertEqual(result["changed_files"], ["crm/templates/crm/mobile_calendar_gestures.html"])
            self.assertFalse(result["migrations"])
            self.assertFalse(result["shared_static_changed"])
            candidate = Path(result["release"])
            self.assertNotEqual(candidate, fixture.active)
            self.assertEqual(release.code_snapshot(fixture.active), original_code)
            for name in ("core/unchanged.py", "facturacion/unchanged.py", "core/unpublished_device_flags.py"):
                self.assertEqual((candidate / name).read_bytes(), (fixture.active / name).read_bytes())
            fixture.mocks.copy.assert_called_once_with(fixture.active, candidate)
            fixture.mocks.overlay.assert_called_once_with(candidate, fixture.payload, fixture.roots["LIVE"])
            fixture.mocks.django.assert_called_once()
            fixture.mocks.activate.assert_called_once()
            fixture.mocks.run.assert_not_called()
            self.assertEqual(result["app_routes"], {path: 302 for path in release.CHECK_ROUTES})
            backup = Path(result["backup"])
            manifest = json.loads((backup / "deployment.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["previous_release"], str(fixture.active))
            self.assertEqual(manifest["changed_files"], result["changed_files"])
            for name in fixture.payload:
                self.assertEqual((backup / name).read_bytes(), (fixture.active / name).read_bytes())


if __name__ == "__main__":
    unittest.main()
