"""Synthetic seven-file Evolution overlay/profile checks, with private extras."""
import ast
import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from deploy import deploy_mobile_annex_media_release as release
from deploy import deploy_mobile_surgery_uploads_release as engine
from deploy import mobile_annex_media_overlay as overlay


COMMIT = "f" * 40
MODULE_OLD = '''PRIVATE_VALUE = "BASE"

def url_anexo_app(empresa, paciente, clase, categoria=None, subir=False):
    vista = original_route(clase)
    if subir and clase in {"examen", "consentimiento", "documento"}:
        vista += "_app"
    return vista

def unrelated_reader():
    return "PRIVATE_READER"
'''
MODULE_NEW = MODULE_OLD.replace('{"examen", "consentimiento", "documento"}', '{"examen", "evolucion", "consentimiento", "documento"}')
VIEWS_OLD = '''PRIVATE_VALUE = "BASE"

def registrar_foto_evolucion(request, empresa_slug, paciente_id):
    empresa = original_company(empresa_slug)
    original_permissions(request, empresa)
    paciente = original_patient(paciente_id, empresa)
    form = OriginalForm(request.POST, request.FILES, empresa=empresa)
    if request.method == "POST" and form.is_valid():
        foto = form.save(commit=False)
        foto.empresa = empresa
        foto.paciente = paciente
        foto.creado_por = request.user
        foto.save()
        original_success(foto)
        return original_redirect(request, empresa, paciente)
    return original_render(form)

def another_clinical_view():
    return "PRIVATE_CANONICAL_VIEW"
'''
VIEWS_NEW = VIEWS_OLD.replace('    form = OriginalForm(request.POST, request.FILES, empresa=empresa)\n',
    '    from .mobile_annex_uploads import preparar_lote, guardar_lote\n'
    '    form, lote = preparar_lote(request, empresa, OriginalForm, empresa=empresa)\n').replace(
    '        foto = form.save(commit=False)\n'
    '        foto.empresa = empresa\n'
    '        foto.paciente = paciente\n'
    '        foto.creado_por = request.user\n'
    '        foto.save()\n'
    '        original_success(foto)\n',
    '        def guardar(formulario):\n'
    '            foto = formulario.save(commit=False)\n'
    '            foto.empresa = empresa\n'
    '            foto.paciente = paciente\n'
    '            foto.creado_por = request.user\n'
    '            foto.save()\n'
    '            return foto\n'
    '        registros = guardar_lote(lote, guardar)\n'
    '        original_success(registros)\n')
URLS_OLD = '''from django.urls import path
from . import views, mobile_annex_uploads

urlpatterns = [
    path("legacy/", views.legacy, name="legacy"),
    path("documents/subir/app/", mobile_annex_uploads.subir_anexo_app, {"clase": "documento"}, name="existing_document_app"),
]
'''
ALIAS_LINE = f'    path("{overlay.ALIAS_ROUTE}", mobile_annex_uploads.subir_anexo_app, {{"clase": "evolucion"}}, name="{overlay.ALIAS}"),\n'
URLS_NEW = URLS_OLD.replace(']\n', ALIAS_LINE + ']\n')


def write(root, name, value):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(value, encoding="utf-8")


def snapshot(root):
    return {item.relative_to(root).as_posix(): item.read_bytes() for item in root.rglob("*") if item.is_file()}


class MediaOverlayTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="annex-media-overlay-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.active, self.repo = self.root / "active", self.root / "repo"
        self.active.mkdir()
        self.repo.mkdir()
        self.old = {overlay.HELPER: "MAX_FILES_BYTES = 200 * 1024 * 1024\n",
            overlay.MODULE: MODULE_OLD, overlay.URLS: URLS_OLD, overlay.VIEWS: VIEWS_OLD,
            overlay.SCRIPT: "/* current document guard */\n", overlay.FORM: "current document-only form\n",
            overlay.BASE: "{% load static %}<script src=\"{% static 'clinica/mobile_annexes.js' %}\"></script>\n"}
        self.new = {**self.old, overlay.HELPER: self.old[overlay.HELPER] + "MEDIA_BATCH = True\n",
            overlay.MODULE: MODULE_NEW, overlay.URLS: URLS_NEW, overlay.VIEWS: VIEWS_NEW,
            overlay.SCRIPT: "/* document and media batch guard */\n", overlay.FORM: "multi-document and media form\n"}
        for name, value in self.old.items():
            write(self.active, name, value)
        self.private_module = MODULE_OLD.replace('"BASE"', '"ACTIVE_PRIVATE"') + '\ndef newer_private_module():\n    return "KEEP"\n'
        self.private_views = VIEWS_OLD.replace('"BASE"', '"WA_STAGE_PRIVATE"') + '\ndef newer_whatsapp_stage():\n    return "KEEP"\n'
        self.private_urls = URLS_OLD.replace(']\n', '    path("whatsapp-stage/", views.private_stage, name="private_wa_stage"),\n]\n')
        self.private_base = self.old[overlay.BASE].replace("'clinica/mobile_annexes.js'",
            "'" + overlay.static_prefix(overlay.PREVIOUS_STATIC_COMMIT) + "mobile_annexes.js'") + "PRIVATE_FOOTER\n"
        write(self.active, overlay.MODULE, self.private_module)
        write(self.active, overlay.VIEWS, self.private_views)
        write(self.active, overlay.URLS, self.private_urls)
        write(self.active, overlay.BASE, self.private_base)
        for name in ("crm/views.py", "crm/forms.py", "crm/mobile_appointment_validation.py", "clinica/models.py", "clinica/forms.py", "facturacion/views.py"):
            write(self.active, name, 'PRIVATE_EXISTING_CODE = "KEEP"\n')
        self.git = patch.object(overlay, "_git_file", side_effect=lambda repo, commit, name:
            (self.old if commit == overlay.BASE_COMMIT else self.new)[name].encode("utf-8"))
        self.git.start()
        self.addCleanup(self.git.stop)
        self.digests = patch.dict(overlay.BASE_DIGESTS, {name: hashlib.sha256(self.old[name].encode()).hexdigest() for name in overlay.REPLACE_FILES})
        self.digests.start()
        self.addCleanup(self.digests.stop)

    def build(self):
        return overlay.build_overlay(self.active, self.repo, COMMIT)

    def test_exact_seven_files_preserve_all_private_extra_functions_routes_and_markup(self):
        before = snapshot(self.active)
        files = self.build()
        self.assertEqual(set(files), set(overlay.RUNTIME_FILES))
        self.assertIn("ACTIVE_PRIVATE", files[overlay.MODULE].decode())
        self.assertIn("newer_private_module", files[overlay.MODULE].decode())
        self.assertIn("WA_STAGE_PRIVATE", files[overlay.VIEWS].decode())
        self.assertIn("newer_whatsapp_stage", files[overlay.VIEWS].decode())
        self.assertIn("guardar_lote", files[overlay.VIEWS].decode())
        self.assertIn("original_permissions(request, empresa)", files[overlay.VIEWS].decode())
        self.assertIn("original_patient(paciente_id, empresa)", files[overlay.VIEWS].decode())
        self.assertIn("private_wa_stage", files[overlay.URLS].decode())
        self.assertIn("existing_document_app", files[overlay.URLS].decode())
        self.assertIn(overlay.ALIAS, files[overlay.URLS].decode())
        self.assertIn("PRIVATE_FOOTER", files[overlay.BASE].decode())
        self.assertIn(overlay.static_prefix(COMMIT), files[overlay.BASE].decode())
        self.assertEqual(snapshot(self.active), before)

    def test_apply_and_rebuild_are_idempotent_and_crm_forms_models_fiscal_code_stay_equal(self):
        before = snapshot(self.active)
        files = self.build()
        overlay.apply_overlay(self.active, files)
        self.assertEqual(self.build(), files)
        overlay.apply_overlay(self.active, files)
        after = snapshot(self.active)
        changed = {name for name in set(before) | set(after) if before.get(name) != after.get(name)}
        self.assertEqual(changed, set(overlay.RUNTIME_FILES))
        for name in set(before) - set(overlay.RUNTIME_FILES):
            self.assertEqual(after[name], before[name])

    def test_other_public_function_import_or_route_edits_are_rejected(self):
        for name, bad in ((overlay.VIEWS, VIEWS_NEW + '\nUNREVIEWED_VIEW_LOGIC = True\n'),
                          (overlay.MODULE, MODULE_NEW.replace("PRIVATE_READER", "CHANGED_READER")),
                          (overlay.URLS, URLS_NEW.replace('name="legacy"', 'name="changed_legacy"')),
                          (overlay.URLS, URLS_NEW.replace('from . import views, mobile_annex_uploads', 'from . import mobile_annex_uploads'))):
            original = self.new[name]
            self.new[name] = bad
            with self.subTest(name=name), self.assertRaises(overlay.OverlayError):
                self.build()
            self.new[name] = original

    def test_partial_view_patch_or_changed_active_original_anchor_fail_closed(self):
        from deploy.pwa_performance_overlay import _functions
        old, new = _functions(VIEWS_OLD)["registrar_foto_evolucion"][2], _functions(VIEWS_NEW)["registrar_foto_evolucion"][2]
        operations = overlay._operations(old, new)
        self.assertGreater(len(operations), 1)
        before, after = operations[0]
        write(self.active, overlay.VIEWS, self.private_views.replace(before, after, 1))
        with self.assertRaises(overlay.OverlayError):
            self.build()
        write(self.active, overlay.VIEWS, self.private_views.replace("form = OriginalForm", "form = PrivateChangedForm"))
        with self.assertRaises(overlay.OverlayError):
            self.build()

    def test_unknown_whole_replaced_resource_is_never_overwritten(self):
        for name in overlay.REPLACE_FILES:
            write(self.active, name, "PRIVATE_UNKNOWN_SOURCE\n")
            before = snapshot(self.active)
            with self.subTest(name=name), self.assertRaises(overlay.OverlayError):
                self.build()
            self.assertEqual(snapshot(self.active), before)
            write(self.active, name, self.old[name])

    def test_alias_route_class_endpoint_import_and_duplicate_must_be_exact(self):
        for bad in (URLS_NEW.replace('"evolucion"', '"documento"'),
                    URLS_NEW.replace(overlay.ALIAS_ROUTE, overlay.ALIAS_ROUTE + "extra/"),
                    URLS_NEW.replace('mobile_annex_uploads.subir_anexo_app, {"clase": "evolucion"}', 'views.direct, {"clase": "evolucion"}'),
                    URLS_NEW.replace(']\n', ALIAS_LINE + ']\n'),
                    URLS_NEW.replace('views, mobile_annex_uploads', 'views')):
            self.new[overlay.URLS] = bad
            with self.assertRaises(overlay.OverlayError):
                self.build()
        self.new[overlay.URLS] = URLS_NEW
        write(self.active, overlay.URLS, self.private_urls.replace('views, mobile_annex_uploads', 'views'))
        with self.assertRaises(overlay.OverlayError):
            self.build()

    def test_changed_static_reference_or_public_base_markup_is_rejected(self):
        write(self.active, overlay.BASE, self.private_base.replace(overlay.PREVIOUS_STATIC_COMMIT, "e" * 40))
        with self.assertRaises(overlay.OverlayError):
            self.build()
        write(self.active, overlay.BASE, self.private_base)
        self.new[overlay.BASE] += "UNREVIEWED_HTML\n"
        with self.assertRaises(overlay.OverlayError):
            self.build()

    def test_apply_rejects_other_private_functions_routes_and_base_markup_before_writes(self):
        files = self.build()
        before = snapshot(self.active)
        for name, content in ((overlay.MODULE, files[overlay.MODULE] + b"\nOTHER_LOGIC = True\n"),
                              (overlay.VIEWS, files[overlay.VIEWS].replace(b"PRIVATE_CANONICAL_VIEW", b"CHANGED_OTHER_VIEW")),
                              (overlay.URLS, files[overlay.URLS].replace(b"private_wa_stage", b"changed_wa_stage")),
                              (overlay.BASE, files[overlay.BASE] + b"UNREVIEWED_STYLE\n")):
            with self.subTest(name=name), self.assertRaises(overlay.OverlayError):
                overlay.apply_overlay(self.active, {**files, name: content})
            self.assertEqual(snapshot(self.active), before)

    def test_apply_requires_all_seven_valid_byte_resources(self):
        files = self.build()
        before = snapshot(self.active)
        for bad in ({name: content for name, content in files.items() if name != overlay.SCRIPT},
                    {**files, "crm/views.py": b"changed\n"}, {**files, overlay.HELPER: b""},
                    {**files, overlay.HELPER: b"not valid python (!"}):
            with self.assertRaises(overlay.OverlayError):
                overlay.apply_overlay(self.active, bad)
            self.assertEqual(snapshot(self.active), before)

    def test_symlink_runtime_resource_is_refused(self):
        source = self.active / overlay.SCRIPT
        target = self.active / "synthetic-target.js"
        target.write_bytes(source.read_bytes())
        source.unlink()
        try:
            source.symlink_to(target)
        except OSError:
            self.skipTest("Symlink creation is not permitted on this local test platform")
        with self.assertRaises(overlay.OverlayError):
            self.build()


