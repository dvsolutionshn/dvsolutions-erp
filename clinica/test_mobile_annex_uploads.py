"""Synthetic APP document batches only; no contacts or outbound transports."""
import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import SimpleUploadedFile
from django.http import Http404, HttpResponse, QueryDict
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings
from django.urls import resolve, reverse
from django.utils.datastructures import MultiValueDict

from core.models import Empresa, EmpresaModulo, Modulo, RegistroAuditoria, RolSistema, Usuario
from . import views
from .forms import (
    DocumentoClinicoPacienteForm, ExamenPacienteForm, IncapacidadClinicaForm,
    PacienteFotoEvolucionForm, PlanConsentimientoPDFForm,
)
from .mobile_annex_uploads import MAX_FILES_BYTES, guardar_lote, preparar_lote, subir_anexo_app
from .mobile_annexes import url_anexo_app
from .models import ConsentimientoClinico, DocumentoClinicoPaciente, ExamenPaciente, Paciente


SLUGS = ("hospital_mia", "medical_spa", "luque_aestetic", "serviciosmedicos")


def upload(name="synthetic.pdf", *, size=None, mime="application/pdf"):
    result = SimpleUploadedFile(name, b"%PDF-1.4\nSYNTHETIC ONLY\n%%EOF", content_type=mime)
    if size is not None:
        result.size = size
    return result


def data_for(form_class):
    if form_class is PlanConsentimientoPDFForm:
        return {"titulo": "Consentimiento sintético", "version": "QA", "estado": "firmado"}
    if form_class is ExamenPacienteForm:
        return {"titulo": "Examen sintético", "tipo": "laboratorio", "fecha_examen": "2027-01-04",
                "laboratorio": "Centro sintético", "descripcion": "Metadatos compartidos"}
    return {"titulo": "Documento sintético", "fecha_documento": "2027-01-04",
            "entidad": "Centro sintético", "descripcion": "Metadatos compartidos"}


