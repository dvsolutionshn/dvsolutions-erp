"""Pure synthetic overlay/profile checks; no deployment, DB or real transports."""
import ast
import hashlib
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from deploy import deploy_mobile_appointment_preserve_release as release
from deploy import deploy_mobile_surgery_uploads_release as engine
from deploy import mobile_appointment_preserve_overlay as overlay


COMMIT = "d" * 40
VIEWS_OLD = '''PRIVATE_VALUE = "BASE"

def _formulario_agenda(request, empresa):
    from core.clinical_permissions import pacientes_solo_tarjetas

    permisos = original_permissions(request, empresa)
    form = CitaClienteForm(
        request.POST,
        usuario=request.user,
    )
    return form, None

def agenda_mobile(request, empresa_slug):
    from . import mobile_pwa_panels

    empresa = original_company(request, empresa_slug)
    if not original_read_only(request, empresa):
        original_patient_seed(empresa)
    form, objeto = _formulario_agenda(request, empresa)
    from .mobile_surgery_uploads import configurar_subida_cirugia_app
    configurar_subida_cirugia_app(form, empresa)
    if request.method == "POST" and form.is_valid():
        cita = original_save(form)
        return original_redirect(cita)

    contexto = original_context(request, form)
    return original_render(contexto)

def untouched_private():
    return "PRIVATE_CALLBACK"
'''
VIEWS_NEW = VIEWS_OLD.replace('    from core.clinical_permissions import pacientes_solo_tarjetas\n',
    '    from core.clinical_permissions import pacientes_solo_tarjetas\n'
    '    from .mobile_appointment_validation import es_revision_app\n').replace(
    '        usuario=request.user,\n', '        usuario=request.user,\n        initialize_catalogs=not es_revision_app(request, empresa),\n').replace(
    '    from . import mobile_pwa_panels\n', '    from . import mobile_pwa_panels\n    from .mobile_appointment_validation import revisar_formulario_app\n').replace(
    '    if not original_read_only(request, empresa):\n', '    if not original_read_only(request, empresa) and not es_revision_app(request, empresa):\n').replace(
    '    configurar_subida_cirugia_app(form, empresa)\n', '    configurar_subida_cirugia_app(form, empresa)\n'
    '    configurar_validacion_app(form, empresa)\n'
    '    revision_app = revisar_formulario_app(request, form, empresa)\n'
    '    if revision_app is not None:\n        return revision_app\n').replace(
    '        return original_redirect(cita)\n\n',
    '        return responder_guardado_app(\n            request, empresa, original_redirect(cita),\n        )\n\n'
    '    error_app = responder_invalido_app(request, form, empresa)\n'
    '    if error_app is not None:\n        return error_app\n')
FORMS_REFERENCE = '''OTHER_FIELD = "BASE"

class CitaClienteForm:
    def __init__(self, *args, **kwargs):
        empresa = kwargs.pop("empresa", None)
        initialize_catalogs = kwargs.pop("initialize_catalogs", True)
        self.usuario = kwargs.pop("usuario", None)
        if empresa:
            self.instance.empresa = empresa
        if empresa and initialize_catalogs:
            asegurar_profesionales_agenda_base(empresa)
            original_catalog_seed(empresa)
        if empresa:
            self.fields["cliente"].queryset = Cliente.objects.filter(empresa=empresa, activo=True).order_by("nombre")
        else:
            self.fields["cliente"].queryset = Cliente.objects.none()
        self.unchanged_field = "BASE"

    def clean(self):
        return original_clinical_validators()

class OtherForm:
    pass
'''
FORMS_PRIVATE = FORMS_REFERENCE.replace(overlay.CATALOG_FLAG, "").replace(overlay.CATALOG_NEW, overlay.CATALOG_OLD).replace(overlay.QUERYSET_SPLIT, overlay.QUERYSET_LINE).replace(
    'self.unchanged_field = "BASE"', 'self.unchanged_field = "ACTIVE_PRIVATE"') + '\nPRIVATE_OTHER_FIELD = "KEEP"\n'
AGENDA_OLD = '<form method="post" enctype="multipart/form-data">\n' + overlay.AGENDA_POINT + '      <div>BASE_UI</div>\n</form>\n'
AGENDA_NEW = AGENDA_OLD.replace(overlay.AGENDA_POINT, overlay.AGENDA_POINT + overlay.AGENDA_HOOK)


def write(root, name, text):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def snapshot(root):
    return {item.relative_to(root).as_posix(): item.read_bytes() for item in root.rglob("*") if item.is_file()}


class PreserveOverlayTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="appointment-preserve-overlay-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.active, self.repo = self.root / "active", self.root / "repo"
        self.active.mkdir()
        self.repo.mkdir()
        self.old = {
            overlay.VIEWS: VIEWS_OLD, overlay.FORMS: FORMS_REFERENCE, overlay.AGENDA: AGENDA_OLD,
            overlay.SURGERY_SCRIPT: "/* existing surgery-500 guard */\n",
            overlay.SURGERY_PARTIAL: "{% load static %}<script src=\"{% static 'crm/mobile_surgery_uploads.js' %}\"></script>\n",
        }
        self.new = {**self.old, overlay.VIEWS: VIEWS_NEW, overlay.AGENDA: AGENDA_NEW,
            overlay.SURGERY_SCRIPT: "/* existing surgery-500 guard; clinical:submit-failed reset */\n",
            overlay.HELPER: "def es_revision_app():\n    return False\n",
            overlay.SCRIPT: "/* native iframe; never read File bytes */\n",
            overlay.PARTIAL: "{% load static %}{% if form.mobile_validation_enabled %}<script src=\"{% static 'crm/mobile_appointment_validation.js' %}\"></script>{% endif %}\n",
        }
        for name, value in self.old.items():
            write(self.active, name, value)
        self.private_views = VIEWS_OLD.replace('"BASE"', '"ACTIVE_PRIVATE"').replace(
            '    if request.method == "POST" and form.is_valid():\n',
            '    revision = _revisar_citas_dia(request, form)\n'
            '    if revision is not None:\n        return revision\n'
            '    if request.method == "POST" and form.is_valid():\n') + '\ndef private_newer_callback():\n    return "KEEP"\n'
        write(self.active, overlay.VIEWS, self.private_views)
        write(self.active, overlay.FORMS, FORMS_PRIVATE)
        self.private_agenda = AGENDA_OLD.replace("BASE_UI", "PRIVATE_UI").replace(
            overlay.AGENDA_POINT, overlay.AGENDA_POINT + overlay.PRIVATE_REVIEW) + "PRIVATE_FOOTER\n"
        write(self.active, overlay.AGENDA, self.private_agenda)
        self.private_partial = self.old[overlay.SURGERY_PARTIAL].replace("'crm/mobile_surgery_uploads.js'",
            "'" + overlay.static_prefix(overlay.PREVIOUS_SCRIPT_COMMIT) + "mobile_surgery_uploads.js'") + "PRIVATE_STYLE\n"
        write(self.active, overlay.SURGERY_PARTIAL, self.private_partial)
        write(self.active, "clinica/mobile_annex_uploads.py", "MAX_FILES_BYTES = 200 * 1024 * 1024\n")
        write(self.active, "clinica/views.py", "PRIVATE_CLINICAL_VIEWS = True\n")
        write(self.active, "crm/templates/crm/citas.html", "PRIVATE_PC_REVIEW\n")
        write(self.active, "facturacion/views.py", "PRIVATE_FISCAL = True\n")
        self.git = patch.object(overlay, "_git_file", side_effect=lambda repo, commit, name:
            (self.old if commit == overlay.BASE_COMMIT else self.new)[name].encode("utf-8"))
        self.git.start()
        self.addCleanup(self.git.stop)
        self.digest = patch.object(overlay, "BASE_SCRIPT_SHA256", hashlib.sha256(self.old[overlay.SURGERY_SCRIPT].encode()).hexdigest())
        self.digest.start()
        self.addCleanup(self.digest.stop)

    def build(self):
        return overlay.build_overlay(self.active, self.repo, COMMIT)

    def test_build_has_exact_eight_files_and_preserves_all_private_extras(self):
        before = snapshot(self.active)
        files = self.build()
        self.assertEqual(set(files), set(overlay.RUNTIME_FILES))
        views = files[overlay.VIEWS].decode()
        self.assertIn('PRIVATE_VALUE = "ACTIVE_PRIVATE"', views)
        self.assertIn("private_newer_callback", views)
        self.assertIn("_revisar_citas_dia(request, form)", views)
        self.assertIn("revisar_formulario_app", views)
        self.assertIn("initialize_catalogs=not es_revision_app", views)
        self.assertEqual(overlay._outside_views(self.private_views), overlay._outside_views(views))
        forms = files[overlay.FORMS].decode()
        self.assertIn('self.unchanged_field = "ACTIVE_PRIVATE"', forms)
        self.assertIn("PRIVATE_OTHER_FIELD", forms)
        self.assertEqual(overlay._outside_constructor(FORMS_PRIVATE), overlay._outside_constructor(forms))
        self.assertIn(overlay.CATALOG_FLAG, forms)
        self.assertIn(overlay.CATALOG_NEW, forms)
        self.assertIn(overlay.QUERYSET_SPLIT, forms)
        agenda = files[overlay.AGENDA].decode()
        self.assertIn("PRIVATE_UI", agenda)
        self.assertIn("PRIVATE_FOOTER", agenda)
        self.assertIn(overlay.AGENDA_HOOK, agenda)
        self.assertNotIn(overlay.PRIVATE_REVIEW, agenda)
        self.assertIn("PRIVATE_STYLE", files[overlay.SURGERY_PARTIAL].decode())
        self.assertIn(overlay.static_prefix(COMMIT), files[overlay.SURGERY_PARTIAL].decode())
        self.assertIn(overlay.static_prefix(COMMIT), files[overlay.PARTIAL].decode())
        self.assertEqual(snapshot(self.active), before)

    def test_apply_and_rebuild_are_idempotent_with_unrelated_code_unchanged(self):
        before = snapshot(self.active)
        files = self.build()
        overlay.apply_overlay(self.active, files)
        self.assertEqual(self.build(), files)
        overlay.apply_overlay(self.active, files)
        after = snapshot(self.active)
        self.assertEqual({name for name in set(before) | set(after) if before.get(name) != after.get(name)}, set(overlay.RUNTIME_FILES))
        for name in set(before) - set(overlay.RUNTIME_FILES):
            self.assertEqual(after[name], before[name])

    def test_partial_view_hooks_and_changed_private_anchors_are_rejected(self):
        operations = overlay._operations(VIEWS_OLD[VIEWS_OLD.index("def agenda_mobile"):VIEWS_OLD.index("def untouched_private")],
            VIEWS_NEW[VIEWS_NEW.index("def agenda_mobile"):VIEWS_NEW.index("def untouched_private")])
        before, after = operations[0]
        partial = self.private_views.replace(before, after, 1)
        self.assertNotEqual(partial, self.private_views)
        write(self.active, overlay.VIEWS, partial)
        with self.assertRaises(overlay.OverlayError):
            self.build()
        write(self.active, overlay.VIEWS, self.private_views.replace("original_redirect(cita)", "private_redirect_changed(cita)"))
        with self.assertRaises(overlay.OverlayError):
            self.build()

    def test_changes_outside_allowed_public_functions_or_shared_forms_are_rejected(self):
        self.new[overlay.VIEWS] += "\nUNREVIEWED_OTHER_LOGIC = True\n"
        with self.assertRaises(overlay.OverlayError):
            self.build()
        self.new[overlay.VIEWS] = VIEWS_NEW
        self.new[overlay.FORMS] = FORMS_REFERENCE.replace("original_clinical_validators()", "changed_validators()")
        with self.assertRaises(overlay.OverlayError):
            self.build()

    def test_existing_catalog_flag_is_retained_but_partial_or_changed_defaults_fail(self):
        write(self.active, overlay.FORMS, FORMS_REFERENCE)
        self.assertEqual(self.build()[overlay.FORMS].decode(), FORMS_REFERENCE)
        for bad in (FORMS_PRIVATE.replace(overlay.CATALOG_POINT, overlay.CATALOG_POINT + overlay.CATALOG_FLAG),
                    FORMS_PRIVATE.replace(overlay.CATALOG_OLD, overlay.CATALOG_NEW),
                    FORMS_PRIVATE.replace(overlay.QUERYSET_LINE, overlay.QUERYSET_SPLIT),
                    FORMS_REFERENCE.replace('kwargs.pop("initialize_catalogs", True)', 'kwargs.pop("initialize_catalogs", False)')):
            write(self.active, overlay.FORMS, bad)
            with self.assertRaises(overlay.OverlayError):
                self.build()

    def test_catalog_opt_out_still_builds_tenant_scoped_choices_and_default_keeps_seeding(self):
        source = self.build()[overlay.FORMS].decode()
        seed_calls, queryset_calls = [], []
        class Manager:
            def filter(self, **kwargs):
                queryset_calls.append(kwargs)
                return SimpleNamespace(order_by=lambda *args: ("SCOPED_CHOICES", kwargs["empresa"]))
            def none(self):
                return "NO_CHOICES"
        namespace = {"Cliente": SimpleNamespace(objects=Manager()),
            "asegurar_profesionales_agenda_base": lambda company: seed_calls.append(("professional", company)),
            "original_catalog_seed": lambda company: seed_calls.append(("catalog", company))}
        exec(compile(source, "synthetic-ctor.py", "exec"), namespace)
        form_class = namespace["CitaClienteForm"]
        company = SimpleNamespace(pk=123)
        for opt_out in (True, False):
            obj = form_class.__new__(form_class)
            obj.instance = SimpleNamespace()
            obj.fields = {"cliente": SimpleNamespace()}
            kwargs = {"empresa": company}
            if opt_out:
                kwargs["initialize_catalogs"] = False
            before = len(seed_calls)
            obj.__init__(**kwargs)
            self.assertEqual(len(seed_calls) - before, 0 if opt_out else 2)
            self.assertEqual(obj.fields["cliente"].queryset, ("SCOPED_CHOICES", company))
            self.assertEqual(obj.instance.empresa, company)
        self.assertEqual(len(queryset_calls), 2)

    def test_unknown_new_resource_or_surgery_script_fails_before_any_write(self):
        for name in (*overlay.NEW_FILES, overlay.SURGERY_SCRIPT):
            with self.subTest(name=name):
                write(self.active, name, "UNREVIEWED_ACTIVE_SOURCE\n")
                before = snapshot(self.active)
                with self.assertRaises(overlay.OverlayError):
                    self.build()
                self.assertEqual(snapshot(self.active), before)
                if name in overlay.NEW_FILES:
                    (self.active / name).unlink()
                else:
                    write(self.active, name, self.old[name])

    def test_duplicate_or_displaced_mobile_include_and_unknown_static_url_fail(self):
        for bad in (self.private_agenda + overlay.PRIVATE_REVIEW,
                    self.private_agenda.replace(overlay.PRIVATE_REVIEW, "") + overlay.PRIVATE_REVIEW,
                    self.private_agenda.replace(overlay.PRIVATE_REVIEW, overlay.AGENDA_HOOK) + overlay.AGENDA_HOOK):
            write(self.active, overlay.AGENDA, bad)
            with self.assertRaises(overlay.OverlayError):
                self.build()
        write(self.active, overlay.AGENDA, self.private_agenda)
        write(self.active, overlay.SURGERY_PARTIAL, self.private_partial.replace(overlay.PREVIOUS_SCRIPT_COMMIT, "e" * 40))
        with self.assertRaises(overlay.OverlayError):
            self.build()

    def test_public_template_changes_beyond_one_mobile_include_are_rejected(self):
        self.new[overlay.AGENDA] += "UNREVIEWED_HTML\n"
        with self.assertRaises(overlay.OverlayError):
            self.build()
        self.new[overlay.AGENDA] = AGENDA_NEW
        self.new[overlay.SURGERY_PARTIAL] += "UNREVIEWED_STYLE\n"
        with self.assertRaises(overlay.OverlayError):
            self.build()

    def test_missing_empty_invalid_or_extra_runtime_plan_is_rejected(self):
        files = self.build()
        before = snapshot(self.active)
        for bad in ({name: value for name, value in files.items() if name != overlay.SCRIPT},
                    {**files, "facturacion/views.py": b"changed\n"}, {**files, overlay.HELPER: b""},
                    {**files, overlay.HELPER: b"this is not valid python (!"}):
            with self.assertRaises(overlay.OverlayError):
                overlay.apply_overlay(self.active, bad)
            self.assertEqual(snapshot(self.active), before)

    def test_apply_refuses_unrelated_view_form_template_and_private_surgery_css_edits(self):
        files = self.build()
        before = snapshot(self.active)
        for name, value in (
            (overlay.VIEWS, files[overlay.VIEWS] + b"\nOUTSIDE_FUNCTION_CHANGE = True\n"),
            (overlay.FORMS, files[overlay.FORMS].replace(b"original_clinical_validators", b"changed_validators")),
            (overlay.AGENDA, files[overlay.AGENDA] + b"UNREVIEWED_MARKUP\n"),
            (overlay.SURGERY_PARTIAL, files[overlay.SURGERY_PARTIAL] + b"UNREVIEWED_CSS\n"),
        ):
            with self.subTest(name=name), self.assertRaises(overlay.OverlayError):
                overlay.apply_overlay(self.active, {**files, name: value})
            self.assertEqual(snapshot(self.active), before)

    def test_symlink_runtime_file_is_refused(self):
        source = self.active / overlay.SURGERY_SCRIPT
        target = self.active / "synthetic-target.js"
        target.write_bytes(source.read_bytes())
        source.unlink()
        try:
            source.symlink_to(target)
        except OSError:
            self.skipTest("Symlink creation is not permitted on this local test platform")
        with self.assertRaises(overlay.OverlayError):
            self.build()


