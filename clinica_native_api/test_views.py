"""Transport boundary checks without real accounts, HTTP services or clinical data."""
import json
from datetime import date
from types import SimpleNamespace
from unittest.mock import patch

from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.test import RequestFactory, SimpleTestCase, override_settings
from django.utils.functional import SimpleLazyObject

from . import views


@override_settings(CLINICA_NATIVE_API_ENABLED=True, DEBUG=True)
class BoundaryTests(SimpleTestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.company = SimpleNamespace(slug="hospital_mia", nombre="Hospital Mía", activa=True, licencia_operativa=True)
        self.user = SimpleNamespace(pk=11, username="synthetic", is_superuser=False,
                                    get_full_name=lambda: "Cuenta de prueba",
                                    empresas_operativas=lambda: SimpleNamespace(filter=lambda **filters: [self.company]))
        self.authentication = patch.object(views.auth, "authenticate_request", side_effect=self.authorize).start()
        self.addCleanup(patch.stopall)

    def authorize(self, request):
        request.user = self.user
        request.empresa_erp = self.company

    def get(self, path="/api/clinica/mobile/v1/patients/", **kwargs):
        return self.factory.get(path, HTTP_AUTHORIZATION="Bearer cln_synthetic", **kwargs)

    def assert_error(self, response, status, code):
        self.assertEqual(response.status_code, status)
        self.assertEqual(json.loads(response.content)["code"], code)
        self.assertIn("no-store", response["Cache-Control"])
        self.assertNotIn("sessionid", response.cookies)
        self.assertNotIn("Access-Control-Allow-Origin", response)

    @override_settings(CLINICA_NATIVE_API_ENABLED=False)
    def test_default_off_precedes_authentication_on_all_routes(self):
        for view, method, args in [
            (views.login, "post", ()), (views.logout, "post", ()),
            (views.bootstrap, "get", ()), (views.patients, "get", ()),
            (views.patient, "get", (1,)), (views.agenda, "get", ()),
            (views.appointment, "get", (1,)),
        ]:
            with self.subTest(view=view.__name__):
                self.assert_error(view(getattr(self.factory, method)("/api/clinica/mobile/v1/"), *args), 503, "native_api_disabled")
        self.authentication.assert_not_called()

    @override_settings(CLINICA_NATIVE_API_ENABLED=False)
    def test_disabled_registration_does_not_require_optional_runtime_imports(self):
        def unavailable():
            raise AssertionError("Disabled API must not load domain dependencies")
        with patch.object(views, "auth", SimpleLazyObject(unavailable)), patch.object(views, "queries", SimpleLazyObject(unavailable)):
            self.assert_error(views.bootstrap(self.get()), 503, "native_api_disabled")

    def test_cookie_and_browser_requests_are_rejected_before_auth(self):
        for key, value in [("HTTP_COOKIE", "sessionid=synthetic"), ("HTTP_ORIGIN", "https://example.test"),
                           ("HTTP_REFERER", "https://example.test/page"), ("HTTP_SEC_FETCH_SITE", "same-origin"),
                           ("HTTP_SEC_FETCH_MODE", "cors")]:
            with self.subTest(header=key):
                self.assert_error(views.bootstrap(self.get(**{key: value})), 403, "browser_transport_not_allowed")
                request = self.factory.post("/api/clinica/mobile/v1/auth/login/", "{}", content_type="application/json", **{key: value})
                self.assert_error(views.login(request), 403, "browser_transport_not_allowed")
        self.authentication.assert_not_called()

    @override_settings(DEBUG=False)
    def test_plain_http_is_never_allowed_outside_debug(self):
        self.assert_error(views.bootstrap(self.get()), 403, "https_required")
        self.authentication.assert_not_called()

    def test_only_listed_methods_and_bounded_authorization_headers(self):
        response = views.patients(self.factory.post("/api/clinica/mobile/v1/patients/"))
        self.assert_error(response, 405, "method_not_allowed")
        self.assertEqual(response["Allow"], "GET")
        request = self.factory.get("/api/clinica/mobile/v1/bootstrap/", HTTP_AUTHORIZATION="x" * 257)
        self.assert_error(views.bootstrap(request), 401, "invalid_session")
        self.authentication.assert_not_called()

    def test_login_requires_bounded_json_object(self):
        for body, content_type, status, code in [
            ("{}", "text/plain", 415, "json_required"),
            ("[1]", "application/json", 400, "invalid_request"),
            ("{", "application/json", 400, "invalid_request"),
            ("x" * 8193, "application/json", 413, "request_too_large"),
        ]:
            request = self.factory.post("/api/clinica/mobile/v1/auth/login/", body, content_type=content_type)
            self.assert_error(views.login(request), status, code)

    def test_login_preserves_password_and_never_echoes_it(self):
        payload = {"company_slug": "hospital_mia", "username": "example", "password": "  Sintética ñ !  "}
        with patch.object(views.auth, "login_session", return_value={"token": "cln_example"}) as login:
            request = self.factory.post("/api/clinica/mobile/v1/auth/login/", json.dumps(payload), content_type="application/json")
            response = views.login(request)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(login.call_args.args[1], payload)
        self.assertNotIn(payload["password"], response.content.decode())
        self.authentication.assert_not_called()

    def test_patient_search_and_pagination_delegated_after_authentication(self):
        with patch.object(views.queries, "patient_list", return_value={"data": {"items": []}, "meta": {"total": 0}}) as query:
            response = views.patients(self.get("/api/clinica/mobile/v1/patients/?q=%20Ejemplo%20&page=2&page_size=10"))
        self.assertEqual(response.status_code, 200)
        query.assert_called_once_with(self.user, self.company, "Ejemplo", 2, 10)
        self.assertEqual(json.loads(response.content)["company"]["slug"], "hospital_mia")

    def test_invalid_search_and_pagination_do_not_reach_data_queries(self):
        with patch.object(views.queries, "patient_list") as query:
            for suffix in ["page=0", "page=-1", "page=1.1", "page=10000", "page_size=51", "page_size=0", "q=" + "x" * 201, "q=a%00b"]:
                with self.subTest(suffix=suffix):
                    self.assert_error(views.patients(self.get("/api/clinica/mobile/v1/patients/?" + suffix)), 400, "invalid_request")
            query.assert_not_called()

    def test_dates_and_search_period_are_calendar_values_not_utc(self):
        with patch.object(views.queries, "agenda_list", return_value={"data": {"items": []}, "meta": {}}) as query:
            request = self.get("/api/clinica/mobile/v1/agenda/?date=2027-01-01&q=Ejemplo&period=past&page_size=5")
            response = views.agenda(request)
        self.assertEqual(response.status_code, 200)
        query.assert_called_once_with(request, self.company, date(2027, 1, 1), "Ejemplo", "past", 1, 5)

    def test_invalid_dates_and_period_never_query_appointments(self):
        with patch.object(views.queries, "agenda_list") as query:
            for suffix in ["date=2026-02-29", "date=20261209", "date=2026-12-09T10:00:00Z", "date=2026-99-01", "period=alltime"]:
                with self.subTest(suffix=suffix):
                    self.assert_error(views.agenda(self.get("/api/clinica/mobile/v1/agenda/?" + suffix)), 400, "invalid_request")
            query.assert_not_called()

    def test_domain_denial_and_absent_records_reveal_no_record_details(self):
        for error, status, code in [(PermissionDenied("private reason"), 403, "permission_denied"),
                                    (Http404("private identifier"), 404, "not_found")]:
            with patch.object(views.queries, "patient_detail", side_effect=error):
                response = views.patient(self.get(), 4)
                self.assert_error(response, status, code)
                self.assertNotIn(b"private", response.content)

    def test_bootstrap_has_no_business_queries_or_unscoped_companies(self):
        other = SimpleNamespace(slug="another_company", nombre="No mostrar", activa=True, licencia_operativa=True)
        def companies_filter(**filters):
            self.assertEqual(set(filters["slug__in"]), set(views.auth.ALLOWED_COMPANIES))
            self.assertTrue(filters["activa"])
            return [company for company in [self.company, other] if company.slug in filters["slug__in"]]
        self.user.empresas_operativas = lambda: SimpleNamespace(filter=companies_filter)
        with patch.object(views.queries, "capabilities", return_value={"patients_list": True, "patient_detail": True, "agenda_read": False}):
            response = views.bootstrap(self.get())
        payload = json.loads(response.content)
        self.assertEqual([company["slug"] for company in payload["companies"]], ["hospital_mia"])
        self.assertNotIn(b"No mostrar", response.content)
        self.assertNotIn("Set-Cookie", response)

    def test_logout_is_explicit_and_server_delegated(self):
        with patch.object(views.auth, "logout_session") as logout:
            request = self.factory.post("/api/clinica/mobile/v1/auth/logout/")
            response = views.logout(request)
        self.assertEqual(json.loads(response.content), {"ok": True})
        logout.assert_called_once_with(request)
