"""Internal expense documents reuse clinical validation, not fiscal workflows."""
from unittest.mock import patch

from django.contrib.sessions.backends.db import SessionStore
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import Http404
from django.test import RequestFactory, TestCase, override_settings
from django.utils import timezone

from core.models import Empresa, RolSistema, Usuario
from facturacion.models import CAI, Cliente, ConfiguracionFacturacionEmpresa, Factura, PagoFactura, MovimientoInventario
from facturacion.views import EMPRESAS_PRECIO_FINAL_CON_IMPUESTO
from clinica import test_mobile_gastos_adicionales as fixture, views_gastos_adicionales as original
from clinica.models import GastoAdicional, LineaGastoAdicional

from . import auth, clinical_expenses as api
from .errors import APIError
from .write_forms import FormErrors


@override_settings(CLINICA_NATIVE_WRITES_ENABLED=True)
class NativeClinicalExpenseTests(TestCase):
    setUpTestData = classmethod(fixture.MobileGastosAdicionalesIntegrationTests.setUpTestData.__func__)

    def setUp(self):
        self.serial = 0
        for company in self.empresas.values():
            ConfiguracionFacturacionEmpresa.objects.update_or_create(empresa=company,
                defaults={"precios_incluyen_impuesto": company.slug in EMPRESAS_PRECIO_FINAL_CON_IMPUESTO})
        refresh = patch.object(auth, "authenticate_request", side_effect=self.refresh)
        refresh.start()
        self.addCleanup(refresh.stop)
        for name in ("enviar_documento_whatsapp", "subir_documento_whatsapp"):
            sender = patch.object(original, name)
            mock = sender.start()
            self.addCleanup(sender.stop)
            self.addCleanup(mock.assert_not_called)
        sender = patch("django.core.mail.EmailMultiAlternatives.send")
        mock = sender.start()
        self.addCleanup(sender.stop)
        self.addCleanup(mock.assert_not_called)

    def refresh(self, request):
        request.user = Usuario.objects.get(pk=request.user.pk)
        request.empresa_erp = Empresa.objects.get(pk=request.empresa_erp.pk)
        request.clinica_native_session = SessionStore(request.clinica_native_session.session_key)
        return request

    def request(self, slug="hospital_mia", user=None):
        request = RequestFactory().get("/api/clinica/mobile/v1/workspace/clinical/expenses/form/")
        request.user, request.empresa_erp = user or self.usuario, self.empresas[slug]
        session = SessionStore()
        session.update({"clinica_audience": auth.AUDIENCE, "clinica_user": str(request.user.pk), "clinica_company": request.empresa_erp.pk})
        session.save()
        request.clinica_native_session = session
        return request

    def payload(self, request, fields, action="create", pk=None, patient_id=None):
        schema = api.prepare(request, "expenses", action, pk, patient_id)
        return {"fields": fields, "revision": schema["revision"], "submission_key": schema["submission_key"]}

    def fields(self, slug="hospital_mia", **changes):
        fields = {"paciente": str(self.pacientes[slug].pk), "fecha": timezone.localdate().isoformat(),
            "tipo_cirugia": "rinoplastia", "observacion": "Documento ficticio QA",
            "lines": [{"producto_id": str(self.producto.pk), "cantidad": "2.00", "precio_unitario": "115.00"}]}
        fields.update(changes)
        return fields

    def actor(self, **flags):
        self.serial += 1
        role = RolSistema.objects.create(nombre="Documento clínico QA", codigo=f"native-exp-{self.serial}",
            es_rol_clinico=True, usa_permisos_clinicos_granulares=True, usa_permisos_clinicos_v2=True,
            usa_permisos_acciones_v3=True, **flags)
        user = Usuario.objects.create_user(username=f"native-exp-{self.serial}", empresa=self.empresa, rol_sistema=role)
        user.empresas_acceso.add(*self.empresas.values())
        return user

    @staticmethod
    def snapshot():
        return tuple(list(model.objects.order_by("pk").values()) for model in (
            GastoAdicional, LineaGastoAdicional, Factura, CAI, PagoFactura, MovimientoInventario, ConfiguracionFacturacionEmpresa))

    def test_four_company_create_original_clinical_totals_actor_fixed_professional(self):
        invoices = tuple(list(model.objects.values()) for model in (Factura, CAI, PagoFactura, MovimientoInventario))
        for slug in self.empresas:
            request = self.request(slug)
            result = api.submit(request, "expenses", "create", self.payload(request, self.fields(slug)))
            row = GastoAdicional.objects.get(pk=result["id"])
            self.assertEqual(row.empresa_id, self.empresas[slug].pk)
            self.assertEqual(row.paciente_id, self.pacientes[slug].pk)
            self.assertEqual(row.total, 230)
            self.assertEqual(row.creado_por_id, self.usuario.pk)
            self.assertEqual(row.profesional_id, self.profesionales[slug].pk)
            self.assertEqual(row.profesional_nombre, "Dr. Luis González")
        self.assertEqual(invoices, tuple(list(model.objects.values()) for model in (Factura, CAI, PagoFactura, MovimientoInventario)))

    def test_edit_keeps_omitted_lines_and_existing_observation_and_original_price_snapshot(self):
        request = self.request()
        result = api.submit(request, "expenses", "create", self.payload(request, self.fields()))
        pk = result["id"]
        schema = api.prepare(request, "expenses", "edit", pk)
        self.assertEqual(schema["line_form"]["lines"][0]["producto_id"]["id"], self.producto.pk)
        payload = {"fields": {"fecha": "2026-12-20"}, "revision": schema["revision"], "submission_key": schema["submission_key"]}
        before = GastoAdicional.objects.get(pk=pk)
        api.submit(request, "expenses", "edit", payload, pk)
        row = GastoAdicional.objects.get(pk=pk)
        self.assertEqual(row.lineas.get().cantidad, 2)
        self.assertEqual(row.observacion, before.observacion)
        self.assertEqual(row.precio_incluye_impuesto, before.precio_incluye_impuesto)

    def test_read_and_form_options_get_have_no_business_writes_and_no_generalficha_grant(self):
        request = self.request(user=self.actor(puede_crear_gastos_adicionales=True))
        before = self.snapshot()
        schema = api.prepare(request, "expenses", "create")
        self.assertIn("paciente", [field["name"] for section in schema["sections"] for field in section["fields"]])
        options = api.options(request, "expenses", "create", "paciente")
        self.assertTrue(options["data"]["items"])
        with self.assertRaises(PermissionDenied):
            api.listing(request, "expenses")
        self.assertEqual(before, self.snapshot())

    def test_patient_context_is_readonly_pinned_and_foreign_patient_denied(self):
        request = self.request()
        patient_id = self.paciente.pk
        schema = api.prepare(request, "expenses", "create", patient_id=patient_id)
        patient_field = next(field for section in schema["sections"] for field in section["fields"] if field["name"] == "paciente")
        self.assertTrue(patient_field["read_only"])
        fields = self.fields()
        fields.pop("paciente")
        result = api.submit(request, "expenses", "create", {"fields": fields, "revision": schema["revision"], "submission_key": schema["submission_key"]}, patient_id=patient_id)
        self.assertEqual(GastoAdicional.objects.get(pk=result["id"]).paciente_id, patient_id)
        with self.assertRaises(Http404):
            api.prepare(request, "expenses", "create", patient_id=self.pacientes["medical_spa"].pk)

    def test_read_share_and_card_only_are_independent_existing_permissions(self):
        request = self.request()
        pk = api.submit(request, "expenses", "create", self.payload(request, self.fields()))["id"]
        viewer = self.request(user=self.actor(puede_ver_gastos_adicionales=True))
        self.assertTrue(api.detail(viewer, "expenses", pk)["can_document"])
        self.assertFalse(api.detail(viewer, "expenses", pk)["can_share"])
        cards = self.request(user=self.actor(puede_ver_gastos_adicionales=True, puede_crear_gastos_adicionales=True, solo_tarjetas_pacientes=True))
        self.assertFalse(any(api.permissions(cards).values()))
        readonly = self.request(user=self.actor(solo_lectura_clinica=True, puede_crear_gastos_adicionales=True, puede_enviar_gastos_adicionales=True))
        self.assertFalse(api.permissions(readonly)["clinical_expense_create"])
        self.assertFalse(api.permissions(readonly)["clinical_expense_share"])

    def test_catalogue_original_shared_hospital_and_spa_not_all_other_companies(self):
        request = self.request("serviciosmedicos")
        options = api.options(request, "expenses", "create", "producto_id")["data"]["items"]
        self.assertIn(self.producto.pk, [item["id"] for item in options])
        self.assertIn(self.producto_spa.pk, [item["id"] for item in options])

    def test_validators_and_hidden_fields_reject_invalid_immutable_or_overflow_input(self):
        request = self.request()
        before = self.snapshot()
        for changes in ({"tipo_cirugia": "invalid"}, {"profesional": str(self.profesionales["medical_spa"].pk)},
            {"lines": [{"producto_id": str(self.producto.pk), "cantidad": "NaN", "precio_unitario": "1"}]},
            {"lines": [{"producto_id": str(self.producto.pk), "cantidad": "1", "precio_unitario": "-1"}]},
            {"lines": []}, {"total": "0"}):
            with self.subTest(changes=changes), self.assertRaises((FormErrors, APIError)):
                api.submit(request, "expenses", "create", self.payload(request, self.fields(**changes)))
        self.assertEqual(before, self.snapshot())

    def test_linked_invoice_is_read_only_never_convert_or_edit(self):
        request = self.request()
        pk = api.submit(request, "expenses", "create", self.payload(request, self.fields()))["id"]
        client = Cliente.objects.create(empresa=self.empresa, nombre="Cliente ficticio de documento vinculado", rtn="0801199900999")
        invoice = Factura.objects.create(empresa=self.empresa, cliente=client, estado="borrador")
        GastoAdicional.objects.filter(pk=pk).update(factura=invoice)
        self.assertFalse(api.detail(request, "expenses", pk)["can_edit"])
        with self.assertRaises(APIError) as caught:
            api.prepare(request, "expenses", "edit", pk)
        self.assertEqual(caught.exception.status, 409)

    def test_atomic_failure_rolls_back_replaced_lines_and_receipt_and_allows_correction(self):
        request = self.request()
        pk = api.submit(request, "expenses", "create", self.payload(request, self.fields()))["id"]
        payload = self.payload(request, {"observacion": "Cambio sintético"}, "edit", pk)
        before = self.snapshot()
        with patch.object(LineaGastoAdicional.objects, "create", side_effect=ValidationError("Fallo sintético")):
            with self.assertRaises(FormErrors):
                api.submit(request, "expenses", "edit", payload, pk)
        self.assertEqual(before, self.snapshot())
        self.assertTrue(api.submit(request, "expenses", "edit", payload, pk)["saved"])

    def test_replay_is_idempotent_and_grant_context_and_version_are_exact(self):
        request = self.request()
        payload = self.payload(request, self.fields())
        result = api.submit(request, "expenses", "create", payload)
        before = self.snapshot()
        self.assertEqual(result, api.submit(request, "expenses", "create", payload))
        self.assertEqual(before, self.snapshot())
        payload["fields"]["observacion"] = "No repetir modificación"
        with self.assertRaises(APIError):
            api.submit(request, "expenses", "create", payload)
        with self.assertRaises(APIError):
            api.submit(request, "expenses", "create", payload, patient_id=self.paciente.pk)

    def test_pdf_uses_original_bytes_without_sending_or_touching_document(self):
        request = self.request()
        pk = api.submit(request, "expenses", "create", self.payload(request, self.fields()))["id"]
        before = self.snapshot()
        with patch.object(original, "generar_pdf_bytes", return_value=b"%PDF synthetic") as renderer:
            response = api.document(request, "expenses", pk)
        self.assertEqual(response.content, b"%PDF synthetic")
        renderer.assert_called_once()
        self.assertEqual(before, self.snapshot())

    def test_missing_or_stale_configuration_never_initializes_or_repairs_invoice_setup(self):
        request = self.request()
        configuration = ConfiguracionFacturacionEmpresa.objects.get(empresa=self.empresa)
        ConfiguracionFacturacionEmpresa.objects.filter(pk=configuration.pk).update(precios_incluyen_impuesto=not configuration.precios_incluyen_impuesto)
        before = self.snapshot()
        with self.assertRaises(APIError) as caught:
            api.prepare(request, "expenses", "create")
        self.assertEqual(caught.exception.status, 503)
        self.assertEqual(before, self.snapshot())
        ConfiguracionFacturacionEmpresa.objects.filter(pk=configuration.pk).delete()
        before = self.snapshot()
        with self.assertRaises(APIError):
            api.prepare(request, "expenses", "create")
        self.assertEqual(before, self.snapshot())
