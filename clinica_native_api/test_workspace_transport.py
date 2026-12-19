"""Closed workspace HTTP boundary, independent of database/module adapters."""
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.http import HttpResponse, HttpResponseRedirect
from django.test import RequestFactory, SimpleTestCase, override_settings
from django.urls import resolve

from . import views


@override_settings(CLINICA_NATIVE_API_ENABLED=True, CLINICA_NATIVE_WRITES_ENABLED=True)
class WorkspaceBoundaryTests(SimpleTestCase):
    def setUp(self):
        self.company = SimpleNamespace(pk=1, slug="hospital_mia", nombre="Clínica ficticia")
        self.module = SimpleNamespace(prepare=Mock(return_value={"sections": []}),
            options=Mock(return_value={"data": {"items": []}, "meta": {}}),
            submit=Mock(return_value={"id": 1, "saved": True}),
            listing=Mock(return_value={"data": {"items": []}, "meta": {}}),
            detail=Mock(return_value={"id": 1, "title": "Ficticio", "sections": []}),
            catalog=Mock(return_value=[]), permissions=Mock(return_value={}),
            document=Mock(return_value=HttpResponse(b"%PDF-synthetic", content_type="application/pdf")))
        for name in ("operations", "administration", "clinical_workspace"):
            mocked = patch.object(views, name, self.module)
            mocked.start()
            self.addCleanup(mocked.stop)
        mocked = patch.object(views, "auth", SimpleNamespace(authenticate_request=lambda request: request))
        mocked.start()
        self.addCleanup(mocked.stop)

    def request(self, path="/api/clinica/mobile/v1/workspace/", *, method="get", body=None, **headers):
        factory = RequestFactory()
        if method == "post":
            request = factory.post(path, body or '{"fields":{},"revision":"r","submission_key":"s"}',
                                   content_type="application/json", secure=True, **headers)
        else:
            request = getattr(factory, method)(path, secure=True, **headers)
        request.empresa_erp = self.company
        return request

    def test_routes_are_additive_and_do_not_register_delete_finance_or_global_accounts(self):
        for suffix, target in (("", "workspace_catalog"), ("operations/suppliers/", "workspace_collection"),
                ("administration/users/form/", "workspace_form"), ("clinical/availability/options/", "workspace_options"),
                ("operations/receipts/1/document/", "workspace_document")):
            self.assertEqual(resolve("/api/clinica/mobile/v1/workspace/" + suffix).url_name, target)
        response = views.workspace_collection(self.request(method="delete"), "operations", "suppliers")
        self.assertEqual(response.status_code, 405)
        self.module.submit.assert_not_called()

    def test_disabled_flags_stop_before_adapter_and_payload_parsing(self):
        with override_settings(CLINICA_NATIVE_API_ENABLED=False):
            response = views.workspace_collection(self.request(method="post", body="not-json"), "operations", "suppliers")
            self.assertEqual(response.status_code, 503)
        with override_settings(CLINICA_NATIVE_WRITES_ENABLED=False):
            self.assertEqual(views.workspace_form(self.request("/?action=create"), "operations", "suppliers").status_code, 503)
            self.assertEqual(views.workspace_collection(self.request(method="post", body="not-json"), "operations", "suppliers").status_code, 503)
            self.assertEqual(views.workspace_collection(self.request(), "operations", "suppliers").status_code, 200)
        self.module.submit.assert_not_called()
        self.module.prepare.assert_not_called()

    def test_unknown_duplicate_and_foreign_query_context_are_rejected_before_form(self):
        for query in ("action=create&action=edit", "action=create&record_id=01", "action=create&record_id=true",
                "action=create&patient_id=2", "action=edit", "action=delete", "action=create&empresa=2",
                "action=create&record_id=9223372036854775808"):
            with self.subTest(query=query):
                self.assertEqual(views.workspace_form(self.request("/?" + query), "operations", "suppliers").status_code, 400)
        self.assertEqual(views.workspace_form(self.request("/?action=configure"), "administration", "roles").status_code, 400)
        self.module.prepare.assert_not_called()

    def test_valid_url_scope_is_forwarded_unchanged_without_body_authority(self):
        request = self.request("/?action=edit&record_id=4&patient_id=7", method="post")
        self.assertEqual(views.workspace_collection(request, "clinical", "expenses").status_code, 200)
        self.module.submit.assert_called_once_with(request, "expenses", "edit",
            {"fields": {}, "revision": "r", "submission_key": "s"}, record_id=4, patient_id=7)
        self.assertEqual(views.workspace_collection(self.request("/?patient_id=7"), "administration", "users").status_code, 400)
        for family, feature in (("core", "users"), ("operations", "facturas"), ("../core", "users")):
            self.assertEqual(views.workspace_collection(self.request(), family, feature).status_code, 400)

    def test_json_duplicate_fields_and_browser_ambient_credentials_are_denied(self):
        duplicate = self.request("/?action=create", method="post", body='{"fields":{},"fields":{}}')
        self.assertEqual(views.workspace_collection(duplicate, "operations", "suppliers").status_code, 400)
        for headers in ({"HTTP_COOKIE": "sessionid=browser"}, {"HTTP_ORIGIN": "https://example.invalid"}):
            request = self.request("/?action=create", method="post", **headers)
            self.assertEqual(views.workspace_collection(request, "operations", "suppliers").status_code, 403)
        self.module.submit.assert_not_called()

    def test_binary_endpoint_preserves_scope_but_never_follows_html_or_login_redirects(self):
        response = views.workspace_document(self.request(), "operations", "receipts", 3)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["X-Clinica-Company"], "hospital_mia")
        self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(response["Content-Disposition"], 'inline; filename="documento.pdf"')
        for invalid in (HttpResponseRedirect("/admin/login/"), HttpResponse("login", content_type="text/html")):
            self.module.document.return_value = invalid
            self.assertEqual(views.workspace_document(self.request(), "operations", "receipts", 3).status_code, 503)
        self.assertEqual(views.workspace_document(self.request("/?patient_id=2"), "operations", "receipts", 3).status_code, 400)

    def test_options_scope_is_closed_paged_and_normalized(self):
        request = self.request("/?action=create&field=producto&q=Nombre&page=2&page_size=50")
        self.assertEqual(views.workspace_options(request, "operations", "purchases").status_code, 200)
        self.module.options.assert_called_once_with(request, "purchases", "create", "producto", record_id=None,
            patient_id=None, q="Nombre", page=2, page_size=50)
        response = views.workspace_options(self.request("/?action=create&field=producto&field=empresa"), "operations", "purchases")
        self.assertEqual(response.status_code, 400)
