"""Fixed treatment types use the unsaved clinical date without saving a draft.

All data is synthetic. Calendar synchronization and message transports are
blocked by the shared specialty reminder fixture.
"""
from datetime import date, datetime, timedelta
from urllib.parse import urlencode

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import connection
from django.test import Client, SimpleTestCase, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from core.models import RolSistema

from .models import CitaClinica, Paciente, TipoRecordatorioTratamiento
from .reminder_types import (
    PLAZO_CHOICES,
    REMINDER_PRESETS,
    calcular_fecha_recomendacion,
    catalogo_recordatorios,
    crear_tipo_recordatorio,
    resolver_tipo_recordatorio,
)
from . import test_specialty_reminders as legacy


class ReminderIntervalTests(SimpleTestCase):
    def test_whole_months_are_clamped_before_the_fifteen_days_are_added(self):
        cases = (
            (date(2027, 1, 31), 1, 0, date(2027, 2, 28)),
            (date(2028, 1, 31), 1, 0, date(2028, 2, 29)),
            (date(2027, 1, 31), 1, 15, date(2027, 3, 15)),
            (date(2028, 1, 31), 1, 15, date(2028, 3, 15)),
            (date(2027, 8, 31), 1, 15, date(2027, 10, 15)),
            (date(2027, 11, 30), 1, 15, date(2028, 1, 14)),
            (date(2028, 2, 29), 12, 0, date(2029, 2, 28)),
            (date(2028, 2, 29), 11, 15, date(2029, 2, 13)),
            (date(2027, 1, 31), 0, 7, date(2027, 2, 7)),
        )
        for base, months, days, expected in cases:
            with self.subTest(base=base, months=months, days=days):
                self.assertEqual(calcular_fecha_recomendacion(base, months, days), expected)

    def test_invalid_dates_intervals_and_overflow_are_validation_errors(self):
        invalid = (("2027-01-31", 1, 0), (datetime(2027, 1, 31), 1, 0),
                   (date(2027, 1, 31), 0, 0), (date(2027, 1, 31), -1, 15),
                   (date(2027, 1, 31), 12, 15), (date(2027, 1, 31), True, 0),
                   (date(2027, 1, 31), 1, 0.0), (date(9999, 12, 31), 1, 0))
        for base, months, days in invalid:
            with self.subTest(base=base, months=months, days=days), self.assertRaises(ValidationError):
                calcular_fecha_recomendacion(base, months, days)

    def test_fixed_catalog_keeps_the_original_twenty_four_intervals(self):
        self.assertEqual(len(REMINDER_PRESETS), 24)
        presets = {item["treatment"]: (item["months"], item["days"]) for item in REMINDER_PRESETS}
        self.assertEqual(presets["Retoque de Botox"], (4, 0))
        self.assertEqual(presets["Radiofrecuencia facial Exilis"], (0, 7))
        self.assertEqual(presets["Paciente que no ha venido"], (7, 0))
        self.assertTrue(all(months >= 0 and days in (0, 7) for months, days in presets.values()))

    def test_creation_choices_cover_one_to_twelve_months_in_half_month_steps(self):
        expected = {f"m{months}" for months in range(1, 13)}
        expected.update(f"m{months}d15" for months in range(1, 12))
        self.assertEqual({value for value, label in PLAZO_CHOICES}, expected)
        self.assertEqual(len(PLAZO_CHOICES), 23)
        self.assertTrue(all(label for value, label in PLAZO_CHOICES))


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend", TIME_ZONE="America/Tegucigalpa")
class ReminderTypeTests(TestCase):
    # Reuse the private-role/tenant fixture without inheriting and rerunning its
    # legacy endpoint tests in this class.
    SLUGS = legacy.SpecialtyReminderTests.SLUGS
    NOW = legacy.SpecialtyReminderTests.NOW
    ROUTE = legacy.SpecialtyReminderTests.ROUTE
    setUpTestData = classmethod(legacy.SpecialtyReminderTests.setUpTestData.__func__)
    setUp = legacy.SpecialtyReminderTests.setUp
    url = legacy.SpecialtyReminderTests.url
    direct = legacy.SpecialtyReminderTests.direct
    html = legacy.SpecialtyReminderTests.html
    assert_no_writes = legacy.SpecialtyReminderTests.assert_no_writes
    clinical_snapshot = legacy.SpecialtyReminderTests.clinical_snapshot

    BASE = "2027-01-31T23:50"

    def create_type(self, *, empresa=None, nombre="Control crioterapia QA", plazo="m1d15", usuario=None):
        return crear_tipo_recordatorio(
            empresa=empresa or self.empresa, usuario=usuario or self.owner,
            nombre=nombre, plazo=plazo,
        )

    def create_payload(self, **changes):
        return {"accion": "crear_tipo", "nombre": "Control crioterapia QA", "plazo": "m1d15",
                "fecha_atencion": self.BASE, **changes}

    def schedule_payload(self, key="builtin:0", **changes):
        return {"tipo_recordatorio[]": [key], "fecha_atencion": self.BASE,
                "hora[]": ["12:00"], "periodo[]": ["PM"],
                "profesional[]": [str(self.profesional.pk)], "nota[]": ["INTERVALO FIJO QA"], **changes}

    def appointment_snapshot(self):
        return list(CitaClinica.objects.order_by("pk").values())

    def test_catalog_is_read_only_and_contains_fixed_types_and_only_active_local_custom_types(self):
        local, _ = self.create_type()
        inactive, _ = self.create_type(nombre="TIPO INACTIVO QA")
        TipoRecordatorioTratamiento.objects.filter(pk=inactive.pk).update(activo=False)
        foreign, _ = self.create_type(empresa=self.empresas[1], nombre="TIPO AJENO QA")
        with CaptureQueriesContext(connection) as queries:
            catalog = catalogo_recordatorios(self.empresa)
        self.assert_no_writes(queries)
        by_id = {item["id"]: item for item in catalog}
        self.assertEqual(len(by_id), 25)
        self.assertEqual((by_id["builtin:0"]["months"], by_id["builtin:0"]["days"]), (4, 0))
        self.assertEqual((by_id["builtin:15"]["months"], by_id["builtin:15"]["days"]), (0, 7))
        custom = by_id[f"custom:{local.pk}"]
        self.assertEqual((custom["treatment"], custom["months"], custom["days"]), ("Control crioterapia QA", 1, 15))
        self.assertTrue({"label", "hint", "plazo_label"}.issubset(custom))
        self.assertNotIn(f"custom:{inactive.pk}", by_id)
        self.assertNotIn(f"custom:{foreign.pk}", by_id)

    def test_normalized_name_is_deduplicated_with_its_original_fixed_interval(self):
        first, created = self.create_type(nombre="  Control   Crioterapia QA  ")
        self.assertTrue(created)
        repeated, created = self.create_type(nombre="control crioterapia qa", usuario=self.staff)
        self.assertFalse(created)
        self.assertEqual(repeated.pk, first.pk)
        self.assertEqual(TipoRecordatorioTratamiento.objects.filter(empresa=self.empresa).count(), 1)
        with self.assertRaises(ValidationError):
            self.create_type(nombre="CONTROL CRIOTERAPIA QA", plazo="m2")
        resolved = resolver_tipo_recordatorio(self.empresa, f"custom:{first.pk}")
        self.assertEqual((resolved["months"], resolved["days"]), (1, 15))

    def test_same_name_can_have_a_different_interval_in_another_company(self):
        local, _ = self.create_type(plazo="m1")
        foreign, _ = self.create_type(empresa=self.empresas[1], plazo="m12")
        self.assertNotEqual(local.pk, foreign.pk)
        self.assertEqual(resolver_tipo_recordatorio(self.empresa, f"custom:{local.pk}")["months"], 1)
        self.assertEqual(resolver_tipo_recordatorio(self.empresas[1], f"custom:{foreign.pk}")["months"], 12)

    def test_unknown_inactive_or_foreign_type_keys_are_rejected(self):
        foreign, _ = self.create_type(empresa=self.empresas[1])
        inactive, _ = self.create_type()
        TipoRecordatorioTratamiento.objects.filter(pk=inactive.pk).update(activo=False)
        invalid = ("", "0", "builtin:-1", "builtin:24", "custom:999999999", f"custom:{foreign.pk}",
                   f"custom:{inactive.pk}", "custom:../1", "builtin:0:1")
        for key in invalid:
            with self.subTest(key=key), self.assertRaises(ValidationError):
                resolver_tipo_recordatorio(self.empresa, key)

    def test_empty_long_names_and_unsupported_intervals_create_nothing(self):
        for nombre, plazo in (("", "m1"), ("   ", "m1"), ("N" * 181, "m1"),
                              ("Control QA", ""), ("Control QA", "m0"), ("Control QA", "m12d15"),
                              ("Control QA", "1.5"), ("Control QA", "m1d7")):
            with self.subTest(nombre=nombre, plazo=plazo), self.assertRaises(ValidationError):
                self.create_type(nombre=nombre, plazo=plazo)
        self.assertFalse(TipoRecordatorioTratamiento.objects.exists())
        self.sync.assert_not_called()

    def test_creating_and_deduplicating_a_type_preserves_every_historical_appointment(self):
        appointments, clinical = self.appointment_snapshot(), self.clinical_snapshot()
        for empresa in self.empresas:
            self.create_type(empresa=empresa)
            self.create_type(empresa=empresa)
        self.assertEqual(self.appointment_snapshot(), appointments)
        self.assertEqual(self.clinical_snapshot(), clinical)
        self.seed.assert_not_called()
        self.sync.assert_not_called()

    def test_saved_type_interval_cannot_be_changed_through_the_model(self):
        custom, _ = self.create_type()
        appointments = self.appointment_snapshot()
        custom.meses, custom.dias = 2, 0
        with self.assertRaises(ValidationError):
            custom.save()
        custom.refresh_from_db()
        self.assertEqual((custom.meses, custom.dias), (1, 15))
        self.assertEqual(self.appointment_snapshot(), appointments)
        self.sync.assert_not_called()

    def test_get_accepts_the_unsaved_clinical_date_without_writing_and_uses_sibling_forms(self):
        appointments, clinical = self.appointment_snapshot(), self.clinical_snapshot()
        for app in (False, True):
            for base in (self.BASE, self.BASE + ":00"):
                params = {"fecha_atencion": base, **({"app": "1"} if app else {})}
                with CaptureQueriesContext(connection) as queries:
                    response = self.client.get(self.url() + "?" + urlencode(params))
                self.assertEqual(response.status_code, 200)
                self.assert_no_writes(queries)
                markup = legacy._ReminderMarkup(self.html(response))
                self.assertEqual(len(markup.forms), 2)
                self.assertEqual(markup.max_depth, 1)
                schedule = next(form for form in markup.forms if "hora[]" in form["fields"])
                create = next(form for form in markup.forms if "nombre" in form["fields"])
                self.assertIn("tipo_recordatorio[]", schedule["fields"])
                self.assertIn("fecha_atencion", schedule["fields"])
                self.assertTrue({"accion", "nombre", "plazo"}.issubset(create["fields"]))
                self.assertFalse({"hora[]", "profesional[]", "tipo_recordatorio[]"}.intersection(create["fields"]))
                for control in schedule["controls"]:
                    if control.get("name") in {"tratamiento[]", "fecha[]"}:
                        self.assertIn("disabled", control)
        self.assertEqual(self.appointment_snapshot(), appointments)
        self.assertEqual(self.clinical_snapshot(), clinical)
        self.seed.assert_not_called()
        self.sync.assert_not_called()

    def test_invalid_or_repeated_clinical_dates_are_rejected_on_get(self):
        queries = (
            "fecha_atencion=", "fecha_atencion=2027-02-29T09%3A00", "fecha_atencion=2027-01-31",
            "fecha_atencion=2027-01-31T23%3A50Z", "fecha_atencion=2027-01-31T23%3A50-06%3A00",
            "fecha_atencion=2027-01-31T23%3A50&fecha_atencion=2027-02-01T00%3A00",
        )
        appointments = self.appointment_snapshot()
        for query in queries:
            with self.subTest(query=query):
                self.assertEqual(self.client.get(self.url() + "?" + query).status_code, 400)
        self.assertEqual(self.appointment_snapshot(), appointments)
        self.sync.assert_not_called()

    def test_creation_is_company_wide_deduplicated_and_never_schedules_or_saves_clinical_text(self):
        appointments, clinical = self.appointment_snapshot(), self.clinical_snapshot()
        for index, (empresa, paciente) in enumerate(zip(self.empresas, self.pacientes)):
            url = self.url(empresa=empresa, paciente=paciente, app=bool(index % 2))
            response = self.client.post(url, self.create_payload())
            self.assertEqual(response.status_code, 201)
            self.assertIs(response.json()["ok"], True)
            self.assertIn("Control crioterapia QA", self.html(response))
            self.assertIn("data-reminder-type-saved", self.html(response))
            self.assertNotIn("data-reminder-saved", self.html(response))
            repeated = self.client.post(url, self.create_payload(nombre="  CONTROL   CRIOTERAPIA QA "))
            self.assertEqual(repeated.status_code, 200)
            self.assertIs(repeated.json()["ok"], True)
            self.assertEqual(TipoRecordatorioTratamiento.objects.filter(empresa=empresa).count(), 1)
        self.assertEqual(TipoRecordatorioTratamiento.objects.count(), 4)
        self.assertEqual(self.appointment_snapshot(), appointments)
        self.assertEqual(self.clinical_snapshot(), clinical)
        other_patient = self.client.get(self.url(paciente=self.otro))
        self.assertIn("Control crioterapia QA", self.html(other_patient))
        self.seed.assert_not_called()
        self.sync.assert_not_called()

    def test_type_creation_may_omit_the_clinical_date_and_existing_types_are_not_reconfigured(self):
        payload = self.create_payload()
        del payload["fecha_atencion"]
        self.assertEqual(self.client.post(self.url(), payload).status_code, 201)
        response = self.client.post(self.url(), self.create_payload(plazo="m2"))
        self.assertEqual(response.status_code, 400)
        self.assertIs(response.json()["ok"], False)
        self.assertEqual(TipoRecordatorioTratamiento.objects.count(), 1)
        custom = next(item for item in catalogo_recordatorios(self.empresa) if item["id"].startswith("custom:"))
        self.assertEqual((custom["months"], custom["days"]), (1, 15))
        self.sync.assert_not_called()

    def test_creation_action_rejects_schedule_arrays_unknown_and_duplicate_scalar_fields(self):
        appointments, clinical = self.appointment_snapshot(), self.clinical_snapshot()
        bad_payloads = [
            self.create_payload(**{"tipo_recordatorio[]": ["builtin:0"]}),
            self.create_payload(**{"tratamiento[]": ["NEVER SCHEDULE QA"]}),
            self.create_payload(**{"fecha[]": ["2027-03-15"]}),
            self.create_payload(**{"hora[]": ["09:00"]}),
            self.create_payload(empresa=str(self.empresas[1].pk)),
            self.create_payload(paciente=str(self.otro.pk)),
            self.create_payload(diagnostico="NEVER SAVE QA"),
            self.create_payload(fecha_atencion="2027-02-29T09:00"),
            self.create_payload(plazo="m12d15"),
            self.create_payload(nombre=""),
        ]
        for payload in bad_payloads:
            with self.subTest(fields=list(payload)):
                response = self.client.post(self.url(), payload)
                self.assertEqual(response.status_code, 400)
                self.assertIs(response.json()["ok"], False)
        for field in ("accion", "nombre", "plazo", "fecha_atencion", "csrfmiddlewaretoken"):
            data = self.create_payload(csrfmiddlewaretoken="FIRST-QA")
            raw = urlencode(data) + "&" + urlencode({field: data[field]})
            response = self.client.post(self.url(), raw, content_type="application/x-www-form-urlencoded")
            self.assertEqual(response.status_code, 400)
        self.assertFalse(TipoRecordatorioTratamiento.objects.exists())
        self.assertEqual(self.appointment_snapshot(), appointments)
        self.assertEqual(self.clinical_snapshot(), clinical)
        self.sync.assert_not_called()

    def test_custom_type_reuses_its_interval_across_patients_with_their_own_unsaved_dates(self):
        custom, _ = self.create_type()
        clinical = self.clinical_snapshot()
        historical = CitaClinica.objects.filter(pk=self.old.pk).values().get()
        cases = ((self.paciente, "2027-01-31T23:50", "2027-03-15 12:00"),
                 (self.otro, "2028-01-31T00:10", "2028-03-15 12:00"))
        for paciente, base, expected in cases:
            response = self.client.post(self.url(paciente=paciente, app=True),
                self.schedule_payload(f"custom:{custom.pk}", fecha_atencion=base))
            self.assertEqual(response.status_code, 201)
            cita = CitaClinica.objects.latest("pk")
            self.assertEqual((cita.empresa_id, cita.paciente_id), (self.empresa.pk, paciente.pk))
            self.assertEqual(cita.tratamiento_recordatorio, "Control crioterapia QA")
            self.assertEqual(timezone.localtime(cita.fecha_hora).strftime("%Y-%m-%d %H:%M"), expected)
            self.assertEqual(timezone.localtime(cita.fecha_hora).utcoffset(), -timedelta(hours=6))
            self.assertTrue(cita.es_recordatorio_tratamiento)
            self.assertEqual(cita.agenda_color, "recordatorio")
        self.assertEqual(self.sync.call_count, 2)
        self.assertEqual(self.clinical_snapshot(), clinical)
        self.assertEqual(CitaClinica.objects.filter(pk=self.old.pk).values().get(), historical)
        self.assertEqual(TipoRecordatorioTratamiento.objects.count(), 1)

    def test_builtin_monthly_and_weekly_reminders_derive_dates_from_the_clinical_date(self):
        response = self.client.post(self.url(), self.schedule_payload(**{
            "tipo_recordatorio[]": ["builtin:0", "builtin:4", "builtin:15"],
            "hora[]": ["12:00", "12:00", "03:15"], "periodo[]": ["AM", "PM", "PM"],
            "profesional[]": [str(self.profesional.pk), "", ""],
            "nota[]": ["FIXED BOTOX QA", "FIXED MONTH QA", "FIXED WEEK QA"],
        }))
        self.assertEqual(response.status_code, 201)
        created = CitaClinica.objects.filter(observaciones__startswith="FIXED").order_by("pk")
        self.assertEqual([(cita.tratamiento_recordatorio,
                           timezone.localtime(cita.fecha_hora).strftime("%Y-%m-%d %H:%M")) for cita in created], [
            ("Retoque de Botox", "2027-05-31 00:00"),
            ("Seguimiento de Manchas", "2027-02-28 12:00"),
            ("Radiofrecuencia facial Exilis", "2027-02-07 15:15"),
        ])
        self.assertEqual(self.sync.call_count, 3)

    def test_all_four_companies_can_schedule_their_own_fixed_type(self):
        count = CitaClinica.objects.count()
        for empresa, paciente in zip(self.empresas, self.pacientes):
            custom, _ = self.create_type(empresa=empresa, plazo="m12")
            data = self.schedule_payload(f"custom:{custom.pk}", **{"profesional[]": [""]})
            response = self.client.post(self.url(empresa=empresa, paciente=paciente), data)
            self.assertEqual(response.status_code, 201)
            cita = CitaClinica.objects.latest("pk")
            self.assertEqual((cita.empresa_id, cita.paciente_id), (empresa.pk, paciente.pk))
            self.assertEqual(timezone.localtime(cita.fecha_hora).strftime("%Y-%m-%d %H:%M"), "2028-01-31 12:00")
        self.assertEqual(CitaClinica.objects.count(), count + 4)
        self.assertEqual(self.sync.call_count, 4)

    def test_new_scheduling_requires_a_valid_canonical_clinical_date_and_future_recommendation(self):
        count = CitaClinica.objects.count()
        invalid = (None, "", "2027-02-29T09:00", "2027-01-31", "not-a-date",
                   "2027-01-31T23:50Z", "2027-01-31T23:50-06:00", "2026-01-01T09:00")
        for value in invalid:
            payload = self.schedule_payload(fecha_atencion=value)
            if value is None:
                del payload["fecha_atencion"]
            with self.subTest(base=value):
                response = self.client.post(self.url(), payload)
                self.assertEqual(response.status_code, 400)
                self.assertIs(response.json()["ok"], False)
        self.assertEqual(CitaClinica.objects.count(), count)
        self.sync.assert_not_called()

    def test_query_date_cannot_substitute_for_the_required_scalar_post_date(self):
        payload = self.schedule_payload()
        del payload["fecha_atencion"]
        count = CitaClinica.objects.count()
        response = self.client.post(self.url() + "?" + urlencode({"fecha_atencion": self.BASE}), payload)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(CitaClinica.objects.count(), count)
        self.sync.assert_not_called()

    def test_valid_clinical_date_beyond_the_recommendation_range_is_a_friendly_validation_error(self):
        appointments, clinical = self.appointment_snapshot(), self.clinical_snapshot()
        types = list(TipoRecordatorioTratamiento.objects.order_by("pk").values())
        response = self.client.post(self.url(), self.schedule_payload("builtin:4", fecha_atencion="9999-12-31T14:00"))
        self.assertEqual(response.status_code, 400)
        self.assertIs(response.json()["ok"], False)
        html = self.html(response)
        self.assertIn("fuera del rango permitido", html)
        self.assertIn("INTERVALO FIJO QA", html)
        self.assertNotIn("Traceback", html)
        self.assertEqual(self.appointment_snapshot(), appointments)
        self.assertEqual(self.clinical_snapshot(), clinical)
        self.assertEqual(list(TipoRecordatorioTratamiento.objects.order_by("pk").values()), types)
        self.seed.assert_not_called()
        self.sync.assert_not_called()

    def test_new_scheduling_rejects_client_overrides_and_mixed_legacy_payloads(self):
        count, clinical = CitaClinica.objects.count(), self.clinical_snapshot()
        overrides = (
            {"tratamiento[]": ["FORGED TREATMENT QA"]}, {"fecha[]": ["2030-01-01"]},
            {"months": "12"}, {"days": "15"}, {"plazo": "m12"}, {"recomendacion[]": ["12 meses"]},
            {"empresa": str(self.empresas[1].pk)}, {"paciente": str(self.otro.pk)},
            {"diagnostico": "NEVER SAVE QA"}, {"tipo_recordatorio": "builtin:4"},
        )
        for extra in overrides:
            with self.subTest(extra=extra):
                response = self.client.post(self.url(), self.schedule_payload(**extra))
                self.assertEqual(response.status_code, 400)
        legacy_payload = legacy.SpecialtyReminderTests.payload(self)
        legacy_payload["fecha_atencion"] = self.BASE
        self.assertEqual(self.client.post(self.url(), legacy_payload).status_code, 400)
        for field in ("fecha_atencion", "csrfmiddlewaretoken"):
            payload = self.schedule_payload(csrfmiddlewaretoken="FIRST-QA")
            raw = urlencode(payload, doseq=True) + "&" + urlencode({field: payload[field]})
            response = self.client.post(self.url(), raw, content_type="application/x-www-form-urlencoded")
            self.assertEqual(response.status_code, 400)
        self.assertEqual(CitaClinica.objects.count(), count)
        self.assertEqual(self.clinical_snapshot(), clinical)
        self.sync.assert_not_called()

    def test_unknown_foreign_and_inactive_types_cannot_be_scheduled(self):
        foreign, _ = self.create_type(empresa=self.empresas[1], nombre="PRIVATE FOREIGN TYPE QA")
        inactive, _ = self.create_type(nombre="PRIVATE INACTIVE TYPE QA")
        TipoRecordatorioTratamiento.objects.filter(pk=inactive.pk).update(activo=False)
        count = CitaClinica.objects.count()
        for key in ("builtin:24", "custom:999999999", f"custom:{foreign.pk}", f"custom:{inactive.pk}"):
            with self.subTest(key=key):
                response = self.client.post(self.url(), self.schedule_payload(key))
                self.assertEqual(response.status_code, 400)
                self.assertNotIn("PRIVATE FOREIGN TYPE QA", self.html(response))
                self.assertNotIn("PRIVATE INACTIVE TYPE QA", self.html(response))
        self.assertEqual(CitaClinica.objects.count(), count)
        self.sync.assert_not_called()

    def test_new_mode_keeps_professional_company_and_activity_validation(self):
        count = CitaClinica.objects.count()
        for profesional in (self.profesionales[1], self.inactivo):
            response = self.client.post(self.url(), self.schedule_payload(**{"profesional[]": [str(profesional.pk)]}))
            self.assertEqual(response.status_code, 400)
        self.assertEqual(CitaClinica.objects.count(), count)
        self.sync.assert_not_called()

    def test_invalid_type_in_a_batch_keeps_selected_rows_and_creates_no_appointments(self):
        count = CitaClinica.objects.count()
        data = self.schedule_payload(**{
            "tipo_recordatorio[]": ["builtin:0", "builtin:24"], "hora[]": ["09:00", "03:15"],
            "periodo[]": ["AM", "PM"], "profesional[]": [str(self.profesional.pk), ""],
            "nota[]": ["FIRST PENDING TYPE QA", "SECOND PENDING TYPE QA"],
        })
        response = self.client.post(self.url(), data)
        self.assertEqual(response.status_code, 400)
        html = self.html(response)
        self.assertIn("FIRST PENDING TYPE QA", html)
        self.assertIn("SECOND PENDING TYPE QA", html)
        controls = next(form["controls"] for form in legacy._ReminderMarkup(html).forms if "hora[]" in form["fields"])
        self.assertEqual([control.get("value") for control in controls if control.get("name") == "tipo_recordatorio[]"],
                         ["builtin:0", "builtin:24"])
        self.assertEqual(CitaClinica.objects.count(), count)
        self.sync.assert_not_called()

    def test_optional_new_row_arrays_can_be_omitted_but_misaligned_batches_are_rejected(self):
        payload = self.schedule_payload()
        del payload["profesional[]"], payload["nota[]"]
        response = self.client.post(self.url(), payload)
        self.assertEqual(response.status_code, 201)
        self.assertIsNone(CitaClinica.objects.latest("pk").profesional_id)
        count = CitaClinica.objects.count()
        malformed = (
            self.schedule_payload(**{"tipo_recordatorio[]": []}),
            self.schedule_payload(**{"tipo_recordatorio[]": ["builtin:0", "builtin:4"]}),
            self.schedule_payload(**{"hora[]": []}),
            self.schedule_payload(**{"profesional[]": ["", ""]}),
            self.schedule_payload(**{"nota[]": ["FIRST QA", "SECOND QA"]}),
            self.schedule_payload(**{"tipo_recordatorio[]": ["builtin:0"] * 41,
                "hora[]": ["09:00"] * 41, "periodo[]": ["AM"] * 41,
                "profesional[]": [""] * 41, "nota[]": [""] * 41}),
        )
        for payload in malformed:
            with self.subTest(fields=payload):
                self.assertEqual(self.client.post(self.url(), payload).status_code, 400)
        self.assertEqual(CitaClinica.objects.count(), count)
        self.sync.assert_called_once()

    def test_no_agendar_patient_can_create_a_company_type_but_cannot_schedule(self):
        Paciente.objects.filter(pk=self.paciente.pk).update(no_agendar=True, motivo_no_agendar="PRIVATE REASON QA")
        self.client.force_login(self.staff)
        appointments, clinical = self.appointment_snapshot(), self.clinical_snapshot()
        response = self.client.post(self.url(), self.create_payload())
        self.assertEqual(response.status_code, 201)
        html = self.html(response)
        self.assertNotIn("PRIVATE REASON QA", html)
        self.assertIn("NO AGENDAR", html)
        self.assertTrue(any("nombre" in form["fields"] for form in legacy._ReminderMarkup(html).forms))
        self.assertEqual(TipoRecordatorioTratamiento.objects.filter(empresa=self.empresa).count(), 1)
        response = self.client.post(self.url(), self.schedule_payload())
        self.assertEqual(response.status_code, 403)
        self.assertIn("NO AGENDAR", self.html(response))
        self.assertNotIn("PRIVATE REASON QA", self.html(response))
        self.assertEqual(self.appointment_snapshot(), appointments)
        self.assertEqual(self.clinical_snapshot(), clinical)
        self.sync.assert_not_called()

    def test_both_new_post_actions_keep_private_specialty_and_company_authorization(self):
        appointments = self.appointment_snapshot()
        for actor, tipo, empresa, paciente in (
            (self.denied, "capilar", self.empresa, self.paciente),
            (self.staff, "medicina_estetica", self.empresa, self.paciente),
            (self.denied, "enfermeria", self.empresa, self.paciente),
            (self.staff, "capilar", self.empresas[1], self.pacientes[1]),
        ):
            self.client.force_login(actor)
            for data in (self.create_payload(), self.schedule_payload()):
                with self.subTest(actor=actor.pk, tipo=tipo, fields=list(data)):
                    response = self.client.post(self.url(empresa=empresa, paciente=paciente, tipo=tipo), data)
                    self.assertIn(response.status_code, (302, 403))
        self.client.force_login(self.owner)
        for data in (self.create_payload(), self.schedule_payload()):
            self.assertEqual(self.client.post(self.url(paciente=self.pacientes[1]), data).status_code, 404)
        self.assertFalse(TipoRecordatorioTratamiento.objects.exists())
        self.assertEqual(self.appointment_snapshot(), appointments)
        self.sync.assert_not_called()

    def test_read_only_clinical_role_cannot_create_types_or_schedule(self):
        RolSistema.objects.filter(pk=self.rol.pk).update(solo_lectura_clinica=True)
        self.client.force_login(self.staff)
        appointments = self.appointment_snapshot()
        for payload in (self.create_payload(), self.schedule_payload()):
            response = self.client.post(self.url(), payload)
            self.assertIn(response.status_code, (302, 403))
        self.assertFalse(TipoRecordatorioTratamiento.objects.exists())
        self.assertEqual(self.appointment_snapshot(), appointments)
        self.sync.assert_not_called()

    def test_csrf_is_required_for_type_creation_and_new_calendar_scheduling(self):
        protected = Client(enforce_csrf_checks=True)
        protected.force_login(self.owner)
        count, clinical = CitaClinica.objects.count(), self.clinical_snapshot()
        # The configured failure view redirects to login; Django's ordinary
        # forbidden response is also supported by the existing reminder suite.
        for payload in (self.create_payload(), self.schedule_payload()):
            denied = protected.post(self.url(), payload)
            self.assertIn(denied.status_code, (302, 403))
            if denied.status_code == 302:
                self.assertEqual(denied.url, reverse("empresa_login", args=[self.empresa.slug]))
        self.assertFalse(TipoRecordatorioTratamiento.objects.exists())
        self.assertEqual(CitaClinica.objects.count(), count)
        self.assertEqual(self.clinical_snapshot(), clinical)
        self.sync.assert_not_called()
        response = protected.get(self.url())
        self.assertEqual(response.status_code, 200)
        token = protected.cookies[settings.CSRF_COOKIE_NAME].value
        response = protected.post(self.url(), self.create_payload(csrfmiddlewaretoken=token))
        self.assertEqual(response.status_code, 201)
        response = protected.post(self.url(), self.schedule_payload(csrfmiddlewaretoken=token))
        self.assertEqual(response.status_code, 201)
        self.assertEqual(CitaClinica.objects.count(), count + 1)
        self.sync.assert_called_once()

