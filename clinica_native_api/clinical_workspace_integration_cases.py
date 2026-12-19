"""Explicit synthetic clinical workspace HTTP QA with the approved device policy."""
import base64
import gzip
import json
import os
from datetime import datetime, timezone as utc_timezone
from unittest.mock import patch

from django.test import TestCase, override_settings

from clinica.forms import FUNCIONES_ORGANICAS_SISTEMAS
from clinica.models import AntecedenteAdicionalHistorial, Paciente, ProfesionalSalud, PreconsultaClinica
from core.models import RolSistema, Usuario
from . import device_integration_cases as device_cases, workflow_integration_cases as workflows


@override_settings(CLINICA_NATIVE_API_ENABLED=True, CLINICA_NATIVE_WRITES_ENABLED=True)
class ApprovedClinicalWorkspaceIntegrationTests(TestCase):
    NOW = datetime(2026, 12, 19, 12, tzinfo=utc_timezone.utc)
    activate = device_cases.ApprovedDevicePolicyIntegrationTests.activate
    approve = device_cases.ApprovedDevicePolicyIntegrationTests.approve
    login = device_cases.ApprovedDevicePolicyIntegrationTests.login
    get_data = device_cases.ApprovedDevicePolicyIntegrationTests.get_data
    read = workflows.ApprovedNativeWorkflowIntegrationTests.read
    post_json = workflows.ApprovedNativeWorkflowIntegrationTests.post_json
    headers = staticmethod(workflows.ApprovedNativeWorkflowIntegrationTests.headers)
    sanitized = staticmethod(workflows.ApprovedNativeWorkflowIntegrationTests.sanitized)

    @classmethod
    def setUpTestData(cls):
        with patch("django.utils.timezone.now", return_value=cls.NOW):
            device_cases.ApprovedDevicePolicyIntegrationTests.setUpTestData.__func__(cls)
            cls.professionals, cls.patient_ids = {}, {}
            for slug, company in cls.companies.items():
                cls.professionals[slug] = ProfesionalSalud.objects.create(empresa=company, usuario=cls.user,
                    nombre="Dr. Luis González ficticio " + slug)
                patient = Paciente.objects.get(empresa=company)
                patient.identidad = f"08011992006{patient.pk:02d}"
                patient.save(update_fields=["identidad"])
                cls.patient_ids[slug] = patient.pk

    def setUp(self):
        clock = patch("django.utils.timezone.now", return_value=self.NOW)
        clock.start()
        self.addCleanup(clock.stop)
        for name in ("django.core.mail.EmailMessage.send", "crm.services.enviar_plantilla_cita_whatsapp"):
            sender = patch(name)
            mocked = sender.start()
            self.addCleanup(sender.stop)
            self.addCleanup(mocked.assert_not_called)

    @staticmethod
    def route(feature, *, action=None, patient_id=None, record_id=None, form=False):
        suffix = f"workspace/clinical/{feature}/" + ("form/" if form else "")
        pairs = []
        for key, value in (("action", action), ("patient_id", patient_id), ("record_id", record_id)):
            if value is not None:
                pairs.append(f"{key}={value}")
        return suffix + ("?" + "&".join(pairs) if pairs else "")

    def test_four_company_http_clinical_forms_history_and_wire(self):
        corpus = {}
        for index, (slug, company) in enumerate(self.companies.items()):
            response = self.login(company)
            self.assertEqual(response.status_code, 200, response.content)
            token, patient = response.json()["token"], Paciente.objects.get(pk=self.patient_ids[slug], empresa=company)
            vector = {"bootstrap": self.read(token, "bootstrap/"), "catalog": self.read(token, "workspace/"),
                "patients": self.read(token, "patients/"), "patient_id": patient.pk, "forms": {}, "lists": {}, "details": {}, "saved": {}}
            for feature, action, fields in (
                ("antecedents", "configure", {"contenido": "Antecedentes ficticios conservados en auditoría"}),
                ("evaluation", "create", {"fecha_atencion": "2026-12-19T10:00", "estado": "borrador",
                    **{f"funcion_{code}": "normal" for code, _label in FUNCIONES_ORGANICAS_SISTEMAS},
                    "examen_peso": "68 kg", "examen_fisico": "Examen físico ficticio", "plan_tratamiento": "Plan de pruebas"}),
                ("tricopigmentation", "create", {"fecha_atencion": "2026-12-19T10:30", "estado": "borrador",
                    "numero_sesion": "1", "zona_tratada": "Zona de prueba", "evaluacion": "Evolución ficticia", "indicaciones": "Texto de prueba"}),
                ("restrictions", "create", {"motivo": "Motivo ficticio de prueba", "confirmar": True}),
            ):
                schema = self.read(token, self.route(feature, action=action, patient_id=patient.pk, form=True))
                vector["forms"][feature + "_" + action] = schema
                saved = self.post_json(token, self.route(feature, action=action, patient_id=patient.pk), schema["data"], fields)
                self.assertEqual(saved.status_code, 200, saved.content)
                vector["saved"][feature] = saved.json()
                replay = self.post_json(token, self.route(feature, action=action, patient_id=patient.pk), schema["data"], fields)
                self.assertEqual(replay.json(), saved.json())
                listed = self.read(token, self.route(feature, patient_id=patient.pk))
                vector["lists"][feature] = listed
                record_id = listed["data"]["items"][0]["id"]
                vector["details"][feature] = self.read(token, f"workspace/clinical/{feature}/{record_id}/?patient_id={patient.pk}")
            enable_schema = self.read(token, self.route("restrictions", action="configure", patient_id=patient.pk, form=True))
            vector["forms"]["restrictions_configure"] = enable_schema
            enabled = self.post_json(token, self.route("restrictions", action="configure", patient_id=patient.pk),
                enable_schema["data"], {"motivo": "Habilitación ficticia", "confirmar": True})
            self.assertEqual(enabled.status_code, 200, enabled.content)
            general_schema = self.read(token, self.route("general", action="configure", patient_id=patient.pk, form=True))
            vector["forms"]["general_configure"] = general_schema
            from clinica.test_mobile_general_history import MobileGeneralHistoryIntegrationTests as original
            fields = original.data(original, paciente=patient, mobile=False)
            offered = {field["name"]: field for section in general_schema["data"]["sections"] for field in section["fields"]}
            fields = {key: (True if offered[key]["type"] == "boolean" and value == "on" else value)
                for key, value in fields.items() if key in offered and not offered[key]["read_only"]}
            general = self.post_json(token, self.route("general", action="configure", patient_id=patient.pk), general_schema["data"], fields)
            self.assertEqual(general.status_code, 200, general.content)
            vector["saved"]["general"] = general.json()
            vector["lists"]["general"] = self.read(token, self.route("general", patient_id=patient.pk))
            # Each selected clinic uses its original authorized central agenda.
            availability = self.read(token, self.route("availability", action="create", form=True))
            vector["forms"]["availability_create"] = availability
            vector["availability_options"] = self.read(token, "workspace/clinical/availability/options/?action=create&field=profesional")
            blocked = self.post_json(token, self.route("availability", action="create"), availability["data"], {
                "profesional": str(self.professionals["hospital_mia"].pk),
                "fecha": f"2030-03-{index+1:02d}", "fecha_fin": f"2030-03-{index+1:02d}",
                "dia_completo": True, "motivo": "No disponible ficticio"})
            self.assertEqual(blocked.status_code, 200, blocked.content)
            vector["saved"]["availability"] = blocked.json()
            vector["lists"]["availability"] = self.read(token, self.route("availability"))
            vector["details"]["availability"] = self.read(token, f"workspace/clinical/availability/{blocked.json()['data']['id']}/")
            corpus[slug] = self.sanitized(vector)
        if os.environ.get("CLINICA_NATIVE_EXPORT_CLINICAL_WORKSPACE_WIRE") == "1":
            payload = json.dumps(corpus, ensure_ascii=False, separators=(",", ":"))
            for secret in ('"token"', '"password"', '"device_credential"'):
                self.assertNotIn(secret, payload)
            print("NATIVE_SYNTHETIC_CLINICAL_WORKSPACE_WIRE=" + base64.b64encode(gzip.compress(payload.encode("utf-8"), mtime=0)).decode("ascii"))

    def test_real_policy_revocation_prevents_clinical_save_and_read(self):
        _state, approval, credential = self.approve()
        response = self.login(device_credential=credential)
        self.assertEqual(response.status_code, 200, response.content)
        token, patient = response.json()["token"], Paciente.objects.get(empresa=self.hospital)
        schema = self.read(token, self.route("antecedents", action="configure", patient_id=patient.pk, form=True), credential)
        approval.revocado = True
        approval.save(update_fields=["revocado"])
        result = self.post_json(token, self.route("antecedents", action="configure", patient_id=patient.pk),
            schema["data"], {"contenido": "No debe guardarse"}, credential)
        self.assertEqual(result.status_code, 403)
        self.assertEqual(self.get_data(token, self.route("antecedents", patient_id=patient.pk), credential=credential).status_code, 403)
        self.assertFalse(AntecedenteAdicionalHistorial.objects.exists())

    def test_foreign_patient_context_cannot_borrow_form_or_grant(self):
        response = self.login()
        self.assertEqual(response.status_code, 200, response.content)
        token = response.json()["token"]
        patient = Paciente.objects.get(empresa=self.hospital)
        foreign = Paciente.objects.get(empresa=self.companies["medical_spa"])
        schema = self.read(token, self.route("antecedents", action="configure", patient_id=patient.pk, form=True))
        self.assertEqual(self.get_data(token, self.route("antecedents", action="configure", patient_id=foreign.pk, form=True)).status_code, 404)
        result = self.post_json(token, self.route("antecedents", action="configure", patient_id=foreign.pk),
            schema["data"], {"contenido": "No permitido"})
        self.assertEqual(result.status_code, 404)
        self.assertFalse(AntecedenteAdicionalHistorial.objects.exists())
