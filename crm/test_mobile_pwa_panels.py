"""Read-only projection, bounded transfer and query-cost regression tests.

Only synthetic records in the NoNetworkRunner in-memory database are used.
No fiscal save, PDF transport, external request or production account is used.
"""
from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import patch
from urllib.parse import quote

from django.db import connection
from django.test import RequestFactory, SimpleTestCase, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from core.models import Empresa, EmpresaModulo, Modulo, Usuario
from facturacion.models import Cliente, Factura, InventarioProducto, Producto, TipoImpuesto

from . import mobile_pwa_panels as panels


class MobilePwaPanelParameterTests(SimpleTestCase):
    def request(self, values=None, query=""):
        return RequestFactory().get("/synthetic/app/", values or {"pwa_panel": "invoices"},
            HTTP_X_CLINICA_PANEL_QUERY=query)

    def test_default_invoice_page_is_bounded_and_has_no_query_in_url(self):
        request = self.request(query=quote("José María", safe="~!*'()-._"))
        self.assertEqual(panels._parameters(request), ("invoices", "José María", 1, 25))
        self.assertNotIn("José", request.get_full_path())

    def test_only_five_closed_panel_names_and_exact_parameters_are_accepted(self):
        for name in panels.PANELS:
            with self.subTest(panel=name):
                self.assertEqual(panels._parameters(self.request({"pwa_panel": name}))[0], name)
        for values in ({"pwa_panel": "unknown"}, {"pwa_panel": "patients", "page": 1},
                       {"pwa_panel": "invoices", "q": "customer"},
                       {"pwa_panel": "invoices", "company": "other"}):
            with self.subTest(values=values), self.assertRaises(ValueError):
                panels._parameters(self.request(values))

    def test_pages_reject_zero_negative_repeated_or_oversized_values(self):
        for value in ("0", "-1", "01", "1.1", "1000001", "١"):
            with self.subTest(page=value), self.assertRaises(ValueError):
                panels._parameters(self.request({"pwa_panel": "invoices", "page": value}))
        for value in ("0", "51", "025"):
            with self.subTest(size=value), self.assertRaises(ValueError):
                panels._parameters(self.request({"pwa_panel": "invoices", "page_size": value}))
        repeated = RequestFactory().get("/synthetic/?pwa_panel=invoices&page=1&page=2")
        with self.assertRaises(ValueError):
            panels._parameters(repeated)

    def test_query_header_requires_canonical_strict_utf8_and_no_controls(self):
        for encoded in ("%", "%FF", "%C0%AF", "a+b", "%20%0A", "á", "a" * 201,
                        "%41", "%2f", "%F0%9F%98%80" * 201):
            with self.subTest(encoded=encoded[:20]), self.assertRaises(ValueError):
                panels._parameters(self.request(query=encoded))
        with self.assertRaises(ValueError):
            panels._parameters(self.request({"pwa_panel": "patients"}, query="name"))

    def test_unicode_normalization_matches_original_customer_only_search(self):
        self.assertEqual(panels._normalize_customer("  JOSÉ María GONZÁLEZ  "), "jose maria gonzalez")
        self.assertEqual(panels._normalize_customer("Muñoz ü"), "munoz u")
        # Original JS removes only this combining range, not all Unicode marks.
        self.assertIn("\u1ab0", panels._normalize_customer("a\u1ab0"))


class MobilePwaPanelProjectionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.companies = []
        module, _ = Modulo.objects.get_or_create(codigo="facturacion", defaults={"nombre": "Facturación"})
        for slug in sorted(panels.COMPANIES):
            company = Empresa.objects.create(nombre=f"Synthetic panel {slug}", slug=slug,
                rtn=f"PWA-PROJECTION-{slug}", tipo_solucion="clinica", estado_licencia="activa")
            EmpresaModulo.objects.create(empresa=company, modulo=module, activo=True)
            cls.companies.append(company)
        cls.company = cls.companies[0]
        cls.actor = Usuario.objects.create_user(username="pwa-projection-synthetic", password="synthetic-only",
            empresa=cls.company, es_administrador_empresa=True)
        cls.actor.empresas_acceso.add(*cls.companies)
        cls.tax = TipoImpuesto.objects.create(nombre="Synthetic panel tax", porcentaje=Decimal("15"))

    def request(self, company=None):
        company = company or self.company
        request = RequestFactory().get(reverse("agenda_mobile", args=[company.slug]))
        request.user = self.actor
        return request

    def no_writes(self, queries):
        for query in queries:
            self.assertTrue(query["sql"].lstrip().upper().startswith(("SELECT", "SAVEPOINT", "RELEASE")), query["sql"])

    def product(self, company, name="Synthetic product", **extra):
        return Producto.objects.create(empresa=company, nombre=name, precio=Decimal("25.75"), **extra)

    def invoice(self, company, name, ordinal=0, **extra):
        customer = Cliente.objects.create(empresa=company, nombre=name, rtn=f"PWA-C-{company.pk}-{ordinal}")
        return Factura.objects.bulk_create([Factura(empresa=company, cliente=customer,
            fecha_emision=date(2026, 12, 1) - timedelta(days=ordinal), total=Decimal("123.45"),
            total_lempiras=Decimal("123.45"), **extra)])[0]

    def test_joined_stock_cost_is_constant_at_zero_25_and_180_products(self):
        for company, count in zip(self.companies, (0, 25, 180, 25)):
            products = Producto.objects.bulk_create([Producto(empresa=company, nombre=f"Stock {index:03d}",
                precio=Decimal("12.50"), controla_inventario=True) for index in range(count)])
            InventarioProducto.objects.bulk_create([InventarioProducto(empresa=company, producto=product,
                existencias=Decimal(index) / 4) for index, product in enumerate(products)])
            with self.subTest(company=company.slug, count=count), CaptureQueriesContext(connection) as queries:
                actual = panels.quick_products_payload(company, None)
            self.assertEqual(len(queries), 1)
            self.assertEqual(len(actual), count)
            self.assertEqual([item["stock"] for item in actual], [index / 4 for index in range(count)])
            self.no_writes(queries)
            # Control reproduces the original unjoined stock access, proving
            # both identical values and removal of its per-product query.
            with CaptureQueriesContext(connection) as original_queries:
                original = [(product.pk, float(product.stock_actual)) for product in
                    Producto.objects.filter(empresa=company, activo=True, eliminado=False)
                    .select_related("impuesto_predeterminado").order_by("nombre")[:180]]
            self.assertEqual(len(original_queries), count + 1)
            self.assertEqual([(item["id"], item["stock"]) for item in actual], original)
            self.no_writes(original_queries)

    def test_product_projection_preserves_fields_default_tax_empty_stock_and_service(self):
        missing_stock = self.product(self.company, "A missing", codigo="TEST-1")
        taxable = self.product(self.company, "B taxed", impuesto_predeterminado=self.tax)
        service = self.product(self.company, "C service", tipo_item="servicio", controla_inventario=False)
        InventarioProducto.objects.create(empresa=self.company, producto=taxable, existencias=Decimal("8.25"))
        with CaptureQueriesContext(connection) as queries:
            actual = panels.quick_products_payload(self.company, self.tax)
        self.assertEqual(len(queries), 1)
        self.assertEqual(actual, [
            {"id": missing_stock.pk, "nombre": "A missing", "codigo": "TEST-1", "precio": 25.75,
             "impuesto": 15.0, "tipo_item": "producto", "stock": 0.0},
            {"id": taxable.pk, "nombre": "B taxed", "codigo": "", "precio": 25.75,
             "impuesto": 15.0, "tipo_item": "producto", "stock": 8.25},
            {"id": service.pk, "nombre": "C service", "codigo": "", "precio": 25.75,
             "impuesto": 15.0, "tipo_item": "servicio", "stock": 0.0},
        ])
        self.no_writes(queries)

    def test_product_dataset_keeps_original_180_limit_and_company_active_filters(self):
        Producto.objects.bulk_create([Producto(empresa=self.company, nombre=f"Visible {index:03d}",
            precio=1) for index in range(185)])
        self.product(self.company, "Inactive", activo=False)
        self.product(self.company, "Deleted", eliminado=True)
        self.product(self.companies[1], "Foreign")
        rows = panels.quick_products_payload(self.company, None)
        self.assertEqual(len(rows), 180)
        self.assertEqual(rows[-1]["nombre"], "Visible 179")

    def test_explicit_none_default_tax_does_not_trigger_catalogue_requery(self):
        self.product(self.company)
        with CaptureQueriesContext(connection) as queries:
            rows = panels.quick_products_payload(self.company, None)
        self.assertEqual(len(queries), 1)
        self.assertEqual(rows[0]["impuesto"], 0.0)
        with CaptureQueriesContext(connection) as queries:
            rows = panels.quick_products_payload(self.company)
        self.assertEqual(len(queries), 2)
        self.assertEqual(rows[0]["impuesto"], 15.0)

    def test_joined_foreign_inventory_fails_closed_in_four_clinics_without_extra_queries_or_repair(self):
        for index, company in enumerate(self.companies):
            product = self.product(company, f"Synthetic mismatched owner {index}")
            foreign = self.companies[(index + 1) % len(self.companies)]
            inventory = InventarioProducto.objects.bulk_create([InventarioProducto(
                empresa=foreign, producto=product, existencias=Decimal("99999.25"))])[0]
            request = RequestFactory().get(reverse("agenda_mobile", args=[company.slug]), {"pwa_panel": "products"})
            request.user = self.actor
            with self.subTest(company=company.slug), CaptureQueriesContext(connection) as queries:
                response = panels.panel_response(request, company, company)
            self.assertEqual(response.status_code, 403)
            self.assertNotIn("99999.25", response.content.decode())
            self.assertEqual(len(queries), 2)  # Existing default-tax read + joined products.
            self.no_writes(queries)
            inventory.refresh_from_db()
            self.assertEqual((inventory.empresa_id, inventory.existencias), (foreign.pk, Decimal("99999.25")))

    def test_invoice_pages_retain_all_statuses_dates_and_exact_document_projection(self):
        invoices = [self.invoice(self.company, f"Customer {index}", index,
            estado=("emitida", "anulada", "borrador")[index % 3],
            numero_factura=f"001-001-01-{index + 1:08d}") for index in range(62)]
        foreign = self.invoice(self.companies[1], "Foreign customer", 100)
        all_html = ""
        for page in (1, 2, 3):
            with CaptureQueriesContext(connection) as queries:
                result = panels.invoices_payload(self.request(), self.company, page=page)
            self.assertEqual((result["total"], result["total_all"]), (62, 62))
            self.assertEqual(result["has_more"], page < 3)
            self.assertEqual(result["next_page"], page + 1 if page < 3 else None)
            self.assertLessEqual(result["html"].count('class="mobile-invoice-row"'), 25)
            self.no_writes(queries)
            all_html += result["html"]
        self.assertEqual(all_html.count('class="mobile-invoice-row"'), 62)
        self.assertNotIn("Foreign customer", all_html)
        for invoice in invoices:
            self.assertIn(reverse("descargar_factura_pdf", args=[self.company.slug, invoice.pk]), all_html)
            self.assertIn(reverse("ver_factura", args=[self.company.slug, invoice.pk]) + "?app=1", all_html)
        self.assertNotIn(reverse("ver_factura", args=[self.companies[1].slug, foreign.pk]), all_html)

    def test_customer_search_finds_accented_reverse_order_terms_beyond_original_first_page(self):
        for index in range(55):
            self.invoice(self.company, f"Unrelated customer {index}", index)
        target = self.invoice(self.company, "José María González", 400, estado="anulada")
        self.invoice(self.companies[1], "José María González foreign", 401)
        with CaptureQueriesContext(connection) as queries:
            result = panels.invoices_payload(self.request(), self.company, q="  GONZALEZ   jose ")
        self.assertEqual((result["total"], result["total_all"]), (1, 56))
        self.assertIn("José María González", result["html"])
        self.assertIn(reverse("descargar_factura_pdf", args=[self.company.slug, target.pk]), result["html"])
        self.assertNotIn("foreign", result["html"])
        self.assertFalse(result["has_more"])
        self.no_writes(queries)

    def test_matched_customer_search_paginates_all_matches_and_escapes_names(self):
        for index in range(33):
            self.invoice(self.company, f"Muñoz <script> {index}", index)
        result = panels.invoices_payload(self.request(), self.company, q="munoz", page=2)
        self.assertEqual((result["total"], result["total_all"]), (33, 33))
        self.assertEqual(result["html"].count('class="mobile-invoice-row"'), 8)
        self.assertNotIn("<script>", result["html"])
        self.assertIn("&lt;script&gt;", result["html"])
        self.assertIsNone(result["next_page"])

    def test_empty_search_and_no_match_remain_distinct_original_empty_states(self):
        empty = panels.invoices_payload(self.request(), self.company)
        self.assertIn("Todavía no hay facturas", empty["html"])
        self.invoice(self.company, "Visible customer")
        unmatched = panels.invoices_payload(self.request(), self.company, q="not-present")
        self.assertEqual(unmatched["total"], 0)
        self.assertEqual(unmatched["total_all"], 1)
        self.assertNotIn("Todavía no hay facturas", unmatched["html"])
        self.assertEqual(unmatched["html"].strip(), "")

    def test_response_is_private_uncached_and_sanitizes_unexpected_errors(self):
        request = RequestFactory().get(reverse("agenda_mobile", args=[self.company.slug]), {"pwa_panel": "products"})
        request.user = self.actor
        with patch.object(panels, "quick_products_payload", side_effect=RuntimeError("PRIVATE CUSTOMER CONTENT")):
            with self.assertLogs("crm.mobile_pwa_panels", level="ERROR") as logs:
                response = panels.panel_response(request, self.company, self.company)
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("PRIVATE", response.content.decode())
        self.assertNotIn("PRIVATE", " ".join(logs.output))
        self.assertIn("no-store", response["Cache-Control"])
        self.assertIn("private", response["Cache-Control"])
        self.assertIn("X-Clinica-Panel-Query", response["Vary"])
        self.assertEqual(response["Referrer-Policy"], "no-referrer")
