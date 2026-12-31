"""Synthetic metadata-only checks for the APP 500 MiB surgery attachment cap.

Files contain one byte; their declared size exercises form policy without
allocating or sending large payloads. These are not reverse-proxy load tests.
"""
from types import SimpleNamespace
from unittest.mock import patch

from django.apps import apps
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import SimpleTestCase, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils.datastructures import MultiValueDict

from clinica.models import Paciente, ProfesionalSalud, ServicioClinico
from core.models import Empresa
from .forms import CitaClienteForm, MultipleFileField
from .mobile_surgery_uploads import MAX_FILES_BYTES, configurar_subida_cirugia_app


MIB = 1024 * 1024
SLUGS = ("hospital_mia", "medical_spa", "luque_aestetic", "serviciosmedicos")


class MetadataOnlyUploadedFile(SimpleUploadedFile):
    def read(self, *args, **kwargs):
        raise AssertionError("Metadata validation must not read the file")


def synthetic_file(name="synthetic.mov", *, size=1, mime="video/quicktime"):
    file = MetadataOnlyUploadedFile(name, b"x", content_type=mime)
    file.size = size
    return file


class SurgeryUploadPresentationTests(SimpleTestCase):
    def fixture(self, files=(), *, slug="hospital_mia", source_slug=None, source_id=11,
                raw_files=None, field_present=True, prefix=None):
        company = SimpleNamespace(pk=11, slug=slug)
        field = MultipleFileField(required=False, label="Fotos y videos", help_text="Ayuda original")
        original = field.clean
        name = (prefix + "-" if prefix else "") + "fotos_cirugia"
        form = SimpleNamespace(
            empresa=SimpleNamespace(pk=source_id, slug=source_slug or slug),
            fields={"fotos_cirugia": field} if field_present else {},
            files=raw_files if raw_files is not None else MultiValueDict({name: list(files)}),
            add_prefix=lambda value: (prefix + "-" if prefix else "") + value,
        )
        return company, form, field, original

    def test_limit_is_500_mebibytes_not_500_decimal_megabytes(self):
        self.assertEqual(MAX_FILES_BYTES, 500 * MIB)
        self.assertEqual(MAX_FILES_BYTES, 524288000)

    def test_single_file_below_exact_and_one_byte_above_total_boundary(self):
        for size, valid in ((499 * MIB, True), (MAX_FILES_BYTES - 1, True),
                            (MAX_FILES_BYTES, True), (MAX_FILES_BYTES + 1, False)):
            with self.subTest(size=size):
                file = synthetic_file(size=size)
                company, form, field, _original = self.fixture([file])
                self.assertTrue(configurar_subida_cirugia_app(form, company))
                if valid:
                    self.assertEqual(field.clean([file]), [file])
                else:
                    with self.assertRaises(ValidationError):
                        field.clean([file])

    def test_multiple_photos_and_mov_video_at_exact_total_remain_multiple(self):
        files = [synthetic_file("photo-one.jpg", size=160 * MIB, mime="image/jpeg"),
                 synthetic_file("photo-two.heic", size=160 * MIB, mime="image/heic"),
                 synthetic_file("clip.mov", size=180 * MIB, mime="video/quicktime")]
        for slug in SLUGS:
            company, form, field, _original = self.fixture(files, slug=slug)
            self.assertTrue(configurar_subida_cirugia_app(form, company))
            self.assertEqual(field.clean(files), files)
            self.assertEqual(form.surgery_upload_max_bytes, MAX_FILES_BYTES)
            self.assertEqual(str(field.widget.attrs["data-surgery-upload-max-bytes"]), str(MAX_FILES_BYTES))
            self.assertTrue(field.widget.allow_multiple_selected)

    def test_aggregate_not_individual_sizes_rejects_multiple_files_one_byte_over(self):
        files = [synthetic_file("photo.jpg", size=250 * MIB, mime="image/jpeg"),
                 synthetic_file("video.mp4", size=250 * MIB + 1, mime="video/mp4")]
        company, form, field, _original = self.fixture(files)
        configurar_subida_cirugia_app(form, company)
        with self.assertRaises(ValidationError):
            field.clean(files)
        self.assertEqual([file.size for file in files], [250 * MIB, 250 * MIB + 1])

    def test_no_new_arbitrary_ten_file_or_ten_megabyte_per_file_limit(self):
        files = [synthetic_file(f"photo-{number}.jpg", size=10 * MIB, mime="image/jpeg") for number in range(20)]
        company, form, field, _original = self.fixture(files)
        configurar_subida_cirugia_app(form, company)
        self.assertEqual(field.clean(files), files)

    @override_settings(DATA_UPLOAD_MAX_NUMBER_FILES=100)
    def test_existing_framework_count_limit_accepts_100_and_rejects_101_occurrences(self):
        files = [synthetic_file(f"photo-{number}.jpg", mime="image/jpeg") for number in range(100)]
        company, form, field, _original = self.fixture(files)
        configurar_subida_cirugia_app(form, company)
        self.assertEqual(form.surgery_upload_max_files, 100)
        self.assertEqual(str(field.widget.attrs["data-surgery-upload-max-files"]), "100")
        self.assertEqual(field.clean(files), files)
        form.files.appendlist("other_upload", synthetic_file("extra.mov"))
        with self.assertRaises(ValidationError):
            field.clean(files)
        self.assertEqual(len(form.files.getlist("fotos_cirugia")), 100)

    @override_settings(DATA_UPLOAD_MAX_NUMBER_FILES=None)
    def test_disabled_framework_count_limit_is_not_replaced_with_an_invented_cap(self):
        files = [synthetic_file(f"photo-{number}.jpg", mime="image/jpeg") for number in range(101)]
        company, form, field, _original = self.fixture(files)
        configurar_subida_cirugia_app(form, company)
        self.assertIsNone(form.surgery_upload_max_files)
        self.assertNotIn("data-surgery-upload-max-files", field.widget.attrs)
        self.assertEqual(field.clean(files), files)

    @override_settings(DATA_UPLOAD_MAX_NUMBER_FILES=0)
    def test_zero_framework_count_limit_is_preserved_not_treated_as_missing(self):
        company, form, field, _original = self.fixture()
        configurar_subida_cirugia_app(form, company)
        self.assertEqual(form.surgery_upload_max_files, 0)
        self.assertEqual(str(field.widget.attrs["data-surgery-upload-max-files"]), "0")
        self.assertEqual(field.clean([]), [])
        file = synthetic_file()
        form.files.appendlist("fotos_cirugia", file)
        with self.assertRaises(ValidationError):
            field.clean([file])

    def test_all_received_file_fields_count_towards_the_same_total(self):
        own = synthetic_file(size=MAX_FILES_BYTES)
        extra = synthetic_file("other.jpg", mime="image/jpeg")
        raw = MultiValueDict({"fotos_cirugia": [own], "another_file_field": [extra]})
        company, form, field, _original = self.fixture([own], raw_files=raw)
        configurar_subida_cirugia_app(form, company)
        with self.assertRaises(ValidationError):
            field.clean([own])

    def test_unknown_file_type_cannot_be_silently_ignored(self):
        for files in ([synthetic_file("notes.exe", mime="application/octet-stream")],
                      [synthetic_file("photo.jpg", mime="image/jpeg"), synthetic_file("notes.txt", mime="text/plain")]):
            company, form, field, _original = self.fixture(files)
            configurar_subida_cirugia_app(form, company)
            with self.assertRaises(ValidationError):
                field.clean(files)

    def test_unknown_type_in_another_received_file_field_is_also_rejected(self):
        own = synthetic_file("clip.mov")
        raw = MultiValueDict({"fotos_cirugia": [own], "other_file": [synthetic_file("other.txt", mime="text/plain")]})
        company, form, field, _original = self.fixture([own], raw_files=raw)
        configurar_subida_cirugia_app(form, company)
        with self.assertRaises(ValidationError):
            field.clean([own])

    def test_existing_media_name_or_mime_compatibility_is_retained(self):
        for name, mime in (("clip.MOV", ""), ("clip.mp4", "application/octet-stream"),
                           ("image.HEIC", "application/octet-stream"), ("image.unusual", "image/heif"),
                           ("video.unusual", "video/webm")):
            with self.subTest(name=name, mime=mime):
                file = synthetic_file(name, mime=mime)
                company, form, field, _original = self.fixture([file])
                configurar_subida_cirugia_app(form, company)
                self.assertEqual(field.clean([file]), [file])

    def test_original_required_and_empty_file_errors_are_preserved(self):
        company, form, field, original = self.fixture()
        field.required = True
        previous_empty = original(None)
        empty = synthetic_file(size=0)
        with self.assertRaises(ValidationError) as previous:
            original([empty])
        configurar_subida_cirugia_app(form, company)
        self.assertEqual(field.clean(None), previous_empty)
        with self.assertRaises(ValidationError) as current:
            field.clean([empty])
        self.assertEqual(current.exception.error_list[0].code, previous.exception.error_list[0].code)

    def test_original_clean_is_called_once_and_its_validation_errors_propagate(self):
        file = synthetic_file()
        company, form, field, original = self.fixture([file])
        with patch.object(field, "clean", wraps=original) as canonical:
            configurar_subida_cirugia_app(form, company)
            self.assertEqual(field.clean([file]), [file])
            canonical.assert_called_once()

    def test_original_field_metadata_and_multiple_widget_are_not_replaced(self):
        company, form, field, _original = self.fixture()
        original_widget = field.widget
        field.disabled = True
        configurar_subida_cirugia_app(form, company)
        self.assertIs(form.fields["fotos_cirugia"], field)
        self.assertIs(field.widget, original_widget)
        self.assertEqual(field.label, "Fotos y videos")
        self.assertFalse(field.required)
        self.assertTrue(field.disabled)
        self.assertTrue(field.widget.allow_multiple_selected)

    def test_outside_four_clinics_or_unknown_agenda_company_is_a_noop(self):
        for options in ({"slug": "outside_clinic"}, {"source_slug": "outside_clinic"}, {"source_id": None}):
            company, form, field, original = self.fixture(**options)
            self.assertFalse(configurar_subida_cirugia_app(form, company))
            self.assertEqual(field.clean, original)

    def test_missing_permission_field_is_not_reintroduced(self):
        company, form, _field, _original = self.fixture(field_present=False)
        self.assertFalse(configurar_subida_cirugia_app(form, company))
        self.assertEqual(form.fields, {})

    def test_hook_is_per_form_and_repeated_application_does_not_stack(self):
        company, app_form, app_field, _original = self.fixture()
        _company, web_form, web_field, web_original = self.fixture()
        configurar_subida_cirugia_app(app_form, company)
        wrapped = app_field.clean
        configurar_subida_cirugia_app(app_form, company)
        self.assertIs(app_field.clean, wrapped)
        self.assertEqual(web_field.clean, web_original)
        self.assertNotIn("data-surgery-upload-max-bytes", web_field.widget.attrs)
        self.assertIsNot(app_form.fields, web_form.fields)

    def test_prefixed_files_and_authorized_mirror_company_are_supported(self):
        file = synthetic_file(size=MAX_FILES_BYTES)
        company, form, field, _original = self.fixture([file], slug="medical_spa", source_slug="hospital_mia", source_id=44, prefix="edit")
        self.assertTrue(configurar_subida_cirugia_app(form, company))
        self.assertEqual(field.clean([file]), [file])

    def test_original_attachment_save_loop_receives_each_photo_and_mov_without_transport(self):
        from . import views

        company = SimpleNamespace(pk=11, slug="hospital_mia")
        cita = SimpleNamespace(empresa=company, paciente_id=None)
        actor = SimpleNamespace(pk=22)
        files = [synthetic_file("photo-one.jpg", mime="image/jpeg"),
                 synthetic_file("photo-two.heic", mime=""),
                 synthetic_file("video.mov", mime="")]
        with patch.object(views.CitaCirugiaFoto.objects, "create") as create, patch.object(
            views.PacienteFotoEvolucion.objects, "create",
        ) as evolution, patch.object(views, "_programar_whatsapp_cita") as send:
            views._guardar_fotos_cirugia_cita(cita, files, actor)
        self.assertEqual(create.call_count, 3)
        for index, call in enumerate(create.call_args_list):
            self.assertIs(call.kwargs["imagen"], files[index])
            self.assertIs(call.kwargs["cita"], cita)
            self.assertIs(call.kwargs["empresa"], company)
            self.assertIs(call.kwargs["creado_por"], actor)
        evolution.assert_not_called()
        send.assert_not_called()


class SurgeryUploadActualFormTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.companies, cls.patients, cls.professionals, cls.services = {}, {}, {}, {}
        for index, slug in enumerate(SLUGS, 1):
            company = Empresa.objects.create(nombre=f"Surgery upload QA {slug}", slug=slug,
                                             rtn=f"SURGERY-UPLOAD-{index}", tipo_solucion="clinica", estado_licencia="activa")
            cls.companies[slug] = company
            cls.patients[slug] = Paciente.objects.create(empresa=company, nombre="Paciente sintético de carga",
                                                       expediente_codigo=f"SYNTH-UPLOAD-{index}")
            cls.professionals[slug] = ProfesionalSalud.objects.create(empresa=company, nombre="Profesional sintético QA")
            cls.services[slug] = ServicioClinico.objects.create(empresa=company, nombre="Cirugía sintética QA", categoria="cirugia")
            CitaClienteForm(empresa=company)  # Original initializer only in fixture setup.

    def snapshot(self):
        return {model._meta.label_lower: list(model._base_manager.order_by("pk").values())
                for model in sorted(apps.get_models(include_auto_created=True), key=lambda item: item._meta.label_lower)}

    def form(self, files, *, slug="hospital_mia", prefix=None):
        company = self.companies[slug]
        data = {
            "paciente": str(self.patients[slug].pk), "servicio_clinico": str(self.services[slug].pk),
            "profesional_salud": str(self.professionals[slug].pk), "fecha_cita": "2027-03-10",
            "hora_cita": "09:00", "periodo_cita": "AM", "cirugia_hora_fin": "10:00",
            "cirugia_periodo_fin": "AM", "cirugia_detalle": "Borrador sintético que se conserva",
            "estado": "pendiente",
        }
        if prefix:
            data = {prefix + "-" + key: value for key, value in data.items()}
        name = (prefix + "-" if prefix else "") + "fotos_cirugia"
        return CitaClienteForm(data, MultiValueDict({name: list(files)}), empresa=company, prefix=prefix)

    def test_valid_real_form_accepts_multiple_media_at_500_mib_without_reading_or_saving(self):
        files = [synthetic_file("photo.jpg", size=200 * MIB, mime="image/jpeg"),
                 synthetic_file("clip.mov", size=300 * MIB, mime="video/quicktime")]
        form = self.form(files)
        before = self.snapshot()
        with self.assertNumQueries(0):
            self.assertTrue(configurar_subida_cirugia_app(form, self.companies["hospital_mia"]))
        with CaptureQueriesContext(connection) as captured:
            self.assertTrue(form.is_valid(), form.errors.as_text())
        self.assertEqual(form.cleaned_data["fotos_cirugia"], files)
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(any(row["sql"].lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE")) for row in captured))

    def test_real_form_one_byte_over_total_returns_field_error_and_preserves_other_values(self):
        form = self.form([synthetic_file(size=MAX_FILES_BYTES + 1)])
        before = self.snapshot()
        configurar_subida_cirugia_app(form, self.companies["hospital_mia"])
        self.assertFalse(form.is_valid())
        self.assertIn("fotos_cirugia", form.errors)
        self.assertEqual(form["cirugia_detalle"].value(), "Borrador sintético que se conserva")
        self.assertEqual(form["fecha_cita"].value(), "2027-03-10")
        self.assertEqual(self.snapshot(), before)

    def test_same_shared_web_form_does_not_receive_app_policy(self):
        web = self.form([synthetic_file(size=MAX_FILES_BYTES + 1)])
        app = self.form([synthetic_file(size=MAX_FILES_BYTES + 1)])
        configurar_subida_cirugia_app(app, self.companies["hospital_mia"])
        self.assertTrue(web.is_valid(), web.errors.as_text())
        self.assertFalse(app.is_valid())
        self.assertNotIn("data-surgery-upload-max-bytes", web.fields["fotos_cirugia"].widget.attrs)

    def test_all_four_active_mirrors_keep_authorized_source_fields_and_direct_absent_fields(self):
        source = self.companies["hospital_mia"]
        for slug, active in self.companies.items():
            form = self.form([synthetic_file(size=MAX_FILES_BYTES)], prefix="edit")
            original = form.fields["fotos_cirugia"]
            self.assertTrue(configurar_subida_cirugia_app(form, active))
            self.assertEqual(form.empresa.pk, source.pk)
            self.assertIs(form.fields["fotos_cirugia"], original)
            self.assertTrue(form.is_valid(), (slug, form.errors.as_text()))
        for slug in ("medical_spa", "luque_aestetic"):
            form = CitaClienteForm(empresa=self.companies[slug])
            self.assertNotIn("fotos_cirugia", form.fields)
            self.assertFalse(configurar_subida_cirugia_app(form, self.companies[slug]))
            self.assertNotIn("fotos_cirugia", form.fields)
