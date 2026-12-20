"""Synthetic-only delivery claims; no real provider requests or messages."""

import json
import re
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from django.apps import apps
from django.contrib.sessions.backends.db import SessionStore
from django.contrib.sessions.models import Session
from django.core.exceptions import PermissionDenied
from django.db import DatabaseError, connection, transaction
from django.http import Http404
from django.test import RequestFactory, TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from core.models import ConfiguracionAvanzadaEmpresa, Empresa, Usuario
from crm.models import ConfiguracionCRM
from crm.services import WhatsAppAPIError
from facturacion import test_mobile_facturas as fixture, views as original
from facturacion.models import CAI, Cliente, ConfiguracionFacturacionEmpresa, Factura

from . import auth, invoice_delivery as api
from .errors import APIError


@override_settings(CLINICA_NATIVE_WRITES_ENABLED=True)
class NativeInvoiceDeliveryTests(TransactionTestCase):
    invoice = fixture.MobileInvoiceIntegrationTests.invoice

    def setUp(self):
        fixture.MobileInvoiceIntegrationTests.setUp(self)
        self.billing = ConfiguracionFacturacionEmpresa.objects.create(empresa=self.empresa)
        ConfiguracionAvanzadaEmpresa.objects.get_or_create(empresa=self.empresa)
        self.crm = ConfiguracionCRM.objects.create(empresa=self.empresa, whatsapp_activo=True,
            whatsapp_token="PRIVATE-QA-TOKEN", whatsapp_phone_number_id="PRIVATE-PROVIDER-PHONE-ID")
        self.cliente.telefono_whatsapp = "99998888"
        self.cliente.telefono = "22223333"
        self.cliente.save()
        self.factura = self.invoice("emitida")
        authentication = patch.object(auth, "authenticate_request", side_effect=self.refresh)
        authentication.start()
        self.addCleanup(authentication.stop)
        pdf = patch.object(original, "_generar_factura_pdf_bytes", return_value=b"%PDF-PRIVATE-QA-BYTES")
        self.pdf = pdf.start()
        self.addCleanup(pdf.stop)
        upload = patch.object(original, "subir_documento_whatsapp", side_effect=self.upload)
        self.upload_mock = upload.start()
        self.addCleanup(upload.stop)
        send = patch.object(original, "enviar_documento_whatsapp", side_effect=self.send)
        self.send_mock = send.start()
        self.addCleanup(send.stop)
        self.paths = []
        self.active_request = None

    def refresh(self, request):
        request.user = Usuario.objects.get(pk=request.user.pk)
        request.empresa_erp = Empresa.objects.get(pk=request.empresa_erp.pk)
        request.clinica_native_session = SessionStore(request.clinica_native_session.session_key)
        return request

    def request(self):
        request = RequestFactory().post("/api/clinica/mobile/v1/invoices/actions/send/", secure=True)
        request.user, request.empresa_erp = self.user, self.empresa
        native = SessionStore()
        native.update({"clinica_audience": auth.AUDIENCE, "clinica_user": str(self.user.pk), "clinica_company": self.empresa.pk})
        native.save()
        request.clinica_native_session = native
        self.active_request = request
        return request

    def claims(self, request):
        return Session.objects.get(pk=request.clinica_native_session.session_key).get_decoded().get(api.SESSION_KEY, [])

    def persist_claims(self, request, claims):
        native = SessionStore(request.clinica_native_session.session_key)
        native[api.SESSION_KEY] = claims
        native.save()

    def payload(self, request):
        schema = api.prepare(request, self.factura.pk)
        return {"fields": {"confirm": True}, "revision": schema["revision"], "submission_key": schema["submission_key"]}

    def assert_committed_unknown(self):
        self.assertFalse(connection.in_atomic_block, "Provider must run after the claim transaction commits")
        self.assertEqual(self.claims(self.active_request)[-1]["status"], "unknown")

    def upload(self, config, path, content_type):
        self.assert_committed_unknown()
        self.assertEqual((config.pk, content_type), (self.crm.pk, "application/pdf"))
        self.assertEqual(Path(path).read_bytes(), b"%PDF-PRIVATE-QA-BYTES")
        self.paths.append(Path(path))
        return "PRIVATE-MEDIA-ID"

    def send(self, config, phone, media_id, filename, caption=""):
        self.assert_committed_unknown()
        self.assertEqual((config.pk, phone, media_id), (self.crm.pk, self.cliente.telefono_whatsapp, "PRIVATE-MEDIA-ID"))
        self.assertEqual(filename, original._nombre_factura_pdf(self.factura))
        self.assertEqual(caption, f"{self.empresa.nombre} le comparte la factura {self.factura.numero_factura or self.factura.pk}.")
        return {"messages": [{"id": "PRIVATE-MESSAGE-ID"}]}

    def assert_no_transport(self):
        self.upload_mock.assert_not_called()
        self.send_mock.assert_not_called()

    def test_four_company_prepare_is_read_only_explicit_and_uses_original_recipient(self):
        for slug in ("hospital_mia", "medical_spa", "luque_aestetic", "serviciosmedicos"):
            self.empresa.slug = slug
            self.empresa.save(update_fields=["slug"])
            request = self.request()
            before = {model._meta.label_lower: model._base_manager.count()
                for model in apps.get_models() if model is not Session}
            with CaptureQueriesContext(connection) as captured:
                schema = api.prepare(request, self.factura.pk)
            writes = [query["sql"] for query in captured if re.match(r"\s*(INSERT|UPDATE|DELETE|CREATE|ALTER)", query["sql"], re.I)
                and "django_session" not in query["sql"]]
            self.assertEqual(writes, [])
            self.assertEqual(before, {model._meta.label_lower: model._base_manager.count()
                for model in apps.get_models() if model is not Session})
            fields = {item["name"]: item for section in schema["sections"] for item in section["fields"]}
            self.assertTrue(fields["recipient"]["read_only"])
            self.assertEqual(fields["recipient"]["value"], self.cliente.telefono_whatsapp)
            self.assertFalse(fields["confirm"]["value"])
            self.assertTrue(schema["submit_confirmation"]["always"])
            self.assertEqual(schema["delivery"], {"status": "ready", "retry_allowed": False})
            state = api.status(request, self.factura.pk)
            self.assertEqual(state["status"], "ready")
            self.assertFalse(state["retry_allowed"])
            self.assertNotIn(self.cliente.telefono_whatsapp, json.dumps(state))
            self.assertEqual(self.claims(request)[0]["scope"], {"invoice_id": self.factura.pk, "action": "send", "payment_id": None})
        self.pdf.assert_not_called()
        self.assert_no_transport()

    def test_exact_original_pdf_provider_and_cleanup_after_durable_claim_one_send_only(self):
        request = self.request()
        payload = self.payload(request)
        expected = {"id": self.factura.pk, "status": "sent", "sent": True, "retry_allowed": False}
        self.assertEqual(api.submit(request, self.factura.pk, payload), expected)
        self.assertEqual(api.submit(request, self.factura.pk, payload), expected)
        self.upload_mock.assert_called_once()
        self.send_mock.assert_called_once()
        self.pdf.assert_called_once()
        self.assertTrue(self.paths)
        self.assertTrue(all(not path.exists() for path in self.paths))
        self.assertEqual(self.claims(request)[0]["status"], "sent")
        durable = json.dumps(self.claims(request))
        for secret in (self.crm.whatsapp_token, self.crm.whatsapp_phone_number_id, self.cliente.telefono_whatsapp,
                self.cliente.telefono, "PRIVATE-MEDIA-ID", "PRIVATE-MESSAGE-ID", "PRIVATE-QA-BYTES", self.cliente.nombre):
            self.assertNotIn(secret, durable)
        with self.assertRaises(APIError) as caught:
            api.prepare(request, self.factura.pk)
        self.assertEqual(caught.exception.code, "delivery_sent")
        self.assertFalse(api.available(request, self.factura.pk))
        self.assertEqual(api.status(request, self.factura.pk)["status"], "sent")

    def test_upload_or_send_failure_stays_unknown_and_never_auto_rearms(self):
        for stage in ("upload", "send"):
            request = self.request()
            payload = self.payload(request)
            self.upload_mock.reset_mock()
            self.send_mock.reset_mock()
            self.upload_mock.side_effect = self.upload
            self.send_mock.side_effect = self.send
            transport = self.upload_mock if stage == "upload" else self.send_mock
            def failure(*args, **kwargs):
                self.assert_committed_unknown()
                raise WhatsAppAPIError("PRIVATE-QA-TOKEN 99998888 PRIVATE-PROVIDER-ERROR")
            transport.side_effect = failure
            first = api.submit(request, self.factura.pk, payload)
            self.assertEqual(first, {"id": self.factura.pk, "status": "unknown", "sent": False, "retry_allowed": False})
            self.assertEqual(api.submit(request, self.factura.pk, payload), first)
            self.upload_mock.assert_called_once()
            self.assertEqual(self.send_mock.call_count, 0 if stage == "upload" else 1)
            self.assertEqual(self.claims(request)[0]["status"], "unknown")
            with self.assertRaises(APIError) as caught:
                api.prepare(request, self.factura.pk)
            self.assertEqual(caught.exception.code, "delivery_unknown")
            self.assertEqual(api.status(request, self.factura.pk)["status"], "unknown")
            self.assertNotIn("PRIVATE", str(first) + str(caught.exception))
            self.assertTrue(all(not path.exists() for path in self.paths))

    def test_final_receipt_failure_retains_committed_unknown_and_prevents_repeat(self):
        request = self.request()
        payload = self.payload(request)
        store = api._store
        def fail_final(row, data, native, claims):
            if claims[0]["status"] == "sent":
                raise DatabaseError("PRIVATE-DATABASE-ERROR")
            return store(row, data, native, claims)
        with patch.object(api, "_store", side_effect=fail_final):
            result = api.submit(request, self.factura.pk, payload)
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(self.claims(request)[0]["status"], "unknown")
        self.assertEqual(api.submit(request, self.factura.pk, payload), result)
        self.upload_mock.assert_called_once()
        self.send_mock.assert_called_once()

    def test_failed_claim_commit_never_reaches_provider(self):
        request = self.request()
        payload = self.payload(request)
        with patch.object(api, "_store", side_effect=DatabaseError("Synthetic failed claim")), self.assertRaises(DatabaseError):
            api.submit(request, self.factura.pk, payload)
        self.assertEqual(self.claims(request)[0]["status"], "ready")
        self.assert_no_transport()

    def test_nested_transaction_is_refused_before_any_external_effect(self):
        request = self.request()
        payload = self.payload(request)
        with transaction.atomic(), self.assertRaises(RuntimeError):
            api.submit(request, self.factura.pk, payload)
        self.assertEqual(self.claims(request)[0]["status"], "ready")
        self.assert_no_transport()

    def test_invalid_confirmation_extra_recipient_or_unknown_payload_fields_never_send(self):
        request = self.request()
        valid = self.payload(request)
        for fields in ({}, {"confirm": False}, {"confirm": "true"}, {"confirm": 1},
                {"confirm": True, "recipient": "11112222"}, {"confirm": True, "config_id": self.crm.pk}):
            with self.assertRaises(APIError):
                api.submit(request, self.factura.pk, {**valid, "fields": fields})
        for changed in ({**valid, "payment_id": None}, {**valid, "submission_key": "wrong"},
                {**valid, "revision": "wrong"}):
            with self.assertRaises(APIError):
                api.submit(request, self.factura.pk, changed)
        self.assert_no_transport()
        self.pdf.assert_not_called()

    def test_stale_phone_config_invoice_and_expired_grant_never_send(self):
        request = self.request()
        payload = self.payload(request)
        for model, pk, field, changed in ((Cliente, self.cliente.pk, "telefono_whatsapp", "77776666"),
                (ConfiguracionCRM, self.crm.pk, "whatsapp_token", "CHANGED-QA-TOKEN"),
                (Factura, self.factura.pk, "orden_compra_exenta", "Changed invoice")):
            before = model.objects.get(pk=pk).__dict__[field]
            model.objects.filter(pk=pk).update(**{field: changed})
            with self.assertRaises(APIError) as caught:
                api.submit(request, self.factura.pk, payload)
            self.assertEqual(caught.exception.code, "revision_conflict")
            model.objects.filter(pk=pk).update(**{field: before})
        claims = self.claims(request)
        claims[0]["expires"] = 0
        self.persist_claims(request, claims)
        with self.assertRaises(APIError) as caught:
            api.submit(request, self.factura.pk, payload)
        self.assertEqual(caught.exception.code, "form_expired")
        self.pdf.assert_not_called()
        self.assert_no_transport()

    def test_missing_configuration_or_phone_and_draft_never_initialize_or_send(self):
        request = self.request()
        billing_rows = ConfiguracionFacturacionEmpresa.objects.filter(pk=self.billing.pk)
        billing_rows.delete()
        with self.assertRaises(APIError):
            api.prepare(request, self.factura.pk)
        self.assertFalse(ConfiguracionFacturacionEmpresa.objects.filter(empresa=self.empresa).exists())
        self.assertEqual(api.status(request, self.factura.pk)["status"], "unavailable")
        self.billing = ConfiguracionFacturacionEmpresa.objects.create(empresa=self.empresa)
        for token, active, phone in (("", True, "99998888"), ("PRIVATE-QA-TOKEN", False, "99998888"),
                ("PRIVATE-QA-TOKEN", True, "")):
            ConfiguracionCRM.objects.filter(pk=self.crm.pk).update(whatsapp_token=token, whatsapp_activo=active)
            Cliente.objects.filter(pk=self.cliente.pk).update(telefono_whatsapp=phone, telefono="")
            with self.assertRaises(APIError):
                api.prepare(request, self.factura.pk)
        Cliente.objects.filter(pk=self.cliente.pk).update(telefono_whatsapp="99998888")
        Factura.objects.filter(pk=self.factura.pk).update(estado="borrador")
        with self.assertRaises(APIError):
            api.prepare(request, self.factura.pk)
        self.pdf.assert_not_called()
        self.assert_no_transport()

    def test_current_send_v3_and_readonly_permissions_are_independent(self):
        request = self.request()
        self.rol.usa_permisos_clinicos_granulares = True
        self.rol.usa_permisos_clinicos_v2 = True
        self.rol.usa_permisos_acciones_v3 = True
        self.rol.puede_imprimir_facturas = True
        self.rol.puede_enviar_facturas = False
        self.rol.save()
        with self.assertRaises(PermissionDenied):
            api.prepare(request, self.factura.pk)
        self.rol.puede_enviar_facturas = True
        self.rol.save()
        payload = self.payload(request)
        self.rol.puede_enviar_facturas = False
        self.rol.save()
        with self.assertRaises(PermissionDenied):
            api.submit(request, self.factura.pk, payload)
        self.rol.puede_enviar_facturas = True
        self.rol.solo_lectura_facturacion = True
        self.rol.save()
        with self.assertRaises(PermissionDenied):
            api.submit(request, self.factura.pk, payload)
        self.pdf.assert_not_called()
        self.assert_no_transport()

    def test_original_legacy_pos_and_general_send_paths_are_checked_separately(self):
        request = self.request()
        route = api.operations._route
        seen = []
        def only_pos(request, path, method="POST"):
            seen.append((path, method))
            return path != "1/enviar-whatsapp/" and route(request, path, method)
        self.rol.puede_punto_venta = True
        self.rol.save()
        self.refresh(request)
        with patch.object(api.operations, "_route", side_effect=only_pos):
            schema = api.prepare(request, self.factura.pk)
        self.assertTrue(schema["submission_key"])
        self.assertIn(("1/enviar-whatsapp/", "POST"), seen)
        self.assertIn(("pos/facturas/1/enviar-whatsapp/", "POST"), seen)
        self.assert_no_transport()

    def test_original_legacy_pos_only_and_v3_send_only_roles_need_no_list_or_print_permission(self):
        from . import invoices
        self.rol.puede_facturas = False
        self.rol.puede_ver_facturas = False
        self.rol.puede_imprimir_facturas = False
        self.rol.puede_punto_venta = True
        self.rol.save()
        for v3 in (False, True):
            self.rol.usa_permisos_clinicos_granulares = v3
            self.rol.usa_permisos_clinicos_v2 = v3
            self.rol.usa_permisos_acciones_v3 = v3
            self.rol.puede_punto_venta = not v3
            self.rol.puede_enviar_facturas = v3
            self.rol.save()
            request = self.request()
            self.refresh(request)
            self.assertFalse(invoices.permissions(request)["invoices_read"])
            self.assertFalse(invoices.permissions(request)["invoice_print"])
            self.assertTrue(api.permissions(request)["invoice_send"])
            route = "enviar_factura_whatsapp" if v3 else "pos_enviar_factura_whatsapp"
            with patch.object(original, "_enviar_documento_factura_whatsapp", return_value={}) as transport:
                response = self.client.post(reverse(route, args=[self.empresa.slug, self.factura.pk]),
                    HTTP_X_REQUESTED_WITH="XMLHttpRequest")
                self.assertEqual(response.status_code, 200)
                self.assertTrue(json.loads(response.content)["ok"])
                self.assertEqual(transport.call_count, 1)
                self.assertTrue(api.submit(request, self.factura.pk, self.payload(request))["sent"])
                self.assertEqual(transport.call_count, 2)
        self.assert_no_transport()

    def test_foreign_invoice_client_and_another_session_key_fail_closed(self):
        request = self.request()
        payload = self.payload(request)
        other = Empresa.objects.create(nombre="Otra clínica", slug="medical_spa", tipo_solucion="clinica")
        foreign_client = Cliente.objects.create(empresa=other, nombre="Foreign QA", rtn="0801199911111")
        foreign_invoice = Factura.objects.create(empresa=other, cliente=foreign_client, fecha_emision=self.today)
        with self.assertRaises(Http404):
            api.prepare(request, foreign_invoice.pk)
        with self.assertRaises(APIError):
            api.submit(self.request(), self.factura.pk, payload)
        Factura.objects.filter(pk=self.factura.pk).update(cliente=foreign_client)
        with self.assertRaises(PermissionDenied):
            api.submit(request, self.factura.pk, payload)
        self.assert_no_transport()

    def test_foreign_cai_without_historical_snapshots_blocks_prepare_and_fresh_submit_without_rearming(self):
        request = self.request()
        payload = self.payload(request)
        original_claims = deepcopy(self.claims(request))
        new_request = self.request()
        other = Empresa.objects.create(nombre="Otra clínica CAI QA", slug="medical_spa", tipo_solucion="clinica")
        foreign_cai = CAI.objects.create(empresa=other, numero_cai="FOREIGN-CAI-QA-NOT-FOR-DELIVERY",
            uso_documento="factura", establecimiento="009", punto_emision="009", tipo_documento="01",
            rango_inicial=1, rango_final=100, correlativo_actual=0,
            fecha_activacion=self.cai.fecha_activacion, fecha_limite=self.cai.fecha_limite)
        # Model validation is deliberately bypassed to reproduce an inconsistent
        # imported relation. Empty snapshots make original PDF properties fall
        # back to that foreign CAI; native access must reject before rendering.
        Factura.objects.filter(pk=self.factura.pk).update(cai=foreign_cai,
            cai_numero=None, cai_establecimiento=None, cai_punto_emision=None,
            cai_tipo_documento=None, cai_rango_inicial=None, cai_rango_final=None, cai_fecha_limite=None)
        corrupted = Factura.objects.get(pk=self.factura.pk)
        self.assertEqual(corrupted.cai_numero_historico, foreign_cai.numero_cai)
        self.assertEqual(corrupted.empresa_id, self.empresa.pk)
        for current in (new_request, request):
            with self.assertRaises(PermissionDenied):
                api.prepare(current, self.factura.pk)
        with self.assertRaises(PermissionDenied):
            api.submit(request, self.factura.pk, payload)
        self.assertEqual(self.claims(new_request), [])
        self.assertEqual(self.claims(request), original_claims)
        self.assertEqual(self.claims(request)[0]["status"], "ready")
        self.assertEqual(api.status(request, self.factura.pk)["status"], "unavailable")
        corrupted.refresh_from_db()
        self.assertEqual(corrupted.cai_id, foreign_cai.pk)
        self.pdf.assert_not_called()
        self.assert_no_transport()

    def test_workday_history_accepts_more_than_sixteen_distinct_intents_without_evicting_terminal_claims(self):
        request = self.request()
        self.assertEqual(api.MAX_CLAIMS, 512)
        self.assertEqual(api.mutations.MAX_GRANTS, 16)
        prior_rows = []
        for index in range(17):
            row = self.invoice("emitida")
            prior_rows.append(row)
            api.prepare(request, row.pk)
            claims = self.claims(request)
            claims[-1].update(status="unknown" if index % 2 == 0 else "sent", expires=0)
            self.persist_claims(request, claims)
        retained = deepcopy(self.claims(request))
        schema = api.prepare(request, self.factura.pk)
        current = self.claims(request)
        self.assertEqual(len(current), 18)
        self.assertEqual(current[:17], retained)
        self.assertEqual(current[-1]["scope"]["invoice_id"], self.factura.pk)
        self.assertEqual(current[-1]["key"], schema["submission_key"])
        with self.assertRaises(APIError) as caught:
            api.prepare(request, prior_rows[0].pk)
        self.assertEqual(caught.exception.code, "delivery_unknown")
        self.assertEqual(self.claims(request), current)
        self.pdf.assert_not_called()
        self.assert_no_transport()

    def test_terminal_claims_are_bounded_never_evicted_or_expired_to_rearm(self):
        request = self.request()
        self.payload(request)
        seed = self.claims(request)[0]
        terminals = [{**deepcopy(seed), "key": f"{index + 1:032x}",
            "scope": {"invoice_id": self.factura.pk + index + 1, "action": "send", "payment_id": None},
            "expires": 0, "status": "unknown"} for index in range(api.MAX_CLAIMS)]
        self.persist_claims(request, terminals)
        with self.assertRaises(APIError) as caught:
            api.prepare(request, self.factura.pk)
        self.assertEqual(caught.exception.code, "delivery_capacity")
        self.assertEqual(self.claims(request), terminals)
        terminals[0]["scope"]["invoice_id"] = self.factura.pk
        self.persist_claims(request, terminals)
        with self.assertRaises(APIError) as caught:
            api.prepare(request, self.factura.pk)
        self.assertEqual(caught.exception.code, "delivery_unknown")
        self.assertEqual(self.claims(request), terminals)
        self.assert_no_transport()

    def test_fresh_device_gate_blocks_claim_and_replay_after_revocation(self):
        request = self.request()
        payload = self.payload(request)
        with patch.object(auth, "authenticate_request", side_effect=APIError("device_authorization_required", "Dispositivo no autorizado.", 403)):
            with self.assertRaises(APIError) as caught:
                api.submit(request, self.factura.pk, payload)
        self.assertEqual(caught.exception.code, "device_authorization_required")
        self.assertEqual(self.claims(request)[0]["status"], "ready")
        self.assert_no_transport()
        api.submit(request, self.factura.pk, payload)
        with patch.object(auth, "authenticate_request", side_effect=APIError("device_authorization_required", "Dispositivo no autorizado.", 403)):
            with self.assertRaises(APIError):
                api.submit(request, self.factura.pk, payload)
        self.upload_mock.assert_called_once()
        self.send_mock.assert_called_once()

    def test_broken_claim_metadata_fails_closed_without_rendering_or_transport(self):
        request = self.request()
        payload = self.payload(request)
        valid = self.claims(request)
        for change in ({"scope": {"invoice_id": self.factura.pk, "action": "send", "payment_id": 1}},
                {"status": []}, {"scope": {"invoice_id": True, "action": "send", "payment_id": None}},
                {"extra": "PRIVATE-DATA"}):
            corrupted = [{**deepcopy(valid[0]), **change}]
            self.persist_claims(request, corrupted)
            with self.assertRaises(APIError):
                api.prepare(request, self.factura.pk)
            with self.assertRaises(APIError):
                api.submit(request, self.factura.pk, payload)
        self.pdf.assert_not_called()
        self.assert_no_transport()

    def test_original_web_ajax_response_phone_and_provider_behavior_are_unchanged(self):
        # This is the original web view, not native forwarding to an HTML view.
        request = RequestFactory().post("/original-only/", HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        request.user = self.user
        uploaded = []
        def upload(config, path, content_type):
            uploaded.append(Path(path))
            self.assertEqual(Path(path).read_bytes(), b"%PDF-PRIVATE-QA-BYTES")
            return "QA-WEB-MEDIA"
        self.upload_mock.side_effect = upload
        self.send_mock.side_effect = None
        self.send_mock.return_value = {}
        response = original.enviar_factura_whatsapp(request, self.empresa.slug, self.factura.pk)
        data = json.loads(response.content)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(data["ok"])
        self.assertEqual(data["telefono"], self.cliente.telefono_whatsapp)
        self.assertEqual(self.send_mock.call_args.args[:3], (self.crm, self.cliente.telefono_whatsapp, "QA-WEB-MEDIA"))
        self.assertTrue(all(not path.exists() for path in uploaded))
