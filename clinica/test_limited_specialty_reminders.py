"""Reminder dialogs do not widen the three-field specialty capture."""

from datetime import date, datetime, timedelta, timezone as datetime_timezone
from html.parser import HTMLParser
import json
from urllib.parse import parse_qs, urlencode, urlsplit
from unittest.mock import patch

from django.db import connection
from django.test import Client, RequestFactory, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from core.models import RolSistema, Usuario, UsuarioEmpresaPermiso
from . import test_limited_specialty_entry as capture_cases
from . import test_specialty_reminders as reminder_cases
from .models import (
    BorradorFormularioClinico, CitaClinica, ConfirmacionGuardadoClinico,
    HistoriaClinicaEspecialidad, Paciente, TipoRecordatorioTratamiento,
)


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend", TIME_ZONE="America/Tegucigalpa")
class LimitedSpecialtyReminderTests(TestCase):
    SLUGS = capture_cases.LimitedSpecialtyEntryTests.SLUGS
    TYPES = capture_cases.LimitedSpecialtyEntryTests.TYPES
    PERMISSIONS = capture_cases.LimitedSpecialtyEntryTests.PERMISSIONS
    FIELDS = capture_cases.LimitedSpecialtyEntryTests.FIELDS
    NOW = datetime(2026, 12, 15, 18, 0, tzinfo=datetime_timezone.utc)
    BASE = "2026-12-15T12:00"

    @classmethod
    def setUpTestData(cls):
        capture_cases.LimitedSpecialtyEntryTests.setUpTestData.__func__(cls)
        # All nurses retain their existing reminders capability; only this
        # actor has the two independent specialty-capture permissions.
        cls.role.puede_crear_recordatorios_paciente = True
        cls.role.save(update_fields=["puede_crear_recordatorios_paciente"])
        cls.old_reminders, cls.custom_types = {}, {}
        for company in cls.companies.values():
            assignment = UsuarioEmpresaPermiso.objects.get(usuario=cls.nurse, empresa=company)
            assignment.permisos_personalizados["puede_crear_recordatorios_paciente"] = True
            assignment.save(update_fields=["permisos_personalizados"])
            patient = cls.patients[company.slug]
            cls.old_reminders[company.slug] = CitaClinica.objects.create(
                empresa=company, paciente=patient, fecha_hora=cls.NOW + timedelta(days=5),
                estado="confirmada", es_recordatorio_tratamiento=True,
                tratamiento_recordatorio=f"RECORDATORIO ANTERIOR PRIVADO {company.slug}",
                motivo=f"MOTIVO RECORDATORIO PRIVADO {company.slug}",
                observaciones=f"NOTA RECORDATORIO PRIVADA {company.slug}",
            )
            cls.custom_types[company.slug] = TipoRecordatorioTratamiento.objects.create(
                empresa=company, nombre=f"Limpieza facial catálogo QA {company.pk}",
                meses=1, dias=15, creado_por=cls.doctor,
            )

    def setUp(self):
        for target, kwargs in (
            ("django.utils.timezone.now", {"return_value": self.NOW}),
            ("clinica.views._sincronizar_agenda_desde_cita_clinica", {}),
            ("clinica.views.asegurar_profesionales_agenda_base", {}),
        ):
            mocked = patch(target, **kwargs)
            value = mocked.start()
            self.addCleanup(mocked.stop)
            if "_sincronizar" in target:
                self.sync = value
            if "asegurar_profesionales" in target:
                self.seed = value
        for target in ("crm.services.urlopen", "django.core.mail.EmailMessage.send", "socket.create_connection"):
            blocker = patch(target, side_effect=AssertionError(f"No external transport in reminder QA: {target}"))
            blocker.start()
            self.addCleanup(blocker.stop)
        self.client.force_login(self.nurse)

    def capture_url(self, patient=None, tipo="capilar", app=False):
        patient = patient or self.patient
        return reverse("clinica_captura_especialidad", args=[patient.empresa.slug, patient.pk, tipo]) + ("?app=1" if app else "")

    def reminder_url(self, patient=None, tipo="capilar", app=False, capture=True, attention=True):
        patient = patient or self.patient
        query = {}
        if app:
            query["app"] = "1"
        if capture:
            query["captura"] = "1"
        if attention:
            query["fecha_atencion"] = self.BASE
        path = reverse("clinica_recordatorios_especialidad", args=[patient.empresa.slug, patient.pk, tipo])
        return path + ("?" + urlencode(query) if query else "")

    def payload(self, patient=None, **extra):
        patient = patient or self.patient
        return {
            "tipo_recordatorio[]": [f"custom:{self.custom_types[patient.empresa.slug].pk}"],
            "fecha_atencion": self.BASE, "hora[]": ["09:00"], "periodo[]": ["AM"],
            "profesional[]": [""], "nota[]": ["Recordatorio nuevo escrito desde la captura QA"],
            **extra,
        }

    def clinical_snapshot(self):
        return (
            list(HistoriaClinicaEspecialidad.objects.order_by("pk").values()),
            list(BorradorFormularioClinico.objects.order_by("pk").values()),
            list(ConfirmacionGuardadoClinico.objects.order_by("pk").values()),
        )

    def set_flags(self, company=None, **flags):
        assignment = UsuarioEmpresaPermiso.objects.get(usuario=self.nurse, empresa=company or self.company)
        assignment.permisos_personalizados = {**assignment.permisos_personalizados, **flags}
        assignment.save(update_fields=["permisos_personalizados"])

    def direct(self, *, actor=None, patient=None, tipo="capilar", app=False, method="get", data=None, capture=True):
        from .specialty_reminders import recordatorios_especialidad

        actor, patient = actor or self.nurse, patient or self.patient
        request = getattr(RequestFactory(), method)(self.reminder_url(patient, tipo, app, capture), data or {})
        request.user = Usuario.objects.get(pk=actor.pk)
        request.session = {}
        return recordatorios_especialidad(request, patient.empresa.slug, patient.pk, tipo)

    def html(self, response, expected=200):
        self.assertEqual(response.status_code, expected, response.content[:250])
        self.assertIn("application/json", response["Content-Type"])
        self.assertIn("no-store", response.get("Cache-Control", ""))
        return response.json()["html"]

    def assert_private_absent(self, html, patient=None):
        patient = patient or self.patient
        for value in (
            patient.identidad, patient.telefono, patient.whatsapp, patient.correo,
            patient.direccion, patient.expediente_codigo, patient.alergias,
            "HEA ANTERIOR PRIVADA", "DIAGNOSTICO ANTERIOR PRIVADO", "PLAN ANTERIOR PRIVADO",
            "NOTA DOCTORA RESERVADA", "RESPUESTA PRIVADA", "MOTIVO PUBLICO PRIVADO",
            "DATOS PACIENTE PRIVADOS", "RECORDATORIO ANTERIOR PRIVADO", "MOTIVO RECORDATORIO PRIVADO",
            "NOTA RECORDATORIO PRIVADA",
        ):
            self.assertNotIn(value, html)

    def test_button_is_inside_diagnosis_with_auto_date_and_only_three_clinical_fields(self):
        for patient in self.patients.values():
            for tipo in self.TYPES:
                for app in (False, True):
                    with self.subTest(company=patient.empresa.slug, tipo=tipo, app=app):
                        response = self.client.get(self.capture_url(patient, tipo, app))
                        self.assertEqual(response.status_code, 200)
                        html = response.content.decode()
                        parsed = reminder_cases._ReminderMarkup(html)
                        buttons = [(attrs, form) for tag, attrs, form in parsed.events if tag == "button" and "data-specialty-reminders-open" in attrs]
                        self.assertEqual(len(buttons), 1)
                        button, owner = buttons[0]
                        self.assertEqual(button["type"], "button")
                        self.assertIsNotNone(owner)
                        self.assertEqual(parsed.max_depth, 1)
                        self.assertGreater(html.index("data-specialty-reminders-open"), html.index('id="id_diagnostico"'))
                        self.assertLess(html.index("data-specialty-reminders-open"), html.index('for="id_plan_tratamiento"'))
                        self.assertEqual(button["data-reminder-attention-value"], self.BASE)
                        query = parse_qs(urlsplit(button["data-reminders-url"]).query)
                        self.assertEqual(query["captura"], ["1"])
                        if "fecha_atencion" in query:
                            self.assertEqual(query["fecha_atencion"], [self.BASE])
                        self.assertEqual(query.get("app"), ["1"] if app else None)
                        controls = parsed.forms[owner]["fields"]
                        self.assertNotIn("fecha_atencion", controls)
                        self.assertNotIn("profesional", controls)
                        config = capture_cases._CaptureMarkup(response.content).configs[0]
                        self.assertEqual(set(config["allowed_fields"]), set(self.FIELDS))
                        self.assertEqual(config["initial_fields"], {field: [""] for field in self.FIELDS})
                        self.assert_private_absent(html, patient)

    def test_popup_all_four_companies_web_app_never_reads_or_renders_prior_records(self):
        before = self.clinical_snapshot()
        for patient in self.patients.values():
            for tipo in self.TYPES:
                for app in (False, True):
                    with self.subTest(company=patient.empresa.slug, tipo=tipo, app=app):
                        with patch("clinica.specialty_reminders._items", side_effect=AssertionError("Prior reminders must not be read")):
                            with CaptureQueriesContext(connection) as queries:
                                response = self.client.get(self.reminder_url(patient, tipo, app))
                        html = self.html(response)
                        for table in ("clinica_citaclinica", "clinica_historiaclinicaespecialidad", "clinica_preconsultaclinica", "clinica_plantratamientopaciente"):
                            self.assertFalse(any(table in row["sql"].lower() for row in queries), table)
                        self.assertIn("data-specialty-reminder-form", html)
                        self.assertNotIn("data-specialty-reminder-type-form", html)
                        self.assertNotIn("data-reminder-type-builder", html)
                        self.assertNotIn('value="crear_tipo"', html)
                        self.assert_private_absent(html, patient)
        self.assertEqual(self.clinical_snapshot(), before)
        self.sync.assert_not_called()
        self.seed.assert_not_called()

    def test_specialty_and_reminder_permissions_are_both_required_and_revocable(self):
        from .specialty_reminders import puede_usar_recordatorios_especialidad

        for permission in ("puede_crear_recordatorios_paciente", self.PERMISSIONS["capilar"]):
            self.set_flags(**{permission: False})
            page = self.client.get(self.capture_url())
            if permission == "puede_crear_recordatorios_paciente":
                self.assertEqual(page.status_code, 200)
                self.assertNotIn("data-specialty-reminders-open", page.content.decode())
            for method in ("get", "head", "post"):
                self.assertEqual(self.direct(method=method, data=self.payload() if method == "post" else None).status_code, 403)
            self.assertFalse(puede_usar_recordatorios_especialidad(Usuario.objects.get(pk=self.nurse.pk), self.company, "capilar", captura=True))
            self.set_flags(**{permission: True})
        self.set_flags(**{self.PERMISSIONS["capilar"]: False})
        self.assertEqual(self.direct(tipo="medicina_estetica").status_code, 200)
        self.assertIn("data-specialty-reminders-open", self.client.get(self.capture_url(tipo="medicina_estetica")).content.decode())
        self.assertEqual(self.direct(actor=self.other).status_code, 403)
        self.assertEqual(self.direct(actor=self.other, tipo="medicina_estetica").status_code, 403)
        self.assertEqual(self.direct(actor=self.other, tipo="enfermeria", capture=False).status_code, 200)
        self.role.refresh_from_db()
        for permission in self.PERMISSIONS.values():
            self.assertFalse(getattr(self.role, permission))
        self.sync.assert_not_called()

    def test_no_broad_specialty_or_catalog_authority_is_granted(self):
        from .specialty_reminders import puede_crear_tipos_recordatorio

        for tipo in self.TYPES:
            self.assertEqual(self.direct(tipo=tipo, capture=False).status_code, 403)
            self.assertFalse(puede_crear_tipos_recordatorio(self.nurse, self.company, tipo))
        for tipo in ("evaluacion_integral", "tricopigmentacion", "cirugia_plastica", "enfermeria", "terapias", "camara_hiperbarica", "terapias_postquirurgicas"):
            self.assertEqual(self.direct(tipo=tipo).status_code, 403)
        before = TipoRecordatorioTratamiento.objects.count()
        for tipo in (*self.TYPES, "enfermeria"):
            result = self.direct(tipo=tipo, method="post", data={"accion": "crear_tipo", "nombre": "NOT AUTHORIZED QA", "plazo": "m1d15", "fecha_atencion": self.BASE})
            self.assertEqual(result.status_code, 403)
        self.assertEqual(TipoRecordatorioTratamiento.objects.count(), before)

    def test_typed_scheduling_uses_calendar_without_saving_or_editing_clinical_forms(self):
        before = self.clinical_snapshot()
        old = list(CitaClinica.objects.order_by("pk").values())
        for patient in self.patients.values():
            for tipo in self.TYPES:
                for app in (False, True):
                    with self.subTest(company=patient.empresa.slug, tipo=tipo, app=app):
                        with patch("clinica.specialty_reminders._items", side_effect=AssertionError("Do not read old reminders after save")):
                            page = self.client.get(self.capture_url(patient, tipo, app))
                            button, = (attrs for tag, attrs, _ in reminder_cases._ReminderMarkup(page.content.decode()).events
                                       if tag == "button" and "data-specialty-reminders-open" in attrs)
                            # Cached clients append the date and compare the entire action before posting.
                            target = button["data-reminders-url"] + "&" + urlencode({
                                "fecha_atencion": button["data-reminder-attention-value"],
                            })
                            popup = self.html(self.client.get(target))
                            form, = reminder_cases._ReminderMarkup(popup).forms
                            self.assertEqual(form["attrs"]["action"], target)
                            response = self.client.post(form["attrs"]["action"], self.payload(patient))
                        html = self.html(response, 201)
                        self.assertIs(response.json()["ok"], True)
                        cita = CitaClinica.objects.latest("pk")
                        self.assertEqual((cita.empresa_id, cita.paciente_id), (patient.empresa_id, patient.pk))
                        self.assertIsNone(cita.profesional_id)
                        self.assertTrue(cita.es_recordatorio_tratamiento)
                        self.assertEqual(cita.tratamiento_recordatorio, self.custom_types[patient.empresa.slug].nombre)
                        self.assertEqual(timezone.localtime(cita.fecha_hora).date(), date(2027, 1, 30))
                        self.assertEqual(cita.observaciones, self.payload(patient)["nota[]"][0])
                        self.assertEqual(self.sync.call_args.args[0]._restriccion_usuario.pk, self.nurse.pk)
                        self.assert_private_absent(html, patient)
        self.assertEqual(self.sync.call_count, 16)
        self.assertEqual(self.clinical_snapshot(), before)
        self.assertEqual(list(CitaClinica.objects.filter(pk__in=[row["id"] for row in old]).order_by("pk").values()), old)
        for permission in ("puede_crear_citas", "puede_editar_citas", "puede_cancelar_citas", "puede_eliminar_citas", "puede_ver_historia_clinica"):
            self.assertFalse(self.nurse.tiene_permiso_erp(permission, self.company))

    def test_reminder_does_not_publish_or_consume_the_private_clinical_draft(self):
        page = self.client.get(self.capture_url())
        config = capture_cases._CaptureMarkup(page.content).configs[0]
        work = {field: [f"BORRADOR PRIVADO PROPIO {field}"] for field in self.FIELDS}
        metadata = config["initial_metadata"]
        draft = self.client.post(config["endpoint"], json.dumps({"scope": config["scope"], "lease": metadata["lease"], "revision": metadata["revision"], "fields": work}), content_type="application/json")
        self.assertEqual(draft.status_code, 200)
        before = self.clinical_snapshot()
        self.assertEqual(self.client.get(self.reminder_url()).status_code, 200)
        self.assertEqual(self.client.post(self.reminder_url(), self.payload()).status_code, 201)
        self.assertEqual(self.clinical_snapshot(), before)
        retrieved = self.client.get(config["endpoint"], {"scope": config["scope"]})
        self.assertEqual(retrieved.status_code, 200)
        self.assertEqual(retrieved.json()["fields"], work)
        fresh = capture_cases._CaptureMarkup(self.client.get(self.capture_url()).content).configs[0]
        payload = {field: work[field][0] for field in self.FIELDS}
        payload.update(estado="finalizada", _clinical_workflow=json.dumps(fresh["initial_metadata"]))
        saved = self.client.post(self.capture_url(), payload)
        self.assertEqual(saved.status_code, 302)
        note = HistoriaClinicaEspecialidad.objects.latest("pk")
        self.assertEqual((note.creado_por_id, note.actualizado_por_id), (self.nurse.pk, self.nurse.pk))
        for field in self.FIELDS:
            self.assertEqual(getattr(note, field), work[field][0])

    def test_original_doctor_dialog_still_reads_previous_reminders_and_manages_types(self):
        from .specialty_reminders import puede_crear_tipos_recordatorio

        self.client.force_login(self.doctor)
        normal = self.reminder_url(capture=False)
        html = self.html(self.client.get(normal))
        self.assertIn("RECORDATORIO ANTERIOR PRIVADO", html)
        self.assertIn("data-specialty-reminder-type-form", html)
        self.assertTrue(puede_crear_tipos_recordatorio(self.doctor, self.company, "capilar"))
        count = TipoRecordatorioTratamiento.objects.count()
        data = {"accion": "crear_tipo", "nombre": "Tipo autorizado médico QA", "plazo": "m1d15", "fecha_atencion": self.BASE}
        self.assertEqual(self.client.post(normal, data).status_code, 201)
        self.assertEqual(TipoRecordatorioTratamiento.objects.count(), count + 1)
        # Capture mode is always append-only, including for a fully privileged reader.
        self.assertEqual(self.client.post(self.reminder_url(), {**data, "nombre": "MUST NOT CREATE VIA CAPTURE"}).status_code, 403)

    def test_invalid_context_and_legacy_manual_rows_cannot_be_used_as_a_capture_bypass(self):
        count = CitaClinica.objects.count()
        path = reverse("clinica_recordatorios_especialidad", args=[self.company.slug, self.patient.pk, "capilar"])
        for query in ("captura=0", "captura=2", "captura=1&captura=1", "captura=1&unknown=1", "captura=1&fecha_atencion=bad"):
            response = self.client.get(path + "?" + query)
            self.assertIn(response.status_code, (400, 403))
        manual = {"tratamiento[]": ["FORGED MANUAL"], "fecha[]": ["2027-01-30"], "hora[]": ["09:00"], "periodo[]": ["AM"], "profesional[]": [""], "nota[]": [""]}
        self.assertEqual(self.client.post(self.reminder_url(), manual).status_code, 400)
        for extra in ({"diagnostico": "DO NOT SAVE"}, {"paciente_id": self.patient.pk}, {"fecha_atencion": [self.BASE, self.BASE]}):
            self.assertEqual(self.client.post(self.reminder_url(), self.payload(**extra)).status_code, 400)
        self.assertEqual(CitaClinica.objects.count(), count)
        self.sync.assert_not_called()

    def test_company_patient_professional_and_catalog_are_always_scoped(self):
        count = CitaClinica.objects.count()
        foreign = self.patients["medical_spa"]
        url = reverse("clinica_recordatorios_especialidad", args=[self.company.slug, foreign.pk, "capilar"]) + "?" + urlencode({"captura": "1", "fecha_atencion": self.BASE})
        self.assertIn(self.client.get(url).status_code, (403, 404))
        for data in (
            self.payload(**{"tipo_recordatorio[]": [f"custom:{self.custom_types['medical_spa'].pk}"]}),
            self.payload(**{"profesional[]": [str(self.professionals['medical_spa'].pk)]}),
        ):
            result = self.client.post(self.reminder_url(), data)
            self.assertEqual(result.status_code, 400)
            self.assert_private_absent(self.html(result, 400))
        UsuarioEmpresaPermiso.objects.filter(usuario=self.nurse, empresa=foreign.empresa).update(activo=False)
        self.assertEqual(self.direct(patient=foreign).status_code, 403)
        self.assertEqual(CitaClinica.objects.count(), count)
        self.sync.assert_not_called()

    def test_no_agendar_still_blocks_scheduling_without_disclosing_its_hidden_reason(self):
        Paciente.objects.filter(pk=self.patient.pk).update(no_agendar=True, motivo_no_agendar="PRIVATE RESTRICTION REASON QA")
        before = CitaClinica.objects.count()
        response = self.client.post(self.reminder_url(), self.payload())
        html = self.html(response, 403)
        self.assertNotIn("PRIVATE RESTRICTION REASON QA", html)
        self.assert_private_absent(html)
        self.assertEqual(CitaClinica.objects.count(), before)
        self.sync.assert_not_called()
