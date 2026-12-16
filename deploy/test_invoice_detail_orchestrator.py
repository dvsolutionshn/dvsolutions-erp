"""Pruebas del orquestador sin SSH, systemd ni servicios reales."""

from contextlib import nullcontext
import json
from pathlib import Path
import shutil
import stat
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from deploy import deploy_invoice_detail_release as deployment


class InvoiceDetailContractTests(unittest.TestCase):
    def test_windows_stops_before_discovery_or_writes(self):
        with patch.object(deployment, "os", SimpleNamespace()), \
             patch.object(deployment, "resolve_ref") as resolve, \
             patch.object(deployment, "copy_release") as copy, \
             patch.object(deployment, "atomic_write") as write:
            with self.assertRaises(deployment.DeploymentError):
                deployment.main()
            resolve.assert_not_called()
            copy.assert_not_called()
            write.assert_not_called()

    def test_non_root_stops_before_discovery_or_writes(self):
        with patch.object(deployment.os, "geteuid", return_value=1000, create=True), \
             patch.object(deployment, "resolve_ref") as resolve, \
             patch.object(deployment, "atomic_write") as write:
            with self.assertRaises(deployment.DeploymentError):
                deployment.main()
            resolve.assert_not_called()
            write.assert_not_called()

    def test_invalid_publication_paths_stop_before_discovery(self):
        cases = (
            {"release_prefix": "../outside"},
            {"css_source": "outside.css"},
            {"css_source": "facturacion/static/../outside.css"},
            {"css_source": "facturacion/static/\\outside.css"},
        )
        for options in cases:
            with self.subTest(options=options), \
                 patch.object(deployment.os, "geteuid", return_value=0, create=True), \
                 patch.object(deployment, "resolve_ref") as resolve:
                with self.assertRaises(deployment.DeploymentError):
                    deployment.main(**options)
                resolve.assert_not_called()

    def test_service_check_verifies_all_four_origins_and_marker(self):
        release = Path("/safe/inactive-release")
        with patch.object(deployment, "run", return_value="DETALLE_FACTURA_RUNTIME_OK") as run:
            deployment.service_check(release, "app-user", "app-group")
        self.assertEqual(run.call_count, 2)
        first, second = [call.args[1] for call in run.call_args_list]
        self.assertEqual(first[-2:], ["manage.py", "check"])
        self.assertIn("--property=WorkingDirectory=" + str(release), second)
        self.assertIn("--property=User=app-user", second)
        self.assertIn("--property=Group=app-group", second)
        code = second[-1]
        for source in (deployment.VIEWS, deployment.HELPER, deployment.TEMPLATE, deployment.CSS):
            self.assertIn(repr(source), code)
        self.assertIn("get_template(", code)
        self.assertIn("find(", code)
        self.assertIn("callable(historial_documento.preparar_historial_documento)", code)
        self.assertNotIn("migrate", str(run.call_args_list))
        self.assertNotIn("collectstatic", str(run.call_args_list))

    def test_service_check_requires_runtime_marker(self):
        with patch.object(deployment, "run", return_value="System check identified no issues"):
            with self.assertRaisesRegex(deployment.DeploymentError, "origen"):
                deployment.service_check(Path("/safe/copy"), "app", "group")


