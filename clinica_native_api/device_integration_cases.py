"""Explicit integration suite for a QA overlay with the approved device policy.

Not auto-discovered: the public Git baseline has no device-policy models. Run
this module only in an isolated synthetic database after installing the reviewed
source/schema. Never run it against the deployment database or real accounts.
"""
import json
import os
from datetime import timedelta
from unittest.mock import patch

from django.contrib.sessions.backends.db import SessionStore
from django.contrib.sessions.models import Session
from django.test import TestCase, override_settings
from django.utils import timezone

from core import device_access
from core.models import (
    CodigoAutorizacionEquipo, Empresa, EmpresaModulo, EquipoAutorizado,
    EstadoSeguridadAcceso, Modulo, PoliticaAccesoEquipo, RolSistema, Usuario,
)
from clinica.models import Paciente
from crm.models import CitaCliente
from . import device_policy


@override_settings(CLINICA_NATIVE_API_ENABLED=True)
class ApprovedDevicePolicyIntegrationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.companies = {}
        for index, slug in enumerate(("hospital_mia", "medical_spa", "luque_aestetic", "serviciosmedicos")):
            company = Empresa.objects.create(slug=slug, nombre=slug, rtn=f"QA-NATIVE-DEVICE-{index}", tipo_solucion="clinica")
            cls.companies[slug] = company
            for code in ("clinica_medica", "agenda_citas"):
                module, _ = Modulo.objects.get_or_create(codigo=code, defaults={"nombre": code})
                EmpresaModulo.objects.create(empresa=company, modulo=module, activo=True)
            Paciente.objects.create(empresa=company, nombre="Paciente sintético", expediente_codigo=f"D-{index}")
        cls.hospital = cls.companies["hospital_mia"]
        cls.password = "Sintética ! 12345"
        cls.user = Usuario.objects.create_user(username="native-device-example", password=cls.password,
                                               empresa=cls.hospital, es_administrador_empresa=True)
        cls.user.empresas_acceso.add(*cls.companies.values())
        cls.manager_role = RolSistema.objects.create(
            nombre="Autorizador de prueba", codigo="native-device-example-manager",
            puede_ver_seguridad_acceso=True, puede_autorizar_equipos=True,
        )
        cls.manager = Usuario.objects.create_user(username="native-device-example-manager", password=cls.password,
                                                  empresa=cls.hospital, rol_sistema=cls.manager_role)
        cls.manager.empresas_acceso.add(*cls.companies.values())
        for slug in device_access.TARGET_COMPANIES:
            PoliticaAccesoEquipo.objects.create(empresa=cls.companies[slug], activa=False)

    def activate(self, company=None):
        company = company or self.hospital
        PoliticaAccesoEquipo.objects.filter(empresa=company).update(activa=True)
        return EstadoSeguridadAcceso.objects.create(empresa=company, usuario=self.user, requiere_equipo=True)

    def approve(self, company=None, credential="N" * 43):
        company = company or self.hospital
        state = self.activate(company)
        grant = EquipoAutorizado.objects.create(
            empresa=company, usuario=self.user, autorizado_por=self.manager,
            nombre="Equipo sintético", credencial_hash=device_access._credential_hash(credential),
            version_seguridad=state.version, fecha_expiracion=timezone.now() + timedelta(days=1),
        )
        return state, grant, credential

    def login(self, company=None, **extra):
        payload = {"company_slug": (company or self.hospital).slug,
                   "username": self.user.username, "password": self.password, **extra}
        return self.client.post("/api/clinica/mobile/v1/auth/login/", json.dumps(payload),
                                content_type="application/json", secure=True)

    def get_data(self, token, path="patients/", credential=None, source=None):
        headers = {"HTTP_AUTHORIZATION": f"Bearer {token}"}
        if credential:
            headers["HTTP_X_CLINICA_DEVICE"] = credential
        if source:
            headers["HTTP_X_CLINICA_SOURCE_DEVICE"] = source
        return self.client.get(f"/api/clinica/mobile/v1/{path}", secure=True, **headers)

    def test_real_source_contract_matches_reviewed_hashes(self):
        self.assertEqual(device_policy._load_policy().access.browser_cookie_name(), device_access.browser_cookie_name())

    def test_four_clinics_login_and_read_without_browser_cookies_or_patient_writes(self):
        before = Paciente.objects.count()
        for company in self.companies.values():
            response = self.login(company)
            self.assertEqual(response.status_code, 200, response.content)
            token = response.json()["token"]
            records = self.get_data(token)
            self.assertEqual(records.status_code, 200, records.content)
            self.assertEqual(records.json()["company"]["slug"], company.slug)
            self.assertEqual(records.json()["meta"]["total"], 1)
            self.assertNotIn("sessionid", self.client.cookies)
            stored = SessionStore(session_key=token[4:])
            self.assertFalse(any(key.startswith("_auth_user") for key in stored.keys()))
        self.assertEqual(Paciente.objects.count(), before)

    def test_active_policy_denies_unknown_device_before_creating_session(self):
        self.activate()
        self.assertEqual(self.login().status_code, 403)
        self.assertFalse(Session.objects.exists())

    def test_explicit_preissued_code_enrolls_only_selected_device(self):
        self.activate()
        code, approval = device_access.issue_code(self.hospital, self.user, "Equipo app sintético", self.manager)
        response = self.login(device_code=code, device_name="Equipo app sintético")
        self.assertEqual(response.status_code, 200, response.content)
        result = response.json()
        self.assertEqual(len(result["device_credential"]), 43)
        approval.refresh_from_db()
        self.assertIsNotNone(approval.fecha_uso)
        self.assertEqual(self.get_data(result["token"], credential=result["device_credential"]).status_code, 200)
        self.assertNotIn(result["device_credential"], json.dumps(dict(SessionStore(session_key=result["token"][4:]))))

    def test_password_pending_does_not_consume_code_or_create_grant(self):
        state = self.activate()
        code, approval = device_access.issue_code(self.hospital, self.user, "Equipo app sintético", self.manager)
        state.cambio_clave_pendiente = True
        state.save(update_fields=["cambio_clave_pendiente"])
        response = self.login(device_code=code)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["code"], "password_change_required")
        approval.refresh_from_db()
        self.assertIsNone(approval.fecha_uso)
        self.assertFalse(EquipoAutorizado.objects.exists())

    def test_revocation_precedes_any_patient_query(self):
        _, grant, credential = self.approve()
        token = self.login(device_credential=credential).json()["token"]
        grant.revocado = True
        grant.save(update_fields=["revocado"])
        with patch("clinica_native_api.queries.patient_list") as query:
            self.assertEqual(self.get_data(token, credential=credential).status_code, 403)
            query.assert_not_called()

    def test_expiration_precedes_any_patient_query(self):
        _, grant, credential = self.approve()
        token = self.login(device_credential=credential).json()["token"]
        grant.fecha_expiracion = timezone.now() - timedelta(seconds=1)
        grant.save(update_fields=["fecha_expiracion"])
        with patch("clinica_native_api.queries.patient_list") as query:
            self.assertEqual(self.get_data(token, credential=credential).status_code, 403)
            query.assert_not_called()

    def test_security_version_is_not_refreshed_by_get(self):
        state, _, credential = self.approve()
        token = self.login(device_credential=credential).json()["token"]
        stored_before = dict(SessionStore(session_key=token[4:]))
        state.version += 1
        state.save(update_fields=["version"])
        self.assertEqual(self.get_data(token, credential=credential).status_code, 401)
        self.assertEqual(dict(SessionStore(session_key=token[4:])), stored_before)

    def test_external_password_change_revokes_native_session(self):
        _, _, credential = self.approve()
        token = self.login(device_credential=credential).json()["token"]
        self.user.set_password("Otra contraseña sintética !")
        self.user.save(update_fields=["password"])
        self.assertEqual(self.get_data(token, credential=credential).status_code, 401)
        self.assertFalse(Session.objects.filter(session_key=token[4:]).exists())

    def test_same_device_secret_does_not_approve_another_company(self):
        _, _, credential = self.approve()
        spa = self.companies["medical_spa"]
        self.activate(spa)
        self.assertEqual(self.login(spa, device_credential=credential).status_code, 403)

    def test_active_shared_agenda_requires_owner_approval_separately(self):
        _, _, credential = self.approve()
        selected = self.companies["serviciosmedicos"]
        patient = Paciente.objects.filter(empresa=self.hospital).get()
        CitaCliente.objects.create(empresa=self.hospital, paciente=patient, titulo="Consulta sintética",
                                  responsable="Dr Luis Gonzales", fecha_hora=timezone.now(), virtual=True)
        token = self.login(selected).json()["token"]
        self.assertEqual(self.get_data(token, "agenda/").status_code, 403)
        response = self.get_data(token, "agenda/", source=credential)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["meta"]["total"], 1)

    def test_inactive_owner_policy_keeps_existing_mirror_for_selected_company(self):
        selected = self.companies["serviciosmedicos"]
        self.user.empresa = selected
        self.user.save(update_fields=["empresa"])
        self.user.empresas_acceso.remove(self.hospital)
        token = self.login(selected).json()["token"]
        self.assertEqual(self.get_data(token, "agenda/").status_code, 200)

    def test_logout_revokes_its_native_session_even_after_device_revocation(self):
        _, grant, credential = self.approve()
        token = self.login(device_credential=credential).json()["token"]
        grant.revocado = True
        grant.save(update_fields=["revocado"])
        response = self.client.post("/api/clinica/mobile/v1/auth/logout/", secure=True,
                                    HTTP_AUTHORIZATION=f"Bearer {token}")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertFalse(Session.objects.filter(session_key=token[4:]).exists())

    def test_wire_contract_from_real_views_for_each_clinic(self):
        """Export only synthetic, sanitized response shapes for Dart tests."""
        patient = Paciente.objects.filter(empresa=self.hospital).get()
        CitaCliente.objects.create(empresa=self.hospital, paciente=patient,
                                  titulo="Consulta sintética", responsable="Dr Luis Gonzales",
                                  fecha_hora=timezone.now(), virtual=True, pagada=True)
        corpus = {}
        for slug, company in self.companies.items():
            login = self.login(company)
            self.assertEqual(login.status_code, 200, login.content)
            token = login.json()["token"]
            responses = {"login": login.json()}
            for name, path in [("bootstrap", "bootstrap/"), ("patients", "patients/"), ("agenda", "agenda/")]:
                response = self.get_data(token, path)
                self.assertEqual(response.status_code, 200, response.content)
                responses[name] = response.json()
            patient_id = responses["patients"]["data"]["items"][0]["id"]
            patient_detail = self.get_data(token, f"patients/{patient_id}/")
            self.assertEqual(patient_detail.status_code, 200, patient_detail.content)
            responses["patient_detail"] = patient_detail.json()
            appointment_id = responses["agenda"]["data"]["items"][0]["id"]
            appointment_detail = self.get_data(token, f"agenda/{appointment_id}/")
            self.assertEqual(appointment_detail.status_code, 200, appointment_detail.content)
            responses["appointment_detail"] = appointment_detail.json()
            # No usable authorization/session key is ever exported to disk.
            responses["login"]["token"] = "cln_" + "a" * 32
            corpus[slug] = responses
        if os.environ.get("CLINICA_NATIVE_EXPORT_WIRE") == "1":
            print("NATIVE_SYNTHETIC_WIRE=" + json.dumps(corpus, ensure_ascii=True))
