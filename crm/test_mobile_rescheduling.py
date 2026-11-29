"""Synthetic four-clinic rescheduling regressions; no external transports."""

from datetime import datetime, time
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.contrib.auth.models import AnonymousUser
from django.contrib.messages.storage.fallback import FallbackStorage
from django.contrib.sessions.middleware import SessionMiddleware
from django.core.exceptions import PermissionDenied
from django.db import connection
from django.http import Http404
from django.test import RequestFactory
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from clinica.models import CitaClinica, ProfesionalSalud, ServicioClinico
from core.models import RegistroAuditoria, Usuario

from . import views
from .mobile_rescheduling import ReagendarCitaAppForm
from .models import BloqueoDisponibilidadMedica, CitaCliente, NotificacionCitaWhatsApp
from .test_citas_virtuales import _VirtualFixtures


class _ReschedulingFixtures(_VirtualFixtures):
    def setUp(self):
        super().setUp()
        self.real_sync = views._sincronizar_cita_clinica
        sync_patch = patch("crm.views._sincronizar_cita_clinica")
        self.sync = sync_patch.start()
        self.addCleanup(sync_patch.stop)
        self.send = views._enviar_aviso_cita_whatsapp
        self.notifications = views.programar_notificaciones_cita

    @staticmethod
    def aware(value):
        return timezone.make_aware(datetime.fromisoformat(value))

    def payload(self, **changes):
        return {"return_to": "mobile", "nueva_fecha_hora": "2030-01-08T14:00",
                "nueva_fecha_hora_fin": "2030-01-08T15:15", **changes}

    def action_url(self, cita, slug=None):
        return reverse("agenda_cita_reagendar_whatsapp", args=[slug or cita.empresa.slug, cita.pk])

    def direct_post(self, cita, data=None, *, actor=None, slug=None):
        request = RequestFactory().post(self.action_url(cita, slug), data if data is not None else self.payload())
        request.user = actor if actor is not None else self.admin
        SessionMiddleware(lambda request: None).process_request(request)
        request._messages = FallbackStorage(request)
        return views.reagendar_cita_whatsapp(request, slug or cita.empresa.slug, cita.pk)

    @staticmethod
    def business_snapshot():
        return tuple(list(model.objects.order_by("pk").values()) for model in (
            CitaCliente, CitaClinica, ServicioClinico, ProfesionalSalud,
            NotificacionCitaWhatsApp, RegistroAuditoria,
        ))

    def assert_no_writes(self, queries):
        self.assertFalse([row["sql"] for row in queries
                          if row["sql"].lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE", "REPLACE"))])

    def assert_invalid_form(self, cita, data):
        before = self.business_snapshot()
        with CaptureQueriesContext(connection) as queries:
            form = ReagendarCitaAppForm(data, cita=cita)
            self.assertFalse(form.is_valid())
        self.assertTrue(form.errors)
        self.assert_no_writes(queries)
        self.assertEqual(before, self.business_snapshot())
        callbacks = (self.sync.call_count, self.notifications.call_count, self.send.call_count)
        with CaptureQueriesContext(connection) as queries:
            response = self.direct_post(cita, data)
        self.assertEqual(response.status_code, 302)
        self.assert_no_writes(queries)
        self.assertEqual(callbacks, (self.sync.call_count, self.notifications.call_count, self.send.call_count))
        self.assertEqual(before, self.business_snapshot())
        return form


class MobileReschedulingFormTests(_ReschedulingFixtures):
    def test_professional_block_rejects_range_extension_without_writes(self):
        cita = self.appointment()
        BloqueoDisponibilidadMedica.objects.create(empresa=self.hospital, profesional=self.professionals["hospital_mia"],
            fecha=datetime(2030, 1, 8).date(), fecha_fin=datetime(2030, 1, 8).date(),
            hora_inicio=time(15), hora_fin=time(16), motivo="PRIVATE-BLOCK-REASON")
        form = self.assert_invalid_form(cita, self.payload())
        self.assertNotIn("PRIVATE-BLOCK-REASON", str(form.errors))

    def test_existing_overlap_is_rejected_in_original_extended_companies(self):
        for slug in ("hospital_mia", "serviciosmedicos"):
            with self.subTest(company=slug):
                cita = self.appointment(slug)
                self.appointment(slug, fecha_hora=self.aware("2030-01-08T15:00"), duracion_minutos=30)
                self.assert_invalid_form(cita, self.payload())

    def test_adjacent_range_and_same_existing_interval_exclude_current_cita(self):
        cita = self.appointment(fecha_hora=self.aware("2030-01-08T14:00"), duracion_minutos=75,
                                cirugia_fin_estimada=self.aware("2030-01-08T15:15"))
        self.appointment(fecha_hora=self.aware("2030-01-08T15:15"), duracion_minutos=30)
        form = ReagendarCitaAppForm(self.payload(), cita=cita)
        self.assertTrue(form.is_valid(), form.errors)

    def test_cancelled_citas_and_other_professional_do_not_block(self):
        cita = self.appointment()
        self.appointment(fecha_hora=self.aware("2030-01-08T14:30"), estado="cancelada")
        other = ProfesionalSalud.objects.create(empresa=self.hospital, nombre="Otro profesional sintético")
        self.appointment(fecha_hora=self.aware("2030-01-08T14:30"), profesional_salud=other)
        form = ReagendarCitaAppForm(self.payload(), cita=cita)
        self.assertTrue(form.is_valid(), form.errors)

    def test_original_capacity_limits_apply_to_each_resource(self):
        for resource, category, limit in (("Tratamientos", "tratamiento", 4), ("Camara hiperbarica", "tratamiento", 3),
                                           ("Terapias", "tratamiento", 3), ("Spa", "spa", 6)):
            with self.subTest(resource=resource):
                service = ServicioClinico.objects.create(empresa=self.hospital, nombre=resource, categoria=category, duracion_minutos=30)
                cita = self.appointment(servicio_clinico=service)
                for _ in range(limit):
                    self.appointment(servicio_clinico=service, fecha_hora=self.aware("2030-01-08T15:00"))
                self.assert_invalid_form(cita, self.payload())
                CitaCliente.objects.filter(servicio_clinico=service).delete()


class MobileReschedulingActionTests(_ReschedulingFixtures):
    def assert_rescheduled(self, cita, response):
        self.assertEqual(response.status_code, 302)
        cita.refresh_from_db()
        self.assertEqual(cita.fecha_hora, self.aware("2030-01-08T14:00"))
        self.assertEqual(cita.cirugia_fin_estimada, self.aware("2030-01-08T15:15"))
        self.assertEqual(cita.duracion_minutos, 75)

    def test_admin_can_save_own_appointment_route_for_each_clinic(self):
        services_before = list(ServicioClinico.objects.order_by("pk").values())
        for slug in self.SLUGS:
            with self.subTest(company=slug):
                cita = self.appointment(slug, pagada=True)
                self.assert_rescheduled(cita, self.client.post(self.action_url(cita), self.payload()))
                self.assertTrue(cita.pagada)
                self.assertTrue(cita.virtual)
                self.assertEqual(cita.estado, "pendiente")
        self.assertEqual(list(ServicioClinico.objects.order_by("pk").values()), services_before)
        self.assertEqual(self.sync.call_count, 4)
        self.assertEqual(self.notifications.call_count, 4)
        self.assertEqual(self.send.call_count, 4)

    def test_reception_can_save_own_appointment_route_for_each_clinic(self):
        self.client.force_login(self.receptionist)
        for slug in self.SLUGS:
            with self.subTest(company=slug):
                cita = self.appointment(slug, cortesia=True)
                self.assert_rescheduled(cita, self.client.post(self.action_url(cita), self.payload()))
                self.assertTrue(cita.cortesia)
                self.assertFalse(cita.pagada)
                self.assertTrue(cita.virtual)

    def test_handler_explicitly_blocks_reader_without_middleware(self):
        cita = self.appointment()
        before = self.business_snapshot()
        with CaptureQueriesContext(connection) as queries, self.assertRaises(PermissionDenied):
            self.direct_post(cita, actor=self.reader)
        self.assert_no_writes(queries)
        self.assertEqual(before, self.business_snapshot())
        self.send.assert_not_called()

    def test_edit_permission_alone_does_not_grant_reagendar(self):
        self.reception.puede_reagendar_citas = False
        self.reception.save(update_fields=["puede_reagendar_citas"])
        cita = self.appointment()
        with self.assertRaises(PermissionDenied):
            self.direct_post(cita, actor=Usuario.objects.get(pk=self.receptionist.pk))
        self.sync.assert_not_called()
        self.send.assert_not_called()

    def test_foreign_company_actor_is_blocked_without_middleware(self):
        actor = Usuario.objects.create_user(username="reschedule-unrelated", empresa=self.companies["virtual_outside"],
                                            es_administrador_empresa=True)
        cita = self.appointment()
        before = self.business_snapshot()
        with self.assertRaises(PermissionDenied):
            self.direct_post(cita, actor=actor)
        self.assertEqual(before, self.business_snapshot())
        self.sync.assert_not_called()

    def test_appointment_id_from_another_company_is_404_and_unchanged(self):
        cita = self.appointment("luque_aestetic")
        before = self.business_snapshot()
        with self.assertRaises(Http404):
            self.direct_post(cita, slug="hospital_mia")
        self.assertEqual(before, self.business_snapshot())
        self.send.assert_not_called()

    def test_unauthenticated_actor_is_redirected_without_writes(self):
        cita = self.appointment()
        before = self.business_snapshot()
        response = self.direct_post(cita, actor=AnonymousUser())
        self.assertEqual(response.status_code, 302)
        self.assertEqual(before, self.business_snapshot())
        self.sync.assert_not_called()

    def test_invalid_app_end_never_saves_synchronizes_or_sends(self):
        cita = self.appointment()
        before = self.business_snapshot()
        for value in ("", "invalid", "2030-01-08T13:00"):
            with self.subTest(end=value), CaptureQueriesContext(connection) as queries:
                response = self.direct_post(cita, self.payload(nueva_fecha_hora_fin=value))
                self.assertEqual(response.status_code, 302)
                self.assert_no_writes(queries)
                parsed = urlsplit(response.url)
                self.assertEqual(parse_qs(parsed.query), {"vista": ["dia"], "fecha": ["2030-01-04"], "app": ["agenda"]})
                self.assertEqual(parsed.fragment, "agenda-app")
                self.assertEqual(before, self.business_snapshot())
        self.sync.assert_not_called()
        self.notifications.assert_not_called()
        self.send.assert_not_called()

    def test_missing_end_legacy_app_moves_end_instead_of_leaving_it_in_the_past(self):
        cita = self.appointment(duracion_minutos=90, cirugia_fin_estimada=self.aware("2030-01-04T11:30"))
        data = self.payload()
        del data["nueva_fecha_hora_fin"]
        response = self.client.post(self.action_url(cita), data)
        self.assertEqual(response.status_code, 302)
        cita.refresh_from_db()
        self.assertEqual(cita.cirugia_fin_estimada, self.aware("2030-01-08T15:30"))
        self.assertEqual(cita.duracion_minutos, 90)

    def test_audit_keeps_previous_note_and_records_both_old_and_new_ends(self):
        cita = self.appointment(cirugia_fin_estimada=self.aware("2030-01-04T11:00"))
        original_note = cita.observacion
        self.assert_rescheduled(cita, self.client.post(self.action_url(cita), self.payload(
            observacion="FORGED-NOTE", pagada="on", cortesia="on", virtual="", estado="cancelada")))
        self.assertEqual(cita.observacion.splitlines()[0], original_note)
        self.assertNotIn("FORGED-NOTE", cita.observacion)
        self.assertIn("Fin anterior: 04/01/2030 11:00 AM", cita.observacion)
        self.assertIn("Nuevo fin: 08/01/2030 03:15 PM", cita.observacion)
        self.assertFalse(cita.pagada)
        self.assertFalse(cita.cortesia)
        self.assertTrue(cita.virtual)
        audit = RegistroAuditoria.objects.filter(modelo="citacliente", objeto_id=str(cita.pk), accion="modificar").latest("pk")
        self.assertEqual((audit.usuario_id, audit.empresa_id), (self.admin.pk, self.hospital.pk))
        self.assertIn("cirugia_fin_estimada", audit.cambios)
        self.assertIn("duracion_minutos", audit.cambios)

    def test_cancelled_cita_keeps_existing_reactivation_rule(self):
        cita = self.appointment(estado="cancelada")
        self.assert_rescheduled(cita, self.client.post(self.action_url(cita), self.payload()))
        self.assertEqual(cita.estado, "confirmada")

    def test_real_clinical_sync_keeps_new_interval_and_original_payment_and_notes(self):
        cita = self.appointment(pagada=True, cirugia_detalle="Detalle clínico sintético")
        original_note = cita.observacion
        self.sync.side_effect = self.real_sync
        self.assert_rescheduled(cita, self.client.post(self.action_url(cita), self.payload()))
        self.assertIsNotNone(cita.cita_clinica_id)
        clinical = CitaClinica.objects.get(pk=cita.cita_clinica_id)
        self.assertEqual(clinical.fecha_hora, self.aware("2030-01-08T14:00"))
        self.assertEqual((clinical.empresa_id, clinical.paciente_id, clinical.profesional_id, clinical.servicio_id),
                         (cita.empresa_id, cita.paciente_id, cita.profesional_salud_id, cita.servicio_clinico_id))
        self.assertEqual((clinical.pagada, clinical.cortesia, clinical.virtual), (True, False, True))
        self.assertEqual(clinical.estado, "solicitada")
        self.assertEqual(clinical.motivo, "Detalle clínico sintético")
        self.assertIn(original_note, clinical.observaciones)
        self.assertIn("Nuevo fin: 08/01/2030 03:15 PM", clinical.observaciones)
        self.assertIn("Fin estimado: 08/01/2030 03:15 PM", clinical.observaciones)
        self.assertEqual(CitaClinica.objects.filter(empresa=self.hospital).count(), 1)
        self.notifications.assert_called_once()
        self.send.assert_called_once()

    def test_clinical_sync_failure_rolls_back_before_notifications_or_send(self):
        cita = self.appointment()
        before = self.business_snapshot()
        self.sync.side_effect = RuntimeError("synthetic synchronization failure")
        with self.assertRaisesRegex(RuntimeError, "synthetic synchronization failure"):
            self.direct_post(cita)
        self.assertEqual(before, self.business_snapshot())
        self.notifications.assert_not_called()
        self.send.assert_not_called()

    def test_web_ignores_new_end_and_keeps_existing_duration_behavior(self):
        cita = self.appointment(duracion_minutos=60, cirugia_fin_estimada=self.aware("2030-01-04T11:00"))
        response = self.client.post(self.action_url(cita), self.payload(return_to="web", nueva_fecha_hora_fin="invalid"))
        self.assertEqual(response.status_code, 302)
        cita.refresh_from_db()
        self.assertEqual(cita.fecha_hora, self.aware("2030-01-08T14:00"))
        self.assertEqual(cita.cirugia_fin_estimada, self.aware("2030-01-04T11:00"))
        self.assertEqual(cita.duracion_minutos, 60)
        self.assertEqual(urlsplit(response.url).path, reverse("agenda_citas", args=[self.hospital.slug]))

    def test_fifth_company_mobile_keeps_legacy_end_contract(self):
        company = self.companies["virtual_outside"]
        self.admin.empresas_acceso.add(company)
        cita = self.appointment(company.slug, cirugia_fin_estimada=self.aware("2030-01-04T11:00"))
        response = self.client.post(self.action_url(cita), self.payload(nueva_fecha_hora_fin="invalid"))
        self.assertEqual(response.status_code, 302)
        cita.refresh_from_db()
        self.assertEqual(cita.fecha_hora, self.aware("2030-01-08T14:00"))
        self.assertEqual(cita.cirugia_fin_estimada, self.aware("2030-01-04T11:00"))
        self.assertEqual(cita.duracion_minutos, 60)
