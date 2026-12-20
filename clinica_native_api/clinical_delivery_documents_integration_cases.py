"""Approved-policy HTTP QA for preconsultation/expense sends, never live.

Explicitly run only in the reviewed private-policy SQLite-memory overlay.
Wire exports contain fabricated metadata and inert grants, never bearer links.
"""

import base64
import gzip
import json
import os
import re
from datetime import datetime, timedelta, timezone as utc_timezone
from unittest.mock import patch

from django.contrib.sessions.models import Session
from django.db import connection
from django.test import TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext

from clinica import views as pre_original, views_gastos_adicionales as expense_original
from clinica.models import GastoAdicional, LineaGastoAdicional, Paciente, PreconsultaClinica
from core.models import EmpresaModulo, Modulo, RolSistema, Usuario
from crm.models import ConfiguracionCRM
from crm.services import WhatsAppAPIError
from facturacion.models import ConfiguracionFacturacionEmpresa, Producto, TipoImpuesto

from . import clinical_delivery, device_integration_cases as device_cases, document_integration_cases as document_cases


@override_settings(CLINICA_NATIVE_API_ENABLED=True, CLINICA_NATIVE_WRITES_ENABLED=True,
    ACCESS_PUBLIC_BASE_URL="", PUBLIC_BASE_URL="https://clinic.example")
