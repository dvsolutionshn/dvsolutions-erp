"""Clinical evolution reads retain original profile/surgery photo history."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.exceptions import PermissionDenied
from django.core.files.storage import FileSystemStorage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.http import Http404
from django.test import override_settings
from django.utils.datastructures import MultiValueDict

from clinica.models import ExamenPaciente, ManualReceta, Paciente, PacienteFotoEvolucion
from crm.models import CitaCirugiaFoto, CitaCliente
from crm.test_citas_virtuales import _VirtualFixtures
from facturacion.models import Producto

from . import auth, documents as docs, native_photos as photos, native_photos_cases as photo_fixtures
from .errors import APIError


@override_settings(CLINICA_NATIVE_WRITES_ENABLED=True, TIME_ZONE="America/Tegucigalpa")
class NativeEvolutionPhotoAliasTests(_VirtualFixtures):
    image = staticmethod(photo_fixtures.NativePhotoTests.image)
    reauthenticate = staticmethod(photo_fixtures.NativePhotoTests.reauthenticate)
    request = photo_fixtures.NativePhotoTests.request
    actor = photo_fixtures.NativePhotoTests.actor
    surgery = photo_fixtures.NativePhotoTests.surgery
    target = photo_fixtures.NativePhotoTests.target
    payload = staticmethod(photo_fixtures.NativePhotoTests.payload)
    upload = photo_fixtures.NativePhotoTests.upload

    def setUp(self):
        super().setUp()
        self.serial = 0
        temporary = TemporaryDirectory(prefix="native-evolution-alias-synthetic-")
        self.media = Path(temporary.name)
        self.addCleanup(temporary.cleanup)
        media_settings = override_settings(MEDIA_ROOT=temporary.name)
        media_settings.enable()
        self.addCleanup(media_settings.disable)
        self.storage = FileSystemStorage(location=temporary.name)
        for model, part in ((Paciente, "foto_perfil"), (PacienteFotoEvolucion, "imagen"),
                            (PacienteFotoEvolucion, "video"), (CitaCirugiaFoto, "imagen")):
            mocked = patch.object(model._meta.get_field(part), "storage", self.storage)
            mocked.start()
            self.addCleanup(mocked.stop)
        authenticated = patch.object(auth, "authenticate_request", side_effect=self.reauthenticate)
        authenticated.start()
        self.addCleanup(authenticated.stop)

    def profile(self, slug="hospital_mia", color="white"):
        request = self.request(slug)
        self.upload(request, "patient_photos", self.target("patient_photos", slug), color=color)
        return request, PacienteFotoEvolucion.objects.filter(paciente=self.patients[slug]).latest("pk")

    def surgery_photo(self):
        appointment, request = self.surgery(), self.request()
        self.upload(request, "appointment_photos", self.target("appointment_photos", appointment=appointment))
        row = PacienteFotoEvolucion.objects.get(paciente=appointment.paciente)
        return request, appointment, row

    def assert_read(self, request, item, body=None):
        detail = docs.detail(request, item.paciente_id, "evolucion", item.pk)
        self.assertTrue(detail["files"][0]["can_view"])
        self.assertTrue(detail["files"][0]["can_download"])
        self.assertNotIn("clinica/", json.dumps(detail))
        self.assertNotIn("crm/citas/", json.dumps(detail))
        protected = docs.file(request, item.paciente_id, "evolucion", item.pk, "imagen")
        try:
            self.assertEqual(protected.tell(), 0)
            self.assertEqual(protected.read(), body if body is not None else self.image().read())
        finally:
            protected.close()

    def assert_denied(self, request, item):
        for operation in (
            lambda: docs.listing(request, item.paciente_id, "evolucion"),
            lambda: docs.detail(request, item.paciente_id, "evolucion", item.pk),
            lambda: docs.file(request, item.paciente_id, "evolucion", item.pk, "imagen"),
        ):
            with self.assertRaises(PermissionDenied):
                operation()

    def test_four_companies_real_profile_saves_remain_readable_in_evolution_after_replacement(self):
        for slug in self.SLUGS:
            request, old = self.profile(slug)
            self.assert_read(request, old)
            _request, current = self.profile(slug, "black")
            patient = Paciente.objects.get(pk=old.paciente_id)
            self.assertEqual(patient.foto_perfil.name, current.imagen.name)
            self.assertNotEqual(old.imagen.name, current.imagen.name)
            listing = docs.listing(request, patient.pk, "evolucion")
            self.assertEqual({item["id"] for item in listing["data"]["items"]}, {old.pk, current.pk})
            self.assert_read(request, old)
            self.assert_read(request, current, self.image("black").read())
            self.assertTrue(self.storage.exists(old.imagen.name))
            with self.assertRaises(PermissionDenied):
                docs._safe_path(old.imagen, docs.PREFIXES["evolucion", "imagen"])

    def test_original_surgery_saves_and_historical_rows_survive_removed_appointment_photo(self):
        appointment = self.surgery()
        for slug in ("hospital_mia", "serviciosmedicos"):
            self.upload(self.request(slug), "appointment_photos", self.target("appointment_photos", appointment=appointment))
        rows = list(PacienteFotoEvolucion.objects.filter(paciente=appointment.paciente))
        request = self.request()
        self.assertEqual(docs.listing(request, appointment.paciente_id, "evolucion")["meta"]["total"], 2)
        for row in rows:
            self.assert_read(request, row)
        CitaCirugiaFoto.objects.filter(cita=appointment).delete()
        for row in rows:
            self.assert_read(request, row)
            self.assertTrue(self.storage.exists(row.imagen.name))

    def test_evolution_authority_uses_original_annex_rights_not_calendar_or_profile_permissions(self):
        _request, _appointment, item = self.surgery_photo()
        clinical = self.actor(puede_ver_anexos_clinicos=True, puede_descargar_anexos_clinicos=True)
        request = self.request(actor=clinical)
        request.clinica_native_check_source = None
        self.assertFalse(clinical.tiene_permiso_erp("puede_ver_calendario", self.hospital))
        with override_settings(CLINICA_NATIVE_WRITES_ENABLED=False):
            self.assert_read(request, item)
        metadata_only = self.actor(puede_ver_anexos_clinicos=True)
        detail = docs.detail(self.request(actor=metadata_only), item.paciente_id, "evolucion", item.pk)
        self.assertFalse(detail["files"][0]["can_view"])
        with self.assertRaises(PermissionDenied):
            docs.file(self.request(actor=metadata_only), item.paciente_id, "evolucion", item.pk, "imagen")
        general = self.actor(puede_ver_datos_generales_paciente=True)
        with self.assertRaises(PermissionDenied):
            docs.listing(self.request(actor=general), item.paciente_id, "evolucion")

    def test_profile_alias_foreign_current_profiles_or_evolution_rows_fail_closed(self):
        request, item = self.profile()
        second = Paciente.objects.create(empresa=self.hospital, nombre="Otro paciente sintético", expediente_codigo="EVOLUTION-OTHER")
        for patient in (second, self.patients["medical_spa"]):
            Paciente.objects.filter(pk=patient.pk).update(foto_perfil=item.imagen.name)
            self.assert_denied(request, item)
            Paciente.objects.filter(pk=patient.pk).update(foto_perfil="")
            alias = PacienteFotoEvolucion.objects.create(empresa=patient.empresa, paciente=patient, imagen=item.imagen.name)
            self.assert_denied(request, item)
            alias.delete()
        self.assert_read(request, item)

    def test_even_own_product_manual_non_evolution_document_or_video_reference_denies(self):
        request, item = self.profile()
        references = (
            lambda: Producto.objects.create(empresa=self.hospital, nombre="Producto sintético", codigo="EVO-PROD", precio="1.00", foto=item.imagen.name),
            lambda: ManualReceta.objects.create(empresa=self.hospital, titulo="Manual sintético", archivo=item.imagen.name),
            lambda: ExamenPaciente.objects.create(empresa=self.hospital, paciente=item.paciente, titulo="Examen sintético", archivo=item.imagen.name),
            lambda: PacienteFotoEvolucion.objects.create(empresa=self.hospital, paciente=item.paciente, video=item.imagen.name),
        )
        for create in references:
            reference = create()
            self.assert_denied(request, item)
            reference.delete()
        self.assert_read(request, item)

    def test_original_reference_kinds_cannot_cross_profile_and_surgery_prefixes(self):
        request, profile = self.profile()
        appointment = self.surgery()
        reference = CitaCirugiaFoto.objects.create(empresa=self.hospital, cita=appointment, imagen=profile.imagen.name)
        self.assert_denied(request, profile)
        reference.delete()
        self.upload(request, "appointment_photos", self.target("appointment_photos", appointment=appointment))
        surgery = PacienteFotoEvolucion.objects.exclude(pk=profile.pk).get()
        Paciente.objects.filter(pk=surgery.paciente_id).update(foto_perfil=surgery.imagen.name)
        self.assert_denied(request, surgery)

    def test_surgery_references_can_use_other_appointments_for_same_patient_company(self):
        request, appointment, item = self.surgery_photo()
        other = self.appointment(virtual=False)
        CitaCirugiaFoto.objects.create(empresa=self.hospital, cita=other, imagen=item.imagen.name)
        self.assert_read(request, item)
        self.assertEqual(other.paciente_id, appointment.paciente_id)

    def test_surgery_foreign_company_patient_or_orphan_appointment_reference_denies(self):
        request, appointment, item = self.surgery_photo()
        reference = CitaCirugiaFoto.objects.get(cita=appointment)
        CitaCirugiaFoto.objects.filter(pk=reference.pk).update(empresa=self.companies["medical_spa"])
        self.assert_denied(request, item)
        CitaCirugiaFoto.objects.filter(pk=reference.pk).update(empresa=self.hospital)
        CitaCliente.objects.filter(pk=appointment.pk).update(paciente=self.patients["medical_spa"])
        self.assert_denied(request, item)
        CitaCliente.objects.filter(pk=appointment.pk).update(paciente=self.patients["hospital_mia"])
        try:
            CitaCirugiaFoto.objects.filter(pk=reference.pk).update(cita_id=99999999)
            self.assert_denied(request, item)
        finally:
            CitaCirugiaFoto.objects.filter(pk=reference.pk).update(cita=appointment)
        self.assert_read(request, item)

    def test_unrelated_prefixes_traversal_and_symlinks_are_never_read(self):
        request, item = self.profile()
        original = item.imagen.name
        for name in ("../outside.png", "productos/fotos/other.png", "clinica/documentos/other.png",
                     "clinica/pacientes/perfil/../outside.png", "crm/citas/cirugias/../outside.png", "C:/outside.png"):
            PacienteFotoEvolucion.objects.filter(pk=item.pk).update(imagen=name)
            self.assert_denied(request, item)
        PacienteFotoEvolucion.objects.filter(pk=item.pk).update(imagen=original)
        with patch.object(Path, "is_symlink", return_value=True):
            self.assert_denied(request, item)

    def test_image_alias_exception_never_applies_to_video_or_examen_parts(self):
        request, item = self.profile()
        video = PacienteFotoEvolucion.objects.create(empresa=self.hospital, paciente=item.paciente, video=item.imagen.name)
        with self.assertRaises(PermissionDenied):
            docs.file(request, item.paciente_id, "evolucion", video.pk, "video")
        video.delete()
        examen = ExamenPaciente.objects.create(empresa=self.hospital, paciente=item.paciente, titulo="Examen sintético", archivo=item.imagen.name)
        with self.assertRaises(PermissionDenied):
            docs.file(request, item.paciente_id, "examen", examen.pk)

    def test_alias_metadata_never_opens_bytes_and_private_file_verifies_old_image(self):
        request, item = self.profile()
        with patch.object(FileSystemStorage, "open", side_effect=AssertionError("Metadata must not open image bytes")):
            self.assertTrue(docs.detail(request, item.paciente_id, "evolucion", item.pk)["files"][0]["available"])
            self.assertEqual(docs.listing(request, item.paciente_id, "evolucion")["meta"]["total"], 1)
        body = b"%PDF-1.4\nSYNTHETIC-INVALID-IMAGE\n%%EOF"
        name = self.storage.save("clinica/pacientes/perfil/synthetic-old-invalid.png", SimpleUploadedFile("synthetic.png", body, "image/png"))
        old = PacienteFotoEvolucion.objects.create(empresa=self.hospital, paciente=item.paciente, imagen=name)
        self.assertTrue(docs.detail(request, old.paciente_id, "evolucion", old.pk)["files"][0]["available"])
        with self.assertRaises(Http404):
            docs.file(request, old.paciente_id, "evolucion", old.pk, "imagen")
        self.assertEqual((self.media / name).read_bytes(), body)

    def test_oversized_alias_does_not_open_or_truncate_and_original_writer_prefix_is_unchanged(self):
        request, item = self.profile()
        original = (self.media / item.imagen.name).read_bytes()
        with patch.object(FileSystemStorage, "size", return_value=40 * docs.MIB), patch.object(
            FileSystemStorage, "open", side_effect=AssertionError("Oversized bytes must not open")):
            detail = docs.detail(request, item.paciente_id, "evolucion", item.pk)
            self.assertTrue(detail["files"][0]["too_large"])
            with self.assertRaises(APIError) as caught:
                docs.file(request, item.paciente_id, "evolucion", item.pk, "imagen")
            self.assertEqual(caught.exception.code, "document_too_large")
        self.assertEqual((self.media / item.imagen.name).read_bytes(), original)
        self.assertEqual(docs.PREFIXES["evolucion", "imagen"], "clinica/pacientes/evolucion/")
        schema = docs.prepare(request, item.paciente_id, "evolucion")
        result = docs.submit(request, self.payload(schema, titulo="Evolución sintética"),
            MultiValueDict({"imagen": [self.image()]}), item.paciente_id, "evolucion")
        uploaded = PacienteFotoEvolucion.objects.get(pk=result["id"])
        self.assertTrue(uploaded.imagen.name.startswith("clinica/pacientes/evolucion/"))