class MobileAnnexBatchPolicyTests(SimpleTestCase):
    def prepare(self, files, form_class=ExamenPacienteForm, *, slug="hospital_mia", app=True, extra=None):
        company = SimpleNamespace(pk=11, slug=slug)
        data = QueryDict(mutable=True)
        data.update(data_for(form_class))
        request = SimpleNamespace(method="POST", POST=data, GET=QueryDict(),
                                  FILES=MultiValueDict({"archivo": files, **(extra or {})}))
        with patch("clinica.mobile_annex_uploads.es_anexos_app", return_value=app):
            return preparar_lote(request, company, form_class, empresa=company)

    def test_exact_two_hundred_mib_aggregate_preserves_each_original_per_file_limit(self):
        for form_class in (ExamenPacienteForm, DocumentoClinicoPacienteForm, PlanConsentimientoPDFForm):
            for slug in SLUGS:
                count = 20 if form_class is PlanConsentimientoPDFForm else 5
                files = [upload(f"part-{index}.pdf", size=MAX_FILES_BYTES // count) for index in range(count)]
                form, lote = self.prepare(files, form_class, slug=slug)
                self.assertTrue(form.is_valid(), form.errors)
                self.assertEqual(len(lote), count)
                self.assertTrue(all(type(item) is form_class for item in lote))
                self.assertIsNot(lote[0].instance, lote[1].instance)
                self.assertEqual([item.cleaned_data["archivo"] for item in lote], files)
                self.assertEqual(form.mobile_annex_upload_max_bytes, 209715200)
                self.assertTrue(form.fields["archivo"].widget.allow_multiple_selected)
                self.assertEqual(form.fields["archivo"].widget.attrs["data-mobile-annex-max-bytes"], "209715200")
                self.assertIn("200 MB en total", form.fields["archivo"].help_text)
                self.assertIn("15 MB" if form_class is PlanConsentimientoPDFForm else "50 MB", form.fields["archivo"].help_text)

    def test_one_byte_over_total_preserves_metadata_and_rejects_entire_batch(self):
        form, lote = self.prepare([upload(f"part-{index}.pdf", size=40 * 1024 * 1024) for index in range(5)] + [upload("extra.pdf", size=1)])
        self.assertFalse(form.is_valid())
        self.assertIn("200 MB en total", form.errors["archivo"][0])
        self.assertEqual(form.data["titulo"], "Examen sintético")
        with self.assertRaises(ValueError):
            guardar_lote(lote, lambda item: self.fail("Invalid batch must not save"))

    def test_total_cap_does_not_expand_canonical_individual_document_limits(self):
        for form_class, cap in ((ExamenPacienteForm, 50), (DocumentoClinicoPacienteForm, 50), (PlanConsentimientoPDFForm, 15)):
            form, _ = self.prepare([upload(size=cap * 1024 * 1024 + 1)], form_class)
            self.assertFalse(form.is_valid())
            self.assertIn(f"{cap} MB", form.errors["archivo"][0])

    def test_each_original_type_validator_runs_including_an_invalid_first_or_later_file(self):
        for form_class, bad in (
            (ExamenPacienteForm, lambda: upload("bad.mov", mime="video/quicktime")),
            (PlanConsentimientoPDFForm, lambda: upload("bad.png", mime="image/png")),
            (DocumentoClinicoPacienteForm, lambda: upload("bad.exe", mime="application/octet-stream")),
        ):
            for invalid_first in (True, False):
                files = [bad(), upload()] if invalid_first else [upload(), bad()]
                form, _ = self.prepare(files, form_class)
                self.assertFalse(form.is_valid())
                self.assertIn("archivo", form.errors)

    def test_document_word_compatibility_and_examination_image_mime_are_not_replaced(self):
        form, _ = self.prepare([upload("one.docx", mime="application/octet-stream"), upload()], DocumentoClinicoPacienteForm)
        self.assertTrue(form.is_valid(), form.errors)
        form, _ = self.prepare([upload("one.png", mime="image/png"), upload()], ExamenPacienteForm)
        self.assertTrue(form.is_valid(), form.errors)

    @override_settings(DATA_UPLOAD_MAX_NUMBER_FILES=1)
    def test_framework_count_policy_is_explicit_and_unknown_file_fields_cannot_be_dropped(self):
        form, _ = self.prepare([upload(), upload("two.pdf")])
        self.assertFalse(form.is_valid())
        self.assertEqual(form.fields["archivo"].widget.attrs["data-mobile-annex-max-files"], "1")
        form, _ = self.prepare([upload()], extra={"unexpected": [upload("other.pdf")]})
        self.assertFalse(form.is_valid())
        self.assertTrue(any("campo de archivo no permitido" in str(error) for error in form.errors["archivo"]))

    @override_settings(DATA_UPLOAD_MAX_NUMBER_FILES=None)
    def test_disabled_count_policy_is_not_replaced_with_an_arbitrary_limit(self):
        form, _ = self.prepare([upload(), upload("two.pdf")])
        self.assertTrue(form.is_valid(), form.errors)
        self.assertNotIn("data-mobile-annex-max-files", form.fields["archivo"].widget.attrs)

    def test_invalid_sizes_and_empty_files_keep_original_and_aggregate_errors(self):
        for size in (-1, True, None):
            file = upload()
            file.size = size
            form, _ = self.prepare([file])
            self.assertFalse(form.is_valid())
        empty = SimpleUploadedFile("empty.pdf", b"", content_type="application/pdf")
        form, _ = self.prepare([empty])
        self.assertFalse(form.is_valid())

    def test_web_other_companies_and_structured_disability_keep_single_file_contract(self):
        for form_class, slug, app in (
            (ExamenPacienteForm, "hospital_mia", False),
            (ExamenPacienteForm, "outside-clinics", True),
            (IncapacidadClinicaForm, "hospital_mia", True),
            (PacienteFotoEvolucionForm, "hospital_mia", False),
            (PacienteFotoEvolucionForm, "outside-clinics", True),
        ):
            form, lote = self.prepare([upload(size=3 * 1024 * 1024)], form_class, slug=slug, app=app)
            self.assertEqual(lote, [form])
            self.assertFalse(hasattr(form, "mobile_annex_upload_max_bytes"))
            if "archivo" in form.fields:
                self.assertFalse(form.fields["archivo"].widget.allow_multiple_selected)
        original = ExamenPacienteForm()
        self.assertFalse(original.fields["archivo"].widget.allow_multiple_selected)


class MobileAnnexTransportAliasTests(SimpleTestCase):
    def test_only_supported_mobile_upload_links_use_dedicated_aliases(self):
        patient = SimpleNamespace(pk=123)
        cases = (("examen", None, "clinica_subir_examen_paciente_app"),
                 ("evolucion", None, "clinica_registrar_foto_evolucion_app"),
                 ("consentimiento", None, "clinica_subir_consentimiento_paciente_app"),
                 ("documento", "documento", "clinica_subir_documento_categoria_paciente_app"))
        for slug in SLUGS:
            company = SimpleNamespace(slug=slug)
            for kind, category, route in cases:
                url = url_anexo_app(company, patient, kind, category, subir=True)
                self.assertTrue(url.endswith("/app/?app=1"))
                match = resolve(url.split("?", 1)[0])
                self.assertEqual(match.url_name, route)
                self.assertIs(match.func, subir_anexo_app)
                self.assertEqual(match.kwargs["clase"], kind)
                self.assertNotIn("/subir/app/", url_anexo_app(company, patient, kind, category))
            self.assertNotIn("/subir/app/", url_anexo_app(company, patient, "documento", "incapacidad", subir=True))
            self.assertIn("/evolucion/registrar/app/", url_anexo_app(company, patient, "evolucion", subir=True))
        other = SimpleNamespace(slug="outside-clinics")
        self.assertNotIn("/subir/app/", url_anexo_app(other, patient, "examen", subir=True))

    def test_aliases_delegate_to_the_original_view_without_reading_post_files(self):
        class NoBody:
            def __get__(self, instance, owner):
                raise AssertionError("The alias must not parse the upload body")
        class Request:
            method = "POST"
            GET = QueryDict("app=1")
            POST = NoBody()
            FILES = NoBody()
            user = SimpleNamespace(is_authenticated=True)
        request = Request()
        for slug in SLUGS:
            for kind, category, name in (("examen", None, "subir_examen_paciente"),
                                         ("evolucion", None, "registrar_foto_evolucion"),
                                         ("consentimiento", None, "subir_consentimiento_paciente"),
                                         ("documento", "documento", "subir_documento_clinico_paciente")):
                with patch("clinica.views." + name, return_value=HttpResponse("SYNTHETIC")) as original:
                    response = subir_anexo_app(request, slug, 123, kind, category)
                    self.assertEqual(response.status_code, 200)
                    original.assert_called_once_with(request, slug, 123, *([category] if category else []))

    def test_transport_alias_rejects_non_app_other_tenants_and_unsupported_classes(self):
        request = SimpleNamespace(method="POST", GET=QueryDict("app=1"), user=SimpleNamespace(is_authenticated=True))
        for slug, kind, category in (("outside-clinics", "examen", None), ("hospital_mia", "unknown", None),
                                     ("hospital_mia", "documento", "incapacidad"), ("hospital_mia", "documento", "unknown")):
            with self.assertRaises(Http404):
                subir_anexo_app(request, slug, 123, kind, category)
        request.GET = QueryDict()
        with self.assertRaises(Http404):
            subir_anexo_app(request, "hospital_mia", 123, "examen")

    def test_alias_retains_the_same_existing_granular_upload_permission(self):
        from core.clinical_permissions import permiso_clinica_granular
        for path in ("pacientes/123/examenes/subir/app/", "pacientes/123/consentimientos/subir/app/",
                     "pacientes/123/evolucion/registrar/app/",
                     "pacientes/123/documentos/documento/subir/app/"):
            for method in ("GET", "POST"):
                self.assertEqual(permiso_clinica_granular(path, method, v2=True), "puede_subir_anexos_clinicos")


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
                   STORAGES={"default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
                             "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}})
class MobileAnnexBatchIntegrationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.companies, cls.patients = {}, {}
        module, _ = Modulo.objects.get_or_create(codigo="clinica_medica", defaults={"nombre": "Clínica sintética"})
        for index, slug in enumerate(SLUGS, 1):
            company = Empresa.objects.create(nombre="Anexos QA " + slug, slug=slug, rtn="ANNEX-BATCH-" + str(index), tipo_solucion="clinica")
            EmpresaModulo.objects.get_or_create(empresa=company, modulo=module, defaults={"activo": True})
            cls.companies[slug] = company
            cls.patients[slug] = Paciente.objects.create(empresa=company, nombre="Paciente sintético", expediente_codigo="ANNEX-QA-" + str(index))
        cls.company = cls.companies["hospital_mia"]
        role = RolSistema.objects.create(nombre="Lotes anexos QA", codigo="annex-batch-qa", es_rol_clinico=True,
            usa_permisos_clinicos_granulares=True, puede_ver_pacientes=True, puede_ver_datos_generales_paciente=True,
            puede_ver_anexos_clinicos=True, puede_subir_anexos_clinicos=True)
        cls.user = Usuario.objects.create_user(username="annex-batch-synthetic", password="test", empresa=cls.company, rol_sistema=role)
        cls.user.empresas_acceso.add(*cls.companies.values())

    def setUp(self):
        self.client.force_login(self.user)
        for transport in ("EmailMultiAlternatives.send", "subir_documento_whatsapp", "enviar_documento_whatsapp"):
            patcher = patch("clinica.views." + transport)
            mocked = patcher.start()
            self.addCleanup(patcher.stop)
            self.addCleanup(mocked.assert_not_called)

    def url(self, route, slug="hospital_mia", category=None, app=True):
        args = [slug, self.patients[slug].pk] + ([category] if category else [])
        return reverse(route, args=args) + ("?app=1" if app else "")

    def test_all_four_apps_save_each_document_through_original_metadata_actor_and_storage(self):
        routes = ((ExamenPacienteForm, ExamenPaciente, "clinica_subir_examen_paciente", None),
                  (PlanConsentimientoPDFForm, ConsentimientoClinico, "clinica_subir_consentimiento_paciente", None),
                  (DocumentoClinicoPacienteForm, DocumentoClinicoPaciente, "clinica_subir_documento_categoria_paciente", "documento"))
        for slug in SLUGS:
            for form_class, model, route, category in routes:
                data = data_for(form_class)
                files = [upload("same.pdf"), upload("same.pdf")]
                data["archivo"] = files
                response = self.client.post(self.url(route, slug, category), data)
                self.assertEqual(response.status_code, 302, getattr(response, "context", None))
                records = list(model.objects.filter(empresa=self.companies[slug], paciente=self.patients[slug]))
                self.assertEqual(len(records), 2)
                self.assertEqual(len({record.archivo.name for record in records}), 2)
                for record in records:
                    self.assertEqual(record.titulo, data["titulo"])
                    self.assertTrue(record.archivo.storage.exists(record.archivo.name))
                    actor = getattr(record, "subido_por_id", getattr(record, "creado_por_id", None))
                    if model is not ConsentimientoClinico:
                        self.assertEqual(actor, self.user.pk)
                    else:
                        self.assertEqual(record.contenido, "Plan de consentimiento firmado cargado en PDF.")
                    self.assertTrue(RegistroAuditoria.objects.filter(modelo=model._meta.model_name, objeto_id=str(record.pk), usuario=self.user).exists())

    def test_later_invalid_file_saves_no_rows_or_audit_and_keeps_shared_metadata(self):
        before = (ExamenPaciente.objects.count(), RegistroAuditoria.objects.count())
        data = data_for(ExamenPacienteForm)
        data["archivo"] = [upload(), upload("bad.mov", mime="video/quicktime")]
        response = self.client.post(self.url("clinica_subir_examen_paciente"), data)
        self.assertEqual(response.status_code, 200)
        self.assertIn("archivo", response.context["form"].errors)
        self.assertEqual(response.context["form"].data["titulo"], data["titulo"])
        self.assertEqual((ExamenPaciente.objects.count(), RegistroAuditoria.objects.count()), before)

    def test_real_two_hundred_mib_multipart_body_limit_and_one_byte_over(self):
        # Use real disk storage and Django's normal temporary upload handler.
        # InMemoryStorage unlinks an open TemporaryUploadedFile on Windows;
        # that fixture-only limitation must not mask the application boundary.
        with TemporaryDirectory(prefix="dv-annex-200mb-test-") as root, override_settings(
            MEDIA_ROOT=root, FILE_UPLOAD_TEMP_DIR=root,
            STORAGES={"default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
                      "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}},
        ):
            expected_hash = hashlib.sha256(b"x" * (MAX_FILES_BYTES // 5)).hexdigest()
            for extra, status in ((0, 302), (1, 200)):
                data = data_for(ExamenPacienteForm)
                data["archivo"] = [SimpleUploadedFile(f"part-{index}.pdf", b"x" * (MAX_FILES_BYTES // 5), content_type="application/pdf") for index in range(5)]
                if extra:
                    data["archivo"].append(SimpleUploadedFile("extra.pdf", b"x", content_type="application/pdf"))
                before = ExamenPaciente.objects.count()
                response = self.client.post(self.url("clinica_subir_examen_paciente_app"), data)
                self.assertEqual(response.status_code, status)
                self.assertEqual(ExamenPaciente.objects.count(), before + (5 if extra == 0 else 0))
                if extra == 0:
                    records = list(ExamenPaciente.objects.all())
                    self.assertEqual(len(records), 5)
                    for record in records:
                        digest = hashlib.sha256()
                        with Path(record.archivo.path).open("rb") as stream:
                            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                                digest.update(chunk)
                        self.assertEqual(record.archivo.size, 40 * 1024 * 1024)
                        self.assertEqual(digest.hexdigest(), expected_hash)
                    self.assertEqual(sum(record.archivo.size for record in records), MAX_FILES_BYTES)
                else:
                    self.assertIn("200 MB en total", str(response.context["form"].errors))

    def test_all_four_aliases_keep_original_save_audit_and_mobile_rendering(self):
        for slug in SLUGS:
            for form_class, model, route, category in (
                (ExamenPacienteForm, ExamenPaciente, "clinica_subir_examen_paciente_app", None),
                (PlanConsentimientoPDFForm, ConsentimientoClinico, "clinica_subir_consentimiento_paciente_app", None),
                (DocumentoClinicoPacienteForm, DocumentoClinicoPaciente, "clinica_subir_documento_categoria_paciente_app", "documento"),
            ):
                url = self.url(route, slug, category)
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                self.assertTemplateUsed(response, "clinica/mobile_annex_form.html")
                self.assertContains(response, "209715200")
                self.assertContains(response, 'action="' + url.replace("&", "&amp;") + '"')
                data = data_for(form_class)
                data["archivo"] = [upload("one.pdf"), upload("two.pdf")]
                response = self.client.post(url, data)
                self.assertEqual(response.status_code, 302)
                self.assertEqual(model.objects.filter(empresa=self.companies[slug], paciente=self.patients[slug]).count(), 2)

    def test_batch_database_and_audit_roll_back_if_second_original_save_raises(self):
        company, patient = self.company, self.patients["hospital_mia"]
        request = SimpleNamespace(method="POST", POST=data_for(ExamenPacienteForm), GET=QueryDict("app=1"),
                                  FILES=MultiValueDict({"archivo": [upload(), upload("two.pdf")]}))
        with patch("clinica.mobile_annex_uploads.es_anexos_app", return_value=True):
            form, lote = preparar_lote(request, company, ExamenPacienteForm, empresa=company)
        self.assertTrue(form.is_valid(), form.errors)
        before = (ExamenPaciente.objects.count(), RegistroAuditoria.objects.count())
        calls = []
        def save(candidate):
            calls.append(candidate)
            record = candidate.save(commit=False)
            record.empresa, record.paciente, record.subido_por = company, patient, self.user
            record.save()
            if len(calls) == 2:
                raise RuntimeError("SYNTHETIC ROLLBACK")
            return record
        with self.assertRaisesMessage(RuntimeError, "SYNTHETIC ROLLBACK"):
            guardar_lote(lote, save)
        self.assertEqual((ExamenPaciente.objects.count(), RegistroAuditoria.objects.count()), before)

    def test_web_single_file_limit_and_widget_are_unchanged(self):
        response = self.client.get(self.url("clinica_subir_examen_paciente", app=False))
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context["form"].fields["archivo"].widget.allow_multiple_selected)
        data = data_for(ExamenPacienteForm)
        data["archivo"] = SimpleUploadedFile("three.pdf", b"x" * (3 * 1024 * 1024), content_type="application/pdf")
        response = self.client.post(self.url("clinica_subir_examen_paciente", app=False), data)
        self.assertEqual(response.status_code, 302)

    def test_reader_and_foreign_patient_are_still_denied_before_batch_processing(self):
        role = RolSistema.objects.create(nombre="Anexos lectura QA", codigo="annex-batch-read-qa", es_rol_clinico=True,
            usa_permisos_clinicos_granulares=True, puede_ver_pacientes=True, puede_ver_anexos_clinicos=True)
        self.user.rol_sistema = role
        self.user.save(update_fields=["rol_sistema"])
        data = data_for(ExamenPacienteForm)
        data["archivo"] = [upload(), upload("two.pdf")]
        request = RequestFactory().post(self.url("clinica_subir_examen_paciente"), data)
        request.user = self.user
        with patch("clinica.mobile_annex_uploads.preparar_lote") as prepare:
            with self.assertRaises(PermissionDenied):
                views.subir_examen_paciente(request, "hospital_mia", self.patients["hospital_mia"].pk)
            prepare.assert_not_called()
        alias_request = RequestFactory().post(self.url("clinica_subir_examen_paciente_app"), data_for(ExamenPacienteForm))
        alias_request.user = self.user
        with patch("clinica.mobile_annex_uploads.preparar_lote") as prepare:
            with self.assertRaises(PermissionDenied):
                subir_anexo_app(alias_request, "hospital_mia", self.patients["hospital_mia"].pk, "examen")
            prepare.assert_not_called()
        self.user.rol_sistema = None
        self.user.is_superuser = True
        self.user.save(update_fields=["rol_sistema", "is_superuser"])
        foreign = reverse("clinica_subir_examen_paciente", args=["hospital_mia", self.patients["medical_spa"].pk]) + "?app=1"
        request = RequestFactory().post(foreign, data_for(ExamenPacienteForm))
        request.user = self.user
        with patch("clinica.mobile_annex_uploads.preparar_lote") as prepare:
            with self.assertRaises(Http404):
                views.subir_examen_paciente(request, "hospital_mia", self.patients["medical_spa"].pk)
            prepare.assert_not_called()
        with patch("clinica.mobile_annex_uploads.preparar_lote") as prepare:
            with self.assertRaises(Http404):
                subir_anexo_app(request, "hospital_mia", self.patients["medical_spa"].pk, "examen")
            prepare.assert_not_called()
