"""Synthetic parity and isolation of native operational documents only."""
from decimal import Decimal
from unittest.mock import patch

from django.contrib.sessions.backends.db import SessionStore
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection
from django.http import Http404
from django.test import RequestFactory, TestCase, override_settings
from django.test.utils import CaptureQueriesContext

from core.models import Empresa, RolSistema, Usuario, UsuarioEmpresaPermiso
from facturacion import test_mobile_purchases as purchase_fixture, test_mobile_receipts as receipt_fixture
from facturacion.models import CompraInventario, LineaCompraInventario, Proveedor, PagoCompra, Producto
from facturacion import views as original

from . import auth, operations as api
from .errors import APIError
from .write_forms import FormErrors


@override_settings(CLINICA_NATIVE_WRITES_ENABLED=True)
class NativeOperationsTests(TestCase):
    SLUGS = purchase_fixture.MobilePurchasesIntegrationTests.SLUGS
    setUpTestData = classmethod(purchase_fixture.MobilePurchasesIntegrationTests.setUpTestData.__func__)
    snapshot = purchase_fixture.MobilePurchasesIntegrationTests.snapshot

    def setUp(self):
        self.serial = 0
        authenticate = patch.object(auth, "authenticate_request", side_effect=self.refresh)
        authenticate.start()
        self.addCleanup(authenticate.stop)
        for target in ("facturacion.views.enviar_documento_whatsapp", "facturacion.views.subir_documento_whatsapp", "django.core.mail.EmailMessage.send"):
            transport = patch(target)
            mock = transport.start()
            self.addCleanup(transport.stop)
            self.addCleanup(mock.assert_not_called)
        self.actor = self.user(puede_proveedores=True, puede_crear_proveedores=True, puede_editar_proveedores=True,
            puede_compras=True, puede_crear_compras=True, puede_recibos=True)

    def user(self, **flags):
        self.serial += 1
        role = RolSistema.objects.create(nombre="Operación sintética", codigo=f"native-op-{self.serial}",
            es_rol_clinico=True, usa_permisos_clinicos_granulares=True,
            usa_permisos_clinicos_v2=True, usa_permisos_acciones_v3=True, **flags)
        user = Usuario.objects.create_user(username=f"native-op-{self.serial}", empresa=self.empresa, rol_sistema=role)
        user.empresas_acceso.add(*self.empresas.values())
        return user

    def refresh(self, request):
        request.user = Usuario.objects.get(pk=request.user.pk)
        request.empresa_erp = Empresa.objects.get(pk=request.empresa_erp.pk)
        request.clinica_native_session = SessionStore(request.clinica_native_session.session_key)
        return request

    def request(self, slug="hospital_mia", user=None):
        request = RequestFactory().get("/api/clinica/mobile/v1/workspace/operations/suppliers/form/")
        request.user, request.empresa_erp = user or self.actor, self.empresas[slug]
        session = SessionStore()
        session.update({"clinica_audience": auth.AUDIENCE, "clinica_user": str(request.user.pk),
                        "clinica_company": request.empresa_erp.pk})
        session.save()
        request.clinica_native_session = session
        return request

    def payload(self, request, feature, fields, action="create", pk=None):
        schema = api.prepare(request, feature, action, pk)
        return {"fields": fields, "revision": schema["revision"], "submission_key": schema["submission_key"]}

    def purchase_fields(self, slug="hospital_mia", **changes):
        data = {"proveedor": str(self.suppliers[slug].pk), "referencia_documento": "Documento ficticio",
            "fecha_documento": "2026-12-19", "condicion_pago": "credito", "dias_credito": "15", "estado": "borrador",
            "lines": [{"producto": str(self.products[slug].pk), "cantidad": "2.50", "costo_unitario": "100.0000",
                       "descuento_porcentaje": "10", "impuesto": str(self.tax.pk), "comentario": "Línea ficticia"}]}
        data.update(changes)
        return data

    def test_catalog_and_reads_four_companies_exact_permissions(self):
        before = self.snapshot()
        for slug in self.SLUGS:
            request = self.request(slug)
            self.assertEqual({item["feature"] for item in api.catalog(request)}, set(api.TITLES))
            for feature in ("suppliers", "purchases"):
                listing = api.listing(request, feature, q="", page=1, page_size=1)
                self.assertEqual(listing["meta"]["total"], 1)
                pk = listing["data"]["items"][0]["id"]
                detail = api.detail(request, feature, pk)
                self.assertEqual(detail["id"], pk)
                self.assertEqual(detail["can_document"], feature == "purchases")
        self.assertEqual(before, self.snapshot())

    def test_get_forms_options_never_initialize_or_write_domain_data(self):
        before = self.snapshot()
        for slug in self.SLUGS:
            request = self.request(slug)
            with CaptureQueriesContext(connection) as captured:
                supplier = api.prepare(request, "suppliers", "create")
                purchase = api.prepare(request, "purchases", "create")
                options = api.options(request, "purchases", "create", "producto")
            self.assertEqual(purchase["purchase"]["max_lines"], 100)
            date_field = next(field for section in purchase["sections"] for field in section["fields"] if field["name"] == "fecha_documento")
            self.assertEqual(len(date_field["value"]), 10)
            self.assertNotIn("T", date_field["value"])
            self.assertTrue(purchase["purchase"]["can_create_supplier"])
            self.assertFalse(purchase["purchase"]["can_create_product"])
            self.assertEqual(supplier["scope"], api._scope("suppliers", "create"))
            self.assertEqual(options["data"]["items"][0]["id"], self.products[slug].pk)
            domain_writes = [query["sql"] for query in captured if query["sql"].lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE")) and 'django_session' not in query["sql"]]
            self.assertEqual(domain_writes, [])
        self.assertEqual(before, self.snapshot())

    def test_supplier_create_edit_four_company_omission_preserves_original_values(self):
        for slug in self.SLUGS:
            request = self.request(slug)
            result = api.submit(request, "suppliers", "create", self.payload(request, "suppliers", {"nombre": "Nuevo proveedor ficticio", "telefono": "55555555"}))
            row = Proveedor.objects.get(pk=result["id"])
            self.assertEqual(row.empresa_id, self.empresas[slug].pk)
            self.assertEqual(result["selected"], {"id": row.pk, "label": row.nombre})
            update = self.payload(request, "suppliers", {"nombre": "Nombre actualizado"}, "edit", row.pk)
            api.submit(request, "suppliers", "edit", update, row.pk)
            row.refresh_from_db()
            self.assertEqual(row.telefono, "55555555")
            self.assertTrue(row.activo)

    def test_purchase_create_four_original_totals_and_scoped_relations(self):
        before_paid = PagoCompra.objects.count()
        for slug in self.SLUGS:
            request = self.request(slug)
            result = api.submit(request, "purchases", "create", self.payload(request, "purchases", self.purchase_fields(slug)))
            purchase = CompraInventario.objects.get(pk=result["id"])
            self.assertEqual(purchase.empresa_id, self.empresas[slug].pk)
            self.assertEqual(purchase.proveedor_id, self.suppliers[slug].pk)
            self.assertEqual(purchase.estado, "borrador")
            self.assertEqual(purchase.total_documento, Decimal("258.75"))
            self.assertEqual(purchase.lineas.get().comentario, "Línea ficticia")
        self.assertEqual(PagoCompra.objects.count(), before_paid)

    def test_create_only_does_not_grant_supplier_or_purchase_read(self):
        user = self.user(puede_crear_proveedores=True, puede_crear_compras=True)
        request = self.request(user=user)
        self.assertTrue(api.prepare(request, "suppliers", "create")["sections"])
        self.assertTrue(api.prepare(request, "purchases", "create")["purchase"])
        for feature in ("suppliers", "purchases", "receipts"):
            with self.assertRaises(PermissionDenied):
                api.listing(request, feature)

    def test_readonly_and_retired_no_writes_and_no_fake_user_queries(self):
        user = self.user(puede_proveedores=True, puede_crear_proveedores=True, puede_compras=True, puede_crear_compras=True, solo_lectura_inventario=True)
        request = self.request(user=user)
        self.assertTrue(api.permissions(request)["purchases_read"])
        for feature in ("suppliers", "purchases"):
            with self.assertRaises(PermissionDenied):
                api.prepare(request, feature, "create")
        from types import SimpleNamespace
        with self.assertNumQueries(0):
            self.assertFalse(any(api.permissions(SimpleNamespace(user=SimpleNamespace())) .values()))
        Usuario.objects.filter(pk=self.actor.pk).update(retirado_control=True)
        self.assertFalse(any(api.permissions(self.request(user=Usuario.objects.get(pk=self.actor.pk))).values()))

    def test_foreign_ids_and_patient_scope_never_reach_forms_or_documents(self):
        request = self.request()
        for feature, pk in (("suppliers", self.suppliers["medical_spa"].pk), ("purchases", self.purchases["medical_spa"].pk)):
            with self.assertRaises(Http404):
                api.detail(request, feature, pk)
        with self.assertRaises(Http404):
            api.prepare(request, "suppliers", "create", patient_id=1)
        with self.assertRaises((PermissionDenied, Http404)):
            api.prepare(request, "receipts", "edit", 1)

    def test_mutation_replay_one_save_and_changed_payload_conflicts(self):
        request = self.request()
        payload = self.payload(request, "purchases", self.purchase_fields())
        before = CompraInventario.objects.count()
        first = api.submit(request, "purchases", "create", payload)
        self.assertEqual(api.submit(request, "purchases", "create", payload), first)
        self.assertEqual(CompraInventario.objects.count(), before + 1)
        payload["fields"]["observacion"] = "Alterado"
        with self.assertRaises(APIError) as caught:
            api.submit(request, "purchases", "create", payload)
        self.assertEqual(caught.exception.status, 409)

    def test_grant_cannot_cross_feature_action_company_or_catalog_version(self):
        request = self.request()
        payload = self.payload(request, "suppliers", {"nombre": "No cruza"})
        with self.assertRaises(APIError):
            api.submit(request, "purchases", "create", payload)
        request.empresa_erp = self.empresas["medical_spa"]
        with self.assertRaises((APIError, PermissionDenied)):
            api.submit(request, "suppliers", "create", payload)
        request = self.request()
        payload = self.payload(request, "purchases", self.purchase_fields())
        Producto.objects.filter(pk=self.products["hospital_mia"].pk).update(nombre="Catálogo cambiado")
        with self.assertRaises(APIError) as caught:
            api.submit(request, "purchases", "create", payload)
        self.assertEqual(caught.exception.status, 409)

    def test_revoked_permission_denies_even_successful_replay(self):
        request = self.request()
        payload = self.payload(request, "suppliers", {"nombre": "Reautorización"})
        api.submit(request, "suppliers", "create", payload)
        RolSistema.objects.filter(pk=self.actor.rol_sistema_id).update(puede_crear_proveedores=False)
        with self.assertRaises(PermissionDenied):
            api.submit(request, "suppliers", "create", payload)

    def test_validation_never_silently_discards_lines_or_invalid_fields(self):
        request = self.request()
        vectors = ({"lines": []}, {"lines": [{}]}, {"lines": [{"producto": str(self.products["hospital_mia"].pk), "cantidad": "0", "costo_unitario": "10"}]},
            {"lines": [{"producto": str(self.products["medical_spa"].pk), "cantidad": "1", "costo_unitario": "10"}]},
            {"proveedor": str(self.suppliers["medical_spa"].pk)}, {"estado": "aplicada"},
            {"lines": [{"producto": "1", "cantidad": "1", "costo_unitario": "-2"}]}, {"empresa": "999"})
        before = self.snapshot()
        for changes in vectors:
            with self.subTest(changes=changes):
                payload = self.payload(request, "purchases", self.purchase_fields(**changes))
                with self.assertRaises((APIError, FormErrors)):
                    api.submit(request, "purchases", "create", payload)
        self.assertEqual(before, self.snapshot())

    def test_purchase_atomic_failure_rolls_back_document_lines_audit_and_receipt(self):
        request = self.request()
        payload = self.payload(request, "purchases", self.purchase_fields())
        before = self.snapshot()
        with patch.object(LineaCompraInventario, "save", side_effect=ValidationError("Fallo sintético")):
            with self.assertRaises(FormErrors):
                api.submit(request, "purchases", "create", payload)
        self.assertEqual(before, self.snapshot())
        self.assertTrue(api.submit(request, "purchases", "create", payload)["saved"])

    def test_supplier_corrupt_import_fails_closed_without_repair(self):
        request = self.request()
        row = self.suppliers["hospital_mia"]
        original_id = row.cuenta_contable_id
        Proveedor.objects.filter(pk=row.pk).update(cuenta_contable_id=self.suppliers["medical_spa"].cuenta_contable_id)
        try:
            before = self.snapshot()
            with self.assertRaises(PermissionDenied):
                api.prepare(request, "suppliers", "edit", row.pk)
            with self.assertRaises(PermissionDenied):
                api.listing(request, "suppliers", q="inexistente")
            self.assertEqual(before, self.snapshot())
        finally:
            Proveedor.objects.filter(pk=row.pk).update(cuenta_contable_id=original_id)

    def test_purchase_apply_reuses_original_calls_only_with_specific_permission(self):
        actor = self.user(puede_crear_compras=True, puede_aplicar_compras=True)
        request = self.request(user=actor)
        self.assertEqual(api.prepare(request, "purchases", "create")["submit_confirmation"]["value"], "aplicada")
        payload = self.payload(request, "purchases", self.purchase_fields(estado="aplicada"))
        with patch.object(original, "_aplicar_compra_documento") as apply, patch.object(original, "_registrar_asiento_compra_aplicada_seguro", return_value=None) as accounting:
            result = api.submit(request, "purchases", "create", payload)
        apply.assert_called_once()
        accounting.assert_called_once()
        self.assertEqual(CompraInventario.objects.get(pk=result["id"]).estado, "aplicada")

    def test_document_pdf_uses_original_protected_renderer_and_no_urls(self):
        request = self.request()
        before = self.snapshot()
        with patch.object(original, "HTML") as html, patch.object(original, "_obtener_logo_url", return_value=""):
            html.return_value.write_pdf.return_value = b"%PDF synthetic"
            response = api.document(request, "purchases", self.purchase.pk)
            self.assertEqual(response.content, b"%PDF synthetic")
            self.assertNotIn("proveedor", response["Content-Disposition"].lower())
            self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(before, self.snapshot())

    def test_read_only_flags_off_do_not_disable_document_consultation(self):
        with override_settings(CLINICA_NATIVE_WRITES_ENABLED=False):
            request = self.request()
            self.assertTrue(api.permissions(request)["purchases_read"])
            self.assertFalse(api.permissions(request)["purchase_create"])
            with self.assertRaises(PermissionDenied):
                api.prepare(request, "purchases", "create")

    def test_one_hundred_lines_fit_native_read_contract_without_truncation(self):
        sections = api._line_sections((f"Producto {index}", [(f"Campo {number}", str(index)) for number in range(6)]) for index in range(100))
        self.assertLessEqual(len(sections), 39)
        self.assertEqual(sum(len(section["fields"]) for section in sections), 600)
        self.assertTrue(all(len(section["fields"]) <= 300 for section in sections))

    def test_original_application_warning_is_identical_after_successful_receipt_replay(self):
        actor = self.user(puede_crear_compras=True, puede_aplicar_compras=True)
        request = self.request(user=actor)
        payload = self.payload(request, "purchases", self.purchase_fields(estado="aplicada"))
        with patch.object(original, "_aplicar_compra_documento"), patch.object(original,
                "_registrar_asiento_compra_aplicada_seguro", return_value=RuntimeError("synthetic setup")) as accounting:
            first = api.submit(request, "purchases", "create", payload)
            again = api.submit(request, "purchases", "create", payload)
        accounting.assert_called_once()
        self.assertEqual(first, again)
        self.assertEqual(first["outcome"], "saved_requires_review")
        self.assertTrue(first["warnings"])


@override_settings(CLINICA_NATIVE_WRITES_ENABLED=True)
class NativeReceiptReadTests(TestCase):
    SLUGS = receipt_fixture.MobileReceiptsIntegrationTests.SLUGS
    setUpTestData = classmethod(receipt_fixture.MobileReceiptsIntegrationTests.setUpTestData.__func__)

    def request(self, slug):
        request = RequestFactory().get("/api/clinica/mobile/v1/workspace/operations/receipts/")
        request.user, request.empresa_erp = self.usuario, self.empresas[slug]
        return request

    def test_four_company_receipts_documental_detail_and_original_pdf(self):
        for slug in self.SLUGS:
            request = self.request(slug)
            rows = api.listing(request, "receipts", q="PAGO", page_size=2)
            self.assertEqual(rows["meta"]["total"], 3)
            self.assertTrue(rows["meta"]["has_more"])
            pk = rows["data"]["items"][0]["id"]
            item = api.detail(request, "receipts", pk)
            self.assertFalse(item["can_edit"])
            self.assertTrue(item["can_share"])
            with patch.object(original, "HTML") as html, patch.object(original, "_obtener_logo_url", return_value=""):
                html.return_value.write_pdf.return_value = b"%PDF receipt synthetic"
                response = api.document(request, "receipts", pk)
                self.assertEqual(response.content, b"%PDF receipt synthetic")

    def test_receipts_do_not_grant_any_write_or_invoice_and_foreign_id_rejected(self):
        request = self.request("hospital_mia")
        self.assertFalse(api.permissions(request)["purchase_create"])
        self.assertFalse(api.permissions(request)["supplier_create"])
        with self.assertRaises(Http404):
            api.document(request, "receipts", self.recibos[("medical_spa", 0)].pk)
        with self.assertRaises(PermissionDenied):
            api.prepare(request, "receipts", "edit", self.recibo.pk)
