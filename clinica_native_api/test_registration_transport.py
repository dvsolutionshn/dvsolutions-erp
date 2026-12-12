"""Registration-link JSON boundaries, without clinical data or transports."""

import json
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.test import RequestFactory, SimpleTestCase, override_settings
from django.urls import resolve
from django.utils.functional import SimpleLazyObject

from . import mutations, views
from .errors import APIError


class RegistrationMutationScopeTests(SimpleTestCase):
    def test_generation_is_not_a_patient_edit_or_client_controlled_scope(self):
        self.assertIsNone(mutations._scope("registration_link_create", None))
        for resource, scope in ((7, None), (True, None), (None, {}), (None, {"company": "foreign"})):
            with self.subTest(resource=resource, scope=scope), self.assertRaises(APIError):
                mutations._scope("registration_link_create", resource, scope)


@override_settings(CLINICA_NATIVE_API_ENABLED=True, CLINICA_NATIVE_WRITES_ENABLED=True, DEBUG=True)
class RegistrationLinkBoundaryTests(SimpleTestCase):
    def setUp(self):
        self.factory = RequestFactory()
        auth = patch.object(views.auth, "authenticate_request", side_effect=self.authorize)
        self.auth = auth.start()
        self.addCleanup(auth.stop)

    @staticmethod
    def authorize(request):
        request.user = SimpleNamespace(pk=1)
        request.empresa_erp = SimpleNamespace(slug="hospital_mia", nombre="Clínica ficticia")

    def request(self, method="get", data="{}", content_type="application/json", **headers):
        return getattr(self.factory, method)("/api/clinica/mobile/v1/patients/registration-link/",
            **({"data": data, "content_type": content_type} if method == "post" else {}),
            HTTP_AUTHORIZATION="Bearer cln_synthetic", **headers)

    def assert_error(self, response, status, code):
        self.assertEqual(response.status_code, status)
        self.assertEqual(json.loads(response.content)["code"], code)
        self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(response["Referrer-Policy"], "no-referrer")
        self.assertFalse(response.cookies)

    @staticmethod
    def unavailable():
        raise AssertionError("Blocked route imported optional registration-link dependencies")

    @override_settings(CLINICA_NATIVE_API_ENABLED=False)
    def test_disabled_api_never_imports_registration_helpers_or_authenticates(self):
        with patch.object(views, "registration_links", SimpleLazyObject(self.unavailable)):
            self.assert_error(views.registration_link_form(self.request()), 503, "native_api_disabled")
            self.assert_error(views.registration_link_create(self.request("post")), 503, "native_api_disabled")
        self.auth.assert_not_called()

    @override_settings(CLINICA_NATIVE_WRITES_ENABLED=False)
    def test_write_flag_precedes_form_grant_and_payload(self):
        with patch.object(views, "registration_links", SimpleLazyObject(self.unavailable)):
            self.assert_error(views.registration_link_form(self.request()), 503, "native_writes_disabled")
            self.assert_error(views.registration_link_create(self.request("post", data="not-json")), 503, "native_writes_disabled")
        self.auth.assert_not_called()

    def test_only_explicit_native_get_form_and_post_generation_are_accepted(self):
        self.assert_error(views.registration_link_form(self.request("post")), 405, "method_not_allowed")
        for method in ("get", "put", "delete", "head"):
            self.assert_error(views.registration_link_create(self.request(method)), 405, "method_not_allowed")
        for headers in ({"HTTP_ORIGIN": "https://example.invalid"}, {"HTTP_COOKIE": "sessionid=browser"}):
            self.assert_error(views.registration_link_form(self.request(**headers)), 403, "browser_transport_not_allowed")
        self.auth.assert_not_called()

    def test_routes_have_no_patient_or_company_id_to_override(self):
        base = "/api/clinica/mobile/v1/patients/registration-link/"
        self.assertEqual(resolve(base).func, views.registration_link_create)
        self.assertEqual(resolve(base + "form/").func, views.registration_link_form)
        module = SimpleNamespace(prepare=Mock(return_value={"sections": []}),
                                 submit=Mock(return_value={"id": 7, "url": None, "token_available": False}))
        with patch.object(views, "registration_links", module):
            request = self.request()
            request.GET = request.GET.copy()
            request.GET.update({"company": "foreign", "resource_id": "99", "url": "https://bad.invalid/"})
            response = views.registration_link_form(request)
            self.assertEqual(response.status_code, 200)
            module.prepare.assert_called_once_with(request)
            body = {"fields": {}, "revision": "a" * 64, "submission_key": "b" * 32}
            request = self.request("post", data=json.dumps(body))
            response = views.registration_link_create(request)
            self.assertEqual(response.status_code, 200)
            module.submit.assert_called_once_with(request, body)

    def test_non_json_duplicate_and_oversized_bodies_never_reach_generation(self):
        module = SimpleNamespace(submit=Mock())
        for data, content_type, status, code in (
            ("{}", "text/plain", 415, "json_required"),
            ('{"fields":{},"fields":{}}', "application/json", 400, "invalid_request"),
            ("x" * 65537, "application/json", 413, "request_too_large"),
            ("[]", "application/json", 400, "invalid_request"),
        ):
            with self.subTest(content_type=content_type, status=status), patch.object(views, "registration_links", module):
                self.assert_error(views.registration_link_create(self.request("post", data=data, content_type=content_type)), status, code)
        module.submit.assert_not_called()
