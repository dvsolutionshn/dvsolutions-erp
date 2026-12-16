"""Native inventory route boundaries and mutation namespaces, without data."""

import json
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django import forms
from django.test import RequestFactory, SimpleTestCase, override_settings
from django.urls import resolve
from django.utils.functional import SimpleLazyObject

from . import mutations, views, write_forms
from .errors import APIError


class InventoryMutationScopeTests(SimpleTestCase):
    def test_decimal_keyboard_is_opt_in_for_inventory_without_changing_legacy_forms(self):
        form = forms.Form()
        form.fields = {"quantity": forms.DecimalField(), "number": forms.IntegerField()}
        common = {"resource_id": None, "revision": "a" * 64, "submission_key": "b" * 32}
        legacy = write_forms.form_schema(form, [("Valores", ["quantity", "number"])], **common)
        exact = write_forms.form_schema(form, [("Valores", ["quantity", "number"])], exact_decimal_types=True, **common)
        self.assertEqual([field["type"] for field in legacy["sections"][0]["fields"]], ["integer", "integer"])
        self.assertEqual([field["type"] for field in exact["sections"][0]["fields"]], ["decimal", "integer"])

    def test_product_create_edit_and_stock_intents_are_not_interchangeable(self):
        self.assertIsNone(mutations._scope("product_create", None))
        self.assertIsNone(mutations._scope("product_edit", 7))
        for action, resource, scope in (("product_create", 7, None), ("product_edit", None, None),
                                       ("product_edit", True, None), ("product_edit", 2**63, None),
                                       ("product_edit", 7, {"product_id": 7})):
            with self.subTest(action=action, resource=resource), self.assertRaises(APIError):
                mutations._scope(action, resource, scope)
        for operation in ("lot", "entry", "adjust", "transfer"):
            for product_id in (None, 7):
                scope = {"operation": operation, "product_id": product_id}
                self.assertEqual(mutations._scope("stock_operation", product_id, scope), scope)
                for invalid in (None, {**scope, "operation": "delete"}, {**scope, "operation": []},
                                {**scope, "product_id": True}, {**scope, "product_id": 8},
                                {**scope, "company": "foreign"}):
                    with self.subTest(operation=operation, scope=invalid), self.assertRaises(APIError):
                        mutations._scope("stock_operation", product_id, invalid)


