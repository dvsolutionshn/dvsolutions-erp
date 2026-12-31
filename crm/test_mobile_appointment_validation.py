"""Synthetic no-network checks: canonical review and native iframe replies."""
from datetime import timedelta
import json
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django import forms
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.http import HttpResponse, HttpResponseRedirect, QueryDict
from django.middleware.csrf import _get_new_csrf_string
from django.test import Client, RequestFactory, SimpleTestCase, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from django.utils.datastructures import MultiValueDict

from clinica.models import CitaClinica, Paciente, PacienteFotoEvolucion, ProfesionalSalud, ServicioClinico
from core.models import Empresa, EmpresaModulo, Modulo, RegistroAuditoria, RolSistema, Usuario
from . import mobile_appointment_validation as validation, views
from .forms import CitaClienteForm, MultipleFileField
from .mobile_surgery_uploads import MAX_FILES_BYTES, configurar_subida_cirugia_app
from .models import CitaCirugiaFoto, CitaCliente


SLUGS = tuple(sorted(validation.APP_SLUGS))
ATTEMPT = "a1" * 16


def metadata(*, size=1, name="synthetic.jpg", mime="image/jpeg", field="fotos_cirugia"):
    return {"field": field, "name": name, "size": size, "type": mime, "lastModified": 1}


class ReviewForm(forms.Form):
    titulo = forms.CharField(label="Título de la cita")
    fotos_cirugia = MultipleFileField(required=False, label="Fotos o videos")


