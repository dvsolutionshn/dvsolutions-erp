"""Read-only APP labels: keep the saved professional name and original scope."""
from types import SimpleNamespace
from unittest import skipUnless
from unittest.mock import patch

from django import forms
from django.apps import apps
from django.core.exceptions import ValidationError
from django.db import connection
from django.test import SimpleTestCase, TestCase
from django.test.utils import CaptureQueriesContext

from clinica.models import ProfesionalSalud
from core.models import Empresa
from .forms import CitaClienteForm
from .mobile_professional_names import respetar_nombre_profesional_app


SLUGS = ("hospital_mia", "medical_spa", "luque_aestetic", "serviciosmedicos")


class ForbiddenQueryset:
    """Label adaptation must not inspect or replace any queryset/ID selection."""
    def __iter__(self):
        raise AssertionError("The label hook must not evaluate the professional queryset")

    def __getattr__(self, name):
        raise AssertionError("The label hook must not access queryset operations: " + name)


class ProfessionalNamesPresentationTests(SimpleTestCase):
    def fixture(self, *, slug="hospital_mia", previous=None, field=True, source_slug=None, company_id=11):
        company = SimpleNamespace(pk=company_id, slug=slug)
        source = SimpleNamespace(pk=company_id, slug=source_slug or slug)
        queryset = ForbiddenQueryset()
        original_label = previous or (lambda obj: "Dr. Luis Gonzales")
        professional_field = SimpleNamespace(
            queryset=queryset, label_from_instance=original_label,
            required=True, disabled=False, label="Doctor / profesional",
        )
        form = SimpleNamespace(empresa=source, fields={"profesional_salud": professional_field} if field else {})
        return company, form, professional_field, original_label, queryset

    def professional(self, name, *, company_id=11, pk=31):
        return SimpleNamespace(nombre=name, empresa_id=company_id, pk=pk)

    def test_four_companies_display_the_exact_saved_z_name(self):
        for slug in SLUGS:
            company, form, field, _old, queryset = self.fixture(slug=slug)
            saved = "Dr. Luis Gonzalez"
            professional = self.professional(saved)
            self.assertTrue(respetar_nombre_profesional_app(form, company))
            self.assertEqual(field.label_from_instance(professional), saved)
            self.assertIs(field.queryset, queryset)

    def test_s_spelling_is_not_renamed_to_z(self):
        company, form, field, _old, _qs = self.fixture()
        self.assertTrue(respetar_nombre_profesional_app(form, company))
        self.assertEqual(field.label_from_instance(self.professional("Dr. Luis Gonzales")), "Dr. Luis Gonzales")

    def test_accents_titles_and_spaces_are_preserved_literally(self):
        for saved in ("  Dr. Luís González  ", "Doctor Luis Gonzalez", "LUIS GONZÁLEZ", "Luis Gonzáles"):
            company, form, field, _old, _qs = self.fixture()
            self.assertTrue(respetar_nombre_profesional_app(form, company))
            self.assertEqual(field.label_from_instance(self.professional(saved)), saved)

    def test_legacy_previous_label_can_already_use_z(self):
        company, form, field, _old, _qs = self.fixture(previous=lambda obj: "Dr. Luis Gonzalez")
        self.assertTrue(respetar_nombre_profesional_app(form, company))
        self.assertEqual(field.label_from_instance(self.professional("Luis Gonzales")), "Luis Gonzales")

    def test_candy_and_consolidated_nursing_labels_stay_exactly_as_before(self):
        def original(obj):
            return {1: "Dra. Candy Luque", 2: "Equipo de enfermería", 3: "Unidad de enfermería (turno)"}[obj.pk]
        company, form, field, _old, _qs = self.fixture(previous=original)
        self.assertTrue(respetar_nombre_profesional_app(form, company))
        for name, identifier, expected in (
            ("Doctora Candy Luque", 1, "Dra. Candy Luque"),
            ("Enfermera", 2, "Equipo de enfermería"),
            ("Licenciada en enfermeria", 3, "Unidad de enfermería (turno)"),
        ):
            self.assertEqual(field.label_from_instance(self.professional(name, pk=identifier)), expected)

    def test_custom_non_alias_label_is_not_replaced_for_luis(self):
        company, form, field, _old, _qs = self.fixture(previous=lambda obj: "Médico especialista · turno A")
        self.assertTrue(respetar_nombre_profesional_app(form, company))
        self.assertEqual(field.label_from_instance(self.professional("Dr. Luis Gonzalez")), "Médico especialista · turno A")

    def test_other_saved_name_does_not_inherit_the_luis_alias(self):
        company, form, field, _old, _qs = self.fixture()
        self.assertTrue(respetar_nombre_profesional_app(form, company))
        for saved in ("Luis Gonzalez Pérez", "Juan Luis Gonzalez", "Luis González García", "", "Otro profesional"):
            self.assertEqual(field.label_from_instance(self.professional(saved)), "Dr. Luis Gonzales")

    def test_foreign_professional_falls_through_to_original_label_without_fk_access(self):
        company, form, field, _old, _qs = self.fixture()
        self.assertTrue(respetar_nombre_profesional_app(form, company))
        self.assertEqual(field.label_from_instance(self.professional("Dr. Luis Gonzalez", company_id=999)), "Dr. Luis Gonzales")

    def test_companies_outside_four_do_not_attach_the_wrapper(self):
        company, form, field, original, queryset = self.fixture(slug="outside_clinic")
        self.assertFalse(respetar_nombre_profesional_app(form, company))
        self.assertIs(field.label_from_instance, original)
        self.assertIs(field.queryset, queryset)

    def test_known_agenda_company_is_authoritative_within_four_clinics(self):
        company, form, field, original, _qs = self.fixture()
        form.empresa = SimpleNamespace(pk=222, slug="medical_spa")
        self.assertTrue(respetar_nombre_profesional_app(form, company))
        self.assertEqual(field.label_from_instance(self.professional("Dr. Luis Gonzalez", company_id=222)), "Dr. Luis Gonzalez")
        self.assertEqual(field.label_from_instance(self.professional("Dr. Luis Gonzalez", company_id=company.pk)), original(None))

    def test_unknown_or_outside_agenda_company_does_not_attach(self):
        company, form, field, original, _qs = self.fixture()
        form.empresa = SimpleNamespace(pk=None, slug="hospital_mia")
        self.assertFalse(respetar_nombre_profesional_app(form, company))
        form.empresa = SimpleNamespace(pk=999, slug="outside_clinic")
        self.assertFalse(respetar_nombre_profesional_app(form, company))
        self.assertIs(field.label_from_instance, original)

    def test_optional_form_company_uses_explicit_authorized_agenda_argument(self):
        company, form, field, _old, _qs = self.fixture()
        del form.empresa
        self.assertTrue(respetar_nombre_profesional_app(form, company))
        self.assertEqual(field.label_from_instance(self.professional("Dr. Luis Gonzalez")), "Dr. Luis Gonzalez")

    def test_missing_professional_field_is_a_noop(self):
        company, form, _field, _old, _qs = self.fixture(field=False)
        self.assertFalse(respetar_nombre_profesional_app(form, company))
        self.assertEqual(form.fields, {})

    def test_field_permissions_and_metadata_are_never_changed(self):
        company, form, field, _old, queryset = self.fixture()
        field.required = False
        field.disabled = True
        field.label = "Sólo consulta"
        self.assertTrue(respetar_nombre_profesional_app(form, company))
        self.assertIs(field.queryset, queryset)
        self.assertFalse(field.required)
        self.assertTrue(field.disabled)
        self.assertEqual(field.label, "Sólo consulta")

    def test_repeated_hook_is_idempotent_without_wrapper_stacking(self):
        company, form, field, _old, _qs = self.fixture()
        self.assertTrue(respetar_nombre_profesional_app(form, company))
        wrapped = field.label_from_instance
        for _ in range(3):
            respetar_nombre_profesional_app(form, company)
            self.assertIs(field.label_from_instance, wrapped)
        self.assertEqual(field.label_from_instance(self.professional("Dr. Luis Gonzalez")), "Dr. Luis Gonzalez")

    def test_hook_is_per_form_not_a_global_field_class_change(self):
        company, app_form, app_field, _old, _qs = self.fixture()
        _company, web_form, web_field, web_original, _qs2 = self.fixture()
        respetar_nombre_profesional_app(app_form, company)
        self.assertIs(web_field.label_from_instance, web_original)
        self.assertEqual(web_form.fields["profesional_salud"].label_from_instance(self.professional("Dr. Luis Gonzalez")), "Dr. Luis Gonzales")
        self.assertNotEqual(app_field.label_from_instance, web_field.label_from_instance)

    def test_original_label_errors_are_not_hidden_or_retried(self):
        def fail(obj):
            raise ValueError("synthetic original label failure")
        company, form, field, _old, _qs = self.fixture(previous=fail)
        respetar_nombre_profesional_app(form, company)
        with self.assertRaisesRegex(ValueError, "synthetic original label failure"):
            field.label_from_instance(self.professional("Dr. Luis Gonzalez"))

    def test_wrapped_labels_still_use_django_html_escaping(self):
        company, form, field, _old, _qs = self.fixture(previous=lambda obj: obj.nombre)
        respetar_nombre_profesional_app(form, company)
        obj = self.professional('<img src=x onerror="bad()">')
        label = field.label_from_instance(obj)
        html = forms.Select(choices=[("31", label)]).render("profesional_salud", "31")
        self.assertNotIn("<img", html)
        self.assertIn("&lt;img", html)


