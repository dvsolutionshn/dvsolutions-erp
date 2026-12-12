"""Synthetic registration invitations; never fetch or send a public link."""

from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlsplit

from django.contrib.sessions.backends.db import SessionStore
from django.contrib.sessions.models import Session
from django.core.exceptions import PermissionDenied
from django.test import RequestFactory, SimpleTestCase, override_settings
from django.urls import NoReverseMatch, reverse
from django.utils import timezone

from clinica.models import InvitacionRegistroPaciente, Paciente, PreconsultaClinica
from clinica.tokens import hash_token_preconsulta
from clinica.views import _crear_invitacion_registro_paciente
from core.models import Empresa, EmpresaModulo, RegistroAuditoria, Usuario
from crm import test_citas_virtuales as virtual_tests

from . import auth, mutations, registration_links, test_controls as control_tests
from .errors import APIError


class NativeRegistrationCapabilityTests(SimpleTestCase):
    def test_inactive_or_unauthenticated_actor_is_denied_without_company_queries(self):
        for user in (None, SimpleNamespace(is_authenticated=False),
                     SimpleNamespace(is_authenticated=True, is_active=False),
                     SimpleNamespace(is_authenticated=True, is_active=True, retirado_control=True)):
            company = SimpleNamespace(slug="hospital_mia")
            self.assertEqual(registration_links.permissions(SimpleNamespace(user=user, empresa_erp=company)),
                             {"patient_registration_link": False})


@override_settings(CLINICA_NATIVE_WRITES_ENABLED=True,
                   ACCESS_PUBLIC_BASE_URL="https://clinic.example.test", PUBLIC_BASE_URL="https://fallback.example.test")
