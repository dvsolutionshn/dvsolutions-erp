"""Explicit synthetic HTTP/device-policy QA for treatments/plans/therapy notes.

Run only with the reviewed private-policy QA overlay, SQLite memory and the
NoNetworkRunner. Optional Dart wire export contains fabricated records only;
bearers/device secrets are excluded and mutation grants are inert placeholders.
"""

import base64
import gzip
import json
import os
from unittest.mock import patch

from django.test import TestCase, override_settings

from clinica.models import HistoriaClinicaEspecialidad, Paciente, PlanTratamientoPaciente, ProfesionalSalud, ServicioClinico, TratamientoPaciente
from core.models import RolSistema, Usuario

from . import device_integration_cases as device_cases, document_integration_cases as document_cases


@override_settings(CLINICA_NATIVE_API_ENABLED=True, CLINICA_NATIVE_WRITES_ENABLED=True)
class ApprovedNativeWorkflowIntegrationTests(TestCase):
    setUpTestData = classmethod(device_cases.ApprovedDevicePolicyIntegrationTests.setUpTestData.__func__)
    activate = device_cases.ApprovedDevicePolicyIntegrationTests.activate
    approve = device_cases.ApprovedDevicePolicyIntegrationTests.approve
    login = device_cases.ApprovedDevicePolicyIntegrationTests.login
    get_data = device_cases.ApprovedDevicePolicyIntegrationTests.get_data
    headers = staticmethod(document_cases.ApprovedNativeDocumentIntegrationTests.headers)
    sanitized = staticmethod(document_cases.ApprovedNativeDocumentIntegrationTests.sanitized)
    read = document_cases.ApprovedNativeDocumentIntegrationTests.read
    post_json = document_cases.ApprovedNativeDocumentIntegrationTests.post_json

    def setUp(self):
        for company in self.companies.values():
            ProfesionalSalud.objects.create(empresa=company, usuario=self.user, nombre="Profesional ficticio QA")
            ServicioClinico.objects.create(empresa=company, nombre="Servicio ficticio QA", activo=True)

    def treatment_fields(self, company):
        return {"nombre": "Tratamiento ficticio sin uso clínico", "servicio": str(ServicioClinico.objects.get(empresa=company).pk),
                "fecha_inicio": "2030-01-04", "fecha_fin_estimada": "2030-01-09", "estado": "planificado",
                "objetivo": "Objetivo sintético para probar la interfaz", "plan_clinico": "Texto ficticio escrito para pruebas",
                "monto_estimado": "125.50"}

    def test_real_http_four_company_treatments_plans_therapies_and_sanitized_wire(self):
        corpus = {}
        for slug, company in self.companies.items():
            patient = Paciente.objects.get(empresa=company)
            response = self.login(company)
            self.assertEqual(response.status_code, 200, response.content)
            token = response.json()["token"]
            prefix = f"patients/{patient.pk}/"
            treatment_schema = self.read(token, prefix + "treatments/form/")
            created = self.post_json(token, prefix + "treatments/", treatment_schema["data"], self.treatment_fields(company))
            self.assertEqual(created.status_code, 200, created.content)
            treatment_id = created.json()["data"]["id"]
            replay = self.post_json(token, prefix + "treatments/", treatment_schema["data"], self.treatment_fields(company))
            self.assertEqual(replay.status_code, 200, replay.content)
            self.assertEqual(replay.json()["data"]["id"], treatment_id)
            plan_schema = self.read(token, prefix + "plans/form/")
            saved_plan = self.post_json(token, prefix + "plans/", plan_schema["data"], {"texto": "Plan manual ficticio para el equipo clínico QA"})
            self.assertEqual(saved_plan.status_code, 200, saved_plan.content)
            plan_id = saved_plan.json()["data"]["id"]
            specialty = HistoriaClinicaEspecialidad.objects.create(empresa=company, paciente=patient, tipo="medicina_estetica",
                historia_enfermedad_actual="HEA-PRIVADA-FICTICIA-NO-EXPORTAR", plan_tratamiento="Plan compartido ficticio QA",
                datos_especialidad={"_plan_compartido": True, "private": "NO-EXPORTAR"}, creado_por=self.user)
            therapy_schema = self.read(token, prefix + "notes/specialty/terapias/form/")
            therapy = self.post_json(token, prefix + "notes/specialty/terapias/", therapy_schema["data"], {
                "fecha_atencion": "2030-01-04T10:15", "estado": "borrador", "historia_enfermedad_actual": "Evolución de terapia ficticia QA",
                "plan_tratamiento": "Plan de terapia ficticio sin uso clínico"})
            self.assertEqual(therapy.status_code, 200, therapy.content)
            therapy_id = therapy.json()["data"]["id"]
            entry = {"bootstrap": self.read(token, "bootstrap/"), "patients": self.read(token, "patients/"),
                     "treatment_form": treatment_schema, "treatment_list": self.read(token, "treatments/"),
                     "treatment_patient_list": self.read(token, prefix + "treatments/"),
                     "treatment_detail": self.read(token, f"treatments/{treatment_id}/"),
                     "treatment_options": {"paciente": self.read(token, "treatments/form/options/?field=paciente"),
                                           "servicio": self.read(token, prefix + "treatments/options/?field=servicio")},
                     "plan_form": plan_schema, "plan_list": self.read(token, prefix + "plans/"),
                     "plan_detail_manual": self.read(token, prefix + f"plans/manual/{plan_id}/"),
                     "plan_detail_specialty": self.read(token, prefix + f"plans/specialty/{specialty.pk}/"),
                     "therapy_record": self.read(token, prefix + "record/"), "therapy_form": therapy_schema,
                     "therapy_list": self.read(token, prefix + "notes/?namespace=specialty&type=terapias"),
                     "therapy_note_detail": self.read(token, prefix + f"notes/specialty/terapias/{therapy_id}/")}
            self.assertEqual(entry["treatment_detail"]["data"]["patient_id"], patient.pk)
            self.assertEqual(entry["plan_detail_specialty"]["data"]["text"], "Plan compartido ficticio QA")
            self.assertNotIn("HEA-PRIVADA-FICTICIA", json.dumps(entry["plan_list"]) + json.dumps(entry["plan_detail_specialty"]))
            self.assertTrue(entry["bootstrap"]["capabilities"]["therapies_read"])
            self.assertTrue(entry["bootstrap"]["capabilities"]["therapy_note_create"])
            corpus[slug] = self.sanitized(entry)
        self.assertEqual((TratamientoPaciente.objects.count(), PlanTratamientoPaciente.objects.count()), (4, 4))
        if os.environ.get("CLINICA_NATIVE_EXPORT_WORKFLOW_WIRE") == "1":
            payload = json.dumps(corpus, ensure_ascii=False, separators=(",", ":"))
            self.assertNotIn('"token"', payload)
            self.assertNotIn('"device_credential"', payload)
            self.assertNotIn('"password"', payload)
            packed = gzip.compress(payload.encode("utf-8"), mtime=0)
            print("NATIVE_SYNTHETIC_WORKFLOW_WIRE=" + base64.b64encode(packed).decode("ascii"))

    def test_real_device_revocation_precedes_treatment_or_plan_save_and_reads(self):
        _, approval, credential = self.approve()
        response = self.login(device_credential=credential)
        self.assertEqual(response.status_code, 200, response.content)
        token = response.json()["token"]
        patient = Paciente.objects.get(empresa=self.hospital)
        prefix = f"patients/{patient.pk}/"
        treatment_schema = self.read(token, prefix + "treatments/form/", credential)
        plan_schema = self.read(token, prefix + "plans/form/", credential)
        approval.revocado = True
        approval.save(update_fields=["revocado"])
        with patch("clinica_native_api.treatments._guardar_tratamiento_formulario") as treatment_save, \
             patch("clinica_native_api.treatments._guardar_plan_tratamiento_formulario") as plan_save:
            self.assertEqual(self.post_json(token, prefix + "treatments/", treatment_schema["data"], self.treatment_fields(self.hospital), credential).status_code, 403)
            self.assertEqual(self.post_json(token, prefix + "plans/", plan_schema["data"], {"texto": "Plan ficticio"}, credential).status_code, 403)
            treatment_save.assert_not_called()
            plan_save.assert_not_called()
        self.assertEqual(self.get_data(token, "treatments/", credential=credential).status_code, 403)
        self.assertFalse(TratamientoPaciente.objects.exists())
        self.assertFalse(PlanTratamientoPaciente.objects.exists())

    def test_real_http_company_scope_and_create_only_do_not_grant_read_history(self):
        token = self.login(self.hospital).json()["token"]
        own = Paciente.objects.get(empresa=self.hospital)
        foreign = Paciente.objects.get(empresa=self.companies["medical_spa"])
        self.assertEqual(self.get_data(token, f"patients/{foreign.pk}/treatments/form/").status_code, 404)
        self.assertEqual(self.get_data(token, f"patients/{foreign.pk}/plans/").status_code, 404)
        role = RolSistema.objects.create(codigo="native-workflow-create-only", nombre="Crear tratamientos ficticio",
            es_rol_clinico=True, usa_permisos_clinicos_granulares=True, puede_editar_planes_tratamiento=True)
        creator = Usuario.objects.create_user(username="native-workflow-creator", password=self.password, empresa=self.hospital, rol_sistema=role)
        response = self.client.post("/api/clinica/mobile/v1/auth/login/", json.dumps({"company_slug": self.hospital.slug,
            "username": creator.username, "password": self.password}), content_type="application/json", secure=True)
        self.assertEqual(response.status_code, 200, response.content)
        create_token = response.json()["token"]
        self.assertEqual(self.get_data(create_token, "treatments/").status_code, 403)
        self.assertEqual(self.get_data(create_token, f"patients/{own.pk}/plans/").status_code, 403)
        self.read(create_token, f"patients/{own.pk}/treatments/form/")
        self.read(create_token, f"patients/{own.pk}/plans/form/")
        options = self.read(create_token, "treatments/form/options/?field=paciente")
        self.assertEqual(options["data"]["items"], [{"id": own.pk, "label": own.nombre}])
