"""Opt-in approved-policy HTTP Citas QA; synthetic memory-only fixtures.

Run only in the reviewed device-policy QA overlay with NoNetworkRunner. All
notifications/providers are mocked; no source policy or live records are read.
"""
import base64
import gzip
import json
import os
import re
from copy import deepcopy
from unittest.mock import patch

from django.apps import apps
from django.contrib.sessions.models import Session
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext

from clinica.models import Paciente, ServicioClinico
from core.models import RolSistema, Usuario
from crm.models import CitaCliente, OpcionServicioAgenda
from . import agenda_integration_cases as fixture


@override_settings(CLINICA_NATIVE_API_ENABLED=True, CLINICA_NATIVE_WRITES_ENABLED=True)
class ApprovedAppointmentCompletionCases(TestCase):
    setUpTestData = classmethod(fixture.ApprovedNativeAgendaIntegrationTests.setUpTestData.__func__)
    activate = fixture.ApprovedNativeAgendaIntegrationTests.activate
    approve = fixture.ApprovedNativeAgendaIntegrationTests.approve
    login = fixture.ApprovedNativeAgendaIntegrationTests.login
    get_data = fixture.ApprovedNativeAgendaIntegrationTests.get_data
    read = fixture.ApprovedNativeAgendaIntegrationTests.read
    post = fixture.ApprovedNativeAgendaIntegrationTests.post
    seed = fixture.ApprovedNativeAgendaIntegrationTests.seed
    sanitized = staticmethod(fixture.ApprovedNativeAgendaIntegrationTests.sanitized)

    def setUp(self):
        fixture.ApprovedNativeAgendaIntegrationTests.setUp(self)
        self.spa = ServicioClinico.objects.create(empresa=self.hospital, nombre="Spa", categoria="spa", duracion_minutos=60)
        self.camera = ServicioClinico.objects.create(empresa=self.hospital, nombre="Cámara hiperbárica", categoria="tratamiento", duracion_minutos=60)
        self.treatment = ServicioClinico.objects.create(empresa=self.hospital, nombre="Tratamientos", categoria="tratamiento", duracion_minutos=60)
        for target in ("crm.views._programar_whatsapp_cita", "crm.views.enviar_plantilla_cita_whatsapp",
                "crm.services.enviar_documento_whatsapp", "django.core.mail.EmailMessage.send"):
            guard = patch(target)
            guard.start()
            self.addCleanup(guard.stop)

    def token(self, slug="hospital_mia", **extra):
        response = self.login(self.companies[slug], **extra)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()["token"]

    def fields(self, *, patient=None, service=None, hour="10:00", **changes):
        fields = {"paciente": str((patient or self.patient).pk), "servicio_clinico": str((service or self.service).pk),
            "profesional_salud": str(self.professional.pk), "fecha_cita": "2030-01-04", "hora_cita": hour, "periodo_cita": "AM"}
        fields.update(changes)
        return fields

    @staticmethod
    def patient_fields(index=0):
        return {"tipo_id": "dni", "identidad": f"0801199900{index:03d}", "primer_nombre": "Paciente nuevo", "primer_apellido": "Sintético",
            "telefono": "99887766", "whatsapp": "99887766", "sexo": "no_indicado"}

    @staticmethod
    def details():
        return [{"tipo": "spa", "clave": "spa-masaje", "opcion_id": "masaje", "opcion_nombre": "Masaje", "hora": "10:00", "periodo": "AM"},
            {"tipo": "spa", "clave": "spa-sauna", "opcion_id": "sauna", "opcion_nombre": "Sauna", "hora": "11:00", "periodo": "AM"}]

    @staticmethod
    def snapshot():
        result = {}
        for model in apps.get_models(include_auto_created=True):
            if model is Session:
                continue
            rows = model._base_manager
            if model._meta.label_lower == "core.registroauditoria":
                rows = rows.exclude(modulo="Seguridad de acceso")
            result[model._meta.label_lower] = list(rows.order_by("pk").values())
        return result

    def pure(self, callback):
        before = self.snapshot()
        with CaptureQueriesContext(connection) as capture:
            result = callback()
        writes = [item["sql"] for item in capture if re.match(r"\s*(INSERT|UPDATE|DELETE|CREATE|ALTER|REPLACE|DROP)\b", item["sql"], re.I)
            and "django_session" not in item["sql"]]
        self.assertEqual(writes, [])
        self.assertEqual(before, self.snapshot())
        return result

    def test_four_company_quick_patient_preserves_parent_source_and_exports_actual_wire(self):
        corpus = {}
        for index, slug in enumerate(self.companies):
            token = self.token(slug)
            bootstrap = self.read(token, "bootstrap/")
            parent = self.pure(lambda: self.read(token, "agenda/form/?date=2030-01-04"))
            child = self.pure(lambda: self.read(token, "agenda/auxiliaries/patient/form/"))
            self.assertEqual(child["data"]["scope"], {"kind": "patient", "appointment_id": None, "source_company_slug": "hospital_mia"})
            self.assertTrue(bootstrap["capabilities"]["agenda_quick_patient"])
            self.assertEqual(parent["data"]["appointment"]["details_enabled"], slug == "hospital_mia")
            child_fields = self.patient_fields(index)
            created = self.post(token, "agenda/auxiliaries/patient/", child["data"], child_fields)
            self.assertEqual(created.status_code, 200, created.content)
            self.assertEqual(self.post(token, "agenda/auxiliaries/patient/", child["data"], child_fields).json(), created.json())
            patient = Paciente.objects.get(pk=created.json()["data"]["id"])
            self.assertEqual(patient.empresa_id, self.hospital.pk)
            fields = self.fields(patient=patient, hour=f"{9 + index:02d}:00")
            saved = self.post(token, "agenda/", parent["data"], fields)
            self.assertEqual(saved.status_code, 200, saved.content)
            row = CitaCliente.objects.get(pk=saved.json()["data"]["id"])
            self.assertEqual((row.empresa_id, row.paciente_id), (self.hospital.pk, patient.pk))
            vector = {"bootstrap": bootstrap, "form": parent, "patient_form": child,
                "patient_result": created.json(), "patient_request": child_fields, "appointment_request": fields,
                "appointment_result": saved.json(), "detail": self.read(token, f"agenda/{row.pk}/")}
            if slug == "hospital_mia":
                vector["progress"] = self.pure(lambda: self.read(token, f"agenda/progress/?patient_id={patient.pk}"))
                vector["treatment_form"] = self.pure(lambda: self.read(token, "agenda/auxiliaries/treatment/form/"))
                result = self.post(token, "agenda/auxiliaries/treatment/", vector["treatment_form"]["data"], {"nombre": "Hidrofacial sintético"})
                self.assertEqual(result.status_code, 200, result.content)
                vector["treatment_result"] = result.json()
                vector["treatment_options"] = self.pure(lambda: self.read(token, "agenda/form/options/?field=tratamiento_agenda"))
            else:
                self.assertEqual(self.get_data(token, "agenda/auxiliaries/treatment/form/").status_code, 403)
                self.assertEqual(self.get_data(token, f"agenda/progress/?patient_id={patient.pk}").status_code, 403)
            corpus[slug] = self.sanitized(vector)
        if os.environ.get("CLINICA_NATIVE_EXPORT_APPOINTMENT_COMPLETION_WIRE") == "1":
            raw = json.dumps(corpus, ensure_ascii=False, separators=(",", ":"))
            for forbidden in ('"token"', '"password"', '"device_credential"', '"source_device_credential"'):
                self.assertNotIn(forbidden, raw)
            print("NATIVE_SYNTHETIC_APPOINTMENT_COMPLETION_WIRE=" + base64.b64encode(gzip.compress(raw.encode(), mtime=0)).decode())

    def test_original_advanced_multi_save_exact_receipt_and_no_replay_notifications(self):
        token = self.token()
        schema = self.read(token, "agenda/form/?date=2030-01-04")
        fields = self.fields(service=self.spa, appointment_details=self.details())
        with patch("crm.views._programar_whatsapp_cita") as notification:
            with self.captureOnCommitCallbacks(execute=True):
                first = self.post(token, "agenda/", schema["data"], fields)
                self.assertEqual(first.status_code, 200, first.content)
            notification.assert_called_once()
            second = self.post(token, "agenda/", schema["data"], fields)
            self.assertEqual(second.json(), first.json())
            notification.assert_called_once()
        result = first.json()["data"]
        self.assertEqual((result["outcome"], result["count"]), ("appointments_created", 2))
        self.assertEqual(list(CitaCliente.objects.filter(pk__in=result["created_ids"]).order_by("fecha_hora").values_list("opcion_servicio", flat=True)), ["Masaje", "Sauna"])
        changed = deepcopy(fields)
        changed["appointment_details"][1]["hora"] = "12:00"
        response = self.post(token, "agenda/", schema["data"], changed)
        self.assertEqual((response.status_code, response.json()["code"]), (409, "submission_conflict"))

    def test_advanced_details_never_grant_mirrors_hospital_actions_or_cross_source_ids(self):
        token = self.token("medical_spa")
        schema = self.read(token, "agenda/form/?date=2030-01-04")
        rejected = self.post(token, "agenda/", schema["data"], self.fields(service=self.spa, appointment_details=self.details()))
        self.assertEqual(rejected.status_code, 403)
        token = self.token()
        schema = self.read(token, "agenda/form/?date=2030-01-04")
        foreign = OpcionServicioAgenda.objects.create(empresa=self.companies["medical_spa"], categoria="tratamientos", nombre="Tratamiento externo sintético")
        row = {"tipo": "tratamientos", "clave": f"tratamiento-{foreign.pk}", "opcion_id": str(foreign.pk), "hora": "10:00", "periodo": "AM"}
        response = self.post(token, "agenda/", schema["data"], self.fields(service=self.treatment, appointment_details=[row]))
        self.assertEqual(response.status_code, 422, response.content)
        self.assertFalse(CitaCliente.objects.exists())

    def test_readonly_and_cards_roles_get_no_new_auxiliary_or_parent_authority(self):
        role = RolSistema.objects.create(codigo="completion-readonly", nombre="Consulta sintética",
            es_rol_clinico=True, usa_permisos_clinicos_granulares=True, usa_permisos_clinicos_v2=True,
            usa_permisos_acciones_v3=True, puede_ver_calendario=True)
        actor = Usuario.objects.create_user(username="completion-readonly", password=self.password, empresa=self.hospital, rol_sistema=role)
        login = self.client.post("/api/clinica/mobile/v1/auth/login/", json.dumps({"company_slug": "hospital_mia", "username": actor.username, "password": self.password}), content_type="application/json", secure=True)
        self.assertEqual(login.status_code, 200, login.content)
        token = login.json()["token"]
        flags = self.read(token, "bootstrap/")["capabilities"]
        self.assertFalse(flags["agenda_quick_patient"] or flags["agenda_quick_treatment"])
        for path in ("agenda/form/", "agenda/auxiliaries/patient/form/", "agenda/auxiliaries/treatment/form/", f"agenda/progress/?patient_id={self.patient.pk}"):
            self.assertEqual(self.get_data(token, path).status_code, 403)

    def test_source_device_revocation_blocks_auxiliary_receipt_and_main_save(self):
        _, approval, credential = self.approve()
        token = self.token("serviciosmedicos")
        parent = self.read(token, "agenda/form/?date=2030-01-04", source=credential)
        child = self.read(token, "agenda/auxiliaries/patient/form/", source=credential)
        fields = self.patient_fields()
        saved = self.post(token, "agenda/auxiliaries/patient/", child["data"], fields, source=credential)
        self.assertEqual(saved.status_code, 200, saved.content)
        approval.revocado = True
        approval.save(update_fields=["revocado"])
        self.assertEqual(self.post(token, "agenda/auxiliaries/patient/", child["data"], fields, source=credential).status_code, 403)
        self.assertEqual(self.post(token, "agenda/", parent["data"], self.fields(), source=credential).status_code, 403)
        self.assertFalse(CitaCliente.objects.exists())

    def test_malformed_parent_queries_and_extra_fields_never_create_records(self):
        token = self.token()
        for query in ("?appointment_id=1&appointment_id=2", "?company_slug=hospital_mia", "?appointment_id=01"):
            self.assertEqual(self.get_data(token, "agenda/auxiliaries/patient/form/" + query).status_code, 400)
        schema = self.read(token, "agenda/auxiliaries/patient/form/")
        fields = self.patient_fields()
        fields["empresa"] = str(self.companies["medical_spa"].pk)
        response = self.post(token, "agenda/auxiliaries/patient/", schema["data"], fields)
        self.assertEqual(response.status_code, 400, response.content)
