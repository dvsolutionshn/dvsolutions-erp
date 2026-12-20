"""Shared upload primitives use synthetic files and isolated temporary storage."""

import hashlib
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, call, patch
import uuid

from django.core.exceptions import PermissionDenied
from django.core.files.storage import FileSystemStorage, InMemoryStorage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import DatabaseError
from django.test import SimpleTestCase, TestCase
from django.utils.datastructures import MultiValueDict

from clinica.forms import ManualRecetaForm
from clinica.models import ExamenPaciente, ManualReceta, Paciente
from core.models import Empresa

from . import documents as docs
from .errors import APIError


def synthetic_upload(name="synthetic.pdf", body=b"%PDF-1.4\nSYNTHETIC-ONLY\n%%EOF", content_type="application/pdf"):
    return SimpleUploadedFile(name, body, content_type=content_type)


def pdf_schema(*names, max_bytes=20 * docs.MIB):
    return [{"name": name, "max_bytes": max_bytes, "allowed_extensions": [".pdf"],
             "content_types": ["application/pdf", "application/x-pdf"]} for name in names or ("archivo",)]


class NativeUploadFingerprintTests(SimpleTestCase):
    def test_schema_fingerprint_preserves_metadata_and_rewinds_original_bytes(self):
        body = b"%PDF-1.4\nSYNTHETIC-CONTENT\n%%EOF"
        upload = synthetic_upload("SYNTHETIC.PDF", body, "application/x-pdf")
        upload.seek(5)
        metadata = docs._fingerprint_uploads(MultiValueDict({"archivo": [upload]}), pdf_schema())
        self.assertEqual(metadata, {"archivo": {"sha256": hashlib.sha256(body).hexdigest(), "size": len(body),
                                               "name": "SYNTHETIC.PDF", "content_type": "application/x-pdf"}})
        self.assertEqual(upload.tell(), 0)
        self.assertEqual(upload.read(), body)
        self.assertEqual(docs._fingerprint_uploads(MultiValueDict(), pdf_schema()), {})

    def test_original_wrapper_uses_unchanged_upload_schema_and_default_total(self):
        context = SimpleNamespace(kind="consentimiento", form=SimpleNamespace(
            fields={"archivo": SimpleNamespace(label="PDF", required=True)}))
        files = MultiValueDict({"archivo": [synthetic_upload()]})
        with patch.object(docs, "_fingerprint_uploads", return_value={"synthetic": True}) as shared:
            self.assertEqual(docs._fingerprint_files(context, files), {"synthetic": True})
        shared.assert_called_once_with(files, docs._uploads(context))
        self.assertEqual(docs.MAX_UPLOAD_BYTES, 30 * docs.MIB)

    def test_schema_rejects_unlisted_duplicate_nonupload_extension_and_mime(self):
        for files, code in (
            (MultiValueDict({"foreign": [synthetic_upload()]}), "invalid_request"),
            (MultiValueDict({"archivo": [synthetic_upload(), synthetic_upload()]}), "invalid_request"),
            ({"archivo": b"not-an-upload"}, "invalid_request"),
            (MultiValueDict({"archivo": [synthetic_upload("synthetic.html")]}), "invalid_upload"),
            (MultiValueDict({"archivo": [synthetic_upload(content_type="text/plain")]}), "invalid_upload"),
        ):
            with self.subTest(code=code, fields=list(files)):
                with self.assertRaises(APIError) as caught:
                    docs._fingerprint_uploads(files, pdf_schema())
                self.assertEqual(caught.exception.code, code)

    def test_actual_chunks_claimed_size_and_explicit_total_are_bounded(self):
        for claimed, chunks, per_file, total in (
            (11, [b"x"], 10, 30),
            (1, [b"x" * 11], 10, 30),
            (3, [b"xx"], 10, 30),
            (8, [b"x" * 8], 10, 7),
        ):
            upload = synthetic_upload()
            upload.size = claimed
            with patch.object(upload, "chunks", return_value=iter(chunks)):
                with self.assertRaises(APIError) as caught:
                    docs._fingerprint_uploads({"archivo": upload}, pdf_schema(max_bytes=per_file), max_total_bytes=total)
            self.assertEqual(caught.exception.code, "upload_too_large")

    def test_default_total_remains_30_mib_and_can_only_be_changed_explicitly(self):
        upload = synthetic_upload()
        upload.size = 31 * docs.MIB
        chunk = b"x" * docs.MIB
        files, schema = {"archivo": upload}, pdf_schema(max_bytes=32 * docs.MIB)
        with patch.object(upload, "chunks", return_value=iter([chunk] * 31)):
            with self.assertRaises(APIError) as caught:
                docs._fingerprint_uploads(files, schema)
        self.assertEqual(caught.exception.code, "upload_too_large")
        with patch.object(upload, "chunks", return_value=iter([chunk] * 31)):
            self.assertEqual(docs._fingerprint_uploads(files, schema, max_total_bytes=32 * docs.MIB)["archivo"]["size"], 31 * docs.MIB)

    def test_manual_original_20_mib_per_pdf_limit_is_not_relaxed(self):
        self.assertEqual(ManualRecetaForm.MAX_ARCHIVO_MB, 20)
        upload = synthetic_upload()
        upload.size = 20 * docs.MIB + 1
        with self.assertRaises(APIError) as caught:
            docs._fingerprint_uploads({"archivo": upload}, pdf_schema(max_bytes=ManualRecetaForm.MAX_ARCHIVO_MB * docs.MIB))
        self.assertEqual(caught.exception.code, "upload_too_large")

    def test_total_includes_every_allowed_part(self):
        files = {name: synthetic_upload(body=b"x" * 6) for name in ("one", "two")}
        with self.assertRaises(APIError):
            docs._fingerprint_uploads(files, pdf_schema("one", "two", max_bytes=10), max_total_bytes=11)
        self.assertEqual(set(docs._fingerprint_uploads(files, pdf_schema("one", "two", max_bytes=10), max_total_bytes=12)), {"one", "two"})


class NativeSafeFileStorageTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = Empresa.objects.create(slug="hospital_mia", nombre="Clínica sintética", rtn="NATIVE-SAFE-UPLOAD")
        cls.patient = Paciente.objects.create(empresa=cls.company, expediente_codigo="SYNTHETIC-UPLOAD", nombre="Paciente sintético")

    def setUp(self):
        super().setUp()
        temporary = TemporaryDirectory(prefix="native-safe-upload-synthetic-")
        self.media = Path(temporary.name)
        self.addCleanup(temporary.cleanup)
        self.storage = FileSystemStorage(location=temporary.name)
        for model in (ManualReceta, ExamenPaciente):
            storage_patch = patch.object(model._meta.get_field("archivo"), "storage", self.storage)
            storage_patch.start()
            self.addCleanup(storage_patch.stop)
        self.prefix = f"clinica/manuales_recetas/empresa_{self.company.pk}/"

    def new_manual(self):
        return ManualReceta(empresa=self.company, titulo="Manual sintético", archivo=synthetic_upload())

    def write_new(self):
        record, created = self.new_manual(), []
        docs._write_one_file(record, "archivo", self.prefix, created)
        return record, created

    def test_writer_uses_new_uuid_path_and_commits_original_bytes_without_saving_row(self):
        record, created = self.write_new()
        name = record.archivo.name
        self.assertTrue(name.startswith(self.prefix))
        self.assertNotIn("\\", name)
        token = PurePosixPath(name).stem
        self.assertEqual(uuid.UUID(hex=token).hex, token)
        self.assertEqual(created, [(self.storage, name, token)])
        self.assertTrue(record.archivo._committed)
        self.assertIsNone(record.pk)
        self.assertEqual((self.media / name).read_bytes(), synthetic_upload().read())
        self.assertEqual(ManualReceta.objects.count(), 0)

    def test_original_writer_wrapper_keeps_code_owned_prefix_and_parts(self):
        record, created, context = object(), [], SimpleNamespace(kind="evolucion")
        with patch.object(docs, "_write_one_file") as shared:
            docs._write_files(record, context, created)
        self.assertEqual(shared.call_args_list, [
            call(record, "imagen", docs.PREFIXES["evolucion", "imagen"], created),
            call(record, "video", docs.PREFIXES["evolucion", "video"], created),
        ])

    def test_missing_upload_does_not_touch_storage(self):
        record, created = ManualReceta(empresa=self.company, archivo=""), []
        with patch.object(self.storage, "save") as save:
            docs._write_one_file(record, "archivo", self.prefix, created)
        self.assertEqual(created, [])
        save.assert_not_called()

    def test_unsupported_or_overwriting_storage_fails_before_writes(self):
        class UnknownFileSystemStorage(FileSystemStorage):
            pass

        for storage in (InMemoryStorage(), FileSystemStorage(location=str(self.media), allow_overwrite=True),
                        UnknownFileSystemStorage(location=str(self.media))):
            record, created = self.new_manual(), []
            record.archivo.storage = storage
            with patch.object(storage, "save") as save, self.assertRaises(APIError) as caught:
                docs._write_one_file(record, "archivo", self.prefix, created)
            self.assertEqual(caught.exception.code, "storage_unavailable")
            self.assertEqual(created, [])
            save.assert_not_called()

    def test_wrong_prefix_traversal_and_symlink_fail_before_writes(self):
        for prefix, generated, symlink in (
            ("clinica/documentos/", None, False),
            (self.prefix, "../outside.pdf", False),
            (self.prefix, None, True),
        ):
            record, created = self.new_manual(), []
            with patch.object(self.storage, "save") as save, patch.object(Path, "is_symlink", return_value=symlink):
                filename_patch = patch.object(record.archivo.field, "generate_filename", return_value=generated) if generated else patch.object(
                    record.archivo.field, "generate_filename", wraps=record.archivo.field.generate_filename)
                with filename_patch, self.assertRaises(PermissionDenied):
                    docs._write_one_file(record, "archivo", prefix, created)
            self.assertEqual(created, [])
            save.assert_not_called()

    def test_uuid_collision_never_overwrites_existing_bytes(self):
        token = uuid.UUID("00000000-0000-4000-8000-000000000001")
        name = self.storage.save(self.prefix + token.hex + ".pdf", synthetic_upload(body=b"SYNTHETIC-OLD"))
        record, created = self.new_manual(), []
        with patch.object(docs.uuid, "uuid4", return_value=token), self.assertRaises(APIError):
            docs._write_one_file(record, "archivo", self.prefix, created)
        self.assertEqual((self.media / name).read_bytes(), b"SYNTHETIC-OLD")
        self.assertEqual(created, [])

    def test_cleanup_deletes_only_proven_new_unreferenced_file_not_old_files(self):
        old = self.storage.save(self.prefix + "synthetic-old.pdf", synthetic_upload(body=b"SYNTHETIC-OLD"))
        record, created = self.write_new()
        docs._cleanup(created + [(self.storage, old, "different-token")])
        self.assertFalse(self.storage.exists(record.archivo.name))
        self.assertEqual((self.media / old).read_bytes(), b"SYNTHETIC-OLD")

    def test_default_annex_reference_is_retained_even_with_false_extra_callback(self):
        record, created = self.write_new()
        ExamenPaciente.objects.create(empresa=self.company, paciente=self.patient, titulo="Alias sintético", archivo=record.archivo.name)
        check = Mock(return_value=False)
        docs._cleanup(created, is_referenced=check)
        self.assertTrue(self.storage.exists(record.archivo.name))
        check.assert_not_called()

    def test_additional_manual_reference_is_retained_and_unreferenced_file_can_be_removed(self):
        record, created = self.write_new()
        record.save()
        check = lambda name: ManualReceta.objects.filter(archivo=name).exists()
        docs._cleanup(created, is_referenced=check)
        self.assertTrue(self.storage.exists(record.archivo.name))
        other, other_created = self.write_new()
        docs._cleanup(other_created, is_referenced=check)
        self.assertFalse(self.storage.exists(other.archivo.name))

    def test_database_failure_extra_callback_failure_and_unknown_outcome_retain_bytes(self):
        record, created = self.write_new()
        with patch.object(ExamenPaciente.objects, "filter", side_effect=DatabaseError("Synthetic unknown outcome")):
            docs._cleanup(created)
        self.assertTrue(self.storage.exists(record.archivo.name))
        for result in (Mock(side_effect=DatabaseError("Synthetic unknown outcome")), Mock(return_value=None)):
            docs._cleanup(created, is_referenced=result)
            self.assertTrue(self.storage.exists(record.archivo.name))
