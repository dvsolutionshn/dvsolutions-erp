"""Independent synthetic parity and atomicity of native stock operations."""

from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection
from django.http import Http404
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from core.models import ConfiguracionAvanzadaEmpresa, RegistroAuditoria, RolSistema
from facturacion import views
from facturacion.forms import RegistrarLoteInventarioForm
from facturacion.models import (
    BodegaInventario, ExistenciaLoteBodega, Factura, InventarioProducto, LoteInventario,
    MovimientoInventario, MovimientoLoteBodega, Producto,
)

from . import stock_writes as writes, test_product_writes as products
from .errors import APIError
from .write_forms import FormErrors


@override_settings(CLINICA_NATIVE_WRITES_ENABLED=True)
class NativeStockWriteTests(TestCase):
    SLUGS, NOW = products.NativeProductWriteTests.SLUGS, products.NativeProductWriteTests.NOW
    setUpTestData = classmethod(products.NativeProductWriteTests.setUpTestData.__func__)
    setUp = products.NativeProductWriteTests.setUp
    request = products.NativeProductWriteTests.request
    reauthenticate = staticmethod(products.NativeProductWriteTests.reauthenticate)
    actor = products.NativeProductWriteTests.actor
    fields = staticmethod(products.NativeProductWriteTests.fields)

    @staticmethod
    def snapshot():
        return tuple(list(model.objects.order_by("pk").values()) for model in (
            Producto, ConfiguracionAvanzadaEmpresa, BodegaInventario, LoteInventario,
            ExistenciaLoteBodega, InventarioProducto, MovimientoInventario,
            MovimientoLoteBodega, Factura, RegistroAuditoria))

    def payload(self, request, operation, fields, product_id=None):
        schema = writes.prepare(request, operation, product_id)
        return {"fields": fields, "revision": schema["revision"], "submission_key": schema["submission_key"]}

    def lot_fields(self, slug="hospital_mia", **changes):
        fields = {"producto": str(self.productos[slug].pk), "numero_lote": f"NATIVE-STOCK-{slug}",
            "fecha_vencimiento": "2027-08-31", "bodega": str(self.bodegas[slug][0].pk),
            "cantidad": "2.00", "observacion": "Entrada ficticia de prueba"}
        fields.update(changes)
        return fields

    def transfer_fields(self, slug="hospital_mia", **changes):
        origin, destination = self.bodegas[slug][:2]
        stock = ExistenciaLoteBodega.objects.get(bodega=origin, lote__producto=self.productos[slug])
        fields = {"bodega_origen": str(origin.pk), "bodega_destino": str(destination.pk),
            "existencia": str(stock.pk), "cantidad": "0.50", "observacion": "Traslado ficticio"}
        fields.update(changes)
        return fields

    def adjust_fields(self, slug="hospital_mia", **changes):
        fields = {"producto": str(self.productos[slug].pk), "tipo_ajuste": "ajuste_salida",
                  "cantidad": "0.50", "observacion": "Ajuste ficticio"}
        fields.update(changes)
        return fields

    def test_four_company_capabilities_fefo_and_schemas_have_no_business_get_writes(self):
        actor = self.actor(puede_crear_lotes=True, puede_ajustar_inventario=True, puede_transferir_inventario=True)
        before = self.snapshot()
        for slug in self.SLUGS:
            request = self.request(slug, actor)
            flags = writes.permissions(request)
            self.assertFalse(flags["stock_entry"])
            self.assertTrue(flags["stock_lot_create"] and flags["stock_transfer"] and flags["stock_adjust"])
            for operation in ("lot", "transfer", "adjust"):
                with CaptureQueriesContext(connection) as recorded:
                    schema = writes.prepare(request, operation, self.productos[slug].pk)
                self.assertEqual(schema["scope"], {"operation": operation, "product_id": self.productos[slug].pk})
                self.assertTrue(schema["submit_confirmation"]["always"])
                self.assertFalse([row["sql"] for row in recorded if row["sql"].lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE"))
                    and any(table in row["sql"] for table in ("facturacion_", "core_configuracion", "core_registroauditoria"))])
            with self.assertRaises(PermissionDenied):
                writes.prepare(request, "entry")
        self.assertEqual(self.snapshot(), before)

    def test_create_lot_web_authority_and_native_allow_action_without_granting_inventory_read(self):
        actor = self.actor(puede_crear_lotes=True)
        request = self.request(actor=actor)
        self.assertFalse(actor.tiene_permiso_erp("puede_inventario", self.empresa))
        self.client.force_login(actor)
        web = self.client.get(reverse("crear_lote_inventario", args=[self.empresa.slug]))
        self.assertEqual(web.status_code, 200)
        self.assertIsInstance(web.context["form"], RegistrarLoteInventarioForm)
        self.assertTrue(writes.permissions(request)["stock_lot_create"])
        self.assertTrue(writes.prepare(request, "lot")["sections"])
        self.assertFalse(writes.permissions(request)["stock_adjust"])
        self.assertFalse(writes.permissions(request)["stock_transfer"])

    def test_transfer_only_actor_uses_original_action_without_product_or_inventory_grant(self):
        actor = self.actor(puede_transferir_inventario=True)
        request = self.request(actor=actor)
        self.assertFalse(actor.tiene_permiso_erp("puede_inventario", self.empresa))
        self.assertFalse(actor.tiene_permiso_erp("puede_productos", self.empresa))
        result = writes.submit(request, "transfer", self.payload(request, "transfer", self.transfer_fields()))
        self.assertTrue(result["saved"])
        self.assertFalse(writes.permissions(request)["stock_lot_create"])

    def test_four_company_lot_creation_keeps_original_ledgers_and_exact_replay(self):
        actor = self.actor(puede_crear_lotes=True)
        for slug in self.SLUGS:
            request, product = self.request(slug, actor), self.productos[slug]
            old = InventarioProducto.objects.get(producto=product).existencias
            body = self.payload(request, "lot", self.lot_fields(slug), product.pk)
            result = writes.submit(request, "lot", body, product.pk)
            count = (MovimientoInventario.objects.count(), MovimientoLoteBodega.objects.count())
            self.assertEqual(writes.submit(request, "lot", body, product.pk), result)
            self.assertEqual(count, (MovimientoInventario.objects.count(), MovimientoLoteBodega.objects.count()))
            lot = LoteInventario.objects.get(pk=result["id"])
            self.assertEqual((lot.empresa_id, lot.producto_id), (self.empresas[slug].pk, product.pk))
            self.assertEqual(InventarioProducto.objects.get(producto=product).existencias, old + Decimal("2"))
            self.assertEqual(ExistenciaLoteBodega.objects.get(lote=lot).cantidad, Decimal("2"))
            self.assertFalse(Factura.objects.exists())

    def test_duplicate_lot_is_not_legacy_upsert_and_missing_expiry_never_creates_it(self):
        request = self.request(actor=self.actor(puede_crear_lotes=True))
        fields = self.lot_fields()
        writes.submit(request, "lot", self.payload(request, "lot", fields))
        before = self.snapshot()
        with self.assertRaises(FormErrors):
            writes.submit(request, "lot", self.payload(request, "lot", fields))
        with self.assertRaises(FormErrors):
            writes.submit(request, "lot", self.payload(request, "lot", {**fields, "numero_lote": "SIN-EXPIRY", "fecha_vencimiento": ""}))
        self.assertEqual(self.snapshot(), before)

    def test_four_company_transfer_keeps_global_stock_and_exact_two_original_movements(self):
        actor = self.actor(puede_transferir_inventario=True)
        for slug in self.SLUGS:
            request, product = self.request(slug, actor), self.productos[slug]
            fields = self.transfer_fields(slug)
            origin = ExistenciaLoteBodega.objects.get(pk=fields["existencia"])
            destination = ExistenciaLoteBodega.objects.get(lote=origin.lote, bodega_id=fields["bodega_destino"])
            initial = (origin.cantidad, destination.cantidad, InventarioProducto.objects.get(producto=product).existencias)
            before = (MovimientoInventario.objects.count(), MovimientoLoteBodega.objects.count())
            body = self.payload(request, "transfer", fields, product.pk)
            result = writes.submit(request, "transfer", body, product.pk)
            self.assertEqual(writes.submit(request, "transfer", body, product.pk), result)
            origin.refresh_from_db(); destination.refresh_from_db()
            self.assertEqual((origin.cantidad, destination.cantidad), (initial[0] - Decimal(".5"), initial[1] + Decimal(".5")))
            self.assertEqual(InventarioProducto.objects.get(producto=product).existencias, initial[2])
            self.assertEqual(MovimientoInventario.objects.count(), before[0])
            self.assertEqual(MovimientoLoteBodega.objects.count(), before[1] + 2)

    def test_four_company_adjust_uses_fefo_and_preserves_minimum_if_omitted(self):
        actor = self.actor(puede_ajustar_inventario=True)
        for slug in self.SLUGS:
            request, product = self.request(slug, actor), self.productos[slug]
            inventory = InventarioProducto.objects.get(producto=product)
            inventory.stock_minimo = Decimal("2.25"); inventory.save(update_fields=["stock_minimo"])
            old = inventory.existencias
            body = self.payload(request, "adjust", self.adjust_fields(slug), product.pk)
            result = writes.submit(request, "adjust", body, product.pk)
            self.assertEqual(writes.submit(request, "adjust", body, product.pk), result)
            inventory.refresh_from_db()
            self.assertEqual(inventory.existencias, old - Decimal(".5"))
            self.assertEqual(inventory.stock_minimo, Decimal("2.25"))
            self.assertTrue(MovimientoLoteBodega.objects.filter(lote__producto=product, tipo="ajuste_salida").exists())
            with self.assertRaises(FormErrors):
                writes.submit(request, "adjust", self.payload(request, "adjust", self.adjust_fields(slug, tipo_ajuste="ajuste_entrada"), product.pk), product.pk)

    def test_readonly_defaultoff_or_unauthenticated_actor_is_denied_without_new_rights(self):
        actor = self.actor(puede_crear_lotes=True, puede_ajustar_inventario=True, puede_transferir_inventario=True, solo_lectura_inventario=True)
        request = self.request(actor=actor)
        self.assertFalse(any(writes.permissions(request).values()))
        request.user = SimpleNamespace(is_authenticated=False)
        with self.assertNumQueries(0):
            self.assertFalse(any(writes.permissions(request).values()))
        with override_settings(CLINICA_NATIVE_WRITES_ENABLED=False):
            self.assertFalse(any(writes.permissions(self.request()).values()))

    def test_schema_lookups_are_bounded_and_cross_company_choices_fail_without_writes(self):
        actor = self.actor(puede_crear_lotes=True, puede_transferir_inventario=True)
        request = self.request(actor=actor)
        products_page = writes.options(request, "lot", "producto", page_size=1)
        self.assertLessEqual(len(products_page["data"]["items"]), 1)
        with self.assertRaises(ValueError):
            writes.options(request, "lot", "producto", page_size=51)
        before = self.snapshot()
        for field, value in (("producto", str(self.producto_externo.pk)), ("bodega", str(self.bodega_externa.pk))):
            with self.assertRaises(FormErrors):
                writes.submit(request, "lot", self.payload(request, "lot", self.lot_fields(**{field: value})))
        self.assertEqual(self.snapshot(), before)
        with self.assertRaises(Http404):
            writes.prepare(request, "lot", self.producto_externo.pk)

    def test_negative_nonfinite_precision_and_excess_stock_cannot_move_anything(self):
        request = self.request(actor=self.actor(puede_transferir_inventario=True))
        for value in ("-1", "0", "NaN", "1.001", "10000000000", "9999"):
            before = self.snapshot()
            with self.assertRaises(FormErrors):
                writes.submit(request, "transfer", self.payload(request, "transfer", self.transfer_fields(cantidad=value)))
            self.assertEqual(self.snapshot(), before)

    def test_transfer_origin_destination_and_product_scope_are_immutable(self):
        request = self.request(actor=self.actor(puede_transferir_inventario=True))
        fields = self.transfer_fields()
        for changes in ({"bodega_destino": fields["bodega_origen"]}, {"bodega_destino": str(self.bodega_externa.pk)},
                        {"bodega_origen": fields["bodega_destino"]}):
            before = self.snapshot()
            with self.assertRaises((FormErrors, Http404)):
                writes.submit(request, "transfer", self.payload(request, "transfer", {**fields, **changes}, self.producto.pk), self.producto.pk)
            self.assertEqual(self.snapshot(), before)

    def test_readiness_never_seeds_missing_configuration_or_renames_warehouse(self):
        request = self.request(actor=self.actor(puede_crear_lotes=True, puede_ajustar_inventario=True, puede_transferir_inventario=True))
        ConfiguracionAvanzadaEmpresa.objects.filter(empresa=self.empresa).delete()
        before = self.snapshot()
        with patch("facturacion.views._asegurar_bodegas_farmaceuticas", side_effect=AssertionError("No initialization")):
            for operation in ("adjust", "transfer"):
                with self.assertRaises(APIError) as error:
                    writes.prepare(request, operation)
                self.assertEqual(error.exception.code, "stock_configuration_unavailable")
        self.assertEqual(self.snapshot(), before)

    def test_stale_revision_cross_operation_or_mutated_payload_never_bypasses_receipt(self):
        request = self.request(actor=self.actor(puede_crear_lotes=True, puede_ajustar_inventario=True, puede_transferir_inventario=True))
        body = self.payload(request, "transfer", self.transfer_fields())
        with self.assertRaises(APIError):
            writes.submit(request, "adjust", body)
        row = ExistenciaLoteBodega.objects.get(pk=body["fields"]["existencia"])
        ExistenciaLoteBodega.objects.filter(pk=row.pk).update(cantidad=Decimal("2"))
        with self.assertRaises(APIError) as error:
            writes.submit(request, "transfer", body)
        self.assertEqual(error.exception.code, "revision_conflict")

    def test_original_accounting_failure_rolls_back_lot_and_adjust_without_bypass(self):
        request = self.request(actor=self.actor(puede_crear_lotes=True, puede_ajustar_inventario=True))
        for operation, fields in (("lot", self.lot_fields()), ("adjust", self.adjust_fields())):
            body = self.payload(request, operation, fields)
            before = self.snapshot()
            with patch("contabilidad.services.registrar_asiento_movimiento_inventario_manual", side_effect=ValidationError("Contabilidad sintética no disponible")) as ledger:
                with self.assertRaises(FormErrors):
                    writes.submit(request, operation, body)
                ledger.assert_called_once()
            self.assertEqual(self.snapshot(), before)
            self.assertTrue(writes.submit(request, operation, body)["saved"])

    def test_second_transfer_movement_failure_rolls_back_first_and_receipt(self):
        request = self.request(actor=self.actor(puede_transferir_inventario=True))
        body = self.payload(request, "transfer", self.transfer_fields())
        original = views._registrar_movimiento_lote_bodega
        def fail_destination(**values):
            if values["tipo"] == "traslado_entrada":
                raise ValidationError("Destino sintético no disponible")
            return original(**values)
        before = self.snapshot()
        with patch("facturacion.views._registrar_movimiento_lote_bodega", side_effect=fail_destination):
            with self.assertRaises(FormErrors):
                writes.submit(request, "transfer", body)
        self.assertEqual(self.snapshot(), before)
        self.assertTrue(writes.submit(request, "transfer", body)["saved"])

    def test_role_revocation_rejects_exact_replay_and_audit_retains_native_actor(self):
        actor = self.actor(puede_transferir_inventario=True)
        request = self.request(actor=actor)
        body = self.payload(request, "transfer", self.transfer_fields())
        writes.submit(request, "transfer", body)
        created = MovimientoLoteBodega.objects.order_by("pk").last()
        self.assertEqual(created.usuario_id, actor.pk)
        with self.assertRaises(APIError) as error:
            writes.submit(request, "transfer", {**body, "fields": {**body["fields"], "cantidad": "0.25"}})
        self.assertEqual(error.exception.code, "submission_conflict")
        RolSistema.objects.filter(pk=actor.rol_sistema_id).update(puede_transferir_inventario=False)
        with self.assertRaises(PermissionDenied):
            writes.submit(request, "transfer", body)

    def test_imported_foreign_stock_blocks_preparation_before_any_save_or_repair(self):
        request = self.request(actor=self.actor(puede_crear_lotes=True, puede_transferir_inventario=True))
        stock = ExistenciaLoteBodega.objects.filter(lote__producto=self.producto).first()
        ExistenciaLoteBodega.objects.filter(pk=stock.pk).update(bodega=self.bodega_externa)
        before = self.snapshot()
        for operation in ("lot", "transfer"):
            with self.assertRaises(PermissionDenied):
                writes.prepare(request, operation)
        self.assertEqual(self.snapshot(), before)
