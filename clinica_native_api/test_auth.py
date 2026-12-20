"""Synthetic native authentication tests. No real accounts or transports."""

from datetime import timedelta
import json
from unittest.mock import patch

from django.contrib.auth import BACKEND_SESSION_KEY, HASH_SESSION_KEY, SESSION_KEY
from django.contrib.auth import get_user as django_get_user
from django.contrib.sessions.models import Session
from django.core.cache import cache
from django.http import JsonResponse
from django.test import RequestFactory, TestCase, override_settings
from django.urls import path
from django.utils import timezone

from core.models import Empresa, Usuario
from . import auth, device_policy


urlpatterns = [path("native-session-probe/", lambda request: JsonResponse({"authenticated": request.user.is_authenticated}))]


@override_settings(SESSION_ENGINE="django.contrib.sessions.backends.db")
class NativeAuthTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.companies = {}
        for index, slug in enumerate(sorted(auth.COMPANY_SLUGS), 1):
            cls.companies[slug] = Empresa.objects.create(
                slug=slug, nombre=f"Clínica sintética {index}", rtn=f"NATIVE-AUTH-{index}",
                tipo_solucion="clinica", estado_licencia="activa",
                fecha_vencimiento_plan=timezone.localdate() + timedelta(days=60),
            )
        cls.hospital = cls.companies["hospital_mia"]
        cls.user = Usuario.objects.create_user(
            username="native-synthetic-user", password="SyntheticSecret!123", empresa=cls.hospital,
        )
        cls.user.empresas_acceso.add(*cls.companies.values())

    def setUp(self):
        cache.clear()
        self.factory = RequestFactory()
        self.enforce = patch.object(device_policy, "enforce", return_value=True).start()
        self.mark = patch.object(device_policy, "mark_authenticated", side_effect=lambda context, company: context.session.update({f"proof_{company.pk}": 1})).start()
        patch.object(device_policy, "source_membership", return_value=True).start()
        patch.object(device_policy, "policy_active", return_value=False).start()
        self.addCleanup(patch.stopall)

    def request(self, token=None, **headers):
        request = self.factory.post("/api/clinica/mobile/v1/login/", secure=True, REMOTE_ADDR="192.0.2.25", **headers)
        request.session = {"untouched_web_session": "synthetic"}
        if token:
            request.META["HTTP_AUTHORIZATION"] = f"Bearer {token}"
        return request

    def login(self, slug="hospital_mia", **changes):
        payload = {"company_slug": slug, "username": self.user.username, "password": "SyntheticSecret!123"}
        payload.update(changes)
        return auth.login_session(self.request(), payload)

    def assert_error(self, code, function, *args):
        with self.assertRaises(auth.APIError) as caught:
            function(*args)
        self.assertEqual(caught.exception.code, code)
        return caught.exception

    def test_four_company_logins_bound_sessions_without_browser_mutation_or_secrets(self):
        for slug in auth.COMPANY_SLUGS:
            with self.subTest(slug=slug):
                request = self.request()
                response = auth.login_session(request, {"company_slug": slug, "username": self.user.username, "password": "SyntheticSecret!123", "device_credential": "x" * 43})
                self.assertRegex(response["token"], r"^cln_[a-z0-9]{32}$")
                stored = Session.objects.get(session_key=response["token"][4:])
                data = stored.get_decoded()
                self.assertEqual(data["clinica_audience"], auth.AUDIENCE)
                self.assertEqual(data["clinica_company"], self.companies[slug].pk)
                self.assertEqual(data["clinica_user"], str(self.user.pk))
                for django_key in (SESSION_KEY, BACKEND_SESSION_KEY, HASH_SESSION_KEY):
                    self.assertNotIn(django_key, data)
                browser_request = self.request()
                browser_request.session = auth.SessionStore(response["token"][4:])
                self.assertFalse(django_get_user(browser_request).is_authenticated)
                self.assertNotIn("SyntheticSecret!123", repr(data))
                self.assertNotIn("x" * 43, repr(data))
                self.assertLessEqual(stored.expire_date, timezone.now() + timedelta(hours=8))
                self.assertEqual(request.session, {"untouched_web_session": "synthetic"})
                self.assertEqual(len(response["companies"]), 4)
                self.assertNotIn("device_credential", response)

    def test_protected_request_authenticates_current_user_and_leaves_web_session(self):
        token = self.login()["token"]
        request = self.request(token, HTTP_X_CLINICA_DEVICE="a" * 43)
        context = auth.authenticate_request(request)
        self.assertEqual(context.user.pk, self.user.pk)
        self.assertEqual(request.company, self.hospital)
        self.assertIsNot(request.session, context.session)
        self.assertEqual(request.session, {"untouched_web_session": "synthetic"})
        self.assertTrue(request.clinica_native_check_source(self.hospital))
        self.assertEqual(self.enforce.call_args.args[2], "a" * 43)

    def test_password_inactive_retirement_membership_and_license_rechecked(self):
        token = self.login()["token"]
        self.user.set_password("ChangedSyntheticSecret!123")
        self.user.save(update_fields=["password"])
        self.assert_error("authentication_required", auth.authenticate_request, self.request(token))
        self.user.set_password("SyntheticSecret!123")
        self.user.save(update_fields=["password"])
        for field, value in (("is_active", False), ("retirado_control", True)):
            token = self.login()["token"]
            Usuario.objects.filter(pk=self.user.pk).update(**{field: value})
            self.assert_error("authentication_required", auth.authenticate_request, self.request(token))
            Usuario.objects.filter(pk=self.user.pk).update(**{field: not value})
        token = self.login("medical_spa")["token"]
        self.user.empresas_acceso.remove(self.companies["medical_spa"])
        self.assert_error("company_access_denied", auth.authenticate_request, self.request(token))
        token = self.login()["token"]
        Empresa.objects.filter(pk=self.hospital.pk).update(estado_licencia="suspendida")
        self.assert_error("company_license_required", auth.authenticate_request, self.request(token))

    def test_invalid_audience_token_expiry_and_company_tampering(self):
        for malformed in (None, "", "cln_bad", "onx_" + "x" * 32, "cln_" + "A" * 32):
            self.assert_error("authentication_required", auth.authenticate_request, self.request(malformed))
        for key, value in (("clinica_audience", "web"), ("clinica_expires_at", (timezone.now() - timedelta(seconds=1)).isoformat()), ("clinica_company", 999999)):
            token = self.login()["token"]
            session = auth.SessionStore(token[4:])
            session[key] = value
            session.save()
            error = self.assert_error("company_access_denied" if key == "clinica_company" else "authentication_required", auth.authenticate_request, self.request(token))
            self.assertIn(error.status, (401, 403))

    def test_cookie_browser_headers_and_insecure_transport_rejected_on_login_and_reads(self):
        for header in ("HTTP_COOKIE", "HTTP_ORIGIN", "HTTP_REFERER", "HTTP_SEC_FETCH_SITE", "HTTP_SEC_FETCH_MODE", "HTTP_SEC_FETCH_DEST", "HTTP_SEC_FETCH_USER"):
            with self.subTest(header=header):
                request = self.request(**{header: "synthetic"})
                self.assert_error("native_client_required", auth.validate_transport, request)
        request = self.factory.post("/api/clinica/mobile/v1/login/")
        with override_settings(DEBUG=True, CLINICA_NATIVE_ALLOW_INSECURE_TEST_TRANSPORT=False):
            self.assert_error("https_required", auth.validate_transport, request)
        with override_settings(DEBUG=False, CLINICA_NATIVE_ALLOW_INSECURE_TEST_TRANSPORT=True):
            self.assert_error("https_required", auth.validate_transport, request)
        with override_settings(DEBUG=True, CLINICA_NATIVE_ALLOW_INSECURE_TEST_TRANSPORT=True):
            auth.validate_transport(request)
        with override_settings(SESSION_ENGINE="django.contrib.sessions.backends.signed_cookies"):
            self.assert_error("native_session_unavailable", auth.validate_transport, self.request())

    def test_wrong_credentials_throttle_is_separate_and_uses_socket_not_forwarded_ip(self):
        from core.views import _login_throttle_key
        request = self.request(HTTP_X_FORWARDED_FOR="198.51.100.12")
        for _ in range(2):
            self.assert_error("invalid_credentials", auth.login_session, request, {"company_slug": "hospital_mia", "username": self.user.username, "password": "wrong"})
        native_scope = auth._login_scope(self.hospital, self.user.username)
        self.assertNotIn(self.user.username, native_scope)
        self.assertEqual(native_scope, auth._login_scope(self.hospital, self.user.username.upper()))
        native_key = f"login-throttle:{native_scope}:192.0.2.25"
        self.assertEqual(cache.get(native_key)["count"], 2)
        self.assertIsNone(cache.get(f"login-throttle:{native_scope}:198.51.100.12"))
        web_key = _login_throttle_key("empresa:hospital_mia", request)
        cache.set(web_key, {"count": 3})
        self.login()
        self.assertIsNone(cache.get(native_key))
        self.assertEqual(cache.get(web_key)["count"], 3)

    def test_policy_unavailable_or_denied_does_not_create_session_or_modify_user(self):
        count = Session.objects.count()
        last_login = Usuario.objects.get(pk=self.user.pk).last_login
        for error in (device_policy.DevicePolicyUnavailable(), device_policy.DevicePolicyDenied("device_authorization_required", "Autorización necesaria.")):
            self.enforce.side_effect = error
            caught = self.assert_error(error.code, self.login)
            self.assertEqual(caught.status, error.status)
            self.assertEqual(Session.objects.count(), count)
            self.assertEqual(Usuario.objects.get(pk=self.user.pk).last_login, last_login)

    def test_device_code_is_explicit_selected_only_and_raw_credential_never_stored(self):
        with patch.object(device_policy, "enroll_selected", return_value="e" * 43) as enroll:
            result = self.login(device_code="SYNTHETIC-CODE", device_name="Teléfono sintético")
            self.assertEqual(result["device_credential"], "e" * 43)
            self.assertEqual(enroll.call_count, 1)
            stored = Session.objects.get(session_key=result["token"][4:]).get_decoded()
            self.assertNotIn("SYNTHETIC-CODE", repr(stored))
            self.assertNotIn("e" * 43, repr(stored))
            self.assertNotIn("source_device_credential", result)

    def test_source_snapshot_uses_same_credentials_once_and_request_headers_remain_separate(self):
        with patch.object(device_policy, "policy_active", return_value=True):
            result = self.login("serviciosmedicos")
        token = result["token"]
        request = self.request(token, HTTP_X_CLINICA_DEVICE="s" * 43, HTTP_X_CLINICA_SOURCE_DEVICE="h" * 43)
        before = Session.objects.get(session_key=token[4:]).get_decoded()
        context = auth.authenticate_request(request)
        self.mark.reset_mock()
        self.assertIs(context.clinica_native_check_source(self.hospital), True)
        self.assertEqual(self.enforce.call_args.args[2], "h" * 43)
        self.assertEqual(self.mark.call_count, 0)
        after = Session.objects.get(session_key=token[4:]).get_decoded()
        self.assertEqual(before, after)
        self.enforce.side_effect = device_policy.DevicePolicyDenied("device_authorization_required", "Bloqueado.")
        self.assert_error("source_device_authorization_required", context.clinica_native_check_source, self.hospital)

    def test_missing_source_snapshot_blocks_source_without_blocking_selected_login(self):
        with patch.object(device_policy, "source_membership", return_value=False), patch.object(device_policy, "policy_active", return_value=True):
            token = self.login("serviciosmedicos")["token"]
            context = auth.authenticate_request(self.request(token))
            self.assert_error("source_authentication_required", context.clinica_native_check_source, self.hospital)

    def test_inactive_source_policy_preserves_existing_mirror_without_owner_membership(self):
        self.user.empresas_acceso.remove(self.hospital)
        self.user.empresa = self.companies["serviciosmedicos"]
        self.user.save(update_fields=["empresa"])
        with patch.object(device_policy, "source_membership", return_value=False) as membership:
            token = self.login("serviciosmedicos")["token"]
            context = auth.authenticate_request(self.request(token))
            self.assertIs(context.clinica_native_check_source(self.hospital), True)
            membership.assert_not_called()

    def test_logout_deletes_only_native_session(self):
        token = self.login()["token"]
        unrelated = auth.SessionStore()
        unrelated["web"] = "preserved"
        unrelated.save()
        request = self.request(token)
        auth.logout_session(request)
        self.assertFalse(Session.objects.filter(session_key=token[4:]).exists())
        self.assertTrue(Session.objects.filter(session_key=unrelated.session_key).exists())
        self.assertEqual(request.session, {"untouched_web_session": "synthetic"})

    @override_settings(ROOT_URLCONF=__name__)
    def test_native_bearer_key_cannot_be_used_as_a_django_web_cookie(self):
        token = self.login()["token"]
        self.client.cookies["sessionid"] = token[4:]
        response = self.client.get("/native-session-probe/", secure=True)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["authenticated"])

    def test_logout_revokes_own_token_even_after_device_and_password_revocation(self):
        token = self.login()["token"]
        self.enforce.reset_mock()
        self.enforce.side_effect = device_policy.DevicePolicyDenied("device_authorization_required", "Revocado.")
        self.user.set_password("ChangedSyntheticSecret!123")
        self.user.save(update_fields=["password"])
        auth.logout_session(self.request(token))
        self.enforce.assert_not_called()
        self.assertFalse(Session.objects.filter(session_key=token[4:]).exists())

    def test_logout_cannot_delete_a_browser_session_without_native_audience(self):
        browser = auth.SessionStore()
        browser[SESSION_KEY] = str(self.user.pk)
        browser[BACKEND_SESSION_KEY] = "core.auth_backends.EmailOrUsernameBackend"
        browser.save()
        self.assert_error("authentication_required", auth.logout_session, self.request(f"cln_{browser.session_key}"))
        self.assertTrue(Session.objects.filter(session_key=browser.session_key).exists())

    @override_settings(LOGIN_THROTTLE_LIMIT=5, LOGIN_THROTTLE_WINDOW_SECONDS=900)
    def test_empty_socket_address_does_not_turn_one_users_throttle_into_company_lockout(self):
        another = Usuario.objects.create_user(username="native-synthetic-another", password="SyntheticOther!123", empresa=self.hospital)
        request = self.request()
        request.META["REMOTE_ADDR"] = ""
        payload = {"company_slug": "hospital_mia", "username": self.user.username, "password": "wrong"}
        for attempt in range(5):
            request.META["HTTP_X_FORWARDED_FOR"] = f"198.51.100.{attempt + 1}"
            self.assert_error("invalid_credentials", auth.login_session, request, payload)
        payload["username"] = self.user.username.upper()
        payload["password"] = "SyntheticSecret!123"
        request.META["HTTP_X_FORWARDED_FOR"] = "203.0.113.200"
        self.assert_error("login_throttled", auth.login_session, request, payload)
        payload.update(username=another.username, password="SyntheticOther!123")
        self.assertRegex(auth.login_session(request, payload)["token"], r"^cln_[a-z0-9]{32}$")

    @override_settings(CLINICA_NATIVE_API_ENABLED=True, CLINICA_NATIVE_WRITES_ENABLED=True)
    def test_source_denial_blocks_agenda_before_data_read_but_keeps_own_session_and_patients(self):
        from clinica.models import Paciente
        from core.models import EmpresaModulo, Modulo
        from . import queries, views

        selected = self.companies["serviciosmedicos"]
        self.user.es_administrador_empresa = True
        self.user.save(update_fields=["es_administrador_empresa"])
        for code in ("clinica_medica", "agenda_citas"):
            module, _ = Modulo.objects.get_or_create(codigo=code, defaults={"nombre": "Clínica sintética"})
            EmpresaModulo.objects.get_or_create(empresa=selected, modulo=module, defaults={"activo": True})
        patient = Paciente.objects.create(empresa=selected, nombre="Paciente sintético propio", expediente_codigo="NATIVE-OWN-PATIENT")
        with patch.object(device_policy, "policy_active", return_value=True):
            token = self.login("serviciosmedicos")["token"]

            def gate(context, company, credential=None):
                if company.pk == self.hospital.pk:
                    raise device_policy.DevicePolicyDenied("device_authorization_required", "El origen necesita autorización.")
                return True

            self.enforce.side_effect = gate
            def read(path):
                request = self.factory.get(path, secure=True, HTTP_AUTHORIZATION=f"Bearer {token}")
                request.session = {"untouched_web_session": "synthetic"}
                return request

            with patch.object(queries, "_appointments", side_effect=AssertionError("Must not query denied source")) as source_query:
                response = views.agenda(read("/api/clinica/mobile/v1/agenda/"))
            self.assertEqual(response.status_code, 403)
            self.assertEqual(json.loads(response.content)["code"], "source_device_authorization_required")
            source_query.assert_not_called()
            self.assertTrue(Session.objects.filter(session_key=token[4:]).exists())
            self.assertEqual(views.bootstrap(read("/api/clinica/mobile/v1/bootstrap/")).status_code, 200)
            own_response = views.patients(read("/api/clinica/mobile/v1/patients/"))
            self.assertEqual(own_response.status_code, 200)
            self.assertEqual([item["id"] for item in json.loads(own_response.content)["data"]["items"]], [patient.pk])
            child = views.appointment_auxiliary_form(read("/api/clinica/mobile/v1/agenda/auxiliaries/patient/form/"), "patient")
            self.assertEqual(child.status_code, 403)
            self.assertEqual(json.loads(child.content)["code"], "source_device_authorization_required")
            write = self.factory.post("/api/clinica/mobile/v1/agenda/auxiliaries/patient/", json.dumps({
                "fields": {}, "revision": "a" * 64, "submission_key": "f" * 32}),
                content_type="application/json", secure=True, HTTP_AUTHORIZATION=f"Bearer {token}")
            write.session = {"untouched_web_session": "synthetic"}
            saved = views.appointment_auxiliary_save(write, "patient")
            self.assertEqual(saved.status_code, 403)
            self.assertEqual(json.loads(saved.content)["code"], "source_device_authorization_required")
            self.assertTrue(Session.objects.filter(session_key=token[4:]).exists())

    def test_only_other_source_errors_are_prefixed_and_dependency_failure_stays_global(self):
        with patch.object(device_policy, "policy_active", return_value=True):
            token = self.login("serviciosmedicos")["token"]
            context = auth.authenticate_request(self.request(token))
            for original, alias, status in (
                ("device_authorization_required", "source_device_authorization_required", 403),
                ("password_change_required", "source_password_change_required", 403),
                ("company_access_denied", "source_access_denied", 403),
                ("authentication_required", "source_authentication_required", 401),
            ):
                self.enforce.side_effect = device_policy.DevicePolicyDenied(original, "Denegado.", status)
                self.assertEqual(self.assert_error(alias, context.clinica_native_check_source, self.hospital).status, status)
                self.assertEqual(self.assert_error(original, context.clinica_native_check_source, self.companies["serviciosmedicos"]).status, status)
            self.enforce.side_effect = device_policy.DevicePolicyUnavailable()
            self.assertEqual(self.assert_error("device_policy_unavailable", context.clinica_native_check_source, self.hospital).status, 503)
