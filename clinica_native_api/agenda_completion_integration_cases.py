"""Opt-in approved-policy HTTP first controls; synthetic SQLite and no network."""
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
from core.models import RegistroAuditoria, RolSistema, Usuario
from crm.models import CitaCliente
from . import controls, linked_controls as api
from . import linked_control_integration_cases as fixture, control_integration_cases as control_fixture


@override_settings(CLINICA_NATIVE_API_ENABLED=True, CLINICA_NATIVE_WRITES_ENABLED=True)
class ApprovedAgendaCompletionIntegrationTests(TestCase):
    setUpTestData = classmethod(fixture.ApprovedNativeLinkedControlIntegrationTests.setUpTestData.__func__)
    activate = fixture.ApprovedNativeLinkedControlIntegrationTests.activate
    approve = fixture.ApprovedNativeLinkedControlIntegrationTests.approve
    login = fixture.ApprovedNativeLinkedControlIntegrationTests.login
    get_data = fixture.ApprovedNativeLinkedControlIntegrationTests.get_data
    headers = staticmethod(fixture.ApprovedNativeLinkedControlIntegrationTests.headers)
    sanitized = staticmethod(fixture.ApprovedNativeLinkedControlIntegrationTests.sanitized)
    read = fixture.ApprovedNativeLinkedControlIntegrationTests.read
    post = fixture.ApprovedNativeLinkedControlIntegrationTests.post
    checked_post = fixture.ApprovedNativeLinkedControlIntegrationTests.checked_post

    def setUp(self):
        for target in ("crm.views._enviar_aviso_cita_whatsapp", "crm.views._programar_whatsapp_cita",
                "crm.views.programar_notificaciones_cita", "crm.appointment_notifications.procesar_notificacion",
                "facturacion.views.subir_documento_whatsapp", "facturacion.views.enviar_documento_whatsapp"):
            guard = patch(target, side_effect=AssertionError("No messages in linked first-control QA"))
            blocked = guard.start()
            self.addCleanup(guard.stop)
            self.addCleanup(blocked.assert_not_called)

    def seed(self, kind="camara_hiperbarica", number=1, *, company=None, luis=True):
        company = company or self.hospital
        patient = Paciente.objects.get(empresa=company)
        service = ServicioClinico.objects.create(empresa=company,
            nombre="Cámara hiperbárica ficticia QA" if kind == "camara_hiperbarica" else "Terapia postquirúrgica ficticia QA")
        professional = ProfesionalSalud.objects.create(empresa=company,
            nombre="Dr. Luis Gonzales ficticio QA" if luis else "Otro profesional ficticio QA")
        return CitaCliente.objects.create(empresa=company, paciente=patient, servicio_clinico=service,
            profesional_salud=professional, titulo=service.nombre,
            fecha_hora=timezone.make_aware(datetime(2030, 1, 4, 10)),
            sesion_servicio=number, fase_servicio=1 if kind == "terapias_postquirurgicas" else None)

    @staticmethod
    def path(appointment, kind):
        return f"agenda/{appointment.pk}/controls/{kind}/"

    def logged(self, company=None, **extra):
        response = self.login(company, **extra)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()["token"]

    def readonly_token(self, selected, suffix):
        role = RolSistema.objects.create(codigo="first-control-read-" + suffix, nombre="Consulta controles QA",
            es_rol_clinico=True, usa_permisos_clinicos_granulares=True,
            usa_permisos_clinicos_v2=True, usa_permisos_acciones_v3=True,
            puede_ver_calendario=True, puede_crear_citas=True,
            puede_ver_camara_hiperbarica=True, puede_ver_postquirurgicas=True,
            solo_lectura_clinica=True)
        actor = Usuario.objects.create_user(username="first-control-read-" + suffix, password=self.password,
            empresa=self.hospital, rol_sistema=role)
        actor.empresas_acceso.add(*self.companies.values())
        response = self.client.post("/api/clinica/mobile/v1/auth/login/", json.dumps({"company_slug": selected.slug,
            "username": actor.username, "password": self.password}), content_type="application/json", secure=True)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()["token"]

    @staticmethod
    def final_fields(kind, schema):
        fields = control_fixture.ApprovedNativeControlIntegrationTests.fields(kind, finalize=True)
        readonly = {field["name"] for section in schema["data"]["sections"] for field in section["fields"] if field["read_only"]}
        return {key: value for key, value in fields.items() if key not in readonly}

    def test_four_selected_companies_actual_first_create_read_finalize_readonly_listing_and_wire(self):
        corpus = {}
        for index, (slug, company) in enumerate(self.companies.items()):
            token = self.logged(company)
            entry = {"bootstrap": self.read(token, "bootstrap/")}
            readonly = self.readonly_token(company, slug)
            entry["readonly_bootstrap"] = self.read(readonly, "bootstrap/")
            for short, kind in (("camera", "camara_hiperbarica"), ("post", "terapias_postquirurgicas")):
                appointment = self.seed(kind, index + 1)
                path = self.path(appointment, kind)
                vector = {"listing": self.read(token, f"agenda/controls/{kind}/?date=2030-01-04"),
                    "appointment_before": self.read(token, f"agenda/{appointment.pk}/"),
                    "detail_before": self.read(token, path), "create_form": self.read(token, path + "form/")}
                self.assertEqual(vector["create_form"]["data"]["scope"], {"patient_id": appointment.paciente_id,
                    "kind": kind, "appointment_id": appointment.pk, "program_id": None,
                    "session_id": None, "source_company_slug": "hospital_mia"})
                self.assertTrue(vector["detail_before"]["data"]["can_create"])
                fields = {"accion": "finalizar", "nota_enfermeria": "Borrador inicial ficticio QA"}
                vector["create_fields"] = fields
                vector["created"] = self.checked_post(token, path, vector["create_form"]["data"], fields)
                self.assertEqual(vector["created"]["data"]["outcome"], "draft_saved")
                vector["replayed"] = self.checked_post(token, path, vector["create_form"]["data"], fields)
                self.assertEqual(vector["replayed"]["data"]["id"], vector["created"]["data"]["id"])
                record = api._config(kind)["modelo_sesion"].objects.get(pk=vector["created"]["data"]["id"])
                self.assertEqual((record.empresa_id, record.paciente_id, record.cita_id),
                    (self.hospital.pk, appointment.paciente_id, appointment.pk))
                self.assertEqual(RegistroAuditoria.objects.filter(empresa=self.hospital, objeto_id=str(record.pk),
                    modelo=record._meta.model_name,
                    motivo="Primer control con cita desde aplicación clínica nativa").count(), 1)
                self.assertEqual(vector["created"]["data"]["linked_control"]["scope"]["session_id"], record.pk)
                stored = str(Session.objects.get(pk=token[4:]).get_decoded())
                self.assertNotIn(fields["nota_enfermeria"], stored)
                self.assertNotIn("field_errors", stored)
                edit_path = f"patients/{record.paciente_id}/controls/{kind}/sessions/{record.pk}/linked/"
                vector["correction_form"] = self.read(token, edit_path + "form/")
                vector["correction_fields"] = self.final_fields(kind, vector["correction_form"])
                vector["finalized"] = self.checked_post(token, edit_path, vector["correction_form"]["data"], vector["correction_fields"])
                self.assertTrue(vector["finalized"]["data"]["finalized"])
                vector["detail_locked"] = self.read(token, path)
                vector["readonly_detail"] = self.read(readonly, path)
                vector["readonly_listing"] = self.read(readonly, f"agenda/controls/{kind}/?date=2030-01-04")
                self.assertTrue(vector["readonly_detail"]["data"]["locked"])
                self.assertFalse(vector["readonly_detail"]["data"]["linked_control"]["can_edit"])
                denied = self.get_data(readonly, path + "form/")
                self.assertEqual(denied.status_code, 403, denied.content)
                vector["readonly_form_denied"] = denied.json()
                with override_settings(CLINICA_NATIVE_WRITES_ENABLED=False):
                    vector["write_disabled_read"] = self.read(token, path)
                # Also retain a genuine FIRST finalized receipt, not merely an
                # existing-edit outcome, for the strict create DTO parser.
                complete = self.seed(kind, index + 10)
                complete_path = self.path(complete, kind)
                vector["direct_finalized_form"] = self.read(token, complete_path + "form/")
                vector["direct_finalized_fields"] = self.final_fields(kind, vector["direct_finalized_form"])
                vector["direct_finalized_result"] = self.checked_post(token, complete_path,
                    vector["direct_finalized_form"]["data"], vector["direct_finalized_fields"])
                self.assertEqual(vector["direct_finalized_result"]["data"]["outcome"], "finalized")
                vector["direct_finalized_detail"] = self.read(token, complete_path)
                entry[short] = vector
            corpus[slug] = self.sanitized(entry)
        if os.environ.get("CLINICA_NATIVE_EXPORT_LINKED_CREATE_WIRE") == "1":
            text = json.dumps(corpus, ensure_ascii=False, separators=(",", ":"))
            for forbidden in ('"token"', '"password"', '"device_credential"', '"source_device_credential"'):
                self.assertNotIn(forbidden, text)
            print("NATIVE_SYNTHETIC_LINKED_CREATE_WIRE=" + base64.b64encode(gzip.compress(text.encode(), mtime=0)).decode())

    def test_fresh_source_device_revocation_blocks_first_save_read_and_list_before_saver(self):
        _, approval, credential = self.approve()
        token = self.logged(device_credential=credential)
        appointment = self.seed()
        path = self.path(appointment, "camara_hiperbarica")
        schema = self.read(token, path + "form/", credential=credential)
        approval.revocado = True
        approval.save(update_fields=["revocado"])
        with patch.object(api, "_guardar_control_cita_formularios") as save:
            self.assertEqual(self.post(token, path, schema["data"], {}, credential=credential).status_code, 403)
            self.assertEqual(self.get_data(token, path, credential=credential).status_code, 403)
            self.assertEqual(self.get_data(token, "agenda/controls/camara_hiperbarica/?date=2030-01-04", credential=credential).status_code, 403)
            save.assert_not_called()
        self.assertFalse(api._config("camara_hiperbarica")["modelo_sesion"].objects.exists())

    def test_foreign_patient_appointment_and_servicios_professional_never_gain_control(self):
        selected = self.companies["serviciosmedicos"]
        token = self.logged(selected)
        foreign = self.seed(company=selected)
        self.assertEqual(self.get_data(token, self.path(foreign, "camara_hiperbarica")).status_code, 404)
        unrelated = self.seed(luis=False)
        self.assertEqual(self.get_data(token, self.path(unrelated, "camara_hiperbarica")).status_code, 404)
        self.assertEqual(self.read(token, "agenda/controls/camara_hiperbarica/?date=2030-01-04")["meta"]["total"], 0)
        own = self.seed()
        CitaCliente.objects.filter(pk=own.pk).update(paciente=Paciente.objects.get(empresa=selected))
        self.assertEqual(self.get_data(token, self.path(own, "camara_hiperbarica") + "form/").status_code, 404)
