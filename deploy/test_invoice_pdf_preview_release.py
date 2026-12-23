"""Pruebas locales puras: sin Django, red, SSH ni servicios reales."""
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from deploy import deploy_invoice_pdf_preview_release as deployment
from deploy import invoice_pdf_preview_overlay as overlay


class InvoicePdfPreviewManifestTests(unittest.TestCase):
    def test_reviewed_repository_files_and_base_match_pinned_manifest(self):
        repo = Path(__file__).resolve().parents[1]
        self.assertEqual(
            overlay.digest(overlay._git_file(repo, overlay.BASE_REF, overlay.TEMPLATE)),
            overlay.BASE_TEMPLATE_HASH,
        )
        overlay.validate_target({name: (repo / name).read_bytes() for name in overlay.RUNTIME_FILES})

    def test_popup_behavior_and_payment_markup_are_identical_to_reviewed_baseline(self):
        repo = Path(__file__).resolve().parents[1]
        baseline = overlay._git_file(repo, overlay.BASE_REF, overlay.TEMPLATE).replace(b'\r\n', b'\n')
        approved = (repo / overlay.TEMPLATE).read_bytes().replace(b'\r\n', b'\n')
        marker = b'{% block extra_js %}'
        self.assertEqual(baseline.count(marker), 1)
        self.assertEqual(approved.count(marker), 1)
        self.assertEqual(baseline.split(marker, 1)[1], approved.split(marker, 1)[1])
        payment = b'<div class="erp-preview-modal erp-payment-modal" id="paymentModal"'
        self.assertEqual(baseline.count(payment), 1)
        self.assertEqual(approved.count(payment), 1)
        self.assertEqual(baseline.split(payment, 1)[1], approved.split(payment, 1)[1])


class InvoicePdfPreviewOverlayTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='invoice-pdf-preview-overlay-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.baseline = b'<section>Previous PDF preview</section>\n'
        self.blobs = {
            overlay.TEMPLATE: b'<section>Reviewed PDF preview</section>\n',
            overlay.CSS: b'#pdfPreviewModal { color: navy; }\n',
        }
        patches = (
            patch.object(overlay, 'BASE_TEMPLATE_HASH', overlay.digest(self.baseline)),
            patch.dict(overlay.TARGET_HASHES, {name: overlay.digest(data) for name, data in self.blobs.items()}, clear=True),
            patch.object(overlay, '_git_file', side_effect=lambda repo, ref, name: self.blobs[name]),
        )
        for context in patches:
            context.start()
            self.addCleanup(context.stop)
        self.active = self.make_release('active')

    def make_release(self, name):
        directory = self.root / name
        directory.mkdir()
        for relative in overlay.RUNTIME_FILES:
            (directory / relative).parent.mkdir(parents=True, exist_ok=True)
        (directory / overlay.TEMPLATE).write_bytes(self.baseline)
        (directory / 'keep-runtime.py').write_bytes(b'KEEP_RUNTIME_PATCH = True\n')
        for relative in (
            'facturacion/templates/facturacion/facturas_premium.html',
            'facturacion/static/facturacion/facturas_lista.css',
            'facturacion/static/facturacion/facturas_acciones.js',
            'facturacion/templates/facturacion/crear_factura_premium.html',
            'facturacion/static/facturacion/factura_formulario.css',
            'facturacion/templates/facturacion/factura_pdf.html',
            'facturacion/templates/facturacion/factura_pdf_ejecutiva_amkt.html',
            'facturacion/templates/facturacion/factura_pdf_alternativa.html',
            'facturacion/templates/facturacion/factura_pdf_notas_extensas.html',
            'facturacion/templates/facturacion/factura_pdf_independiente.html',
            'facturacion/templates/facturacion/factura_pdf_termica_80mm.html',
            'facturacion/views.py',
        ):
            (directory / relative).write_bytes(b'PRESERVE_OTHER_INVOICE_INTERFACE\n')
        return directory

    @staticmethod
    def snapshot(root):
        return {path.relative_to(root).as_posix(): path.read_bytes() for path in root.rglob('*') if path.is_file()}

    def test_build_reads_exactly_two_git_files_without_writing_release(self):
        before = self.snapshot(self.active)
        files = overlay.build_overlay(self.active, self.root, 'a' * 40)
        self.assertEqual(files, self.blobs)
        self.assertEqual(self.snapshot(self.active), before)
        self.assertEqual(overlay._git_file.call_count, 2)
        self.assertEqual(
            [call.args for call in overlay._git_file.call_args_list],
            [(self.root, 'a' * 40, name) for name in overlay.RUNTIME_FILES],
        )

    def test_apply_changes_only_approved_copy_paths_and_is_idempotent(self):
        before = self.snapshot(self.active)
        destination = self.make_release('copy')
        old_copy = self.snapshot(destination)
        files = overlay.build_overlay(self.active, self.root, 'approved')
        overlay.apply_overlay(destination, files, self.root, 'approved')
        overlay.apply_overlay(destination, files, self.root, 'approved')
        after = self.snapshot(destination)
        changed = {name for name in after if after[name] != old_copy.get(name)}
        self.assertEqual(changed, set(overlay.RUNTIME_FILES))
        self.assertEqual(overlay.build_overlay(destination, self.root, 'approved'), files)
        self.assertEqual(self.snapshot(self.active), before)
        self.assertEqual(after['keep-runtime.py'], old_copy['keep-runtime.py'])
        self.assertEqual(set(after), set(old_copy) | set(overlay.RUNTIME_FILES))
        for name, data in old_copy.items():
            if name not in overlay.RUNTIME_FILES:
                self.assertEqual(after[name], data, name)

    def test_crlf_is_the_only_normalized_difference(self):
        template = self.active / overlay.TEMPLATE
        template.write_bytes(self.baseline.replace(b'\n', b'\r\n'))
        self.assertEqual(overlay.build_overlay(self.active, self.root, 'approved'), self.blobs)
        for name, data in self.blobs.items():
            (self.active / name).write_bytes(data.replace(b'\n', b'\r\n'))
        self.assertEqual(overlay.build_overlay(self.active, self.root, 'approved'), self.blobs)
        self.assertNotEqual(overlay.digest(b'x\n'), overlay.digest(b'x'))
        self.assertNotEqual(overlay.digest(b'x\n'), overlay.digest(b' x\n'))

    def test_modified_git_payload_is_rejected_before_writes(self):
        for name in overlay.RUNTIME_FILES:
            original = self.blobs[name]
            self.blobs[name] += b'UNREVIEWED\n'
            try:
                before = self.snapshot(self.active)
                with self.subTest(name=name), self.assertRaisesRegex(overlay.OverlayError, 'aprobado'):
                    overlay.build_overlay(self.active, self.root, 'unreviewed')
                self.assertEqual(self.snapshot(self.active), before)
            finally:
                self.blobs[name] = original

    def test_missing_manifest_entry_fails_closed(self):
        for name in overlay.RUNTIME_FILES:
            expected = overlay.TARGET_HASHES.pop(name)
            try:
                with self.subTest(name=name), self.assertRaisesRegex(overlay.OverlayError, 'manifiesto'):
                    overlay.build_overlay(self.active, self.root)
            finally:
                overlay.TARGET_HASHES[name] = expected

    def test_unknown_template_and_existing_css_are_rejected_unchanged(self):
        for index, name in enumerate(overlay.RUNTIME_FILES):
            destination = self.make_release(f'unknown-{index}')
            (destination / name).write_bytes(b'CUSTOM_RUNTIME_CONTENT\n')
            before = self.snapshot(destination)
            with self.subTest(name=name), self.assertRaisesRegex(overlay.OverlayError, 'no revisados'):
                overlay.build_overlay(destination, self.root)
            self.assertEqual(self.snapshot(destination), before)

    def test_concurrent_changes_are_rejected_before_any_copy_write(self):
        files = overlay.build_overlay(self.active, self.root)
        for index, name in enumerate(overlay.RUNTIME_FILES):
            destination = self.make_release(f'concurrent-{index}')
            (destination / name).write_bytes(b'OPERATOR_PATCH\n')
            before = self.snapshot(destination)
            with self.subTest(name=name), self.assertRaises(overlay.OverlayError):
                overlay.apply_overlay(destination, files, self.root)
            self.assertEqual(self.snapshot(destination), before)

    def test_apply_rejects_extra_paths_and_non_bytes_without_writes(self):
        files = overlay.build_overlay(self.active, self.root)
        before = self.snapshot(self.active)
        for path in ('../outside.py', '/outside.py', 'C:/outside.py', 'facturacion/views.py', 'tmp/leak.txt'):
            with self.subTest(path=path), self.assertRaisesRegex(overlay.OverlayError, 'exactamente dos'):
                overlay.apply_overlay(self.active, {**files, path: b'UNREVIEWED'}, self.root)
        for data in ('text', b'', None):
            with self.subTest(data=data), self.assertRaises(overlay.OverlayError):
                overlay.apply_overlay(self.active, {**files, overlay.CSS: data}, self.root)
        self.assertEqual(self.snapshot(self.active), before)

    def test_root_and_every_code_symlink_component_are_rejected(self):
        original = Path.is_symlink
        candidates = {self.active}
        for name in overlay.RUNTIME_FILES:
            path = self.active
            for part in Path(name).parts:
                path /= part
                candidates.add(path)
        for candidate in candidates:
            with self.subTest(path=candidate), patch.object(
                Path, 'is_symlink', autospec=True,
                side_effect=lambda path: path == candidate or original(path),
            ), self.assertRaises(overlay.OverlayError):
                overlay.build_overlay(self.active, self.root)

    def test_missing_template_or_directory_instead_of_file_is_rejected(self):
        template = self.active / overlay.TEMPLATE
        template.unlink()
        with self.assertRaises(overlay.OverlayError):
            overlay.build_overlay(self.active, self.root)
        template.mkdir()
        with self.assertRaises(overlay.OverlayError):
            overlay.build_overlay(self.active, self.root)

    def test_apply_detects_a_different_payload_than_the_prepared_one(self):
        files = overlay.build_overlay(self.active, self.root)
        with patch.object(overlay, 'build_overlay', return_value={**files, overlay.CSS: b'different'}), \
             self.assertRaisesRegex(overlay.OverlayError, 'cambio despues'):
            overlay.apply_overlay(self.active, files, self.root)


