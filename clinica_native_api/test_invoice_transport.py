"""Closed native invoice transport: original writes, no generic fiscal CRUD."""

from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.http import HttpResponse, HttpResponseRedirect
from django.test import RequestFactory, SimpleTestCase, override_settings
from django.urls import resolve
from django.utils.functional import SimpleLazyObject

from . import mutations, views, workspace_contract
from .errors import APIError


class InvoiceWorkspaceScopeTests(SimpleTestCase):
    def test_invoice_and_auxiliary_product_are_distinct_create_only_scopes(self):
        for feature in ("invoices", "invoice_products"):
            expected = {"family": "operations", "feature": feature, "action": "create",
                        "record_id": None, "patient_id": None}
            self.assertEqual(workspace_contract.scope("operations", feature, "create"), expected)
            self.assertEqual(mutations._scope("workspace_save", None, expected), expected)
            invalid = ({**expected, "action": "edit", "record_id": 1},
                       {**expected, "action": "configure"}, {**expected, "action": "delete"},
                       {**expected, "record_id": 1}, {**expected, "patient_id": 1},
                       {**expected, "company_id": 2})
            for scope in invalid:
                with self.subTest(feature=feature, scope=scope), self.assertRaises(APIError):
                    mutations._scope("workspace_save", scope.get("record_id"), scope)


