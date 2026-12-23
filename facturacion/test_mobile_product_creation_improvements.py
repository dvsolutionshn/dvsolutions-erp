"""Synthetic read-only checks for the clinic APP product editor presentation.

The existing product suite owns save/distribution rules. These checks exercise
only original guarded GETs, invalid POSTs and the new inventory projection;
there are no live accounts, transports, purchases or stock operations.
"""
from datetime import date
from decimal import Decimal
from unittest.mock import patch

from django.db import connection, reset_queries
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext

from . import test_mobile_product_management as product_fixture
from .forms import ProductoForm
from .mobile_product_management import _contexto_lotes_producto_app
from .models import BodegaInventario, ExistenciaLoteBodega, LoteInventario, Producto


@override_settings(
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    STORAGES={
        "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    },
)
class MobileProductCreationPresentationTests(TestCase):
    # Reuse data builders, not the TestCase subclass: inherited test methods
    # would silently rerun the entire CRUD suite and inflate the case count.
    SLUGS = product_fixture.MobileProductManagementIntegrationTests.SLUGS
    NOW = product_fixture.MobileProductManagementIntegrationTests.NOW
    ROUTES = product_fixture.MobileProductManagementIntegrationTests.ROUTES
    setUp = product_fixture.MobileProductManagementIntegrationTests.setUp
    url = product_fixture.MobileProductManagementIntegrationTests.url
    data = product_fixture.MobileProductManagementIntegrationTests.data
    role = product_fixture.MobileProductManagementIntegrationTests.role
    snapshot = product_fixture.MobileProductManagementIntegrationTests.snapshot
    no_writes = product_fixture.MobileProductManagementIntegrationTests.no_writes
    immutable = product_fixture.MobileProductManagementIntegrationTests.immutable
    request = product_fixture.MobileProductManagementIntegrationTests.request
    assert_app_form = product_fixture.MobileProductManagementIntegrationTests.assert_app_form

    @classmethod
    def setUpTestData(cls):
        product_fixture.MobileProductManagementIntegrationTests.setUpTestData.__func__(cls)
        cls.servicios = {
            slug: Producto.objects.create(
                empresa=company, nombre=f"Servicio sintético {slug}",
                codigo=f"SERVICE-{index}", tipo_item="servicio", unidad_medida="hora",
                controla_inventario=False, precio=Decimal("100.00"),
            )
            for index, (slug, company) in enumerate(cls.empresas.items(), 1)
        }

    def markup(self, response):
        return product_fixture._ProductManagementMarkup(response.content.decode())

    def unit_wrapper(self, response):
        return next(attrs for _tag, attrs in self.markup(response).nodes
                    if attrs.get("data-operation-field") == "unidad_medida")

    def inventory_projection(self, company=None, product=None):
        company = company or self.empresa
        product = product or self.productos[company.slug]
        request = self.request("edit", company, product)
        before = self.snapshot()
        reset_queries()
        with CaptureQueriesContext(connection) as captured:
            result = _contexto_lotes_producto_app(request, company, {"id": product.pk})
        self.no_writes(captured)
        self.assertEqual(self.snapshot(), before)
        return result

    def test_camera_is_explicit_button_for_all_four_companies(self):
        for company in self.empresas.values():
            with self.subTest(company=company.slug):
                response = self.immutable(company=company)
                self.assert_app_form(response)
                nodes = self.markup(response).nodes
                buttons = [attrs for tag, attrs in nodes
                           if tag == "button" and "data-product-camera-open" in attrs]
                self.assertEqual(len(buttons), 1)
                self.assertEqual(buttons[0].get("type"), "button")
                self.assertNotIn("name", buttons[0])
                panels = [attrs for _tag, attrs in nodes if "data-product-camera-panel" in attrs]
                self.assertEqual(len(panels), 1)
                self.assertIn("hidden", panels[0])
                videos = [attrs for tag, attrs in nodes if tag == "video"]
                self.assertEqual(len(videos), 1)
                self.assertIn("playsinline", videos[0])
                self.assertNotIn("src", videos[0])

    def test_scanner_does_not_add_named_fields_or_external_scripts(self):
        for company in self.empresas.values():
            response = self.immutable(company=company)
            nodes = self.markup(response).nodes
            names = {attrs["name"] for tag, attrs in nodes
                     if tag in {"input", "select", "textarea"}
                     and attrs.get("name") and attrs.get("_form") == "mobileProductForm"}
            self.assertEqual(names, set(response.context["form"].fields) | {"app", "csrfmiddlewaretoken"})
            form = next(attrs for tag, attrs in nodes if tag == "form" and attrs.get("id") == "mobileProductForm")
            self.assertTrue(form["data-product-scanner-src"].startswith("/static/"))
            self.assertNotIn("://", form["data-product-scanner-src"])
            sources = [attrs["src"] for tag, attrs in nodes if tag == "script" and attrs.get("src")]
            self.assertTrue(any("mobile_product_scanner.js" in source for source in sources))
            self.assertFalse(any("://" in source or source.startswith("//") for source in sources))

    def test_product_keeps_unit_visible_and_original_control_enabled(self):
        response = self.immutable()
        self.assertNotIn("hidden", self.unit_wrapper(response))
        field = response.context["form"].fields["unidad_medida"]
        self.assertTrue(field.required)
        self.assertFalse(field.disabled)

    def test_service_hides_unit_without_losing_original_stored_value(self):
        for company in self.empresas.values():
            response = self.client.get(self.url("edit", company, self.servicios[company.slug]))
            self.assert_app_form(response)
            self.assertIn("hidden", self.unit_wrapper(response))
            form = response.context["form"]
            self.assertEqual(form["unidad_medida"].value(), "hora")
            self.assertTrue(form.fields["unidad_medida"].required)
            self.assertFalse(form.fields["unidad_medida"].disabled)
            self.assertFalse(form.fields["unidad_medida"].widget.is_hidden)

    def test_invalid_service_retains_all_original_fields_and_values(self):
        for company in self.empresas.values():
            body = self.data(company, nombre="", tipo_item="servicio", controla_inventario="", unidad_medida="servicio")
            for key in body:
                if key.startswith("stock_bodega_"):
                    body[key] = "0"
            response = self.immutable(company=company, method="post", data=body)
            self.assert_app_form(response, True)
            self.assertIn("hidden", self.unit_wrapper(response))
            for name, value in body.items():
                self.assertEqual(response.context["form"].data[name], value)

    def test_invalid_unit_is_visible_for_correction_even_for_service(self):
        body = self.data(nombre="", tipo_item="servicio", controla_inventario="", unidad_medida="not-a-unit")
        response = self.immutable(method="post", data=body)
        self.assertIn("unidad_medida", response.context["form"].errors)
        self.assertNotIn("hidden", self.unit_wrapper(response))

    def test_mobile_help_distinguishes_general_dates_from_lot_expiry(self):
        response = self.immutable()
        content = response.content.decode().lower()
        self.assertIn("crm", content)
        self.assertIn("lote", content)
        self.assertIn("farmacéutico", content)
        self.assertIn("principio", content)
        self.assertIn("vencimiento", content)
        form = response.context["form"]
        reference = ProductoForm(empresa=self.empresa)
        for name in ("fecha_referencia", "fecha_alerta", "nota_fecha", "alerta_vencimiento_dias"):
            self.assertEqual(form.fields[name].required, reference.fields[name].required)
            self.assertEqual(type(form.fields[name]), type(reference.fields[name]))

    def test_original_optional_profile_configuration_still_controls_presence(self):
        self.configs[self.empresa.slug].__class__.objects.filter(pk=self.configs[self.empresa.slug].pk).update(
            usa_inventario_farmaceutico=False,
        )
        response = self.immutable()
        self.assertNotIn("categoria_farmaceutica", response.context["form"].fields)
        self.assertNotIn("principio_activo", response.context["form"].fields)
        self.assertNotContains(response, 'data-product-section="perfil"')

    def test_product_permission_alone_does_not_disclose_lot_data(self):
        self.role(puede_editar_productos=True)
        response = self.immutable("edit")
        self.assertFalse(response.context["mobile_product_stock_visible"])
        self.assertEqual(response.context["mobile_product_lot_rows"], [])
        self.assertEqual(response.context["app_product_stock_entry_url"], "")
        self.assertNotContains(response, "MPM-OLD-1")

    def test_inventory_permission_checked_before_product_or_stock_query(self):
        self.role(puede_editar_productos=True)
        request = self.request("edit")
        with patch("facturacion.mobile_product_management.Producto.objects.filter", side_effect=AssertionError("Product query before permission")), patch(
            "facturacion.mobile_product_management.ExistenciaLoteBodega.objects.filter",
            side_effect=AssertionError("Lot query before permission"),
        ):
            result = _contexto_lotes_producto_app(request, self.empresa, {"id": self.producto.pk})
        self.assertFalse(result["mobile_product_stock_visible"])

    def test_four_companies_projection_lists_only_own_product_lots(self):
        self.role(puede_editar_productos=True, puede_inventario=True)
        for index, company in enumerate(self.empresas.values(), 1):
            result = self.inventory_projection(company)
            self.assertTrue(result["mobile_product_stock_visible"])
            rows = result["mobile_product_lot_rows"]
            self.assertEqual(len(rows), len(self.bodegas[company.slug]))
            self.assertEqual({row["numero"] for row in rows}, {f"MPM-OLD-{index}"})
            self.assertEqual({row["bodega"] for row in rows}, {warehouse.nombre for warehouse in self.bodegas[company.slug]})
            self.assertEqual(sum(row["cantidad"] for row in rows), Decimal(sum(range(1, len(rows) + 1))))
            self.assertIn(f"/{company.slug}/", result["app_product_stock_entry_url"])
            self.assertIn(f"producto={self.productos[company.slug].pk}", result["app_product_stock_entry_url"])

    def test_new_product_has_no_existing_lots_or_stock_entry_before_save(self):
        self.role(puede_crear_productos=True, puede_inventario=True)
        request = self.request()
        with patch("facturacion.mobile_product_management.Producto.objects.filter", side_effect=AssertionError("Unsaved product query")), patch(
            "facturacion.mobile_product_management.ExistenciaLoteBodega.objects.filter",
            side_effect=AssertionError("Unsaved product stock query"),
        ):
            result = _contexto_lotes_producto_app(request, self.empresa)
        self.assertTrue(result["mobile_product_stock_visible"])
        self.assertEqual(result["mobile_product_lot_rows"], [])
        self.assertEqual(result["app_product_stock_entry_url"], "")

    def test_inactive_service_and_foreign_product_never_disclose_lots(self):
        self.role(puede_editar_productos=True, puede_inventario=True)
        for product in (self.servicios[self.empresa.slug], self.producto_externo):
            self.assertFalse(self.inventory_projection(product=product)["mobile_product_stock_visible"])
        Producto.objects.filter(pk=self.producto.pk).update(activo=False)
        self.assertFalse(self.inventory_projection()["mobile_product_stock_visible"])

    def test_projection_uses_original_identity_not_mutated_bound_form(self):
        self.role(puede_editar_productos=True, puede_inventario=True)
        form = ProductoForm(self.data(product=self.producto, nombre="", tipo_item="servicio", controla_inventario=""),
                            instance=self.producto, empresa=self.empresa)
        self.assertFalse(form.is_valid())
        self.assertEqual(form.instance.tipo_item, "servicio")
        result = self.inventory_projection()
        self.assertTrue(result["mobile_product_stock_visible"])
        self.assertTrue(result["mobile_product_lot_rows"])
        self.assertEqual(Producto.objects.get(pk=self.producto.pk).tipo_item, "producto")

    def test_lot_projection_is_fefo_ordered_null_last_and_bounded(self):
        self.role(puede_editar_productos=True, puede_inventario=True)
        ExistenciaLoteBodega.objects.filter(lote__producto=self.producto).delete()
        for number in range(25):
            expiry = date(2027, 1, number + 1) if number < 24 else None
            lot = LoteInventario.objects.create(empresa=self.empresa, producto=self.producto,
                                                numero_lote=f"QA-LIMIT-{24-number:02d}", fecha_vencimiento=expiry)
            ExistenciaLoteBodega.objects.create(empresa=self.empresa, lote=lot,
                                               bodega=self.bodegas[self.empresa.slug][0], cantidad=Decimal("1"))
        result = self.inventory_projection()
        self.assertEqual(len(result["mobile_product_lot_rows"]), 20)
        self.assertTrue(result["mobile_product_lots_more"])
        expiries = [row["vencimiento"] for row in result["mobile_product_lot_rows"]]
        self.assertEqual(expiries, sorted(expiries))
        self.assertEqual(expiries[0], date(2027, 1, 1))

    def test_inactive_and_cross_company_relations_cannot_be_projected(self):
        self.role(puede_editar_productos=True, puede_inventario=True)
        original = ExistenciaLoteBodega.objects.filter(lote__producto=self.producto).first()
        warehouse = BodegaInventario.objects.create(empresa=self.empresa, nombre="QA Oculta", activa=False)
        lot = LoteInventario.objects.create(empresa=self.empresa, producto=self.producto, numero_lote="QA-HIDDEN-WAREHOUSE")
        ExistenciaLoteBodega.objects.create(empresa=self.empresa, lote=lot, bodega=warehouse, cantidad=Decimal("13"))
        foreign_lot = LoteInventario.objects.create(empresa=self.externa, producto=self.producto_externo, numero_lote="QA-FOREIGN-LOT")
        ExistenciaLoteBodega.objects.create(empresa=self.empresa, lote=foreign_lot,
                                           bodega=self.bodegas[self.empresa.slug][0], cantidad=Decimal("21"))
        ExistenciaLoteBodega.objects.filter(pk=original.pk).update(bodega=self.bodega_externa)
        result = self.inventory_projection()
        self.assertTrue(result["mobile_product_stock_visible"])
        self.assertNotIn("QA-HIDDEN-WAREHOUSE", {row["numero"] for row in result["mobile_product_lot_rows"]})
        self.assertNotIn("QA-FOREIGN-LOT", {row["numero"] for row in result["mobile_product_lot_rows"]})
        self.assertNotIn(self.bodega_externa.nombre, {row["bodega"] for row in result["mobile_product_lot_rows"]})

    def test_pc_and_outside_four_clinics_never_load_new_mobile_components(self):
        for target in (self.url(mobile=False), self.url(company=self.externa)):
            response = self.client.get(target)
            self.assertEqual(response.status_code, 200)
            self.assertTemplateUsed(response, "facturacion/crear_producto.html")
            self.assertNotContains(response, "data-product-camera-open")
            self.assertNotContains(response, "mobile_product_scanner.js")
            self.assertNotContains(response, "mobile_product_form.js")