class NativeRegistrationLinksTests(virtual_tests._VirtualFixtures):
    actor = control_tests.NativeControlsTests.actor

    def setUp(self):
        super().setUp()
        self.serial = 0
        mocked = patch.object(auth, "authenticate_request", side_effect=self.reauthenticate)
        mocked.start()
        self.addCleanup(mocked.stop)

    @staticmethod
    def reauthenticate(request):
        request.user = Usuario.objects.get(pk=request.user.pk)
        request.empresa_erp = Empresa.objects.get(pk=request.empresa_erp.pk)
        request.clinica_native_session = SessionStore(request.clinica_native_session.session_key)
        return request

    def request(self, slug="hospital_mia", actor=None):
        request = RequestFactory().get("/api/clinica/mobile/v1/patients/registration-link/form/", secure=True,
                                       HTTP_HOST="ignored-attacker.example.test")
        request.user, request.empresa_erp = actor or self.admin, self.companies[slug]
        session = SessionStore()
        session.update({"clinica_audience": auth.AUDIENCE, "clinica_user": str(request.user.pk),
                        "clinica_company": request.empresa_erp.pk})
        session.save()
        request.clinica_native_session = session
        return request

    @staticmethod
    def payload(schema, fields=None):
        return {"fields": {} if fields is None else fields, "revision": schema["revision"],
                "submission_key": schema["submission_key"]}

    @staticmethod
    def snapshot():
        return tuple(list(model.objects.order_by("pk").values()) for model in (
            InvitacionRegistroPaciente, Paciente, PreconsultaClinica, RegistroAuditoria,
        ))

    def test_prepare_four_companies_has_no_fields_and_no_clinical_or_audit_writes(self):
        before = self.snapshot()
        for slug in self.SLUGS:
            schema = registration_links.prepare(self.request(slug))
            self.assertEqual(schema["schema_version"], 1)
            self.assertIsNone(schema["resource_id"])
            self.assertEqual(schema["sections"], [])
            self.assertEqual(schema["title"], "Enlace para paciente nuevo")
            self.assertNotIn("un solo uso", schema["help_text"].lower())
            self.assertNotIn("url", schema)
            self.assertRegex(schema["revision"], r"^[a-f0-9]{64}$")
            self.assertRegex(schema["submission_key"], r"^[a-f0-9]{32}$")
        self.assertEqual(before, self.snapshot())

    def test_four_companies_reuse_original_random_hash_ttl_and_save_without_creating_patient(self):
        before = (Paciente.objects.count(), PreconsultaClinica.objects.count())
        for slug in self.SLUGS:
            request = self.request(slug)
            schema = registration_links.prepare(request)
            with patch.object(registration_links, "_crear_invitacion_registro_paciente", wraps=_crear_invitacion_registro_paciente) as shared:
                result = registration_links.submit(request, self.payload(schema))
            shared.assert_called_once()
            invitation = InvitacionRegistroPaciente.objects.get(pk=result["id"])
            parsed = urlsplit(result["url"])
            raw = parsed.path.rstrip("/").rsplit("/", 1)[-1]
            self.assertEqual((parsed.scheme, parsed.netloc), ("https", "clinic.example.test"))
            self.assertRegex(parsed.path, r"^/formularios/clinica/nuevo/[A-Za-z0-9_-]{43}/$")
            self.assertEqual((parsed.query, parsed.fragment), ("", ""))
            self.assertTrue(result["generated"])
            self.assertTrue(result["token_available"])
            self.assertEqual(invitation.empresa_id, self.companies[slug].pk)
            self.assertEqual(invitation.creada_por_id, self.admin.pk)
            self.assertEqual(invitation.token_hash, hash_token_preconsulta(raw))
            self.assertEqual(invitation.token_preview, raw[:8])
            self.assertEqual(invitation.fecha_expiracion, timezone.now() + timezone.timedelta(days=7))
            self.assertEqual(result["expires_at"], invitation.fecha_expiracion.isoformat())
        self.assertEqual(before, (Paciente.objects.count(), PreconsultaClinica.objects.count()))

    def test_exact_receipt_replay_confirms_id_without_url_or_second_generation(self):
        for slug in self.SLUGS:
            request = self.request(slug)
            schema = registration_links.prepare(request)
            payload = self.payload(schema)
            first = registration_links.submit(request, payload)
            before = self.snapshot()
            with patch.object(registration_links, "_crear_invitacion_registro_paciente", side_effect=AssertionError("A replay must not generate another token")):
                second = registration_links.submit(request, payload)
            self.assertEqual(second, {"id": first["id"], "generated": True, "token_available": False,
                "url": None, "expires_at": first["expires_at"]})
            self.assertEqual(before, self.snapshot())

    def test_raw_token_and_url_never_enter_session_receipts_or_model_audit(self):
        request = self.request()
        result = registration_links.submit(request, self.payload(registration_links.prepare(request)))
        raw = urlsplit(result["url"]).path.rstrip("/").rsplit("/", 1)[-1]
        decoded = Session.objects.get(session_key=request.clinica_native_session.session_key).get_decoded()
        self.assertNotIn(raw, str(decoded))
        self.assertNotIn(result["url"], str(decoded))
        self.assertNotIn("expires_at", str(decoded))
        self.assertNotIn(raw, str(list(RegistroAuditoria.objects.values())))
        self.assertNotIn(result["url"], str(list(RegistroAuditoria.objects.values())))
        audit = RegistroAuditoria.objects.get(modelo="invitacionregistropaciente", objeto_id=str(result["id"]), accion="crear")
        self.assertEqual(audit.cambios["token_hash"]["nuevo"], "[PROTEGIDO]")
        self.assertEqual(audit.cambios["token_preview"]["nuevo"], "[PROTEGIDO]")
        self.assertEqual(audit.usuario_id, self.admin.pk)

    def test_granular_legacy_card_only_and_readonly_match_original_route_intersection(self):
        cases = (
            ({}, False), ({"puede_generar_enlace_paciente_nuevo": True}, True),
            ({"puede_crear_pacientes": True}, True),
            ({"puede_generar_enlace_paciente_nuevo": True, "solo_lectura_clinica": True}, False),
            ({"puede_crear_pacientes": True, "solo_tarjetas_pacientes": True}, False),
            ({"puede_generar_enlace_paciente_nuevo": True, "solo_tarjetas_pacientes": True}, True),
            ({"puede_enviar_enlace_historia_clinica": True, "puede_ver_pacientes": True}, False),
        )
        for flags, allowed in cases:
            actor = self.actor(**flags)
            for slug in self.SLUGS:
                request = self.request(slug, actor)
                self.assertEqual(registration_links.permissions(request)["patient_registration_link"], allowed)
                if allowed:
                    registration_links.prepare(request)
                else:
                    with self.assertRaises(PermissionDenied):
                        registration_links.prepare(request)
        for flags, allowed in (({"puede_pacientes": True}, True), ({}, False),
                               ({"puede_pacientes": True, "solo_lectura_clinica": True}, False)):
            self.assertEqual(registration_links.permissions(self.request(actor=self.actor(legacy=True, **flags)))["patient_registration_link"], allowed)

    def test_company_license_membership_module_and_global_write_flag_are_rechecked(self):
        user = Usuario.objects.create_user(username="registration-outsider-qa", empresa=self.companies["virtual_outside"], es_administrador_empresa=True)
        self.assertFalse(registration_links.permissions(self.request(actor=user))["patient_registration_link"])
        self.assertFalse(registration_links.permissions(self.request("virtual_outside"))["patient_registration_link"])
        with override_settings(CLINICA_NATIVE_WRITES_ENABLED=False):
            with self.assertRaises(PermissionDenied):
                registration_links.prepare(self.request())
        self.hospital.estado_licencia = "suspendida"
        self.hospital.save(update_fields=["estado_licencia"])
        self.assertFalse(registration_links.permissions(self.request())["patient_registration_link"])
        self.hospital.estado_licencia = "activa"
        self.hospital.save(update_fields=["estado_licencia"])
        EmpresaModulo.objects.filter(empresa=self.hospital, modulo__codigo="clinica_medica").update(activo=False)
        self.assertFalse(registration_links.permissions(self.request())["patient_registration_link"])

    def test_invalid_or_client_supplied_origins_fail_before_any_generation(self):
        request = self.request()
        for origin in ("http://clinic.example.test", "https://user:secret@clinic.example.test", "https://clinic.example.test/path",
                       "https://clinic.example.test/?callback=evil", "https://clinic.example.test/#token",
                       "https://clinic.example.test:99999", "https://clinic.example.test\n", "", [], "https://[invalid"):
            with self.subTest(origin=origin), override_settings(ACCESS_PUBLIC_BASE_URL=origin, PUBLIC_BASE_URL=""), \
                    patch.object(registration_links, "_crear_invitacion_registro_paciente") as shared, self.assertRaises(APIError) as caught:
                registration_links.prepare(request)
            self.assertEqual(caught.exception.code, "registration_origin_unavailable")
            shared.assert_not_called()
        with override_settings(ACCESS_PUBLIC_BASE_URL="", PUBLIC_BASE_URL="https://fallback.example.test/"):
            schema = registration_links.prepare(request)
            result = registration_links.submit(request, self.payload(schema))
        self.assertTrue(result["url"].startswith("https://fallback.example.test/"))

    def test_only_empty_fields_accepted_no_tokens_urls_company_or_patient_input(self):
        request = self.request()
        schema = registration_links.prepare(request)
        for fields in ({"url": "https://attacker.example.test"}, {"token": "fake"}, {"empresa": "2"},
                       {"patient_id": "99"}, {"generar": True}, [], "", None):
            payload = self.payload(schema, fields)
            if fields is None:
                payload["fields"] = None
            with self.subTest(fields=fields), patch.object(registration_links, "_crear_invitacion_registro_paciente") as shared, self.assertRaises(APIError):
                registration_links.submit(request, payload)
            shared.assert_not_called()
        payload = {**self.payload(schema), "url": "https://attacker.example.test"}
        with self.assertRaises(APIError):
            registration_links.submit(request, payload)
        self.assertEqual(InvitacionRegistroPaciente.objects.count(), 0)

    def test_permission_and_device_revocation_deny_pending_grants_and_saved_receipts(self):
        actor = self.actor(puede_generar_enlace_paciente_nuevo=True)
        request = self.request(actor=actor)
        payload = self.payload(registration_links.prepare(request))
        pending_payload = self.payload(registration_links.prepare(request))
        first = registration_links.submit(request, payload)
        type(actor.rol_sistema).objects.filter(pk=actor.rol_sistema_id).update(puede_generar_enlace_paciente_nuevo=False)
        for candidate in (payload, pending_payload):
            with self.assertRaises(PermissionDenied):
                registration_links.submit(request, candidate)
        self.assertEqual(InvitacionRegistroPaciente.objects.count(), 1)
        device_request = self.request()
        device_payload = self.payload(registration_links.prepare(device_request))
        with patch.object(auth, "authenticate_request", side_effect=APIError("device_authorization_required", "El equipo requiere autorización.", 403)):
            with self.assertRaises(APIError):
                registration_links.submit(device_request, device_payload)
        self.assertTrue(InvitacionRegistroPaciente.objects.filter(pk=first["id"]).exists())

    def test_receipt_cannot_be_retargeted_to_another_company_or_creator(self):
        request = self.request()
        payload = self.payload(registration_links.prepare(request))
        first = registration_links.submit(request, payload)
        request.empresa_erp = self.companies["medical_spa"]
        with self.assertRaises(APIError):
            registration_links.submit(request, payload)
        request.empresa_erp = self.hospital
        request.user = self.actor(puede_generar_enlace_paciente_nuevo=True)
        with self.assertRaises(APIError):
            registration_links.submit(request, payload)
        self.assertEqual(InvitacionRegistroPaciente.objects.count(), 1)
        self.assertEqual(InvitacionRegistroPaciente.objects.get(pk=first["id"]).creada_por_id, self.admin.pk)

    def test_link_construction_and_receipt_storage_failure_roll_back_invitation_and_audit(self):
        for target in ("route", "receipt"):
            request = self.request()
            schema = registration_links.prepare(request)
            payload = self.payload(schema)
            before = self.snapshot()
            failing = patch.object(registration_links, "reverse", side_effect=NoReverseMatch("Synthetic failure")) if target == "route" else patch.object(mutations, "_store", side_effect=RuntimeError("Synthetic failure"))
            with failing, self.assertRaises((NoReverseMatch, RuntimeError)):
                registration_links.submit(request, payload)
            self.assertEqual(before, self.snapshot())
            self.assertTrue(registration_links.submit(request, payload)["token_available"])

    def test_deleted_record_replay_never_generates_a_replacement(self):
        request = self.request()
        payload = self.payload(registration_links.prepare(request))
        first = registration_links.submit(request, payload)
        InvitacionRegistroPaciente.objects.filter(pk=first["id"]).delete()
        with patch.object(registration_links, "_crear_invitacion_registro_paciente") as shared, self.assertRaises(APIError) as caught:
            registration_links.submit(request, payload)
        self.assertEqual(caught.exception.code, "registration_link_unavailable")
        shared.assert_not_called()
        self.assertEqual(InvitacionRegistroPaciente.objects.count(), 0)

    def test_original_ajax_and_html_views_reuse_helper_without_changing_web_origin_or_behavior(self):
        for slug in self.SLUGS:
            for ajax in (True, False):
                headers = {"HTTP_X_REQUESTED_WITH": "XMLHttpRequest"} if ajax else {}
                with patch("clinica.views._crear_invitacion_registro_paciente", wraps=_crear_invitacion_registro_paciente) as shared:
                    response = self.client.post(reverse("clinica_generar_enlace_registro_paciente", args=[slug]), secure=True, **headers)
                self.assertEqual(response.status_code, 200)
                shared.assert_called_once()
                if ajax:
                    self.assertTrue(response.json()["ok"])
                    self.assertEqual(urlsplit(response.json()["enlace_publico"]).netloc, "testserver")
                    self.assertTrue(response.json()["whatsapp_url"].startswith("https://api.whatsapp.com/send?text="))
                else:
                    self.assertTemplateUsed(response, "clinica/registro_paciente_enlace.html")
                    self.assertContains(response, "Copiar")
