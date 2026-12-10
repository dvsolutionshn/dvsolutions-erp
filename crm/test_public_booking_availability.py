"""Synthetic availability and shared-writer guard tests; no messaging or network."""
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest import skipUnless
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.db import DatabaseError, connection
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from core.models import Empresa
from clinica.models import CitaClinica, Paciente, ProfesionalSalud, ServicioClinico
from .models import BloqueoDisponibilidadMedica, CitaCliente
from .public_booking_availability import (
    PublicBookingUnavailable, appointment_duration, booking_lock,
    clinical_mirror_matches, get_public_available_days, guard_clinical_booking_write,
    public_booking_is_configured, validate_public_slot, validate_public_booking_configuration,
)


HOURS = {"weekdays": {str(day): [["08:00", "12:00"], ["13:00", "16:00"]] for day in range(5)},
         "horizon_days": 14, "step_minutes": 15}


@override_settings(HOSPITAL_MIA_PUBLIC_BOOKING_HOURS=HOURS)
class PublicBookingAvailabilityTests(TestCase):
    def setUp(self):
        self.now = timezone.make_aware(datetime(2026, 12, 14, 8, 5))  # Monday
        clock = patch("django.utils.timezone.now", return_value=self.now)
        clock.start()
        self.addCleanup(clock.stop)
        self.company = Empresa.objects.create(nombre="Hospital QA", slug="hospital_mia", rtn="QA-PUBLIC-A")
        self.other = Empresa.objects.create(nombre="Otra QA", slug="otra_agenda", rtn="QA-PUBLIC-B")
        self.provider = ProfesionalSalud.objects.create(empresa=self.company, nombre="Profesional QA")
        self.second_provider = ProfesionalSalud.objects.create(empresa=self.company, nombre="Otro profesional QA")
        self.service = ServicioClinico.objects.create(
            empresa=self.company, nombre="Consulta QA", categoria="consulta", duracion_minutos=60,
        )
        self.original = self.appointment(self.now.replace(hour=15, minute=0) + timedelta(days=4))
        network = patch("crm.services.urlopen", side_effect=AssertionError("Unexpected network request"))
        network.start()
        self.addCleanup(network.stop)

    def appointment(self, start, *, company=None, provider=None, service=None, **kwargs):
        return CitaCliente.objects.create(
            empresa=company or self.company, profesional_salud=provider or self.provider,
            servicio_clinico=service or self.service, titulo="Cita sintética", fecha_hora=start,
            duracion_minutos=60, **kwargs,
        )

    def test_first_three_open_days_skip_blocks_busy_lunch_and_past(self):
        occupied = self.now.replace(hour=9, minute=15)
        self.appointment(occupied)
        blocked_day = (self.now + timedelta(days=1)).date()
        BloqueoDisponibilidadMedica.objects.create(
            empresa=self.company, profesional=self.provider, fecha=blocked_day,
            fecha_fin=blocked_day, dia_completo=True,
        )
        before = list(CitaCliente.objects.order_by("pk").values())
        days = get_public_available_days(self.original, self.now)
        self.assertEqual([item["date"].isoformat() for item in days], ["2026-12-14", "2026-12-16", "2026-12-17"])
        monday = days[0]["slots"]
        self.assertIn(self.now.replace(hour=8, minute=15), monday)  # ends exactly at busy start
        self.assertNotIn(self.now.replace(hour=8, minute=30), monday)
        self.assertNotIn(self.now.replace(hour=9, minute=0), monday)
        self.assertIn(self.now.replace(hour=10, minute=15), monday)  # starts at busy end
        self.assertNotIn(self.now.replace(hour=11, minute=15), monday)  # would enter lunch
        self.assertTrue(all(slot > self.now for day in days for slot in day["slots"]))
        self.assertTrue(all(set(day) == {"date", "slots"} for day in days))
        self.assertEqual(list(CitaCliente.objects.order_by("pk").values()), before)

    def test_missing_invalid_or_empty_opening_hours_fail_closed(self):
        for hours in (None, {}, {"weekdays": {"0": []}}, {"weekdays": {"0": [["17:00", "08:00"]]}},
                      {"weekdays": {"8": [["08:00", "12:00"]]}}, "not json"):
            with self.subTest(hours=hours), override_settings(HOSPITAL_MIA_PUBLIC_BOOKING_HOURS=hours):
                self.assertFalse(public_booking_is_configured(self.original))
                with self.assertRaises(PublicBookingUnavailable):
                    get_public_available_days(self.original, self.now)

    def test_configuration_activation_check_is_read_only_and_needs_a_real_provider(self):
        before = CitaCliente.objects.count()
        result = validate_public_booking_configuration(self.company)
        self.assertIn(self.provider.pk, result["configured_professional_ids"])
        self.assertTrue(result["opening_hours_validated"])
        self.assertEqual(CitaCliente.objects.count(), before)
        with override_settings(HOSPITAL_MIA_PUBLIC_BOOKING_HOURS={}):
            with self.assertRaises(PublicBookingUnavailable):
                validate_public_booking_configuration(self.company)

    def test_professional_hours_intersect_clinic_and_skip_closed_weekend(self):
        hours = {"weekdays": HOURS["weekdays"], "professionals": {
            str(self.provider.pk): {"weekdays": {str(day): [["10:00", "11:00"]] for day in range(5)}}}}
        friday_afternoon = self.now.replace(hour=15, minute=30) + timedelta(days=4)
        self.original.fecha_hora = self.now + timedelta(days=12)
        self.original.save(update_fields=["fecha_hora"])
        with override_settings(HOSPITAL_MIA_PUBLIC_BOOKING_HOURS=hours):
            days = get_public_available_days(self.original, friday_afternoon)
        self.assertEqual([day["date"].weekday() for day in days], [0, 1, 2])
        self.assertTrue(all(len(day["slots"]) == 1 and day["slots"][0].hour == 10 for day in days))

    def test_extended_cross_midnight_appointment_occupies_next_day(self):
        start = self.now.replace(hour=23, minute=30) - timedelta(days=1)
        self.appointment(start, cirugia_fin_estimada=self.now.replace(hour=9, minute=0))
        days = get_public_available_days(self.original, self.now)
        self.assertNotIn(self.now.replace(hour=8, minute=15), days[0]["slots"])
        self.assertIn(self.now.replace(hour=9, minute=0), days[0]["slots"])
        self.original.cirugia_fin_estimada = self.original.fecha_hora + timedelta(minutes=95)
        self.assertEqual(appointment_duration(self.original), timedelta(minutes=95))

    def test_live_slot_revalidation_rejects_stale_selection_and_fourth_day(self):
        days = get_public_available_days(self.original, self.now)
        chosen = days[0]["slots"][0]
        validate_public_slot(self.original, chosen, self.now)
        self.appointment(chosen)
        with self.assertRaises(ValidationError):
            validate_public_slot(self.original, chosen, self.now)
        with self.assertRaises(ValidationError):
            validate_public_slot(self.original, self.now.replace(hour=10, minute=0) + timedelta(days=3), self.now)

    def test_other_company_and_other_professional_consultation_do_not_block(self):
        start = self.now.replace(hour=9, minute=0)
        other_provider = ProfesionalSalud.objects.create(empresa=self.other, nombre="Profesional externo QA")
        other_service = ServicioClinico.objects.create(empresa=self.other, nombre="Consulta externa QA")
        self.appointment(start, company=self.other, provider=other_provider, service=other_service)
        self.appointment(start, provider=self.second_provider)
        self.assertIn(start, get_public_available_days(self.original, self.now)[0]["slots"])

    def test_staff_save_revalidates_against_overlap_and_unavailability(self):
        start = self.now.replace(hour=9, minute=0)
        first = self.appointment(start)
        with self.assertRaises(ValidationError):
            self.appointment(start + timedelta(minutes=30))
        self.appointment(start + timedelta(hours=1))
        blocked_day = (self.now + timedelta(days=2)).date()
        BloqueoDisponibilidadMedica.objects.create(
            empresa=self.company, profesional=self.provider, fecha=blocked_day,
            fecha_fin=blocked_day, dia_completo=True,
        )
        first.fecha_hora = start + timedelta(days=2)
        with self.assertRaises(ValidationError):
            first.save(update_fields=["fecha_hora"])
        first.refresh_from_db()
        self.assertEqual(first.fecha_hora, start)

    def test_existing_parallel_resource_capacity_preserved_and_public_slot_strict(self):
        therapy = ServicioClinico.objects.create(
            empresa=self.company, nombre="Terapias QA", categoria="tratamiento", duracion_minutos=60)
        start = self.now.replace(hour=9, minute=0)
        for _ in range(3):
            self.appointment(start, service=therapy)
        with self.assertRaises(ValidationError):
            self.appointment(start, service=therapy)
        strict_start = start + timedelta(hours=2)
        strict = self.appointment(strict_start, service=therapy, reprogramada_publicamente=True)
        with self.assertRaises(ValidationError):
            self.appointment(strict_start, service=therapy)
        strict.reprogramada_publicamente = False
        strict.observacion = "Solo una nota"
        strict.save()
        strict.refresh_from_db()
        self.assertTrue(strict.reprogramada_publicamente)

    def test_two_preloaded_staff_objects_cannot_take_same_empty_slot(self):
        first = CitaCliente(empresa=self.company, profesional_salud=self.provider,
            servicio_clinico=self.service, titulo="Reserva pública QA", duracion_minutos=60,
            fecha_hora=self.now.replace(hour=9, minute=0), reprogramada_publicamente=True)
        stale = CitaCliente(empresa=self.company, profesional_salud=self.provider,
            servicio_clinico=self.service, titulo="Formulario previo QA", duracion_minutos=60,
            fecha_hora=first.fecha_hora)
        with booking_lock(self.company.pk):
            first.save()
        with self.assertRaises(ValidationError):
            stale.save()
        self.assertEqual(CitaCliente.objects.filter(fecha_hora=first.fecha_hora).count(), 1)

    def test_status_or_notes_do_not_revalidate_legacy_conflicts(self):
        start = self.now.replace(hour=9, minute=0)
        first = self.appointment(start)
        # Simulate an imported historical schedule, bypassing normal save deliberately.
        imported = CitaCliente(empresa=self.company, profesional_salud=self.provider,
            servicio_clinico=self.service, titulo="Importada QA", fecha_hora=start, duracion_minutos=60)
        CitaCliente.objects.bulk_create([imported])
        first.estado = "confirmada"
        first.observacion = "Confirmación sin cambio de horario"
        first.save(update_fields=["estado", "observacion"])
        self.assertEqual(CitaCliente.objects.get(pk=first.pk).estado, "confirmada")

    def test_monotonic_revision_prevents_schedule_and_state_reversal_resurrection(self):
        original_start = self.original.fecha_hora
        self.assertEqual(self.original.gestion_publica_revision, 0)
        self.original.observacion = "Una nota"
        self.original.estado = "confirmada"
        self.original.save(update_fields=["observacion", "estado"])
        self.original.refresh_from_db()
        self.assertEqual(self.original.gestion_publica_revision, 0)
        self.original.fecha_hora += timedelta(days=1)
        self.original.save(update_fields=["fecha_hora"])
        self.original.refresh_from_db()
        self.assertEqual(self.original.gestion_publica_revision, 1)
        self.original.fecha_hora = original_start
        self.original.save(update_fields=["fecha_hora"])
        self.original.refresh_from_db()
        self.assertEqual(self.original.gestion_publica_revision, 2)
        self.original.estado = "cancelada"
        self.original.save(update_fields=["estado"])
        self.original.estado = "pendiente"
        self.original.save(update_fields=["estado"])
        self.original.refresh_from_db()
        self.assertEqual(self.original.gestion_publica_revision, 4)
        self.original.gestion_publica_revision = 0
        self.original.observacion = "Una nota de un objeto anterior"
        self.original.save()
        self.original.refresh_from_db()
        self.assertEqual(self.original.gestion_publica_revision, 4)

    def test_hospital_appointment_cannot_change_to_another_company(self):
        self.original.empresa = self.other
        with self.assertRaises(ValidationError):
            self.original.save(update_fields=["empresa"])
        self.original.refresh_from_db()
        self.assertEqual(self.original.empresa_id, self.company.pk)

    def test_preloaded_status_only_save_keeps_current_schedule_for_followup_sync(self):
        stale = CitaCliente.objects.get(pk=self.original.pk)
        current = CitaCliente.objects.get(pk=self.original.pk)
        new_start = current.fecha_hora + timedelta(days=1)
        current.fecha_hora = new_start
        current.reprogramada_publicamente = True
        current.save(update_fields=["fecha_hora", "reprogramada_publicamente"])
        stale.estado = "confirmada"
        stale.save(update_fields=["estado"])
        self.assertEqual(stale.fecha_hora, new_start)
        self.assertTrue(stale.reprogramada_publicamente)
        self.assertEqual(stale.gestion_publica_revision, current.gestion_publica_revision)

    def test_creating_clinical_mirror_excludes_verified_crm_origin(self):
        from facturacion.services_clientes_compartidos import suspender_sincronizacion_clientes_compartidos
        with suspender_sincronizacion_clientes_compartidos():
            patient = Paciente.objects.create(empresa=self.company, nombre="Paciente espejo QA", identidad="QA-PUBLIC-002")
        self.original.paciente = patient
        self.original.save(update_fields=["paciente"])
        for attribute in ("_crm_agenda_origin_id", "_cita_agenda_origen_id"):
            with self.subTest(attribute=attribute):
                clinical = CitaClinica(empresa=self.company, paciente=patient, profesional=self.provider,
                    servicio=self.service, fecha_hora=self.original.fecha_hora, motivo="Consulta sintética")
                setattr(clinical, attribute, self.original.pk)
                with guard_clinical_booking_write(clinical):
                    clinical.save()
                self.assertIsNotNone(clinical.pk)
                clinical.delete()

    def test_divergent_clinical_mirror_occupies_actual_slot_before_crm_sync(self):
        from facturacion.services_clientes_compartidos import suspender_sincronizacion_clientes_compartidos
        with suspender_sincronizacion_clientes_compartidos():
            patient = Paciente.objects.create(empresa=self.company, nombre="Paciente espejo móvil QA", identidad="QA-PUBLIC-003")
        original_start = self.now.replace(hour=9, minute=0)
        clinical = CitaClinica.objects.create(empresa=self.company, paciente=patient,
            profesional=self.provider, servicio=self.service, fecha_hora=original_start, motivo="Consulta sintética")
        mirrored = self.appointment(original_start, paciente=patient, cita_clinica=clinical)
        mirrored.duracion_minutos = 90
        mirrored.save(update_fields=["duracion_minutos"])
        new_start = self.now.replace(hour=13, minute=0)
        clinical.fecha_hora = new_start
        clinical.save(update_fields=["fecha_hora"])
        mirrored.refresh_from_db()
        self.assertEqual(mirrored.fecha_hora, original_start)
        self.assertGreater(mirrored.gestion_publica_revision, 0)
        self.assertFalse(clinical_mirror_matches(mirrored))
        self.assertFalse(public_booking_is_configured(mirrored))
        available = get_public_available_days(self.original, self.now)[0]["slots"]
        self.assertNotIn(new_start, available)
        self.assertNotIn(new_start + timedelta(minutes=15), available)
        self.assertNotIn(new_start + timedelta(minutes=60), available)
        with self.assertRaises(ValidationError):
            self.appointment(new_start)
        with self.assertRaises(ValidationError):
            self.appointment(new_start + timedelta(minutes=60))

    def test_staff_can_book_after_saved_end_of_synced_consultation(self):
        from facturacion.services_clientes_compartidos import suspender_sincronizacion_clientes_compartidos
        from .forms import CitaClienteForm
        from .views import _guardar_cita_formulario, _sincronizar_cita_clinica

        self.company.tipo_solucion = "clinica"
        self.company.save(update_fields=["tipo_solucion"])
        with suspender_sincronizacion_clientes_compartidos():
            patients = [Paciente.objects.create(
                empresa=self.company, nombre=f"Paciente QA {index}",
                expediente_codigo=f"QA-END-{index}", identidad=f"QA-SAVED-END-{index}",
            ) for index in range(3)]

        start = timezone.make_aware(datetime(2026, 12, 18, 14, 0))
        earlier = self.appointment(start, paciente=patients[0], cirugia_fin_estimada=start + timedelta(minutes=15))
        simultaneous = self.appointment(start, paciente=patients[1], provider=self.second_provider)
        _sincronizar_cita_clinica(earlier)
        _sincronizar_cita_clinica(simultaneous)

        data = {
            "paciente": patients[2].pk, "servicio_clinico": self.service.pk,
            "fecha_cita": "2026-12-18", "hora_cita": "02:30", "periodo_cita": "PM",
            "cirugia_hora_fin": "02:45", "cirugia_periodo_fin": "PM", "estado": "pendiente",
        }
        other_provider = CitaClienteForm({**data, "profesional_salud": self.second_provider.pk}, empresa=self.company)
        self.assertFalse(other_provider.is_valid())
        self.assertIn("Ese horario se cruza", other_provider.errors.as_text())

        form = CitaClienteForm({**data, "profesional_salud": self.provider.pk}, empresa=self.company)
        self.assertTrue(form.is_valid(), form.errors.as_text())
        with patch("crm.views._programar_whatsapp_cita"):
            appointment, _ = _guardar_cita_formulario(SimpleNamespace(user=None), self.company, form)
        appointment.refresh_from_db()
        self.assertEqual(appointment.fecha_hora, start + timedelta(minutes=30))
        self.assertEqual(appointment.cirugia_fin_estimada, start + timedelta(minutes=45))
        self.assertTrue(clinical_mirror_matches(appointment))

    def test_consistent_clinical_mirror_is_counted_once_for_shared_resource(self):
        from facturacion.services_clientes_compartidos import suspender_sincronizacion_clientes_compartidos
        with suspender_sincronizacion_clientes_compartidos():
            patient = Paciente.objects.create(empresa=self.company, nombre="Paciente capacidad QA", identidad="QA-PUBLIC-004")
        therapy = ServicioClinico.objects.create(
            empresa=self.company, nombre="Terapias espejo QA", categoria="tratamiento", duracion_minutos=60)
        start = self.now.replace(hour=9, minute=0)
        clinical = CitaClinica.objects.create(empresa=self.company, paciente=patient,
            profesional=self.second_provider, servicio=therapy, fecha_hora=start, motivo="Terapia sintética")
        self.appointment(start, paciente=patient, cita_clinica=clinical, provider=self.second_provider, service=therapy)
        self.appointment(start, provider=self.second_provider, service=therapy)
        self.original.servicio_clinico = therapy
        self.original.save(update_fields=["servicio_clinico"])
        self.assertIn(start, get_public_available_days(self.original, self.now)[0]["slots"])

    def test_foreign_patient_and_client_owner_assignments_are_rejected(self):
        from facturacion.models import Cliente
        from facturacion.services_clientes_compartidos import suspender_sincronizacion_clientes_compartidos
        with suspender_sincronizacion_clientes_compartidos():
            patient = Paciente.objects.create(empresa=self.other, nombre="Paciente externo QA", identidad="QA-PUBLIC-005")
            client = Cliente.objects.create(empresa=self.other, nombre="Cliente externo QA", rtn="QA-PUBLIC-005")
        for field, foreign in (("paciente", patient), ("cliente", client)):
            with self.subTest(field=field):
                setattr(self.original, field, foreign)
                with self.assertRaises(ValidationError):
                    self.original.save(update_fields=[field])
                self.assertFalse(public_booking_is_configured(self.original))
                self.original.refresh_from_db()
                self.assertIsNone(getattr(self.original, field + "_id"))

    def test_unsupported_provider_or_service_fails_closed(self):
        self.provider.activo = False
        self.provider.save(update_fields=["activo"])
        self.original.profesional_salud = self.provider
        with self.assertRaises(PublicBookingUnavailable):
            get_public_available_days(self.original, self.now)

    def test_clinical_guard_uses_same_lock_and_rejects_public_reservation(self):
        from facturacion.services_clientes_compartidos import suspender_sincronizacion_clientes_compartidos
        with suspender_sincronizacion_clientes_compartidos():
            patient = Paciente.objects.create(empresa=self.company, nombre="Paciente sintético QA", identidad="QA-PUBLIC-001")
        start = self.now.replace(hour=9, minute=0)
        self.appointment(start, reprogramada_publicamente=True)
        clinical = CitaClinica(empresa=self.company, paciente=patient, profesional=self.provider,
            servicio=self.service, fecha_hora=start, motivo="Consulta sintética")
        with self.assertRaises(ValidationError):
            with guard_clinical_booking_write(clinical):
                clinical.save()


