"""Synthetic selected-company invoice commands and original save parity."""
from copy import deepcopy
from datetime import timedelta
from decimal import Decimal
import re
from unittest.mock import patch

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection
from django.http import Http404
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext

from core.models import ConfiguracionAvanzadaEmpresa, RegistroAuditoria, Usuario
from facturacion import views as original
from facturacion.models import ConfiguracionFacturacionEmpresa, Factura, NotaCredito, PagoFactura, Producto
from . import invoice_actions as api, invoices_cases as fixture
from .errors import APIError
from .write_forms import FormErrors


@override_settings(CLINICA_NATIVE_WRITES_ENABLED=True)
class NativeInvoiceActionsTests(TestCase):
    invoice = fixture.NativeInvoicesTests.invoice
    request = fixture.NativeInvoicesTests.request
    refresh = fixture.NativeInvoicesTests.refresh
    snapshot = staticmethod(fixture.NativeInvoicesTests.snapshot)

    def setUp(self):
        fixture.NativeInvoicesTests.setUp(self)
        self.rol.puede_registrar_pagos_clientes = True
        self.rol.puede_recibos = True
        self.rol.save()
        self.user = Usuario.objects.get(pk=self.user.pk)

    def payload(self, request, row, action, fields, payment_id=None):
        schema = api.prepare(request, row.pk, action, payment_id)
        return {"fields": fields, "revision": schema["revision"], "submission_key": schema["submission_key"]}

    def edit_fields(self, row):
        line = row.lineas.get()
        return {"motivo_auditoria": "Corrección clínica sintética", "lines": [{"id": str(line.pk),
            "producto": str(line.producto_id), "cantidad": "2.00", "precio_unitario": "100.00",
            "descuento_porcentaje": "0.00", "comentario": "Nota corregida", "impuesto": str(line.impuesto_id)}]}

    def payment_fields(self, **changes):
        values = {"payment_mode": "simple", "fecha": str(self.today), "monto": "10.00", "metodo": "efectivo",
            "cuenta_financiera": str(self.account.pk), "referencia": "Cobro sintético"}
        values.update(changes)
        return values

    def historical(self):
        advanced = ConfiguracionAvanzadaEmpresa.objects.get(empresa=self.empresa)
        advanced.permite_cai_historico = True
        advanced.save(update_fields=["permite_cai_historico"])

    def test_four_company_forms_options_detail_are_domain_read_only(self):
        self.historical()
        self.other.slug = "outside-synthetic"
        self.other.save(update_fields=["slug"])
        row = self.invoice(estado="emitida")
        for slug in ("hospital_mia", "medical_spa", "luque_aestetic", "serviciosmedicos"):
            self.empresa.slug = slug
            self.empresa.save(update_fields=["slug"])
            ConfiguracionFacturacionEmpresa.objects.filter(empresa=self.empresa).update(
                precios_incluyen_impuesto=slug in original.EMPRESAS_PRECIO_FINAL_CON_IMPUESTO)
            request = self.request()
            before = self.snapshot()
            with CaptureQueriesContext(connection) as capture:
                for action in ("edit", "date", "fiscal", "void", "delete_historical", "payment_create"):
                    schema = api.prepare(request, row.pk, action)
                    self.assertEqual(schema["scope"], {"invoice_id": row.pk, "action": action, "payment_id": None})
                api.options(request, row.pk, "edit", "producto")
                api.options(request, row.pk, "payment_create", "cuenta_financiera")
                api.detail_metadata(request, row)
            writes = [q["sql"] for q in capture if re.match(r"\s*(INSERT|UPDATE|DELETE|CREATE|ALTER)", q["sql"], re.I) and "django_session" not in q["sql"]]
            self.assertEqual(writes, [])
            self.assertEqual(before, self.snapshot())

    def test_edit_uses_original_forms_save_and_replays_once(self):
        row = self.invoice(estado="emitida")
        request = self.request()
        payload = self.payload(request, row, "edit", self.edit_fields(row))
        with patch.object(original, "_procesar_edicion_factura", wraps=original._procesar_edicion_factura) as helper:
            first = api.submit(request, row.pk, "edit", payload)
            count = helper.call_count
            self.assertEqual(first, api.submit(request, row.pk, "edit", payload))
            self.assertEqual(helper.call_count, count)
        row.refresh_from_db()
        self.assertEqual(row.lineas.get().cantidad, Decimal("2.00"))
        self.assertEqual(row.lineas.get().comentario, "Nota corregida")
        self.assertEqual(first, {"id": row.pk, "saved": True})
        self.assertTrue(RegistroAuditoria.objects.filter(objeto_id=str(row.pk), cambios__accion_factura__nuevo="editar").exists())

    def test_edit_preserves_hidden_text_and_rejects_foreign_duplicate_ids(self):
        row = self.invoice(estado="emitida")
        line = row.lineas.get()
        line.descripcion_manual = "Descripción original"
        line.save()
        request = self.request()
        for line_change in ({"id": "999999"}, {"producto": str(self.foreign_product.pk)}, {"descripcion_manual": "No autorizado"}):
            fields = self.edit_fields(row)
            fields["lines"][0].update(line_change)
            payload = self.payload(request, row, "edit", fields)
            before = self.snapshot()
            with self.assertRaises((APIError, Http404)):
                api.submit(request, row.pk, "edit", payload)
            self.assertEqual(before, self.snapshot())
        fields = self.edit_fields(row)
        fields["lines"].append(deepcopy(fields["lines"][0]))
        with self.assertRaises(APIError):
            api.submit(request, row.pk, "edit", self.payload(request, row, "edit", fields))
        api.submit(request, row.pk, "edit", self.payload(request, row, "edit", self.edit_fields(row)))
        self.assertEqual(row.lineas.get().descripcion_manual, "Descripción original")

    def test_date_fiscal_void_original_audits_and_receipt_replay(self):
        self.historical()
        row = self.invoice(estado="emitida")
        request = self.request()
        fields = {"fecha_emision": str(self.today - timedelta(days=1)), "motivo_auditoria": "Fecha clínica revisada"}
        payload = self.payload(request, row, "date", fields)
        api.submit(request, row.pk, "date", payload)
        row.refresh_from_db()
        self.assertEqual(row.fecha_emision, self.today - timedelta(days=1))
        payload = self.payload(request, row, "fiscal", {"numero_factura": "001-001-01-00000009", "motivo": "Revisión fiscal sintética"})
        api.submit(request, row.pk, "fiscal", payload)
        self.assertEqual(row.correcciones_numero.count(), 1)
        payload = self.payload(request, row, "void", {"motivo": "Anulación sintética", "confirmacion": True})
        first = api.submit(request, row.pk, "void", payload)
        self.assertEqual(first, api.submit(request, row.pk, "void", payload))
        row.refresh_from_db()
        self.assertEqual(row.estado, "anulada")
        self.assertEqual(row.total, Decimal("0.00"))

    def test_product_switch_clears_hidden_description_and_options_match_original_defaults(self):
        row = self.invoice(estado="emitida")
        line = row.lineas.get()
        line.descripcion_manual = "Texto manual anterior"
        line.save()
        selected = Producto.objects.create(empresa=self.empresa, nombre="Servicio cambiado", codigo="CAMBIO-QA",
            tipo_item="servicio", controla_inventario=False, precio="75.00", impuesto_predeterminado=self.impuesto)
        request = self.request()
        options = api.options(request, row.pk, "edit", "producto", q="CAMBIO-QA")
        self.impuesto.refresh_from_db()
        self.assertEqual(options["data"]["items"], [{"id": selected.pk, "label": str(selected),
            "details": {"precio": "75.00", "impuesto": {"id": self.impuesto.pk, "label": str(self.impuesto)}}}])
        fields = self.edit_fields(row)
        fields["lines"][0]["producto"] = str(selected.pk)
        fields["lines"][0]["precio_unitario"] = "75.00"
        api.submit(request, row.pk, "edit", self.payload(request, row, "edit", fields))
        line.refresh_from_db()
        self.assertFalse(line.descripcion_manual)

    def test_omitting_original_line_uses_original_delete_and_allows_last_line_removal(self):
        row, request = self.invoice(estado="emitida"), self.request()
        fields = {"motivo_auditoria": "Retiro de la última línea sintética", "lines": []}
        api.submit(request, row.pk, "edit", self.payload(request, row, "edit", fields))
        row.refresh_from_db()
        self.assertFalse(row.lineas.exists())
        self.assertEqual(row.total, Decimal("0.00"))

    def test_delete_draft_receipt_survives_missing_row_but_not_revocation(self):
        row = self.invoice()
        request, pk = self.request(), row.pk
        payload = self.payload(request, row, "delete_draft", {"motivo": "Borrador duplicado sintético", "confirmacion": "ELIMINAR"})
        other_grant = self.payload(request, row, "delete_draft", {"motivo": "Otro intento no ejecutado", "confirmacion": "ELIMINAR"})
        first = api.submit(request, pk, "delete_draft", payload)
        self.assertFalse(Factura.objects.filter(pk=pk).exists())
        self.assertEqual(first, api.submit(request, pk, "delete_draft", payload))
        changed = deepcopy(payload)
        changed["fields"]["motivo"] = "Un cuerpo cambiado no se confirma"
        with self.assertRaises(APIError) as error:
            api.submit(request, pk, "delete_draft", changed)
        self.assertEqual(error.exception.code, "submission_conflict")
        with self.assertRaises(Http404):
            api.submit(request, pk, "delete_draft", other_grant)
        self.rol.puede_eliminar_borradores = False
        self.rol.save()
        request.user = Usuario.objects.get(pk=self.user.pk)
        with self.assertRaises(PermissionDenied):
            api.submit(request, pk, "delete_draft", payload)

    def test_historical_permission_alone_can_delete_draft_without_historical_switch(self):
        self.rol.puede_eliminar_borradores = False
        self.rol.save()
        self.user = Usuario.objects.get(pk=self.user.pk)
        row, request = self.invoice(), self.request()
        payload = self.payload(request, row, "delete_historical", {"motivo": "Borrador con permiso original", "confirmacion": "ELIMINAR"})
        first = api.submit(request, row.pk, "delete_historical", payload)
        self.assertEqual(first, api.submit(request, row.pk, "delete_historical", payload))

    def test_historical_delete_requires_original_policy_and_does_not_delete_notes(self):
        row = self.invoice(estado="emitida")
        request = self.request()
        with self.assertRaises(PermissionDenied):
            api.prepare(request, row.pk, "delete_historical")
        self.historical()
        payload = self.payload(request, row, "delete_historical", {"motivo": "Corrección histórica sintética", "confirmacion": "ELIMINAR"})
        first = api.submit(request, row.pk, "delete_historical", payload)
        self.assertEqual(first, api.submit(request, row.pk, "delete_historical", payload))
        self.assertFalse(Factura.objects.filter(pk=row.pk).exists())
        row = self.invoice(estado="emitida")
        note = NotaCredito.objects.create(empresa=self.empresa, factura_origen=row, cliente=self.cliente, estado="anulada")
        payload = self.payload(request, row, "delete_historical", {"motivo": "No eliminar notas clínicas", "confirmacion": "ELIMINAR"})
        with self.assertRaises(FormErrors):
            api.submit(request, row.pk, "delete_historical", payload)
        self.assertTrue(NotaCredito.objects.filter(pk=note.pk).exists())
        self.assertTrue(Factura.objects.filter(pk=row.pk).exists())

    def test_payment_simple_create_edit_void_use_original_paths(self):
        row = self.invoice(estado="emitida")
        request = self.request()
        payload = self.payload(request, row, "payment_create", self.payment_fields())
        with patch.object(original, "_procesar_registro_pago", wraps=original._procesar_registro_pago) as helper:
            first = api.submit(request, row.pk, "payment_create", payload)
            self.assertEqual(first, api.submit(request, row.pk, "payment_create", payload))
            helper.assert_called_once()
        payment = row.pagos_facturacion.get()
        self.assertEqual(payment.monto, Decimal("10.00"))
        self.assertEqual(row.recibos_pago.count(), 1)
        payload = self.payload(request, row, "payment_edit", self.payment_fields(monto="15.00", referencia="Corrección sintética"), payment.pk)
        api.submit(request, row.pk, "payment_edit", payload, payment.pk)
        payment.refresh_from_db()
        self.assertEqual(payment.monto, Decimal("15.00"))
        self.assertEqual(row.recibos_pago.count(), 1)
        payload = self.payload(request, row, "payment_void", {"fecha_anulacion": str(self.today),
            "motivo": "Corrección del cobro sintético"}, payment.pk)
        first = api.submit(request, row.pk, "payment_void", payload, payment.pk)
        self.assertEqual(first, api.submit(request, row.pk, "payment_void", payload, payment.pk))
        payment.refresh_from_db()
        self.assertTrue(payment.anulado)

    def test_payment_mixed_retains_multiple_original_receipts(self):
        row = self.invoice(estado="emitida")
        request = self.request()
        fields = {"payment_mode": "mixto", "fecha": str(self.today), "monto_efectivo": "4.00", "cuenta_efectivo": str(self.account.pk),
            "monto_transferencia": "6.00", "cuenta_transferencia": str(self.account.pk), "retencion_isr": "1.00"}
        api.submit(request, row.pk, "payment_create", self.payload(request, row, "payment_create", fields))
        self.assertEqual(row.pagos_facturacion.count(), 2)
        self.assertEqual(row.recibos_pago.count(), 2)
        self.assertEqual(sum(p.total_aplicado for p in row.pagos_facturacion.all()), Decimal("11.00"))

    def test_revision_conflict_strong_confirmation_and_tenant_rejection(self):
        row = self.invoice(estado="emitida")
        request = self.request()
        payload = self.payload(request, row, "date", {"fecha_emision": str(self.today), "motivo_auditoria": "Revisión sintética"})
        Factura.objects.filter(pk=row.pk).update(registro_sag="changed")
        with self.assertRaises(APIError) as error:
            api.submit(request, row.pk, "date", payload)
        self.assertEqual(error.exception.code, "revision_conflict")
        payload = self.payload(request, row, "void", {"motivo": "Intento sin confirmación", "confirmacion": False})
        with self.assertRaises(FormErrors):
            api.submit(request, row.pk, "void", payload)
        request.empresa_erp = self.other
        with self.assertRaises((PermissionDenied, APIError)):
            api.submit(request, row.pk, "void", payload)

    def test_audit_failure_rolls_back_original_date_and_unused_grant(self):
        row = self.invoice(estado="emitida")
        request = self.request()
        payload = self.payload(request, row, "date", {"fecha_emision": str(self.today - timedelta(days=1)),
            "motivo_auditoria": "Fecha sintética con bitácora"})
        with patch.object(original, "_auditar_cambio_factura", side_effect=ValidationError("Auditoría no disponible")):
            with self.assertRaises(FormErrors):
                api.submit(request, row.pk, "date", payload)
        row.refresh_from_db()
        self.assertEqual(row.fecha_emision, self.today)
        api.submit(request, row.pk, "date", payload)