@override_settings(CLINICA_NATIVE_API_ENABLED=True, CLINICA_NATIVE_WRITES_ENABLED=True, DEBUG=True)
class InventoryBoundaryTests(SimpleTestCase):
    def setUp(self):
        self.factory = RequestFactory()
        auth = patch.object(views.auth, "authenticate_request", side_effect=self.authorize)
        self.auth = auth.start()
        self.addCleanup(auth.stop)

    @staticmethod
    def authorize(request):
        request.user = SimpleNamespace(pk=1)
        request.empresa_erp = SimpleNamespace(slug="hospital_mia", nombre="Clínica ficticia")

    def request(self, method="get", query="", body="{}", content_type="application/json", **headers):
        return getattr(self.factory, method)("/api/clinica/mobile/v1/products/" + query,
            **({"data": body, "content_type": content_type} if method == "post" else {}),
            HTTP_AUTHORIZATION="Bearer cln_synthetic", **headers)

    def assert_error(self, response, status, code):
        self.assertEqual(response.status_code, status)
        self.assertEqual(json.loads(response.content)["code"], code)
        self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(response["Referrer-Policy"], "no-referrer")
        self.assertFalse(response.cookies)

    @staticmethod
    def unavailable():
        raise AssertionError("Blocked route loaded optional inventory dependencies")

    @override_settings(CLINICA_NATIVE_API_ENABLED=False)
    def test_default_off_precedes_import_auth_and_stock_queries(self):
        with patch.object(views, "inventory_reads", SimpleLazyObject(self.unavailable)), \
             patch.object(views, "product_writes", SimpleLazyObject(self.unavailable)), \
             patch.object(views, "stock_writes", SimpleLazyObject(self.unavailable)):
            for response in (views.products(self.request()), views.product(self.request(), 7),
                views.product_form(self.request()), views.product_stock(self.request(), 7),
                views.inventory_history(self.request()), views.stock_operation_form(self.request(), "lot"),
                views.stock_operation_save(self.request("post"), "transfer")):
                self.assert_error(response, 503, "native_api_disabled")
        self.auth.assert_not_called()

    @override_settings(CLINICA_NATIVE_WRITES_ENABLED=False)
    def test_write_flag_rejects_forms_options_and_posts_before_auth_or_payload(self):
        with patch.object(views, "product_writes", SimpleLazyObject(self.unavailable)), \
             patch.object(views, "stock_writes", SimpleLazyObject(self.unavailable)):
            for response in (views.product_form(self.request()), views.product_options(self.request()),
                views.products(self.request("post", body="not-json")), views.product(self.request("post"), 7),
                views.stock_operation_form(self.request(), "lot"), views.stock_operation_options(self.request(), "transfer"),
                views.stock_operation_save(self.request("post"), "adjust")):
                self.assert_error(response, 503, "native_writes_disabled")
        self.auth.assert_not_called()

    @override_settings(CLINICA_NATIVE_WRITES_ENABLED=False)
    def test_read_contract_does_not_require_or_import_a_write_adapter(self):
        reader = SimpleNamespace(listing=Mock(return_value={"data": {"items": []}}),
            detail=Mock(return_value={"data": {}}), stock=Mock(return_value={"data": {}}),
            warehouses=Mock(return_value={"data": {}}), history=Mock(return_value={"data": {}}))
        with patch.object(views, "inventory_reads", reader), \
             patch.object(views, "product_writes", SimpleLazyObject(self.unavailable)), \
             patch.object(views, "stock_writes", SimpleLazyObject(self.unavailable)):
            response = views.products(self.request(query="?mode=stock&filter=low&q=Ficticio&page=2&page_size=5"))
            self.assertEqual(response.status_code, 200)
            self.assertEqual(reader.listing.call_args.kwargs, {"mode": "stock", "stock_filter": "low", "q": "Ficticio", "page": 2, "page_size": 5})
            self.assertEqual(views.product(self.request(query="?mode=catalog"), 7).status_code, 200)
            self.assertEqual(views.product_stock(self.request(), 7).status_code, 200)
            self.assertEqual(views.product_warehouses(self.request(), 7).status_code, 200)
            self.assertEqual(views.inventory_history(self.request(query="?type=entrada&date_from=2030-01-01&date_to=2030-01-31&product_id=7")).status_code, 200)
            self.assertEqual(reader.history.call_args.args[1], 7)
            self.assertEqual(reader.history.call_args.kwargs["movement_type"], "entrada")

    def test_unknown_duplicate_or_noncanonical_scopes_do_not_reach_adapters(self):
        reader, writer = SimpleNamespace(listing=Mock()), SimpleNamespace(prepare=Mock())
        with patch.object(views, "inventory_reads", reader), patch.object(views, "stock_writes", writer):
            for query in ("?mode=all", "?mode=stock&mode=catalog", "?filter=secret", "?filter=low&filter=all"):
                self.assert_error(views.products(self.request(query=query)), 400, "invalid_request")
            for raw in ("0", "01", "-1", "true", "9223372036854775808", "7&product_id=8"):
                self.assert_error(views.stock_operation_form(self.request(query="?product_id=" + raw), "lot"), 400, "invalid_request")
            self.assert_error(views.inventory_history(self.request(query="?product_id=8"), 7), 400, "invalid_request")
        reader.listing.assert_not_called()
        writer.prepare.assert_not_called()

    def test_route_and_query_scopes_are_used_instead_of_inbound_body_authority(self):
        module = SimpleNamespace(prepare=Mock(return_value={}), options=Mock(return_value={"data": {"items": []}}),
                                 submit=Mock(return_value={"id": 99, "saved": True}))
        with patch.object(views, "stock_writes", module):
            request = self.request(query="?product_id=7&operation=delete&company=foreign")
            self.assertEqual(views.stock_operation_form(request, "lot").status_code, 200)
            module.prepare.assert_called_once_with(request, "lot", product_id=7)
            request = self.request("post", query="?product_id=7")
            self.assertEqual(views.stock_operation_save(request, "transfer").status_code, 200)
            module.submit.assert_called_once_with(request, "transfer", {}, product_id=7)
        with patch.object(views, "product_writes", module):
            request = self.request(query="?resource_id=7&field=impuesto_predeterminado")
            self.assertEqual(views.product_options(request).status_code, 200)
            self.assertEqual(module.options.call_args.kwargs, {"product_id": 7})

    def test_stock_and_form_methods_browser_credentials_and_bodies_are_rejected(self):
        self.assert_error(views.product_form(self.request("post")), 405, "method_not_allowed")
        self.assert_error(views.stock_operation_save(self.request(), "lot"), 405, "method_not_allowed")
        for headers in ({"HTTP_ORIGIN": "https://example.invalid"}, {"HTTP_COOKIE": "sessionid=browser"}):
            self.assert_error(views.products(self.request(**headers)), 403, "browser_transport_not_allowed")
        module = SimpleNamespace(submit=Mock())
        with patch.object(views, "stock_writes", module):
            self.assert_error(views.stock_operation_save(self.request("post", body="{}", content_type="text/plain"), "lot"), 415, "json_required")
            self.assert_error(views.stock_operation_save(self.request("post", body='{"fields":{},"fields":{}}'), "lot"), 400, "invalid_request")
        module.submit.assert_not_called()

    def test_only_additive_stock_routes_are_registered_without_delete_or_invoice_paths(self):
        for path, view in (("products/", views.products), ("products/form/", views.product_form),
            ("products/form/options/", views.product_options), ("products/7/stock/", views.product_stock),
            ("products/7/warehouses/", views.product_warehouses),
            ("products/7/history/", views.inventory_history), ("inventory/history/", views.inventory_history),
            ("inventory/operations/lot/form/", views.stock_operation_form),
            ("inventory/operations/transfer/", views.stock_operation_save)):
            self.assertEqual(resolve("/api/clinica/mobile/v1/" + path).func, view)
