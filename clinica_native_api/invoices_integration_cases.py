"""Explicit approved-policy HTTP invoice QA; fabricated data, SQLite memory only.

Not auto-discovered: run in the reviewed private device-policy QA overlay with
the NoNetworkRunner. No production accounts, provider delivery or real PDFs.
"""

import base64
import gzip
import json
import os
import re
from datetime import datetime, timedelta, timezone as datetime_timezone
from decimal import Decimal
from unittest.mock import patch

from django.apps import apps
from django.contrib.sessions.models import Session
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from clinica.models import Paciente
from contabilidad.models import CuentaContable, CuentaFinanciera
from contabilidad.services import cargar_catalogo_base_honduras
from core.models import ConfiguracionAvanzadaEmpresa, EmpresaModulo, Modulo, RolSistema, Usuario
from facturacion import views as original
from facturacion.models import (
    CAI, BodegaInventario, Cliente, ConfiguracionFacturacionEmpresa, ExistenciaLoteBodega,
    Factura, InventarioProducto, LineaFactura, LoteInventario, MovimientoInventario,
    MovimientoLoteBodega, PagoFactura, Producto, ReciboPago, TipoImpuesto,
)

from . import device_integration_cases as device_cases, workflow_integration_cases as workflow_cases


@override_settings(CLINICA_NATIVE_API_ENABLED=True, CLINICA_NATIVE_WRITES_ENABLED=True)
class ApprovedNativeInvoicesIntegrationTests(TestCase):
    NOW = datetime(2026, 12, 19, 12, tzinfo=datetime_timezone.utc)
    PREFIX = "workspace/operations/invoices/"
    PRODUCT_PREFIX = "workspace/operations/invoice_products/"
    activate = device_cases.ApprovedDevicePolicyIntegrationTests.activate
    approve = device_cases.ApprovedDevicePolicyIntegrationTests.approve
    login = device_cases.ApprovedDevicePolicyIntegrationTests.login
    get_data = device_cases.ApprovedDevicePolicyIntegrationTests.get_data
    sanitized = staticmethod(workflow_cases.ApprovedNativeWorkflowIntegrationTests.sanitized)
    read = workflow_cases.ApprovedNativeWorkflowIntegrationTests.read
    post_json = workflow_cases.ApprovedNativeWorkflowIntegrationTests.post_json
    headers = staticmethod(workflow_cases.ApprovedNativeWorkflowIntegrationTests.headers)

    @classmethod
    def setUpTestData(cls):
        with patch("django.utils.timezone.now", return_value=cls.NOW):
            device_cases.ApprovedDevicePolicyIntegrationTests.setUpTestData.__func__(cls)
            cls.clients, cls.products, cls.stocks, cls.accounts, cls.cais, cls.patients = {}, {}, {}, {}, {}, {}
            cls.tax = TipoImpuesto.objects.create(nombre="ISV ficticio QA", porcentaje=15)
            for index, (slug, company) in enumerate(cls.companies.items()):
                for code in ("facturacion", "punto_venta"):
                    module, _ = Modulo.objects.get_or_create(codigo=code, defaults={"nombre": code})
                    EmpresaModulo.objects.get_or_create(empresa=company, modulo=module, defaults={"activo": True})
                ConfiguracionAvanzadaEmpresa.objects.get_or_create(empresa=company)
                ConfiguracionFacturacionEmpresa.objects.update_or_create(empresa=company,
                    defaults={"precios_incluyen_impuesto": True})
                # Configuration is seeded deliberately in synthetic fixtures,
                # never initialized by a native read or hidden inside a form.
                cargar_catalogo_base_honduras(company)
                cash = CuentaContable.objects.filter(empresa=company, tipo="activo", activa=True,
                    acepta_movimientos=True).order_by("pk").first()
                cls.accounts[slug] = CuentaFinanciera.objects.create(empresa=company,
                    nombre="Caja ficticia QA " + slug, tipo="caja", cuenta_contable=cash)
                cls.clients[slug] = Cliente.objects.create(empresa=company, nombre="Cliente ficticio " + slug,
                    rtn=f"0801199900{index:03d}", telefono="55555555")
                patient = Paciente.objects.get(empresa=company, expediente_codigo=f"D-{index}")
                patient.nombre = "Paciente sin vínculo ficticio " + slug
                patient.identidad = f"0801200000{index:03d}"
                patient.save(update_fields=["nombre", "identidad"])
                cls.patients[slug] = patient
                cls.products[slug] = Producto.objects.create(empresa=company,
                    nombre="Servicio ficticio " + slug, codigo="INV-S-" + slug, tipo_item="servicio",
                    controla_inventario=False, precio=Decimal("115.00"), impuesto_predeterminado=cls.tax)
                stock = Producto.objects.create(empresa=company, nombre="Producto inventariado ficticio " + slug,
                    codigo="INV-P-" + slug, tipo_item="producto", controla_inventario=True,
                    precio=Decimal("115.00"), costo_promedio=Decimal("20.00"), impuesto_predeterminado=cls.tax)
                warehouse = BodegaInventario.objects.create(empresa=company, nombre="Vitrina", tipo="vitrina")
                InventarioProducto.objects.create(empresa=company, producto=stock, existencias=4, valor_contable=80)
                lot = LoteInventario.objects.create(empresa=company, producto=stock, numero_lote="QA-FEFO-" + slug,
                    fecha_vencimiento=timezone.localdate() + timedelta(days=90), activo=True)
                ExistenciaLoteBodega.objects.create(empresa=company, bodega=warehouse, lote=lot, cantidad=4)
                cls.stocks[slug] = stock
                cls.cais[slug] = CAI.objects.create(empresa=company, numero_cai="CAI-INVOICE-QA-" + slug,
                    uso_documento="factura", establecimiento="001", punto_emision="001", tipo_documento="01",
                    rango_inicial=1, rango_final=1000, correlativo_actual=0,
                    fecha_activacion=timezone.localdate() - timedelta(days=30),
                    fecha_limite=timezone.localdate() + timedelta(days=90))

    def setUp(self):
        clock = patch("django.utils.timezone.now", return_value=self.NOW)
        clock.start()
        self.addCleanup(clock.stop)
        self.serial = 0
        for target in ("facturacion.views.enviar_documento_whatsapp", "facturacion.views.subir_documento_whatsapp",
                       "django.core.mail.EmailMessage.send", "django.core.mail.EmailMultiAlternatives.send"):
            transport = patch(target, side_effect=AssertionError("Invoice QA must not deliver messages"))
            blocked = transport.start()
            self.addCleanup(transport.stop)
            self.addCleanup(blocked.assert_not_called)

    @staticmethod
    def snapshot():
        result = {}
        for model in sorted(apps.get_models(include_auto_created=True), key=lambda model: model._meta.label_lower):
            if model is Session:
                continue
            rows = model._base_manager
            if model._meta.label_lower == "core.registroauditoria":
                # The original device gate intentionally audits denied access.
                # Keep all financial/clinical audit rows strict, not security
                # events that are an authorized effect of policy enforcement.
                rows = rows.exclude(modulo="Seguridad de acceso")
            result[model._meta.label_lower] = list(rows.order_by("pk").values())
        return result

    def logged(self, company=None, **extra):
        response = self.login(company, **extra)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()["token"]

    def actor_token(self, slug, *, legacy=False, **flags):
        self.serial += 1
        role = RolSistema.objects.create(nombre="Rol factura ficticia", codigo=f"invoice-qa-{self.serial}",
            es_rol_clinico=not legacy, usa_permisos_clinicos_granulares=not legacy,
            usa_permisos_clinicos_v2=not legacy, usa_permisos_acciones_v3=not legacy, **flags)
        actor = Usuario.objects.create_user(username=f"invoice-qa-{self.serial}", password=self.password,
            empresa=self.companies[slug], rol_sistema=role)
        response = self.client.post("/api/clinica/mobile/v1/auth/login/", json.dumps({
            "company_slug": slug, "username": actor.username, "password": self.password}),
            content_type="application/json", secure=True)
        self.assertEqual(response.status_code, 200, response.content)
        return actor, role, response.json()["token"]

    def no_domain_writes(self, callback):
        before = self.snapshot()
        with CaptureQueriesContext(connection) as captured:
            result = callback()
        writes = [query["sql"] for query in captured if re.match(
            r"\s*(?:INSERT|UPDATE|DELETE|REPLACE|CREATE|ALTER|DROP)\b", query["sql"], re.I)
            and "django_session" not in query["sql"].lower()]
        self.assertEqual(writes, [])
        self.assertEqual(self.snapshot(), before)
        return result

    def save(self, token, schema, fields, *, prefix=None, credential=None, status=200):
        response = self.post_json(token, (prefix or self.PREFIX) + "?action=create", schema["data"], fields, credential)
        self.assertEqual(response.status_code, status, response.content)
        return response.json()

    def fields(self, slug="hospital_mia", *, patient=False, stock=False, **changes):
        fields = {"client_ref": {"kind": "patient" if patient else "client",
                  "id": (self.patients if patient else self.clients)[slug].pk},
            "fecha": "2026-12-18", "metodo": "efectivo", "cuenta_financiera": str(self.accounts[slug].pk),
            "referencia": "Factura sintética QA", "lines": [{
                "producto_id": str((self.stocks if stock else self.products)[slug].pk),
                "cantidad": "2.00", "precio_unitario": "115.00", "comentario": "Nota ficticia de la línea"}]}
        fields.update(changes)
        return fields

    def form(self, token, *, prefix=None, credential=None):
        return self.read(token, (prefix or self.PREFIX) + "form/?action=create", credential)

    def test_four_company_pure_reads_original_save_pdf_ticket_replay_and_wire(self):
        corpus = {}
        for slug, company in self.companies.items():
            token = self.logged(company)
            with patch.object(original, "_buscar_clientes_pos", side_effect=AssertionError("Search cannot synchronize patients")):
                def reads():
                    return {"bootstrap": self.read(token, "bootstrap/"), "catalog": self.read(token, "workspace/"),
                        "invoice_form": self.form(token), "invoices_before": self.read(token, self.PREFIX),
                        "invoice_product_form": self.form(token, prefix=self.PRODUCT_PREFIX),
                        "options": {field: self.read(token, self.PREFIX + "options/?action=create&field=" + field
                            + ("&q=Paciente" if field == "client_ref" else ""))
                            for field in ("client_ref", "producto_id", "cuenta_financiera")}}
                vector = self.no_domain_writes(reads)
            self.assertEqual(vector["invoice_form"]["data"]["scope"], {
                "family": "operations", "feature": "invoices", "action": "create", "record_id": None, "patient_id": None})
            self.assertEqual(vector["invoice_form"]["data"]["invoice"]["max_lines"], 100)
            self.assertEqual({field["name"] for section in vector["invoice_form"]["data"]["sections"]
                              for field in section["fields"]},
                             {"client_ref", "fecha", "metodo", "cuenta_financiera", "referencia"})
            foreign_product_ids = {product.pk for key, product in self.products.items() if key != slug}
            own_product_ids = {item["id"] for item in vector["options"]["producto_id"]["data"]["items"]}
            self.assertFalse(own_product_ids & foreign_product_ids)
            created = self.save(token, vector["invoice_form"], self.fields(slug))
            row = Factura.objects.get(pk=created["data"]["id"])
            self.assertEqual((row.empresa_id, row.cliente_id), (company.pk, self.clients[slug].pk))
            self.assertEqual((row.estado, row.estado_pago, row.moneda), ("emitida", "pagado", "HNL"))
            self.assertEqual((row.subtotal, row.impuesto, row.total), (Decimal("200.00"), Decimal("30.00"), Decimal("230.00")))
            self.assertEqual(str(row.fecha_emision), "2026-12-18")
            self.assertEqual(row.fecha_vencimiento, row.fecha_emision)
            self.assertEqual(row.lineas.get().comentario, "Nota ficticia de la línea")
            payment = row.pagos_facturacion.get()
            self.assertEqual((payment.fecha, payment.monto, payment.cuenta_financiera_id),
                             (row.fecha_emision, row.total, self.accounts[slug].pk))
            self.assertTrue(ReciboPago.objects.filter(pago=payment, empresa=company).exists())
            self.cais[slug].refresh_from_db()
            self.assertEqual(self.cais[slug].correlativo_actual, 1)
            before_replay = self.snapshot()
            self.assertEqual(self.save(token, vector["invoice_form"], self.fields(slug)), created)
            self.assertEqual(self.snapshot(), before_replay)
            vector.update(invoice_created=created, invoices=self.read(token, self.PREFIX),
                invoice_detail=self.read(token, self.PREFIX + f"{row.pk}/"))
            self.assertFalse(vector["invoice_detail"]["data"]["can_edit"])
            self.assertFalse(vector["invoice_detail"]["data"]["invoice"]["can_ticket"])
            self.assertEqual(vector["invoice_detail"]["data"].get("actions", []), [])
            with patch.object(original, "HTML") as html, patch.object(original, "_obtener_logo_url", return_value=""):
                html.return_value.write_pdf.return_value = b"%PDF synthetic original invoice"
                for kind in ("pdf", "ticket"):
                    response = self.no_domain_writes(lambda: self.get_data(token,
                        self.PREFIX + f"{row.pk}/document/?kind={kind}"))
                    self.assertEqual(response.status_code, 200 if kind == "pdf" else 503, response.content)
                    if kind == "pdf":
                        self.assertEqual(response.content, b"%PDF synthetic original invoice")
                    else:
                        self.assertEqual(response.json()["code"], "document_unavailable")
                    self.assertIn("no-store", response["Cache-Control"])
            corpus[slug] = self.sanitized(vector)
        if os.environ.get("CLINICA_NATIVE_EXPORT_INVOICES_WIRE") == "1":
            encoded = json.dumps(corpus, ensure_ascii=False, separators=(",", ":"))
            for forbidden in ('"token"', '"password"', '"device_credential"', '"source_device_credential"'):
                self.assertNotIn(forbidden, encoded)
            print("NATIVE_SYNTHETIC_INVOICES_WIRE=" + base64.b64encode(gzip.compress(encoded.encode(), mtime=0)).decode())

    def test_tenant_client_patient_product_account_ids_and_unknown_fields_fail_without_writes(self):
        for slug, company in self.companies.items():
            token = self.logged(company)
            other = next(name for name in self.companies if name != slug)
            vectors = [self.fields(slug, client_ref={"kind": "client", "id": self.clients[other].pk}),
                self.fields(slug, client_ref={"kind": "patient", "id": self.patients[other].pk}),
                self.fields(slug, cuenta_financiera=str(self.accounts[other].pk)),
                self.fields(slug, empresa=str(self.companies[other].pk)),
                self.fields(slug, numero_factura="001-001-01-00000099"),
                self.fields(slug, estado="borrador")]
            foreign_line = self.fields(slug)
            foreign_line["lines"][0]["producto_id"] = str(self.products[other].pk)
            vectors.append(foreign_line)
            for fields in vectors:
                schema = self.form(token)
                before = self.snapshot()
                response = self.post_json(token, self.PREFIX + "?action=create", schema["data"], fields)
                self.assertIn(response.status_code, (400, 403, 404, 422), response.content)
                self.assertEqual(self.snapshot(), before)

    def test_unlinked_patient_is_only_synchronized_by_confirmed_atomic_save(self):
        for slug, company in self.companies.items():
            token = self.logged(company)
            patient = self.patients[slug]
            self.assertIsNone(patient.cliente_id)
            candidates = self.no_domain_writes(lambda: self.read(token,
                self.PREFIX + "options/?action=create&field=client_ref&q=Paciente"))
            self.assertTrue(any(item["id"] == patient.pk and item["kind"] == "patient"
                                for item in candidates["data"]["items"]))
            schema = self.form(token)
            fields = self.fields(slug, patient=True)
            before = self.snapshot()
            with patch.object(original, "_guardar_venta_pos", side_effect=RuntimeError("Synthetic fiscal failure")):
                response = self.post_json(token, self.PREFIX + "?action=create", schema["data"], fields)
            self.assertEqual(response.status_code, 503, response.content)
            self.assertEqual(self.snapshot(), before)
            created = self.save(token, schema, fields)
            patient.refresh_from_db()
            row = Factura.objects.get(pk=created["data"]["id"])
            self.assertEqual(patient.cliente_id, row.cliente_id)
            self.assertEqual(row.cliente.empresa_id, patient.empresa_id)
            self.assertEqual(row.cliente.nombre, patient.nombre)
            after = self.snapshot()
            self.assertEqual(self.save(token, schema, fields), created)
            self.assertEqual(self.snapshot(), after)

    def test_stale_linked_patient_name_and_phone_remain_searchable_without_get_synchronization(self):
        for index, (slug, company) in enumerate(self.companies.items()):
            token = self.logged(company)
            patient, client = self.patients[slug], self.clients[slug]
            current_name, current_phone = "Nombre actualizado ficticio " + slug, f"9955500{index}"
            # A valid own-company link with stale customer contact values.
            # Search must not synchronize or conceal the current patient.
            Paciente.objects.filter(pk=patient.pk).update(cliente=client, nombre=current_name, telefono=current_phone)
            for query in ("actualizado", current_phone):
                candidates = self.no_domain_writes(lambda: self.read(token, self.PREFIX
                    + "options/?action=create&field=client_ref&q=" + query))
                self.assertTrue(any(item["id"] == patient.pk and item["kind"] == "patient"
                                    for item in candidates["data"]["items"]), candidates)
            client.refresh_from_db()
            self.assertNotEqual(client.nombre, current_name)
            self.assertNotEqual(client.telefono, current_phone)
            schema = self.form(token)
            saved = self.save(token, schema, self.fields(slug, patient=True))
            client.refresh_from_db()
            self.assertEqual((client.nombre, client.telefono), (current_name, current_phone))
            self.assertEqual(Factura.objects.get(pk=saved["data"]["id"]).cliente_id, client.pk)
            after = self.snapshot()
            self.assertEqual(self.save(token, schema, self.fields(slug, patient=True)), saved)
            self.assertEqual(self.snapshot(), after)

    def test_receipt_failure_rolls_back_fiscal_number_stock_payment_customer_and_audit(self):
        token = self.logged()
        schema = self.form(token)
        fields = self.fields(patient=True, stock=True)
        before = self.snapshot()
        with patch("clinica_native_api.mutations._store", side_effect=RuntimeError("Synthetic receipt failure")):
            response = self.post_json(token, self.PREFIX + "?action=create", schema["data"], fields)
        self.assertEqual(response.status_code, 503, response.content)
        self.assertEqual(self.snapshot(), before)
        created = self.save(token, schema, fields)
        invoice = Factura.objects.get(pk=created["data"]["id"])
        self.assertEqual(MovimientoInventario.objects.filter(factura=invoice, tipo="salida_factura").count(), 1)
        self.assertEqual(MovimientoLoteBodega.objects.filter(factura=invoice, tipo="salida_factura").count(), 1)
        self.assertEqual(InventarioProducto.objects.get(producto=self.stocks["hospital_mia"]).existencias, Decimal("2.00"))
        after = self.snapshot()
        self.assertEqual(self.save(token, schema, fields), created)
        self.assertEqual(self.snapshot(), after)

    def test_insufficient_fefo_stock_does_not_consume_cai_or_leave_partial_payment(self):
        token = self.logged()
        fields = self.fields(stock=True)
        fields["lines"][0]["cantidad"] = "5.00"
        schema = self.form(token)
        before = self.snapshot()
        response = self.post_json(token, self.PREFIX + "?action=create", schema["data"], fields)
        self.assertEqual(response.status_code, 422, response.content)
        self.assertEqual(self.snapshot(), before)

    def test_revision_and_payload_conflicts_do_not_issue_a_second_invoice(self):
        token = self.logged()
        schema = self.form(token)
        Producto.objects.filter(pk=self.products["hospital_mia"].pk).update(precio=Decimal("120.00"))
        before = self.snapshot()
        response = self.post_json(token, self.PREFIX + "?action=create", schema["data"], self.fields())
        self.assertEqual(response.status_code, 409, response.content)
        self.assertEqual(self.snapshot(), before)
        schema = self.form(token)
        created = self.save(token, schema, self.fields())
        after = self.snapshot()
        self.save(token, schema, self.fields(referencia="Payload alterado"), status=409)
        self.assertEqual(self.snapshot(), after)
        self.assertEqual(Factura.objects.filter(pk=created["data"]["id"]).count(), 1)

    def test_create_read_print_and_readonly_authority_are_independent(self):
        company = self.companies["serviciosmedicos"]
        token = self.logged(company)
        created = self.save(token, self.form(token), self.fields(company.slug))
        pk = created["data"]["id"]
        _, _, creator = self.actor_token(company.slug, puede_punto_venta=True)
        self.assertEqual(self.get_data(creator, self.PREFIX + "form/?action=create").status_code, 200)
        for path in (self.PREFIX, self.PREFIX + f"{pk}/", self.PREFIX + f"{pk}/document/"):
            self.assertEqual(self.get_data(creator, path).status_code, 403)
        _, _, reader = self.actor_token(company.slug, puede_ver_facturas=True)
        self.assertEqual(self.get_data(reader, self.PREFIX).status_code, 200)
        self.assertEqual(self.get_data(reader, self.PREFIX + "form/?action=create").status_code, 403)
        self.assertEqual(self.get_data(reader, self.PREFIX + f"{pk}/document/").status_code, 403)
        _, _, printer = self.actor_token(company.slug, puede_imprimir_facturas=True)
        with patch.object(original, "HTML") as html, patch.object(original, "_obtener_logo_url", return_value=""):
            html.return_value.write_pdf.return_value = b"%PDF print-only synthetic"
            self.assertEqual(self.get_data(printer, self.PREFIX + f"{pk}/document/").status_code, 200)
        self.assertEqual(self.get_data(printer, self.PREFIX).status_code, 403)
        _, _, readonly = self.actor_token(company.slug, puede_punto_venta=True, puede_ver_facturas=True,
                                          puede_imprimir_facturas=True, solo_lectura_facturacion=True)
        self.assertEqual(self.get_data(readonly, self.PREFIX).status_code, 200)
        self.assertEqual(self.get_data(readonly, self.PREFIX + "form/?action=create").status_code, 403)
        _, _, legacy = self.actor_token(company.slug, legacy=True, puede_ver_facturas=True)
        with patch.object(original, "HTML") as html, patch.object(original, "_obtener_logo_url", return_value=""):
            html.return_value.write_pdf.return_value = b"%PDF legacy synthetic"
            self.assertEqual(self.get_data(legacy, self.PREFIX + f"{pk}/document/").status_code, 200)

    def test_product_create_permission_is_separate_and_grants_are_not_interchangeable(self):
        company = self.companies["serviciosmedicos"]
        _, _, token = self.actor_token(company.slug, puede_punto_venta=True, puede_crear_productos=True)
        invoice_schema = self.form(token)
        product_schema = self.form(token, prefix=self.PRODUCT_PREFIX)
        fields = {"nombre": "Servicio auxiliar ficticio", "codigo": "INLINE-QA", "precio": "115.00",
            "tipo_item": "servicio", "impuesto_id": str(self.tax.pk), "controla_inventario": False,
            "descripcion": "Auxiliar de factura sin lectura de inventario"}
        before = self.snapshot()
        self.save(token, invoice_schema, fields, prefix=self.PRODUCT_PREFIX, status=409)
        self.assertEqual(self.snapshot(), before)
        created = self.save(token, product_schema, fields, prefix=self.PRODUCT_PREFIX)
        product = Producto.objects.get(pk=created["data"]["id"])
        self.assertEqual(product.empresa_id, company.pk)
        after = self.snapshot()
        self.assertEqual(self.save(token, product_schema, fields, prefix=self.PRODUCT_PREFIX), created)
        self.assertEqual(self.snapshot(), after)
        self.assertEqual(self.get_data(token, "products/?mode=stock").status_code, 403)
        # Original catalogue changes require a refreshed invoice grant while
        # the client keeps its unsaved customer/lines in memory.
        self.save(token, invoice_schema, self.fields(company.slug), status=409)

    def test_revoked_pos_permission_denies_successful_replay_before_any_save(self):
        _, role, token = self.actor_token("serviciosmedicos", puede_punto_venta=True)
        schema = self.form(token)
        self.save(token, schema, self.fields("serviciosmedicos"))
        RolSistema.objects.filter(pk=role.pk).update(puede_punto_venta=False)
        before = self.snapshot()
        self.save(token, schema, self.fields("serviciosmedicos"), status=403)
        self.assertEqual(self.snapshot(), before)

    def test_actual_device_revocation_blocks_replay_but_own_satellite_invoice_needs_no_mirror_gate(self):
        _, approval, credential = self.approve()
        token = self.logged(device_credential=credential)
        schema = self.form(token, credential=credential)
        self.save(token, schema, self.fields(), credential=credential)
        approval.revocado = True
        approval.save(update_fields=["revocado"])
        before = self.snapshot()
        self.save(token, schema, self.fields(), credential=credential, status=403)
        self.assertEqual(self.snapshot(), before)
        satellite = self.companies["serviciosmedicos"]
        other_token = self.logged(satellite)
        self.assertEqual(self.get_data(other_token, self.PREFIX).status_code, 200)
        self.assertEqual(self.get_data(other_token, self.PREFIX + "form/?action=create").status_code, 200)

    def test_foreign_detail_and_pdf_never_read_other_company_or_repair_missing_configuration(self):
        foreign_token = self.logged(self.companies["medical_spa"])
        foreign = self.save(foreign_token, self.form(foreign_token), self.fields("medical_spa"))["data"]["id"]
        token = self.logged()
        before = self.snapshot()
        for suffix in (f"{foreign}/", f"{foreign}/document/", f"{foreign}/document/?kind=ticket"):
            self.assertEqual(self.get_data(token, self.PREFIX + suffix).status_code, 404)
        self.assertEqual(self.snapshot(), before)
        own = self.save(token, self.form(token), self.fields())["data"]["id"]
        ConfiguracionFacturacionEmpresa.objects.filter(empresa=self.hospital).delete()
        before = self.snapshot()
        self.assertEqual(self.get_data(token, self.PREFIX + "form/?action=create").status_code, 503)
        self.assertEqual(self.get_data(token, self.PREFIX + f"{own}/document/").status_code, 503)
        self.assertEqual(self.snapshot(), before)

    def test_imported_cross_company_customer_fails_closed_even_when_search_does_not_match(self):
        token = self.logged()
        own = self.save(token, self.form(token), self.fields())["data"]["id"]
        # Simulate an imported legacy inconsistency without invoking save(),
        # whose original full_clean already prevents this relation normally.
        Factura.objects.filter(pk=own).update(cliente=self.clients["medical_spa"])
        before = self.snapshot()
        with patch.object(original, "HTML") as html:
            for path in (self.PREFIX, self.PREFIX + "?q=No coincide", self.PREFIX + f"{own}/",
                         self.PREFIX + f"{own}/document/"):
                response = self.get_data(token, path)
                self.assertIn(response.status_code, (403, 409), response.content)
                self.assertNotIn(self.clients["medical_spa"].nombre, response.content.decode())
            html.assert_not_called()
        self.assertEqual(self.snapshot(), before)

    def test_pos_only_actor_cannot_silently_repair_existing_invoice_configuration(self):
        slug = "serviciosmedicos"
        _, _, token = self.actor_token(slug, puede_punto_venta=True)
        schema = self.form(token)
        ConfiguracionFacturacionEmpresa.objects.filter(empresa=self.companies[slug]).update(precios_incluyen_impuesto=False)
        before = self.snapshot()
        self.assertEqual(self.get_data(token, self.PREFIX + "form/?action=create").status_code, 503)
        self.save(token, schema, self.fields(slug), status=503)
        self.assertEqual(self.snapshot(), before)
