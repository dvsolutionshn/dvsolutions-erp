"""Native calendar ranges against synthetic memory-only clinic appointments."""

from datetime import date, datetime, timedelta
from unittest.mock import patch

from django.core.exceptions import PermissionDenied
from django.db import connection
from django.db.models import QuerySet
from django.test import SimpleTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from clinica.models import ProfesionalSalud
from crm.models import CitaCliente
from crm import test_citas_virtuales as virtual_tests

from . import agenda_reads, queries, test_queries as query_tests


class NativeCalendarBoundaryTests(SimpleTestCase):
    def test_original_civil_ranges_and_navigation_across_leap_months_and_years(self):
        for view, selected, expected in (
            ("day", date(2028, 2, 29), (date(2028, 2, 29), date(2028, 2, 29), date(2028, 2, 28), date(2028, 3, 1))),
            ("week", date(2027, 1, 1), (date(2026, 12, 28), date(2027, 1, 3), date(2026, 12, 21), date(2027, 1, 4))),
            ("month", date(2028, 2, 29), (date(2028, 2, 1), date(2028, 2, 29), date(2028, 1, 1), date(2028, 3, 1))),
            ("month", date(2026, 12, 20), (date(2026, 12, 1), date(2026, 12, 31), date(2026, 11, 1), date(2027, 1, 1))),
            ("agenda", date(2026, 12, 20), (date(2026, 12, 20), date(2027, 1, 19), date(2026, 11, 20), date(2027, 1, 19))),
            ("year", date(2028, 2, 29), (date(2028, 1, 1), date(2028, 12, 31), date(2027, 2, 28), date(2029, 2, 28))),
        ):
            with self.subTest(view=view, selected=selected):
                self.assertEqual(agenda_reads._range(selected, view), expected)

    def test_overflow_dates_fail_as_invalid_input_and_navigation_can_be_absent(self):
        for selected in (date(9999, 12, 30), date(9999, 12, 31)):
            for view in ("week", "month", "agenda", "upcoming", "year"):
                with self.subTest(date=selected, view=view), self.assertRaises(ValueError):
                    start, end, *_ = agenda_reads._range(selected, view)
                    agenda_reads._bounds(start, end)
        self.assertEqual(agenda_reads._range(date.min, "day")[2], None)
        self.assertEqual(agenda_reads._range(date.min, "year")[2], None)
        self.assertIsNone(agenda_reads._range(date(9999, 1, 1), "year")[3])
        with self.assertRaises(ValueError):
            agenda_reads._range(date(2026, 1, 1), [])