class ApprovedClinicalDocumentDeliveryIntegrationTests(TransactionTestCase):
    NOW = datetime(2026, 12, 19, 12, tzinfo=utc_timezone.utc)
    login = device_cases.ApprovedDevicePolicyIntegrationTests.login
    activate = device_cases.ApprovedDevicePolicyIntegrationTests.activate
    approve = device_cases.ApprovedDevicePolicyIntegrationTests.approve
    get_data = device_cases.ApprovedDevicePolicyIntegrationTests.get_data
    read = document_cases.ApprovedNativeDocumentIntegrationTests.read
    post_json = document_cases.ApprovedNativeDocumentIntegrationTests.post_json
    headers = staticmethod(document_cases.ApprovedNativeDocumentIntegrationTests.headers)
    sanitized = staticmethod(document_cases.ApprovedNativeDocumentIntegrationTests.sanitized)

    def setUp(self):
        clock = patch("django.utils.timezone.now", return_value=self.NOW)
        clock.start()
        self.addCleanup(clock.stop)
        device_cases.ApprovedDevicePolicyIntegrationTests.setUpTestData.__func__(type(self))
        self.records, self.patients = {}, {}
        tax = TipoImpuesto.objects.create(nombre="Impuesto sintético de entrega", porcentaje=15)
        product = Producto.objects.create(empresa=self.hospital, nombre="Servicio sintético de entrega", precio=100,
            controla_inventario=False, tipo_item="servicio", impuesto_predeterminado=tax)
        for index, (slug, company) in enumerate(self.companies.items(), start=1):
            module, _ = Modulo.objects.get_or_create(codigo="gastos_adicionales", defaults={"nombre": "Gastos adicionales"})
            EmpresaModulo.objects.create(empresa=company, modulo=module, activo=True)
            ConfiguracionFacturacionEmpresa.objects.create(empresa=company)
            ConfiguracionCRM.objects.create(empresa=company, whatsapp_activo=True,
                whatsapp_token="PRIVATE-SYNTHETIC-DELIVERY-PROVIDER-TOKEN", whatsapp_phone_number_id="PRIVATE-SYNTHETIC-PHONE-ID",
                whatsapp_plantilla_preconsulta="preconsulta_sintetica_qa")
            patient = Paciente.objects.get(empresa=company)
            patient.correo, patient.whatsapp = f"delivery-{index}@example.test", f"5049999200{index}"
            patient.telefono = patient.whatsapp
            patient.save(update_fields=["correo", "whatsapp", "telefono"])
            self.patients[slug] = patient
            row = GastoAdicional.objects.create(empresa=company, paciente=patient, creado_por=self.user,
                tipo_cirugia="rinoplastia", profesional_nombre="Profesional sintético QA")
            LineaGastoAdicional.objects.create(gasto=row, producto=product, cantidad=1, precio_unitario=100)
            row.calcular_totales()
            row.save(update_fields=["subtotal", "total"])
            self.records[slug] = row
        self.active_token, self.active_scope = None, None
        for name, target, behavior in (
                ("pdf", "clinica.views_gastos_adicionales.generar_pdf_bytes", self.pdf_bytes),
                ("upload", "clinica.views_gastos_adicionales.subir_documento_whatsapp", self.provider),
                ("send", "clinica.views_gastos_adicionales.enviar_documento_whatsapp", self.provider),
                ("template", "clinica.views.enviar_plantilla_preconsulta_whatsapp", self.provider),
                ("mail", "django.core.mail.EmailMultiAlternatives.send", self.mail_provider)):
            guard = patch(target, side_effect=behavior)
            setattr(self, name, guard.start())
            self.addCleanup(guard.stop)

    def committed_unknown(self):
        self.assertFalse(connection.in_atomic_block, "The intent must commit before local PDF/provider operations")
        claims = Session.objects.get(pk=self.active_token[4:]).get_decoded().get(clinical_delivery.SESSION_KEY, [])
        self.assertTrue(any(row["scope"] == self.active_scope and row["status"] == "unknown" for row in claims))

    def pdf_bytes(self, *args, **kwargs):
        self.committed_unknown()
        return b"%PDF-SYNTHETIC-PRIVATE-DELIVERY-BYTES"

    def provider(self, *args, **kwargs):
        self.committed_unknown()
        return "PRIVATE-SYNTHETIC-PROVIDER-RESPONSE"

    def mail_provider(self, *args, **kwargs):
        self.committed_unknown()
        return 1

    @staticmethod
    def path(scope, suffix=""):
        return f"delivery/{scope['kind']}/{scope['channel']}/" + suffix + (
            f"?patient_id={scope['patient_id']}&record_id={scope['record_id']}")

    def scope(self, slug="hospital_mia", kind="expense", channel="whatsapp", record=None):
        return {"kind": kind, "patient_id": self.patients[slug].pk,
            "record_id": (record or self.records[slug]).pk, "manual_ids": [], "channel": channel}

    def no_domain_writes(self, operation):
        with CaptureQueriesContext(connection) as captured:
            result = operation()
        writes = [row["sql"] for row in captured if re.match(r"\s*(INSERT|UPDATE|DELETE|CREATE|ALTER)", row["sql"], re.I)
            and "django_session" not in row["sql"]]
        self.assertEqual(writes, [])
        return result

    def preview(self, token, scope, fields, credential=None):
        response = self.client.post("/api/clinica/mobile/v1/" + self.path(scope, "preview/"),
            json.dumps({"fields": fields}), content_type="application/json", secure=True, **self.headers(token, credential))
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def save(self, token, scope, schema, fields, credential=None, expected=200):
        self.active_token, self.active_scope = token, scope
        response = self.post_json(token, self.path(scope), schema["data"], fields, credential)
        self.assertEqual(response.status_code, expected, response.content)
        self.assertIn("no-store", response["Cache-Control"])
        self.assertFalse(response.cookies)
        return response.json()

    def invitation(self, token, slug="hospital_mia"):
        patient = self.patients[slug]
        path = f"workspace/clinical/preconsultations/"
        query = f"?action=create&patient_id={patient.pk}"
        form = self.read(token, path + "form/" + query)
        created = self.post_json(token, path + query, form["data"], {"tipo": "evaluacion_integral"})
        self.assertEqual(created.status_code, 200, created.content)
        result = created.json()["data"]
        return PreconsultaClinica.objects.get(pk=result["id"]), result["url"]

    def assert_private_claims(self, token, *extra):
        claims = Session.objects.get(pk=token[4:]).get_decoded().get(clinical_delivery.SESSION_KEY, [])
        encoded = json.dumps(claims)
        for value in ("PRIVATE-SYNTHETIC", "%PDF", self.patients["hospital_mia"].nombre, *extra):
            self.assertNotIn(value, encoded)
        return claims

    def test_four_company_original_preconsultation_and_expense_http_roundtrips_and_wire(self):
        corpus = {}
        for slug, company in self.companies.items():
            logged = self.login(company)
            self.assertEqual(logged.status_code, 200, logged.content)
            token, patient = logged.json()["token"], self.patients[slug]
            invitation, link = self.invitation(token, slug)
            scope = self.scope(slug, "preconsultation", record=invitation)
            schema = self.no_domain_writes(lambda: self.read(token, self.path(scope, "form/")))
            self.assertNotIn(link, json.dumps(schema))
            self.assertEqual(schema["data"]["transient_required_fields"], ["enlace_publico"])
            fields = {"enlace_publico": link, "confirm": True}
            before = PreconsultaClinica.objects.count()
            sent = self.save(token, scope, schema, fields)
            replayed = self.save(token, scope, schema, fields)
            self.assertEqual(sent, replayed)
            self.assertEqual(sent["data"]["status"], "sent")
            self.assertEqual(PreconsultaClinica.objects.count(), before)
            receipt = self.no_domain_writes(lambda: self.read(token, self.path(scope, "status/")))
            vector = {"bootstrap": self.read(token, "bootstrap/"), "preconsultation_form": schema,
                "preconsultation_sent": sent, "preconsultation_replayed": replayed, "preconsultation_status": receipt,
                "preconsultation_transient_field": "enlace_publico"}
            vector["expense_target"] = self.no_domain_writes(lambda: self.read(token,
                f"delivery/expense/records/{self.records[slug].pk}/context/"))
            self.assertEqual(vector["expense_target"]["data"], {"kind": "expense", "patient_id": patient.pk,
                "record_id": self.records[slug].pk})
            for channel, name, value in (("whatsapp", "telefono", "88887777"), ("correo", "email", "override@example.test")):
                expense_scope = self.scope(slug, channel=channel)
                initial = self.no_domain_writes(lambda: self.read(token, self.path(expense_scope, "form/")))
                self.assertTrue(initial["data"]["requires_preview"])
                preview = self.no_domain_writes(lambda: self.preview(token, expense_scope, {name: value}))
                self.assertFalse(preview["data"]["requires_preview"])
                payload_fields = {name: value, "confirm": True}
                sent = self.save(token, expense_scope, preview, payload_fields)
                self.assertEqual(sent["data"]["status"], "sent")
                self.assertEqual(self.save(token, expense_scope, preview, payload_fields), sent)
                vector[channel + "_form"] = initial
                vector[channel + "_preview"] = preview
                vector[channel + "_fields"] = payload_fields
                vector[channel + "_sent"] = sent
                vector[channel + "_status"] = self.no_domain_writes(lambda: self.read(token, self.path(expense_scope, "status/")))
            self.assert_private_claims(token, link, patient.whatsapp, patient.correo)
            corpus[slug] = self.sanitized(vector)
        self.assertEqual((self.template.call_count, self.upload.call_count, self.send.call_count, self.mail.call_count), (4, 4, 4, 4))
        if os.environ.get("CLINICA_NATIVE_EXPORT_DOCUMENT_DELIVERY_WIRE") == "1":
            payload = json.dumps(corpus, ensure_ascii=False, separators=(",", ":"))
            for forbidden in ('"token"', '"password"', '"device_credential"', '"enlace_publico":', '"url":', "PRIVATE-SYNTHETIC"):
                self.assertNotIn(forbidden, payload)
            print("NATIVE_SYNTHETIC_DOCUMENT_DELIVERY_WIRE=" + base64.b64encode(gzip.compress(payload.encode("utf-8"), mtime=0)).decode("ascii"))

    def test_source_device_revocation_foreign_ids_and_readonly_deny_before_provider(self):
        _state, approval, credential = self.approve()
        token = self.login(device_credential=credential).json()["token"]
        scope = self.scope()
        initial = self.read(token, self.path(scope, "form/"), credential)
        preview = self.preview(token, scope, {"telefono": ""}, credential)
        approval.revocado = True
        approval.save(update_fields=["revocado"])
        self.save(token, scope, preview, {"telefono": "", "confirm": True}, credential, expected=403)
        self.assertEqual(self.get_data(token, self.path(scope, "form/"), credential).status_code, 403)
        # A different clinic's active, separately authorized session cannot
        # borrow either the record or the patient from this selected company.
        spa = self.login(self.companies["medical_spa"])
        self.assertEqual(spa.status_code, 200, spa.content)
        spa_token = spa.json()["token"]
        self.assertEqual(self.get_data(spa_token, self.path(scope, "form/")).status_code, 404)
        self.assertEqual(self.get_data(spa_token, f"delivery/expense/records/{self.records['hospital_mia'].pk}/context/").status_code, 404)
        # A read-only actor keeps the original POST prohibition. A different
        # send-only actor may open a known expense but receives no directory,
        # patient name or registered contact from that action privilege.
        for readonly in (True, False):
            role = RolSistema.objects.create(codigo=f"delivery-http-role-{readonly}", nombre="Entrega sintética QA",
                es_rol_clinico=True, usa_permisos_clinicos_granulares=True, usa_permisos_clinicos_v2=True,
                usa_permisos_acciones_v3=True, puede_enviar_gastos_adicionales=True, solo_lectura_clinica=readonly)
            actor = Usuario.objects.create_user(username=f"delivery-http-actor-{readonly}", password=self.password,
                empresa=self.companies["medical_spa"], rol_sistema=role)
            logged = self.client.post("/api/clinica/mobile/v1/auth/login/", json.dumps({"company_slug": "medical_spa",
                "username": actor.username, "password": self.password}), content_type="application/json", secure=True)
            self.assertEqual(logged.status_code, 200, logged.content)
            actor_token = logged.json()["token"]
            actor_scope = self.scope("medical_spa")
            offered = self.get_data(actor_token, self.path(actor_scope, "form/"))
            if readonly:
                self.assertEqual(offered.status_code, 403)
                self.assertEqual(self.get_data(actor_token,
                    f"delivery/expense/records/{self.records['medical_spa'].pk}/context/").status_code, 403)
            else:
                self.assertEqual(offered.status_code, 200, offered.content)
                self.assertTrue(offered.json()["data"]["recipient"]["masked"])
                self.assertEqual(offered.json()["data"]["patient"]["name"], "Paciente")
                self.assertEqual(self.get_data(actor_token, "workspace/clinical/expenses/").status_code, 403)
                self.assertEqual(self.get_data(actor_token, "patients/").status_code, 403)
                technical = self.no_domain_writes(lambda: self.read(actor_token,
                    f"delivery/expense/records/{self.records['medical_spa'].pk}/context/"))
                self.assertEqual(set(technical["data"]), {"kind", "patient_id", "record_id"})
                self.preview(actor_token, actor_scope, {"telefono": "88887777"})
        for model in (self.pdf, self.upload, self.send, self.template, self.mail):
            model.assert_not_called()

    def test_preview_tampering_stale_invitation_and_unknown_provider_quarantine(self):
        token = self.login().json()["token"]
        scope = self.scope()
        preview = self.preview(token, scope, {"telefono": "88887777"})
        self.save(token, scope, preview, {"telefono": "77776666", "confirm": True}, expected=409)
        self.assertEqual(self.upload.call_count, 0)
        def unknown(*args, **kwargs):
            self.committed_unknown()
            raise WhatsAppAPIError("PRIVATE-SYNTHETIC-SECRET-PROVIDER-ERROR 50488887777")
        self.send.side_effect = unknown
        fields = {"telefono": "88887777", "confirm": True}
        first = self.save(token, scope, preview, fields)
        self.assertEqual(first["data"]["status"], "unknown")
        self.assertFalse(first["data"]["retry_allowed"])
        self.assertEqual(self.save(token, scope, preview, fields), first)
        self.assertEqual((self.upload.call_count, self.send.call_count), (1, 1))
        blocked = self.get_data(token, self.path(scope, "form/"))
        self.assertEqual(blocked.status_code, 409)
        self.assertEqual(blocked.json()["code"], "delivery_unknown")
        status = self.read(token, self.path(scope, "status/"))
        self.assertEqual(status["data"]["status"], "unknown")
        self.assert_private_claims(token, "50488887777")
        invitation, link = self.invitation(token)
        pre_scope = self.scope(kind="preconsultation", record=invitation)
        schema = self.read(token, self.path(pre_scope, "form/"))
        PreconsultaClinica.objects.filter(pk=invitation.pk).update(fecha_expiracion=self.NOW - timedelta(seconds=1))
        self.save(token, pre_scope, schema, {"enlace_publico": link, "confirm": True}, expected=409)
        self.template.assert_not_called()
        claims = self.assert_private_claims(token, link)
        pre_claims = [claim for claim in claims if claim["scope"] == pre_scope]
        self.assertEqual([claim["status"] for claim in pre_claims], ["ready"])