class InvoicePdfPreviewWrapperTests(unittest.TestCase):
    def test_wrapper_delegates_ref_and_only_preview_configuration(self):
        with patch.object(deployment.runner, 'main', return_value='prepared') as runner:
            self.assertEqual(deployment.main('approved-ref'), 'prepared')
        runner.assert_called_once_with(
            'approved-ref', build_files=overlay.build_overlay,
            check_runtime=deployment.service_check, css_source=overlay.CSS,
            release_prefix='factura-visor-pdf', check_paths=(
                '/amkt/dashboard/facturacion/1102/', '/amkt/dashboard/facturacion/crear/',
                '/rumi/dashboard/contabilidad/asientos/',
            ),
        )

    def test_runtime_checks_current_environment_user_and_both_origins(self):
        release = Path('/safe/inactive-release')
        with patch.object(deployment.runner, 'run', side_effect=['Django OK', 'VISOR_PDF_FACTURA_RUNTIME_OK']) as run:
            deployment.service_check(release, 'app-user', 'app-group')
        self.assertEqual(run.call_count, 2)
        first, second = [call.args[1] for call in run.call_args_list]
        self.assertEqual(first[-2:], ['manage.py', 'check'])
        self.assertEqual(second[:-2], first[:-2])
        for option in (
            '--property=WorkingDirectory=' + str(release),
            '--property=EnvironmentFile=' + str(deployment.runner.ENV_FILE),
            '--property=User=app-user', '--property=Group=app-group',
            str(deployment.runner.LIVE / '.venv/bin/python'),
        ):
            self.assertIn(option, first)
        for source in (overlay.TEMPLATE, overlay.CSS):
            self.assertIn(repr(source), second[-1])
        self.assertIn('get_template(', second[-1])
        self.assertIn('find(', second[-1])
        self.assertNotIn('migrate', str(run.call_args_list))
        self.assertNotIn('collectstatic', str(run.call_args_list))

    def test_runtime_marker_is_mandatory(self):
        with patch.object(deployment.runner, 'run', return_value='Django OK'), \
             self.assertRaisesRegex(deployment.runner.DeploymentError, 'origen'):
            deployment.service_check(Path('/safe/copy'), 'app', 'group')

    def test_cli_help_exposes_ref_without_starting_deployment(self):
        script = Path(deployment.__file__).resolve()
        import sys
        result = subprocess.run([sys.executable, str(script), '--help'], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0)
        self.assertIn('--ref', result.stdout)


if __name__ == '__main__':
    unittest.main()
