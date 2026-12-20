"""Opt-in real-policy HTTP action QA; fabricated records, SQLite memory only.

Run in the reviewed private device-policy overlay with NoNetworkRunner. This
module never modifies that policy, sends a real message or exports credentials.
"""

import base64
import gzip
import json
import os
from copy import deepcopy
from decimal import Decimal
from unittest.mock import patch

from django.contrib.sessions.models import Session
from django.db import connection
from django.test import TransactionTestCase, override_settings

from core.models import ConfiguracionAvanzadaEmpresa, RegistroAuditoria
from crm.models import ConfiguracionCRM
from crm.services import WhatsAppAPIError
from facturacion import views as original
from facturacion.models import Factura, LineaFactura, PagoFactura, ReciboPago

from . import invoice_delivery, invoices_integration_cases as fixture


@override_settings(CLINICA_NATIVE_API_ENABLED=True, CLINICA_NATIVE_WRITES_ENABLED=True)
class ApprovedNativeInvoiceActionsIntegrationTests(TransactionTestCase):
    NOW = fixture.ApprovedNativeInvoicesIntegrationTests.NOW
    PREFIX = fixture.ApprovedNativeInvoicesIntegrationTests.PREFIX
    login = fixture.ApprovedNativeInvoicesIntegrationTests.login
    logged = fixture.ApprovedNativeInvoicesIntegrationTests.logged
    actor_token = fixture.ApprovedNativeInvoicesIntegrationTests.actor_token
    activate = fixture.ApprovedNativeInvoicesIntegrationTests.activate
    approve = fixture.ApprovedNativeInvoicesIntegrationTests.approve
    get_data = fixture.ApprovedNativeInvoicesIntegrationTests.get_data
    read = fixture.ApprovedNativeInvoicesIntegrationTests.read
    post_json = fixture.ApprovedNativeInvoicesIntegrationTests.post_json
    headers = staticmethod(fixture.ApprovedNativeInvoicesIntegrationTests.headers)
    sanitized = staticmethod(fixture.ApprovedNativeInvoicesIntegrationTests.sanitized)
    snapshot = staticmethod(fixture.ApprovedNativeInvoicesIntegrationTests.snapshot)
    no_domain_writes = fixture.ApprovedNativeInvoicesIntegrationTests.no_domain_writes

    def setUp(self):
        clock = patch("django.utils.timezone.now", return_value=self.NOW)
        clock.start()
        self.addCleanup(clock.stop)
        fixture.ApprovedNativeInvoicesIntegrationTests.setUpTestData.__func__(type(self))
        ConfiguracionAvanzadaEmpresa.objects.all().update(permite_cai_historico=True)
        self.serial = 0
        for company in self.companies.values():
            ConfiguracionCRM.objects.create(empresa=company, whatsapp_activo=True,
                whatsapp_token="SYNTHETIC-PROVIDER-TOKEN-NOT-FOR-EXPORT",
                whatsapp_phone_number_id="SYNTHETIC-PROVIDER-ID-NOT-FOR-EXPORT")
        for target in ("facturacion.views.enviar_documento_whatsapp", "facturacion.views.subir_documento_whatsapp",
                       "django.core.mail.EmailMessage.send", "django.core.mail.EmailMultiAlternatives.send"):
            guard = patch(target, side_effect=AssertionError("No live delivery in invoice action QA"))
            blocked = guard.start()
            self.addCleanup(guard.stop)
            self.addCleanup(blocked.assert_not_called)

    def invoice(self, slug="hospital_mia", *, state="emitida", two_lines=False):
        row = Factura.objects.create(empresa=self.companies[slug], cliente=self.clients[slug],
            estado=state, fecha_emision=self.NOW.date())
        for index in range(2 if two_lines else 1):
            LineaFactura.objects.create(factura=row, producto=self.products[slug], impuesto=self.tax,
                cantidad=1, precio_unitario=100, descripcion_manual=f"Descripción ficticia original {index}",
                comentario=f"Nota ficticia original {index}")
        row.calcular_totales()
        row.save(update_fields=["subtotal", "impuesto", "total", "total_lempiras"])
        return row

    @staticmethod
    def path(row, action, *, form=False, payment=None):
        return f"invoices/{row.pk}/actions/{action}/" + ("form/" if form else "") + (
            f"?payment_id={payment.pk}" if payment is not None else "")

    def form(self, token, row, action, *, payment=None, credential=None):
        return self.no_domain_writes(lambda: self.read(token,
            self.path(row, action, form=True, payment=payment), credential))

    def save(self, token, row, action, schema, fields, *, payment=None, credential=None, expected=200):
        if hasattr(self, "wire_requests"):
            self.wire_requests[action] = deepcopy(fields)
        response = self.post_json(token, self.path(row, action, payment=payment), schema["data"], fields, credential)
        self.assertEqual(response.status_code, expected, response.content)
        self.assertIn("no-store", response["Cache-Control"])
        self.assertFalse(response.cookies)
        return response.json()

    def detail(self, token, row):
        return self.no_domain_writes(lambda: self.read(token, self.PREFIX + f"{row.pk}/"))

    def payment_fields(self, slug="hospital_mia", **changes):
        fields = {"payment_mode": "simple", "fecha": "2026-12-19", "monto": "10.00", "metodo": "efectivo",
            "cuenta_financiera": str(self.accounts[slug].pk), "referencia": "Cobro ficticio HTTP QA"}
        fields.update(changes)
        return fields

    def edit_fields(self, row, slug="hospital_mia"):
        first = row.lineas.order_by("pk").first()
        return {"motivo_auditoria": "Corrección ficticia HTTP de factura", "lines": [{"id": str(first.pk),
            "producto": str(self.products[slug].pk), "cantidad": "2.00", "precio_unitario": "100.00",
            "descuento_porcentaje": "0.00", "comentario": "Nota ficticia corregida HTTP", "impuesto": str(self.tax.pk)},
            {"id": "", "producto": str(self.products[slug].pk), "cantidad": "1.00", "precio_unitario": "100.00",
             "descuento_porcentaje": "0.00", "comentario": "Línea nueva ficticia HTTP", "impuesto": str(self.tax.pk)}]}

    def replay_without_writes(self, token, row, action, schema, fields, first, *, payment=None):
        before = self.snapshot()
        self.assertEqual(self.save(token, row, action, schema, fields, payment=payment), first)
        self.assertEqual(self.snapshot(), before)

    def delivery_vectors(self, token, row):
        result = {}
        result["delivery_form"] = self.form(token, row, "send")
        self.assertEqual(result["delivery_form"]["data"]["scope"],
            {"invoice_id": row.pk, "action": "send", "payment_id": None})
        def upload(config, path, content_type):
            self.assertFalse(connection.in_atomic_block)
            stored = Session.objects.get(pk=token[4:]).get_decoded()[invoice_delivery.SESSION_KEY]
            self.assertEqual(stored[-1]["status"], "unknown")
            return "SYNTHETIC-MEDIA-NOT-FOR-EXPORT"
        with patch.object(original, "_generar_factura_pdf_bytes", return_value=b"%PDF SYNTHETIC HTTP QA"), \
                patch.object(original, "subir_documento_whatsapp", side_effect=upload) as uploaded, \
                patch.object(original, "enviar_documento_whatsapp", return_value={"messages": [{"id": "SYNTHETIC-MESSAGE"}]}) as sent:
            result["delivery_sent"] = self.save(token, row, "send", result["delivery_form"], {"confirm": True})
            self.replay_without_writes(token, row, "send", result["delivery_form"], {"confirm": True}, result["delivery_sent"])
            uploaded.assert_called_once()
            sent.assert_called_once()
        result["delivery_detail"] = self.detail(token, row)
        self.assertEqual(result["delivery_detail"]["data"]["delivery"]["status"], "sent")
        self.assertNotIn("send", {item["action"] for item in result["delivery_detail"]["data"]["actions"]})
        unknown = self.invoice(row.empresa.slug)
        unknown_form = self.form(token, unknown, "send")
        result["delivery_unknown_form"] = unknown_form
        with patch.object(original, "_generar_factura_pdf_bytes", return_value=b"%PDF SYNTHETIC HTTP QA"), \
                patch.object(original, "subir_documento_whatsapp", side_effect=upload), \
                patch.object(original, "enviar_documento_whatsapp", side_effect=WhatsAppAPIError("SYNTHETIC-PRIVATE-PROVIDER-ERROR")) as failed:
            result["delivery_unknown"] = self.save(token, unknown, "send", unknown_form, {"confirm": True})
            self.assertEqual(result["delivery_unknown"]["data"]["status"], "unknown")
            self.assertEqual(result["delivery_unknown"]["data"]["id"], unknown_form["data"]["resource_id"])
            self.replay_without_writes(token, unknown, "send", unknown_form, {"confirm": True}, result["delivery_unknown"])
            failed.assert_called_once()
        result["delivery_detail_unknown"] = self.detail(token, unknown)
        self.assertEqual(result["delivery_detail_unknown"]["data"]["delivery"]["status"], "unknown")
        blocked = self.get_data(token, self.path(unknown, "send", form=True))
        self.assertEqual((blocked.status_code, blocked.json()["code"]), (409, "delivery_unknown"))
        return result

    def test_four_company_http_actions_original_audits_receipts_replays_and_wire(self):
        corpus = {}
        for index, (slug, company) in enumerate(self.companies.items()):
            token = self.logged(company)
            row = self.invoice(slug, two_lines=True)
            first, removed = list(row.lineas.order_by("pk"))
            vector = {"bootstrap": self.read(token, "bootstrap/"), "detail_before": self.detail(token, row)}
            vector["requests"] = self.wire_requests = {}
            vector["malformed_scope"] = {}
            for name, suffix in (("payment_on_date", "form/?payment_id=1"),
                    ("duplicate_payment", "form/?payment_id=1&payment_id=1"),
                    ("external_company", "form/?empresa_id=1")):
                rejected = self.no_domain_writes(lambda suffix=suffix: self.get_data(token,
                    self.path(row, "date") + suffix))
                self.assertEqual(rejected.status_code, 400)
                vector["malformed_scope"][name] = rejected.json()
            actions = {item["action"] for item in vector["detail_before"]["data"]["actions"]}
            self.assertTrue({"edit", "date", "fiscal", "void", "delete_historical", "payment_create", "send"} <= actions)
            vector["edit_form"] = self.form(token, row, "edit")
            self.assertEqual([line["id"] for line in vector["edit_form"]["data"]["purchase"]["lines"]],
                [str(first.pk), str(removed.pk)])
            for field, key in (("producto", "edit_options_product"), ("impuesto", "edit_options_tax")):
                vector[key] = self.no_domain_writes(lambda field=field: self.read(token,
                    self.path(row, "edit") + f"options/?field={field}"))
            fields = self.edit_fields(row, slug)
            vector["edit_saved"] = self.save(token, row, "edit", vector["edit_form"], fields)
            self.replay_without_writes(token, row, "edit", vector["edit_form"], fields, vector["edit_saved"])
            self.assertFalse(LineaFactura.objects.filter(pk=removed.pk).exists())
            first.refresh_from_db()
            self.assertEqual((first.cantidad, first.comentario, first.descripcion_manual),
                (Decimal("2"), "Nota ficticia corregida HTTP", "Descripción ficticia original 0"))
            self.assertEqual(row.lineas.count(), 2)
            self.assertTrue(RegistroAuditoria.objects.filter(empresa=company, objeto_id=str(row.pk),
                cambios__accion_factura__nuevo="editar").exists())
            vector["detail_after_edit"] = self.detail(token, row)
            vector["date_form"] = self.form(token, row, "date")
            fields = {"fecha_emision": "2026-12-18", "motivo_auditoria": "Fecha ficticia HTTP revisada"}
            vector["date_saved"] = self.save(token, row, "date", vector["date_form"], fields)
            self.replay_without_writes(token, row, "date", vector["date_form"], fields, vector["date_saved"])
            row.refresh_from_db()
            self.assertEqual(str(row.fecha_emision), "2026-12-18")
            self.assertTrue(RegistroAuditoria.objects.filter(empresa=company, objeto_id=str(row.pk),
                cambios__accion_factura__nuevo="cambiar_fecha").exists())
            vector["fiscal_form"] = self.form(token, row, "fiscal")
            fields = {"numero_factura": f"001-001-01-{900 + index:08d}", "motivo": "Corrección fiscal ficticia HTTP QA"}
            paid_before = list(row.pagos_facturacion.values())
            vector["fiscal_saved"] = self.save(token, row, "fiscal", vector["fiscal_form"], fields)
            self.replay_without_writes(token, row, "fiscal", vector["fiscal_form"], fields, vector["fiscal_saved"])
            self.assertEqual(row.correcciones_numero.count(), 1)
            self.assertEqual(list(row.pagos_facturacion.values()), paid_before)
            vector["void_form"] = self.form(token, row, "void")
            fields = {"motivo": "Anulación ficticia HTTP QA", "confirmacion": True}
            vector["voided"] = self.save(token, row, "void", vector["void_form"], fields)
            self.replay_without_writes(token, row, "void", vector["void_form"], fields, vector["voided"])
            row.refresh_from_db()
            self.assertEqual((row.estado, row.total), ("anulada", Decimal("0")))
            draft = self.invoice(slug, state="borrador")
            draft_pk = draft.pk
            vector["draft_detail"] = self.detail(token, draft)
            vector["delete_draft_form"] = self.form(token, draft, "delete_draft")
            fields = {"motivo": "Borrador ficticio duplicado HTTP QA", "confirmacion": "ELIMINAR"}
            vector["deleted_draft"] = self.save(token, draft, "delete_draft", vector["delete_draft_form"], fields)
            self.assertFalse(Factura.objects.filter(pk=draft_pk).exists())
            self.replay_without_writes(token, draft, "delete_draft", vector["delete_draft_form"], fields, vector["deleted_draft"])
            historical = self.invoice(slug)
            historical_pk = historical.pk
            vector["delete_historical_form"] = self.form(token, historical, "delete_historical")
            vector["deleted_historical"] = self.save(token, historical, "delete_historical", vector["delete_historical_form"], fields)
            self.assertFalse(Factura.objects.filter(pk=historical_pk).exists())
            self.replay_without_writes(token, historical, "delete_historical", vector["delete_historical_form"], fields, vector["deleted_historical"])
            payment_row = self.invoice(slug)
            vector["payment_create_form"] = self.form(token, payment_row, "payment_create")
            fields = self.payment_fields(slug)
            vector["payment_created"] = self.save(token, payment_row, "payment_create", vector["payment_create_form"], fields)
            self.replay_without_writes(token, payment_row, "payment_create", vector["payment_create_form"], fields, vector["payment_created"])
            payment = payment_row.pagos_facturacion.get()
            vector["detail_after_payment"] = self.detail(token, payment_row)
            self.assertTrue(vector["detail_after_payment"]["data"]["payments"][0]["can_document"])
            receipt_path = f"invoices/{payment_row.pk}/payments/{payment.pk}/receipt/"
            with patch.object(original, "HTML") as renderer, patch.object(original, "_obtener_logo_url", return_value=""):
                renderer.return_value.write_pdf.return_value = b"%PDF SYNTHETIC ORIGINAL RECEIPT"
                document = self.no_domain_writes(lambda: self.get_data(token, receipt_path))
                self.assertEqual(document.status_code, 200, document.content)
                self.assertEqual(document.content, b"%PDF SYNTHETIC ORIGINAL RECEIPT")
                self.assertIn("no-store", document["Cache-Control"])
            vector["payment_edit_form"] = self.form(token, payment_row, "payment_edit", payment=payment)
            fields = self.payment_fields(slug, monto="15.00", referencia="Cobro ficticio corregido HTTP QA")
            vector["payment_edited"] = self.save(token, payment_row, "payment_edit", vector["payment_edit_form"], fields, payment=payment)
            payment.refresh_from_db()
            self.assertEqual(payment.monto, Decimal("15"))
            self.assertEqual(ReciboPago.objects.filter(pago=payment, empresa=company).count(), 1)
            vector["payment_void_form"] = self.form(token, payment_row, "payment_void", payment=payment)
            fields = {"fecha_anulacion": "2026-12-19", "motivo": "Cobro ficticio anulado HTTP QA"}
            vector["payment_voided"] = self.save(token, payment_row, "payment_void", vector["payment_void_form"], fields, payment=payment)
            self.replay_without_writes(token, payment_row, "payment_void", vector["payment_void_form"], fields, vector["payment_voided"], payment=payment)
            payment.refresh_from_db()
            self.assertTrue(payment.anulado)
            vector.update(self.delivery_vectors(token, self.invoice(slug)))
            _, _, readonly = self.actor_token(slug, puede_ver_facturas=True, solo_lectura_facturacion=True)
            vector["readonly_bootstrap"] = self.read(readonly, "bootstrap/")
            vector["readonly_detail"] = self.detail(readonly, payment_row)
            self.assertEqual(vector["readonly_detail"]["data"]["actions"], [])
            self.assertFalse(vector["readonly_bootstrap"]["capabilities"]["invoice_send"])
            corpus[slug] = self.sanitized(vector)
        if os.environ.get("CLINICA_NATIVE_EXPORT_INVOICE_ACTIONS_WIRE") == "1":
            encoded = json.dumps(corpus, ensure_ascii=False, separators=(",", ":"))
            for forbidden in ('"token"', '"password"', '"device_credential"', '"source_device_credential"',
                    "SYNTHETIC-PROVIDER", "SYNTHETIC-MEDIA", "SYNTHETIC-MESSAGE", "PRIVATE-PROVIDER"):
                self.assertNotIn(forbidden, encoded)
            print("NATIVE_SYNTHETIC_INVOICE_ACTIONS_WIRE=" + base64.b64encode(gzip.compress(encoded.encode(), mtime=0)).decode())

    def test_four_company_foreign_invoice_payment_lines_accounts_and_closed_scope_never_write(self):
        rows = {slug: self.invoice(slug, two_lines=True) for slug in self.companies}
        for slug, company in self.companies.items():
            token = self.logged(company)
            row = rows[slug]
            other = next(key for key in self.companies if key != slug)
            foreign = rows[other]
            response = self.no_domain_writes(lambda: self.get_data(token, self.path(foreign, "edit", form=True)))
            self.assertEqual(response.status_code, 404)
            fields = self.edit_fields(row, slug)
            fields["lines"][0]["id"] = str(foreign.lineas.first().pk)
            schema = self.form(token, row, "edit")
            before = self.snapshot()
            self.save(token, row, "edit", schema, fields, expected=400)
            self.assertEqual(self.snapshot(), before)
            fields = self.edit_fields(row, slug)
            fields["lines"][0]["producto"] = str(self.products[other].pk)
            before = self.snapshot()
            response = self.post_json(token, self.path(row, "edit"), schema["data"], fields)
            self.assertIn(response.status_code, (400, 422), response.content)
            self.assertEqual(self.snapshot(), before)
            schema = self.form(token, row, "payment_create")
            before = self.snapshot()
            self.save(token, row, "payment_create", schema, self.payment_fields(slug,
                cuenta_financiera=str(self.accounts[other].pk)), expected=422)
            self.assertEqual(self.snapshot(), before)
            for suffix in ("form/?payment_id=1", "form/?empresa_id=1", "form/?payment_id=1&payment_id=1"):
                response = self.get_data(token, self.path(row, "date") + suffix)
                self.assertEqual(response.status_code, 400, response.content)
            foreign_payment = PagoFactura.objects.create(factura=foreign, fecha=self.NOW.date(), monto=1,
                metodo="efectivo", cuenta_financiera=self.accounts[other])
            response = self.get_data(token, self.path(row, "payment_edit", form=True, payment=foreign_payment))
            self.assertEqual(response.status_code, 404, response.content)

    def test_current_roles_and_real_device_revocation_precede_original_action_helpers(self):
        row = self.invoice()
        _, role, token = self.actor_token("hospital_mia", puede_cambiar_fecha_factura=True)
        schema = self.form(token, row, "date")
        self.assertEqual(self.get_data(token, self.PREFIX + f"{row.pk}/").status_code, 403)
        role.puede_cambiar_fecha_factura = False
        role.save(update_fields=["puede_cambiar_fecha_factura"])
        fields = {"fecha_emision": "2026-12-18", "motivo_auditoria": "Fecha ficticia HTTP revisada"}
        before = self.snapshot()
        with patch.object(original, "_guardar_cambio_fecha_factura") as save:
            self.save(token, row, "date", schema, fields, expected=403)
            save.assert_not_called()
        self.assertEqual(self.snapshot(), before)
        _, approval, credential = self.approve()
        token = self.logged(self.hospital, device_credential=credential)
        # Original active-device enforcement intentionally updates last access;
        # unlike inactive-policy form reads, that security effect is permitted.
        schema = self.read(token, self.path(row, "date", form=True), credential)
        approval.revocado = True
        approval.save(update_fields=["revocado"])
        with patch.object(original, "_guardar_cambio_fecha_factura") as save:
            self.save(token, row, "date", schema, fields, credential=credential, expected=403)
            self.assertEqual(self.get_data(token, self.path(row, "date", form=True), credential=credential).status_code, 403)
            save.assert_not_called()
