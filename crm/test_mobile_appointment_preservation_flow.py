"""Synthetic full-view checks: review never saves, iframe errors retain a retry."""
from datetime import timedelta
from io import BytesIO
import json
from unittest.mock import patch

from PIL import Image
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import Client, RequestFactory, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from clinica.models import Paciente, PacienteFotoEvolucion, ProfesionalSalud, ServicioClinico
from core.models import Empresa, EmpresaModulo, Modulo, RegistroAuditoria, RolSistema, Usuario
from crm import views
from crm.forms import CitaClienteForm
from crm.models import CitaCirugiaFoto, CitaCliente, ConfiguracionCRM


SLUGS = ("hospital_mia", "medical_spa", "luque_aestetic", "serviciosmedicos")
ATTEMPT = "7" * 32


@override_settings(STORAGES={"default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
                            "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}})
class AppointmentPreservationFlowTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.companies, cls.patients, cls.providers, cls.services = {}, {}, {}, {}
        modules = [Modulo.objects.get_or_create(codigo=name, defaults={"nombre": "SYNTHETIC " + name})[0]
                   for name in ("clinica_medica", "crm", "facturacion")]
        for index, slug in enumerate(SLUGS):
            company = Empresa.objects.create(nombre="SYNTHETIC Preserve " + slug, slug=slug,
                rtn="PRESERVE-QA-" + str(index), tipo_solucion="clinica", estado_licencia="activa")
            cls.companies[slug] = company
            for module in modules:
                EmpresaModulo.objects.get_or_create(empresa=company, modulo=module, defaults={"activo": True})
            cls.patients[slug] = Paciente.objects.create(empresa=company, nombre="Paciente sintético sin contacto",
                expediente_codigo="PRESERVE-" + str(index))
            cls.providers[slug] = ProfesionalSalud.objects.create(empresa=company, nombre="Dr. Luis González")
            cls.services[slug] = ServicioClinico.objects.create(empresa=company, nombre="Cirugía de prueba sintética",
                categoria="cirugia", duracion_minutos=60)
            ConfiguracionCRM.objects.create(empresa=company, whatsapp_activo=False, recordatorio_citas_activo=False)
            CitaClienteForm(empresa=company)  # Original catalog seed only in test setup.
        cls.user = Usuario.objects.create_superuser(username="preserve-view-synthetic", password="test", empresa=cls.companies["hospital_mia"])
        cls.user.empresas_acceso.add(*cls.companies.values())
        for provider in cls.providers.values():
            provider.usuario = cls.user
            provider.save(update_fields=["usuario"])

    def setUp(self):
        self.client.force_login(self.user)
        patcher = patch("crm.views._programar_whatsapp_cita")
        self.notifications = patcher.start()
        self.addCleanup(patcher.stop)

    def url(self, slug="hospital_mia"):
        return reverse("agenda_mobile", args=[slug])

    def fields(self, slug="hospital_mia", **changes):
        owner = views._empresa_origen_agenda_mobile(self.companies[slug])
        day = timezone.localdate() + timedelta(days=365 + SLUGS.index(slug))
        values = {"paciente": str(self.patients[owner.slug].pk), "servicio_clinico": str(self.services[owner.slug].pk),
            "profesional_salud": str(self.providers[owner.slug].pk), "fecha_cita": day.isoformat(),
            "hora_cita": "09:00", "periodo_cita": "AM", "cirugia_hora_fin": "10:00", "cirugia_periodo_fin": "AM",
            "cirugia_detalle": "SYNTHETIC: no clinical data", "estado": "pendiente", "vista": "dia"}
        values.update(changes)
        return values

    def photo(self, name="synthetic.jpg"):
        stream = BytesIO()
        Image.new("RGB", (2, 2), (10, 80, 90)).save(stream, format="JPEG")
        return SimpleUploadedFile(name, stream.getvalue(), content_type="image/jpeg")

    def counts(self):
        return tuple(model.objects.count() for model in (CitaCliente, CitaCirugiaFoto, PacienteFotoEvolucion,
            Paciente, ProfesionalSalud, ServicioClinico, RegistroAuditoria))

    def review(self, slug="hospital_mia", **changes):
        data = self.fields(slug, **changes)
        data["__mobile_appointment_files"] = json.dumps([
            {"field": "fotos_cirugia", "name": "synthetic.jpg", "size": 150 * 1024 * 1024,
             "type": "image/jpeg", "lastModified": 1},
        ])
        return self.client.post(self.url(slug), data, HTTP_X_VALIDAR_CITA_APP="1")

    def test_missing_surgery_detail_returns_exact_errors_before_upload_in_all_four(self):
        for slug in SLUGS:
            before = self.counts()
            with CaptureQueriesContext(connection) as queries, patch("crm.views._asegurar_pacientes_empresas_clinicas") as seed:
                response = self.review(slug, cirugia_detalle="")
            self.assertEqual(response.status_code, 200)
            self.assertFalse(response.json()["valid"])
            self.assertIn("cirugia_detalle", response.json()["errors"])
            self.assertIn("Describe", str(response.json()["errors"]["cirugia_detalle"]))
            self.assertEqual(self.counts(), before)
            self.assertFalse(any(row["sql"].lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE")) for row in queries))
            seed.assert_not_called()
        self.notifications.assert_not_called()

    def test_all_canonical_missing_fields_and_end_time_rules_are_preserved(self):
        for changes, field in (({"fecha_cita": ""}, "fecha_cita"), ({"hora_cita": ""}, "hora_cita"),
                               ({"periodo_cita": ""}, "periodo_cita"), ({"cirugia_hora_fin": ""}, "cirugia_hora_fin"),
                               ({"cirugia_periodo_fin": ""}, "cirugia_periodo_fin"),
                               ({"cirugia_hora_fin": "08:00"}, "cirugia_hora_fin")):
            response = self.review(**changes)
            self.assertEqual(response.status_code, 200)
            self.assertFalse(response.json()["valid"])
            self.assertIn(field, response.json()["errors"])
        self.assertEqual(CitaCliente.objects.count(), 0)
        self.notifications.assert_not_called()

    def test_valid_review_does_not_save_and_each_corrected_native_save_is_once(self):
        for slug in SLUGS:
            before = CitaCliente.objects.count()
            response = self.review(slug)
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.json()["valid"], response.json())
            self.assertEqual(CitaCliente.objects.count(), before)
            data = self.fields(slug, __mobile_appointment_attempt=ATTEMPT)
            data["fotos_cirugia"] = [self.photo("one.jpg"), self.photo("two.jpg")]
            saved = self.client.post(self.url(slug), data)
            self.assertEqual(saved.status_code, 200, saved.content[:1000])
            self.assertEqual(saved.json()["status"], "saved")
            self.assertEqual(saved.json()["attempt"], ATTEMPT)
            self.assertTrue(saved.json()["redirect"].startswith(self.url(slug) + "?"))
            self.assertEqual(saved["X-Frame-Options"], "SAMEORIGIN")
            self.assertIn("no-store", saved["Cache-Control"])
            self.assertEqual(CitaCliente.objects.count(), before + 1)
        self.assertEqual(CitaCirugiaFoto.objects.count(), 8)
        self.assertEqual(PacienteFotoEvolucion.objects.count(), 8)

    def test_invalid_actual_post_stays_a_json_result_and_correction_saves_one(self):
        before = self.counts()
        data = self.fields(cirugia_detalle="", __mobile_appointment_attempt=ATTEMPT)
        data["fotos_cirugia"] = [self.photo()]
        response = self.client.post(self.url(), data)
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["status"], "invalid")
        self.assertEqual(response.json()["attempt"], ATTEMPT)
        self.assertIn("cirugia_detalle", response.json()["errors"])
        self.assertEqual(response["X-Frame-Options"], "SAMEORIGIN")
        self.assertEqual(self.counts(), before)
        data["cirugia_detalle"], data["fotos_cirugia"] = "SYNTHETIC corrected", [self.photo()]
        saved = self.client.post(self.url(), data)
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(saved.json()["status"], "saved")
        self.assertEqual(CitaCliente.objects.count(), 1)
        self.assertEqual(CitaCirugiaFoto.objects.count(), 1)

    def test_conflict_between_review_and_save_uses_existing_error_without_second_save(self):
        self.assertTrue(self.review().json()["valid"])
        data = self.fields(__mobile_appointment_attempt=ATTEMPT)
        data["fotos_cirugia"] = [self.photo()]
        with patch("crm.views._guardar_cita_formulario", side_effect=ValidationError("SYNTHETIC late conflict")) as save:
            response = self.client.post(self.url(), data)
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["status"], "invalid")
        self.assertIn("SYNTHETIC late conflict", str(response.json()["errors"]))
        save.assert_called_once()
        self.assertEqual(CitaCliente.objects.count(), 0)
        self.notifications.assert_not_called()

    def test_original_non_opted_in_html_post_is_not_replaced(self):
        response = self.client.post(self.url(), self.fields(cirugia_detalle=""))
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "crm/agenda_mobile.html")
        response = self.client.post(self.url(), self.fields())
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response["Location"].startswith(self.url() + "?"))

    def test_reader_foreign_patient_and_csrf_are_not_bypassed_by_review_or_frame(self):
        foreign = self.patients["medical_spa"]
        response = self.review(paciente=str(foreign.pk))
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["valid"])
        self.assertIn("paciente", response.json()["errors"])
        csrf = Client(enforce_csrf_checks=True)
        csrf.force_login(self.user)
        with patch("crm.mobile_appointment_validation.revisar_formulario_app") as review:
            denied = csrf.post(self.url(), self.fields(), HTTP_X_VALIDAR_CITA_APP="1")
        self.assertEqual(denied.status_code, 302)
        self.assertEqual(denied["Location"], reverse("empresa_login", kwargs={"slug": "hospital_mia"}))
        review.assert_not_called()
        self.assertEqual(CitaCliente.objects.count(), 0)
        role = RolSistema.objects.create(nombre="SYNTHETIC calendar reader", codigo="preserve-reader",
            es_rol_clinico=True, usa_permisos_clinicos_granulares=True, puede_ver_calendario=True)
        reader = Usuario.objects.create_user(username="preserve-reader", password="test", empresa=self.companies["hospital_mia"], rol_sistema=role)
        request = RequestFactory().post(self.url(), self.fields(), HTTP_X_VALIDAR_CITA_APP="1")
        request.user = reader
        from django.core.exceptions import PermissionDenied
        with self.assertRaises(PermissionDenied):
            views.agenda_mobile(request, "hospital_mia")
        anonymous = Client()
        self.assertEqual(anonymous.post(self.url(), self.fields(), HTTP_X_VALIDAR_CITA_APP="1").status_code, 302)
        self.assertEqual(CitaCliente.objects.count(), 0)

    def test_private_day_advice_uses_original_signed_confirmation_without_saving_preview(self):
        if not callable(getattr(views, "_aviso_citas_mismo_dia", None)):
            self.skipTest("Runs on the preserved private production-source candidate only")
        first = self.client.post(self.url(), self.fields(__mobile_appointment_attempt=ATTEMPT))
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.json()["status"], "saved")
        changes = {"hora_cita": "11:00", "cirugia_hora_fin": "12:00", "cirugia_periodo_fin": "PM"}
        before = self.counts()
        reviewed = self.review(**changes)
        self.assertTrue(reviewed.json()["valid"], reviewed.json())
        advice = reviewed.json()["aviso"]
        self.assertTrue(advice["token"])
        self.assertEqual(len(advice["citas"]), 1)
        self.assertEqual(self.counts(), before)
        changes["confirmar_citas_dia"] = advice["token"]
        accepted = self.review(**changes)
        self.assertTrue(accepted.json()["valid"])
        self.assertIsNone(accepted.json()["aviso"])
        self.assertEqual(self.counts(), before)
        changes["__mobile_appointment_attempt"] = "8" * 32
        saved = self.client.post(self.url(), self.fields(**changes))
        self.assertEqual(saved.json()["status"], "saved")
        self.assertEqual(CitaCliente.objects.count(), 2)
