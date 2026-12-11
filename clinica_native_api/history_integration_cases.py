"""Explicit synthetic HTTP record/note coverage with the reviewed device gate.

Requires the isolated policy QA overlay, like device_integration_cases. This is
not auto-discovered and must never run against real accounts or clinical data.
"""

import json
import os
from datetime import timedelta

from django.test import TestCase, override_settings
from django.utils import timezone

from clinica.models import HistoriaClinicaEspecialidad, Paciente, PreconsultaClinica
from . import device_integration_cases as device_cases


@override_settings(CLINICA_NATIVE_API_ENABLED=True, CLINICA_NATIVE_WRITES_ENABLED=True)
class ApprovedNativeHistoryIntegrationTests(TestCase):
    setUpTestData = classmethod(device_cases.ApprovedDevicePolicyIntegrationTests.setUpTestData.__func__)
    activate = device_cases.ApprovedDevicePolicyIntegrationTests.activate
    approve = device_cases.ApprovedDevicePolicyIntegrationTests.approve
    login = device_cases.ApprovedDevicePolicyIntegrationTests.login
    get_data = device_cases.ApprovedDevicePolicyIntegrationTests.get_data

    def post_data(self, token, path, payload, credential=None):
        headers = {"HTTP_AUTHORIZATION": f"Bearer {token}"}
        if credential:
            headers["HTTP_X_CLINICA_DEVICE"] = credential
        return self.client.post(f"/api/clinica/mobile/v1/{path}", json.dumps(payload), content_type="application/json", secure=True, **headers)

    def submit(self, token, path, schema, fields, credential=None):
        return self.post_data(token, path, {"fields": fields, "revision": schema["revision"], "submission_key": schema["submission_key"]}, credential)

    def read(self, token, path, credential=None):
        response = self.get_data(token, path, credential=credential)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertIn("no-store", response["Cache-Control"])
        self.assertNotIn("sessionid", self.client.cookies)
        return response.json()

    @staticmethod
    def fields(kind="enfermeria", **changes):
        values = {"fecha_atencion": "2030-01-04T10:00", "estado": "borrador"}
        if kind == "enfermeria":
            values["observaciones"] = "Nota de enfermería ficticia para pruebas"
        else:
            values.update({"historia_enfermedad_actual": "Evolución ficticia para pruebas",
                           "plan_tratamiento": "Texto ficticio de plan para pruebas",
                           "alopecia_grado": "I", "capilar_patron_clinico": ["otro"],
                           "capilar_patron_clinico_otros": "Respuesta ficticia para pruebas"})
        values.update(changes)
        return values

    def test_four_company_record_and_note_http_contract_over_real_device_auth(self):
        corpus = {}
        for index, (slug, company) in enumerate(self.companies.items(), 91):
            patient = Paciente.objects.get(empresa=company)
            patient.sexo = "masculino"
            patient.save(update_fields=["sexo"])
            PreconsultaClinica.objects.create(
                empresa=company, paciente=patient, tipo="general", estado="completada",
                fecha_expiracion=timezone.now() + timedelta(days=2), fecha_completada=timezone.now(),
                token_hash=f"{index:064x}", token_preview="SYNTHETIC", creada_por=self.user,
                motivo_consulta="Motivo general ficticio para pruebas", consentimiento_datos=True,
                datos_generales={"formulario_general": {"diagnostico_medico": "no"}},
            )
            login = self.login(company)
            self.assertEqual(login.status_code, 200, login.content)
            token = login.json()["token"]
            root = f"patients/{patient.pk}/"
            nurse = root + "notes/specialty/enfermeria/"
            capillary = root + "notes/specialty/capilar/"
            nurse_create = self.read(token, nurse + "form/")
            saved = self.submit(token, nurse, nurse_create["data"], self.fields())
            self.assertEqual(saved.status_code, 200, saved.content)
            note_id = saved.json()["data"]["id"]
            nurse_edit = self.read(token, nurse + f"{note_id}/form/")
            edited = self.submit(token, nurse + f"{note_id}/", nurse_edit["data"], {"observaciones": "Nota ficticia actualizada"})
            self.assertEqual(edited.status_code, 200, edited.content)
            self.assertEqual(HistoriaClinicaEspecialidad.objects.get(pk=note_id).empresa, company)
            capillary_create = self.read(token, capillary + "form/")
            capillary_saved = self.submit(token, capillary, capillary_create["data"], self.fields("capilar"))
            self.assertEqual(capillary_saved.status_code, 200, capillary_saved.content)
            capillary_id = capillary_saved.json()["data"]["id"]
            nurse_detail = self.read(token, nurse + f"{note_id}/")
            capillary_detail = self.read(token, capillary + f"{capillary_id}/")
            capillary_edit = self.read(token, capillary + f"{capillary_id}/form/")
            capillary_next = self.read(token, capillary + "form/")
            self.assertTrue(any("enabled_if" in field for section in capillary_next["data"]["sections"] for field in section["fields"]))
            final_schema = self.read(token, nurse + f"{note_id}/form/")
            finalize = self.submit(token, nurse + f"{note_id}/", final_schema["data"], {"estado": "finalizada"})
            self.assertEqual(finalize.status_code, 200, finalize.content)
            replay = self.submit(token, nurse + f"{note_id}/", final_schema["data"], {"estado": "finalizada"})
            self.assertEqual(replay.status_code, 200, replay.content)
            self.assertEqual(finalize.json(), replay.json())
            locked = self.read(token, nurse + f"{note_id}/")
            self.assertTrue(locked["data"]["locked"])
            self.assertFalse(locked["data"]["can_edit"])
            login_data = login.json()
            login_data["token"] = "cln_" + "a" * 32
            responses = {
                "login": login_data, "bootstrap": self.read(token, "bootstrap/"),
                "record": self.read(token, root + "record/"), "general": self.read(token, root + "record/general/"),
                "notes": self.read(token, root + "notes/?namespace=specialty&page_size=25"),
                "nurse_detail": nurse_detail, "locked_detail": locked,
                "capillary_detail": capillary_detail, "nurse_create": nurse_create, "nurse_edit": nurse_edit,
                "capillary_create": capillary_create, "capillary_edit": capillary_edit,
                "capillary_next": capillary_next, "saved": saved.json(), "edited": edited.json(),
            }
            for response in responses.values():
                if isinstance(response.get("data"), dict) and "submission_key" in response["data"]:
                    response["data"]["submission_key"] = "b" * 32
                    response["data"]["revision"] = "a" * 64
            corpus[slug] = responses
            self.assertNotIn("sessionid", self.client.cookies)
        self.assertEqual(HistoriaClinicaEspecialidad.objects.count(), 8)
        if os.environ.get("CLINICA_NATIVE_EXPORT_HISTORY_WIRE") == "1":
            print("NATIVE_SYNTHETIC_HISTORY_WIRE=" + json.dumps(corpus, ensure_ascii=True))

    def test_device_revocation_blocks_record_and_note_submit_without_clinical_changes(self):
        _, approval, credential = self.approve()
        token = self.login(device_credential=credential).json()["token"]
        patient = Paciente.objects.get(empresa=self.hospital)
        path = f"patients/{patient.pk}/notes/specialty/enfermeria/"
        schema = self.read(token, path + "form/", credential)
        approval.revocado = True
        approval.save(update_fields=["revocado"])
        self.assertEqual(self.get_data(token, f"patients/{patient.pk}/record/", credential=credential).status_code, 403)
        response = self.submit(token, path, schema["data"], self.fields(), credential)
        self.assertEqual(response.status_code, 403, response.content)
        self.assertFalse(HistoriaClinicaEspecialidad.objects.exists())

    def test_wrong_company_patient_and_delete_never_access_or_remove_records(self):
        token = self.login(self.hospital).json()["token"]
        own = Paciente.objects.get(empresa=self.hospital)
        other = Paciente.objects.get(empresa=self.companies["medical_spa"])
        self.assertEqual(self.get_data(token, f"patients/{other.pk}/record/").status_code, 404)
        note = HistoriaClinicaEspecialidad.objects.create(empresa=self.hospital, paciente=own, tipo="enfermeria", observaciones="Ficticio")
        path = f"/api/clinica/mobile/v1/patients/{own.pk}/notes/specialty/enfermeria/{note.pk}/"
        response = self.client.delete(path, secure=True, HTTP_AUTHORIZATION=f"Bearer {token}")
        self.assertEqual(response.status_code, 405)
        self.assertTrue(HistoriaClinicaEspecialidad.objects.filter(pk=note.pk).exists())