@override_settings(CLINICA_NATIVE_API_ENABLED=True, CLINICA_NATIVE_WRITES_ENABLED=True)
class InvoiceTransportBoundaryTests(SimpleTestCase):
    def setUp(self):
        self.company = SimpleNamespace(pk=1, slug="hospital_mia", nombre="Clínica ficticia")
        self.module = SimpleNamespace(
            prepare=Mock(return_value={"sections": []}),
            options=Mock(return_value={"data": {"items": []}, "meta": {}}),
            submit=Mock(return_value={"id": 7, "saved": True}),
            listing=Mock(return_value={"data": {"items": []}, "meta": {}}),
            detail=Mock(return_value={"id": 7, "title": "Factura ficticia", "sections": []}),
            document=Mock(return_value=HttpResponse(b"%PDF synthetic", content_type="application/pdf")))
        adapter = patch.object(views, "invoices", self.module, create=True)
        adapter.start()
        self.addCleanup(adapter.stop)
        authentication = patch.object(views, "auth", SimpleNamespace(authenticate_request=lambda request: request))
        authentication.start()
        self.addCleanup(authentication.stop)

    def request(self, query="", *, method="get", body=None, **headers):
        path = "/api/clinica/mobile/v1/workspace/operations/invoices/" + query
        factory = RequestFactory()
        if method == "post":
            request = factory.post(path, body or '{"fields":{},"revision":"r","submission_key":"s"}',
                                   content_type="application/json", secure=True, **headers)
        else:
            request = getattr(factory, method)(path, secure=True, **headers)
        request.empresa_erp = self.company
        return request

    def assert_error(self, response, status):
        self.assertEqual(response.status_code, status, response.content)
        self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(response["Referrer-Policy"], "no-referrer")
        self.assertFalse(response.cookies)

    def test_routes_reuse_workspace_boundary_and_do_not_add_payment_or_fiscal_mutations(self):
        for suffix, target in (("invoices/", "workspace_collection"),
                ("invoices/form/", "workspace_form"), ("invoice_products/form/", "workspace_form"),
                ("invoices/options/", "workspace_options"), ("invoices/7/", "workspace_detail"),
                ("invoices/7/document/", "workspace_document")):
            self.assertEqual(resolve("/api/clinica/mobile/v1/workspace/operations/" + suffix).url_name, target)
        for method in ("delete", "put", "patch"):
            self.assert_error(views.workspace_collection(self.request(method=method), "operations", "invoices"), 405)
        self.module.submit.assert_not_called()

    def test_create_scope_is_forwarded_exactly_and_cannot_be_changed_by_body(self):
        request = self.request("?action=create", method="post")
        response = views.workspace_collection(request, "operations", "invoices")
        self.assertEqual(response.status_code, 200, response.content)
        self.module.submit.assert_called_once_with(request,
            "invoices", "create", {"fields": {}, "revision": "r", "submission_key": "s"},
            record_id=None, patient_id=None)
        for feature in ("invoices", "invoice_products"):
            for query in ("?action=edit&record_id=7", "?action=configure", "?action=delete",
                    "?action=create&record_id=7", "?action=create&patient_id=7", "?action=create&company=foreign",
                    "?action=create&action=create", "?action=create&record_id=01"):
                self.assert_error(views.workspace_form(self.request(query), "operations", feature), 400)
        self.module.prepare.assert_not_called()

    def test_list_and_options_keep_pagination_and_closed_query_scope(self):
        response = views.workspace_collection(self.request("?q=Cliente&page=2&page_size=50"), "operations", "invoices")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(self.module.listing.call_args.kwargs,
            {"q": "Cliente", "page": 2, "page_size": 50, "patient_id": None})
        response = views.workspace_options(self.request("?action=create&field=producto&q=Servicio&page=2&page_size=25"),
                                            "operations", "invoices")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(self.module.options.call_args.args[1:], ("invoices", "create", "producto"))
        self.assertEqual(self.module.options.call_args.kwargs,
            {"record_id": None, "patient_id": None, "q": "Servicio", "page": 2, "page_size": 25})
        for query in ("?patient_id=1", "?q=x&q=y", "?company=medical_spa", "?page=0", "?page_size=51"):
            self.assert_error(views.workspace_collection(self.request(query), "operations", "invoices"), 400)
        self.assert_error(views.workspace_options(self.request("?action=create&field=producto&field=cliente"),
                                                 "operations", "invoices"), 400)

    def test_binary_kind_is_closed_to_invoice_pdf_or_ticket_only(self):
        for kind in ("pdf", "ticket"):
            response = views.workspace_document(self.request("?kind=" + kind), "operations", "invoices", 7)
            self.assertEqual(response.status_code, 200, response.content)
            self.assertEqual(self.module.document.call_args.kwargs, {"patient_id": None, "kind": kind})
            self.assertIn("no-store", response["Cache-Control"])
            self.assertEqual(response["Content-Type"], "application/pdf")
        for query in ("?kind=pdf&kind=ticket", "?kind=raw", "?patient_id=7", "?kind=../pdf", "?company=foreign"):
            self.assert_error(views.workspace_document(self.request(query), "operations", "invoices", 7), 400)
        self.assert_error(views.workspace_document(self.request("?kind=ticket"), "operations", "receipts", 7), 400)
        for invalid in (HttpResponseRedirect("/admin/login/"), HttpResponse("Login", content_type="text/html")):
            self.module.document.return_value = invalid
            self.assert_error(views.workspace_document(self.request(), "operations", "invoices", 7), 503)

    def test_ambient_browser_transport_duplicate_json_and_write_flag_fail_before_adapter(self):
        for headers in ({"HTTP_COOKIE": "sessionid=browser"}, {"HTTP_ORIGIN": "https://example.invalid"}):
            self.assert_error(views.workspace_collection(self.request("?action=create", method="post", **headers),
                                                        "operations", "invoices"), 403)
        self.assert_error(views.workspace_collection(self.request("?action=create", method="post",
            body='{"fields":{},"fields":{},"revision":"r","submission_key":"s"}'), "operations", "invoices"), 400)
        with override_settings(CLINICA_NATIVE_WRITES_ENABLED=False):
            self.assert_error(views.workspace_form(self.request("?action=create"), "operations", "invoices"), 503)
            self.assert_error(views.workspace_options(self.request("?action=create&field=producto"), "operations", "invoices"), 503)
            self.assert_error(views.workspace_collection(self.request("?action=create", method="post", body="not-json"),
                                                        "operations", "invoices"), 503)
            self.assertEqual(views.workspace_collection(self.request(), "operations", "invoices").status_code, 200)
        self.module.submit.assert_not_called()
        self.module.prepare.assert_not_called()
        self.module.options.assert_not_called()

    def test_default_off_does_not_import_optional_invoice_dependencies(self):
        def unavailable():
            raise AssertionError("Disabled invoice endpoint loaded its adapter")
        with override_settings(CLINICA_NATIVE_API_ENABLED=False), \
             patch.object(views, "invoices", SimpleLazyObject(unavailable), create=True):
            self.assert_error(views.workspace_collection(self.request(), "operations", "invoices"), 503)
            self.assert_error(views.workspace_form(self.request("?action=create"), "operations", "invoice_products"), 503)
