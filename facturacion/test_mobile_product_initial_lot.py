"""APP product plus first-lot regressions; synthetic database and media only.

The current active inventory service is authoritative. A checkout that does
not include that service must refuse the optional combined operation rather
than manufacture an alternative stock implementation for these tests.
"""
from decimal import Decimal
from unittest import skipUnless
from unittest.mock import patch
from uuid import uuid4

from django.core.exceptions import ValidationError
from django.core.files.storage import storages
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from core.models import UsuarioEmpresaPermiso
from . import test_mobile_product_management as product_fixture
from . import views
from . import models as billing_models
from .models import (
    BodegaInventario, ExistenciaLoteBodega, InventarioProducto, LoteInventario,
    MovimientoInventario, MovimientoLoteBodega, Producto, Proveedor,
)


HAS_CANONICAL_INITIAL_LOT = callable(getattr(views, "_crear_lote_con_movimiento_inicial", None))
HAS_INVENTORY_STAGES = hasattr(billing_models, "CorteInventario") and callable(getattr(views, "etapa_actual_inventario", None))


@override_settings(
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    STORAGES={
        "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    },
)
class MobileProductInitialLotBase(TestCase):
    """Fixture only: deliberately no test methods to inflate discovery."""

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
        cls.proveedores = {
            slug: Proveedor.objects.create(empresa=company, nombre=f"Proveedor inicial sintético {slug}")
            for slug, company in cls.empresas.items()
        }
        cls.proveedor_externo = Proveedor.objects.create(empresa=cls.externa, nombre="Proveedor inicial externo sintético")

    def grant_combined(self):
        return self.role(
            puede_crear_productos=True, puede_inventario=True, puede_crear_lotes=True,
            usa_permisos_clinicos_v2=True, usa_permisos_acciones_v3=True,
        )

    def product_data(self, company=None, **updates):
        body = self.data(company=company, **updates)
        for name in body:
            if name.startswith("stock_bodega_"):
                body[name] = "0"
        body["lote_inicial"] = ""
        body["vencimiento_lote_inicial"] = ""
        # These two are original dynamic fields; absent form variants must not
        # receive invented fields merely because the fixture has old builders.
        from .forms import ProductoForm
        form = ProductoForm(empresa=company or self.empresa)
        return {name: value for name, value in body.items()
                if name in form.fields or name in {"app", "csrfmiddlewaretoken"}}

    @staticmethod
    def image():
        raw = b"GIF89a\x01\x00\x01\x00\x80\x00\x00\x00\x00\x00\xff\xff\xff!\xf9\x04\x01\x00\x00\x00\x00,\x00\x00\x00\x00\x01\x00\x01\x00\x00\x02\x02D\x01\x00;"
        return SimpleUploadedFile("initial-synthetic.gif", raw, content_type="image/gif")

    def created_product(self, company=None):
        company = company or self.empresa
        return Producto.objects.get(empresa=company, codigo=f"MPM-NEW-{company.pk}")

    def assert_original_denial(self, response, company=None):
        company = company or self.empresa
        self.assertIn(response.status_code, {200, 302, 403, 404})
        if response.status_code == 302:
            # Existing middleware uses a dashboard redirect to deny writes;
            # never mistake that response for the product success redirect.
            self.assertEqual(response["Location"], reverse("dashboard", kwargs={"slug": company.slug}))
        elif response.status_code == 200:
            product_form = response.context["form"]
            lot_form = getattr(product_form, "mobile_initial_lot_form", None)
            self.assertTrue(product_form.errors or (lot_form is not None and lot_form.errors))

    def combined_data(self, company=None, **updates):
        company = company or self.empresa
        body = self.product_data(company)
        body.update({
            "app_initial_lot": "1",
            "initial_lot-numero_lote": "INITIAL-QA-001",
            "initial_lot-fecha_vencimiento": "2027-08-31",
            "initial_lot-fecha_vencimiento_rapida": "",
            "initial_lot-bodega": str(self.bodegas[company.slug][0].pk),
            "initial_lot-cantidad": "7.25",
            "initial_lot-proveedor": str(self.proveedores[company.slug].pk),
            "initial_lot-observacion": "Primer lote sintético desde producto",
            "initial_lot-etapa_solicitud": "0",
        })
        body.update(updates)
        return body

    def assert_ledgers(self, company, product, *, quantity=Decimal("7.25"), warehouse=None):
        warehouse = warehouse or self.bodegas[company.slug][0]
        lots = LoteInventario.objects.filter(empresa=company, producto=product)
        self.assertEqual(lots.count(), 1)
        lot = lots.get()
        self.assertEqual(lot.proveedor_id, self.proveedores[company.slug].pk)
        balance = ExistenciaLoteBodega.objects.get(empresa=company, lote=lot, bodega=warehouse)
        self.assertEqual(balance.cantidad, quantity)
        inventory = InventarioProducto.objects.get(empresa=company, producto=product)
        self.assertEqual(inventory.existencias, quantity)
        lot_movements = MovimientoLoteBodega.objects.filter(empresa=company, lote=lot)
        total_movements = MovimientoInventario.objects.filter(empresa=company, producto=product)
        self.assertEqual(lot_movements.count(), 1)
        self.assertEqual(total_movements.count(), 1)
        for movement in (lot_movements.get(), total_movements.get()):
            self.assertEqual(movement.tipo, "entrada")
            self.assertEqual(movement.usuario_id, self.usuario.pk)
            self.assertEqual(movement.bodega_id, warehouse.pk)
            self.assertEqual(movement.cantidad, quantity)
            self.assertEqual(movement.existencia_anterior, Decimal("0"))
            self.assertEqual(movement.existencia_resultante, quantity)
        return lot


class MobileProductInitialLotCompatibilityTests(MobileProductInitialLotBase):
    def test_optional_off_keeps_original_product_creation_for_all_four(self):
        self.role(puede_crear_productos=True)
        for company in self.empresas.values():
            with self.subTest(company=company.slug), patch.object(
                views, "_aplicar_distribucion_bodegas_producto",
                wraps=views._aplicar_distribucion_bodegas_producto,
            ) as original_distribution:
                response = self.client.post(self.url(company=company), self.product_data(company))
                self.assertEqual(response.status_code, 302)
                product = self.created_product(company)
                original_distribution.assert_called_once()
                self.assertFalse(LoteInventario.objects.filter(producto=product).exists())
                self.assertFalse(MovimientoInventario.objects.filter(producto=product).exists())

    def test_missing_original_permissions_block_combined_before_product_or_photo_save(self):
        for grants in (
            {"puede_crear_productos": True},
            {"puede_crear_productos": True, "puede_inventario": True},
            {"puede_inventario": True, "puede_crear_lotes": True},
        ):
            self.role(usa_permisos_clinicos_v2=True, usa_permisos_acciones_v3=True, **grants)
            before = self.snapshot()
            with self.subTest(grants=grants), patch.object(Producto, "save", side_effect=AssertionError("Unauthorized product save")), patch.object(
                storages["default"], "save", side_effect=AssertionError("Unauthorized photo save"),
            ) as photo:
                response = self.client.post(self.url(), {**self.combined_data(), "foto": self.image()})
            self.assert_original_denial(response)
            self.assertEqual(self.snapshot(), before)
            photo.assert_not_called()

    def test_editor_does_not_accept_first_lot_fields(self):
        self.role(puede_crear_productos=True, puede_editar_productos=True, puede_inventario=True, puede_crear_lotes=True)
        before = self.snapshot()
        response = self.client.post(self.url("edit"), self.combined_data())
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.snapshot(), before)

    def test_pc_and_external_company_keep_original_template(self):
        for target in (self.url(mobile=False), self.url(company=self.externa)):
            response = self.client.get(target)
            self.assertEqual(response.status_code, 200)
            self.assertTemplateUsed(response, "facturacion/crear_producto.html")
            self.assertNotContains(response, 'name="app_initial_lot"')
            self.assertNotContains(response, "initial_lot-bodega")

    def test_read_only_inventory_role_cannot_register_product_with_initial_lot(self):
        self.role(
            puede_crear_productos=True, puede_inventario=True, puede_crear_lotes=True,
            usa_permisos_clinicos_v2=True, usa_permisos_acciones_v3=True,
            solo_lectura_inventario=True,
        )
        before = self.snapshot()
        with patch.object(Producto, "save", side_effect=AssertionError("Read-only account must not save")):
            response = self.client.post(self.url(), self.combined_data())
        self.assert_original_denial(response)
        self.assertEqual(self.snapshot(), before)

    def test_missing_canonical_runtime_denies_instead_of_using_legacy_distribution(self):
        self.grant_combined()
        before = self.snapshot()
        with patch.object(views, "_crear_lote_con_movimiento_inicial", None, create=True), patch.object(
            views, "_aplicar_distribucion_bodegas_producto", side_effect=AssertionError("Fallback stock implementation forbidden"),
        ):
            response = self.client.post(self.url(), self.combined_data())
        self.assert_original_denial(response)
        self.assertEqual(self.snapshot(), before)

    @skipUnless(HAS_CANONICAL_INITIAL_LOT, "Requires the original lot form/service capability")
    def test_nojs_unmarked_lot_draft_is_not_discarded_or_saved_as_catalog_only(self):
        self.grant_combined()
        body = self.combined_data()
        del body["app_initial_lot"]
        before = self.snapshot()
        with patch.object(Producto, "save", side_effect=AssertionError("Unconfirmed first-lot draft must not save product")), patch.object(
            storages["default"], "save", side_effect=AssertionError("Unconfirmed first-lot draft must not save photo"),
        ):
            response = self.client.post(self.url(), {**body, "foto": self.image()})
        self.assertEqual(response.status_code, 200)
        form = response.context["form"]
        self.assertTrue(form.non_field_errors())
        self.assertFalse(form.mobile_initial_lot_selected)
        self.assertTrue(form.mobile_initial_lot_form.is_bound)
        for name, value in body.items():
            if name.startswith("initial_lot-"):
                self.assertEqual(form.mobile_initial_lot_form.data[name], value)
        self.assertEqual(self.snapshot(), before)

    def test_empty_unmarked_lot_fields_and_hidden_epoch_keep_catalog_only_creation(self):
        self.grant_combined()
        body = self.combined_data()
        del body["app_initial_lot"]
        for name in body:
            if name.startswith("initial_lot-"):
                body[name] = "0" if name == "initial_lot-etapa_solicitud" else ""
        with patch.object(views, "_aplicar_distribucion_bodegas_producto", wraps=views._aplicar_distribucion_bodegas_producto) as distribution:
            response = self.client.post(self.url(), body)
        self.assertEqual(response.status_code, 302)
        distribution.assert_called_once()
        self.assertFalse(LoteInventario.objects.filter(producto=self.created_product()).exists())


