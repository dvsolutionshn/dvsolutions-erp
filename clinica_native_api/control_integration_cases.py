"""Explicit direct-control HTTP QA over reviewed device policy, SQLite memory.

No authentication doubles, appointment-control write adapter, clinical data or
external transport. The optional fixture export replaces grants with inert keys.
"""

import base64
import gzip
import json
import os
from urllib.parse import urlencode

from django import forms
from django.test import TestCase, override_settings
from django.utils import timezone

from clinica.models import Paciente
from core.models import RolSistema, Usuario
from crm.models import CitaCliente
from . import controls, device_integration_cases as device_cases, workflow_integration_cases as workflow_cases


@override_settings(CLINICA_NATIVE_API_ENABLED=True, CLINICA_NATIVE_WRITES_ENABLED=True)
class ApprovedNativeControlIntegrationTests(TestCase):
    setUpTestData = classmethod(device_cases.ApprovedDevicePolicyIntegrationTests.setUpTestData.__func__)
    activate = device_cases.ApprovedDevicePolicyIntegrationTests.activate
    approve = device_cases.ApprovedDevicePolicyIntegrationTests.approve
    login = device_cases.ApprovedDevicePolicyIntegrationTests.login
    get_data = device_cases.ApprovedDevicePolicyIntegrationTests.get_data
    headers = staticmethod(workflow_cases.ApprovedNativeWorkflowIntegrationTests.headers)
    sanitized = staticmethod(workflow_cases.ApprovedNativeWorkflowIntegrationTests.sanitized)
    read = workflow_cases.ApprovedNativeWorkflowIntegrationTests.read
    post_json = workflow_cases.ApprovedNativeWorkflowIntegrationTests.post_json

    @staticmethod
    def query(schema):
        values = {key: value for key, value in schema["scope"].items()
                  if key not in {"patient_id", "kind"} and value is not None}
        return "?" + urlencode(values) if values else ""

    @staticmethod
    def fields(kind, *, number=1, phase=1, finalize=False):
        data = {"cirugia": "Procedimiento ficticio QA", "numero_sesion": str(number),
                "nota_enfermeria": "Nota ficticia de control QA", "accion": "borrador"}
        if kind == "terapias_postquirurgicas":
            data["fase"] = str(phase)
        if finalize:
            cls = controls.CONTROLES_APP[kind][5]
            for name in cls.CAMPOS_REQUERIDOS_FINALIZAR:
                field = cls.base_fields[name]
                if isinstance(field, forms.MultipleChoiceField):
                    data[name] = [next(str(value) for value, label in field.choices if value)]
                elif isinstance(field, forms.TimeField):
                    data[name] = "11:00" if name == "hora_finalizacion" else "10:00"
                elif isinstance(field, forms.IntegerField):
                    data[name] = "3" if name == "escala_dolor" else "30"
                else:
                    data[name] = "Prueba QA"
            data["accion"] = "finalizar"
        return data

    def submit(self, token, prefix, schema, fields, credential=None):
        session_id = schema["scope"].get("session_id")
        path = prefix + "sessions/" + (f"{session_id}/" if session_id else "") + self.query(schema)
        response = self.post_json(token, path, schema, fields, credential)
        self.assertEqual(response.status_code, 200, response.content)
        return response

    def test_four_company_direct_program_session_capacity_and_sanitized_wire(self):
        corpus = {}
        for slug, company in self.companies.items():
            login = self.login(company)
            self.assertEqual(login.status_code, 200, login.content)
            token = login.json()["token"]
            patient = Paciente.objects.get(empresa=company)
            entry = {"bootstrap": self.read(token, "bootstrap/"), "patients": self.read(token, "patients/")}
            ids = {}
            for short, kind in (("camera", "camara_hiperbarica"), ("post", "terapias_postquirurgicas")):
                prefix = f"patients/{patient.pk}/controls/{kind}/"
                create_form = self.read(token, prefix + "sessions/form/")
                response = self.submit(token, prefix, create_form["data"], self.fields(kind))
                session_id = response.json()["data"]["id"]
                replay = self.submit(token, prefix, create_form["data"], self.fields(kind))
                self.assertEqual(replay.json(), response.json())
                detail = self.read(token, prefix + f"sessions/{session_id}/")
                self.assertEqual(detail["data"]["patient_id"], patient.pk)
                program_id = detail["data"]["program_id"]
                edit_form = self.read(token, prefix + f"sessions/form/?program_id={program_id}&session_id={session_id}")
                edited = self.submit(token, prefix, edit_form["data"], {"nota_enfermeria": "Nota ficticia actualizada QA"})
                self.assertEqual(edited.json()["data"]["id"], session_id)
                entry[f"form_{short}_create"], entry[f"form_{short}_edit"] = create_form, edit_form
                entry[f"detail_{short}"] = self.read(token, prefix + f"sessions/{session_id}/")
                ids[kind] = (program_id, session_id)
                if short == "post":
                    second = self.read(token, prefix + f"sessions/form/?program_id={program_id}&phase=2&number=1")
                    self.submit(token, prefix, second["data"], self.fields(kind, phase=2))
                    slot_path = prefix + f"programs/{program_id}/capacity/"
                    slot_form = self.read(token, slot_path + "form/")
                    capacity = self.post_json(token, slot_path, slot_form["data"], {"confirmar": True})
                    self.assertEqual(capacity.status_code, 200, capacity.content)
                    self.assertEqual(self.post_json(token, slot_path, slot_form["data"], {"confirmar": True}).json(), capacity.json())
                    program = controls.CONTROLES_APP[kind][2].objects.get(pk=program_id)
                    self.assertEqual(program.sesiones_habilitadas, 31)
                    self.assertEqual(program.sesiones.count(), 2)
                    entry["slot_form"] = slot_form
                    entry["board_post_phase1"] = self.read(token, prefix + f"programs/{program_id}/?phase=1")
                    entry["board_post_phase2"] = self.read(token, prefix + f"programs/{program_id}/?phase=2")
            kind = "camara_hiperbarica"
            program_id, unused = ids[kind]
            prefix = f"patients/{patient.pk}/controls/{kind}/"
            final_form = self.read(token, prefix + f"sessions/form/?program_id={program_id}&number=3")
            payload = self.fields(kind, number=3, finalize=True)
            saved = self.submit(token, prefix, final_form["data"], payload)
            locked_id = saved.json()["data"]["id"]
            self.assertEqual(self.submit(token, prefix, final_form["data"], payload).json(), saved.json())
            entry["locked_detail"] = self.read(token, prefix + f"sessions/{locked_id}/")
            self.assertTrue(entry["locked_detail"]["data"]["locked"])
            self.assertFalse(entry["locked_detail"]["data"]["can_edit"])
            appointment = CitaCliente.objects.create(empresa=company, paciente=patient,
                titulo="Cámara hiperbárica ficticia QA", fecha_hora=timezone.now())
            linked = controls.CONTROLES_APP[kind][3].objects.create(empresa=company, paciente=patient,
                programa_id=program_id, numero_sesion=2, cita=appointment, nota_enfermeria="Control vinculado ficticio QA")
            entry["linked_detail"] = self.read(token, prefix + f"sessions/{linked.pk}/")
            self.assertFalse(entry["linked_detail"]["data"]["can_edit"])
            if slug != "hospital_mia":
                self.assertEqual(entry["linked_detail"]["data"]["sections"], [])
            denied = self.get_data(token, prefix + f"sessions/form/?program_id={program_id}&session_id={linked.pk}")
            self.assertEqual(denied.status_code, 409)
            linked.refresh_from_db()
            self.assertEqual(linked.cita_id, appointment.pk)
            entry["board_camera"] = self.read(token, prefix + f"programs/{program_id}/")
            for short, kind in (("camera", "camara_hiperbarica"), ("post", "terapias_postquirurgicas")):
                entry[f"control_list_{short}"] = self.read(token, f"patients/{patient.pk}/controls/{kind}/")
            corpus[slug] = self.sanitized(entry)
        if os.environ.get("CLINICA_NATIVE_EXPORT_CONTROL_WIRE") == "1":
            text = json.dumps(corpus, ensure_ascii=False, separators=(",", ":"))
            self.assertNotIn('"token"', text)
            self.assertNotIn('"device_credential"', text)
            packed = gzip.compress(text.encode("utf-8"), mtime=0)
            print("NATIVE_SYNTHETIC_CONTROL_WIRE=" + base64.b64encode(packed).decode("ascii"))

    def test_revoked_device_denies_new_save_and_existing_receipt_before_model_writes(self):
        _, approval, credential = self.approve()
        login = self.login(device_credential=credential)
        self.assertEqual(login.status_code, 200, login.content)
        token = login.json()["token"]
        patient = Paciente.objects.get(empresa=self.hospital)
        kind = "camara_hiperbarica"
        prefix = f"patients/{patient.pk}/controls/{kind}/"
        form = self.read(token, prefix + "sessions/form/", credential)
        self.submit(token, prefix, form["data"], self.fields(kind), credential)
        before = controls.CONTROLES_APP[kind][3].objects.count()
        approval.revocado = True
        approval.save(update_fields=["revocado"])
        response = self.post_json(token, prefix + "sessions/" + self.query(form["data"]), form["data"], self.fields(kind), credential)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.get_data(token, prefix, credential=credential).status_code, 403)
        self.assertEqual(controls.CONTROLES_APP[kind][3].objects.count(), before)

    def test_area_reader_has_no_directory_or_write_and_cross_company_delete_deny(self):
        role = RolSistema.objects.create(codigo="native-control-reader", nombre="Consulta cámara ficticia",
            es_rol_clinico=True, usa_permisos_clinicos_granulares=True, usa_permisos_clinicos_v2=True,
            puede_ver_camara_hiperbarica=True)
        reader = Usuario.objects.create_user(username="native-control-reader", password=self.password, empresa=self.hospital, rol_sistema=role)
        login = self.client.post("/api/clinica/mobile/v1/auth/login/", json.dumps({"company_slug": self.hospital.slug,
            "username": reader.username, "password": self.password}), content_type="application/json", secure=True)
        self.assertEqual(login.status_code, 200, login.content)
        token, own = login.json()["token"], Paciente.objects.get(empresa=self.hospital)
        prefix = f"patients/{own.pk}/controls/camara_hiperbarica/"
        bootstrap = self.read(token, "bootstrap/")
        self.assertTrue(bootstrap["capabilities"]["controls_read_camara_hiperbarica"])
        self.assertFalse(bootstrap["capabilities"]["control_write_camara_hiperbarica"])
        self.assertEqual(self.get_data(token, "patients/").status_code, 403)
        self.assertEqual(self.get_data(token, prefix + "sessions/form/").status_code, 403)
        self.read(token, prefix)
        self.assertEqual(self.get_data(token, f"patients/{own.pk}/controls/terapias_postquirurgicas/").status_code, 403)
        foreign = Paciente.objects.get(empresa=self.companies["medical_spa"])
        self.assertEqual(self.get_data(token, f"patients/{foreign.pk}/controls/camara_hiperbarica/").status_code, 404)
        admin = self.login(self.hospital).json()["token"]
        response = self.client.delete(f"/api/clinica/mobile/v1/{prefix}sessions/1/", secure=True, **self.headers(admin))
        self.assertEqual(response.status_code, 405)
