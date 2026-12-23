"""Independent lazy-PWA policy/query checks; synthetic in-memory records only.

Run with config.settings_native_api_test (NoNetworkRunner). These tests exercise
the original app URL, not a new route that could bypass owner/device middleware.
The deployment's private middleware is separately checked against its overlay.
"""
import json
from contextlib import ExitStack
from datetime import date
from decimal import Decimal
from unittest.mock import patch
from urllib.parse import quote, urlencode

from django.contrib.auth.models import AnonymousUser
from django.core.handlers.exception import convert_exception_to_response
from django.db import connection
from django.http import HttpResponse
from django.test import RequestFactory, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import resolve, reverse

from clinica.models import Paciente
from core.models import Empresa, EmpresaModulo, Modulo, RolSistema, Usuario
from facturacion.models import Cliente, Factura, InventarioProducto, Producto

from . import views


class MobilePwaPanelsPolicyTests(TestCase):
    SLUGS = ("hospital_mia", "medical_spa", "luque_aestetic", "serviciosmedicos")
    PANELS = ("patients", "products", "inventory", "invoices", "contacts")
    INITIALIZERS = (
        "_asegurar_pacientes_empresas_clinicas", "_formulario_agenda",
        "_contexto_calendario", "_configuracion_crm",
        "asegurar_cuentas_financieras_base_honduras",
    )

    @classmethod
    def setUpTestData(cls):
        cls.companies = {
            slug: Empresa.objects.create(nombre=f"PWA policy synthetic {slug}", slug=slug,
                rtn=f"PWA-POLICY-{index}", tipo_solucion="clinica", estado_licencia="activa")
            for index, slug in enumerate(cls.SLUGS, 1)
        }
        cls.company = cls.companies[cls.SLUGS[0]]
        cls.external = Empresa.objects.create(nombre="PWA foreign synthetic", slug="pwa-policy-foreign",
            rtn="PWA-POLICY-FOREIGN", tipo_solucion="clinica", estado_licencia="activa")
        for code in ("clinica_medica", "facturacion", "agenda_citas", "crm_marketing"):
            module, _ = Modulo.objects.get_or_create(codigo=code, defaults={"nombre": f"PWA {code}"})
            for company in (*cls.companies.values(), cls.external):
                EmpresaModulo.objects.get_or_create(empresa=company, modulo=module, defaults={"activo": True})
        roles = {
            "doctor": dict(es_rol_clinico=True, usa_permisos_clinicos_granulares=True,
                puede_citas=True, puede_ver_calendario=True, puede_crear_citas=True,
                puede_ver_pacientes=True, puede_ver_datos_generales_paciente=True),
            "readonly": dict(es_rol_clinico=True, usa_permisos_clinicos_granulares=True,
                solo_lectura_agenda=True, solo_lectura_facturacion=True, solo_lectura_inventario=True),
            "limited": dict(es_rol_clinico=True, usa_permisos_clinicos_granulares=True,
                puede_ver_calendario=True, puede_crear_citas=True),
            "empty": {},
        }
        cls.actors = {}
        for name, flags in roles.items():
            role = RolSistema.objects.create(nombre=f"PWA synthetic {name}", codigo=f"pwa-policy-{name}", **flags)
            cls.actors[name] = Usuario.objects.create_user(username=f"pwa-policy-{name}", password="synthetic-only",
                empresa=cls.company, rol_sistema=role)
        cls.actors["admin"] = Usuario.objects.create_user(username="pwa-policy-admin", password="synthetic-only",
            empresa=cls.company, es_administrador_empresa=True)
        for actor in cls.actors.values():
            actor.empresas_acceso.add(*cls.companies.values())
        cls.clients, cls.patients, cls.products, cls.invoices = {}, {}, {}, {}
        for company in (*cls.companies.values(), cls.external):
            slug = company.slug
            cls.clients[slug] = Cliente.objects.create(empresa=company, nombre=f"Invoice owner {slug}", rtn=f"PWA-C-{company.pk}")
            cls.patients[slug] = Paciente.objects.create(empresa=company, nombre=f"Patient owner {slug}",
                expediente_codigo=f"PWA-P-{company.pk}", identidad=f"PWA-ID-{company.pk}",
                telefono="00000000", correo=f"synthetic-{company.pk}@example.invalid")
            cls.products[slug] = Producto.objects.create(empresa=company, nombre=f"Product owner {slug}",
                codigo=f"PWA-SKU-{company.pk}", precio=Decimal("27.50"), controla_inventario=True)
            InventarioProducto.objects.create(empresa=company, producto=cls.products[slug], existencias=Decimal("17.25"))
            # Bypass fiscal/save effects: only inert draft projections are needed.
            cls.invoices[slug] = Factura.objects.bulk_create([
                Factura(empresa=company, cliente=cls.clients[slug], fecha_emision=date(2026, 12, 1), total=Decimal("27.50"))
            ])[0]

    def request(self, company=None, actor="admin", panel="products", *, query=None, search=None, header=None, method="get"):
        company = company or self.company
        params = {"pwa_panel": panel} if panel is not None else {}
        params.update(query or {})
        url = reverse("agenda_mobile", args=[company.slug]) + "?" + urlencode(params, doseq=True)
        request = getattr(RequestFactory(), method)(url, {"synthetic_draft": "untouched"} if method == "post" else None)
        if search is not None:
            request.META["HTTP_X_CLINICA_PANEL_QUERY"] = quote(search, safe="~()*!.'-")
        if header is not None:
            request.META["HTTP_X_CLINICA_PANEL_QUERY"] = header
        request.user = Usuario.objects.get(pk=self.actors[actor].pk) if isinstance(actor, str) else actor
        request.session = {}
        request.resolver_match = resolve(reverse("agenda_mobile", args=[company.slug]))
        return request

    def response(self, *args, **kwargs):
        request = self.request(*args, **kwargs)
        return convert_exception_to_response(
            lambda item: views.agenda_mobile(item, item.resolver_match.kwargs["empresa_slug"])
        )(request)

    def passive(self, callback):
        with ExitStack() as guards:
            for name in self.INITIALIZERS:
                guards.enter_context(patch.object(views, name, side_effect=AssertionError(f"Lazy GET called {name}")))
            with CaptureQueriesContext(connection) as queries:
                response = callback()
        for query in queries:
            self.assertFalse(query["sql"].lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE", "REPLACE")), query["sql"])
        return response, list(queries)

    def payload(self, response, company, panel):
        self.assertEqual(response.status_code, 200, response.content[:500])
        self.assertIn("no-store", response["Cache-Control"])
        result = json.loads(response.content)
        self.assertEqual(set(result), {"ok", "company", "panel", "data"})
        self.assertEqual((result["ok"], result["company"], result["panel"]), (True, company.slug, panel))
        return result["data"]

    def test_all_five_panels_four_companies_are_passive_and_company_bound(self):
        for company in self.companies.values():
            for panel in self.PANELS:
                with self.subTest(company=company.slug, panel=panel):
                    response, _ = self.passive(lambda: self.response(company, panel=panel))
                    data = self.payload(response, company, panel)
                    encoded = json.dumps(data)
                    self.assertNotIn("pwa-policy-foreign", encoded)
                    if panel == "patients":
                        # Original shared-patient signals can mirror a name;
                        # ownership is the row's company, not its display text.
                        allowed = set(Paciente.objects.filter(empresa=company).values_list("pk", flat=True))
                        self.assertTrue({patient["id"] for patient in data["patients"]} <= allowed)
                    elif panel in {"products", "inventory", "invoices"}:
                        for other in self.companies.values():
                            if other.pk != company.pk:
                                self.assertNotIn(f"owner {other.slug}", encoded)

    def test_product_query_budget_is_constant_for_zero_25_and_180_in_all_companies(self):
        for company in self.companies.values():
            products = Producto.objects.bulk_create([
                Producto(empresa=company, nombre=f"Budget {number:03d}", codigo=f"B-{company.pk}-{number}",
                    precio=Decimal("10"), controla_inventario=True) for number in range(180)
            ])
            InventarioProducto.objects.bulk_create([
                InventarioProducto(empresa=company, producto=product, existencias=Decimal("9.50")) for product in products
            ])
            budgets = []
            for count in (0, 25, 180):
                Producto.objects.filter(empresa=company).update(activo=False)
                Producto.objects.filter(pk__in=[product.pk for product in products[:count]]).update(activo=True)
                response, queries = self.passive(lambda: self.response(company, panel="products"))
                data = self.payload(response, company, "products")["products"]
                self.assertEqual(len(data), count)
                self.assertTrue(all(product["stock"] == 9.5 for product in data))
                standalone_inventory = [query for query in queries if 'FROM "facturacion_inventarioproducto"' in query["sql"]]
                self.assertEqual(standalone_inventory, [], "Inventory relation must be joined, not one SELECT per product")
                budgets.append(len(queries))
            self.assertLessEqual(max(budgets) - min(budgets), 2, budgets)

    def test_invoice_pagination_reaches_all_authorized_records_without_truncation(self):
        company = self.company
        Factura.objects.bulk_create([Factura(empresa=company, cliente=self.clients[company.slug],
            fecha_emision=date(2026, 12, 2), total=Decimal("1")) for _ in range(84)])
        seen = set()
        for page in range(1, 5):
            response, _ = self.passive(lambda: self.response(company, panel="invoices", query={"page": page, "page_size": 25}))
            data = self.payload(response, company, "invoices")
            self.assertEqual((data["total"], data["total_all"], data["page_size"]), (85, 85, 25))
            self.assertEqual(data["html"].count('class="mobile-invoice-row"'), 25 if page < 4 else 10)
            for invoice_id in Factura.objects.filter(empresa=company).values_list("pk", flat=True):
                if reverse("ver_factura", args=[company.slug, invoice_id]) + "?app=1" in data["html"]:
                    self.assertNotIn(invoice_id, seen)
                    seen.add(invoice_id)
            self.assertEqual(data["has_more"], page < 4)
        self.assertEqual(len(seen), 85)

    def test_invoice_customer_unicode_all_terms_search_includes_old_records(self):
        company = self.company
        target = Cliente.objects.create(empresa=company, nombre="Ángela Núñez último antiguo", rtn="PWA-UNICODE")
        invoice = Factura.objects.bulk_create([Factura(empresa=company, cliente=target,
            fecha_emision=date(2020, 1, 1), total=Decimal("2"))])[0]
        Factura.objects.bulk_create([Factura(empresa=company, cliente=self.clients[company.slug],
            fecha_emision=date(2026, 12, 2)) for _ in range(75)])
        for query, expected in (("NUNEZ angela", 1), ("angela missing", 0), ("PWA-UNICODE", 0)):
            response, _ = self.passive(lambda: self.response(panel="invoices", search=query))
            data = self.payload(response, company, "invoices")
            self.assertEqual(data["total"], expected)
            if expected:
                self.assertIn(reverse("ver_factura", args=[company.slug, invoice.pk]), data["html"])

    def test_closed_queries_reject_extra_scope_malformed_and_duplicate_values(self):
        vectors = [("unknown", {}), ("products", {"empresa_id": self.external.pk}),
            ("contacts", {"q": "unoffered search"}), ("invoices", {"page": 0}),
            ("invoices", {"page_size": 51}), ("invoices", {"q": "x" * 201}),
            ("invoices", {"page": [1, 2]})]
        for panel, query in vectors:
            with self.subTest(panel=panel, query=query):
                response, _ = self.passive(lambda: self.response(panel=panel, query=query))
                self.assertEqual(response.status_code, 400)
        for header in ("%ZZ", "%FF", "%00", "x" * 3073, "x" * 201):
            with self.subTest(header=header[:20]):
                response, _ = self.passive(lambda: self.response(panel="invoices", header=header))
                self.assertEqual(response.status_code, 400)

    def test_original_entry_guards_precede_panel_data_access(self):
        for actor in (AnonymousUser(), self.actors["empty"]):
            response, queries = self.passive(lambda: self.response(actor=actor))
            self.assertIn(response.status_code, (302, 403))
            self.assertFalse(any('FROM "facturacion_producto"' in query["sql"] for query in queries))
        outsider = Usuario.objects.create_user(username="pwa-outsider", password="synthetic-only",
            empresa=self.external, rol_sistema=self.actors["doctor"].rol_sistema)
        response, _ = self.passive(lambda: self.response(actor=outsider))
        self.assertEqual(response.status_code, 403)
        with patch.object(views, "_proteger_agenda_mobile", return_value=HttpResponse(status=403)), \
                patch.object(views, "_empresa_origen_agenda_mobile", side_effect=AssertionError("Source resolved after denial")):
            self.assertEqual(self.response().status_code, 403)

    def test_limited_role_cannot_export_patient_contacts_or_private_directory(self):
        response, _ = self.passive(lambda: self.response(actor="limited", panel="patients"))
        self.assertIn(response.status_code, (200, 403))
        if response.status_code == 200:
            self.assertEqual(self.payload(response, self.company, "patients")["patients"], [])
        response, _ = self.passive(lambda: self.response(actor="limited", panel="contacts"))
        self.assertIn(response.status_code, (200, 403))
        if response.status_code == 200:
            self.assertEqual(self.payload(response, self.company, "contacts")["contacts"], [])

    def test_readonly_editor_contacts_are_not_a_new_export_surface(self):
        for company in self.companies.values():
            response, _ = self.passive(lambda: self.response(company, actor="readonly", panel="contacts"))
            self.assertEqual(response.status_code, 403)
            for panel in ("invoices", "inventory"):
                response, _ = self.passive(lambda: self.response(company, actor="readonly", panel=panel))
                data = self.payload(response, company, panel)
                if panel == "inventory":
                    self.assertEqual(data["inventory_edit_urls"], {})

    def test_servicios_doctor_uses_original_hospital_contacts_without_financial_grants(self):
        company = self.companies["serviciosmedicos"]
        response, _ = self.passive(lambda: self.response(company, actor="doctor", panel="contacts"))
        contacts = self.payload(response, company, "contacts")["contacts"]
        expected = set(Paciente.objects.filter(empresa=self.company, activo=True).values_list("pk", flat=True))
        self.assertEqual({contact["id"] for contact in contacts}, expected)
        self.assertNotIn(self.patients["serviciosmedicos"].pk, {contact["id"] for contact in contacts})
        for panel in ("invoices", "inventory"):
            response, _ = self.passive(lambda: self.response(company, actor="doctor", panel=panel))
            self.assertEqual(response.status_code, 403)

    def test_real_pc_agenda_preserves_full_contacts_and_options_while_app_defers(self):
        extra = Paciente.objects.create(empresa=self.company, nombre="Second PC contact synthetic",
            expediente_codigo="PWA-PC-SECOND", identidad="PWA-PC-SECOND")
        self.client.force_login(self.actors["admin"])
        response = self.client.get(reverse("agenda_citas", args=[self.company.slug]))
        self.assertEqual(response.status_code, 200)
        # The original PC GET still performs its original shared-patient sync.
        expected = set(Paciente.objects.filter(empresa=self.company, activo=True).values_list("pk", flat=True))
        self.assertTrue({self.patients[self.company.slug].pk, extra.pk} <= expected)
        self.assertEqual({patient["id"] for patient in response.context["pacientes_busqueda"]}, expected)
        options = {patient.pk for patient in response.context["form"].fields["paciente"].queryset}
        self.assertEqual(options, expected)
        self.assertFalse(response.context.get("pwa_lazy_panels", False))
        app = self.client.get(reverse("agenda_mobile", args=[self.company.slug]))
        self.assertEqual(app.status_code, 200)
        self.assertTrue(app.context["pwa_lazy_panels"])
        self.assertEqual(app.context["pacientes_busqueda"], [])
        app_options = list(app.context["form"].fields["paciente"].queryset)
        self.assertEqual(app_options, [])

    def test_post_cannot_turn_into_read_panel_or_skip_original_form_validation(self):
        response = self.response(panel="products", method="post")
        self.assertEqual(response.status_code, 405)
        with patch.object(views, "_asegurar_pacientes_empresas_clinicas"), \
                patch.object(views, "_formulario_agenda", side_effect=RuntimeError("original POST form reached")):
            with self.assertRaisesRegex(RuntimeError, "original POST form reached"):
                request = self.request(panel=None, method="post")
                views.agenda_mobile(request, self.company.slug)
