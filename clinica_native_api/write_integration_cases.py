"""Explicit synthetic HTTP writes over the reviewed real device-policy overlay.

Like device_integration_cases, not discovered by the normal package suite.
Requires the isolated QA checkout, never a real account or production database.
"""

import json
import os
from unittest.mock import patch

from django.test import TestCase, override_settings

from clinica.models import Paciente, ProfesionalSalud, ServicioClinico
from crm.models import CitaCliente
from . import device_integration_cases as device_cases


@override_settings(CLINICA_NATIVE_API_ENABLED=True, CLINICA_NATIVE_WRITES_ENABLED=True)
class ApprovedNativeWriteIntegrationTests(TestCase):
    setUpTestData = classmethod(device_cases.ApprovedDevicePolicyIntegrationTests.setUpTestData.__func__)
    activate = device_cases.ApprovedDevicePolicyIntegrationTests.activate
    approve = device_cases.ApprovedDevicePolicyIntegrationTests.approve
    login = device_cases.ApprovedDevicePolicyIntegrationTests.login
    get_data = device_cases.ApprovedDevicePolicyIntegrationTests.get_data

    def post_data(self, token, path, payload, credential=None, source=None):
        headers = {"HTTP_AUTHORIZATION": f"Bearer {token}"}
        if credential:
            headers["HTTP_X_CLINICA_DEVICE"] = credential
        if source:
            headers["HTTP_X_CLINICA_SOURCE_DEVICE"] = source
        return self.client.post(f"/api/clinica/mobile/v1/{path}", json.dumps(payload), content_type="application/json", secure=True, **headers)

    @staticmethod
    def patient_fields(index):
        return {"nombres": f"Paciente{index}", "apellidos": "Ficticio Integración", "tipo_id": "dni",
                "identidad": f"0801{index:09d}", "fecha_nacimiento": "1990-05-20", "sexo": "femenino",
                "estado_civil": "soltero", "telefono_codigo_area": "504", "telefono": "99998888",
                "informante": "yo_mismo", "referido_por": "no_aplica", "motivo_categoria": ["no_aplica"]}

    def submit_schema(self, token, path, schema, fields, **headers):
        return self.post_data(token, path, {"fields": fields, "revision": schema["revision"], "submission_key": schema["submission_key"]}, **headers)

    def test_http_create_edit_four_companies_exports_only_synthetic_schemas(self):
        professional = ProfesionalSalud.objects.create(empresa=self.hospital, nombre="Dr Luis Gonzales", especialidad="medico")
        service = ServicioClinico.objects.create(empresa=self.hospital, nombre="Consulta ficticia", categoria="consulta", duracion_minutos=30)
        corpus = {}
        with patch("crm.views._programar_whatsapp_cita") as notify:
            for index, (slug, company) in enumerate(self.companies.items(), 41):
                login = self.login(company)
                self.assertEqual(login.status_code, 200, login.content)
                token = login.json()["token"]
                create_schema = self.get_data(token, "patients/form/")
                self.assertEqual(create_schema.status_code, 200, create_schema.content)
                saved = self.submit_schema(token, "patients/", create_schema.json()["data"], self.patient_fields(index))
                self.assertEqual(saved.status_code, 200, saved.content)
                patient_id = saved.json()["data"]["id"]
                edit_schema = self.get_data(token, f"patients/{patient_id}/form/")
                self.assertEqual(edit_schema.status_code, 200, edit_schema.content)
                edited = self.submit_schema(token, f"patients/{patient_id}/", edit_schema.json()["data"], {"telefono": "99997777"})
                self.assertEqual(edited.status_code, 200, edited.content)
                self.assertEqual(Paciente.objects.get(pk=patient_id).telefono, "50499997777")
                central_patient = Paciente.objects.get(empresa=self.hospital, identidad=self.patient_fields(index)["identidad"])
                appointment_schema = self.get_data(token, "agenda/form/?date=2030-01-04")
                self.assertEqual(appointment_schema.status_code, 200, appointment_schema.content)
                # Sequential disjoint times keep the original availability validator active.
                hour = f"{index - 33:02d}:00"
                fields = {"paciente": str(central_patient.pk), "servicio_clinico": str(service.pk),
                          "profesional_salud": str(professional.pk), "fecha_cita": "2030-01-04",
                          "hora_cita": hour, "periodo_cita": "AM", "virtual": True, "pagada": True, "cortesia": False}
                appointment = self.submit_schema(token, "agenda/", appointment_schema.json()["data"], fields)
                self.assertEqual(appointment.status_code, 200, appointment.content)
                appointment_id = appointment.json()["data"]["id"]
                appointment_edit = self.get_data(token, f"agenda/{appointment_id}/form/")
                self.assertEqual(appointment_edit.status_code, 200, appointment_edit.content)
                edited_appointment = self.submit_schema(token, f"agenda/{appointment_id}/", appointment_edit.json()["data"], {"observacion": "Control ficticio"})
                self.assertEqual(edited_appointment.status_code, 200, edited_appointment.content)
                record = CitaCliente.objects.get(pk=appointment_id)
                self.assertEqual(record.empresa, self.hospital)
                self.assertTrue(record.virtual and record.pagada)
                corpus[slug] = {"patient_create": create_schema.json(), "patient_saved": saved.json(),
                                "patient_edit": edit_schema.json(), "appointment_create": appointment_schema.json(),
                                "appointment_saved": appointment.json(), "appointment_edit": appointment_edit.json()}
            notify.assert_not_called()  # Outer synthetic TestCase transaction never commits.
        if os.environ.get("CLINICA_NATIVE_EXPORT_WRITE_WIRE") == "1":
            # Real native sessions, credentials and clinical body values are not exported.
            for responses in corpus.values():
                for response in responses.values():
                    if "submission_key" in response["data"]:
                        response["data"]["submission_key"] = "b" * 32
                        response["data"]["revision"] = "a" * 64
            print("NATIVE_SYNTHETIC_WRITES_WIRE=" + json.dumps(corpus, ensure_ascii=True))

    def test_device_revocation_blocks_form_and_post_before_clinical_save(self):
        _, device, credential = self.approve()
        token = self.login(device_credential=credential).json()["token"]
        schema = self.get_data(token, "patients/form/", credential=credential)
        self.assertEqual(schema.status_code, 200, schema.content)
        before = Paciente.objects.count()
        device.revocado = True
        device.save(update_fields=["revocado"])
        self.assertEqual(self.get_data(token, "patients/form/", credential=credential).status_code, 403)
        response = self.submit_schema(token, "patients/", schema.json()["data"], self.patient_fields(70), credential=credential)
        self.assertEqual(response.status_code, 403, response.content)
        self.assertEqual(Paciente.objects.count(), before)

    def test_cookie_transport_cannot_submit_with_valid_bearer(self):
        token = self.login().json()["token"]
        schema = self.get_data(token, "patients/form/")
        self.assertEqual(schema.status_code, 200, schema.content)
        self.client.cookies["sessionid"] = token[4:]
        response = self.submit_schema(token, "patients/", schema.json()["data"], self.patient_fields(71))
        self.assertEqual(response.status_code, 403)
