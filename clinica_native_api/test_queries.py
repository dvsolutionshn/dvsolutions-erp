"""Real bounded domain reads against synthetic SQLite fixtures only."""

from datetime import date, datetime, timedelta, timezone as datetime_timezone
import json
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import PermissionDenied
from django.db import connection
from django.db.models import QuerySet
from django.http import Http404
from django.test import RequestFactory, SimpleTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from clinica.models import CitaClinica, Paciente, ProfesionalSalud, ServicioClinico
from core.models import EmpresaModulo, RegistroAuditoria, RolSistema, Usuario, UsuarioEmpresaPermiso
from crm.models import CitaCliente
from crm.test_citas_virtuales import _VirtualFixtures

from . import queries


class NativeCapabilityFailClosedTests(SimpleTestCase):
    def test_retired_active_account_is_denied_before_company_or_permission_queries(self):
        actor = SimpleNamespace(is_authenticated=True, is_active=True, retirado_control=True)
        company = Mock()
        self.assertEqual(queries.capabilities(actor, company),
                         {"patients_list": False, "patient_detail": False, "agenda_read": False})
        self.assertEqual(company.mock_calls, [])


@override_settings(TIME_ZONE="America/Tegucigalpa")
class NativeClinicalQueryTests(_VirtualFixtures):
    NOW = datetime(2026, 12, 10, 18, tzinfo=datetime_timezone.utc)
    DAY = "2026-12-10"

    def request(self, actor=None, *, approved=True):
        request = RequestFactory().get("/api/clinica/mobile/v1/agenda/")
        request.user = actor or self.admin
        request.clinica_native_check_source = Mock(return_value=approved)
        return request

    @staticmethod
    def aware(value):
        return timezone.make_aware(datetime.fromisoformat(value), timezone.get_default_timezone())

    def appointment_on_day(self, slug="hospital_mia", hour=10, **changes):
        return self.appointment(slug, fecha_hora=self.aware(f"{self.DAY}T{hour:02d}:00"), **changes)

    def items(self, response):
        return response["data"]["items"]

    @staticmethod
    def snapshot():
        return tuple(list(model.objects.order_by("pk").values()) for model in (
            CitaCliente, CitaClinica, Paciente, ProfesionalSalud, ServicioClinico,
            Usuario, RolSistema, UsuarioEmpresaPermiso, RegistroAuditoria,
        ))

    def test_admin_capabilities_follow_all_four_company_scopes(self):
        for slug in self.SLUGS:
            with self.subTest(company=slug):
                self.assertEqual(queries.capabilities(self.admin, self.companies[slug]),
                                 {"patients_list": True, "patient_detail": True, "agenda_read": True})
        self.admin.empresas_acceso.add(self.companies["virtual_outside"])
        self.assertFalse(any(queries.capabilities(self.admin, self.companies["virtual_outside"]).values()))

    def test_per_company_overrides_are_resolved_without_global_role_grants(self):
        denied = RolSistema.objects.create(codigo="native-query-none", nombre="Sin lectura",
            es_rol_clinico=True, usa_permisos_clinicos_granulares=True,
            usa_permisos_clinicos_v2=True, usa_permisos_acciones_v3=True)
        UsuarioEmpresaPermiso.objects.create(usuario=self.receptionist, empresa=self.companies["medical_spa"], rol_sistema=denied)
        actor = Usuario.objects.get(pk=self.receptionist.pk)
        self.assertTrue(queries.capabilities(actor, self.hospital)["patients_list"])
        self.assertFalse(any(queries.capabilities(actor, self.companies["medical_spa"]).values()))

    def test_granular_generic_citas_flag_does_not_replace_calendar_permission(self):
        RolSistema.objects.filter(pk=self.readonly.pk).update(puede_citas=True, puede_ver_calendario=False)
        actor = Usuario.objects.get(pk=self.reader.pk)
        self.assertFalse(queries.capabilities(actor, self.hospital)["agenda_read"])
        with self.assertRaises(PermissionDenied):
            queries.agenda_list(self.request(actor), self.hospital, self.DAY)

    def test_legacy_read_permissions_are_not_replaced_with_new_granular_flags(self):
        role = RolSistema.objects.create(codigo="native-query-legacy", nombre="Legado", puede_pacientes=True, puede_citas=True)
        actor = Usuario.objects.create_user(username="native-query-legacy", empresa=self.hospital, rol_sistema=role)
        self.assertEqual(queries.capabilities(actor, self.hospital),
                         {"patients_list": True, "patient_detail": True, "agenda_read": True})

    def test_unrelated_inactive_and_unauthenticated_users_cannot_read(self):
        outsider = Usuario.objects.create_user(username="native-query-outsider", empresa=self.companies["virtual_outside"], es_administrador_empresa=True)
        inactive = Usuario.objects.create_user(username="native-query-inactive", empresa=self.hospital, is_active=False, es_administrador_empresa=True)
        for actor in (outsider, inactive, AnonymousUser()):
            with self.subTest(actor=type(actor).__name__):
                self.assertFalse(any(queries.capabilities(actor, self.hospital).values()))
                with self.assertRaises(PermissionDenied):
                    queries.patient_list(actor, self.hospital)

    def test_suspended_license_and_disabled_clinical_module_are_not_bypassed(self):
        self.hospital.estado_licencia = "suspendida"
        self.hospital.save(update_fields=["estado_licencia"])
        self.assertFalse(any(queries.capabilities(self.admin, self.hospital).values()))
        self.hospital.estado_licencia = "activa"
        self.hospital.save(update_fields=["estado_licencia"])
        EmpresaModulo.objects.filter(empresa=self.hospital, modulo__codigo="clinica_medica").update(activo=False)
        permissions = queries.capabilities(self.admin, self.hospital)
        self.assertFalse(permissions["patients_list"])
        self.assertFalse(permissions["patient_detail"])

    def test_patient_list_minimal_projection_does_not_leak_hidden_columns(self):
        for actor, projection, extra_keys in (
            (self.admin, "general", {"record_code"}),
            (self.reader, "limited", set()),
            (self.receptionist, "cards_only", set()),
        ):
            with self.subTest(projection=projection):
                result = queries.patient_list(actor, self.hospital)
                self.assertEqual(result["meta"]["projection"], projection)
                self.assertEqual(result["meta"]["total"], 1)
                self.assertEqual(set(self.items(result)[0]), {"id", "name", "can_view_detail", *extra_keys})
                self.assertNotIn("PRIVATE-CONTACT-QA", json.dumps(result))
                self.assertEqual(self.items(result)[0]["can_view_detail"], actor == self.admin)

    def test_limited_identity_search_requires_permission_and_exact_identity(self):
        patient = self.patients["hospital_mia"]
        patient.identidad = "0801-1999-12345"
        patient.save(update_fields=["identidad"])
        self.assertEqual(self.items(queries.patient_list(self.reader, self.hospital, "0801199912345")), [])
        RolSistema.objects.filter(pk=self.readonly.pk).update(puede_buscar_pacientes_por_identidad=True)
        actor = Usuario.objects.get(pk=self.reader.pk)
        self.assertEqual(self.items(queries.patient_list(actor, self.hospital, "12345")), [])
        result = queries.patient_list(actor, self.hospital, "0801199912345")
        self.assertEqual([item["id"] for item in self.items(result)], [patient.pk])
        self.assertNotIn(patient.identidad, json.dumps(result))

    def test_cards_only_search_preserves_its_existing_contact_search_without_general_detail(self):
        patient = self.patients["hospital_mia"]
        patient.correo = "synthetic-card@example.test"
        patient.save(update_fields=["correo"])
        result = queries.patient_list(self.receptionist, self.hospital, patient.correo)
        self.assertEqual([item["id"] for item in self.items(result)], [patient.pk])
        self.assertNotIn(patient.correo, json.dumps(result))
        with self.assertRaises(PermissionDenied):
            queries.patient_detail(self.receptionist, self.hospital, patient.pk)

    def test_pagination_is_bounded_and_total_is_only_authorized_filtered_company(self):
        for index in range(55):
            Paciente.objects.create(empresa=self.hospital, nombre=f"ZZ Native page {index:02d}", expediente_codigo=f"NATIVE-PAGE-{index:02d}")
        first = queries.patient_list(self.admin, self.hospital, "ZZ Native", page=1, page_size=50)
        second = queries.patient_list(self.admin, self.hospital, "ZZ Native", page=2, page_size=50)
        self.assertEqual((len(self.items(first)), len(self.items(second))), (50, 5))
        self.assertEqual(first["meta"]["total"], 55)
        self.assertTrue(first["meta"]["has_more"])
        self.assertEqual(first["meta"]["next_page"], 2)
        self.assertFalse(second["meta"]["has_more"])
        self.assertIsNone(second["meta"]["next_page"])
        self.assertFalse({item["id"] for item in self.items(first)} & {item["id"] for item in self.items(second)})

    def test_patient_detail_is_general_only_and_keeps_historical_inactive_lookup(self):
        patient = self.patients["hospital_mia"]
        patient.activo = False
        patient.save(update_fields=["activo"])
        data = queries.patient_detail(self.admin, self.hospital, patient.pk)["data"]
        self.assertEqual(set(data), {"id", "name", "record_code", "document_number", "birth_date", "sex", "phone", "whatsapp", "email", "address"})
        self.assertEqual(data["id"], patient.pk)
        with self.assertRaises(Http404):
            queries.patient_detail(self.admin, self.hospital, self.patients["luque_aestetic"].pk)

    def test_source_callback_absence_false_none_or_exception_fails_before_appointment_query(self):
        for approved in (False, None, "true"):
            request = self.request(approved=approved)
            with self.subTest(approved=approved), CaptureQueriesContext(connection) as recorded, self.assertRaises(PermissionDenied):
                queries.agenda_list(request, self.companies["medical_spa"], self.DAY)
            self.assertFalse(any('FROM "crm_citacliente"' in row["sql"] for row in recorded))
        request = self.request()
        del request.clinica_native_check_source
        with self.assertRaises(PermissionDenied):
            queries.agenda_list(request, self.hospital, self.DAY)
        request = self.request()
        request.clinica_native_check_source.side_effect = PermissionDenied("Denied device policy")
        with self.assertRaises(PermissionDenied):
            queries.appointment_detail(request, self.hospital, 1)

    def test_all_satellite_sources_are_server_derived_and_reception_remains_local(self):
        for slug in self.SLUGS:
            with self.subTest(company=slug):
                request = self.request()
                result = queries.agenda_list(request, self.companies[slug], self.DAY)
                self.assertEqual(result["meta"]["source_company_slug"], "hospital_mia")
                request.clinica_native_check_source.assert_called_once_with(self.hospital)
                reception_request = self.request(self.receptionist)
                result = queries.agenda_list(reception_request, self.companies[slug], self.DAY)
                self.assertEqual(result["meta"]["source_company_slug"], slug)
                reception_request.clinica_native_check_source.assert_called_once_with(self.companies[slug])

    def test_servicios_mirror_checks_assigned_professional_before_responsible_and_pagination(self):
        luis = self.appointment_on_day(hour=9)
        other = ProfesionalSalud.objects.create(empresa=self.hospital, nombre="Dra. Otra Persona")
        excluded = self.appointment_on_day(hour=10, profesional_salud=other, responsable="Dr Luis Gonzales")
        fallback = self.appointment_on_day(hour=11, profesional_salud=None, responsable="Dr. Luís Gonzáles")
        result = queries.agenda_list(self.request(), self.companies["serviciosmedicos"], self.DAY, page_size=1)
        later = queries.agenda_list(self.request(), self.companies["serviciosmedicos"], self.DAY, page=2, page_size=1)
        self.assertEqual(result["meta"]["total"], 2)
        self.assertEqual([item["id"] for item in self.items(result) + self.items(later)], [luis.pk, fallback.pk])
        with self.assertRaises(Http404):
            queries.appointment_detail(self.request(), self.companies["serviciosmedicos"], excluded.pk)

    def test_servicios_legacy_empty_professional_name_keeps_existing_responsible_fallback(self):
        empty = ProfesionalSalud.objects.create(empresa=self.hospital, nombre="")
        included = self.appointment_on_day(profesional_salud=empty, responsable="Ｄｒ. Ｌｕｉｓ Ｇｏｎｚａｌｅｓ")
        excluded = self.appointment_on_day(hour=11, profesional_salud=empty, responsable="Otra persona")
        selected = self.companies["serviciosmedicos"]
        result = queries.agenda_list(self.request(), selected, self.DAY)
        self.assertEqual(result["meta"]["total"], 1)
        self.assertEqual([item["id"] for item in self.items(result)], [included.pk])
        predicate = queries._cita_pertenece_agenda_espejo
        with patch.object(queries, "_cita_pertenece_agenda_espejo", wraps=predicate) as checked:
            self.assertEqual(queries.appointment_detail(self.request(), selected, included.pk)["data"]["id"], included.pk)
            checked.assert_called_once()
        with patch.object(queries, "_cita_pertenece_agenda_espejo", wraps=predicate) as checked:
            with self.assertRaises(Http404):
                queries.appointment_detail(self.request(), selected, excluded.pk)
            checked.assert_called_once()

    def test_servicios_streams_over_multiple_chunks_with_exact_total_order_and_pages(self):
        other = ProfesionalSalud.objects.create(empresa=self.hospital, nombre="Otra profesional")
        patient = self.patients["hospital_mia"]
        rows = []
        for index in range(401):
            rows.append(CitaCliente(
                empresa=self.hospital, paciente=patient,
                profesional_salud=self.professionals["hospital_mia"] if index % 3 == 0 else other if index % 3 == 1 else None,
                responsable="Dr. Luís Gonzáles", titulo="Consulta sintética por lotes",
                fecha_hora=self.NOW + timedelta(days=index),
            ))
        CitaCliente.objects.bulk_create(rows)
        selected = self.companies["serviciosmedicos"]
        expected = [row.pk for row in reversed(rows) if queries._cita_pertenece_agenda_espejo(row, selected)]
        self.assertEqual(len(expected), 267)
        streamed_querysets = []
        original_iterator = QuerySet.iterator

        def stream(queryset, *, chunk_size):
            self.assertEqual(chunk_size, 200)
            streamed_querysets.append(queryset)
            return original_iterator(queryset, chunk_size=chunk_size)

        with patch.object(QuerySet, "iterator", autospec=True, side_effect=stream) as streaming:
            for page in (1, 5, 6, 7):
                with self.subTest(page=page):
                    result = queries.agenda_list(self.request(), selected, "2020-01-01", patient.nombre, page=page, page_size=50)
                    start = (page - 1) * 50
                    self.assertEqual([item["id"] for item in self.items(result)], expected[start:start + 50])
                    self.assertEqual(result["meta"]["total"], len(expected))
                    self.assertEqual(result["meta"]["has_more"], len(expected) > start + 50)
                    self.assertEqual(result["meta"]["next_page"], page + 1 if len(expected) > start + 50 else None)
                    self.assertEqual(result["meta"]["search_scope"], "all_dates")
            self.assertEqual(streaming.call_count, 4)
        self.assertTrue(all(queryset._result_cache is None for queryset in streamed_querysets))

    def test_other_three_companies_keep_database_count_and_slice_without_streaming_history(self):
        self.appointment_on_day()
        with patch.object(QuerySet, "iterator", side_effect=AssertionError("Only Servicios mirror may stream")):
            for slug in ("hospital_mia", "medical_spa", "luque_aestetic"):
                with self.subTest(company=slug):
                    result = queries.agenda_list(self.request(), self.companies[slug], self.DAY, page_size=1)
                    self.assertEqual(result["meta"]["total"], 1)
                    self.assertEqual(len(self.items(result)), 1)

    def test_readonly_and_cards_only_projections_do_not_expose_clinical_or_payment_fields(self):
        cita = self.appointment_on_day(pagada=True)
        readonly = queries.appointment_detail(self.request(self.reader), self.hospital, cita.pk)["data"]
        self.assertEqual(set(readonly), {"id", "patient_name", "starts_at", "ends_at", "status", "virtual"})
        reception = queries.appointment_detail(self.request(self.receptionist), self.hospital, cita.pk)["data"]
        self.assertEqual(set(reception), {*readonly, "paid", "courtesy"})
        self.assertTrue(reception["paid"])
        self.assertNotIn("PRIVATE", json.dumps(reception))

    def test_clinical_appointment_fields_preserve_virtual_payment_and_existing_colors(self):
        cita = self.appointment_on_day(pagada=True, cirugia_fin_estimada=self.aware(f"{self.DAY}T11:45"))
        data = queries.appointment_detail(self.request(), self.hospital, cita.pk)["data"]
        self.assertTrue(data["virtual"])
        self.assertTrue(data["paid"])
        self.assertFalse(data["courtesy"])
        self.assertEqual(data["ends_at"], f"{self.DAY}T11:45:00")
        self.assertEqual(data["service_color"], self.services["hospital_mia"].color_calendario)
        self.assertEqual(data["professional_color"], "#2878d0")
        self.assertNotIn("PRIVATE-CLINICAL", json.dumps(data))

    def test_unauthorized_hospital_detail_is_not_inherited_from_basic_mirror(self):
        self.receptionist.empresas_acceso.remove(self.hospital)
        self.receptionist.empresa = self.companies["medical_spa"]
        self.receptionist.save(update_fields=["empresa"])
        role = RolSistema.objects.create(codigo="native-query-mirror", nombre="Sólo espejo",
            es_rol_clinico=True, usa_permisos_clinicos_granulares=True,
            usa_permisos_clinicos_v2=True, usa_permisos_acciones_v3=True,
            puede_ver_calendario=True, puede_crear_citas=True)
        self.receptionist.rol_sistema = role
        self.receptionist.save(update_fields=["rol_sistema"])
        cita = self.appointment_on_day(pagada=True)
        result = queries.appointment_detail(self.request(self.receptionist), self.companies["medical_spa"], cita.pk)
        self.assertEqual(result["meta"]["projection"], "basic")
        self.assertNotIn("service", result["data"])

    def test_wall_clock_date_uses_server_clinic_zone_not_utc_or_today(self):
        before = self.appointment(fecha_hora=self.aware("2026-12-09T23:30"))
        selected = self.appointment(fecha_hora=self.aware("2026-12-10T00:15"))
        after = self.appointment(fecha_hora=self.aware("2026-12-11T00:00"))
        result = queries.agenda_list(self.request(), self.hospital, date(2026, 12, 10))
        self.assertEqual([item["id"] for item in self.items(result)], [selected.pk])
        self.assertEqual(self.items(result)[0]["starts_at"], "2026-12-10T00:15:00")
        self.assertEqual(result["meta"]["selected_date"], self.DAY)
        self.assertEqual(result["meta"]["timezone"], "America/Tegucigalpa")
        self.assertNotIn(before.pk, [item["id"] for item in self.items(result)])
        self.assertNotIn(after.pk, [item["id"] for item in self.items(result)])

    def test_name_search_covers_all_dates_and_past_future_are_instant_based(self):
        past = self.appointment_on_day(hour=9)
        future = self.appointment_on_day(hour=14)
        far_future = self.appointment(fecha_hora=self.aware("2027-01-01T09:00"))
        name = self.patients["hospital_mia"].nombre
        past_data = queries.agenda_list(self.request(), self.hospital, "2020-01-01", name, "past")
        future_data = queries.agenda_list(self.request(), self.hospital, "2020-01-01", name, "future")
        self.assertEqual([item["id"] for item in self.items(past_data)], [past.pk])
        self.assertEqual([item["id"] for item in self.items(future_data)], [future.pk, far_future.pk])
        self.assertEqual(future_data["meta"]["search_scope"], "all_dates")
        self.assertEqual(self.items(queries.agenda_list(self.request(), self.hospital, self.DAY, "PRIVATE-CLINICAL")), [])

    def test_foreign_related_patient_professional_and_service_are_excluded_without_repair(self):
        for field, foreign_id in (("paciente_id", self.patients["luque_aestetic"].pk),
                                  ("profesional_salud_id", self.professionals["luque_aestetic"].pk),
                                  ("servicio_clinico_id", self.services["luque_aestetic"].pk)):
            with self.subTest(field=field):
                cita = self.appointment_on_day()
                CitaCliente.objects.filter(pk=cita.pk).update(**{field: foreign_id})
                result = queries.agenda_list(self.request(), self.hospital, self.DAY)
                self.assertEqual(result["meta"]["total"], 0)
                with self.assertRaises(Http404):
                    queries.appointment_detail(self.request(), self.hospital, cita.pk)
                self.assertEqual(CitaCliente.objects.values_list(field, flat=True).get(pk=cita.pk), foreign_id)
                cita.delete()

    def test_other_company_appointment_ids_are_not_readable_even_with_membership(self):
        cita = self.appointment_on_day("luque_aestetic")
        with self.assertRaises(Http404):
            queries.appointment_detail(self.request(), self.hospital, cita.pk)

    def test_invalid_parameters_never_become_unbounded_queries(self):
        for params in ({"page": 0}, {"page": True}, {"page": "1.5"}, {"page": 10001},
                       {"page_size": 51}, {"page_size": -1}, {"q": "x" * 201}, {"q": []}):
            with self.subTest(params=params), self.assertRaises(ValueError):
                queries.patient_list(self.admin, self.hospital, **params)
        for selected in ("2026-02-29", "20261210", "2026-12-10T00:00:00Z", datetime(2026, 12, 10)):
            with self.subTest(date=selected), self.assertRaises(ValueError):
                queries.agenda_list(self.request(), self.hospital, selected)
        for period in ("alltime", [], None):
            with self.subTest(period=period), self.assertRaises(ValueError):
                queries.agenda_list(self.request(), self.hospital, self.DAY, period=period)

    def test_read_queries_never_invoke_initializers_html_sync_or_mutate_models(self):
        cita = self.appointment_on_day()
        before = self.snapshot()
        targets = ("crm.views.agenda_mobile", "crm.views._contexto_calendario",
                   "crm.views._asegurar_pacientes_empresas_clinicas", "crm.forms.CitaClienteForm.__init__",
                   "clinica.views.pacientes", "clinica.views.paciente_detalle",
                   "clinica.views.asegurar_profesionales_agenda_base")
        patches = [patch(target, side_effect=AssertionError("No initialization/HTML path")) for target in targets]
        try:
            for item in patches:
                item.start()
            with CaptureQueriesContext(connection) as recorded:
                payloads = [queries.capabilities(self.admin, self.hospital), queries.patient_list(self.admin, self.hospital),
                            queries.patient_detail(self.admin, self.hospital, self.patients["hospital_mia"].pk),
                            queries.agenda_list(self.request(), self.hospital, self.DAY),
                            queries.appointment_detail(self.request(), self.hospital, cita.pk)]
            json.dumps(payloads)
            self.assertFalse([row["sql"] for row in recorded if row["sql"].lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE", "REPLACE"))])
            self.assertEqual(before, self.snapshot())
        finally:
            for item in reversed(patches):
                item.stop()

    def test_appointment_serialization_query_count_does_not_grow_per_row(self):
        self.appointment_on_day()
        with CaptureQueriesContext(connection) as one:
            queries.agenda_list(self.request(), self.hospital, self.DAY)
        for hour in range(11, 16):
            self.appointment_on_day(hour=hour)
        with CaptureQueriesContext(connection) as many:
            result = queries.agenda_list(self.request(), self.hospital, self.DAY)
        self.assertEqual(len(self.items(result)), 6)
        self.assertEqual(len(one), len(many))
