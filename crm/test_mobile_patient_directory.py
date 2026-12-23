"""Complete mobile directory with the original DTO, mirror and filter rules.

All rows and optional appointments are synthetic in the NoNetworkRunner memory
database. No fiscal save, notification, deployment or real account is used.
"""
import ast
from datetime import timedelta
import subprocess
from unittest.mock import patch
from uuid import UUID

from django.db import connection
from django.db.models.query import QuerySet
from django.test import RequestFactory, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from clinica.models import Paciente, ProfesionalSalud, ServicioClinico
from core.models import Empresa, EmpresaModulo, Modulo, RolSistema, Usuario
from facturacion.models import Cliente
from . import mobile_pwa_panels as panels, views
from .models import CitaCliente


class MobileCompletePatientDirectoryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.companies, cls.people = {}, {}
        for slug in ("hospital_mia", "medical_spa", "luque_aestetic", "serviciosmedicos"):
            company = Empresa.objects.create(nombre=f"Synthetic complete {slug}", slug=slug,
                rtn=f"DIRECTORY-{slug}", tipo_solucion="clinica", estado_licencia="activa")
            cls.companies[slug] = company
            for code in ("clinica_medica", "agenda_citas", "facturacion"):
                module, _ = Modulo.objects.get_or_create(codigo=code, defaults={"nombre": code})
                EmpresaModulo.objects.create(empresa=company, modulo=module, activo=True)
            clients = Cliente.objects.bulk_create([Cliente(empresa=company, nombre=f"Synthetic patient {number:04d}",
                rtn=f"DIR-{number:06d}", perfil_compartido_id=UUID(int=10000 + number)) for number in range(550)])
            cls.people[slug] = Paciente.objects.bulk_create([Paciente(empresa=company, cliente=client,
                nombre=client.nombre, identidad=f"DOC-{number:06d}", expediente_codigo=f"EXP-{number:06d}",
                telefono=f"7700{number:04d}", whatsapp="" if number % 2 else f"8800{number:04d}",
                correo=f"patient-{number}@example.invalid") for number, client in enumerate(clients)])
        cls.company = cls.companies["hospital_mia"]
        cls.admin = Usuario.objects.create_user(username="directory-synthetic-admin", password="synthetic-only",
            empresa=cls.company, es_administrador_empresa=True)
        role = RolSistema.objects.create(nombre="Synthetic directory doctor", codigo="directory-doctor",
            es_rol_clinico=True, usa_permisos_clinicos_granulares=True, usa_permisos_acciones_v3=True,
            puede_ver_calendario=True, puede_ver_pacientes=True, puede_ver_datos_generales_paciente=True)
        cls.doctor = Usuario.objects.create_user(username="directory-synthetic-doctor", password="synthetic-only",
            empresa=cls.company, rol_sistema=role)
        cls.admin.empresas_acceso.add(*cls.companies.values())
        cls.doctor.empresas_acceso.add(*cls.companies.values())
        cls.now = timezone.now()
        professional = ProfesionalSalud.objects.create(empresa=cls.company, nombre="Dr. Luis Gonzales synthetic")
        service = ServicioClinico.objects.create(empresa=cls.company, nombre="Consulta synthetic", duracion_minutos=30)
        # Oldest two patients are outside the original 320-card window.
        appointments = []
        for number, deltas in ((1, (-3, -2, 1)), (2, (-3, -2)), (3, (2,))):
            for delta in deltas:
                appointments.append(CitaCliente(empresa=cls.company, paciente=cls.people["hospital_mia"][number],
                    profesional_salud=professional, servicio_clinico=service, titulo="Synthetic consultation",
                    fecha_hora=cls.now + timedelta(days=delta), estado="confirmada"))
        CitaCliente.objects.bulk_create(appointments)

    def request(self, company=None, actor=None):
        company = company or self.company
        request = RequestFactory().get(reverse("agenda_mobile", args=[company.slug]))
        request.user = actor or self.admin
        return request

    def directory(self, company=None, actor=None, **options):
        company = company or self.company
        with CaptureQueriesContext(connection) as queries:
            data = panels.patient_directory_payload(self.request(company, actor), company, self.company, **options)
        self.assertFalse([query["sql"] for query in queries if query["sql"].lstrip().upper().startswith(
            ("INSERT", "UPDATE", "DELETE", "REPLACE", "CREATE", "ALTER", "DROP"))])
        self.assertLessEqual(len(data["patients"]), options.get("page_size", 40))
        return data

    @staticmethod
    def original_projection():
        # Read the committed pre-change helper into an isolated namespace. It
        # uses the same models/storage/URL rules, without editing live views.
        original = ast.parse(subprocess.check_output(["git", "show", "f68bc49e:crm/views.py"]).decode("utf-8-sig"))
        function = next(node for node in original.body if getattr(node, "name", "") == "_mobile_pwa_patients_payload")
        namespace = dict(vars(views))
        exec(compile(ast.Module(body=[function], type_ignores=[]), "<committed-original-patient-projection>", "exec"), namespace)
        return namespace[function.name]

    def context(self):
        return {"pacientes_app_premium": True, "hospital_mia_app_premium": True,
                "datos_paciente_limitados": False, "solo_tarjetas_pacientes": False}

    def test_original_legacy_320_dto_is_identical_in_all_four_companies(self):
        original = self.original_projection()
        for company in self.companies.values():
            with self.subTest(company=company.slug):
                expected = original(self.request(company), company, self.company, self.context(), self.now)
                actual = views._mobile_pwa_patients_payload(self.request(company), company, self.company, self.context(), self.now)
                self.assertEqual(len(actual), 320)
                self.assertEqual(actual, expected)

    def test_page_dto_preserves_original_fields_and_mirror_links_even_beyond_320(self):
        original = self.original_projection()
        for company in self.companies.values():
            for page in (1, 9, 14):
                with self.subTest(company=company.slug, page=page):
                    actual = self.directory(company, page=page)
                    ids = [row["id"] for row in actual["patients"]]
                    expected = original(self.request(company), company, self.company, self.context(), self.now,
                        Paciente.objects.filter(empresa=company, activo=True, pk__in=ids))
                    self.assertEqual({row["id"]: row for row in actual["patients"]}, {row["id"]: row for row in expected})
                    self.assertEqual(actual["total_all"], 550)
                    for row in actual["patients"]:
                        self.assertIn(f"/{company.slug}/", row["url"])
                        self.assertEqual(Paciente.objects.get(pk=row["agenda_paciente_id"]).empresa_id, self.company.pk)

    def test_visible_field_search_is_accent_insensitive_exact_original_concatenated_substring(self):
        target = self.people["hospital_mia"][0]
        Paciente.objects.filter(pk=target.pk).update(nombre="José María González", identidad="ID-OLD-008",
            expediente_codigo="OLD-EXP-009", telefono="77009988", whatsapp="88007766", correo="older-doctor@example.invalid")
        for query in ("jose maria", "GONZALEZ", "ID-OLD-008", "OLD-EXP-009", "88007766", "older-doctor@example.invalid"):
            with self.subTest(query=query):
                result = self.directory(q=query)
                self.assertEqual([row["id"] for row in result["patients"]], [target.pk])
        self.assertEqual(self.directory(q="77009988")["total"], 0, "Only the displayed selected phone is searchable, as before")
        self.assertEqual(self.directory(q="gonzalez jose")["total"], 0, "Do not substitute the web directory's different all-name-terms semantics")

    def test_upcoming_and_frequent_filters_find_old_mirrored_patients_in_all_four_companies(self):
        for slug, company in self.companies.items():
            with self.subTest(company=slug):
                upcoming = self.directory(company, selected_filter="cita")
                self.assertEqual({row["id"] for row in upcoming["patients"]}, {self.people[slug][1].pk, self.people[slug][3].pk})
                self.assertTrue(all(row["proxima_cita"] for row in upcoming["patients"]))
                frequent = self.directory(company, selected_filter="frecuentes")
                self.assertEqual([row["id"] for row in frequent["patients"]], [self.people[slug][1].pk, self.people[slug][2].pk])
                self.assertEqual([row["frecuencia"] for row in frequent["patients"]], [3, 2])
                matching = self.directory(company, selected_filter="frecuentes", q="0002")
                self.assertEqual([row["id"] for row in matching["patients"]], [self.people[slug][2].pk])

    def test_alert_filter_uses_the_same_existing_card_rule_instead_of_flag_alone(self):
        denied = ("no", "NO APLICA", "ninguna", "ninguno", "n/a", "na", "sin alergias", "no refiere")
        for number, allergy in enumerate(denied):
            Paciente.objects.filter(pk=self.people["hospital_mia"][number].pk).update(es_alergico=True, alergias=allergy)
        for number, allergy in ((20, ""), (21, " Penicilina ")):
            Paciente.objects.filter(pk=self.people["hospital_mia"][number].pk).update(es_alergico=True, alergias=allergy)
        result = self.directory(selected_filter="alertas")
        self.assertEqual({row["id"] for row in result["patients"]}, {self.people["hospital_mia"][20].pk, self.people["hospital_mia"][21].pk})
        self.assertTrue(all(row["alergico"] for row in result["patients"]))

    def test_global_recent_twenty_is_independent_of_search_and_pagination(self):
        first = self.directory()
        second = self.directory(page=2)
        self.assertEqual(first["recent_ids"], second["recent_ids"])
        self.assertEqual(len(first["recent_ids"]), 20)
        recent = self.directory(selected_filter="recientes")
        self.assertEqual([row["id"] for row in recent["patients"]], first["recent_ids"])
        self.assertEqual(self.directory(selected_filter="recientes", q="0000")["total"], 0)

    def test_favorites_and_restrictions_include_old_records_without_exposing_restriction_reason(self):
        target = self.people["hospital_mia"][0]
        Paciente.objects.filter(pk=target.pk).update(no_agendar=True, motivo_no_agendar="SYNTHETIC PRIVATE RESTRICTION")
        favorite = self.directory(actor=self.doctor, selected_filter="favoritos", favorite_ids=[target.pk, self.people["medical_spa"][0].pk])
        self.assertEqual([row["id"] for row in favorite["patients"]], [target.pk])
        restricted = self.directory(actor=self.doctor, selected_filter="restringidos")
        self.assertEqual([row["id"] for row in restricted["patients"]], [target.pk])
        self.assertNotIn("motivo_no_agendar", restricted["patients"][0])
        self.assertNotIn("SYNTHETIC PRIVATE RESTRICTION", str(restricted))

    def test_only_page_sized_rich_patient_models_are_instantiated_not_the_full_source_directory(self):
        original_init = Paciente.__init__
        constructed = []
        def count(instance, *args, **kwargs):
            constructed.append(1)
            return original_init(instance, *args, **kwargs)
        for company in self.companies.values():
            with self.subTest(company=company.slug):
                constructed.clear()
                with patch.object(Paciente, "__init__", count):
                    result = self.directory(company, page=14)
                self.assertEqual(len(result["patients"]), 30)
                self.assertLessEqual(len(constructed), 60, "Source mirror lookup must use scalar indexes, not instantiate all 550 clinical records")

    def test_explicit_page_cannot_bypass_the_original_limited_context_in_the_shared_projection(self):
        context = self.context()
        context["datos_paciente_limitados"] = True
        payload = views._mobile_pwa_patients_payload(self.request(), self.company, self.company,
            context, self.now, pacientes_seleccionados=[self.people["hospital_mia"][0]])
        self.assertEqual(payload, [])

    def test_duplicate_mirror_profile_keeps_card_badges_and_global_filter_membership_consistent(self):
        company = self.companies["medical_spa"]
        existing = self.people["medical_spa"][1]
        duplicate = Paciente.objects.bulk_create([Paciente(empresa=company, cliente_id=existing.cliente_id,
            nombre="Unique duplicate-profile synthetic", identidad="UNIQUE-DUPLICATE-ID", expediente_codigo="DUPLICATE-PROFILE")])[0]
        card = self.directory(company, q="Unique duplicate-profile synthetic")["patients"][0]
        upcoming = self.directory(company, selected_filter="cita")
        frequent = self.directory(company, selected_filter="frecuentes")
        self.assertEqual(bool(card["proxima_cita"]), duplicate.pk in {row["id"] for row in upcoming["patients"]})
        self.assertEqual(card["frecuencia"] >= 2, duplicate.pk in {row["id"] for row in frequent["patients"]})
        self.assertIn(existing.pk, {row["id"] for row in upcoming["patients"]})

    def test_concurrent_create_is_not_added_after_the_authorized_identity_snapshot(self):
        new_patient = Paciente.objects.bulk_create([Paciente(empresa=self.company, nombre="Concurrent synthetic create",
            expediente_codigo="CONCURRENT-CREATE", identidad="CONCURRENT-CREATE")])[0]
        original_values = QuerySet.values
        def earlier_snapshot(queryset, *fields, **expressions):
            if queryset.model is Paciente and fields == ("id", "nombre", "identidad", "cliente__perfil_compartido_id"):
                queryset = queryset.exclude(pk=new_patient.pk)
            return original_values(queryset, *fields, **expressions)
        with patch.object(QuerySet, "values", earlier_snapshot):
            result = self.directory()
        self.assertEqual((result["total"], result["total_all"]), (550, 550))
        self.assertNotIn(new_patient.pk, result["recent_ids"])
        self.assertNotIn(new_patient.pk, {row["id"] for row in result["patients"]})

    def test_concurrent_disappearance_between_selection_and_projection_is_skipped_without_503(self):
        vanished = self.people["hospital_mia"][-1]
        original_related = QuerySet.select_related
        def disappearing_row(queryset, *fields):
            if queryset.model is Paciente and fields == ("cliente", "empresa"):
                queryset = queryset.exclude(pk=vanished.pk)
            return original_related(queryset, *fields)
        with patch.object(QuerySet, "select_related", disappearing_row):
            result = self.directory()
        self.assertEqual((result["total"], result["total_all"]), (550, 550))
        self.assertEqual(len(result["patients"]), 39)
        self.assertNotIn(vanished.pk, {row["id"] for row in result["patients"]})
        self.assertEqual((result["has_more"], result["next_page"]), (True, 2))
