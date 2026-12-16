"""Synthetic native product form parity; no invoices, files or transports."""

from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.sessions.backends.db import SessionStore
from django.contrib.sessions.models import Session
from django.core.exceptions import PermissionDenied
from django.db import connection
from django.http import Http404
from django.test import RequestFactory, TestCase, override_settings
from django.test.utils import CaptureQueriesContext

from core.models import ConfiguracionAvanzadaEmpresa, Empresa, RegistroAuditoria, RolSistema, Usuario, UsuarioEmpresaPermiso
from facturacion import test_mobile_product_management as legacy
from facturacion.forms import ProductoForm
from facturacion.models import (
    BodegaInventario, CategoriaProductoFarmaceutico, ExistenciaLoteBodega,
    HistorialCostoRealProducto, InventarioProducto, LoteInventario, MovimientoLoteBodega,
    PerfilFarmaceuticoProducto, Producto, Proveedor, TipoImpuesto,
)

from . import auth, product_writes as writes
from .errors import APIError
from .write_forms import FormErrors


@override_settings(CLINICA_NATIVE_WRITES_ENABLED=True,
    STORAGES={"default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
              "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}})
class NativeProductWriteTests(TestCase):
    SLUGS = legacy.MobileProductManagementIntegrationTests.SLUGS
    NOW = legacy.MobileProductManagementIntegrationTests.NOW
    setUpTestData = classmethod(legacy.MobileProductManagementIntegrationTests.setUpTestData.__func__)

    def setUp(self):
        self.serial = 0
        clock = patch("django.utils.timezone.now", return_value=self.NOW)
        clock.start()
        self.addCleanup(clock.stop)
        mocked = patch.object(auth, "authenticate_request", side_effect=self.reauthenticate)
        mocked.start()
        self.addCleanup(mocked.stop)

    @staticmethod
    def reauthenticate(request):
        request.user = Usuario.objects.get(pk=request.user.pk)
        request.empresa_erp = Empresa.objects.get(pk=request.empresa_erp.pk)
        request.clinica_native_session = SessionStore(request.clinica_native_session.session_key)
        return request

    def request(self, slug="hospital_mia", actor=None):
        request = RequestFactory().get("/api/clinica/mobile/v1/products/form/")
        request.empresa_erp, request.user = self.empresas[slug], actor or self.usuario
        session = SessionStore()
        session.update({"clinica_audience": auth.AUDIENCE, "clinica_user": str(request.user.pk),
                        "clinica_company": request.empresa_erp.pk})
        session.save()
        request.clinica_native_session = session
        return request

    def actor(self, **flags):
        self.serial += 1
        role = RolSistema.objects.create(codigo=f"native-products-{self.serial}", nombre="Productos ficticios QA",
            es_rol_clinico=True, usa_permisos_clinicos_granulares=True,
            usa_permisos_clinicos_v2=True, usa_permisos_acciones_v3=True, **flags)
        user = Usuario.objects.create_user(username=f"native-products-{self.serial}", empresa=self.empresa, rol_sistema=role)
        user.empresas_acceso.add(*self.empresas.values())
        return user

    @staticmethod
    def fields(schema):
        return {field["name"]: field for section in schema["sections"] for field in section["fields"]}

    def payload(self, request, fields, product_id=None):
        schema = writes.prepare(request, product_id)
        return {"fields": fields, "revision": schema["revision"], "submission_key": schema["submission_key"]}

    def create_fields(self, slug="hospital_mia", **changes):
        data = {"nombre": "Producto nuevo ficticio", "codigo": f"NATIVE-PROD-{slug}",
            "tipo_item": "producto", "unidad_medida": "caja", "precio": "115.00",
            "costo_real_inventario": "12.3456", "controla_inventario": True, "activo": True,
            "impuesto_predeterminado": str(self.tax.pk), "categoria_farmaceutica": str(self.categorias[slug].pk),
            "principio_activo": "Principio ficticio", "requiere_receta": True}
        names = ProductoForm(empresa=self.empresas[slug], initialize_configuration=False).fields
        data = {name: value for name, value in data.items() if name in names}
        data.update(changes)
        return data

    @staticmethod
    def snapshot():
        return tuple(list(model.objects.order_by("pk").values()) for model in (
            Producto, ConfiguracionAvanzadaEmpresa, BodegaInventario, PerfilFarmaceuticoProducto,
            InventarioProducto, LoteInventario, ExistenciaLoteBodega, HistorialCostoRealProducto,
            MovimientoLoteBodega, RegistroAuditoria))

    def test_original_form_default_keeps_initializer_and_native_opt_out_never_creates_configuration(self):
        with patch.object(ConfiguracionAvanzadaEmpresa, "para_empresa", wraps=ConfiguracionAvanzadaEmpresa.para_empresa) as initialize:
            ProductoForm(empresa=self.empresa)
            initialize.assert_called_once_with(self.empresa)
            initialize.reset_mock()
            ConfiguracionAvanzadaEmpresa.objects.filter(empresa=self.empresa).delete()
            before = self.snapshot()
            ProductoForm(empresa=self.empresa, initialize_configuration=False)
            initialize.assert_not_called()
            self.assertEqual(self.snapshot(), before)

    def test_four_company_schemas_keep_original_dynamic_fields_without_any_business_write(self):
        before = self.snapshot()
        for slug in self.SLUGS:
            for product_id in (None, self.productos[slug].pk):
                request = self.request(slug)
                with CaptureQueriesContext(connection) as recorded:
                    schema = writes.prepare(request, product_id)
                self.assertEqual(schema["scope"], {"product_id": product_id})
                self.assertEqual(schema["resource_id"], product_id)
                names = self.fields(schema)
                original = ProductoForm(empresa=self.empresas[slug],
                    instance=self.productos[slug] if product_id else None, initialize_configuration=False)
                self.assertEqual(set(names), set(original.fields) - {"foto"})
                self.assertEqual(names["impuesto_predeterminado"]["lookup"], {"field": "impuesto_predeterminado"})
                self.assertFalse([row["sql"] for row in recorded if row["sql"].lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE"))
                    and any(table in row["sql"] for table in ("facturacion_", "core_configuracion", "core_registroauditoria"))])
        self.assertEqual(self.snapshot(), before)

    def test_creating_four_products_reuses_original_stock_cost_profile_and_exact_receipt(self):
        for slug in self.SLUGS:
            request, warehouse = self.request(slug), self.bodegas[slug][0]
            body = self.payload(request, self.create_fields(slug, **{f"stock_bodega_{warehouse.pk}": "4.50"}))
            result = writes.submit(request, body)
            count = MovimientoLoteBodega.objects.count()
            self.assertEqual(writes.submit(request, body), result)
            self.assertEqual(MovimientoLoteBodega.objects.count(), count)
            product = Producto.objects.get(pk=result["id"])
            self.assertEqual(product.empresa_id, self.empresas[slug].pk)
            self.assertEqual(product.costo_promedio, 0)
            self.assertEqual(product.inventario.existencias, Decimal("4.50"))
            self.assertEqual(product.perfil_farmaceutico.principio_activo, "Principio ficticio")
            if "costo_real_inventario" in self.create_fields(slug):
                cost = HistorialCostoRealProducto.objects.get(producto=product)
                self.assertEqual((cost.costo_anterior, cost.costo_nuevo, cost.usuario_id), (Decimal("0"), Decimal("12.3456"), self.usuario.pk))
            else:
                self.assertFalse(HistorialCostoRealProducto.objects.filter(producto=product).exists())
            self.assertNotIn("principio", str(Session.objects.get(session_key=request.clinica_native_session.session_key).get_decoded()))

    def test_omitted_edit_fields_preserve_photo_profile_flags_and_every_warehouse_stock(self):
        for slug in self.SLUGS:
            product = self.productos[slug]
            Producto.objects.filter(pk=product.pk).update(foto="productos/fotos/ficticia-preservada.png")
            before = list(ExistenciaLoteBodega.objects.filter(lote__producto=product).order_by("pk").values())
            old_profile = PerfilFarmaceuticoProducto.objects.filter(producto=product).values().get()
            old_profile.pop("fecha_actualizacion")
            request = self.request(slug)
            writes.submit(request, self.payload(request, {"nombre": "Sólo nombre ficticio"}, product.pk), product.pk)
            product.refresh_from_db()
            self.assertEqual(product.foto.name, "productos/fotos/ficticia-preservada.png")
            self.assertEqual(list(ExistenciaLoteBodega.objects.filter(lote__producto=product).order_by("pk").values()), before)
            new_profile = PerfilFarmaceuticoProducto.objects.filter(producto=product).values().get()
            new_profile.pop("fecha_actualizacion")
            self.assertEqual(new_profile, old_profile)
            self.assertEqual(product.precio, Decimal("115.00"))

    def test_product_editor_has_original_distribution_permission_without_granting_inventory_or_catalog(self):
        actor = self.actor(puede_editar_productos=True)
        request = self.request(actor=actor)
        self.assertEqual(writes.permissions(request), {"product_create": False, "product_edit": True})
        warehouse = self.bodegas["hospital_mia"][0]
        self.assertFalse(actor.tiene_permiso_erp("puede_inventario", self.empresa))
        self.assertFalse(actor.tiene_permiso_erp("puede_productos", self.empresa))
        writes.submit(request, self.payload(request, {f"stock_bodega_{warehouse.pk}": "5.00"}, self.producto.pk), self.producto.pk)
        self.assertEqual(sum(ExistenciaLoteBodega.objects.filter(lote__producto=self.producto, bodega=warehouse).values_list("cantidad", flat=True)), Decimal("5"))

    def test_create_only_role_does_not_acquire_editor_or_catalog_or_inventory(self):
        actor = self.actor(puede_crear_productos=True)
        request = self.request(actor=actor)
        self.assertEqual(writes.permissions(request), {"product_create": True, "product_edit": False})
        self.assertTrue(writes.prepare(request)["sections"])
        with self.assertRaises(PermissionDenied):
            writes.prepare(request, self.producto.pk)

    def test_default_off_readonly_inactive_or_external_company_never_gets_writer(self):
        request = self.request()
        with override_settings(CLINICA_NATIVE_WRITES_ENABLED=False):
            self.assertFalse(any(writes.permissions(request).values()))
        reader = self.actor(puede_crear_productos=True, puede_editar_productos=True, solo_lectura_inventario=True)
        self.assertFalse(any(writes.permissions(self.request(actor=reader)).values()))
        request.user = SimpleNamespace(is_authenticated=False)
        with self.assertNumQueries(0):
            self.assertFalse(any(writes.permissions(request).values()))
        request = self.request()
        request.empresa_erp = self.externa
        self.assertFalse(any(writes.permissions(request).values()))
        denied = RolSistema.objects.create(codigo="native-products-delegated-denied", nombre="Consulta delegada ficticia",
            es_rol_clinico=True, usa_permisos_clinicos_granulares=True, usa_permisos_clinicos_v2=True,
            usa_permisos_acciones_v3=True, puede_productos=True)
        UsuarioEmpresaPermiso.objects.create(usuario=self.usuario, empresa=self.empresas["medical_spa"], rol_sistema=denied)
        self.assertFalse(any(writes.permissions(self.request("medical_spa")).values()))
        self.assertTrue(all(writes.permissions(self.request()).values()))

    def test_options_keep_original_global_active_tax_and_only_own_active_category(self):
        inactive = TipoImpuesto.objects.create(nombre="Impuesto inactivo ficticio", porcentaje=0, activo=False)
        request = self.request()
        taxes = writes.options(request, "impuesto_predeterminado")
        self.assertIn(self.tax.pk, [row["id"] for row in taxes["data"]["items"]])
        self.assertNotIn(inactive.pk, [row["id"] for row in taxes["data"]["items"]])
        categories = writes.options(request, "categoria_farmaceutica")
        self.assertEqual([row["id"] for row in categories["data"]["items"]], [self.categorias["hospital_mia"].pk])
        with self.assertRaises(ValueError):
            writes.options(request, "impuesto_predeterminado", page_size=51)

    def test_stock_categories_or_tax_outside_original_form_scope_are_never_saved(self):
        request = self.request()
        for fields in ({f"stock_bodega_{self.bodega_externa.pk}": "2"},
                       {"categoria_farmaceutica": str(self.categoria_externa.pk)},
                       {"impuesto_predeterminado": "999999999"}, {"foto": "clear"},
                       {"costo_promedio": "0"}, {"permitir_venta_lotes_vencidos": True}):
            before = self.snapshot()
            with self.assertRaises(APIError):
                writes.submit(request, self.payload(request, fields, self.producto.pk), self.producto.pk)
            self.assertEqual(self.snapshot(), before)

    def test_foreign_product_and_foreign_profile_fail_before_form_or_stock_aggregate(self):
        request = self.request()
        with self.assertRaises(Http404):
            writes.prepare(request, self.producto_externo.pk)
        PerfilFarmaceuticoProducto.objects.filter(producto=self.producto).update(empresa=self.externa)
        before = self.snapshot()
        with patch.object(writes, "ProductoForm") as constructor:
            with self.assertRaises(PermissionDenied):
                writes.prepare(request, self.producto.pk)
            constructor.assert_not_called()
        self.assertEqual(self.snapshot(), before)

    def test_foreign_inventory_lot_supplier_or_warehouse_relations_are_not_repaired(self):
        request = self.request()
        inventory = InventarioProducto.objects.get(producto=self.producto)
        InventarioProducto.objects.filter(pk=inventory.pk).update(empresa=self.externa)
        with self.assertRaises(PermissionDenied):
            writes.prepare(request, self.producto.pk)
        InventarioProducto.objects.filter(pk=inventory.pk).update(empresa=self.empresa)
        row = ExistenciaLoteBodega.objects.filter(lote__producto=self.producto).first()
        ExistenciaLoteBodega.objects.filter(pk=row.pk).update(bodega=self.bodega_externa)
        before = self.snapshot()
        with self.assertRaises(PermissionDenied):
            writes.prepare(request, self.producto.pk)
        self.assertEqual(self.snapshot(), before)
        ExistenciaLoteBodega.objects.filter(pk=row.pk).update(bodega=row.bodega_id)
        lot = LoteInventario.objects.get(pk=row.lote_id)
        LoteInventario.objects.filter(pk=lot.pk).update(empresa=self.externa)
        with self.assertRaises(PermissionDenied):
            writes.prepare(request, self.producto.pk)
        LoteInventario.objects.filter(pk=lot.pk).update(empresa=self.empresa)
        provider = Proveedor.objects.create(empresa=self.externa, nombre="Proveedor ajeno ficticio")
        for supplier_id in (provider.pk, 987654321):
            try:
                LoteInventario.objects.filter(pk=lot.pk).update(proveedor_id=supplier_id)
                before = self.snapshot()
                with self.assertRaises(PermissionDenied):
                    writes.prepare(request, self.producto.pk)
                self.assertEqual(self.snapshot(), before)
            finally:
                LoteInventario.objects.filter(pk=lot.pk).update(proveedor_id=None)

    def test_negative_or_overflow_imported_stock_rejects_form_without_modification(self):
        row = ExistenciaLoteBodega.objects.filter(lote__producto=self.producto).first()
        for amount in (Decimal("-1"), Decimal("9999999999.99")):
            ExistenciaLoteBodega.objects.filter(pk=row.pk).update(cantidad=amount)
            before = self.snapshot()
            with self.assertRaises(APIError) as caught:
                writes.prepare(self.request(), self.producto.pk)
            self.assertEqual(caught.exception.code, "product_stock_unavailable")
            self.assertEqual(self.snapshot(), before)

    def test_original_service_and_duplicate_code_validation_remain_authoritative(self):
        request = self.request()
        for changes in ({"tipo_item": "servicio", "controla_inventario": True}, {"codigo": self.producto.codigo.lower()}):
            before = self.snapshot()
            with self.assertRaises(FormErrors):
                writes.submit(request, self.payload(request, self.create_fields(**changes)))
            self.assertEqual(self.snapshot(), before)

    def test_stock_revision_includes_zero_rows_inactive_warehouses_and_lot_flags(self):
        request = self.request()
        for change in ("stock", "lot", "warehouse", "config"):
            body = self.payload(request, {"nombre": "No sobrescribir ficticio"}, self.producto.pk)
            if change == "stock":
                row = ExistenciaLoteBodega.objects.filter(lote__producto=self.producto).first()
                ExistenciaLoteBodega.objects.filter(pk=row.pk).update(cantidad=Decimal("0"))
            elif change == "lot":
                LoteInventario.objects.filter(producto=self.producto).update(activo=False)
            elif change == "warehouse":
                BodegaInventario.objects.filter(pk=self.bodegas["hospital_mia"][0].pk).update(activa=False)
            else:
                ConfiguracionAvanzadaEmpresa.objects.filter(empresa=self.empresa).update(usa_inventario_farmaceutico=False)
            with self.assertRaises(APIError) as caught:
                writes.submit(request, body, self.producto.pk)
            self.assertEqual(caught.exception.code, "revision_conflict")

    def test_revision_visits_stock_rows_beyond_iterator_chunk_without_truncation(self):
        lot = LoteInventario.objects.get(producto=self.producto)
        warehouse = self.bodegas["hospital_mia"][0]
        for index in range(205):
            new_lot = LoteInventario.objects.create(empresa=self.empresa, producto=self.producto, numero_lote=f"NATIVE-CHUNK-{index}")
            ExistenciaLoteBodega.objects.create(empresa=self.empresa, bodega=warehouse, lote=new_lot, cantidad=0)
        request = self.request()
        body = self.payload(request, {"nombre": "No omitir cola ficticia"}, self.producto.pk)
        tail = ExistenciaLoteBodega.objects.filter(lote__producto=self.producto).latest("pk")
        ExistenciaLoteBodega.objects.filter(pk=tail.pk).update(cantidad=Decimal("1"))
        with self.assertRaises(APIError) as caught:
            writes.submit(request, body, self.producto.pk)
        self.assertEqual(caught.exception.code, "revision_conflict")

    def test_create_and_edit_never_prepare_or_rename_warehouses_and_missing_configuration_is_not_written(self):
        request = self.request()
        ConfiguracionAvanzadaEmpresa.objects.filter(empresa=self.empresa).delete()
        with patch("facturacion.views._asegurar_bodegas_farmaceuticas", side_effect=AssertionError("No initialization")):
            schema = writes.prepare(request)
            fields = self.create_fields()
            for name in set(fields) - set(self.fields(schema)):
                fields.pop(name)
            writes.submit(request, {"fields": fields, "revision": schema["revision"], "submission_key": schema["submission_key"]})
        self.assertFalse(ConfiguracionAvanzadaEmpresa.objects.filter(empresa=self.empresa).exists())

    def test_atomic_helper_failure_rolls_back_product_stock_profile_cost_audit_and_receipt(self):
        request = self.request()
        body = self.payload(request, self.create_fields())
        before = self.snapshot()
        with patch("facturacion.views._aplicar_distribucion_bodegas_producto", side_effect=RuntimeError("Synthetic rollback")):
            with self.assertRaises(RuntimeError):
                writes.submit(request, body)
        self.assertEqual(self.snapshot(), before)
        self.assertTrue(writes.submit(request, body)["saved"])

    def test_revoked_role_and_changed_payload_never_replay_as_another_write(self):
        actor = self.actor(puede_editar_productos=True)
        request = self.request(actor=actor)
        body = self.payload(request, {"nombre": "Producto ficticio editado"}, self.producto.pk)
        writes.submit(request, body, self.producto.pk)
        with self.assertRaises(APIError) as caught:
            writes.submit(request, {**body, "fields": {"nombre": "Intento distinto"}}, self.producto.pk)
        self.assertEqual(caught.exception.code, "submission_conflict")
        RolSistema.objects.filter(pk=actor.rol_sistema_id).update(puede_editar_productos=False)
        with self.assertRaises(PermissionDenied):
            writes.submit(request, body, self.producto.pk)

    def test_audit_records_native_actor_without_browser_context_and_preserves_other_companies(self):
        request = self.request()
        unrelated = list(Producto.objects.exclude(empresa=self.empresa).order_by("pk").values())
        before = RegistroAuditoria.objects.count()
        writes.submit(request, self.payload(request, {"nombre": "Cambio ficticio auditado"}, self.producto.pk), self.producto.pk)
        entries = RegistroAuditoria.objects.order_by("pk")[before:]
        self.assertTrue(entries)
        self.assertTrue(all(row.usuario_id == self.usuario.pk for row in entries))
        self.assertEqual(list(Producto.objects.exclude(empresa=self.empresa).order_by("pk").values()), unrelated)

    def test_more_than_150_fields_is_not_silently_truncated(self):
        for index in range(140):
            BodegaInventario.objects.create(empresa=self.empresa, nombre=f"Bodega ficticia extra {index}")
        before = self.snapshot()
        with self.assertRaises(APIError) as caught:
            writes.prepare(self.request(), self.producto.pk)
        self.assertEqual(caught.exception.code, "product_form_unavailable")
        self.assertEqual(self.snapshot(), before)