class AppointmentValidationPolicyTests(SimpleTestCase):
    def request(self, *, slug="hospital_mia", data=None, review=True, path=None, method="post"):
        route = path or reverse("agenda_mobile", args=[slug])
        headers = {"HTTP_X_VALIDAR_CITA_APP": "1"} if review else {}
        return getattr(RequestFactory(), method)(route, data or {}, **headers)

    def form(self, data=None, *, slug="hospital_mia", prefix=None):
        company = SimpleNamespace(pk=1, slug=slug)
        result = ReviewForm({"titulo": "Cita sintética", **(data or {})}, prefix=prefix)
        result.empresa = company
        configurar_subida_cirugia_app(result, company)
        return result, company

    def review(self, entries=None, *, form_data=None, slug="hospital_mia", callback=None, raw=None):
        payload = {validation.FILES_FIELD: raw if raw is not None else json.dumps(entries or [])}
        request = self.request(slug=slug, data=payload)
        form, company = self.form(form_data, slug=slug)
        return validation.revisar_formulario_app(request, form, company, revisar_dia=callback), form, request

    def test_only_post_header_and_exact_four_app_paths_opt_in_without_reading_post(self):
        class UnparsedRequest:
            method = "POST"
            headers = {validation.REVIEW_HEADER: "1"}
            @property
            def POST(self):
                raise AssertionError("Detector must not parse POST before authorization")
            @property
            def FILES(self):
                raise AssertionError("Detector must not parse FILES before authorization")
        request = UnparsedRequest()
        for slug in SLUGS:
            company = SimpleNamespace(slug=slug)
            request.path = reverse("agenda_mobile", args=[slug])
            self.assertTrue(validation.es_revision_app(request, company))
            request.path += "outside/"
            self.assertFalse(validation.es_revision_app(request, company))
        request.path = reverse("agenda_mobile", args=["hospital_mia"])
        self.assertFalse(validation.es_revision_app(request, SimpleNamespace(slug="outside_scope")))
        for method, review in (("get", True), ("post", False)):
            request = self.request(method=method, review=review)
            self.assertFalse(validation.es_revision_app(request, SimpleNamespace(slug="hospital_mia")))

    def test_invalid_canonical_form_returns_messages_labels_and_never_calls_warning(self):
        callback = Mock(side_effect=AssertionError("Do not review same-day warnings on an invalid form"))
        response, form, _ = self.review(form_data={"titulo": ""}, callback=callback)
        body = json.loads(response.content)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(body["valid"])
        self.assertEqual(body["version"], 1)
        self.assertIn("titulo", body["errors"])
        self.assertEqual(body["labels"]["titulo"], "Título de la cita")
        self.assertEqual(body["labels"]["__all__"], "Formulario")
        self.assertIsNone(body["aviso"])
        self.assertEqual(response["Cache-Control"], "private, no-store")
        callback.assert_not_called()

    def test_valid_review_calls_exact_callback_and_never_replaces_form_file_data(self):
        aviso = {"citas": ["Cita sintética del mismo día"], "token": "synthetic-only"}
        callback = Mock(return_value=aviso)
        response, form, request = self.review([metadata()], callback=callback)
        body = json.loads(response.content)
        self.assertTrue(body["valid"])
        self.assertEqual(body["errors"], {})
        self.assertEqual(body["aviso"], aviso)
        callback.assert_called_once_with(request, form)
        self.assertFalse(form.files)
        self.assertEqual(form.cleaned_data["fotos_cirugia"], [])

    def test_metadata_exact_500_mib_and_one_byte_over_reuse_canonical_hook(self):
        exact = [metadata(name="one.jpg", size=250 * 1024 * 1024), metadata(name="two.mov", mime="video/quicktime", size=250 * 1024 * 1024)]
        response, form, _ = self.review(exact)
        self.assertTrue(json.loads(response.content)["valid"])
        self.assertEqual(form.cleaned_data["fotos_cirugia"], [])
        exact[-1]["size"] += 1
        response, _, _ = self.review(exact)
        self.assertFalse(json.loads(response.content)["valid"])
        self.assertIn("500 MB", json.loads(response.content)["errors"]["fotos_cirugia"][0])

    def test_original_empty_and_incompatible_file_errors_are_preserved(self):
        for item in (metadata(size=0), metadata(name="not-media.pdf", mime="application/pdf")):
            response, _, _ = self.review([item])
            self.assertFalse(json.loads(response.content)["valid"])
            self.assertIn("fotos_cirugia", json.loads(response.content)["errors"])

    def test_metadata_objects_have_no_bytes_and_names_use_actual_multipart_sanitization(self):
        request = self.request(data={validation.FILES_FIELD: json.dumps([metadata(name="../folder\\synthetic\u0000.jpg")])})
        form, company = self.form()
        field = form.fields["fotos_cirugia"]
        with patch.object(field, "clean", wraps=field.clean) as clean:
            response = validation.revisar_formulario_app(request, form, company)
        self.assertTrue(json.loads(response.content)["valid"])
        reviewed = clean.call_args.args[0][0]
        self.assertIs(type(reviewed), SimpleNamespace)
        self.assertEqual(reviewed.name, "synthetic.jpg")
        self.assertFalse(hasattr(reviewed, "read"))
        self.assertFalse(hasattr(reviewed, "chunks"))
        self.assertFalse(form.files)

    def test_malformed_json_schema_count_and_64_kib_fail_closed(self):
        invalid = ("{", "{}", '"not a list"', "x" * (validation.MAX_METADATA_BYTES + 1))
        for raw in invalid:
            response, _, _ = self.review(raw=raw)
            self.assertFalse(json.loads(response.content)["valid"])
        for item in (metadata(size=True), metadata(size=-1), metadata(size=1.5), metadata(mime=None),
                     metadata(field="foreign_upload"), {**metadata(), "body": "must not send bytes"}):
            response, _, _ = self.review([item])
            self.assertFalse(json.loads(response.content)["valid"])
        with override_settings(DATA_UPLOAD_MAX_NUMBER_FILES=1):
            response, _, _ = self.review([metadata(), metadata(name="two.jpg")])
            self.assertFalse(json.loads(response.content)["valid"])
        with override_settings(DATA_UPLOAD_MAX_NUMBER_FILES=None):
            response, _, _ = self.review([metadata(name=f"part-{index}.jpg") for index in range(101)])
            self.assertTrue(json.loads(response.content)["valid"])

    def test_absent_or_disabled_upload_field_and_prefixed_field_are_not_bypassed(self):
        for disabled in (False, True):
            request = self.request(data={validation.FILES_FIELD: json.dumps([metadata()])})
            form, company = self.form()
            if disabled:
                form.fields["fotos_cirugia"].disabled = True
            else:
                form.fields.pop("fotos_cirugia")
            response = validation.revisar_formulario_app(request, form, company)
            self.assertFalse(json.loads(response.content)["valid"])
        form, company = self.form(prefix="review")
        form.data = {"review-titulo": "Cita prefijada"}
        request = self.request(data={validation.FILES_FIELD: json.dumps([metadata(field="review-fotos_cirugia")])})
        self.assertTrue(json.loads(validation.revisar_formulario_app(request, form, company).content)["valid"])

    def test_real_upload_in_review_is_rejected_before_form_validation_or_callback(self):
        class UnreadUpload(SimpleUploadedFile):
            def read(self, *args, **kwargs):
                raise AssertionError("Review must not read upload bytes")
        request = self.request(data={"titulo": "Synthetic"})
        request._load_post_and_files()
        file = UnreadUpload("synthetic.jpg", b"x", content_type="image/jpeg")
        request._files = MultiValueDict({"fotos_cirugia": [file]})
        form, company = self.form()
        callback = Mock()
        with patch.object(form, "is_valid", side_effect=AssertionError("Actual files must be rejected before validation")):
            response = validation.revisar_formulario_app(request, form, company, callback)
        self.assertEqual(response.status_code, 400)
        self.assertFalse(json.loads(response.content)["valid"])
        callback.assert_not_called()

    def test_iframe_invalid_reply_preserves_errors_warning_and_safe_headers(self):
        form, company = self.form({"titulo": ""})
        form.aviso_dia = {"citas": ["Sintética"], "token": "synthetic"}
        request = self.request(review=False, data={validation.ATTEMPT_FIELD: ATTEMPT})
        response = validation.responder_invalido_app(request, form, company)
        body = json.loads(response.content)
        self.assertEqual(response.status_code, 422)
        self.assertEqual(body["status"], "invalid")
        self.assertEqual(body["attempt"], ATTEMPT)
        self.assertEqual(body["aviso"], form.aviso_dia)
        self.assertIn("titulo", body["errors"])
        self.assertEqual(response["X-Frame-Options"], "SAMEORIGIN")
        self.assertEqual(response["X-Content-Type-Options"], "nosniff")
        self.assertTrue(response["Content-Type"].startswith("application/json"))
        valid, _ = self.form()
        self.assertIsNone(validation.responder_invalido_app(request, valid, company))

    def test_only_valid_attempt_on_exact_app_path_converts_canonical_redirect(self):
        for slug in SLUGS:
            company = SimpleNamespace(slug=slug)
            request = self.request(slug=slug, review=False, data={validation.ATTEMPT_FIELD: ATTEMPT})
            location = reverse("agenda_mobile", args=[slug]) + "?vista=dia&fecha=2027-03-10"
            original = HttpResponseRedirect(location)
            response = validation.responder_guardado_app(request, company, original)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(json.loads(response.content), {"version": 1, "status": "saved", "attempt": ATTEMPT, "redirect": location})
            self.assertIsNone(response.get("Location"))
            self.assertEqual(original.status_code, 302)
        company = SimpleNamespace(slug="hospital_mia")
        original = HttpResponseRedirect(reverse("agenda_mobile", args=[company.slug]))
        for attempt in ("", "x" * 32, "a" * 31, "a" * 33, " " + ATTEMPT):
            request = self.request(review=False, data={validation.ATTEMPT_FIELD: attempt})
            self.assertIs(validation.responder_guardado_app(request, company, original), original)
        request = self.request(review=False, path="/hospital_mia/dashboard/citas/", data={validation.ATTEMPT_FIELD: ATTEMPT})
        self.assertIs(validation.responder_guardado_app(request, company, original), original)

    def test_unsafe_or_other_portal_redirect_after_save_is_unknown_not_invalid(self):
        company = SimpleNamespace(slug="hospital_mia")
        request = self.request(review=False, data={validation.ATTEMPT_FIELD: ATTEMPT})
        for location, status in (("https://outside.invalid/path", 302), ("//outside.invalid/", 302),
                (reverse("agenda_mobile", args=["medical_spa"]), 302), ("/acceso/", 302),
                (reverse("agenda_mobile", args=[company.slug]) + "#editor", 302),
                (reverse("agenda_mobile", args=[company.slug]), 303)):
            original = HttpResponse(status=status, headers={"Location": location})
            response = validation.responder_guardado_app(request, company, original)
            body = json.loads(response.content)
            self.assertEqual(response.status_code, 400)
            self.assertEqual(body["status"], "unknown")
            self.assertNotIn("redirect", body)
            self.assertIn("antes de volver a enviar", body["errors"]["__all__"][0])

    def test_optional_markup_flag_does_not_change_permissions_or_form_fields(self):
        form, _ = self.form()
        fields = dict(form.fields)
        for slug in (*SLUGS, "outside_scope"):
            self.assertEqual(validation.configurar_validacion_app(form, SimpleNamespace(slug=slug)), slug in SLUGS)
            self.assertEqual(form.fields, fields)


class AppointmentValidationIntegrationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.companies = {}
        module, _ = Modulo.objects.get_or_create(codigo="clinica_medica", defaults={"nombre": "Clínica sintética"})
        for index, slug in enumerate(SLUGS, 1):
            company = Empresa.objects.create(nombre="VALIDATION SYNTHETIC " + slug, slug=slug, rtn="VAL-SYN-" + str(index), tipo_solucion="clinica", estado_licencia="activa")
            cls.companies[slug] = company
            EmpresaModulo.objects.get_or_create(empresa=company, modulo=module, defaults={"activo": True})
        cls.company = cls.companies["hospital_mia"]
        cls.patient = Paciente.objects.create(empresa=cls.company, nombre="Paciente sintético de validación", expediente_codigo="VALIDATION-SYNTHETIC")
        cls.provider = ProfesionalSalud.objects.create(empresa=cls.company, nombre="Dr. Luis González")
        cls.service = ServicioClinico.objects.create(empresa=cls.company, nombre="Cirugía sintética de validación", categoria="cirugia", duracion_minutos=60)
        cls.user = Usuario.objects.create_superuser(username="appointment-validation-synthetic", email="", password="test-only", empresa=cls.company)
        cls.user.empresas_acceso.add(*cls.companies.values())
        cls.provider.usuario = cls.user
        cls.provider.save(update_fields=["usuario"])
        for company in cls.companies.values():
            CitaClienteForm(empresa=company)  # Catalog initialization belongs to fixture setup, not review.

    def setUp(self):
        self.client.force_login(self.user)
        for name in ("crm.views._programar_whatsapp_cita", "crm.views.programar_notificaciones_cita"):
            patcher = patch(name)
            patcher.start()
            self.addCleanup(patcher.stop)

    def url(self, slug="hospital_mia"):
        return reverse("agenda_mobile", args=[slug])

    def data(self, **changes):
        day = timezone.localdate() + timedelta(days=40)
        result = {"paciente": str(self.patient.pk), "servicio_clinico": str(self.service.pk),
            "profesional_salud": str(self.provider.pk), "fecha_cita": day.isoformat(), "hora_cita": "09:00", "periodo_cita": "AM",
            "cirugia_hora_fin": "10:00", "cirugia_periodo_fin": "AM", "cirugia_detalle": "Cirugía sintética sin datos clínicos",
            "estado": "pendiente", validation.FILES_FIELD: json.dumps([metadata(name=f"synthetic-{index}.jpg") for index in range(35)])}
        result.update(changes)
        return result

    def snapshot(self):
        return {model._meta.label: list(model.objects.order_by("pk").values()) for model in
            (Paciente, CitaCliente, CitaClinica, CitaCirugiaFoto, PacienteFotoEvolucion, RegistroAuditoria, ProfesionalSalud, ServicioClinico)}

    def assert_review_readonly(self, slug, data):
        before = self.snapshot()
        with patch("crm.views._guardar_cita_formulario", side_effect=AssertionError("Review must not save")), \
             patch("crm.views._asegurar_pacientes_empresas_clinicas", side_effect=AssertionError("Review must not initialize patients")), \
             CaptureQueriesContext(connection) as queries:
            response = self.client.post(self.url(slug), data, HTTP_X_VALIDAR_CITA_APP="1")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response["Content-Type"].startswith("application/json"))
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(any(row["sql"].lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE", "CREATE", "ALTER", "DROP")) for row in queries))
        return response.json()

    def test_missing_surgery_detail_then_correction_uses_same_canonical_rules_in_four_apps(self):
        for slug in SLUGS:
            body = self.assert_review_readonly(slug, self.data(cirugia_detalle=""))
            self.assertFalse(body["valid"])
            self.assertIn("cirugia_detalle", body["errors"])
            body = self.assert_review_readonly(slug, self.data())
            self.assertTrue(body["valid"], body)
            self.assertEqual(body["errors"], {})

    def test_other_canonical_errors_are_reported_before_any_upload_or_write(self):
        for changes, field in (({"cirugia_hora_fin": "08:00"}, "cirugia_hora_fin"),
                               ({"hora_cita": ""}, "hora_cita"),
                               ({"pagada": "on", "cortesia": "on"}, "cortesia")):
            body = self.assert_review_readonly("hospital_mia", self.data(**changes))
            self.assertFalse(body["valid"])
            self.assertIn(field, body["errors"])

    def test_editing_is_validated_without_persisting_the_changed_instance(self):
        start = timezone.now() + timedelta(days=40)
        appointment = CitaCliente.objects.create(empresa=self.company, paciente=self.patient, servicio_clinico=self.service,
            profesional_salud=self.provider, titulo="Cita sintética", fecha_hora=start, duracion_minutos=60,
            cirugia_detalle="Original", cirugia_fin_estimada=start + timedelta(hours=1))
        body = self.assert_review_readonly("hospital_mia", self.data(cita_id=str(appointment.pk), cirugia_detalle=""))
        self.assertFalse(body["valid"])
        appointment.refresh_from_db()
        self.assertEqual(appointment.cirugia_detalle, "Original")

    def test_real_invalid_native_multipart_returns_iframe_json_without_saving_files(self):
        before = (CitaCliente.objects.count(), CitaCirugiaFoto.objects.count(), PacienteFotoEvolucion.objects.count())
        data = self.data(cirugia_detalle="", **{validation.ATTEMPT_FIELD: ATTEMPT})
        data["fotos_cirugia"] = SimpleUploadedFile("synthetic.jpg", b"x", content_type="image/jpeg")
        response = self.client.post(self.url(), data)
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["status"], "invalid")
        self.assertEqual(response.json()["attempt"], ATTEMPT)
        self.assertIn("cirugia_detalle", response.json()["errors"])
        self.assertEqual(response["X-Frame-Options"], "SAMEORIGIN")
        self.assertEqual((CitaCliente.objects.count(), CitaCirugiaFoto.objects.count(), PacienteFotoEvolucion.objects.count()), before)

    def test_validation_error_during_final_save_returns_same_attempt_without_retry(self):
        data = self.data(**{validation.ATTEMPT_FIELD: ATTEMPT})
        def late_conflict(request, company, form, instance):
            form.aviso_dia = {"citas": ["Conflicto sintético posterior"], "token": "synthetic-only"}
            raise ValidationError("El horario cambió después de la revisión.")
        before = CitaCliente.objects.count()
        with patch("crm.views._guardar_cita_formulario", side_effect=late_conflict) as save:
            response = self.client.post(self.url(), data)
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["attempt"], ATTEMPT)
        self.assertEqual(response.json()["status"], "invalid")
        self.assertIsNotNone(response.json()["aviso"])
        self.assertEqual(save.call_count, 1)
        self.assertEqual(CitaCliente.objects.count(), before)

    def test_csrf_and_original_permissions_still_run_before_review(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        before_csrf = self.snapshot()
        with patch("crm.mobile_appointment_validation.revisar_formulario_app", side_effect=AssertionError("CSRF must run first")):
            response = client.post(self.url(), self.data(), HTTP_X_VALIDAR_CITA_APP="1")
        # This project's existing CSRF failure view redirects to company login;
        # do not replace that behavior merely to make this helper test a 403.
        self.assertIn(response.status_code, (302, 403))
        if response.status_code == 302:
            self.assertEqual(response["Location"], reverse("empresa_login", args=["hospital_mia"]))
        self.assertEqual(self.snapshot(), before_csrf)
        token = _get_new_csrf_string()
        client.cookies["csrftoken"] = token
        response = client.post(self.url(), self.data(csrfmiddlewaretoken=token), HTTP_X_VALIDAR_CITA_APP="1")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["valid"])
        role = RolSistema.objects.create(nombre="Sólo lectura sintética", codigo="validation-reader-synthetic", es_rol_clinico=True,
            usa_permisos_clinicos_granulares=True, puede_ver_calendario=True, puede_ver_pacientes=True)
        reader = Usuario.objects.create_user(username="validation-reader-only", password="test-only", empresa=self.company, rol_sistema=role)
        self.client.force_login(reader)
        before = CitaCliente.objects.count()
        with patch("crm.mobile_appointment_validation.revisar_formulario_app", side_effect=AssertionError("Original permission check must run first")):
            response = self.client.post(self.url(), self.data(), HTTP_X_VALIDAR_CITA_APP="1")
        self.assertIn(response.status_code, (302, 403))
        self.assertEqual(CitaCliente.objects.count(), before)

    def test_attempt_marker_is_not_authorization_for_anonymous_or_other_company_user(self):
        data = self.data(**{validation.ATTEMPT_FIELD: ATTEMPT})
        anonymous = Client()
        before = self.snapshot()
        with patch("crm.mobile_appointment_validation.revisar_formulario_app", side_effect=AssertionError("Authentication must run first")):
            response = anonymous.post(self.url(), data, HTTP_X_VALIDAR_CITA_APP="1")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.snapshot(), before)
        role = RolSistema.objects.create(nombre="Otra empresa sintética", codigo="validation-other-company-synthetic",
            es_rol_clinico=True, usa_permisos_clinicos_granulares=True,
            puede_ver_calendario=True, puede_crear_citas=True, puede_ver_pacientes=True)
        outsider = Usuario.objects.create_user(username="validation-other-company", password="test-only",
            empresa=self.companies["medical_spa"], rol_sistema=role)
        self.client.force_login(outsider)
        before = self.snapshot()
        with patch("crm.mobile_appointment_validation.revisar_formulario_app", side_effect=AssertionError("Company authorization must run first")):
            response = self.client.post(self.url(), data, HTTP_X_VALIDAR_CITA_APP="1")
        self.assertIn(response.status_code, (302, 403))
        self.assertEqual(self.snapshot(), before)

    def test_final_success_still_uses_original_saves_and_returns_relative_app_redirect(self):
        data = self.data(**{validation.ATTEMPT_FIELD: ATTEMPT})
        data["fotos_cirugia"] = SimpleUploadedFile("synthetic.jpg", b"x", content_type="image/jpeg")
        before = CitaCliente.objects.count()
        response = self.client.post(self.url(), data)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "saved")
        self.assertEqual(response.json()["attempt"], ATTEMPT)
        self.assertTrue(response.json()["redirect"].startswith(self.url() + "?"))
        self.assertEqual(CitaCliente.objects.count(), before + 1)
        appointment = CitaCliente.objects.latest("pk")
        self.assertEqual(appointment.paciente_id, self.patient.pk)
        self.assertEqual(CitaCirugiaFoto.objects.filter(cita=appointment).count(), 1)
