"""Synthetic APP evolution batches; no real contacts or large upload claims."""
from base64 import b64decode
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PIL import Image

from django import forms
from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import SimpleUploadedFile
from django.http import Http404, HttpResponse, QueryDict
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from django.utils.datastructures import MultiValueDict

from core.models import Empresa, EmpresaModulo, Modulo, RegistroAuditoria, RolSistema, Usuario
from . import views
from .forms import IncapacidadClinicaForm, PacienteFotoEvolucionForm
from .mobile_annex_uploads import (
    MAX_FILES_BYTES, _configurar_widget, guardar_lote, preparar_lote, subir_anexo_app,
)
from .models import DocumentoClinicoPaciente, Paciente, PacienteFotoEvolucion


MIB = 1024 * 1024
SLUGS = ("hospital_mia", "medical_spa", "luque_aestetic", "serviciosmedicos")
# Original synthetic silent black 16x16 H.264 MP4, generated locally with one
# frame. Embedded to keep these tests independent of ffmpeg or temporary data.
SYNTHETIC_MP4 = b64decode(
    "AAAAJGZ0eXBpc29tAAACAGlzb21pc282aXNvMmF2YzFtcDQxAAAC5G1vb3YAAABsbXZoZAAAAAAAAAAAAAAAAAAAA+gAAAAAAAEAAAEAAAAAAAAAAAAAAAABAAAAAAAAAAAAAAAAAAAAAQAAAAAAAAAAAAAAAAAAQAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAIAAAHndHJhawAAAFx0a2hkAAAAAwAAAAAAAAAAAAAAAQAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAABAAAAAAAAAAAAAAAAAAAAAQAAAAAAAAAAAAAAAAAAQAAAAAAQAAAAEAAAAAABg21kaWEAAAAgbWRoZAAAAAAAAAAAAAAAAAAAQAAAAAAAVcQAAAAAAC1oZGxyAAAAAAAAAAB2aWRlAAAAAAAAAAAAAAAAVmlkZW9IYW5kbGVyAAAAAS5taW5mAAAAFHZtaGQAAAABAAAAAAAAAAAAAAAkZGluZgAAABxkcmVmAAAAAAAAAAEAAAAMdXJsIAAAAAEAAADuc3RibAAAAKJzdHNkAAAAAAAAAAEAAACSYXZjMQAAAAAAAAABAAAAAAAAAAAAAAAAAAAAAAAQABAASAAAAEgAAAAAAAAAARVMYXZjNjEuMTkuMTAwIGxpYngyNjQAAAAAAAAAAAAAABj//wAAACxhdmNDAULACv/hABVnQsAK2nsBEAAAAwAQAAADACDxImoBAARozg/IAAAAEHBhc3AAAAABAAAAAQAAABBzdHRzAAAAAAAAAAAAAAAQc3RzYwAAAAAAAAAAAAAAFHN0c3oAAAAAAAAAAAAAAAAAAAAQc3RjbwAAAAAAAAAAAAAAKG12ZXgAAAAgdHJleAAAAAAAAAABAAAAAQAAAAAAAAAAAAAAAAAAAGF1ZHRhAAAAWW1ldGEAAAAAAAAAIWhkbHIAAAAAAAAAAG1kaXJhcHBsAAAAAAAAAAAAAAAALGlsc3QAAAAkqXRvbwAAABxkYXRhAAAAAQAAAABMYXZmNjEuNy4xMDAAAABwbW9vZgAAABBtZmhkAAAAAAAAAAEAAABYdHJhZgAAACR0ZmhkAAAAOQAAAAEAAAAAAAADCAAAQAAAAAJlAQEAAAAAABR0ZmR0AQAAAAAAAAAAAAAAAAAAGHRydW4AAAAFAAAAAQAAAHgCAAAAAAACbW1kYXQAAAJTBgX//0/cRem95tlIt5Ys2CDZI+7veDI2NCAtIGNvcmUgMTY0IHIzMTkyIGMyNGUwNmMgLSBILjI2NC9NUEVHLTQgQVZDIGNvZGVjIC0gQ29weWxlZnQgMjAwMy0yMDI0IC0gaHR0cDovL3d3dy52aWRlb2xhbi5vcmcveDI2NC5odG1sIC0gb3B0aW9uczogY2FiYWM9MCByZWY9MSBkZWJsb2NrPTA6MDowIGFuYWx5c2U9MDowIG1lPWRpYSBzdWJtZT0wIHBzeT0xIHBzeV9yZD0xLjAwOjAuMDAgbWl4ZWRfcmVmPTAgbWVfcmFuZ2U9MTYgY2hyb21hX21lPTEgdHJlbGxpcz0wIDh4OGRjdD0wIGNxbT0wIGRlYWR6b25lPTIxLDExIGZhc3RfcHNraXA9MSBjaHJvbWFfcXBfb2Zmc2V0PTAgdGhyZWFkcz0xIGxvb2thaGVhZF90aHJlYWRzPTEgc2xpY2VkX3RocmVhZHM9MCBucj0wIGRlY2ltYXRlPTEgaW50ZXJsYWNlZD0wIGJsdXJheV9jb21wYXQ9MCBjb25zdHJhaW5lZF9pbnRyYT0wIGJmcmFtZXM9MCB3ZWlnaHRwPTAga2V5aW50PTI1MCBrZXlpbnRfbWluPTEgc2NlbmVjdXQ9MCBpbnRyYV9yZWZyZXNoPTAgcmM9Y3JmIG1idHJlZT0wIGNyZj0yMy4wIHFjb21wPTAuNjAgcXBtaW49MCBxcG1heD02OSBxcHN0ZXA9NCBpcF9yYXRpbz0xLjQwIGFxPTAAgAAAAApliIQ6JigACQLgAAAAQ21mcmEAAAArdGZyYQEAAAAAAAABAAAAAAAAAAEAAAAAAAAAAAAAAAAAAAMIAQEBAAAAEG1mcm8AAAAAAAAAQw=="
)


