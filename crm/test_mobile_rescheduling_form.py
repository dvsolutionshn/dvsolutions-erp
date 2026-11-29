"""Small, synthetic unit checks for the mobile start/end adapter only.

No models are saved. Route permissions, synchronization and notification
transports are covered independently in test_mobile_rescheduling.
"""

from contextlib import contextmanager
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

from django import forms
from django.test import TestCase, override_settings
from django.utils import timezone

from .forms import CitaClienteForm
from .mobile_rescheduling import EMPRESAS_REAGENDADO_APP, ReagendarCitaAppForm, rango_reagendable_cita


@override_settings(TIME_ZONE="America/Tegucigalpa", USE_TZ=True)
class MobileReschedulingFormTests(TestCase):
    SLUGS = ("hospital_mia", "medical_spa", "luque_aestetic", "serviciosmedicos")

    def appointment(self, slug="hospital_mia", **changes):
        values = {
            "pk": 123, "empresa": SimpleNamespace(slug=slug),
            "fecha_hora": timezone.make_aware(datetime(2026, 11, 29, 10)),
            "duracion_minutos": 45, "cirugia_fin_estimada": None,
            "servicio_clinico": SimpleNamespace(duracion_minutos=60, nombre="Consulta QA", categoria="consulta"),
            "profesional_salud": SimpleNamespace(pk=456),
        }
        values.update(changes)
        return SimpleNamespace(**values)

    @contextmanager
    def isolated_rules(self, form, *, availability_error=None, capacity=False, capacity_error=None, overlap_error=None):
        # Date/helper tests never ask a live database about other appointments.
        with patch.object(form, "_validar_disponibilidad_profesional", side_effect=availability_error) as availability, \
                patch.object(form, "_validar_capacidad_recurso", return_value=capacity, side_effect=capacity_error) as resource, \
                patch.object(form, "_validar_traslapes_agenda_extendida", side_effect=overlap_error) as overlap:
            yield SimpleNamespace(availability=availability, capacity=resource, overlap=overlap)

    def test_original_rule_aliases_and_constructor_have_no_catalog_side_effects(self):
        self.assertEqual(set(EMPRESAS_REAGENDADO_APP), set(self.SLUGS))
        for name in ("_recurso_capacidad_servicio", "_rango_bloqueado_cita",
                     "_validar_disponibilidad_profesional", "_validar_capacidad_recurso",
                     "_validar_traslapes_agenda_extendida", "CAPACIDAD_RECURSOS_AGENDA"):
            self.assertIs(getattr(ReagendarCitaAppForm, name), getattr(CitaClienteForm, name))
        with patch.object(CitaClienteForm, "__init__", side_effect=AssertionError("Catalog initializer must not run")):
            for slug in self.SLUGS:
                cita = self.appointment(slug)
                with self.subTest(company=slug), self.assertNumQueries(0):
                    form = ReagendarCitaAppForm(cita=cita)
                    self.assertIs(form.instance, cita)
                    self.assertEqual(set(form.fields), {"nueva_fecha_hora", "nueva_fecha_hora_fin"})
                    self.assertEqual(form.cirugia_extendida_activa, slug in CitaClienteForm.EMPRESAS_CIRUGIA_EXTENDIDA)
                    self.assertEqual(form.initial["nueva_fecha_hora"], cita.fecha_hora)
                    self.assertEqual(form.initial["nueva_fecha_hora_fin"], cita.fecha_hora + timedelta(minutes=45))
                    self.assertTrue(timezone.is_aware(form.initial["nueva_fecha_hora_fin"]))
                    for field in form.fields.values():
                        self.assertTrue(field.required)
                        self.assertEqual(field.widget.input_type, "datetime-local")
                        self.assertEqual(field.widget.attrs["step"], 60)

    def test_local_midnight_noon_pm_past_and_future_intervals_remain_editable(self):
        for slug in self.SLUGS:
            for day in ("2010-01-02", "2030-01-02"):
                for start, end, minutes in (("00:15", "01:15", 60), ("11:45", "12:15", 30),
                                             ("12:00", "13:30", 90), ("23:00", "23:45", 45)):
                    with self.subTest(company=slug, day=day, start=start, end=end):
                        form = ReagendarCitaAppForm({"nueva_fecha_hora": f"{day}T{start}",
                                                    "nueva_fecha_hora_fin": f"{day}T{end}"}, cita=self.appointment(slug))
                        with self.isolated_rules(form), self.assertNumQueries(0):
                            self.assertTrue(form.is_valid(), form.errors.as_json())
                        self.assertEqual(form.cleaned_data["duracion_minutos"], minutes)
                        for field, value in (("nueva_fecha_hora", start), ("nueva_fecha_hora_fin", end)):
                            self.assertTrue(timezone.is_aware(form.cleaned_data[field]))
                            self.assertEqual(timezone.localtime(form.cleaned_data[field]).strftime("%Y-%m-%dT%H:%M"), f"{day}T{value}")

    def test_invalid_empty_equal_backward_overnight_and_fractional_intervals_do_not_query_rules(self):
        cases = (
            ("", "2030-01-02T11:00", "nueva_fecha_hora"),
            ("not-a-date", "2030-01-02T11:00", "nueva_fecha_hora"),
            ("2030-01-02T10:00", "", "nueva_fecha_hora_fin"),
            ("2030-01-02T10:00", "not-a-date", "nueva_fecha_hora_fin"),
            ("2030-01-02T10:00", "2030-01-02T10:00", "nueva_fecha_hora_fin"),
            ("2030-01-02T10:00", "2030-01-02T09:00", "nueva_fecha_hora_fin"),
            ("2030-01-02T23:30", "2030-01-03T00:30", "nueva_fecha_hora_fin"),
            ("2030-01-02T10:00:30", "2030-01-02T11:00", "nueva_fecha_hora"),
            ("2030-01-02T10:00", "2030-01-02T11:00:30", "nueva_fecha_hora_fin"),
            ("2030-01-02T10:00", "2030-01-02T11:00:00.000001", "nueva_fecha_hora_fin"),
        )
        for slug in self.SLUGS:
            for start, end, invalid in cases:
                with self.subTest(company=slug, start=start, end=end):
                    form = ReagendarCitaAppForm({"nueva_fecha_hora": start, "nueva_fecha_hora_fin": end},
                                               cita=self.appointment(slug))
                    with self.isolated_rules(form) as rules, self.assertNumQueries(0):
                        self.assertFalse(form.is_valid())
                        self.assertIn(invalid, form.errors)
                        for rule in (rules.availability, rules.capacity, rules.overlap):
                            rule.assert_not_called()

    def test_missing_legacy_end_moves_previous_effective_duration_not_service_default(self):
        for slug in self.SLUGS:
            with self.subTest(company=slug):
                cita = self.appointment(slug)
                cita.cirugia_fin_estimada = cita.fecha_hora + timedelta(minutes=105)
                previous = dict(vars(cita))
                form = ReagendarCitaAppForm({"nueva_fecha_hora": "2030-01-02T13:30"}, cita=cita)
                self.assertFalse(form.fields["nueva_fecha_hora_fin"].required)
                with self.isolated_rules(form), self.assertNumQueries(0):
                    self.assertTrue(form.is_valid(), form.errors.as_json())
                self.assertEqual(form.cleaned_data["duracion_minutos"], 105)
                self.assertEqual(timezone.localtime(form.cleaned_data["nueva_fecha_hora_fin"]).strftime("%H:%M"), "15:15")
                self.assertEqual(vars(cita), previous)

    def test_stale_legacy_end_falls_back_in_memory_without_rewriting_the_appointment(self):
        for slug in self.SLUGS:
            for duration, service, expected in ((45, SimpleNamespace(duracion_minutos=60), 45),
                                                 (0, SimpleNamespace(duracion_minutos=90), 90), (0, None, 30)):
                with self.subTest(company=slug, duration=duration, expected=expected):
                    cita = self.appointment(slug, duracion_minutos=duration, servicio_clinico=service)
                    cita.cirugia_fin_estimada = cita.fecha_hora - timedelta(days=1)
                    previous = dict(vars(cita))
                    with self.assertNumQueries(0):
                        inicio, fin = rango_reagendable_cita(cita)
                        self.assertEqual(fin - inicio, timedelta(minutes=expected))
                    form = ReagendarCitaAppForm({"nueva_fecha_hora": "2030-01-02T10:00"}, cita=cita)
                    with self.isolated_rules(form), self.assertNumQueries(0):
                        self.assertTrue(form.is_valid(), form.errors.as_json())
                    self.assertEqual(form.cleaned_data["duracion_minutos"], expected)
                    self.assertEqual(vars(cita), previous)

    def test_explicit_end_only_calculates_individual_duration_and_never_saves_global_service(self):
        for slug in self.SLUGS:
            with self.subTest(company=slug):
                cita = self.appointment(slug)
                previous, service_before = dict(vars(cita)), dict(vars(cita.servicio_clinico))
                form = ReagendarCitaAppForm({"nueva_fecha_hora": "2030-01-02T10:00",
                                            "nueva_fecha_hora_fin": "2030-01-02T11:15"}, cita=cita)
                with self.isolated_rules(form), self.assertNumQueries(0):
                    self.assertTrue(form.is_valid(), form.errors.as_json())
                self.assertEqual(form.cleaned_data["duracion_minutos"], 75)
                self.assertEqual(vars(cita), previous)
                self.assertEqual(vars(cita.servicio_clinico), service_before)
                self.assertFalse(hasattr(form, "save"))

    def test_shared_rule_failures_stop_cleanly_and_do_not_disclose_other_patient_names(self):
        private_error = forms.ValidationError("PRIVATE-OTHER-PATIENT-QA")
        for slug in self.SLUGS:
            for failed in ("availability", "capacity", "overlap"):
                with self.subTest(company=slug, failed=failed):
                    form = ReagendarCitaAppForm({"nueva_fecha_hora": "2030-01-02T10:00",
                                                "nueva_fecha_hora_fin": "2030-01-02T11:00"}, cita=self.appointment(slug))
                    options = {failed + "_error": private_error}
                    with self.isolated_rules(form, **options) as rules, self.assertNumQueries(0):
                        self.assertFalse(form.is_valid())
                    self.assertNotIn("PRIVATE-OTHER-PATIENT-QA", form.errors.as_json())
                    self.assertTrue(form.non_field_errors())
                    rules.availability.assert_called_once()
                    if failed == "availability":
                        rules.capacity.assert_not_called()
                        rules.overlap.assert_not_called()
                    elif failed == "capacity":
                        rules.capacity.assert_called_once()
                        rules.overlap.assert_not_called()
                    else:
                        rules.capacity.assert_called_once()
                        rules.overlap.assert_called_once()

    def test_capacity_resource_branch_preserves_original_validation_arguments(self):
        for slug in self.SLUGS:
            for capacity in (False, True):
                with self.subTest(company=slug, resource=capacity):
                    cita = self.appointment(slug)
                    form = ReagendarCitaAppForm({"nueva_fecha_hora": "2030-01-02T10:00",
                                                "nueva_fecha_hora_fin": "2030-01-02T11:00"}, cita=cita)
                    with self.isolated_rules(form, capacity=capacity) as rules, self.assertNumQueries(0):
                        self.assertTrue(form.is_valid(), form.errors.as_json())
                    inicio, fin = form.cleaned_data["nueva_fecha_hora"], form.cleaned_data["nueva_fecha_hora_fin"]
                    rules.availability.assert_called_once_with(inicio, fin, cita.profesional_salud)
                    rules.capacity.assert_called_once_with(inicio, fin, cita.servicio_clinico)
                    if capacity:
                        rules.overlap.assert_not_called()
                    else:
                        rules.overlap.assert_called_once_with(inicio, fin, cita.profesional_salud)