@override_settings(TIME_ZONE="America/Tegucigalpa")
class NativeAgendaRangeTests(virtual_tests._VirtualFixtures):
    NOW = query_tests.NativeClinicalQueryTests.NOW
    DAY = query_tests.NativeClinicalQueryTests.DAY
    request = query_tests.NativeClinicalQueryTests.request
    aware = staticmethod(query_tests.NativeClinicalQueryTests.aware)
    snapshot = staticmethod(query_tests.NativeClinicalQueryTests.snapshot)
    appointment_on_day = query_tests.NativeClinicalQueryTests.appointment_on_day

    def listing(self, view="day", selected=None, *, slug="hospital_mia", actor=None, **kwargs):
        return agenda_reads.listing(self.request(actor), self.companies[slug], selected or self.DAY, view=view, **kwargs)

    def test_explicit_day_keeps_old_items_paging_permissions_colors_and_selected_date_four_companies(self):
        self.appointment_on_day(pagada=True)
        for slug in self.SLUGS:
            self.appointment_on_day(slug, hour=14)
            for actor in (self.admin, self.reader, self.receptionist):
                with self.subTest(slug=slug, actor=actor.username):
                    old = queries.agenda_list(self.request(actor), self.companies[slug], self.DAY)
                    current = self.listing(slug=slug, actor=actor)
                    self.assertEqual(current["data"]["items"], old["data"]["items"])
                    for key, value in old["meta"].items():
                        self.assertEqual(current["meta"][key], value)
                    self.assertEqual(current["meta"]["selected_date"], self.DAY)
                    self.assertEqual(current["data"]["calendar"]["days"], [{"date": self.DAY, "count": old["meta"]["total"]}])

    def test_week_month_agenda_and_upcoming_use_inclusive_original_windows_not_today_reset(self):
        dates = ("2026-12-09", "2026-12-10", "2026-12-13", "2026-12-14", "2026-12-31", "2027-01-09", "2027-01-10", "2027-02-08", "2027-02-09")
        for raw in dates:
            self.appointment(fecha_hora=self.aware(f"{raw}T09:00"))
        cases = (
            ("week", "2026-12-10", "2026-12-07", "2026-12-13", dates[:3]),
            ("month", "2026-12-10", "2026-12-01", "2026-12-31", dates[:5]),
            ("agenda", "2026-12-10", "2026-12-10", "2027-01-09", dates[1:6]),
            ("upcoming", "2026-01-01", "2026-12-10", "2027-02-08", dates[1:8]),
        )
        for view, selected, start, end, expected in cases:
            with self.subTest(view=view):
                result = self.listing(view, selected)
                self.assertEqual((result["meta"]["range_start"], result["meta"]["range_end"]), (start, end))
                self.assertEqual(result["meta"]["selected_date"], selected)
                self.assertEqual([item["starts_at"][:10] for item in result["data"]["items"]], list(expected))
                self.assertEqual(sum(row["count"] for row in result["data"]["calendar"]["days"]), len(expected))
                self.assertLessEqual(len(result["data"]["calendar"]["days"]), 61)

    def test_year_returns_only_one_requested_page_and_exact_twelve_month_counts(self):
        rows = [CitaCliente(empresa=self.hospital, paciente=self.patients["hospital_mia"],
            profesional_salud=self.professionals["hospital_mia"], servicio_clinico=self.services["hospital_mia"],
            titulo="Consulta sintética", fecha_hora=self.aware(f"2028-{month:02d}-01T10:00"), virtual=True)
            for month in range(1, 13) for _ in range(month)]
        CitaCliente.objects.bulk_create(rows)
        outside = self.appointment(fecha_hora=self.aware("2029-01-01T00:00"))
        first = self.listing("year", "2028-02-29", page_size=5)
        second = self.listing("year", "2028-02-29", page_size=5, page=2)
        self.assertEqual(first["meta"]["total"], 78)
        self.assertEqual(len(first["data"]["items"]), 5)
        self.assertTrue(first["meta"]["has_more"])
        self.assertFalse({item["id"] for item in first["data"]["items"]} & {item["id"] for item in second["data"]["items"]})
        self.assertEqual(first["data"]["calendar"], {"days": [], "months": [{"month": f"2028-{month:02d}", "count": month} for month in range(1, 13)]})
        self.assertNotIn(outside.pk, [item["id"] for item in first["data"]["items"]])
        self.assertEqual(first["meta"]["previous_date"], "2027-02-28")
        self.assertEqual(first["meta"]["next_date"], "2029-02-28")

    def test_global_name_search_and_period_filters_remain_old_behavior_in_every_view(self):
        self.appointment_on_day(hour=9)
        self.appointment_on_day(hour=14)
        self.appointment(fecha_hora=self.aware("2028-01-01T09:00"))
        name = self.patients["hospital_mia"].nombre
        for view in agenda_reads.VIEWS:
            for period in ("all", "past", "future"):
                old = queries.agenda_list(self.request(), self.hospital, "2020-01-01", name, period, page_size=1)
                current = self.listing(view, "2020-01-01", q=name, period=period, page_size=1)
                self.assertEqual(current["data"]["items"], old["data"]["items"])
                self.assertEqual(current["meta"]["total"], old["meta"]["total"])
                self.assertEqual(current["meta"]["search_scope"], "all_dates")
                self.assertEqual(current["data"]["calendar"], {"days": [], "months": []})

    def test_servicios_unicode_precedence_filters_before_counts_pages_and_year_summaries(self):
        other = ProfesionalSalud.objects.create(empresa=self.hospital, nombre="Otro profesional")
        empty = ProfesionalSalud.objects.create(empresa=self.hospital, nombre="")
        fullwidth = ProfesionalSalud.objects.create(empresa=self.hospital, nombre="Ｄｒ. Ｌｕｉｓ Ｇｏｎｚａｌｅｓ")
        rows = []
        start = self.aware("2026-01-01T10:00")
        for index in range(401):
            professional = (self.professionals["hospital_mia"], other, None, empty, fullwidth)[index % 5]
            rows.append(CitaCliente(empresa=self.hospital, paciente=self.patients["hospital_mia"],
                profesional_salud=professional, responsable="Dr. Luís Gonzáles", titulo="Consulta sintética",
                fecha_hora=start + timedelta(days=index)))
        CitaCliente.objects.bulk_create(rows)
        expected = [row for row in rows if row.fecha_hora.year == 2026 and queries._cita_pertenece_agenda_espejo(row, self.companies["serviciosmedicos"])]
        streamed = []
        iterator = QuerySet.iterator
        def stream(queryset, *, chunk_size):
            self.assertEqual(chunk_size, 200)
            streamed.append(queryset)
            return iterator(queryset, chunk_size=chunk_size)
        with patch.object(QuerySet, "iterator", autospec=True, side_effect=stream):
            for page in (1, 4, 7):
                result = self.listing("year", "2026-12-10", slug="serviciosmedicos", page=page, page_size=50)
                offset = (page - 1) * 50
                self.assertEqual([item["id"] for item in result["data"]["items"]], [row.pk for row in expected[offset:offset + 50]])
                self.assertEqual(result["meta"]["total"], len(expected))
                self.assertEqual(sum(row["count"] for row in result["data"]["calendar"]["months"]), len(expected))
                for number in range(1, 13):
                    self.assertEqual(result["data"]["calendar"]["months"][number - 1]["count"],
                        sum(row.fecha_hora.month == number for row in expected))
        self.assertEqual(len(streamed), 3)
        self.assertTrue(all(queryset._result_cache is None for queryset in streamed))

    def test_non_mirror_calendar_uses_database_aggregates_and_no_per_appointment_queries(self):
        self.appointment_on_day()
        self.listing("month")  # Warm role/company presentation caches equally.
        with patch.object(QuerySet, "iterator", side_effect=AssertionError("Only Servicios may stream")):
            with CaptureQueriesContext(connection) as small:
                first = self.listing("month")
            CitaCliente.objects.bulk_create([CitaCliente(empresa=self.hospital, paciente=self.patients["hospital_mia"],
                profesional_salud=self.professionals["hospital_mia"], servicio_clinico=self.services["hospital_mia"],
                fecha_hora=self.aware(f"2026-12-{day:02d}T10:00"), titulo="Consulta sintética") for day in range(1, 29)])
            with CaptureQueriesContext(connection) as large:
                result = self.listing("month")
        self.assertEqual(result["meta"]["total"], 29)
        self.assertEqual(len(result["data"]["items"]), 25)
        self.assertLessEqual(len(large), len(small) + 1)
        self.assertTrue(any("GROUP BY" in row["sql"] and "COUNT(" in row["sql"] for row in large))
        self.assertEqual(sum(row["count"] for row in result["data"]["calendar"]["days"]), 29)
        self.assertEqual(first["meta"]["total"], 1)

    def test_source_policy_precedes_candidate_queries_and_four_companies_keep_original_projection(self):
        self.appointment_on_day(pagada=True)
        with patch.object(queries, "_appointments") as appointments:
            for slug in self.SLUGS:
                with self.assertRaises(PermissionDenied):
                    agenda_reads.listing(self.request(approved=False), self.companies[slug], self.DAY, view="year")
            appointments.assert_not_called()
        for slug in self.SLUGS:
            result = self.listing("month", slug=slug, actor=self.reader)
            self.assertEqual(result["meta"]["source_company_slug"], "hospital_mia")
            for item in result["data"]["items"]:
                self.assertEqual(set(item), {"id", "patient_name", "starts_at", "ends_at", "status", "virtual"})
        own = self.appointment_on_day("medical_spa", pagada=True)
        cards = self.listing("month", slug="medical_spa", actor=self.receptionist)
        self.assertEqual(cards["meta"]["source_company_slug"], "medical_spa")
        self.assertEqual([row["id"] for row in cards["data"]["items"]], [own.pk])
        self.assertNotIn("service", cards["data"]["items"][0])

    def test_foreign_relations_are_excluded_from_both_items_and_aggregates_without_repair(self):
        for relation, foreign in (("paciente_id", self.patients["medical_spa"].pk),
                                  ("profesional_salud_id", self.professionals["medical_spa"].pk),
                                  ("servicio_clinico_id", self.services["medical_spa"].pk)):
            appointment = self.appointment_on_day()
            CitaCliente.objects.filter(pk=appointment.pk).update(**{relation: foreign})
            result = self.listing("year")
            self.assertEqual(result["meta"]["total"], 0)
            self.assertEqual(sum(row["count"] for row in result["data"]["calendar"]["months"]), 0)
            self.assertEqual(CitaCliente.objects.values_list(relation, flat=True).get(pk=appointment.pk), foreign)
            appointment.delete()

    def test_calendar_reads_do_not_initialize_catalogs_render_html_sync_or_save(self):
        self.appointment_on_day()
        before = self.snapshot()
        blocked = AssertionError("Calendar GET must not initialize or mutate")
        with patch("crm.forms.CitaClienteForm.__init__", side_effect=blocked), \
             patch("crm.views._asegurar_pacientes_empresas_clinicas", side_effect=blocked), \
             patch("crm.views._guardar_cita_formulario", side_effect=blocked), \
             patch("crm.views.render", side_effect=blocked), CaptureQueriesContext(connection) as recorded:
            for view in agenda_reads.VIEWS:
                self.listing(view)
        self.assertEqual(before, self.snapshot())
        self.assertFalse(any(row["sql"].lstrip().split(" ", 1)[0].upper() in {"INSERT", "UPDATE", "DELETE"} for row in recorded))

    def test_invalid_parameters_and_extreme_ranges_fail_before_appointment_queries(self):
        for params in ({"view": "all"}, {"view": []}, {"period": None}, {"page_size": 51},
                       {"page": True}, {"q": "x" * 201}, {"date": "2026-02-29"},
                       {"date": "9999-12-30", "view": "year"}, {"date": "9999-12-30", "view": "agenda"}):
            with self.subTest(params=params), patch.object(queries, "_appointments") as appointments:
                with self.assertRaises(ValueError):
                    agenda_reads.listing(self.request(), self.hospital, **params)
                appointments.assert_not_called()

    def test_local_day_and_dst_boundaries_use_calendar_midnights_not_fixed_utc_hours(self):
        with override_settings(TIME_ZONE="America/Los_Angeles"):
            at_end = self.appointment(fecha_hora=self.aware("2026-03-08T23:45"))
            outside = self.appointment(fecha_hora=self.aware("2026-03-09T00:00"))
            result = self.listing("week", "2026-03-08")
            self.assertEqual(result["meta"]["timezone"], "America/Los_Angeles")
            self.assertEqual([row["id"] for row in result["data"]["items"]], [at_end.pk])
            self.assertNotIn(outside.pk, [row["id"] for row in result["data"]["items"]])
            self.assertEqual(result["data"]["calendar"]["days"][-1], {"date": "2026-03-08", "count": 1})
            self.assertEqual(result["meta"]["next_date"], "2026-03-09")