class PreserveProfileTests(unittest.TestCase):
    def test_profile_has_exact_eight_files_two_assets_and_existing_limits(self):
        self.assertEqual(set(release.RUNTIME_FILES), set(overlay.RUNTIME_FILES))
        self.assertEqual(release.STATIC_FILES, {overlay.SCRIPT: "mobile_appointment_validation.js", overlay.SURGERY_SCRIPT: "mobile_surgery_uploads.js"})
        self.assertEqual(release.MAX_FILES_BYTES, 524288000)
        self.assertEqual(release.BODY_LIMIT, "501M")
        self.assertNotIn("mobile_annexes.js", release.STATIC_FILES.values())

    def test_noop_proxy_requires_existing_reviewed_annex_block(self):
        with patch.object(release.existing_proxy, "patch_nginx", return_value="EXACT_CURRENT"):
            self.assertEqual(release.patch_nginx("EXACT_CURRENT"), "EXACT_CURRENT")
        with patch.object(release.existing_proxy, "patch_nginx", return_value="WOULD_INSERT_BLOCK"):
            with self.assertRaises(engine.OverlayError):
                release.patch_nginx("EXACT_CURRENT")
        with patch.object(release.existing_proxy, "verify_live_limits", return_value="CHECKED") as probes:
            self.assertEqual(release.verify_live_limits(), "CHECKED")
        probes.assert_called_once_with()

    def test_profile_reuses_the_existing_checked_copy_and_rollback_engine(self):
        with patch.object(engine, "deploy", return_value="SYNTHETIC") as runner:
            self.assertEqual(release.deploy(COMMIT, dry_run=True), "SYNTHETIC")
        runner.assert_called_once_with(COMMIT, dry_run=True, profile=release)

    def test_two_assets_use_the_same_checked_immutable_prefix(self):
        active, files = Path("synthetic-active"), {name: b"synthetic" for name in overlay.RUNTIME_FILES}
        with patch.object(engine, "_static_directory", return_value="DIR") as directory, patch.object(engine, "_publish_script", return_value="JS") as publish:
            self.assertEqual(release.static_directory(active, COMMIT), "DIR")
            self.assertEqual(release.publish_static(active, COMMIT, files), "JS")
        directory.assert_called_once_with(active, COMMIT, prefix=overlay.static_prefix(COMMIT))
        publish.assert_called_once_with(active, COMMIT, files, static_files=release.STATIC_FILES, prefix=overlay.static_prefix(COMMIT))
        with self.assertRaises(engine.OverlayError):
            overlay.static_prefix("../not-a-commit")

    def test_source_check_retains_prechecks_and_metadata_only_sql_guard(self):
        with patch.object(engine, "previous_source_check") as previous, patch.object(engine, "run", return_value="MOBILE_APPOINTMENT_PRESERVE_RUNTIME_OK") as run:
            release.source_check(Path("synthetic-release"), "synthetic-user", "synthetic-group", COMMIT)
        previous.assert_called_once_with(Path("synthetic-release"), "synthetic-user", "synthetic-group")
        code = run.call_args.args[1][-1]
        ast.parse(code)
        self.assertIn("connection.execute_wrapper(guard)", code)
        self.assertIn("annex.MAX_FILES_BYTES==200*1024*1024", code)
        self.assertIn("surgery.MAX_FILES_BYTES==500*1024*1024", code)
        self.assertIn("initialize_catalogs=not es_revision_app", code)
        self.assertIn("responder_invalido_app", code)
        self.assertIn("responder_guardado_app", code)
        self.assertNotIn("objects.create(", code)
        self.assertNotIn(".save(", code)
        self.assertNotIn("request.FILES", code)

    def test_source_check_requires_its_explicit_success_marker(self):
        with patch.object(engine, "previous_source_check"), patch.object(engine, "run", return_value="NOT_THE_REVIEWED_MARKER"):
            with self.assertRaises(engine.DeploymentError):
                release.source_check(Path("synthetic-release"), "user", "group", COMMIT)


if __name__ == "__main__":
    unittest.main()
