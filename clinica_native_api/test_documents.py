"""Append-only documents over synthetic files in an isolated temporary MEDIA_ROOT."""

from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PIL import Image
from django.contrib.sessions.backends.db import SessionStore
from django.core.exceptions import PermissionDenied
from django.core.files.storage import FileSystemStorage, InMemoryStorage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.http import Http404
from django.test import RequestFactory, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from django.utils.datastructures import MultiValueDict

from clinica.mobile_annexes import respuesta_archivo_anexo_app
from clinica.models import ConsentimientoClinico, DocumentoClinicoPaciente, ExamenPaciente, ManualReceta, PacienteFotoEvolucion, ProfesionalSalud
from core.models import ConfiguracionAvanzadaEmpresa, Empresa, RegistroAuditoria, RolSistema, Usuario
from crm.test_citas_virtuales import _VirtualFixtures

from . import auth, documents as docs, mutations, write_forms
from .errors import APIError


@override_settings(CLINICA_NATIVE_WRITES_ENABLED=True, TIME_ZONE="America/Tegucigalpa")
class NativeDocumentTests(_VirtualFixtures):
    def setUp(self):
        super().setUp()
        self.serial = 0
        temporary = TemporaryDirectory(prefix="native-documents-synthetic-")
        self.media = Path(temporary.name)
        self.addCleanup(temporary.cleanup)
        media_settings = override_settings(MEDIA_ROOT=temporary.name)
        media_settings.enable()
        self.addCleanup(media_settings.disable)
        mocked = patch.object(auth, "authenticate_request", side_effect=self.reauthenticate)
        mocked.start()
        self.addCleanup(mocked.stop)

    @staticmethod
    def reauthenticate(request):
        request.user = Usuario.objects.get(pk=request.user.pk)
        request.empresa_erp = Empresa.objects.get(pk=request.empresa_erp.pk)
        request.clinica_native_session = SessionStore(request.clinica_native_session.session_key)
        return request

    def request(self, slug="hospital_mia", actor=None):
        request = RequestFactory().get("/api/clinica/mobile/v1/patients/1/documents/", secure=True)
        request.user, request.empresa_erp = actor or self.admin, self.companies[slug]
        session = SessionStore()
        session.update({"clinica_audience": auth.AUDIENCE, "clinica_user": str(request.user.pk), "clinica_company": request.empresa_erp.pk})
        session.save()
        request.clinica_native_session = session
        return request

    def actor(self, **flags):
        self.serial += 1
        role = RolSistema.objects.create(codigo=f"native-document-{self.serial}", nombre="Documentos sintéticos",
            es_rol_clinico=True, usa_permisos_clinicos_granulares=True, usa_permisos_clinicos_v2=True,
            usa_permisos_acciones_v3=True, **flags)
        user = Usuario.objects.create_user(username=f"native-document-{self.serial}", empresa=self.hospital, rol_sistema=role)
        user.empresas_acceso.add(*(self.companies[slug] for slug in self.SLUGS))
        return user

    @staticmethod
    def upload(name="synthetic.pdf", body=b"%PDF-1.4\nSYNTHETIC-ONLY\n%%EOF", content_type="application/pdf"):
        return SimpleUploadedFile(name, body, content_type=content_type)

    @staticmethod
    def image():
        stream = BytesIO()
        Image.new("RGB", (2, 2), color="white").save(stream, format="PNG")
        return SimpleUploadedFile("synthetic.png", stream.getvalue(), content_type="image/png")

    def payload(self, schema, **fields):
        return {"fields": {"titulo": "Documento clínico ficticio", **fields}, "revision": schema["revision"], "submission_key": schema["submission_key"]}

    def create(self, kind="examen", slug="hospital_mia", category=None, files=None, fields=None, request=None):
        request = request or self.request(slug)
        patient = self.patients[slug]
        schema = docs.prepare(request, patient.pk, kind, category)
        if files is None:
            files = MultiValueDict({"imagen": [self.image()]}) if kind == "evolucion" else MultiValueDict({"archivo": [self.upload()]})
        result = docs.submit(request, self.payload(schema, **(fields or {})), files, patient.pk, kind, category)
        return docs.MODELS[kind].objects.get(pk=result["id"]), request

    def saved_files(self):
        return sorted(str(path.relative_to(self.media)) for path in self.media.rglob("*") if path.is_file())

    @staticmethod
    def model_counts():
        return tuple(model.objects.count() for model in docs.MODELS.values())

    def test_four_company_schemas_reuse_original_forms_and_explicit_native_limits(self):
        before = self.model_counts()
        for slug in self.SLUGS:
            for kind in docs.KINDS:
                category = "documento" if kind == "documento" else None
                schema = docs.prepare(self.request(slug), self.patients[slug].pk, kind, category)
                self.assertEqual(schema["scope"], {"patient_id": self.patients[slug].pk, "kind": kind, "category": category or ""})
                self.assertEqual(schema["multipart_max_bytes"], 32 * docs.MIB)
                names = {field["name"] for section in schema["sections"] for field in section["fields"]}
                self.assertFalse(names.intersection({"paciente", "empresa", "profesional", "creado_por", "contenido", "archivo", "imagen", "video"}))
                self.assertEqual({item["name"] for item in schema["uploads"]}, set(docs.PARTS[kind]))
                for item in schema["uploads"]:
                    self.assertEqual(item["max_bytes"], (10 if item["name"] == "imagen" else 15 if kind == "consentimiento" else 30) * docs.MIB)
        self.assertEqual(self.model_counts(), before)
        self.assertEqual(self.saved_files(), [])

    def test_append_four_kinds_in_each_company_with_original_ownership_and_no_media_urls(self):
        for slug in self.SLUGS:
            for kind in docs.KINDS:
                with self.subTest(slug=slug, kind=kind):
                    item, request = self.create(kind, slug, "documento" if kind == "documento" else None)
                    self.assertEqual(item.empresa_id, self.companies[slug].pk)
                    self.assertEqual(item.paciente_id, self.patients[slug].pk)
                    if kind == "examen":
                        self.assertEqual(item.subido_por_id, self.admin.pk)
                    elif kind != "consentimiento":
                        self.assertEqual(item.creado_por_id, self.admin.pk)
                    info = docs.detail(request, item.paciente_id, kind, item.pk)
                    body = json.dumps(info)
                    self.assertNotIn("/media/", body)
                    self.assertNotIn("clinica/", body)
                    self.assertNotIn("%PDF", body)
                    self.assertTrue(info["files"][0]["can_download"])
                    self.assertTrue(RegistroAuditoria.objects.filter(usuario=self.admin, empresa=self.companies[slug]).exists())
        self.assertEqual(self.model_counts(), (4, 4, 4, 4))
        self.assertEqual(len(self.saved_files()), 16)

    def test_all_six_document_categories_and_original_incapacity_date_and_author_rules(self):
        professional = self.professionals["hospital_mia"]
        professional.usuario = self.admin
        professional.save(update_fields=["usuario"])
        for category in docs.CATEGORIES:
            files = MultiValueDict() if category == "incapacidad" else None
            fields = {"fecha_inicio": "2030-01-01", "fecha_fin": "2030-01-03"} if category == "incapacidad" else None
            item, request = self.create("documento", category=category, files=files, fields=fields)
            self.assertEqual(item.categoria, category)
            if category == "incapacidad":
                self.assertEqual(item.dias, 3)
                self.assertEqual(item.profesional_id, professional.pk)
                self.assertFalse(item.archivo)
        self.assertEqual(DocumentoClinicoPaciente.objects.count(), 6)
        self.assertEqual(len(self.saved_files()), 5)

    def test_original_form_validation_errors_do_not_create_rows_or_files(self):
        request, patient = self.request(), self.patients["hospital_mia"]
        for kind, category, fields, files in (
            ("examen", None, {"titulo": ""}, MultiValueDict({"archivo": [self.upload()]})),
            ("consentimiento", None, {"titulo": "Firma", "estado": "invalid"}, MultiValueDict({"archivo": [self.upload()]})),
            ("evolucion", None, {"titulo": "Foto"}, MultiValueDict()),
            ("evolucion", None, {"titulo": "Foto y vídeo"}, MultiValueDict({"imagen": [self.image()], "video": [self.upload("synthetic.mp4", b"video", "video/mp4")]})),
            ("documento", "incapacidad", {"fecha_inicio": "2030-01-03", "fecha_fin": "2030-01-01"}, MultiValueDict()),
        ):
            with self.subTest(kind=kind, fields=fields):
                schema = docs.prepare(request, patient.pk, kind, category)
                with self.assertRaises(write_forms.FormErrors):
                    docs.submit(request, self.payload(schema, **fields), files, patient.pk, kind, category)
        self.assertEqual(self.model_counts(), (0, 0, 0, 0))
        self.assertEqual(self.saved_files(), [])

    def test_upload_cardinality_types_extensions_and_native_sizes_fail_without_writes(self):
        request, patient = self.request(), self.patients["hospital_mia"]
        schema = docs.prepare(request, patient.pk)
        files_cases = [MultiValueDict({"foreign": [self.upload()]}), MultiValueDict({"archivo": [self.upload(), self.upload()]}),
                       MultiValueDict({"archivo": [self.upload("active.html", b"<script/>", "text/html")]}),
                       MultiValueDict({"archivo": [self.upload("fake.pdf", b"text", "text/plain")]})]
        huge = self.upload()
        huge.size = 31 * docs.MIB
        files_cases.append(MultiValueDict({"archivo": [huge]}))
        for files in files_cases:
            with self.assertRaises(APIError):
                docs.submit(request, self.payload(schema), files, patient.pk)
        with self.assertRaises(APIError):
            docs.submit(request, self.payload(schema, _native_files={}), MultiValueDict(), patient.pk)
        self.assertEqual(self.model_counts(), (0, 0, 0, 0))
        self.assertEqual(self.saved_files(), [])

    def test_per_company_class_category_scopes_cannot_replay_elsewhere(self):
        request, patient = self.request(), self.patients["hospital_mia"]
        schema = docs.prepare(request, patient.pk, "documento", "laboratorio")
        payload = self.payload(schema)
        with self.assertRaises(APIError) as caught:
            docs.submit(request, payload, MultiValueDict({"archivo": [self.upload()]}), patient.pk, "documento", "radiologico")
        self.assertEqual(caught.exception.code, "form_expired")
        with self.assertRaises(Http404):
            docs.prepare(request, self.patients["medical_spa"].pk)
        for kind, category in (("not-a-kind", None), ("examen", "documento"), ("documento", "bad")):
            with self.assertRaises(Http404):
                docs.prepare(request, patient.pk, kind, category)
        self.assertEqual(self.model_counts(), (0, 0, 0, 0))

    def test_receipts_replay_identical_upload_once_and_refuse_different_bytes(self):
        request, patient = self.request(), self.patients["hospital_mia"]
        schema = docs.prepare(request, patient.pk)
        payload = self.payload(schema)
        first = docs.submit(request, payload, MultiValueDict({"archivo": [self.upload()]}), patient.pk)
        replay = docs.submit(request, payload, MultiValueDict({"archivo": [self.upload()]}), patient.pk)
        self.assertEqual(first, replay)
        self.assertEqual(ExamenPaciente.objects.count(), 1)
        self.assertEqual(len(self.saved_files()), 1)
        with self.assertRaises(APIError) as caught:
            docs.submit(request, payload, MultiValueDict({"archivo": [self.upload(body=b"%PDF-CHANGED")]}), patient.pk)
        self.assertEqual(caught.exception.code, "submission_conflict")
        session = SessionStore(request.clinica_native_session.session_key)
        stored = json.dumps(session[mutations.SESSION_KEY])
        self.assertNotIn("synthetic.pdf", stored)
        self.assertNotIn("sha256", stored)
        self.assertNotIn("Documento clínico", stored)

    def test_readonly_cards_and_revoked_upload_permission_never_save(self):
        patient = self.patients["hospital_mia"]
        for flags in ({"solo_lectura_clinica": True}, {"solo_tarjetas_pacientes": True}):
            actor = self.actor(puede_ver_anexos_clinicos=True, puede_subir_anexos_clinicos=True, **flags)
            request = self.request(actor=actor)
            self.assertFalse(docs.permissions(request)["clinical_documents_create"])
            with self.assertRaises(PermissionDenied):
                docs.prepare(request, patient.pk)
        actor = self.actor(puede_subir_anexos_clinicos=True)
        request = self.request(actor=actor)
        schema = docs.prepare(request, patient.pk)
        RolSistema.objects.filter(pk=actor.rol_sistema_id).update(puede_subir_anexos_clinicos=False)
        with self.assertRaises(PermissionDenied):
            docs.submit(request, self.payload(schema), MultiValueDict({"archivo": [self.upload()]}), patient.pk)
        self.assertEqual(self.saved_files(), [])

    def test_upload_only_role_does_not_gain_list_or_binary_access(self):
        actor = self.actor(puede_subir_anexos_clinicos=True)
        item, request = self.create(request=self.request(actor=actor))
        self.assertTrue(docs.can_open(request))
        with self.assertRaises(PermissionDenied):
            docs.listing(request, item.paciente_id)
        with self.assertRaises(PermissionDenied):
            docs.file(request, item.paciente_id, "examen", item.pk)

    def test_limited_and_full_v2_file_access_both_require_existing_download_permission(self):
        item, unused = self.create()
        for general in (False, True):
            for download in (False, True):
                actor = self.actor(puede_ver_anexos_clinicos=True,
                    puede_ver_datos_generales_paciente=general, puede_descargar_anexos_clinicos=download)
                request = self.request(actor=actor)
                info = docs.detail(request, item.paciente_id, "examen", item.pk)
                self.assertEqual(info["files"][0]["can_view"], download)
                self.assertEqual(info["files"][0]["can_download"], download)
                if download:
                    protected = docs.file(request, item.paciente_id, "examen", item.pk)
                    try:
                        self.assertEqual(protected.read(), (self.media / item.archivo.name).read_bytes())
                    finally:
                        protected.close()
                else:
                    with self.assertRaises(PermissionDenied):
                        docs.file(request, item.paciente_id, "examen", item.pk)

    def test_foreign_professional_treatment_or_appointment_denies_before_projection(self):
        item, request = self.create("documento", category="documento")
        DocumentoClinicoPaciente.objects.filter(pk=item.pk).update(profesional=self.professionals["medical_spa"])
        with self.assertRaises(PermissionDenied):
            docs.listing(request, item.paciente_id, "documento", "documento")
        consent, request = self.create("consentimiento")
        # An orphan relation must also be rejected before select_related hides it.
        for relation in ("tratamiento", "cita"):
            ConsentimientoClinico.objects.filter(pk=consent.pk).update(**{relation + "_id": 9999999})
            try:
                with self.assertRaises(PermissionDenied):
                    docs.detail(request, consent.paciente_id, "consentimiento", consent.pk)
            finally:
                ConsentimientoClinico.objects.filter(pk=consent.pk).update(**{relation + "_id": None})

    def test_foreign_alias_traversal_wrong_prefix_and_symlink_are_not_opened(self):
        item, request = self.create()
        ExamenPaciente.objects.create(empresa=self.companies["medical_spa"], paciente=self.patients["medical_spa"], titulo="Referencia ficticia ajena", archivo=item.archivo.name)
        with self.assertRaises(PermissionDenied):
            docs.file(request, item.paciente_id, "examen", item.pk)
        ExamenPaciente.objects.filter(empresa=self.companies["medical_spa"]).delete()
        original = item.archivo.name
        for path in ("../outside.pdf", "clinica/documentos/other.pdf", "C:/outside.pdf"):
            ExamenPaciente.objects.filter(pk=item.pk).update(archivo=path)
            with self.assertRaises(PermissionDenied):
                docs.file(request, item.paciente_id, "examen", item.pk)
        ExamenPaciente.objects.filter(pk=item.pk).update(archivo=original)
        with patch.object(Path, "is_symlink", return_value=True), self.assertRaises(PermissionDenied):
            docs.file(request, item.paciente_id, "examen", item.pk)

    def test_database_failure_and_receipt_failure_remove_only_proven_new_files(self):
        sentinel, unused = self.create()
        original = self.saved_files()
        for target in ("clinica.models.ExamenPaciente.save", "clinica_native_api.mutations._store"):
            request, patient = self.request(), self.patients["hospital_mia"]
            schema = docs.prepare(request, patient.pk)
            with patch(target, side_effect=RuntimeError("Synthetic DB failure")):
                with self.assertRaises(RuntimeError):
                    docs.submit(request, self.payload(schema), MultiValueDict({"archivo": [self.upload()]}), patient.pk)
            self.assertEqual(self.saved_files(), original)
            self.assertEqual(ExamenPaciente.objects.count(), 1)
            self.assertTrue(sentinel.archivo.storage.exists(sentinel.archivo.name))

    def test_unsupported_and_overwriting_storages_fail_closed_without_file_or_row(self):
        request, patient = self.request(), self.patients["hospital_mia"]
        for storage in (InMemoryStorage(), FileSystemStorage(location=str(self.media), allow_overwrite=True)):
            schema = docs.prepare(request, patient.pk)
            field = ExamenPaciente._meta.get_field("archivo")
            with patch.object(field, "storage", storage):
                with self.assertRaises(APIError) as caught:
                    docs.submit(request, self.payload(schema), MultiValueDict({"archivo": [self.upload()]}), patient.pk)
            self.assertEqual(caught.exception.code, "storage_unavailable")
        self.assertEqual(self.saved_files(), [])
        self.assertEqual(ExamenPaciente.objects.count(), 0)

    def test_bounded_pagination_has_no_row_scaled_database_queries(self):
        item, request = self.create()
        with CaptureQueriesContext(connection) as one:
            docs.listing(self.request(), item.paciente_id, page_size=5)
        for unused in range(8):
            ExamenPaciente.objects.create(empresa=self.hospital, paciente=self.patients["hospital_mia"], titulo="Otro sintético", archivo=item.archivo.name)
        with CaptureQueriesContext(connection) as many:
            listing = docs.listing(self.request(), item.paciente_id, page_size=5)
        # Session creation is deliberately inside both captured contexts.
        self.assertEqual(len(one), len(many))
        self.assertEqual(len(listing["data"]["items"]), 5)
        self.assertEqual(listing["meta"]["total"], 9)
        self.assertTrue(listing["meta"]["has_more"])
        with self.assertRaises(ValueError):
            docs.listing(self.request(), item.paciente_id, page_size=51)

    def test_binary_head_range_and_invalid_range_use_original_bytes_without_mutation(self):
        item, request = self.create()
        path = self.media / item.archivo.name
        original = path.read_bytes()
        for method, header, status, expected in (("GET", "bytes=0-4", 206, original[:5]),
                                                ("HEAD", "bytes=0-4", 200, b""),
                                                ("GET", "bytes=99999-", 416, b"")):
            request.method = method
            request.META["HTTP_RANGE"] = header
            file = docs.file(request, item.paciente_id, "examen", item.pk)
            response = respuesta_archivo_anexo_app(request, request.empresa_erp, file)
            self.assertEqual(response.status_code, status)
            body = b"".join(response.streaming_content) if response.streaming else response.content
            self.assertEqual(body, expected)
            response.close()
        self.assertEqual(path.read_bytes(), original)

    def test_oversized_existing_binary_is_preserved_and_reported_not_truncated(self):
        item, request = self.create()
        before = (self.media / item.archivo.name).read_bytes()
        with patch.object(FileSystemStorage, "size", return_value=40 * docs.MIB):
            info = docs.detail(request, item.paciente_id, "examen", item.pk)["files"][0]
            self.assertTrue(info["too_large"])
            self.assertFalse(info["can_view"])
            with self.assertRaises(APIError) as caught:
                docs.file(request, item.paciente_id, "examen", item.pk)
            self.assertEqual(caught.exception.status, 413)
        self.assertEqual((self.media / item.archivo.name).read_bytes(), before)

    def test_manuals_keep_original_company_permission_configuration_and_pdf_bytes(self):
        for slug in self.SLUGS:
            ConfiguracionAvanzadaEmpresa.objects.update_or_create(empresa=self.companies[slug], defaults={"manuales_pdf_habilitados": True})
        for slug in self.SLUGS:
            company = self.companies[slug]
            manual = ManualReceta.objects.create(empresa=company, titulo="Manual ficticio", archivo=self.upload())
            ManualReceta.objects.create(empresa=company, titulo="Inactivo ficticio", archivo=self.upload(), activo=False)
            request = self.request(slug)
            listing = docs.manuals(request)
            self.assertEqual(listing["meta"]["total"], 1)
            self.assertEqual(listing["data"]["items"][0]["id"], manual.pk)
            self.assertNotIn("clinica/", json.dumps(listing))
            protected = docs.manual_file(request, manual.pk)
            try:
                self.assertTrue(protected.read().startswith(b"%PDF"))
            finally:
                protected.close()
            other = next(value for value in self.SLUGS if value != slug)
            with self.assertRaises(Http404):
                docs.manual_detail(self.request(other), manual.pk)
        actor = self.actor(puede_enviar_manuales_pdf=True)
        with self.assertRaises(PermissionDenied):
            docs.manuals(self.request(actor=actor))

    def test_manual_wrong_storage_prefix_and_missing_files_do_not_export_a_url(self):
        ConfiguracionAvanzadaEmpresa.objects.update_or_create(empresa=self.hospital, defaults={"manuales_pdf_habilitados": True})
        request = self.request()
        manual = ManualReceta.objects.create(empresa=self.hospital, titulo="Ficticio", archivo="clinica/examenes/foreign.pdf")
        with self.assertRaises(PermissionDenied):
            docs.manual_file(request, manual.pk)
        ManualReceta.objects.filter(pk=manual.pk).update(archivo=f"clinica/manuales_recetas/empresa_{self.hospital.pk}/missing.pdf")
        info = docs.manual_detail(self.request(), manual.pk)
        self.assertFalse(info["files"][0]["available"])
        with self.assertRaises(Http404):
            docs.manual_file(self.request(), manual.pk)

    def test_upload_only_catalog_does_not_query_or_reveal_prior_records(self):
        actor = self.actor(puede_subir_anexos_clinicos=True)
        request = self.request(actor=actor)
        with CaptureQueriesContext(connection) as captured:
            catalog = docs.creation_catalog(request, self.patients["hospital_mia"].pk)
        self.assertEqual(len(catalog["kinds"]), 4)
        self.assertEqual(len(catalog["categories"]), 6)
        self.assertNotIn("items", catalog)
        self.assertNotIn("total", catalog)
        for query in captured.captured_queries:
            for model in docs.MODELS.values():
                self.assertNotIn('"' + model._meta.db_table + '"', query["sql"])
        with self.assertRaises(PermissionDenied):
            docs.listing(self.request(actor=actor), self.patients["hospital_mia"].pk)

    def test_manual_read_and_system_share_are_distinct_existing_permissions(self):
        ConfiguracionAvanzadaEmpresa.objects.update_or_create(empresa=self.hospital, defaults={"manuales_pdf_habilitados": True})
        manual = ManualReceta.objects.create(empresa=self.hospital, titulo="Manual ficticio", archivo=self.upload())
        reader = self.actor(puede_ver_manuales_pdf=True)
        descriptor = docs.manual_detail(self.request(actor=reader), manual.pk)["files"][0]
        self.assertTrue(descriptor["can_view"])
        self.assertFalse(descriptor["can_share"])
        sender = self.actor(puede_ver_manuales_pdf=True, puede_enviar_manuales_pdf=True)
        self.assertTrue(docs.manual_detail(self.request(actor=sender), manual.pk)["files"][0]["can_share"])
        self.assertFalse(docs.permissions(self.request(actor=reader))["clinical_manuals_share"])

    def test_native_word_export_keeps_original_bytes_and_specific_mime(self):
        mime = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        record, request = self.create("documento", category="documento", files=MultiValueDict({
            "archivo": [self.upload("synthetic.docx", b"PK-SYNTHETIC-DOCUMENT", mime)]}))
        descriptor = docs.detail(request, record.paciente_id, "documento", record.pk)["files"][0]
        self.assertEqual(descriptor["mime_type"], mime)
        self.assertTrue(descriptor["can_share"])
        field = docs.file(request, record.paciente_id, "documento", record.pk)
        try:
            self.assertEqual(field.read(), b"PK-SYNTHETIC-DOCUMENT")
        finally:
            field.close()
