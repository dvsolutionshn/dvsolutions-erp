"""Explicit in-memory HTTP proof for native preconsultations and series."""
import base64
import gzip
import json
import os
from datetime import datetime, timezone as utc_timezone
from unittest.mock import patch

from django.test import TestCase, override_settings
from clinica.models import Paciente, PreconsultaClinica, ServicioClinico
from . import clinical_workspace_integration_cases as clinical, device_integration_cases as devices
from . import workflow_integration_cases as workflows


@override_settings(CLINICA_NATIVE_API_ENABLED=True, CLINICA_NATIVE_WRITES_ENABLED=True,
    PUBLIC_BASE_URL="https://clinic.example", ACCESS_PUBLIC_BASE_URL="")
class ApprovedNativeExtrasIntegrationTests(TestCase):
    NOW = datetime(2026, 12, 19, 12, tzinfo=utc_timezone.utc)
    activate = devices.ApprovedDevicePolicyIntegrationTests.activate
    approve = devices.ApprovedDevicePolicyIntegrationTests.approve
    login = devices.ApprovedDevicePolicyIntegrationTests.login
    get_data = devices.ApprovedDevicePolicyIntegrationTests.get_data
    read = workflows.ApprovedNativeWorkflowIntegrationTests.read
    post_json = workflows.ApprovedNativeWorkflowIntegrationTests.post_json
    headers = staticmethod(workflows.ApprovedNativeWorkflowIntegrationTests.headers)
    sanitized = staticmethod(workflows.ApprovedNativeWorkflowIntegrationTests.sanitized)
    route = staticmethod(clinical.ApprovedClinicalWorkspaceIntegrationTests.route)

    @classmethod
    def setUpTestData(cls):
        clinical.ApprovedClinicalWorkspaceIntegrationTests.setUpTestData.__func__(cls)
        cls.professionals["hospital_mia"].nombre = "Dr. Luis Gonzales sintético"
        cls.professionals["hospital_mia"].save(update_fields=["nombre"])
        cls.service = ServicioClinico.objects.create(empresa=cls.hospital, nombre="Consulta sintética", duracion_minutos=30)

    def setUp(self):
        clock = patch("django.utils.timezone.now", return_value=self.NOW)
        clock.start()
        self.addCleanup(clock.stop)
        for target in ("django.core.mail.EmailMessage.send", "crm.services.enviar_plantilla_cita_whatsapp"):
            sender = patch(target)
            mocked = sender.start()
            self.addCleanup(sender.stop)
            self.addCleanup(mocked.assert_not_called)

    def test_preconsultation_http_four_companies_first_url_replay_metadata_and_wire(self):
        corpus = {}
        for index, (slug, company) in enumerate(self.companies.items()):
            response = self.login(company)
            self.assertEqual(response.status_code, 200, response.content)
            token, patient_id = response.json()["token"], self.patient_ids[slug]
            form_path = self.route("preconsultations", action="create", patient_id=patient_id, form=True)
            save_path = self.route("preconsultations", action="create", patient_id=patient_id)
            schema = self.read(token, form_path)
            saved = self.post_json(token, save_path, schema["data"], {"tipo": "general"})
            self.assertEqual(saved.status_code, 200, saved.content)
            self.assertTrue(saved.json()["data"]["token_available"])
            replay = self.post_json(token, save_path, schema["data"], {"tipo": "general"})
            self.assertEqual(replay.status_code, 200, replay.content)
            self.assertFalse(replay.json()["data"]["token_available"])
            self.assertIsNone(replay.json()["data"]["url"])
            self.assertEqual(PreconsultaClinica.objects.filter(empresa=company, paciente_id=patient_id).count(), 1)
            first_wire = saved.json()
            first_wire["data"]["url"] = "https://clinic.example/formularios/clinica/" + "T" * 43 + "/"
            record_id = first_wire["data"]["id"]
            vector = {"bootstrap": self.read(token, "bootstrap/"), "catalog": self.read(token, "workspace/"),
                "patient_id": patient_id, "forms": {"preconsultations_create": schema},
                "saved": {"preconsultations": first_wire}, "replayed": {"preconsultations": replay.json()},
                "lists": {"preconsultations": self.read(token, self.route("preconsultations", patient_id=patient_id))},
                "details": {"preconsultations": self.read(token, f"workspace/clinical/preconsultations/{record_id}/?patient_id={patient_id}")}}
            series_schema = self.read(token, self.route("series", action="create", form=True))
            vector["forms"]["series_create"] = series_schema
            series_fields = {"paciente": str(self.patient_ids["hospital_mia"]), "profesional_salud": str(self.professionals["hospital_mia"].pk),
                "servicio_clinico": str(self.service.pk), "fecha_cita": f"2030-04-{index * 5 + 1:02d}", "hora_cita": "10:00",
                "periodo_cita": "AM", "estado": "pendiente", "virtual": True, "pagada": True, "crear_serie": True, "cantidad_serie": "3"}
            series = self.post_json(token, self.route("series", action="create"), series_schema["data"], series_fields)
            self.assertEqual(series.status_code, 200, series.content)
            self.assertEqual(series.json()["data"]["count"], 3)
            self.assertEqual(self.post_json(token, self.route("series", action="create"), series_schema["data"], series_fields).json(), series.json())
            vector["saved"]["series"] = series.json()
            vector["lists"]["series"] = self.read(token, self.route("series"))
            corpus[slug] = self.sanitized(vector)
        if os.environ.get("CLINICA_NATIVE_EXPORT_EXTRAS_WIRE") == "1":
            print("NATIVE_SYNTHETIC_EXTRAS_WIRE=" + base64.b64encode(gzip.compress(json.dumps(corpus, ensure_ascii=False,
                separators=(",", ":")).encode(), mtime=0)).decode("ascii"))

    def test_preconsultation_real_device_revocation_rejects_read_and_generation(self):
        _state, approval, credential = self.approve()
        response = self.login(device_credential=credential)
        self.assertEqual(response.status_code, 200, response.content)
        token, patient = response.json()["token"], Paciente.objects.get(pk=self.patient_ids["hospital_mia"])
        schema = self.read(token, self.route("preconsultations", action="create", patient_id=patient.pk, form=True), credential)
        approval.revocado = True
        approval.save(update_fields=["revocado"])
        denied = self.post_json(token, self.route("preconsultations", action="create", patient_id=patient.pk),
            schema["data"], {"tipo": "general"}, credential)
        self.assertEqual(denied.status_code, 403)
        self.assertFalse(PreconsultaClinica.objects.exists())
        self.assertEqual(self.get_data(token, self.route("preconsultations", patient_id=patient.pk), credential=credential).status_code, 403)