def image_upload(name="synthetic.png", image_format="PNG", *, padded_size=None):
    """A real tiny Pillow image; any requested padding is actual file bytes."""
    stream = BytesIO()
    Image.new("RGB", (12, 12), color=(40, 80, 120)).save(stream, image_format)
    content = stream.getvalue()
    if padded_size is not None:
        content = content.ljust(padded_size, b"\0")
    mime = {"PNG": "image/png", "JPEG": "image/jpeg", "WEBP": "image/webp"}[image_format]
    return SimpleUploadedFile(name, content, content_type=mime)


def video_upload(name="synthetic.mp4", mime="video/mp4", *, declared_size=None):
    # The unchanged canonical video field checks MIME/size, not the codec. A
    # declared size tests policy only, never physical transport or media bytes.
    result = SimpleUploadedFile(name, SYNTHETIC_MP4, content_type=mime)
    if declared_size is not None:
        result.size = declared_size
    return result


def media_data():
    return {"tipo": "control", "titulo": "Evolucion sintetica", "descripcion": "Metadatos compartidos QA",
            "fecha": "2027-01-04T10:20"}


class MobileAnnexMediaPolicyTests(SimpleTestCase):
    def prepare(self, files=None, *, slug="hospital_mia", app=True, data=None,
                form_class=PacienteFotoEvolucionForm):
        company = SimpleNamespace(pk=11, slug=slug)
        post = QueryDict(mutable=True)
        post.update(media_data() if data is None else data)
        request = SimpleNamespace(method="POST", POST=post, GET=QueryDict(), FILES=MultiValueDict(files or {}))
        with patch("clinica.mobile_annex_uploads.es_anexos_app", return_value=app):
            return preparar_lote(request, company, form_class, empresa=company)

    def test_four_apps_mixed_batch_exact_200_mib_uses_one_original_form_per_file(self):
        for slug in SLUGS:
            with self.subTest(slug=slug):
                photos = [image_upload(), image_upload("synthetic.jpg", "JPEG")]
                videos = [video_upload(declared_size=120 * MIB),
                          video_upload("other.mov", "video/quicktime",
                                       declared_size=80 * MIB - sum(item.size for item in photos))]
                form, batch = self.prepare({"imagen": photos, "video": videos}, slug=slug)
                self.assertTrue(form.is_valid(), form.errors)
                self.assertEqual(sum(item.size for item in photos + videos), MAX_FILES_BYTES)
                self.assertEqual(len(batch), 4)
                self.assertEqual(len({id(item.instance) for item in batch}), 4)
                for item, upload in zip(batch, photos + videos):
                    self.assertIs(type(item), PacienteFotoEvolucionForm)
                    self.assertTrue(bool(item.cleaned_data["imagen"]) ^ bool(item.cleaned_data["video"]))
                    self.assertIs(item.cleaned_data["imagen"] or item.cleaned_data["video"], upload)
                    self.assertEqual(item.cleaned_data["titulo"], media_data()["titulo"])
                    self.assertEqual(item.cleaned_data["tipo"], "control")
                self.assertEqual(form.mobile_annex_upload_kind, "media")
                self.assertEqual(form.mobile_annex_upload_max_bytes, 200 * MIB)
                for key, cap in (("imagen", 10), ("video", 120)):
                    field = form.fields[key]
                    self.assertTrue(field.widget.allow_multiple_selected)
                    self.assertEqual(field.widget.attrs["data-mobile-annex-max-bytes"], str(200 * MIB))
                    self.assertIn(f"{cap} MB", field.help_text)
                    self.assertIn("200 MB en total", field.help_text)
                # Installing display widgets must not re-clean canonical files.
                self.assertTrue(form.is_valid(), form.errors)

    def test_one_byte_over_combined_total_rejects_every_file(self):
        photo = image_upload()
        form, batch = self.prepare({"imagen": [photo], "video": [video_upload(declared_size=120 * MIB),
            video_upload("other.mp4", declared_size=80 * MIB - photo.size + 1)]})
        self.assertFalse(form.is_valid())
        self.assertIn("200 MB en total", str(form.non_field_errors()))
        self.assertEqual(form.data["titulo"], media_data()["titulo"])
        callback = Mock()
        with self.assertRaises(ValueError):
            guardar_lote(batch, callback)
        callback.assert_not_called()

    def test_individual_video_limit_is_still_120_mib(self):
        form, _ = self.prepare({"video": [video_upload(declared_size=120 * MIB)]})
        self.assertTrue(form.is_valid(), form.errors)
        form, _ = self.prepare({"video": [video_upload(declared_size=120 * MIB + 1)]})
        self.assertFalse(form.is_valid())
        self.assertIn("120 MB", str(form.errors["video"]))

    def test_individual_image_limit_uses_actual_valid_image_bytes_not_fake_size(self):
        photo = image_upload(padded_size=10 * MIB)
        self.assertEqual(len(photo.file.getvalue()), photo.size)
        form, _ = self.prepare({"imagen": [photo]})
        self.assertTrue(form.is_valid(), form.errors)
        oversized = image_upload(padded_size=10 * MIB + 1)
        self.assertEqual(len(oversized.file.getvalue()), oversized.size)
        form, _ = self.prepare({"imagen": [oversized]})
        self.assertFalse(form.is_valid())
        self.assertIn("10 MB", str(form.errors["imagen"]))

    def test_canonical_pillow_validation_and_later_video_mime_errors_are_retained(self):
        invalid_image = SimpleUploadedFile("broken.png", b"NOT AN IMAGE", content_type="image/png")
        for files, error_field in (({"imagen": [image_upload(), invalid_image]}, "imagen"),
                ({"imagen": [image_upload()], "video": [video_upload(mime="application/octet-stream")]}, "video")):
            form, batch = self.prepare(files)
            self.assertFalse(form.is_valid())
            self.assertIn(error_field, form.errors)
            self.assertIn("Archivo 2:", str(form.errors[error_field]))
            with self.assertRaises(ValueError):
                guardar_lote(batch, lambda item: self.fail("An invalid batch must not save"))

    def test_each_original_image_and_video_format_is_kept(self):
        for image_format, suffix in (("JPEG", "jpg"), ("PNG", "png"), ("WEBP", "webp")):
            form, _ = self.prepare({"imagen": [image_upload("synthetic." + suffix, image_format)]})
            self.assertTrue(form.is_valid(), form.errors)
        for mime, suffix in (("video/mp4", "mp4"), ("video/webm", "webm"),
                             ("video/quicktime", "mov"), ("video/x-msvideo", "avi")):
            form, _ = self.prepare({"video": [video_upload("synthetic." + suffix, mime)]})
            self.assertTrue(form.is_valid(), form.errors)

    def test_empty_and_unknown_file_fields_cannot_be_dropped(self):
        for files in ({}, {"imagen": [SimpleUploadedFile("empty.png", b"", content_type="image/png")]}):
            form, _ = self.prepare(files)
            self.assertFalse(form.is_valid())
        form, batch = self.prepare({"imagen": [image_upload()], "unexpected": [video_upload()]})
        self.assertFalse(form.is_valid())
        self.assertIn("campo de archivo no permitido", str(form.non_field_errors()))
        with self.assertRaises(ValueError):
            guardar_lote(batch, lambda item: self.fail("An unknown field must not save"))

    def test_invalid_size_metadata_fails_closed(self):
        for size in (-1, True, None):
            with self.subTest(size=size):
                upload = video_upload()
                upload.size = size
                form, _ = self.prepare({"video": [upload]})
                self.assertFalse(form.is_valid())
                self.assertIn("comprobar el tamaño", str(form.non_field_errors()))

    @override_settings(DATA_UPLOAD_MAX_NUMBER_FILES=1)
    def test_count_policy_is_combined_across_both_pickers(self):
        form, _ = self.prepare({"imagen": [image_upload()], "video": [video_upload()]})
        self.assertFalse(form.is_valid())
        self.assertIn("máximo de 1 archivos", str(form.non_field_errors()))
        for key in ("imagen", "video"):
            self.assertEqual(form.fields[key].widget.attrs["data-mobile-annex-max-files"], "1")

    @override_settings(DATA_UPLOAD_MAX_NUMBER_FILES=None)
    def test_disabled_count_limit_is_not_replaced(self):
        form, _ = self.prepare({"imagen": [image_upload()], "video": [video_upload()]})
        self.assertTrue(form.is_valid(), form.errors)
        for key in ("imagen", "video"):
            self.assertNotIn("data-mobile-annex-max-files", form.fields[key].widget.attrs)

    def test_pc_and_outside_companies_keep_original_single_file_and_xor_rules(self):
        for slug, app in (("hospital_mia", False), ("outside-clinics", True)):
            form, batch = self.prepare({"imagen": [image_upload()], "video": [video_upload()]}, slug=slug, app=app)
            self.assertEqual(batch, [form])
            self.assertFalse(form.is_valid())
            self.assertIn("solo una foto o solo un video", str(form.non_field_errors()))
            self.assertFalse(hasattr(form, "mobile_annex_upload_kind"))
            for key in ("imagen", "video"):
                self.assertFalse(form.fields[key].widget.allow_multiple_selected)
        untouched = PacienteFotoEvolucionForm()
        for key in ("imagen", "video"):
            self.assertFalse(untouched.fields[key].widget.allow_multiple_selected)

    def test_structured_disability_keeps_one_optional_attachment_not_a_batch(self):
        data = {"titulo": "Incapacidad sintetica", "fecha_documento": "2027-01-04",
                "fecha_inicio": "2027-01-04", "fecha_fin": "2027-01-05", "descripcion": "QA"}
        for files in ({}, {"archivo": [SimpleUploadedFile("signed.pdf", b"%PDF QA", content_type="application/pdf")]}):
            form, batch = self.prepare(files, data=data, form_class=IncapacidadClinicaForm)
            self.assertTrue(form.is_valid(), form.errors)
            self.assertEqual(batch, [form])
            self.assertFalse(form.fields["archivo"].required)
            self.assertFalse(form.fields["archivo"].widget.allow_multiple_selected)
            self.assertFalse(hasattr(form, "mobile_annex_upload_max_bytes"))
            self.assertEqual(form.cleaned_data["dias"], 2)

    def test_default_widget_api_still_supports_the_no_database_source_check(self):
        form = SimpleNamespace(fields={"archivo": forms.FileField()})
        _configurar_widget(form, 100)
        self.assertEqual(form.mobile_annex_upload_kind, "document")
        self.assertEqual(form.fields["archivo"].widget.attrs["data-mobile-annex-max-files"], "100")

    def test_media_picker_labels_are_plural_only_on_the_request_local_app_form(self):
        form, _ = self.prepare({"imagen": [image_upload()]})
        self.assertEqual(form.fields["imagen"].label, "Fotos de evolución")
        self.assertEqual(form.fields["video"].label, "Videos de evolución")
        original = PacienteFotoEvolucionForm()
        self.assertEqual(original.fields["imagen"].label, "Foto de evolucion")
        self.assertEqual(original.fields["video"].label, "Video de evolucion")

    def test_evolution_alias_delegates_without_parsing_files_and_rejects_bad_scope(self):
        class NoBody:
            def __get__(self, instance, owner):
                raise AssertionError("The transport alias must not parse files before authorization")
        class Request:
            GET = QueryDict("app=1")
            POST = NoBody()
            FILES = NoBody()
            user = SimpleNamespace(is_authenticated=True)
        request = Request()
        for slug in SLUGS:
            with patch("clinica.views.registrar_foto_evolucion", return_value=HttpResponse("QA")) as original:
                response = subir_anexo_app(request, slug, 123, "evolucion")
                self.assertEqual(response.status_code, 200)
                original.assert_called_once_with(request, slug, 123)
        for slug, kind, category in (("outside-clinics", "evolucion", None),
                                    ("hospital_mia", "evolucion", "documento"),
                                    ("hospital_mia", "documento", "incapacidad")):
            with self.assertRaises(Http404):
                subir_anexo_app(request, slug, 123, kind, category)
        request.GET = QueryDict()
        with self.assertRaises(Http404):
            subir_anexo_app(request, "hospital_mia", 123, "evolucion")


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class MobileAnnexMediaIntegrationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.companies, cls.patients = {}, {}
        module, _ = Modulo.objects.get_or_create(codigo="clinica_medica", defaults={"nombre": "Clinica sintetica"})
        for index, slug in enumerate(SLUGS, 1):
            company = Empresa.objects.create(nombre="Media QA " + slug, slug=slug,
                rtn="MEDIA-BATCH-" + str(index), tipo_solucion="clinica")
            EmpresaModulo.objects.get_or_create(empresa=company, modulo=module, defaults={"activo": True})
            cls.companies[slug] = company
            cls.patients[slug] = Paciente.objects.create(empresa=company, nombre="Paciente sintetico media",
                expediente_codigo="MEDIA-QA-" + str(index))
        cls.company = cls.companies[SLUGS[0]]
        role = RolSistema.objects.create(nombre="Media anexos QA", codigo="annex-media-qa", es_rol_clinico=True,
            usa_permisos_clinicos_granulares=True, puede_ver_pacientes=True, puede_ver_datos_generales_paciente=True,
            puede_ver_anexos_clinicos=True, puede_subir_anexos_clinicos=True)
        cls.user = Usuario.objects.create_user(username="annex-media-synthetic", password="test",
            empresa=cls.company, rol_sistema=role)
        cls.user.empresas_acceso.add(*cls.companies.values())

    def setUp(self):
        self.media = TemporaryDirectory(prefix="dv-annex-media-qa-")
        self.addCleanup(self.media.cleanup)
        storage_settings = override_settings(MEDIA_ROOT=self.media.name,
            STORAGES={"default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
                      "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}})
        storage_settings.enable()
        self.addCleanup(storage_settings.disable)
        self.client.force_login(self.user)
        for transport in ("EmailMultiAlternatives.send", "subir_documento_whatsapp", "enviar_documento_whatsapp"):
            patcher = patch("clinica.views." + transport)
            mocked = patcher.start()
            self.addCleanup(patcher.stop)
            self.addCleanup(mocked.assert_not_called)

    def url(self, slug="hospital_mia", *, app=True):
        url = reverse("clinica_registrar_foto_evolucion", args=[slug, self.patients[slug].pk])
        return url + ("?app=1" if app else "")

    def test_four_apps_save_each_file_once_with_original_metadata_actor_storage_and_audit(self):
        for slug in SLUGS:
            data = media_data()
            data.update({"imagen": [image_upload("same.jpg", "JPEG"), image_upload("same.jpg", "JPEG")],
                         "video": [video_upload("same.mp4"), video_upload("same.mp4")]})
            response = self.client.post(self.url(slug), data)
            self.assertEqual(response.status_code, 302, getattr(response, "context", None))
            records = list(PacienteFotoEvolucion.objects.filter(empresa=self.companies[slug], paciente=self.patients[slug]))
            self.assertEqual(len(records), 4)
            self.assertEqual(sum(bool(record.imagen) for record in records), 2)
            self.assertEqual(sum(bool(record.video) for record in records), 2)
            self.assertEqual(len({(record.imagen or record.video).name for record in records}), 4)
            for record in records:
                self.assertTrue(bool(record.imagen) ^ bool(record.video))
                self.assertEqual(record.titulo, data["titulo"])
                self.assertEqual(record.descripcion, data["descripcion"])
                self.assertEqual(record.tipo, data["tipo"])
                self.assertEqual(timezone.localtime(record.fecha).strftime("%Y-%m-%dT%H:%M"), data["fecha"])
                self.assertEqual(record.creado_por_id, self.user.pk)
                stored = record.imagen or record.video
                self.assertTrue(stored.storage.exists(stored.name))
                self.assertTrue(RegistroAuditoria.objects.filter(modelo="pacientefotoevolucion",
                    objeto_id=str(record.pk), usuario=self.user, accion="crear").exists())

    def test_later_invalid_file_or_shared_metadata_saves_no_rows_files_or_audits(self):
        for case in ("bad-image", "bad-video", "missing-type"):
            before = (PacienteFotoEvolucion.objects.count(), RegistroAuditoria.objects.count())
            data = media_data()
            data["imagen"] = [image_upload()]
            if case == "bad-image":
                data["imagen"].append(SimpleUploadedFile("bad.png", b"NOT AN IMAGE", content_type="image/png"))
            elif case == "bad-video":
                data["video"] = [video_upload(mime="application/octet-stream")]
            else:
                data.pop("tipo")
                data["video"] = [video_upload()]
            response = self.client.post(self.url(), data)
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.context["form"].errors)
            self.assertEqual(response.context["form"].data["titulo"], data["titulo"])
            self.assertEqual((PacienteFotoEvolucion.objects.count(), RegistroAuditoria.objects.count()), before)
            self.assertFalse(any(path.is_file() for path in Path(self.media.name).rglob("*")))

    def test_real_pc_route_remains_single_and_rejects_a_mixed_record(self):
        data = media_data()
        data.update({"imagen": image_upload(), "video": video_upload()})
        before = (PacienteFotoEvolucion.objects.count(), RegistroAuditoria.objects.count())
        response = self.client.post(self.url(app=False), data)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context["form"].fields["imagen"].widget.allow_multiple_selected)
        self.assertIn("solo una foto o solo un video", str(response.context["form"].non_field_errors()))
        self.assertEqual((PacienteFotoEvolucion.objects.count(), RegistroAuditoria.objects.count()), before)

    def test_disability_still_creates_one_structured_certificate_without_an_attachment(self):
        data = {"titulo": "Incapacidad sintetica", "fecha_documento": "2027-01-04",
                "fecha_inicio": "2027-01-04", "fecha_fin": "2027-01-05", "descripcion": "QA"}
        url = reverse("clinica_subir_documento_categoria_paciente",
            args=[self.company.slug, self.patients[self.company.slug].pk, "incapacidad"]) + "?app=1"
        response = self.client.post(url, data)
        self.assertEqual(response.status_code, 302)
        record = DocumentoClinicoPaciente.objects.get(empresa=self.company, categoria="incapacidad")
        self.assertEqual(record.dias, 2)
        self.assertEqual(record.creado_por_id, self.user.pk)
        self.assertFalse(record.archivo)

    def test_media_batch_uses_the_existing_upload_permission(self):
        role = self.user.rol_sistema
        role.puede_subir_anexos_clinicos = False
        role.save()
        before = (PacienteFotoEvolucion.objects.count(), RegistroAuditoria.objects.count())
        data = media_data()
        data.update({"imagen": [image_upload()], "video": [video_upload()]})
        response = self.client.post(self.url(), data)
        # Existing middleware may redirect a denied clinical role before the
        # view; the canonical view must independently deny it as well.
        self.assertIn(response.status_code, (302, 403))
        request = RequestFactory().get(self.url())
        request.user = Usuario.objects.get(pk=self.user.pk)
        with self.assertRaises(PermissionDenied):
            views.registrar_foto_evolucion(request, self.company.slug, self.patients[self.company.slug].pk)
        self.assertEqual((PacienteFotoEvolucion.objects.count(), RegistroAuditoria.objects.count()), before)

    def test_media_batch_cannot_attach_to_a_patient_from_a_different_company(self):
        before = (PacienteFotoEvolucion.objects.count(), RegistroAuditoria.objects.count())
        url = reverse("clinica_registrar_foto_evolucion", args=[SLUGS[0], self.patients[SLUGS[1]].pk]) + "?app=1"
        data = media_data()
        data.update({"imagen": [image_upload()], "video": [video_upload()]})
        response = self.client.post(url, data)
        self.assertEqual(response.status_code, 404)
        self.assertEqual((PacienteFotoEvolucion.objects.count(), RegistroAuditoria.objects.count()), before)

    def test_database_and_audits_roll_back_if_the_later_original_save_fails(self):
        post = QueryDict(mutable=True)
        post.update(media_data())
        request = SimpleNamespace(method="POST", POST=post, GET=QueryDict("app=1"),
            FILES=MultiValueDict({"imagen": [image_upload()], "video": [video_upload()]}))
        with patch("clinica.mobile_annex_uploads.es_anexos_app", return_value=True):
            form, batch = preparar_lote(request, self.company, PacienteFotoEvolucionForm, empresa=self.company)
        self.assertTrue(form.is_valid(), form.errors)
        before = (PacienteFotoEvolucion.objects.count(), RegistroAuditoria.objects.count())
        calls = []

        def save_original(candidate):
            record = candidate.save(commit=False)
            record.empresa = self.company
            record.paciente = self.patients[self.company.slug]
            record.creado_por = self.user
            record.save()
            calls.append(record.pk)
            if len(calls) == 2:
                raise RuntimeError("Synthetic later-save failure")
            return record

        with self.assertRaisesMessage(RuntimeError, "Synthetic later-save failure"):
            guardar_lote(batch, save_original)
        self.assertEqual(len(calls), 2)
        self.assertEqual((PacienteFotoEvolucion.objects.count(), RegistroAuditoria.objects.count()), before)
        # File storage is deliberately not claimed to roll back with the DB.
        # The owned TemporaryDirectory removes any test-only orphan files.
