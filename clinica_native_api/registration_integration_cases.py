"""Opt-in real-device-policy registration QA, fabricated SQLite records only.

No public link is requested, copied or sent. Export replaces every transient
registration token and form grant with inert values before writing a fixture.
"""

import base64
from datetime import datetime, timedelta, timezone as datetime_timezone
import gzip
import json
import os
from unittest.mock import patch

from django.contrib.sessions.models import Session
from django.test import TestCase, override_settings

from clinica.models import InvitacionRegistroPaciente, Paciente, PreconsultaClinica
from clinica.tokens import hash_token_preconsulta
from core.models import RolSistema, Usuario

from . import device_integration_cases as device_cases, workflow_integration_cases as workflow_cases


@override_settings(CLINICA_NATIVE_API_ENABLED=True, CLINICA_NATIVE_WRITES_ENABLED=True,
                   ACCESS_PUBLIC_BASE_URL="https://clinic.example.test", PUBLIC_BASE_URL="https://clinic.example.test",
                   ALLOWED_HOSTS=["testserver", "clinic.example.test", "attacker.example.test"])
class ApprovedNativeRegistrationIntegrationTests(TestCase):
    NOW = datetime(2026, 12, 10, 12, tzinfo=datetime_timezone.utc)
    setUpTestData = classmethod(device_cases.ApprovedDevicePolicyIntegrationTests.setUpTestData.__func__)
    activate = device_cases.ApprovedDevicePolicyIntegrationTests.activate
    approve = device_cases.ApprovedDevicePolicyIntegrationTests.approve
    login = device_cases.ApprovedDevicePolicyIntegrationTests.login
    get_data = device_cases.ApprovedDevicePolicyIntegrationTests.get_data
    sanitized = staticmethod(workflow_cases.ApprovedNativeWorkflowIntegrationTests.sanitized)

    def setUp(self):
        frozen = patch("django.utils.timezone.now", return_value=self.NOW)
        frozen.start()
        self.addCleanup(frozen.stop)
        self.client.defaults["HTTP_HOST"] = "clinic.example.test"

    def read(self, token, path, **headers):
        response = self.get_data(token, path, **headers)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertIn("no-store", response["Cache-Control"])
        self.assertNotIn("sessionid", response.cookies)
        return response.json()

    def post(self, token, schema, fields=None, credential=None, **extra):
        return self.client.post("/api/clinica/mobile/v1/patients/registration-link/",
            json.dumps({"fields": {} if fields is None else fields, "revision": schema["revision"],
                        "submission_key": schema["submission_key"]}), content_type="application/json", secure=True,
            HTTP_AUTHORIZATION=f"Bearer {token}",
            **({"HTTP_X_CLINICA_DEVICE": credential} if credential else {}), **extra)

    def test_four_companies_generate_original_seven_day_links_and_replay_without_secret_or_duplicate(self):
        corpus = {}
        initial_counts = (Paciente.objects.count(), PreconsultaClinica.objects.count())
        for slug, company in self.companies.items():
            response = self.login(company)
            self.assertEqual(response.status_code, 200, response.content)
            token = response.json()["token"]
            vector = {"bootstrap": self.read(token, "bootstrap/"), "patients": self.read(token, "patients/")}
            self.assertTrue(vector["bootstrap"]["capabilities"]["patient_registration_link"])
            before = InvitacionRegistroPaciente.objects.count()
            schema = self.read(token, "patients/registration-link/form/")
            self.assertEqual(InvitacionRegistroPaciente.objects.count(), before)
            self.assertIsNone(schema["data"]["resource_id"])
            self.assertEqual(schema["data"]["sections"], [])
            created = self.post(token, schema["data"])
            self.assertEqual(created.status_code, 200, created.content)
            data = created.json()["data"]
            self.assertTrue(data["generated"] and data["token_available"])
            self.assertEqual(created.json()["company"]["slug"], slug)
            self.assertIn("no-store", created["Cache-Control"])
            self.assertNotIn("sessionid", created.cookies)
            self.assertRegex(data["url"], r"\Ahttps://clinic\.example\.test/formularios/clinica/nuevo/[A-Za-z0-9_-]{43}/\Z")
            raw = data["url"].rstrip("/").rsplit("/", 1)[1]
            invitation = InvitacionRegistroPaciente.objects.get(pk=data["id"])
            self.assertEqual((invitation.empresa_id, invitation.creada_por_id), (company.pk, self.user.pk))
            self.assertEqual(invitation.token_hash, hash_token_preconsulta(raw))
            self.assertEqual(invitation.fecha_expiracion, self.NOW + timedelta(days=7))
            replay = self.post(token, schema["data"])
            self.assertEqual(replay.status_code, 200, replay.content)
            self.assertEqual(replay.json()["data"], {"id": invitation.pk, "generated": True,
                "token_available": False, "url": None, "expires_at": invitation.fecha_expiracion.isoformat()})
            self.assertEqual(InvitacionRegistroPaciente.objects.count(), before + 1)
            stored = str(Session.objects.get(session_key=token[4:]).get_decoded())
            self.assertNotIn(raw, stored)
            self.assertNotIn(data["url"], stored)
            # The exported URL is deliberately unusable, even in this destroyed
            # synthetic database; it is never the just-created bearer token.
            generated = self.sanitized(created.json())
            generated["data"]["url"] = "https://clinic.example.test/formularios/clinica/nuevo/" + "A" * 43 + "/"
            vector.update({"form": schema, "generated": generated, "replay": replay.json()})
            corpus[slug] = self.sanitized(vector)
        self.assertEqual(initial_counts, (Paciente.objects.count(), PreconsultaClinica.objects.count()))
        if os.environ.get("CLINICA_NATIVE_EXPORT_REGISTRATION_WIRE") == "1":
            text = json.dumps(corpus, ensure_ascii=False, separators=(",", ":"))
            for key in ('"token"', '"password"', '"device_credential"', '"source_device_credential"'):
                self.assertNotIn(key, text)
            print("NATIVE_SYNTHETIC_REGISTRATION_WIRE=" + base64.b64encode(gzip.compress(text.encode(), mtime=0)).decode())

    def test_create_or_generate_roles_and_card_only_readonly_intersection_match_original_policy(self):
        selected = self.companies["serviciosmedicos"]
        for label, permissions, allowed in (
            ("generate", {"puede_generar_enlace_paciente_nuevo": True}, True),
            ("create", {"puede_crear_pacientes": True}, True),
            ("cards-create", {"solo_tarjetas_pacientes": True, "puede_crear_pacientes": True}, False),
            ("cards-generate", {"solo_tarjetas_pacientes": True, "puede_generar_enlace_paciente_nuevo": True}, True),
            ("readonly", {"solo_lectura_clinica": True, "puede_generar_enlace_paciente_nuevo": True}, False),
        ):
            role = RolSistema.objects.create(codigo=f"native-registration-http-{label}", nombre=f"Rol registro ficticio {label}",
                es_rol_clinico=True, usa_permisos_clinicos_granulares=True, usa_permisos_clinicos_v2=True,
                usa_permisos_acciones_v3=True, **permissions)
            actor = Usuario.objects.create_user(username=f"native-registration-http-{label}", password=self.password,
                empresa=selected, rol_sistema=role)
            login = self.client.post("/api/clinica/mobile/v1/auth/login/", json.dumps({"company_slug": selected.slug,
                "username": actor.username, "password": self.password}), content_type="application/json", secure=True)
            self.assertEqual(login.status_code, 200, login.content)
            token = login.json()["token"]
            bootstrap = self.read(token, "bootstrap/")
            self.assertEqual(bootstrap["capabilities"]["patient_registration_link"], allowed)
            # The existing readonly-module policy can independently grant
            # its reading projection. Generating a link does not add it.
            if label != "readonly":
                self.assertFalse(bootstrap["capabilities"]["patients_list"])
                self.assertEqual(self.get_data(token, "patients/").status_code, 403)
            result = self.get_data(token, "patients/registration-link/form/")
            self.assertEqual(result.status_code, 200 if allowed else 403, result.content)
            before = InvitacionRegistroPaciente.objects.count()
            if allowed:
                created = self.post(token, result.json()["data"])
                self.assertEqual(created.status_code, 200, created.content)
                self.assertEqual(InvitacionRegistroPaciente.objects.get(pk=created.json()["data"]["id"]).empresa_id, selected.pk)
                self.assertEqual(InvitacionRegistroPaciente.objects.count(), before + 1)

    def test_selected_device_revocation_denies_exact_replay_without_creating_another_link(self):
        _, approval, credential = self.approve()
        login = self.login(device_credential=credential)
        self.assertEqual(login.status_code, 200, login.content)
        token = login.json()["token"]
        schema = self.read(token, "patients/registration-link/form/", credential=credential)
        self.assertEqual(self.post(token, schema["data"], credential=credential).status_code, 200)
        before = InvitacionRegistroPaciente.objects.count()
        approval.revocado = True
        approval.save(update_fields=["revocado"])
        self.assertEqual(self.post(token, schema["data"], credential=credential).status_code, 403)
        self.assertEqual(InvitacionRegistroPaciente.objects.count(), before)

    def test_satellite_registration_stays_in_own_company_without_hospital_mirror_approval(self):
        self.activate(self.hospital)
        selected = self.companies["serviciosmedicos"]
        login = self.login(selected)
        self.assertEqual(login.status_code, 200, login.content)
        token = login.json()["token"]
        self.assertIn(self.get_data(token, "agenda/").status_code, (401, 403))
        schema = self.read(token, "patients/registration-link/form/")
        generated = self.post(token, schema["data"])
        self.assertEqual(generated.status_code, 200, generated.content)
        invitation = InvitacionRegistroPaciente.objects.get(pk=generated.json()["data"]["id"])
        self.assertEqual(invitation.empresa_id, selected.pk)
        self.assertFalse(InvitacionRegistroPaciente.objects.filter(empresa=self.hospital).exists())

    def test_client_cannot_supply_origin_or_patient_or_retarget_receipt_to_another_company(self):
        token = self.login().json()["token"]
        schema = self.read(token, "patients/registration-link/form/")
        for fields in ({"url": "https://attacker.example.test"}, {"patient_id": 1}, {"company_slug": "medical_spa"}):
            self.assertEqual(self.post(token, schema["data"], fields).status_code, 400)
        self.assertFalse(InvitacionRegistroPaciente.objects.exists())
        # An untrusted request host cannot replace the configured public origin.
        response = self.post(token, schema["data"], HTTP_HOST="attacker.example.test")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertTrue(response.json()["data"]["url"].startswith("https://clinic.example.test/"))
        other = self.login(self.companies["medical_spa"]).json()["token"]
        self.assertEqual(self.post(other, schema["data"]).status_code, 409)
        self.assertEqual(InvitacionRegistroPaciente.objects.count(), 1)