@skipUnless(HAS_CANONICAL_INITIAL_LOT, "Requires the exact active canonical dual-ledger inventory service")
class MobileProductInitialLotAtomicIntegrationTests(MobileProductInitialLotBase):
    def create_stage(self, company):
        return billing_models.CorteInventario.objects.create(
            empresa=company, clave_idempotencia=uuid4(), referencia="QA-CORTE-INICIAL",
            fecha=self.NOW, usuario=self.usuario, usuario_nombre=self.usuario.username,
            motivo="Etapa sintética para verificar el primer lote", respaldo={},
        )

    def test_product_first_lot_and_both_ledgers_saved_once_for_four_companies(self):
        self.grant_combined()
        for company in self.empresas.values():
            with self.subTest(company=company.slug), patch.object(
                views, "_aplicar_distribucion_bodegas_producto", side_effect=AssertionError("Double original stock distribution"),
            ), patch.object(views, "_crear_lote_con_movimiento_inicial", wraps=views._crear_lote_con_movimiento_inicial) as canonical:
                response = self.client.post(self.url(company=company), self.combined_data(company))
                self.assertEqual(response.status_code, 302)
                canonical.assert_called_once()
                product = self.created_product(company)
                lot = self.assert_ledgers(company, product)
                self.assertEqual(lot.numero_lote, "INITIAL-QA-001")
                self.assertEqual(str(lot.fecha_vencimiento), "2027-08-31")

    def test_disabled_legacy_fields_may_be_omitted_without_resetting_existing_inventory(self):
        self.grant_combined()
        existing_balances = list(ExistenciaLoteBodega.objects.order_by("pk").values())
        existing_totals = list(InventarioProducto.objects.order_by("pk").values())
        body = {name: value for name, value in self.combined_data().items()
                if not name.startswith("stock_bodega_")
                and name not in {"lote_inicial", "vencimiento_lote_inicial"}}
        with patch.object(views, "_aplicar_distribucion_bodegas_producto", side_effect=AssertionError("Legacy distribution forbidden in combined mode")):
            response = self.client.post(self.url(), body)
        self.assertEqual(response.status_code, 302)
        self.assert_ledgers(self.empresa, self.created_product())
        self.assertEqual(list(ExistenciaLoteBodega.objects.filter(pk__in=[row["id"] for row in existing_balances]).order_by("pk").values()), existing_balances)
        self.assertEqual(list(InventarioProducto.objects.filter(pk__in=[row["id"] for row in existing_totals]).order_by("pk").values()), existing_totals)

    def test_optional_initial_lot_fields_are_preserved_on_invalid_product(self):
        self.grant_combined()
        body = self.combined_data(nombre="")
        before = self.snapshot()
        response = self.client.post(self.url(), body)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["form"].errors)
        lot_form = response.context["form"].mobile_initial_lot_form
        for name, value in body.items():
            if name.startswith("initial_lot-"):
                self.assertEqual(lot_form.data[name], value)
        self.assertEqual(self.snapshot(), before)

    def test_invalid_lot_blocks_product_and_photo_before_any_save(self):
        self.grant_combined()
        invalid_values = (
            {"initial_lot-numero_lote": ""},
            {"initial_lot-numero_lote": "L" * 81},
            {"initial_lot-fecha_vencimiento": ""},
            {"initial_lot-fecha_vencimiento": "2027-02-31"},
            {"initial_lot-cantidad": "0"},
            {"initial_lot-cantidad": "-1"},
            {"initial_lot-cantidad": "NaN"},
            {"initial_lot-cantidad": "Infinity"},
            {"initial_lot-cantidad": "10000000000.00"},
            {"initial_lot-cantidad": "1.001"},
        )
        for values in invalid_values:
            before = self.snapshot()
            with self.subTest(values=values), patch.object(Producto, "save", side_effect=AssertionError("Product must not save before lot validation")), patch.object(
                storages["default"], "save", side_effect=AssertionError("Photo must not save before lot validation"),
            ) as photo:
                response = self.client.post(self.url(), {**self.combined_data(**values), "foto": self.image()})
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.context["form"].mobile_initial_lot_form.errors)
            self.assertEqual(self.snapshot(), before)
            photo.assert_not_called()

    def test_service_inactive_or_non_inventory_product_cannot_create_lot(self):
        self.grant_combined()
        for updates in (
            {"tipo_item": "servicio", "controla_inventario": ""},
            {"controla_inventario": ""},
            {"activo": ""},
        ):
            before = self.snapshot()
            with self.subTest(updates=updates), patch.object(Producto, "save", side_effect=AssertionError("Invalid product type must not save")):
                response = self.client.post(self.url(), self.combined_data(**updates))
            self.assertEqual(response.status_code, 200)
            self.assertEqual(self.snapshot(), before)

    def test_foreign_and_inactive_warehouse_or_provider_are_rejected_without_saves(self):
        self.grant_combined()
        inactive_warehouse = BodegaInventario.objects.create(empresa=self.empresa, nombre="QA Inactiva", activa=False)
        inactive_provider = Proveedor.objects.create(empresa=self.empresa, nombre="QA Proveedor inactivo", activo=False)
        for name, value in (
            ("initial_lot-bodega", str(self.bodega_externa.pk)),
            ("initial_lot-bodega", str(inactive_warehouse.pk)),
            ("initial_lot-proveedor", str(self.proveedor_externo.pk)),
            ("initial_lot-proveedor", str(inactive_provider.pk)),
        ):
            before = self.snapshot()
            with self.subTest(name=name, value=value), patch.object(Producto, "save", side_effect=AssertionError("Foreign relation must not save")):
                response = self.client.post(self.url(), self.combined_data(**{name: value}))
            self.assertIn(response.status_code, {200, 403, 404})
            self.assertEqual(self.snapshot(), before)

    def test_mixed_legacy_stock_and_combined_lot_inputs_cannot_double_count(self):
        self.grant_combined()
        body = self.combined_data()
        field = next(name for name in body if name.startswith("stock_bodega_"))
        for updates in ({field: "7.25"}, {"lote_inicial": "SECOND-LOT"}, {"vencimiento_lote_inicial": "2027-08-31"}):
            before = self.snapshot()
            with self.subTest(updates=updates), patch.object(Producto, "save", side_effect=AssertionError("Mixed stock modes must not save")):
                response = self.client.post(self.url(), {**body, **updates})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(self.snapshot(), before)

    def test_duplicate_prefixed_fields_are_rejected_before_any_mutation(self):
        self.grant_combined()
        body = self.combined_data(**{"initial_lot-cantidad": ["7.25", "20"]})
        before = self.snapshot()
        response = self.client.post(self.url(), body)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.snapshot(), before)

    def test_missing_or_forged_stage_token_blocks_product_before_save(self):
        self.grant_combined()
        for value in (None, "999999999"):
            body = self.combined_data()
            if value is None:
                del body["initial_lot-etapa_solicitud"]
            else:
                body["initial_lot-etapa_solicitud"] = value
            before = self.snapshot()
            with self.subTest(token=value), patch.object(Producto, "save", side_effect=AssertionError("Unreviewed inventory stage must not save")):
                response = self.client.post(self.url(), body)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(self.snapshot(), before)

    @skipUnless(HAS_INVENTORY_STAGES, "Inventory stages must be verified against the exact active model/service")
    def test_medical_spa_stale_stage_is_rejected_without_product_or_photo_save(self):
        self.grant_combined()
        company = self.empresas["medical_spa"]
        body = self.combined_data(company)
        self.create_stage(company)
        before = self.snapshot()
        with patch.object(Producto, "save", side_effect=AssertionError("Stale stage must not save product")), patch.object(
            storages["default"], "save", side_effect=AssertionError("Stale stage must not save photo"),
        ):
            response = self.client.post(self.url(company=company), {**body, "foto": self.image()})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.snapshot(), before)

    @skipUnless(HAS_INVENTORY_STAGES, "Inventory stages must be verified against the exact active model/service")
    def test_medical_spa_current_stage_and_optional_cost_use_canonical_ledgers(self):
        self.grant_combined()
        company = self.empresas["medical_spa"]
        stage = self.create_stage(company)
        body = self.combined_data(company, **{
            "initial_lot-etapa_solicitud": str(stage.pk),
            "initial_lot-costo_unitario": "12.5000",
        })
        response = self.client.post(self.url(company=company), body)
        self.assertEqual(response.status_code, 302)
        product = self.created_product(company)
        lot = self.assert_ledgers(company, product)
        self.assertEqual(MovimientoLoteBodega.objects.get(lote=lot).corte_inventario_id, stage.pk)
        general = MovimientoInventario.objects.get(producto=product)
        self.assertEqual(general.corte_inventario_id, stage.pk)
        self.assertEqual(general.valor_contable, Decimal("90.63"))

    def test_failure_after_first_ledger_rolls_back_product_lot_and_every_db_change(self):
        self.grant_combined()
        before = self.snapshot()
        with patch.object(views, "_registrar_movimiento_inventario", side_effect=ValidationError({"cantidad": "Fallo sintético del segundo kardex"})), patch.object(
            views, "_registrar_movimiento_lote_bodega", wraps=views._registrar_movimiento_lote_bodega,
        ) as lot_ledger:
            response = self.client.post(self.url(), self.combined_data())
        self.assertEqual(response.status_code, 200)
        lot_ledger.assert_called_once()
        self.assertEqual(self.snapshot(), before)

    def test_company_specific_role_override_cannot_authorize_another_company(self):
        self.role(puede_crear_productos=True)
        from core.models import RolSistema
        granted = RolSistema.objects.create(
            nombre="Initial lot company role", codigo="initial-lot-company-role",
            activo=True, es_rol_clinico=True, usa_permisos_clinicos_granulares=True,
            usa_permisos_clinicos_v2=True, usa_permisos_acciones_v3=True,
            puede_crear_productos=True, puede_inventario=True, puede_crear_lotes=True,
        )
        UsuarioEmpresaPermiso.objects.create(usuario=self.usuario, empresa=self.empresa, rol_sistema=granted)
        response = self.client.post(self.url(), self.combined_data())
        self.assertEqual(response.status_code, 302)
        self.assert_ledgers(self.empresa, self.created_product())
        other = self.empresas["medical_spa"]
        before = self.snapshot()
        response = self.client.post(self.url(company=other), self.combined_data(other))
        self.assert_original_denial(response, other)
        self.assertEqual(self.snapshot(), before)

    def test_legacy_inventory_role_keeps_original_lot_permission_mapping(self):
        self.role(puede_crear_productos=True, puede_inventario=True)
        response = self.client.post(self.url(), self.combined_data())
        self.assertEqual(response.status_code, 302)
        self.assert_ledgers(self.empresa, self.created_product())
