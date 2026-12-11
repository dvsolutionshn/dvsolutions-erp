"""Real-policy linked-control HTTP QA using fabricated records in SQLite memory.

Explicit opt-in suite only; no real accounts, external transports or deployment.
Wire export strips credentials and replaces submission grants with inert values.
"""

import base64
import gzip
import json
import os
from datetime import datetime
from unittest.mock import patch

from django.contrib.sessions.models import Session
from django.test import TestCase, override_settings
from django.utils import timezone

from clinica.models import Paciente, ProfesionalSalud, ServicioClinico
from core.models import RolSistema, Usuario, UsuarioEmpresaPermiso
from crm.models import CitaCliente

from . import controls, device_integration_cases as device_cases, workflow_integration_cases as workflow_cases
from . import control_integration_cases as control_cases


@override_settings(CLINICA_NATIVE_API_ENABLED=True, CLINICA_NATIVE_WRITES_ENABLED=True)
class ApprovedNativeLinkedControlIntegrationTests(TestCase):
    setUpTestData = classmethod(device_cases.ApprovedDevicePolicyIntegrationTests.setUpTestData.__func__)
    activate = device_cases.ApprovedDevicePolicyIntegrationTests.activate
    approve = device_cases.ApprovedDevicePolicyIntegrationTests.approve
    login = device_cases.ApprovedDevicePolicyIntegrationTests.login
    get_data = device_cases.ApprovedDevicePolicyIntegrationTests.get_data
    sanitized = staticmethod(workflow_cases.ApprovedNativeWorkflowIntegrationTests.sanitized)

    @staticmethod
    def headers(token, credential=None, source=None):
        return {"HTTP_AUTHORIZATION": f"Bearer {token}",
                **({"HTTP_X_CLINICA_DEVICE": credential} if credential else {}),
                **({"HTTP_X_CLINICA_SOURCE_DEVICE": source} if source else {})}

    def read(self, token, path, credential=None, source=None):
        response = self.get_data(token, path, credential=credential, source=source)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertIn("no-store", response["Cache-Control"])
        self.assertNotIn("sessionid", response.cookies)
        return response.json()

    def post(self, token, path, schema, fields, credential=None, source=None):
        return self.client.post(f"/api/clinica/mobile/v1/{path}", json.dumps({"fields": fields,
            "revision": schema["revision"], "submission_key": schema["submission_key"]}),
            content_type="application/json", secure=True, **self.headers(token, credential, source))

    def seed(self, kind="camara_hiperbarica", *, company=None, luis=True):
        company = company or self.hospital
        patient = Paciente.objects.get(empresa=company)
        service = ServicioClinico.objects.create(empresa=company,
            nombre="Cámara hiperbárica ficticia QA" if kind == "camara_hiperbarica" else "Terapia postquirúrgica ficticia QA")
        professional = ProfesionalSalud.objects.create(empresa=company,
            nombre="Dr. Luis Gonzales ficticio QA" if luis else "Otro profesional ficticio QA")
        appointment = CitaCliente.objects.create(empresa=company, paciente=patient, servicio_clinico=service,
            profesional_salud=professional, titulo=service.nombre, fecha_hora=timezone.make_aware(datetime(2030, 1, 4, 10)),
            sesion_servicio=1, fase_servicio=1 if kind == "terapias_postquirurgicas" else None)
        Program, Model = controls.CONTROLES_APP[kind][2:4]
        program = Program.objects.create(empresa=company, paciente=patient, cirugia="Procedimiento ficticio QA", creado_por=self.user)
        record = Model.objects.create(empresa=company, paciente=patient, programa=program, cita=appointment,
            numero_sesion=1, creado_por=self.user, **({"fase": 1} if kind == "terapias_postquirurgicas" else {}))
        return record

    @staticmethod
    def path(record, kind):
        return f"patients/{record.paciente_id}/controls/{kind}/sessions/{record.pk}/linked/"

    def checked_post(self, token, path, schema, fields, **headers):
        response = self.post(token, path, schema, fields, **headers)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertIn("no-store", response["Cache-Control"])
        self.assertNotIn("sessionid", response.cookies)
        return response.json()

    def test_four_selected_companies_keep_hospital_ownership_and_explicit_saved_outcomes(self):
        corpus = {}
        for slug, company in self.companies.items():
            response = self.login(company)
            self.assertEqual(response.status_code, 200, response.content)
            token = response.json()["token"]
            entry = {"bootstrap": self.read(token, "bootstrap/"), "patients": self.read(token, "patients/")}
            for short, kind in (("camera", "camara_hiperbarica"), ("post", "terapias_postquirurgicas")):
                record = self.seed(kind)
                path = self.path(record, kind)
                schema = self.read(token, path + "form/")
                self.assertEqual(schema["company"]["slug"], slug)
                self.assertEqual(schema["data"]["scope"], {"patient_id": record.paciente_id, "kind": kind,
                    "program_id": record.programa_id, "session_id": record.pk, "appointment_id": record.cita_id,
                    "source_company_slug": "hospital_mia"})
                entry[f"form_{short}"] = schema
                entry[f"appointment_{short}"] = self.read(token, f"agenda/{record.cita_id}/")
                if slug == "hospital_mia":
                    entry[f"control_detail_{short}"] = self.read(token,
                        f"patients/{record.paciente_id}/controls/{kind}/sessions/{record.pk}/")
                self.assertTrue(entry[f"appointment_{short}"]["data"]["linked_controls"][0]["can_edit"])
                draft = self.checked_post(token, path, schema["data"], {"nota_enfermeria": "Nota ficticia borrador QA"})
                self.assertEqual((draft["data"]["outcome"], draft["data"]["finalized"]), ("draft", False))
                entry[f"draft_result_{short}"] = draft
                after_draft = self.read(token, path + "form/")
                entry[f"form_{short}_after_draft"] = after_draft
                partial_fields = {"accion": "finalizar", "nota_enfermeria": "Borrador ficticio pendiente de datos QA"}
                partial = self.checked_post(token, path, after_draft["data"], partial_fields)
                self.assertEqual(partial["data"]["outcome"], "draft_saved")
                self.assertTrue(partial["data"]["saved"])
                self.assertFalse(partial["data"]["finalized"])
                self.assertIn("firma_enfermeria", partial["data"]["field_errors"])
                entry[f"draft_saved_result_{short}"] = partial
                replay = self.checked_post(token, path, after_draft["data"], partial_fields)
                self.assertEqual(replay["data"]["outcome"], "draft_saved")
                self.assertTrue(replay["data"]["errors_need_reload"])
                self.assertNotIn("field_errors", replay["data"])
                entry[f"draft_saved_replay_{short}"] = replay
                receipt = str(Session.objects.get(session_key=token[4:]).get_decoded())
                self.assertNotIn(partial_fields["nota_enfermeria"], receipt)
                self.assertNotIn("field_errors", receipt)
                corrected = self.read(token, path + "form/")
                entry[f"form_{short}_after_draft_saved"] = corrected
                fields = control_cases.ApprovedNativeControlIntegrationTests.fields(kind, finalize=True)
                readonly = {field["name"] for section in corrected["data"]["sections"] for field in section["fields"] if field.get("read_only")}
                fields = {name: value for name, value in fields.items() if name not in readonly}
                finished = self.checked_post(token, path, corrected["data"], fields)
                self.assertEqual((finished["data"]["outcome"], finished["data"]["finalized"]), ("finalized", True))
                entry[f"finalized_result_{short}"] = finished
                entry[f"finalized_replay_{short}"] = self.checked_post(token, path, corrected["data"], fields)
                record.refresh_from_db()
                self.assertEqual((record.empresa_id, record.paciente_id, record.cita_id), (self.hospital.pk, schema["data"]["scope"]["patient_id"], schema["data"]["scope"]["appointment_id"]))
                self.assertTrue(record.bloqueada)
                entry[f"appointment_{short}_locked"] = self.read(token, f"agenda/{record.cita_id}/")
                self.assertFalse(entry[f"appointment_{short}_locked"]["data"]["linked_controls"][0]["can_edit"])
                locked = self.get_data(token, path + "form/")
                self.assertEqual(locked.status_code, 409)
                entry[f"locked_form_{short}"] = locked.json()
            corpus[slug] = self.sanitized(entry)
        if os.environ.get("CLINICA_NATIVE_EXPORT_LINKED_CONTROL_WIRE") == "1":
            text = json.dumps(corpus, ensure_ascii=False, separators=(",", ":"))
            for forbidden in ('"token"', '"password"', '"device_credential"', '"source_device_credential"'):
                self.assertNotIn(forbidden, text)
            packed = gzip.compress(text.encode("utf-8"), mtime=0)
            print("NATIVE_SYNTHETIC_LINKED_CONTROL_WIRE=" + base64.b64encode(packed).decode("ascii"))

    def test_source_device_revocation_blocks_hospital_and_satellite_replays_before_write(self):
        for selected_slug in ("hospital_mia", "serviciosmedicos"):
            # Restore the synthetic policy between the two independent paths.
            from core.models import EstadoSeguridadAcceso, EquipoAutorizado, PoliticaAccesoEquipo
            EquipoAutorizado.objects.all().delete()
            EstadoSeguridadAcceso.objects.all().delete()
            PoliticaAccesoEquipo.objects.update(activa=False)
            _, approval, credential = self.approve()
            company = self.companies[selected_slug]
            login = self.login(company, **({"device_credential": credential} if selected_slug == "hospital_mia" else {}))
            self.assertEqual(login.status_code, 200, login.content)
            token = login.json()["token"]
            record = self.seed()
            path = self.path(record, "camara_hiperbarica")
            headers = {"credential": credential} if selected_slug == "hospital_mia" else {"source": credential}
            schema = self.read(token, path + "form/", **headers)
            fields = {"nota_enfermeria": "Nota sintética antes de revocación"}
            self.checked_post(token, path, schema["data"], fields, **headers)
            record.refresh_from_db()
            previous = record.nota_enfermeria
            approval.revocado = True
            approval.save(update_fields=["revocado"])
            with patch("clinica_native_api.linked_controls._guardar_control_cita_formularios") as save:
                self.assertEqual(self.post(token, path, schema["data"], fields, **headers).status_code, 403)
                save.assert_not_called()
            self.assertEqual(self.get_data(token, path + "form/", **headers).status_code, 403)
            record.refresh_from_db()
            self.assertEqual(record.nota_enfermeria, previous)

    def test_own_satellite_readonly_control_does_not_require_new_hospital_device_approval(self):
        self.activate(self.hospital)
        selected = self.companies["serviciosmedicos"]
        token = self.login(selected).json()["token"]
        record = self.seed(company=selected)
        path = f"patients/{record.paciente_id}/controls/camara_hiperbarica/sessions/{record.pk}/"
        result = self.read(token, path)
        self.assertEqual(result["data"]["patient_id"], record.paciente_id)
        self.assertIsNone(result["data"]["linked_control"])
        self.assertFalse(result["data"]["can_edit"])
        self.assertEqual(result["data"]["sections"], [])

    def test_selected_write_role_cannot_replace_missing_hospital_membership_or_source_clinical_role(self):
        selected = self.companies["serviciosmedicos"]
        record = self.seed()
        source_reader = RolSistema.objects.create(codigo="linked-source-reader-qa", nombre="Control consulta fuente QA",
            es_rol_clinico=True, usa_permisos_clinicos_granulares=True, usa_permisos_clinicos_v2=True,
            puede_ver_camara_hiperbarica=True)
        selected_writer = RolSistema.objects.create(codigo="linked-selected-writer-qa", nombre="Agenda satélite QA",
            es_rol_clinico=True, usa_permisos_clinicos_granulares=True, usa_permisos_clinicos_v2=True,
            puede_ver_calendario=True, puede_editar_citas=True, puede_ver_camara_hiperbarica=True, puede_escribir_camara_hiperbarica=True)
        actor = Usuario.objects.create_user(username="linked-selected-writer-qa", password=self.password, empresa=selected, rol_sistema=selected_writer)
        response = self.client.post("/api/clinica/mobile/v1/auth/login/", json.dumps({"company_slug": selected.slug,
            "username": actor.username, "password": self.password}), content_type="application/json", secure=True)
        self.assertEqual(response.status_code, 200, response.content)
        token = response.json()["token"]
        self.assertEqual(self.get_data(token, self.path(record, "camara_hiperbarica") + "form/").status_code, 403)
        actor.empresas_acceso.add(self.hospital)
        UsuarioEmpresaPermiso.objects.create(usuario=actor, empresa=self.hospital, rol_sistema=source_reader)
        self.assertEqual(self.get_data(token, self.path(record, "camara_hiperbarica") + "form/").status_code, 403)

    def test_servicios_mirror_cannot_open_other_professional_control_and_never_accepts_satellite_owned_session(self):
        selected = self.companies["serviciosmedicos"]
        token = self.login(selected).json()["token"]
        unrelated = self.seed(luis=False)
        self.assertEqual(self.get_data(token, self.path(unrelated, "camara_hiperbarica") + "form/").status_code, 404)
        own = self.seed(company=selected)
        self.assertEqual(self.get_data(token, self.path(own, "camara_hiperbarica") + "form/").status_code, 404)
