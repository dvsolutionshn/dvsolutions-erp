"""Explicit approved-device HTTP QA; synthetic in-memory records only."""

import base64
import gzip
import json
import os
from datetime import datetime
from urllib.parse import urlencode
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.utils import timezone

from clinica.models import Paciente, ProfesionalSalud, ServicioClinico
from core.models import RolSistema, Usuario
from crm.models import CitaCliente

from . import device_integration_cases as device_cases, workflow_integration_cases as workflow_cases


@override_settings(CLINICA_NATIVE_API_ENABLED=True, CLINICA_NATIVE_WRITES_ENABLED=True)
class ApprovedNativeAgendaIntegrationTests(TestCase):
    setUpTestData = classmethod(device_cases.ApprovedDevicePolicyIntegrationTests.setUpTestData.__func__)
    activate = device_cases.ApprovedDevicePolicyIntegrationTests.activate
    approve = device_cases.ApprovedDevicePolicyIntegrationTests.approve
    login = device_cases.ApprovedDevicePolicyIntegrationTests.login
    get_data = device_cases.ApprovedDevicePolicyIntegrationTests.get_data
    sanitized = staticmethod(workflow_cases.ApprovedNativeWorkflowIntegrationTests.sanitized)

    def setUp(self):
        self.send = patch("crm.views._enviar_aviso_cita_whatsapp").start()
        self.schedule = patch("crm.views.programar_notificaciones_cita", return_value=[]).start()
        self.addCleanup(patch.stopall)
        self.patient = Paciente.objects.get(empresa=self.hospital)
        self.professional = ProfesionalSalud.objects.create(empresa=self.hospital, nombre="Dr. Luis Gonzales ficticio QA")
        self.service = ServicioClinico.objects.create(empresa=self.hospital, nombre="Consulta ficticia QA", duracion_minutos=30)

    def seed(self, stamp="2030-01-04T10:00", **changes):
        return CitaCliente.objects.create(empresa=self.hospital, paciente=self.patient,
            profesional_salud=self.professional, servicio_clinico=self.service, titulo="Consulta ficticia QA",
            fecha_hora=timezone.make_aware(datetime.fromisoformat(stamp)), virtual=True, **changes)

    def read(self, token, path, **headers):
        response = self.get_data(token, path, **headers)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertIn("no-store", response["Cache-Control"])
        self.assertNotIn("sessionid", response.cookies)
        return response.json()

    def post(self, token, path, schema, fields, credential=None, source=None):
        return self.client.post("/api/clinica/mobile/v1/" + path,
            json.dumps({"fields": fields, "revision": schema["revision"], "submission_key": schema["submission_key"]}),
            content_type="application/json", secure=True, HTTP_AUTHORIZATION=f"Bearer {token}",
            **({"HTTP_X_CLINICA_DEVICE": credential} if credential else {}),
            **({"HTTP_X_CLINICA_SOURCE_DEVICE": source} if source else {}))

    def test_six_calendar_views_and_four_original_actions_across_four_companies_export_synthetic_wire(self):
        corpus = {}
        for stamp in ("2029-12-04T09:00", "2030-01-03T09:00", "2030-01-04T09:00", "2030-01-05T09:00", "2030-02-04T09:00", "2031-01-04T09:00"):
            self.seed(stamp)
        for company_index, (slug, company) in enumerate(self.companies.items()):
            login = self.login(company)
            self.assertEqual(login.status_code, 200, login.content)
            token = login.json()["token"]
            vector = {"bootstrap": self.read(token, "bootstrap/"), "patients": self.read(token, "patients/")}
            for view in ("day", "week", "month", "agenda", "upcoming", "year"):
                response = self.read(token, "agenda/?" + urlencode({"date": "2030-01-04", "view": view}))
                self.assertEqual(response["company"]["slug"], slug)
                self.assertEqual(response["meta"]["selected_date"], "2030-01-04")
                self.assertEqual(response["meta"]["source_company_slug"], "hospital_mia")
                self.assertLessEqual(len(response["data"]["items"]), 25)
                self.assertLessEqual(len(response["data"]["calendar"]["days"]), 61)
                self.assertEqual(len(response["data"]["calendar"]["months"]), 12 if view == "year" else 0)
                vector[f"calendar_{view}"] = response
            vector["calendar_search"] = self.read(token, "agenda/?" + urlencode({"date": "2030-01-04", "view": "month", "q": "sintético"}))
            self.assertEqual(vector["calendar_search"]["meta"]["search_scope"], "all_dates")
            self.assertEqual(vector["calendar_search"]["data"]["calendar"], {"days": [], "months": []})
            for index, action in enumerate(("reschedule", "state", "cancel", "marks")):
                appointment = self.seed(f"2030-01-{10 + index:02d}T10:00")
                path = f"agenda/{appointment.pk}/actions/{action}/"
                vector[f"action_detail_{action}"] = self.read(token, f"agenda/{appointment.pk}/")
                schema = self.read(token, path + "form/")
                self.assertEqual(schema["data"]["scope"], {"appointment_id": appointment.pk,
                    "action": action, "source_company_slug": "hospital_mia"})
                vector[f"action_form_{action}"] = schema
                fields = {"reschedule": {"nueva_fecha_hora": f"2030-02-{4 + company_index:02d}T14:00", "nueva_fecha_hora_fin": f"2030-02-{4 + company_index:02d}T15:15"},
                    "state": {"estado": "realizada"}, "cancel": {"motivo": "Motivo ficticio QA"},
                    "marks": {"pagada": True}}[action]
                result = self.post(token, path, schema["data"], fields)
                self.assertEqual(result.status_code, 200, result.content)
                self.assertEqual(self.post(token, path, schema["data"], fields).json(), result.json())
                self.assertNotIn("sessionid", result.cookies)
                vector[f"action_result_{action}"] = result.json()
                appointment.refresh_from_db()
                self.assertEqual(appointment.empresa_id, self.hospital.pk)
                self.assertTrue(appointment.virtual)
            corpus[slug] = self.sanitized(vector)
        if os.environ.get("CLINICA_NATIVE_EXPORT_AGENDA_WIRE") == "1":
            text = json.dumps(corpus, ensure_ascii=False, separators=(",", ":"))
            for forbidden in ('"token"', '"password"', '"device_credential"', '"source_device_credential"'):
                self.assertNotIn(forbidden, text)
            print("NATIVE_SYNTHETIC_AGENDA_WIRE=" + base64.b64encode(gzip.compress(text.encode(), mtime=0)).decode())

    def test_action_only_role_can_reschedule_but_not_edit_general_or_mark_or_cancel(self):
        selected = self.companies["serviciosmedicos"]
        role = RolSistema.objects.create(codigo="native-http-reschedule-only", nombre="Reagendar ficticio QA",
            es_rol_clinico=True, usa_permisos_clinicos_granulares=True, usa_permisos_clinicos_v2=True,
            usa_permisos_acciones_v3=True, puede_ver_calendario=True, puede_reagendar_citas=True)
        actor = Usuario.objects.create_user(username="native-http-reschedule-only", password=self.password,
            empresa=selected, rol_sistema=role)
        response = self.client.post("/api/clinica/mobile/v1/auth/login/", json.dumps({"company_slug": selected.slug,
            "username": actor.username, "password": self.password}), content_type="application/json", secure=True)
        self.assertEqual(response.status_code, 200, response.content)
        token = response.json()["token"]
        appointment = self.seed()
        detail = self.read(token, f"agenda/{appointment.pk}/")
        self.assertFalse(detail["data"]["can_edit"])
        self.assertEqual([row["action"] for row in detail["data"]["actions"]], ["reschedule"])
        for action in ("state", "cancel", "marks"):
            self.assertEqual(self.get_data(token, f"agenda/{appointment.pk}/actions/{action}/form/").status_code, 403)
        path = f"agenda/{appointment.pk}/actions/reschedule/"
        schema = self.read(token, path + "form/")
        result = self.post(token, path, schema["data"], {"nueva_fecha_hora": "2030-01-05T14:00", "nueva_fecha_hora_fin": "2030-01-05T15:00"})
        self.assertEqual(result.status_code, 200, result.content)
        self.assertEqual(self.get_data(token, f"agenda/{appointment.pk}/form/").status_code, 403)

    def test_source_revocation_blocks_exact_replay_without_new_save_or_notification(self):
        _, approval, credential = self.approve()
        login = self.login(self.companies["serviciosmedicos"])
        self.assertEqual(login.status_code, 200, login.content)
        token = login.json()["token"]
        appointment = self.seed()
        path = f"agenda/{appointment.pk}/actions/cancel/"
        schema = self.read(token, path + "form/", source=credential)
        fields = {"motivo": "Motivo sintético para comprobar replay"}
        self.assertEqual(self.post(token, path, schema["data"], fields, source=credential).status_code, 200)
        appointment.refresh_from_db()
        old_note = appointment.observacion
        approval.revocado = True
        approval.save(update_fields=["revocado"])
        self.assertEqual(self.post(token, path, schema["data"], fields, source=credential).status_code, 403)
        appointment.refresh_from_db()
        self.assertEqual(appointment.observacion, old_note)
        # Source denial does not revoke the selected-company patient directory.
        self.assertEqual(self.get_data(token, "patients/").status_code, 200)
