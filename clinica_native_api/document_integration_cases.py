"""Explicit real-policy HTTP documents QA, synthetic SQLite/media only.

Not auto-discovered: requires the reviewed private device-policy QA overlay.
Fixture export is opt-in, contains fabricated records, and strips all grants.
"""

import base64
import gzip
from io import BytesIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PIL import Image
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings

from clinica.models import (
    DocumentoClinicoPaciente, ExamenPaciente, HistoriaClinicaEspecialidad,
    ManualReceta, Paciente, PlantillaReceta, PlantillaRecetaDetalle, RecetaMedica,
)
from core.models import ConfiguracionAvanzadaEmpresa, RolSistema, Usuario
from facturacion.models import Producto
from . import device_integration_cases as device_cases
from .documents import CATEGORIES


@override_settings(CLINICA_NATIVE_API_ENABLED=True, CLINICA_NATIVE_WRITES_ENABLED=True)
class ApprovedNativeDocumentIntegrationTests(TestCase):
    setUpTestData = classmethod(device_cases.ApprovedDevicePolicyIntegrationTests.setUpTestData.__func__)
    activate = device_cases.ApprovedDevicePolicyIntegrationTests.activate
    approve = device_cases.ApprovedDevicePolicyIntegrationTests.approve
    login = device_cases.ApprovedDevicePolicyIntegrationTests.login
    get_data = device_cases.ApprovedDevicePolicyIntegrationTests.get_data
    PDF = b"%PDF-1.4\nSYNTHETIC-DOCUMENT-QA-ONLY\n%%EOF"

    def setUp(self):
        temporary = TemporaryDirectory(prefix="native-document-policy-qa-")
        self.media = Path(temporary.name)
        self.addCleanup(temporary.cleanup)
        setting = override_settings(MEDIA_ROOT=temporary.name)
        setting.enable()
        self.addCleanup(setting.disable)
        for company in self.companies.values():
            ConfiguracionAvanzadaEmpresa.objects.update_or_create(empresa=company, defaults={"manuales_pdf_habilitados": True})
        self.png = BytesIO()
        Image.new("RGB", (2, 2), "white").save(self.png, format="PNG")

    def upload(self, image=False):
        return SimpleUploadedFile("synthetic.png" if image else "synthetic.pdf",
                                  self.png.getvalue() if image else self.PDF,
                                  content_type="image/png" if image else "application/pdf")

    @staticmethod
    def headers(token, credential=None):
        return {"HTTP_AUTHORIZATION": f"Bearer {token}", **({"HTTP_X_CLINICA_DEVICE": credential} if credential else {})}

    def read(self, token, path, credential=None):
        response = self.get_data(token, path, credential=credential)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertIn("no-store", response["Cache-Control"])
        self.assertNotIn("sessionid", response.cookies)
        return response.json()

    def post_json(self, token, path, schema, fields, credential=None):
        return self.client.post(f"/api/clinica/mobile/v1/{path}", json.dumps({"fields": fields,
            "revision": schema["revision"], "submission_key": schema["submission_key"]}),
            content_type="application/json", secure=True, **self.headers(token, credential))

    def post_document(self, token, path, schema, kind, *, credential=None, file=True):
        data = {"fields": json.dumps({"titulo": "Documento ficticio para pruebas", "descripcion": "Texto sintético sin datos personales"}
                                      if kind != "consentimiento" else {"titulo": "Consentimiento ficticio para pruebas"}),
                "revision": schema["revision"], "submission_key": schema["submission_key"]}
        if file:
            data["imagen" if kind == "evolucion" else "archivo"] = self.upload(kind == "evolucion")
        return self.client.post(f"/api/clinica/mobile/v1/{path}", data, secure=True, **self.headers(token, credential))

    @staticmethod
    def sanitized(value):
        if isinstance(value, list):
            return [ApprovedNativeDocumentIntegrationTests.sanitized(item) for item in value]
        if isinstance(value, dict):
            return {key: "b" * 32 if key == "submission_key" else "a" * 64 if key == "revision"
                    else ApprovedNativeDocumentIntegrationTests.sanitized(item)
                    for key, item in value.items() if key not in {"token", "password", "device_credential", "source_device_credential"}}
        return value

    def bytes(self, response, status=200):
        try:
            self.assertEqual(response.status_code, status)
            self.assertIn("no-store", response["Cache-Control"])
            self.assertEqual(response["X-Content-Type-Options"], "nosniff")
            self.assertNotIn("sessionid", response.cookies)
            return b"".join(response.streaming_content) if response.streaming else response.content
        finally:
            response.close()

    def recipe_fixture(self, company, patient, token):
        root = f"patients/{patient.pk}/recipes/"
        manual = ManualReceta.objects.create(empresa=company, titulo="Manual PDF ficticio", archivo=self.upload())
        template = PlantillaReceta.objects.create(empresa=company, nombre="Plantilla ficticia", diagnostico="Texto diagnóstico ficticio",
            indicaciones_generales="Indicaciones de prueba sin uso clínico", observaciones="Observación ficticia", creada_por=self.user)
        PlantillaRecetaDetalle.objects.create(plantilla=template, medicamento_manual="Medicamento ficticio de plantilla",
            cantidad="Cantidad escrita de prueba", indicaciones="Texto de prueba sin uso clínico")
        schema = self.read(token, root + "form/")
        fields = {"fecha": "2030-01-04", "diagnostico": "Diagnóstico ficticio para pruebas",
                  "indicaciones": "Indicaciones sintéticas sin uso clínico", "observaciones": "Observación ficticia",
                  "medications": [{"producto_id": None, "medicamento_manual": "Medicamento ficticio para pruebas",
                                   "cantidad": "Cantidad escrita de prueba", "indicaciones": "Texto de prueba sin uso clínico", "observaciones": ""}],
                  "manuales": [manual.pk]}
        response = self.post_json(token, root, schema["data"], fields)
        self.assertEqual(response.status_code, 200, response.content)
        recipe_id = response.json()["data"]["id"]
        detail = self.read(token, root + f"{recipe_id}/")
        self.assertEqual(detail["data"]["patient_id"], patient.pk)
        self.assertEqual(len(detail["data"]["medications"]), 1)
        self.assertEqual(detail["data"]["manuals"][0]["id"], manual.pk)
        with patch("clinica_native_api.recipes._generar_receta_pdf_bytes", return_value=self.PDF) as pdf:
            binary = self.get_data(token, root + f"{recipe_id}/pdf/")
            self.assertEqual(self.bytes(binary), self.PDF)
            pdf.assert_called_once()
        options = {field: self.read(token, root + f"options/?field={field}") for field in ("producto", "plantilla", "manual")}
        result = {"recipe_create": schema, "recipe_form": schema, "recipe_list": self.read(token, root),
                  "recipe_detail": detail, "recipe_options": options,
                  "recipe_template": self.read(token, root + f"templates/{template.pk}/"),
                  "manual_list": self.read(token, "manuals/"), "manual_detail": self.read(token, f"manuals/{manual.pk}/")}
        result["recipes_list"] = result["recipe_list"]
        result["manuals_list"] = result["manual_list"]
        self.assertTrue(result["manual_detail"]["data"]["files"][0]["can_share"])
        self.assertEqual(self.bytes(self.get_data(token, f"manuals/{manual.pk}/file/")), self.PDF)
        return result

    def test_real_http_four_company_recipes_documents_and_safe_wire_fixture(self):
        Producto.objects.create(empresa=self.companies["medical_spa"], nombre="Producto de catálogo ficticio", codigo="NATIVE-DOCUMENT-QA", precio=1)
        corpus = {}
        for slug, company in self.companies.items():
            patient = Paciente.objects.get(empresa=company)
            login = self.login(company)
            self.assertEqual(login.status_code, 200, login.content)
            token = login.json()["token"]
            entry = self.recipe_fixture(company, patient, token)
            entry.update({"bootstrap": self.read(token, "bootstrap/"), "patients": self.read(token, "patients/"),
                          "document_catalog": self.read(token, f"patients/{patient.pk}/documents/catalog/"), "document_forms": {}})
            entry["docs_catalog"] = entry["document_catalog"]
            for kind in ("examen", "evolucion", "consentimiento", "documento"):
                categories = tuple(CATEGORIES) if kind == "documento" else ("",)
                for category in categories:
                    query = f"?category={category}" if category else ""
                    root = f"patients/{patient.pk}/documents/{kind}/"
                    schema = self.read(token, root + "form/" + query)
                    response = self.post_document(token, root + query, schema["data"], kind, file=category != "incapacidad")
                    self.assertEqual(response.status_code, 200, response.content)
                    record_id = response.json()["data"]["id"]
                    detail = self.read(token, root + f"{record_id}/")
                    self.assertEqual(detail["data"]["kind"], kind)
                    self.assertEqual(detail["data"]["category"], category)
                    entry[f"docs_form_{kind}" + (f"_{category}" if category else "")] = schema
                    if kind != "documento" or category in {"documento", "incapacidad"}:
                        entry["document_forms"][category if category == "incapacidad" else kind] = schema
                    if kind != "documento" or category == "documento":
                        listing = self.read(token, f"patients/{patient.pk}/documents/?kind={kind}" + (f"&category={category}" if category else ""))
                        entry[f"docs_list_{kind}"], entry[f"docs_detail_{kind}"], entry[f"docs_form_{kind}"] = listing, detail, schema
                        if kind == "examen":
                            entry["document_list"], entry["document_detail"] = listing, detail
                    if detail["data"]["files"]:
                        part = "imagen" if kind == "evolucion" else "archivo"
                        binary_path = root + f"{record_id}/file/?part={part}"
                        expected = self.png.getvalue() if kind == "evolucion" else self.PDF
                        self.assertEqual(self.bytes(self.get_data(token, binary_path)), expected)
                        response = self.client.head(f"/api/clinica/mobile/v1/{binary_path}", secure=True, **self.headers(token))
                        self.assertEqual(self.bytes(response), b"")
                        response = self.client.get(f"/api/clinica/mobile/v1/{binary_path}", secure=True,
                                                   HTTP_RANGE="bytes=0-4", **self.headers(token))
                        self.assertEqual(self.bytes(response, 206), expected[:5])
            corpus[slug] = self.sanitized(entry)
        self.assertEqual(RecetaMedica.objects.count(), 4)
        self.assertEqual(DocumentoClinicoPaciente.objects.count(), 24)
        if os.environ.get("CLINICA_NATIVE_EXPORT_DOCUMENT_WIRE") == "1":
            packed = gzip.compress(json.dumps(corpus, ensure_ascii=False, separators=(",", ":")).encode("utf-8"), mtime=0)
            print("NATIVE_SYNTHETIC_DOCUMENT_WIRE=" + base64.b64encode(packed).decode("ascii"))

    def test_revoked_device_blocks_upload_and_binary_without_changing_existing_bytes_or_history(self):
        _, approval, credential = self.approve()
        login = self.login(device_credential=credential)
        self.assertEqual(login.status_code, 200, login.content)
        token, patient = login.json()["token"], Paciente.objects.get(empresa=self.hospital)
        path = f"patients/{patient.pk}/documents/examen/"
        schema = self.read(token, path + "form/", credential)
        saved = self.post_document(token, path, schema["data"], "examen", credential=credential)
        self.assertEqual(saved.status_code, 200, saved.content)
        item = ExamenPaciente.objects.get(pk=saved.json()["data"]["id"])
        original = (self.media / item.archivo.name).read_bytes()
        note = HistoriaClinicaEspecialidad.objects.create(empresa=self.hospital, paciente=patient, tipo="capilar", observaciones="Historia ficticia conservada")
        another_schema = self.read(token, path + "form/", credential)
        approval.revocado = True
        approval.save(update_fields=["revocado"])
        response = self.post_document(token, path, another_schema["data"], "examen", credential=credential)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.get_data(token, path + f"{item.pk}/file/", credential=credential).status_code, 403)
        self.assertEqual(ExamenPaciente.objects.count(), 1)
        self.assertTrue(HistoriaClinicaEspecialidad.objects.filter(pk=note.pk).exists())
        self.assertEqual((self.media / item.archivo.name).read_bytes(), original)

    def test_foreign_scope_delete_denied_and_manual_read_does_not_authorize_share(self):
        token = self.login(self.hospital).json()["token"]
        own = Paciente.objects.get(empresa=self.hospital)
        other = Paciente.objects.get(empresa=self.companies["medical_spa"])
        self.assertEqual(self.get_data(token, f"patients/{other.pk}/documents/?kind=examen").status_code, 404)
        item = ExamenPaciente.objects.create(empresa=self.hospital, paciente=own, titulo="Examen ficticio", archivo=self.upload())
        response = self.client.delete(f"/api/clinica/mobile/v1/patients/{own.pk}/documents/examen/{item.pk}/", secure=True, **self.headers(token))
        self.assertEqual(response.status_code, 405)
        self.assertTrue(ExamenPaciente.objects.filter(pk=item.pk).exists())
        manual = ManualReceta.objects.create(empresa=self.hospital, titulo="Manual ficticio de lectura", archivo=self.upload())
        role = RolSistema.objects.create(codigo="native-document-read-manual", nombre="Manual lectura ficticia",
            es_rol_clinico=True, usa_permisos_clinicos_granulares=True, usa_permisos_clinicos_v2=True,
            puede_ver_manuales_pdf=True)
        reader = Usuario.objects.create_user(username="native-document-manual-reader", password=self.password,
                                            empresa=self.hospital, rol_sistema=role)
        response = self.client.post("/api/clinica/mobile/v1/auth/login/", json.dumps({"company_slug": self.hospital.slug,
            "username": reader.username, "password": self.password}), content_type="application/json", secure=True)
        self.assertEqual(response.status_code, 200, response.content)
        reader_token = response.json()["token"]
        detail = self.read(reader_token, f"manuals/{manual.pk}/")
        self.assertTrue(detail["data"]["files"][0]["can_view"])
        self.assertFalse(detail["data"]["files"][0]["can_share"])
        self.assertEqual(self.bytes(self.get_data(reader_token, f"manuals/{manual.pk}/file/")), self.PDF)