@skipUnless(connection.vendor == "postgresql", "Real PostgreSQL row-lock compatibility check")
class PublicBookingPostgreSQLLockTests(TransactionTestCase):
    def test_company_booking_lock_allows_fk_key_share_but_excludes_other_booking_writer(self):
        company = Empresa.objects.create(nombre="Hospital Lock QA", slug="hospital_mia", rtn="QA-PUBLIC-LOCK")
        separate = connection.copy(alias="public_booking_independent_lock_check")
        table = connection.ops.quote_name(Empresa._meta.db_table)
        primary_key = connection.ops.quote_name(Empresa._meta.pk.column)
        try:
            with booking_lock(company.pk):
                with separate.cursor() as cursor:
                    cursor.execute(f"SELECT {primary_key} FROM {table} WHERE {primary_key}=%s FOR KEY SHARE NOWAIT", [company.pk])
                    self.assertEqual(cursor.fetchone()[0], company.pk)
                    # A second booking must still wait: allowing the FK check
                    # must not weaken the calendar's mutual exclusion.
                    with self.assertRaises(DatabaseError):
                        cursor.execute(f"SELECT {primary_key} FROM {table} WHERE {primary_key}=%s FOR NO KEY UPDATE NOWAIT", [company.pk])
        finally:
            separate.close()