class MediaProfileTests(unittest.TestCase):
    def test_profile_has_only_seven_files_and_annex_asset(self):
        self.assertEqual(set(release.RUNTIME_FILES), set(overlay.RUNTIME_FILES))
        self.assertEqual(release.STATIC_FILES, {overlay.SCRIPT: "mobile_annexes.js"})
        self.assertEqual(release.MAX_FILES_BYTES, 209715200)
        self.assertEqual(release.BODY_LIMIT, "201M")
        self.assertEqual(release.TAG, "mobile-annex-media")
        self.assertFalse(any(name.startswith("crm/") for name in release.RUNTIME_FILES))

    def test_common_engine_retains_backup_and_rollback_using_new_profile(self):
        with patch.object(engine, "deploy", return_value="SYNTHETIC") as runner:
            self.assertEqual(release.deploy(COMMIT, dry_run=True), "SYNTHETIC")
        runner.assert_called_once_with(COMMIT, dry_run=True, profile=release)

    def test_only_annex_script_is_published_under_new_immutable_prefix(self):
        active, files = Path("synthetic-active"), {name: b"synthetic" for name in overlay.RUNTIME_FILES}
        with patch.object(engine, "_static_directory", return_value="DIR") as directory, patch.object(engine, "_publish_script", return_value="JS") as publish:
            self.assertEqual(release.static_directory(active, COMMIT), "DIR")
            self.assertEqual(release.publish_static(active, COMMIT, files), "JS")
        directory.assert_called_once_with(active, COMMIT, prefix=overlay.static_prefix(COMMIT))
        publish.assert_called_once_with(active, COMMIT, files, static_files=release.STATIC_FILES, prefix=overlay.static_prefix(COMMIT))

    def test_source_check_preserves_appointment_baseline_and_only_uses_metadata_no_sql(self):
        with patch.object(release.previous_release, "source_check") as previous, patch.object(engine, "run", return_value="MOBILE_ANNEX_MEDIA_RUNTIME_OK") as run:
            release.source_check(Path("synthetic-release"), "synthetic-user", "synthetic-group", COMMIT)
        previous.assert_called_once_with(Path("synthetic-release"), "synthetic-user", "synthetic-group", overlay.BASE_COMMIT)
        code = run.call_args.args[1][-1]
        ast.parse(code)
        self.assertIn("connection.execute_wrapper(guard)", code)
        self.assertIn("forms.PacienteFotoEvolucionForm in annex._FORM_CLASSES", code)
        self.assertIn("('imagen',10,'image/jpeg'),('video',120,'video/mp4')", code)
        self.assertIn("annex.MAX_FILES_BYTES==200*1024*1024", code)
        self.assertIn("surgery.MAX_FILES_BYTES==500*1024*1024", code)
        self.assertIn("clinica_registrar_foto_evolucion_app", code)
        self.assertNotIn("objects.create(", code)
        self.assertNotIn(".save(", code)
        self.assertNotIn("request.FILES", code)

    def test_source_check_requires_its_explicit_success_marker(self):
        with patch.object(release.previous_release, "source_check"), patch.object(engine, "run", return_value="OTHER_OUTPUT"):
            with self.assertRaises(engine.DeploymentError):
                release.source_check(Path("synthetic-release"), "user", "group", COMMIT)


if __name__ == "__main__":
    unittest.main()