class InvoiceDetailReleaseCopyTests(unittest.TestCase):
    def test_only_root_gunicorn_socket_is_omitted_without_touching_it(self):
        active, release = Path('/synthetic/active'), Path('/synthetic/copy')
        with patch.object(deployment.shutil, 'copytree') as copy, \
             patch.object(deployment.os, 'walk', return_value=[]), \
             patch.object(Path, 'is_symlink', return_value=True), \
             patch.object(Path, 'resolve', return_value=Path('/synthetic/shared')), \
             patch.object(Path, 'lstat', return_value=SimpleNamespace(st_mode=stat.S_IFSOCK)) as lstat, \
             patch.object(Path, 'unlink') as unlink:
            deployment.copy_release(active, release)
            ignore = copy.call_args.kwargs['ignore']
            self.assertEqual(ignore(active, ['gunicorn.ctl', 'other.ctl', '.git', '__pycache__', 'old.pyc', 'views.py']),
                             {'gunicorn.ctl', '.git', '__pycache__', 'old.pyc'})
            self.assertEqual(ignore(active / 'nested', ['gunicorn.ctl', 'other.ctl']), set())
            self.assertEqual(lstat.call_count, 1)
            unlink.assert_not_called()
        self.assertTrue(copy.call_args.kwargs['symlinks'])
        self.assertIs(copy.call_args.kwargs['copy_function'], deployment.copy_owned)

    def test_same_root_name_is_kept_for_regular_files_and_symlinks(self):
        active, release = Path('/synthetic/active'), Path('/synthetic/copy')
        for mode in (stat.S_IFREG | 0o644, stat.S_IFLNK | 0o777):
            with self.subTest(mode=mode), \
                 patch.object(deployment.shutil, 'copytree') as copy, \
                 patch.object(deployment.os, 'walk', return_value=[]), \
                 patch.object(Path, 'is_symlink', return_value=True), \
                 patch.object(Path, 'resolve', return_value=Path('/synthetic/shared')), \
                 patch.object(Path, 'lstat', return_value=SimpleNamespace(st_mode=mode)):
                deployment.copy_release(active, release)
                self.assertEqual(copy.call_args.kwargs['ignore'](active, ['gunicorn.ctl']), set())

    def test_directory_ownership_and_nonfollowing_shared_links_are_preserved(self):
        active, release = Path('/synthetic/active'), Path('/synthetic/copy')
        with patch.object(deployment.shutil, 'copytree'), \
             patch.object(deployment.os, 'walk', return_value=[(str(release), [], []), (str(release / 'facturacion'), [], [])]) as walk, \
             patch.object(Path, 'stat', return_value=SimpleNamespace(st_uid=123, st_gid=456)), \
             patch.object(Path, 'is_symlink', return_value=True), \
             patch.object(Path, 'resolve', return_value=Path('/synthetic/shared')), \
             patch.object(deployment.os, 'chown', create=True) as chown:
            deployment.copy_release(active, release)
        walk.assert_called_once_with(release, followlinks=False)
        self.assertEqual([call.args[0] for call in chown.call_args_list], [release, release / 'facturacion'])
        for call in chown.call_args_list:
            self.assertEqual(call.args[1:], (123, 456))
            self.assertEqual(call.kwargs, {'follow_symlinks': False})

    def test_regular_file_is_really_copied_and_active_file_is_unchanged(self):
        with tempfile.TemporaryDirectory(prefix='invoice-copy-regular-') as temporary:
            active, release = Path(temporary) / 'active', Path(temporary) / 'copy'
            active.mkdir()
            (active / 'gunicorn.ctl').write_bytes(b'REGULAR FILE TO PRESERVE')
            with patch.object(deployment.os, 'chown', create=True):
                # La copia debe rechazar la ausencia de los enlaces compartidos.
                with self.assertRaisesRegex(deployment.DeploymentError, 'enlace compartido .venv'):
                    deployment.copy_release(active, release)
            self.assertEqual((release / 'gunicorn.ctl').read_bytes(), b'REGULAR FILE TO PRESERVE')
            self.assertEqual((active / 'gunicorn.ctl').read_bytes(), b'REGULAR FILE TO PRESERVE')

    def test_each_shared_link_must_remain_a_link_to_the_original_target(self):
        active, release = Path('/synthetic/active'), Path('/synthetic/copy')
        for name in ('.venv', 'media', 'staticfiles'):
            for mismatch in (False, True):
                with self.subTest(name=name, mismatch=mismatch), \
                     patch.object(deployment.shutil, 'copytree'), \
                     patch.object(deployment.os, 'walk', return_value=[]), \
                     patch.object(Path, 'is_symlink', autospec=True,
                                  side_effect=lambda path: mismatch or path != release / name), \
                     patch.object(Path, 'resolve', autospec=True,
                                  side_effect=lambda path: Path('/synthetic/other') if mismatch and path == release / name else Path('/synthetic/shared')):
                    with self.assertRaisesRegex(deployment.DeploymentError, 'enlace compartido ' + name):
                        deployment.copy_release(active, release)


class InvoiceDetailOrchestrationTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="invoice-detail-test-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.live = self.root / "source"
        self.releases = self.root / "releases"
        self.active = self.releases / "previous-release"
        self.backups = self.root / "backups"
        self.dropins = self.root / "service.d"
        self.shared = self.live / "staticfiles"
        for path in (self.active / "staticfiles", self.shared / "facturacion", self.backups, self.dropins):
            path.mkdir(parents=True)
        self.env = self.root / "environment-placeholder"
        self.env.write_bytes(b"SYNTHETIC_TEST=1\n")
        self.old_dropin = self.dropins / "10-existing.conf"
        self.old_dropin.write_bytes(b"EXISTING_OVERRIDE\n")
        self.asset = self.shared / "facturacion/factura_detalle.css"
        self.commit = "a" * 40
        self.files = {name: ("approved " + name).encode() for name in (
            deployment.VIEWS, deployment.TEMPLATE, deployment.HELPER, deployment.CSS,
        )}
        self.write(self.active / deployment.VIEWS, b"previous views")
        self.write(self.active / deployment.TEMPLATE, b"previous template")
        self.write(self.active / "crm/views.py", b"PRESERVE_CRM")
        self.write(self.active / "facturacion/unrelated.py", b"PRESERVE_ACCOUNTING")
        self.baseline = self.snapshot(self.active)
        self.values = {"WorkingDirectory": str(self.active), "MainPID": "123", "User": "app", "Group": "app"}
        for name, value in (("LIVE", self.live), ("RELEASES", self.releases), ("BACKUPS", self.backups), ("DROPINS", self.dropins), ("ENV_FILE", self.env)):
            self.mock(name, value)
        self.mock("resolve_ref", return_value=self.commit)
        self.mock("deployment_lock", return_value=nullcontext())
        self.mock("property_value", side_effect=lambda name: self.values[name])
        self.mock("process_cwd", return_value=self.active)
        self.mock("healthy", return_value=True)
        self.mock("state", return_value="active")
        self.mock("http_status", side_effect=lambda path: 405 if "whatsapp" in path else 302)
        self.mock("build_overlay", return_value=self.files)
        self.mock("code_snapshot", side_effect=self.snapshot)
        self.copy = self.mock("copy_release", side_effect=shutil.copytree)
        self.writer = self.mock("atomic_write", side_effect=lambda path, data, *args: self.write(path, data))
        self.check = self.mock("service_check")
        self.chosen = self.dropins / "99-app-search-test.conf"
        self.own_dropin = self.dropins / "99-factura-detalle-test.conf"
        self.mock("choose_dropin", return_value=self.chosen)
        self.activation = self.mock("activate", side_effect=self.activate)
        self.run = self.mock("run", side_effect=self.run_command)
        self.events = self.mock("event")
        self.response = MagicMock()
        self.response.status = 200
        self.response.read.return_value = self.files[deployment.CSS]
        self.response.__enter__.return_value = self.response
        self.mock("urlopen", return_value=self.response)
        uid = patch.object(deployment.os, "geteuid", return_value=0, create=True)
        uid.start()
        self.addCleanup(uid.stop)
        accounts = patch.dict("sys.modules", {
            "pwd": SimpleNamespace(getpwnam=lambda user: SimpleNamespace(pw_uid=123)),
            "grp": SimpleNamespace(getgrnam=lambda group: SimpleNamespace(gr_gid=123)),
        })
        accounts.start()
        self.addCleanup(accounts.stop)
        original_resolve = Path.resolve

        def resolve(path, strict=False):
            if path == self.active / "staticfiles":
                return self.shared
            return original_resolve(path, strict=strict)

        resolver = patch.object(Path, "resolve", resolve)
        resolver.start()
        self.addCleanup(resolver.stop)

    def mock(self, name, *args, **kwargs):
        context = patch.object(deployment, name, *args, **kwargs)
        result = context.start()
        self.addCleanup(context.stop)
        return result

    @staticmethod
    def write(path, content):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)

    @staticmethod
    def snapshot(root):
        return {path.relative_to(root).as_posix(): deployment.digest(path.read_bytes())
                for path in root.rglob("*") if path.is_file() and path.suffix in {".py", ".html", ".css"}}

    def activate(self, release, dropin, *args, **kwargs):
        dropin.write_text(f"# Commit {self.commit}\n[Service]\nWorkingDirectory={release}\n", encoding="utf-8")
        self.values["WorkingDirectory"] = str(release)
        self.values["MainPID"] = "456"

    def run_command(self, title, command):
        if command[:2] == ["systemctl", "restart"]:
            self.values["WorkingDirectory"] = str(self.active)
            self.values["MainPID"] = "123"
        return ""

    def test_success_changes_only_four_approved_files_and_shared_css(self):
        deployment.main("approved-ref")
        self.copy.assert_called_once()
        release = Path(self.values["WorkingDirectory"])
        after = self.snapshot(release)
        changed = {name for name in after if after[name] != self.baseline.get(name)}
        self.assertEqual(changed, set(self.files))
        self.assertEqual(self.snapshot(self.active), self.baseline)
        self.assertEqual(self.asset.read_bytes(), self.files[deployment.CSS])
        self.assertEqual(self.old_dropin.read_bytes(), b"EXISTING_OVERRIDE\n")
        self.assertTrue(self.own_dropin.is_file())
        self.run.assert_not_called()
        self.check.assert_called_once_with(release, "app", "app")
        manifest = json.loads(next(self.backups.glob("*/deployment.json")).read_text())
        self.assertEqual(manifest["changed_files"], sorted(self.files))
        self.assertFalse(manifest["migrations"])
        self.assertFalse(manifest["global_collectstatic"])

    def test_public_css_failure_rolls_back_only_own_override_and_removes_new_css(self):
        self.response.read.return_value = b"unexpected CSS"
        with self.assertRaisesRegex(deployment.DeploymentError, "CSS publico"):
            deployment.main()
        self.assertEqual(self.values["WorkingDirectory"], str(self.active))
        self.assertEqual(self.snapshot(self.active), self.baseline)
        self.assertFalse(self.own_dropin.exists())
        self.assertFalse(self.asset.exists())
        self.assertEqual(self.old_dropin.read_bytes(), b"EXISTING_OVERRIDE\n")
        self.assertEqual([call.args[1] for call in self.run.call_args_list], [
            ["systemctl", "daemon-reload"], ["systemctl", "restart", deployment.WEB],
        ])

    def test_rollback_restores_existing_reviewed_css(self):
        self.asset.write_bytes(self.files[deployment.CSS])
        self.response.status = 500
        with self.assertRaisesRegex(deployment.DeploymentError, "CSS publico"):
            deployment.main()
        self.assertEqual(self.asset.read_bytes(), self.files[deployment.CSS])
        writes = [call for call in self.writer.call_args_list if call.args[0] == self.asset]
        self.assertEqual(len(writes), 2)
        self.assertFalse(self.own_dropin.exists())
        self.assertTrue(self.old_dropin.is_file())

    def test_css_is_restored_even_when_rollback_restart_fails(self):
        self.asset.write_bytes(self.files[deployment.CSS])
        self.response.status = 500

        def failed_restart(title, command):
            if command[:2] == ["systemctl", "restart"]:
                raise deployment.DeploymentError("simulated restart failure")
            return ""

        self.run.side_effect = failed_restart
        with self.assertRaisesRegex(deployment.DeploymentError, "restart failure"):
            deployment.main()
        writes = [call for call in self.writer.call_args_list if call.args[0] == self.asset]
        self.assertEqual(len(writes), 2)
        self.assertEqual(self.asset.read_bytes(), self.files[deployment.CSS])
        self.assertFalse(self.own_dropin.exists())
        self.assertEqual(self.old_dropin.read_bytes(), b"EXISTING_OVERRIDE\n")

    def test_unreviewed_shared_css_refuses_before_release_copy(self):
        self.asset.write_bytes(b"unreviewed existing CSS")
        with self.assertRaisesRegex(deployment.DeploymentError, "cambios no revisados"):
            deployment.main()
        self.copy.assert_not_called()
        self.activation.assert_not_called()
        self.writer.assert_not_called()
        self.assertEqual(self.asset.read_bytes(), b"unreviewed existing CSS")

    def prepare_list_profile(self):
        template = "facturacion/templates/facturacion/facturas_premium.html"
        css = "facturacion/static/facturacion/facturas_lista.css"
        self.write(self.active / template, b"PREVIOUS_LIST_TEMPLATE")
        (self.active / css).parent.mkdir(parents=True, exist_ok=True)
        self.baseline = self.snapshot(self.active)
        self.detail_asset = self.asset
        self.detail_asset.write_bytes(b"PRESERVE_DETAIL_CSS")
        self.asset = self.shared / "facturacion/facturas_lista.css"
        self.own_dropin = self.dropins / "99-facturas-lista-test.conf"
        files = {template: b"REVIEWED_LIST_TEMPLATE", css: b"REVIEWED_LIST_CSS"}
        self.response.read.return_value = files[css]
        builder, checker = MagicMock(return_value=files), MagicMock()
        options = dict(build_files=builder, check_runtime=checker, css_source=css,
                       release_prefix="facturas-lista", check_paths=("/amkt/dashboard/facturacion/facturas/",))
        return files, options

    def test_list_profile_publishes_only_two_files_and_its_own_css(self):
        files, options = self.prepare_list_profile()
        deployment.main("list-approved-ref", **options)
        release = Path(self.values["WorkingDirectory"])
        changed = {name for name, digest in self.snapshot(release).items() if digest != self.baseline.get(name)}
        self.assertEqual(changed, set(files))
        self.assertEqual(self.snapshot(self.active), self.baseline)
        self.assertTrue(release.name.startswith("facturas-lista-"))
        self.assertEqual(self.asset.read_bytes(), files[options["css_source"]])
        self.assertEqual(self.detail_asset.read_bytes(), b"PRESERVE_DETAIL_CSS")
        self.assertTrue(self.own_dropin.is_file())
        options["check_runtime"].assert_called_once_with(release, "app", "app")
        self.check.assert_not_called()
        deployment.urlopen.assert_called_once_with("https://dvsolutionshn.com/static/facturacion/facturas_lista.css?v=20261211", timeout=20)
        manifest = json.loads(next(self.backups.glob("*/deployment.json")).read_text())
        self.assertEqual(manifest["changed_files"], sorted(files))
        self.assertEqual(manifest["shared_static_files"], ["facturacion/facturas_lista.css"])

    def test_list_profile_failure_restores_service_and_preserves_detail_css(self):
        _, options = self.prepare_list_profile()
        self.response.read.return_value = b"UNEXPECTED_PUBLIC_CSS"
        with self.assertRaisesRegex(deployment.DeploymentError, "CSS publico"):
            deployment.main(**options)
        self.assertEqual(self.values["WorkingDirectory"], str(self.active))
        self.assertEqual(self.snapshot(self.active), self.baseline)
        self.assertFalse(self.own_dropin.exists())
        self.assertTrue(self.old_dropin.is_file())
        self.assertFalse(self.asset.exists())
        self.assertEqual(self.detail_asset.read_bytes(), b"PRESERVE_DETAIL_CSS")


if __name__ == "__main__":
    unittest.main()
