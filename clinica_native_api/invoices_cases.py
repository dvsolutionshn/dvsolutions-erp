"""Synthetic invoice parity, tenant boundaries and transactional receipts."""
from datetime import timedelta
from decimal import Decimal
import re
from unittest.mock import patch
from django.apps import apps
from django.contrib.sessions.backends.db import SessionStore
from django.contrib.sessions.models import Session
from django.core.exceptions import PermissionDenied
from django.db import connection
from django.http import Http404, HttpResponse
from django.test import RequestFactory, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from clinica.models import Paciente
from contabilidad.models import CuentaContable, CuentaFinanciera
from contabilidad.services import cargar_catalogo_base_honduras
from core.models import ConfiguracionAvanzadaEmpresa, Empresa, EmpresaModulo, Modulo, Usuario
from facturacion import test_mobile_facturas as fixture, views as original
from facturacion.models import CAI, ConfiguracionFacturacionEmpresa, Factura, PagoFactura, Producto
from . import auth, invoices as api
from .errors import APIError
from .write_forms import FormErrors


@override_settings(CLINICA_NATIVE_WRITES_ENABLED=True)
class NativeInvoicesTests(TestCase):
    invoice = fixture.MobileInvoiceIntegrationTests.invoice

    def setUp(self):
        fixture.MobileInvoiceIntegrationTests.setUp(self)
        self.rol.puede_punto_venta = True
        self.rol.puede_crear_productos = True
        self.rol.save()
        module, _ = Modulo.objects.get_or_create(codigo="punto_venta", defaults={"nombre": "POS QA"})
        EmpresaModulo.objects.create(empresa=self.empresa, modulo=module)
        ConfiguracionAvanzadaEmpresa.objects.get_or_create(empresa=self.empresa)
        ConfiguracionFacturacionEmpresa.objects.update_or_create(empresa=self.empresa, defaults={"precios_incluyen_impuesto": True})
        cargar_catalogo_base_honduras(self.empresa)
        account = CuentaContable.objects.filter(empresa=self.empresa, tipo="activo", acepta_movimientos=True).first()
        self.account = CuentaFinanciera.objects.create(empresa=self.empresa, nombre="Caja sintética", tipo="caja", cuenta_contable=account)
        self.producto.impuesto_predeterminado = self.impuesto
        self.producto.save()
        self.other = Empresa.objects.create(nombre="Otra empresa", slug="medical_spa", tipo_solucion="clinica")
        self.foreign_product = Producto.objects.create(empresa=self.other, nombre="Servicio externo", precio="115", controla_inventario=False, tipo_item="servicio")
        auth_patch = patch.object(auth, "authenticate_request", side_effect=self.refresh)
        auth_patch.start()
        self.addCleanup(auth_patch.stop)
        for target in ("facturacion.views.enviar_documento_whatsapp", "facturacion.views.subir_documento_whatsapp", "django.core.mail.EmailMessage.send"):
            transport = patch(target, side_effect=AssertionError("No network messages in native invoice tests"))
            blocked = transport.start()
            self.addCleanup(transport.stop)
            self.addCleanup(blocked.assert_not_called)

    def refresh(self, request):
        request.user = Usuario.objects.get(pk=request.user.pk)
        request.empresa_erp = Empresa.objects.get(pk=request.empresa_erp.pk)
        request.clinica_native_session = SessionStore(request.clinica_native_session.session_key)
        return request

    def request(self):
        request = RequestFactory().get("/api/clinica/mobile/v1/workspace/operations/invoices/form/", secure=True)
        request.user, request.empresa_erp = self.user, self.empresa
        session = SessionStore()
        session.update({"clinica_audience": auth.AUDIENCE, "clinica_user": str(self.user.pk), "clinica_company": self.empresa.pk})
        session.save()
        request.clinica_native_session = session
        return request

    @staticmethod
    def snapshot():
        return {model._meta.label_lower: list(model._base_manager.order_by("pk").values())
            for model in apps.get_models(include_auto_created=True) if model is not Session}

    def fields(self, **changes):
        values = {"client_ref": {"kind": "client", "id": self.cliente.pk}, "fecha": str(self.today - timedelta(days=1)),
            "metodo": "efectivo", "cuenta_financiera": str(self.account.pk), "referencia": "Factura rápida app",
            "lines": [{"producto_id": str(self.producto.pk), "cantidad": "2.00", "precio_unitario": "115.00", "comentario": "Nota original"}]}
        values.update(changes)
        return values

    def payload(self, request, fields=None, feature="invoices"):
        schema = api.prepare(request, feature, "create")
        return {"fields": fields if fields is not None else self.fields(), "revision": schema["revision"], "submission_key": schema["submission_key"]}

    def test_four_company_form_options_are_pure_and_same_mobile_fields(self):
        for slug in ("hospital_mia", "luque_aestetic", "serviciosmedicos"):
            self.empresa.slug = slug
            self.empresa.save(update_fields=["slug"])
            request = self.request()
            before = self.snapshot()
            with CaptureQueriesContext(connection) as capture, patch.object(original, "_buscar_clientes_pos", side_effect=AssertionError("GET cannot sync")):
                schema = api.prepare(request, "invoices", "create")
                api.options(request, "invoices", "create", "client_ref", q="Paciente")
                api.options(request, "invoices", "create", "producto_id")
                api.options(request, "invoices", "create", "cuenta_financiera")
                api.prepare(request, "invoice_products", "create")
            writes = [q["sql"] for q in capture if re.match(r"\s*(INSERT|UPDATE|DELETE|CREATE|ALTER)", q["sql"], re.I) and "django_session" not in q["sql"]]
            self.assertEqual(writes, [])
            self.assertEqual(before, self.snapshot())
            self.assertTrue(schema["invoice"]["prices_include_tax"])
            self.assertEqual(schema["invoice"]["max_lines"], 100)

    def test_exact_original_pos_saved_paid_tax_note_date_and_one_receipt(self):
        request = self.request()
        payload = self.payload(request)
        with patch.object(original, "_guardar_venta_pos", wraps=original._guardar_venta_pos) as save:
            first = api.submit(request, "invoices", "create", payload)
            second = api.submit(request, "invoices", "create", payload)
        self.assertEqual(first, second)
        save.assert_called_once()
        invoice = Factura.objects.get(pk=first["id"])
        self.assertEqual((invoice.subtotal, invoice.impuesto, invoice.total), (Decimal("200.00"), Decimal("30.00"), Decimal("230.00")))
        self.assertEqual((invoice.estado, invoice.estado_pago), ("emitida", "pagado"))
        self.assertEqual(invoice.lineas.get().comentario, "Nota original")
        self.assertEqual(invoice.fecha_emision, self.today - timedelta(days=1))
        self.assertEqual(invoice.pagos_facturacion.count(), 1)
        self.assertEqual(invoice.recibos_pago.count(), 1)
        self.cai.refresh_from_db()
        self.assertEqual(self.cai.correlativo_actual, 1)

    def test_revision_and_changed_payload_conflicts_no_second_emission(self):
        request = self.request()
        payload = self.payload(request)
        Producto.objects.filter(pk=self.producto.pk).update(precio="120.00")
        with self.assertRaises(APIError) as error:
            api.submit(request, "invoices", "create", payload)
        self.assertEqual(error.exception.code, "revision_conflict")
        payload = self.payload(request)
        api.submit(request, "invoices", "create", payload)
        payload["fields"]["referencia"] = "Diferente"
        with self.assertRaises(APIError) as error:
            api.submit(request, "invoices", "create", payload)
        self.assertEqual(error.exception.code, "submission_conflict")
        self.assertEqual(Factura.objects.count(), 1)

    def test_foreign_ids_and_nondecimal_or_unknown_fields_never_save(self):
        request = self.request()
        vectors = [self.fields(empresa="999"), self.fields(total="0"), self.fields(client_ref={"kind": [], "id": self.cliente.pk}),
            self.fields(client_ref={"kind": "patient", "id": True}), self.fields(lines=[])]
        for key, value in (("producto_id", str(self.foreign_product.pk)), ("cantidad", "NaN"), ("cantidad", "0.00"),
                           ("cantidad", "1e100"), ("precio_unitario", 100), ("precio_unitario", "-1"), ("comentario", "x" * 1001)):
            line = self.fields()["lines"][0]
            line[key] = value
            vectors.append(self.fields(lines=[line]))
        before = self.snapshot()
        for fields in vectors:
            with self.subTest(fields=fields):
                payload = self.payload(request, fields)
                with self.assertRaises((APIError, Http404, PermissionDenied)):
                    api.submit(request, "invoices", "create", payload)
        self.assertEqual(before, self.snapshot())

    def test_receipt_store_failure_rolls_back_cai_invoice_lines_payment_audit(self):
        request = self.request()
        payload = self.payload(request)
        before = self.snapshot()
        with patch("clinica_native_api.mutations._store", side_effect=RuntimeError("synthetic receipt failure")):
            with self.assertRaises(RuntimeError):
                api.submit(request, "invoices", "create", payload)
        self.assertEqual(before, self.snapshot())
        self.assertTrue(api.submit(request, "invoices", "create", payload)["saved"])

    def test_linked_renamed_patient_candidate_is_pure_then_confirmed_post_syncs(self):
        patient = Paciente.objects.get(cliente=self.cliente)
        patient.nombre = "Nombre actualizado distinto"
        patient.telefono = "99887766"
        patient.save(update_fields=["nombre", "telefono"])
        request = self.request()
        before = self.snapshot()
        candidates = api.options(request, "invoices", "create", "client_ref", q="actualizado")["data"]["items"]
        self.assertTrue(any(row["kind"] == "patient" and row["id"] == patient.pk for row in candidates))
        self.assertEqual(before, self.snapshot())
        fields = self.fields(client_ref={"kind": "patient", "id": patient.pk})
        payload = self.payload(request, fields)
        with patch.object(original, "_guardar_venta_pos", side_effect=RuntimeError("synthetic failure")):
            with self.assertRaises(RuntimeError):
                api.submit(request, "invoices", "create", payload)
        self.assertEqual(before, self.snapshot())
        result = api.submit(request, "invoices", "create", payload)
        invoice = Factura.objects.get(pk=result["id"])
        self.assertEqual(invoice.cliente.nombre, patient.nombre)
        self.assertEqual(invoice.cliente.telefono, patient.telefono)
        self.assertEqual(invoice.empresa_id, self.empresa.pk)

    def test_inline_product_original_save_receipt_and_invoice_grant_refresh(self):
        request = self.request()
        invoice_payload = self.payload(request)
        fields = {"nombre": "Servicio auxiliar", "codigo": "AUX-1", "tipo_item": "servicio", "precio": "115.00",
            "impuesto_id": str(self.impuesto.pk), "controla_inventario": False, "descripcion": "Auxiliar"}
        payload = self.payload(request, fields, "invoice_products")
        with patch.object(original, "_guardar_producto_rapido_pos", wraps=original._guardar_producto_rapido_pos) as save:
            result = api.submit(request, "invoice_products", "create", payload)
            self.assertEqual(result, api.submit(request, "invoice_products", "create", payload))
        save.assert_called_once()
        self.assertEqual(result["product"]["details"]["precio"], "115.00")
        self.assertEqual(Producto.objects.get(pk=result["id"]).empresa_id, self.empresa.pk)
        with self.assertRaises(APIError) as error:
            api.submit(request, "invoices", "create", invoice_payload)
        self.assertEqual(error.exception.code, "revision_conflict")

    def test_missing_configuration_and_ticket_do_not_initialize_or_forward_html(self):
        request = self.request()
        invoice = self.invoice()
        with patch.object(original, "imprimir_factura_pos", side_effect=AssertionError("No HTML in native")), \
             patch.object(original, "vista_previa_factura_pdf", return_value=HttpResponse(b"%PDF synthetic", content_type="application/pdf")) as preview:
            response = api.document(request, "invoices", invoice.pk, kind="ticket")
        self.assertEqual(response.content, b"%PDF synthetic")
        preview.assert_called_once()
        ConfiguracionFacturacionEmpresa.objects.filter(empresa=self.empresa).delete()
        before = self.snapshot()
        for callback in (lambda: api.prepare(request, "invoices", "create"), lambda: api.document(request, "invoices", invoice.pk)):
            with self.assertRaises(APIError) as error:
                callback()
            self.assertEqual(error.exception.status, 503)
        self.assertEqual(before, self.snapshot())

    def test_protected_pdf_and_imported_foreign_client_fail_closed(self):
        request = self.request()
        result = api.submit(request, "invoices", "create", self.payload(request))
        before = self.snapshot()
        with patch.object(original, "HTML") as html, patch.object(original, "_obtener_logo_url", return_value=""):
            html.return_value.write_pdf.return_value = b"%PDF synthetic"
            response = api.document(request, "invoices", result["id"])
            self.assertEqual(response.content, b"%PDF synthetic")
        self.assertEqual(before, self.snapshot())
        from facturacion.models import Cliente
        external = Cliente.objects.create(empresa=self.other, nombre="Privado externo", rtn="0801199919999")
        Factura.objects.filter(pk=result["id"]).update(cliente=external)
        for callback in (lambda: api.listing(request, "invoices", q="no-coincide"),
                         lambda: api.detail(request, "invoices", result["id"]), lambda: api.document(request, "invoices", result["id"])):
            with self.assertRaises(PermissionDenied):
                callback()

    def test_permission_revocation_and_readonly_reauthorize_successful_receipt(self):
        request = self.request()
        payload = self.payload(request)
        api.submit(request, "invoices", "create", payload)
        self.rol.solo_lectura_facturacion = True
        self.rol.save(update_fields=["solo_lectura_facturacion"])
        with self.assertRaises(PermissionDenied):
            api.submit(request, "invoices", "create", payload)
        self.assertTrue(api.permissions(request)["invoices_read"])

    def test_imported_foreign_cai_rejects_before_projection_or_pdf_without_repair(self):
        request, invoice = self.request(), self.invoice(estado="emitida")
        foreign_cai = CAI.objects.create(empresa=self.other, numero_cai="PRIVATE-FOREIGN-CAI-QA",
            uso_documento="factura", establecimiento="009", punto_emision="009", tipo_documento="01",
            rango_inicial=1, rango_final=100, correlativo_actual=0,
            fecha_activacion=self.today - timedelta(days=365), fecha_limite=self.today + timedelta(days=365))
        # Simulate an inconsistent imported FK, not a permitted model save.
        Factura.objects.filter(pk=invoice.pk).update(cai=foreign_cai, cai_numero=None,
            cai_establecimiento=None, cai_punto_emision=None, cai_tipo_documento=None,
            cai_rango_inicial=None, cai_rango_final=None, cai_fecha_limite=None)
        before = self.snapshot()
        with patch.object(original, "descargar_factura_pdf") as pdf, \
                patch.object(original, "vista_previa_factura_pdf") as ticket, \
                patch.object(original, "_resumen_detallado") as projection:
            for callback in (lambda: api.listing(request, "invoices", q="no-coincide"),
                    lambda: api.detail(request, "invoices", invoice.pk),
                    lambda: api.document(request, "invoices", invoice.pk),
                    lambda: api.document(request, "invoices", invoice.pk, kind="ticket")):
                with self.assertRaises(PermissionDenied):
                    callback()
            pdf.assert_not_called()
            ticket.assert_not_called()
            projection.assert_not_called()
        self.assertEqual(before, self.snapshot())

    def test_header_schema_has_explicit_client_ref_and_bounded_options(self):
        request = self.request()
        schema = api.prepare(request, "invoices", "create")
        self.assertEqual({field["name"] for section in schema["sections"] for field in section["fields"]},
                         {"client_ref", "fecha", "metodo", "cuenta_financiera", "referencia"})
        for index in range(55):
            Producto.objects.create(empresa=self.empresa, nombre=f"Opciones {index:03}", tipo_item="servicio", controla_inventario=False, precio="1.00")
        options = api.options(request, "invoices", "create", "producto_id", page_size=50)
        self.assertEqual(len(options["data"]["items"]), 50)
        self.assertEqual(options["meta"]["total"], 56)
        self.assertTrue(options["meta"]["has_more"])

    def test_existing_tax_configuration_mismatch_never_repaired_by_native(self):
        request = self.request()
        payload = self.payload(request)
        ConfiguracionFacturacionEmpresa.objects.filter(empresa=self.empresa).update(precios_incluyen_impuesto=False)
        before = self.snapshot()
        with patch.object(original, "_precios_incluyen_impuesto", side_effect=AssertionError("No hidden setup")):
            for callback in (lambda: api.prepare(request, "invoices", "create"),
                             lambda: api.submit(request, "invoices", "create", payload)):
                with self.assertRaises(APIError) as error:
                    callback()
                self.assertEqual(error.exception.status, 503)
        self.assertEqual(before, self.snapshot())
