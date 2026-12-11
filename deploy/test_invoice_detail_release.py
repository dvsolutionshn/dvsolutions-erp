"""Pruebas puras del overlay: sin Django, datos, SSH ni servicios reales."""
import ast
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from deploy import invoice_detail_overlay as overlay


def source():
    return (
        '\ufeff"""Modulo activo con parches que deben conservarse."""\n'
        'RUNTIME_PATCH = "KEEP-CLINICAL"\n\n'
        '@login_required\n'
        'def ver_factura(request, empresa_slug, factura_id):\n'
        '    autorizar_empresa(request, empresa_slug)\n'
        '    factura = obtener_factura_aislada(factura_id, empresa_slug)\n'
        '    contexto = {"factura": factura}\n'
        '    template_name = "facturacion/ver_factura_premium.html"\n'
        '    if _factura_modo_app(request):\n'
        '        contexto.update(_contexto_factura_app(request, empresa, factura, config_avanzada))\n'
        '        template_name = "facturacion/mobile_invoice_detail.html"\n'
        '    return _render_factura(request, template_name, contexto)\n\n'
        'def unrelated_runtime_handler():\n'
        '    return "KEEP-WHATSAPP"\n'
    )


class InvoiceDetailOverlayTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="invoice-detail-overlay-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.base_source = source()
        self.target_source = overlay.overlay_view(self.base_source, self.base_source)
        self.base_template = b"<section>Old invoice</section>\n"
        self.blobs = {
            overlay.VIEWS: self.target_source.replace('KEEP-CLINICAL', 'DO-NOT-COPY').encode(),
            overlay.TEMPLATE: b"<section>Approved invoice</section>\n",
            overlay.HELPER: b"def preparar_historial_documento(factura):\n    return []\n",
            overlay.CSS: b".invoice-detail-page { color: navy; }\n",
        }
        patches = (
            patch.dict(overlay.TARGET_HASHES, {name: overlay.digest(self.blobs[name]) for name in (overlay.TEMPLATE, overlay.HELPER, overlay.CSS)}, clear=True),
            patch.object(overlay, "_git_file", side_effect=self.git_file),
        )
        for replacement in patches:
            replacement.start()
            self.addCleanup(replacement.stop)
        self.active = self.make_release("active")

    def git_file(self, repo, ref, name):
        if ref == overlay.BASE_REF:
            return {overlay.VIEWS: self.base_source.encode(), overlay.TEMPLATE: self.base_template}[name]
        return self.blobs[name]

    def make_release(self, name, *, view=None, template=None):
        directory = self.root / name
        directory.mkdir()
        for relative in overlay.RUNTIME_FILES:
            (directory / relative).parent.mkdir(parents=True, exist_ok=True)
        (directory / overlay.VIEWS).write_bytes((view if view is not None else self.base_source).encode())
        (directory / overlay.TEMPLATE).write_bytes(template if template is not None else self.base_template)
        (directory / "keep-unrelated.txt").write_bytes(b"NEVER-REPLACE")
        return directory

    @staticmethod
    def snapshot(root):
        return {str(path.relative_to(root)): path.read_bytes() for path in root.rglob("*") if path.is_file()}

    def test_build_is_read_only_and_preserves_runtime_customizations_and_permissions(self):
        view = self.active / overlay.VIEWS
        runtime = self.base_source.replace(
            '    contexto = {"factura": factura}',
            '    if not usuario_puede_consultar(request, factura):\n'
            '        raise PermissionDenied("Proteccion runtime")\n'
            '    contexto = {"factura": factura}',
        )
        view.write_bytes(runtime.encode())
        before = self.snapshot(self.active)

        files = overlay.build_overlay(self.active, self.root, "feature")

        self.assertEqual(self.snapshot(self.active), before)
        self.assertEqual(set(files), set(overlay.RUNTIME_FILES))
        proposed = files[overlay.VIEWS].decode()
        self.assertEqual(proposed.replace(overlay.HOOK, "", 1), runtime)
        self.assertIn("Proteccion runtime", proposed)
        self.assertIn("KEEP-CLINICAL", proposed)
        self.assertIn("KEEP-WHATSAPP", proposed)
        self.assertNotIn("DO-NOT-COPY", proposed)
        ast.parse(proposed.lstrip("\ufeff"))

    def test_apply_only_changes_four_paths_in_copy_and_is_idempotent(self):
        before = self.snapshot(self.active)
        destination = self.make_release("copy")
        files = overlay.build_overlay(self.active, self.root, "feature")

        overlay.apply_overlay(destination, files, self.root, "feature")
        overlay.apply_overlay(destination, files, self.root, "feature")

        self.assertEqual(overlay.build_overlay(destination, self.root, "feature"), files)
        self.assertEqual(self.snapshot(self.active), before)
        self.assertEqual((destination / "keep-unrelated.txt").read_bytes(), b"NEVER-REPLACE")
        self.assertEqual(files[overlay.VIEWS].decode().count("from .historial_documento import"), 1)
        for name, content in files.items():
            self.assertEqual((destination / name).read_bytes(), content)

    def test_raw_bom_and_crlf_bytes_are_preserved_outside_three_lines(self):
        runtime = self.base_source.replace("\n", "\r\n")
        actual = overlay.overlay_view(runtime, self.base_source)
        self.assertEqual(actual.replace(overlay.HOOK.replace("\n", "\r\n"), "", 1), runtime)
        self.assertEqual(overlay.overlay_view(actual, self.base_source), actual)
        self.assertTrue(actual.startswith("\ufeff"))

    def test_unknown_web_branch_fails_before_writing_anything(self):
        runtime = self.base_source.replace(
            '    return _render_factura',
            '    else:\n        contexto["runtime_custom"] = True\n    return _render_factura',
        )
        destination = self.make_release("unknown-web", view=runtime)
        before = self.snapshot(destination)
        with self.assertRaisesRegex(overlay.OverlayError, "rama web"):
            overlay.build_overlay(destination, self.root, "feature")
        self.assertEqual(self.snapshot(destination), before)

    def test_unknown_mobile_branch_or_anchor_fails_without_overwriting_runtime(self):
        variants = (
            self.base_source.replace('contexto.update(', 'contexto.clear('),
            self.base_source.replace('if _factura_modo_app(request):', 'if _factura_modo_app(request) or request.user.is_staff:'),
            self.base_source.replace('return _render_factura(request, template_name, contexto)', 'return render_custom(request, contexto)'),
            self.base_source.replace('def ver_factura(', 'def renamed_factura('),
            self.base_source + self.base_source,
        )
        for value in variants:
            with self.subTest(value=value[-100:]), self.assertRaises(overlay.OverlayError):
                overlay.overlay_view(value, self.base_source)

    def test_mismatched_git_payload_hashes_are_rejected(self):
        for name in (overlay.TEMPLATE, overlay.HELPER, overlay.CSS):
            with self.subTest(name=name):
                original = self.blobs[name]
                self.blobs[name] += b"UNREVIEWED\n"
                with self.assertRaisesRegex(overlay.OverlayError, "aprobado"):
                    overlay.build_overlay(self.active, self.root, "feature")
                self.blobs[name] = original

    def test_target_must_have_exact_approved_web_hook(self):
        for value in (self.base_source, self.target_source.replace("preparar_historial_documento(factura)", "otro_historial(factura)")):
            self.blobs[overlay.VIEWS] = value.encode()
            with self.assertRaises(overlay.OverlayError):
                overlay.build_overlay(self.active, self.root, "feature")

    def test_missing_manifest_digest_fails_closed(self):
        for name in (overlay.TEMPLATE, overlay.HELPER, overlay.CSS):
            with self.subTest(name=name):
                expected = overlay.TARGET_HASHES.pop(name)
                try:
                    with self.assertRaisesRegex(overlay.OverlayError, "manifiesto"):
                        overlay.build_overlay(self.active, self.root, "feature")
                finally:
                    overlay.TARGET_HASHES[name] = expected

    def test_unknown_existing_template_or_new_file_is_not_replaced(self):
        for number, name in enumerate((overlay.TEMPLATE, overlay.HELPER, overlay.CSS)):
            destination = self.make_release(f"unknown-file-{number}")
            (destination / name).write_bytes(b"CUSTOM-RUNTIME-CONTENT\n")
            before = self.snapshot(destination)
            with self.assertRaisesRegex(overlay.OverlayError, "no revisados"):
                overlay.build_overlay(destination, self.root, "feature")
            self.assertEqual(self.snapshot(destination), before)

    def test_apply_rejects_concurrent_modification_and_extra_files_before_writing(self):
        files = overlay.build_overlay(self.active, self.root, "feature")
        destination = self.make_release("concurrent")
        view = destination / overlay.VIEWS
        view.write_bytes(view.read_bytes() + b"\nOPERATOR_PATCH = True\n")
        before = self.snapshot(destination)
        for proposed in (files, {**files, "unexpected.py": b"CUSTOM\n"}):
            with self.assertRaisesRegex(overlay.OverlayError, "cambio despues"):
                overlay.apply_overlay(destination, proposed, self.root, "feature")
            self.assertEqual(self.snapshot(destination), before)

    def test_symlink_code_component_is_rejected_before_writing(self):
        original = Path.is_symlink
        with patch.object(Path, "is_symlink", autospec=True, side_effect=lambda path: path == self.active / "facturacion" or original(path)):
            with self.assertRaisesRegex(overlay.OverlayError, "enlaces"):
                overlay.build_overlay(self.active, self.root, "feature")

    def test_ref_is_resolved_to_immutable_sha_and_cannot_inject_git_options(self):
        commit = "a" * 40
        with patch.object(overlay.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, commit + "\n", "")) as run:
            self.assertEqual(overlay.resolve_ref(self.root, "main"), commit)
            self.assertEqual(run.call_args.args[0][-2:], ["--end-of-options", "main^{commit}"])
        for status, stdout in ((1, ""), (0, "bad-value"), (0, "a" * 39 + ";")):
            with patch.object(overlay.subprocess, "run", return_value=subprocess.CompletedProcess([], status, stdout, "")):
                with self.assertRaises(overlay.OverlayError):
                    overlay.resolve_ref(self.root, "--unsafe")


if __name__ == "__main__":
    unittest.main()