@skipUnless(callable(getattr(CitaClienteForm, "limitar_profesionales_hospital_mia", None)),
            "Requires the exact private active form with its original hospital alias limiter")
class ProfessionalNamesActualFormTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.companies, cls.professionals, cls.candy, cls.nurses = {}, {}, {}, {}
        for index, slug in enumerate(SLUGS, 1):
            company = Empresa.objects.create(nombre=f"Professional-name QA {slug}", slug=slug,
                                             rtn=f"PROF-NAME-{index}", tipo_solucion="clinica", estado_licencia="activa")
            cls.companies[slug] = company
            cls.professionals[slug] = ProfesionalSalud.objects.create(empresa=company, nombre="Dr. Luis Gonzalez")
            cls.candy[slug] = ProfesionalSalud.objects.create(empresa=company, nombre="Doctora Candy Luque")
            cls.nurses[slug] = ProfesionalSalud.objects.create(empresa=company, nombre="Enfermera")
            # The original constructor may initialize base staff/services. Do
            # that once in this synthetic fixture before read-only assertions.
            CitaClienteForm(empresa=company)
        cls.foreign = Empresa.objects.create(nombre="Outside professional QA", slug="outside_professional_qa",
                                            rtn="PROF-NAME-EXT", tipo_solucion="clinica", estado_licencia="activa")
        cls.foreign_professional = ProfesionalSalud.objects.create(empresa=cls.foreign, nombre="Dr. Luis Gonzalez")

    def snapshot(self):
        return {model._meta.label_lower: list(model._base_manager.order_by("pk").values())
                for model in sorted(apps.get_models(include_auto_created=True), key=lambda item: item._meta.label_lower)}

    def form(self, company, *, prefix=None):
        form = CitaClienteForm(empresa=company, prefix=prefix)
        if company.slug == "hospital_mia":
            form.limitar_profesionales_hospital_mia()
        return form

    def test_reproduces_private_hospital_s_alias_and_corrects_only_app_label(self):
        company = self.companies["hospital_mia"]
        form = self.form(company)
        field = form.fields["profesional_salud"]
        doctor = self.professionals[company.slug]
        self.assertEqual(field.label_from_instance(doctor), "Dr. Luis Gonzales")
        original_queryset = field.queryset
        ids_before = list(original_queryset.values_list("pk", flat=True))
        before = self.snapshot()
        with self.assertNumQueries(0):
            self.assertTrue(respetar_nombre_profesional_app(form, company))
            self.assertEqual(field.label_from_instance(doctor), "Dr. Luis Gonzalez")
        self.assertIs(field.queryset, original_queryset)
        self.assertEqual(list(field.queryset.values_list("pk", flat=True)), ids_before)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.form(company).fields["profesional_salud"].label_from_instance(doctor), "Dr. Luis Gonzales")

    def test_all_four_real_fields_preserve_id_validation_and_company_scope(self):
        for slug, company in self.companies.items():
            with self.subTest(company=slug):
                form = self.form(company)
                field = form.fields["profesional_salud"]
                queryset = field.queryset
                before = self.snapshot()
                with self.assertNumQueries(0):
                    respetar_nombre_profesional_app(form, company)
                with CaptureQueriesContext(connection) as captured:
                    self.assertEqual(field.clean(str(self.professionals[slug].pk)).pk, self.professionals[slug].pk)
                    with self.assertRaises(ValidationError):
                        field.clean(str(self.foreign_professional.pk))
                self.assertIs(field.queryset, queryset)
                self.assertEqual(self.snapshot(), before)
                self.assertFalse(any(query["sql"].lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE")) for query in captured))

    def test_original_candy_and_nursing_group_labels_are_unchanged(self):
        company = self.companies["hospital_mia"]
        form = self.form(company)
        field = form.fields["profesional_salud"]
        before_labels = [field.label_from_instance(obj) for obj in (self.candy[company.slug], self.nurses[company.slug])]
        self.assertEqual(before_labels, ["Dra. Candy Luque", "Equipo de enfermería"])
        respetar_nombre_profesional_app(form, company)
        self.assertEqual([field.label_from_instance(obj) for obj in (self.candy[company.slug], self.nurses[company.slug])], before_labels)

    def test_prefixed_render_uses_same_id_and_escaped_label_without_db_mutations(self):
        company = self.companies["hospital_mia"]
        form = self.form(company, prefix="reagendar")
        before = self.snapshot()
        respetar_nombre_profesional_app(form, company)
        html = str(form["profesional_salud"])
        self.assertIn('name="reagendar-profesional_salud"', html)
        self.assertIn(f'value="{self.professionals[company.slug].pk}"', html)
        self.assertIn("Dr. Luis Gonzalez", html)
        self.assertEqual(self.snapshot(), before)
