"""Explicit opt-in real-policy HTTP QA; synthetic memory DB, never deployed data."""
import base64
import gzip
import json
import os
from datetime import datetime, timezone as datetime_timezone
from decimal import Decimal
from unittest.mock import patch

from django.test import TestCase, override_settings

from core.models import EmpresaModulo, Modulo, RolSistema, Usuario
from facturacion.models import Cliente, CompraInventario, ConfiguracionFacturacionEmpresa, Factura, LineaCompraInventario, PagoFactura, Producto, Proveedor, ReciboPago, TipoImpuesto
from facturacion.views import EMPRESAS_PRECIO_FINAL_CON_IMPUESTO
from clinica.models import GastoAdicional, LineaGastoAdicional, Paciente, ProfesionalSalud
from . import device_integration_cases as device_cases, workflow_integration_cases as workflow_cases


@override_settings(CLINICA_NATIVE_API_ENABLED=True, CLINICA_NATIVE_WRITES_ENABLED=True)
class ApprovedNativeOperationsIntegrationTests(TestCase):
    NOW = datetime(2026, 12, 19, 12, tzinfo=datetime_timezone.utc)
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
            module, _ = Modulo.objects.get_or_create(codigo="facturacion", defaults={"nombre": "Operación ficticia"})
            expense_module, _ = Modulo.objects.get_or_create(codigo="gastos_adicionales", defaults={"nombre": "Documento clínico ficticio"})
            cls.suppliers, cls.products, cls.purchases, cls.receipts = {}, {}, {}, {}
            cls.tax = TipoImpuesto.objects.create(nombre="Impuesto ficticio", porcentaje=15)
            for slug, company in cls.companies.items():
                EmpresaModulo.objects.create(empresa=company, modulo=module)
                EmpresaModulo.objects.create(empresa=company, modulo=expense_module)
                ConfiguracionFacturacionEmpresa.objects.update_or_create(empresa=company,
                    defaults={"precios_incluyen_impuesto": slug in EMPRESAS_PRECIO_FINAL_CON_IMPUESTO})
                ProfesionalSalud.objects.create(empresa=company, nombre="Dr. Luis González")
                supplier = Proveedor.objects.create(empresa=company, nombre="Proveedor ficticio " + slug, telefono="55555555")
                product = Producto.objects.create(empresa=company, nombre="Producto ficticio " + slug, codigo="OP-" + slug, precio=Decimal("10.00"), impuesto_predeterminado=cls.tax)
                purchase = CompraInventario.objects.create(empresa=company, proveedor=supplier, proveedor_nombre=supplier.nombre,
                    fecha_documento="2026-12-19", estado="borrador", condicion_pago="credito", dias_credito=15, observacion="Documento ficticio QA")
                LineaCompraInventario.objects.create(compra=purchase, producto=product, cantidad=2, costo_unitario=Decimal("10.1234"), impuesto=cls.tax)
                client = Cliente.objects.filter(empresa=company).first() or Cliente.objects.create(empresa=company, nombre="Cliente ficticio QA " + slug, rtn="0801199900888")
                invoice = Factura.objects.create(empresa=company, cliente=client, estado="borrador", total=100, total_lempiras=100)
                payment = PagoFactura.objects.create(factura=invoice, monto=10, referencia="Documento ficticio " + slug)
                cls.suppliers[slug], cls.products[slug], cls.purchases[slug], cls.receipts[slug] = supplier, product, purchase, payment.recibo

    def setUp(self):
        clock = patch("django.utils.timezone.now", return_value=self.NOW)
        clock.start()
        self.addCleanup(clock.stop)
        for target in ("facturacion.views.enviar_documento_whatsapp", "facturacion.views.subir_documento_whatsapp", "django.core.mail.EmailMessage.send"):
            sender = patch(target)
            mock = sender.start()
            self.addCleanup(sender.stop)
            self.addCleanup(mock.assert_not_called)

    @staticmethod
    def snapshot():
        return tuple(list(model.objects.order_by("pk").values()) for model in (
            Proveedor, Producto, CompraInventario, LineaCompraInventario, Factura, PagoFactura, ReciboPago,
            GastoAdicional, LineaGastoAdicional, ConfiguracionFacturacionEmpresa))

    def logged(self, company=None, **extra):
        response = self.login(company, **extra)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()["token"]

    def fields(self, slug, **changes):
        fields = {"proveedor": str(self.suppliers[slug].pk), "fecha_documento": "2026-12-19", "estado": "borrador",
            "condicion_pago": "credito", "dias_credito": "15", "observacion": "Compra sintética sin uso real",
            "lines": [{"producto": str(self.products[slug].pk), "cantidad": "2.50", "costo_unitario": "10.1234",
                "descuento_porcentaje": "5", "impuesto": str(self.tax.pk), "comentario": "Línea ficticia"}]}
        fields.update(changes)
        return fields

    def save(self, token, path, schema, fields, credential=None):
        result = self.post_json(token, path, schema["data"], fields, credential=credential)
        self.assertEqual(result.status_code, 200, result.content)
        return result.json()

    def test_four_company_http_read_create_edit_replay_and_sanitized_wire(self):
        corpus = {}
        prefix = "workspace/operations/"
        for slug, company in self.companies.items():
            token = self.logged(company)
            before = self.snapshot()
            vector = {"bootstrap": self.read(token, "bootstrap/"), "catalog": self.read(token, "workspace/"),
                "suppliers": self.read(token, prefix + "suppliers/"),
                "supplier_detail": self.read(token, prefix + f"suppliers/{self.suppliers[slug].pk}/"),
                "supplier_create_form": self.read(token, prefix + "suppliers/form/?action=create"),
                "supplier_edit_form": self.read(token, prefix + f"suppliers/form/?action=edit&record_id={self.suppliers[slug].pk}"),
                "purchases": self.read(token, prefix + "purchases/"),
                "purchase_detail": self.read(token, prefix + f"purchases/{self.purchases[slug].pk}/"),
                "purchase_form": self.read(token, prefix + "purchases/form/?action=create"),
                "product_create_form": self.read(token, "products/form/"),
                "receipts": self.read(token, prefix + "receipts/"),
                "receipt_detail": self.read(token, prefix + f"receipts/{self.receipts[slug].pk}/"),
                "purchase_options": {field: self.read(token, prefix + "purchases/options/?action=create&field=" + field)
                    for field in ("proveedor", "producto", "impuesto", "cuenta_financiera_pago")}}
            self.assertEqual(before, self.snapshot(), "Read/schema/options wrote business data")
            supplier_created = self.save(token, prefix + "suppliers/?action=create", vector["supplier_create_form"], {"nombre": "Proveedor nuevo ficticio " + slug})
            self.assertEqual(supplier_created["data"]["id"], supplier_created["data"]["selected"]["id"])
            vector["supplier_created"] = supplier_created
            vector["supplier_edited"] = self.save(token, prefix + f"suppliers/?action=edit&record_id={self.suppliers[slug].pk}", vector["supplier_edit_form"], {"contacto": "Contacto sintético"})
            # Catalogue changes intentionally invalidate a previously opened purchase.
            vector["purchase_form_after_supplier"] = self.read(token, prefix + "purchases/form/?action=create")
            product_names = {field["name"] for section in vector["product_create_form"]["data"]["sections"] for field in section["fields"]}
            vector["product_options"] = {field: self.read(token, "products/form/options/?field=" + field)
                for field in ("impuesto_predeterminado", "categoria_farmaceutica") if field in product_names}
            product_fields = {"nombre": "Producto auxiliar ficticio " + slug, "codigo": "OPAUX-" + slug,
                "precio": "15.00", "tipo_item": "producto", "controla_inventario": True, "activo": True,
                "unidad_medida": "unidad", "impuesto_predeterminado": str(self.tax.pk)}
            vector["product_created"] = self.save(token, "products/", vector["product_create_form"],
                {name: value for name, value in product_fields.items() if name in product_names})
            self.assertEqual(vector["product_created"]["data"]["id"], vector["product_created"]["data"]["selected"]["id"])
            vector["purchase_form_after_product"] = self.read(token, prefix + "purchases/form/?action=create")
            fields = self.fields(slug)
            created = self.save(token, prefix + "purchases/?action=create", vector["purchase_form_after_product"], fields)
            self.assertEqual(CompraInventario.objects.get(pk=created["data"]["id"]).empresa_id, company.pk)
            before_replay = self.snapshot()
            self.assertEqual(self.save(token, prefix + "purchases/?action=create", vector["purchase_form_after_product"], fields), created)
            self.assertEqual(before_replay, self.snapshot())
            vector["purchase_created"] = created
            expense_prefix = "workspace/clinical/expenses/"
            patient = Paciente.objects.filter(empresa=company).first()
            vector["expense_form"] = self.read(token, expense_prefix + "form/?action=create")
            expense_fields = {"paciente": str(patient.pk), "fecha": "2026-12-19", "tipo_cirugia": "rinoplastia",
                "observacion": "Documento clínico ficticio", "lines": [{"producto_id": str(self.products[slug].pk), "cantidad": "2.00", "precio_unitario": "10.00"}]}
            expense = self.save(token, expense_prefix + "?action=create", vector["expense_form"], expense_fields)
            expense_id = expense["data"]["id"]
            vector["expense_created"] = expense
            vector["expenses"] = self.read(token, expense_prefix)
            vector["expense_detail"] = self.read(token, expense_prefix + f"{expense_id}/")
            vector["expense_edit_form"] = self.read(token, expense_prefix + f"form/?action=edit&record_id={expense_id}")
            vector["expense_options"] = {field: self.read(token, expense_prefix + "options/?action=create&field=" + field)
                for field in ("paciente", "producto_id")}
            vector["expense_edited"] = self.save(token, expense_prefix + f"?action=edit&record_id={expense_id}",
                vector["expense_edit_form"], {"observacion": "Documento clínico ficticio editado"})
            with patch("clinica.views_gastos_adicionales.generar_pdf_bytes", return_value=b"%PDF clinical synthetic"):
                response = self.get_data(token, expense_prefix + f"{expense_id}/document/")
                self.assertEqual(response.status_code, 200, response.content)
            for feature, pk in (("purchases", self.purchases[slug].pk), ("receipts", self.receipts[slug].pk)):
                with patch("facturacion.views.HTML") as html, patch("facturacion.views._obtener_logo_url", return_value=""):
                    html.return_value.write_pdf.return_value = b"%PDF synthetic original"
                    response = self.get_data(token, prefix + f"{feature}/{pk}/document/")
                    self.assertEqual(response.status_code, 200, response.content)
                    self.assertEqual(response.content, b"%PDF synthetic original")
                    self.assertIn("no-store", response["Cache-Control"])
            sanitized = self.sanitized(vector)
            for key, marker in (("purchase_form_after_supplier", "c"), ("purchase_form_after_product", "d")):
                sanitized[key]["data"]["submission_key"] = marker * 32
                sanitized[key]["data"]["revision"] = marker * 64
            corpus[slug] = sanitized
        if os.environ.get("CLINICA_NATIVE_EXPORT_OPERATIONS_WIRE") == "1":
            encoded = json.dumps(corpus, ensure_ascii=False, separators=(",", ":"))
            for forbidden in ('"token"', '"password"', '"device_credential"', '"source_device_credential"'):
                self.assertNotIn(forbidden, encoded)
            print("NATIVE_SYNTHETIC_OPERATIONS_WIRE=" + base64.b64encode(gzip.compress(encoded.encode(), mtime=0)).decode())

    def test_http_create_only_and_readonly_legacy_granular_authority(self):
        company = self.companies["serviciosmedicos"]
        prefix = "workspace/operations/"
        for index, readonly in enumerate((False, True)):
            role = RolSistema.objects.create(nombre="Sólo crear operativo ficticio", codigo=f"op-only-{index}",
                es_rol_clinico=True, usa_permisos_clinicos_granulares=True, usa_permisos_clinicos_v2=True,
                usa_permisos_acciones_v3=True, puede_crear_proveedores=True, puede_crear_compras=True,
                solo_lectura_inventario=readonly)
            actor = Usuario.objects.create_user(username=f"op-only-{index}", password=self.password, empresa=company, rol_sistema=role)
            response = self.client.post("/api/clinica/mobile/v1/auth/login/", json.dumps({"company_slug": company.slug,
                "username": actor.username, "password": self.password}), content_type="application/json", secure=True)
            self.assertEqual(response.status_code, 200, response.content)
            token = response.json()["token"]
            for feature in ("suppliers", "purchases"):
                self.assertEqual(self.get_data(token, prefix + feature + "/form/?action=create").status_code, 403 if readonly else 200)
                self.assertEqual(self.get_data(token, prefix + feature + "/").status_code, 200 if readonly else 403)

    def test_http_foreign_scope_and_failure_never_save_partial_purchase(self):
        token = self.logged()
        prefix = "workspace/operations/purchases/"
        schema = self.read(token, prefix + "form/?action=create")
        before = self.snapshot()
        fields = self.fields("hospital_mia", proveedor=str(self.suppliers["medical_spa"].pk))
        self.assertEqual(self.post_json(token, prefix + "?action=create", schema["data"], fields).status_code, 422)
        self.assertEqual(self.snapshot(), before)
        with patch("clinica_native_api.mutations._store", side_effect=RuntimeError("synthetic receipt failure")):
            response = self.post_json(token, prefix + "?action=create", schema["data"], self.fields("hospital_mia"))
            self.assertEqual(response.status_code, 503, response.content)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.get_data(token, prefix + f"{self.purchases['medical_spa'].pk}/").status_code, 404)

    def test_real_device_revocation_denies_fresh_save_and_successful_replay(self):
        _, approval, credential = self.approve()
        token = self.logged(device_credential=credential)
        prefix = "workspace/operations/suppliers/"
        schema = self.read(token, prefix + "form/?action=create", credential)
        fields = {"nombre": "Proveedor sintético autorizado"}
        self.save(token, prefix + "?action=create", schema, fields, credential)
        approval.revocado = True
        approval.save(update_fields=["revocado"])
        before = self.snapshot()
        result = self.post_json(token, prefix + "?action=create", schema["data"], fields, credential)
        self.assertEqual(result.status_code, 403, result.content)
        self.assertEqual(self.snapshot(), before)
