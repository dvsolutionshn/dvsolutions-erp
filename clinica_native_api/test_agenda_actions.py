"""Four-company synthetic dedicated actions; no real notifications or accounts."""

from datetime import date, datetime, time
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.contrib.sessions.backends.db import SessionStore
from django.core.exceptions import PermissionDenied
from django.db import connection
from django.http import Http404
from django.test import RequestFactory, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from clinica.models import CitaClinica, ProfesionalSalud
from core.models import RegistroAuditoria, RolSistema, Usuario
from crm.models import BloqueoDisponibilidadMedica, CitaCliente, NotificacionCitaWhatsApp
from crm.test_citas_virtuales import _VirtualFixtures

from . import agenda_actions as actions, auth
from .errors import APIError
from .write_forms import FormErrors


@override_settings(CLINICA_NATIVE_WRITES_ENABLED=True, TIME_ZONE="America/Tegucigalpa")
class NativeAgendaActionTests(_VirtualFixtures):
    def setUp(self):
        super().setUp()
        self.reauth = patch.object(auth, "authenticate_request", side_effect=self.reauthenticate).start()
        self.addCleanup(patch.stopall)

    @staticmethod
    def reauthenticate(request):
        request.user = Usuario.objects.get(pk=request.user.pk)
        return request

    def request(self, slug="hospital_mia", actor=None):
        request = RequestFactory().get("/api/clinica/mobile/v1/agenda/1/actions/state/form/")
        request.user, request.empresa_erp = actor or self.admin, self.companies[slug]
        request.clinica_native_check_source = Mock(return_value=True)
        session = SessionStore()
        session.update({"clinica_audience": auth.AUDIENCE, "clinica_company": request.empresa_erp.pk,
                        "clinica_user": str(request.user.pk)})
        session.save()
        request.clinica_native_session = session
        return request

    def role(self, code, **permissions):
        role = RolSistema.objects.create(codigo=f"native-action-{code}", nombre=f"Agenda acción QA {code}",
            es_rol_clinico=True, usa_permisos_clinicos_granulares=True,
            usa_permisos_clinicos_v2=True, usa_permisos_acciones_v3=True,
            puede_ver_calendario=True, **permissions)
        return Usuario.objects.create_user(username=f"native-action-{code}", empresa=self.hospital, rol_sistema=role)

    def payload(self, request, appointment, action, fields):
        schema = actions.prepare(request, appointment.pk, action)
        return {"fields": fields, "revision": schema["revision"], "submission_key": schema["submission_key"]}

    @staticmethod
    def fields(schema):
        return {field["name"]: field for section in schema["sections"] for field in section["fields"]}

    @staticmethod
    def snapshot():
        return tuple(list(model.objects.order_by("pk").values()) for model in
                     (CitaCliente, CitaClinica, RegistroAuditoria, NotificacionCitaWhatsApp))

    def test_schema_four_companies_uses_original_fields_and_never_seeds_or_writes_clinical_records(self):
        appointment = self.appointment()
        before = self.snapshot()
        for slug in self.SLUGS:
            request = self.request(slug)
            for action in actions.ACTIONS:
                with CaptureQueriesContext(connection) as queries:
                    schema = actions.prepare(request, appointment.pk, action)
                self.assertEqual(schema["scope"], {"appointment_id": appointment.pk, "action": action,
                    "source_company_slug": "hospital_mia"})
                self.assertEqual(schema["resource_id"], appointment.pk)
                self.assertFalse([row["sql"] for row in queries if row["sql"].lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE"))
                    and any(table in row["sql"] for table in ("clinica_", "crm_", "core_registroauditoria"))])
                self.assertEqual(set(self.fields(schema)), {"reschedule": {"nueva_fecha_hora", "nueva_fecha_hora_fin"},
                    "state": {"estado"}, "cancel": {"estado", "motivo"}, "marks": {"pagada", "cortesia"}}[action])
        self.assertEqual(self.snapshot(), before)

    def test_default_off_and_fake_user_return_no_capability_or_query(self):
        request = self.request()
        with override_settings(CLINICA_NATIVE_WRITES_ENABLED=False):
            self.assertFalse(any(actions.permissions(request).values()))
            self.assertEqual(actions.descriptor(request, 1), [])
        request.user = SimpleNamespace(is_authenticated=False)
        with self.assertNumQueries(0):
            self.assertFalse(any(actions.permissions(request).values()))

    def test_action_only_roles_do_not_acquire_general_edit_or_other_actions(self):
        appointment = self.appointment()
        for action, permission in (("reschedule", "puede_reagendar_citas"), ("state", "puede_cambiar_estado_citas"),
                                   ("cancel", "puede_cancelar_citas"), ("marks", "puede_marcar_citas_pagadas")):
            actor = self.role(action, **{permission: True})
            request = self.request(actor=actor)
            self.assertFalse(actor.tiene_permiso_erp("puede_editar_citas", self.hospital))
            self.assertEqual([item["action"] for item in actions.descriptor(request, appointment.pk)], [action])
            self.assertTrue(self.fields(actions.prepare(request, appointment.pk, action)))
            for other in set(actions.ACTIONS) - {action}:
                with self.assertRaises(PermissionDenied):
                    actions.prepare(request, appointment.pk, other)

    def test_readonly_actor_never_gets_action_or_schema(self):
        appointment = self.appointment()
        request = self.request(actor=self.reader)
        self.assertFalse(any(actions.permissions(request).values()))
        self.assertEqual(actions.descriptor(request, appointment.pk), [])
        with self.assertRaises(PermissionDenied):
            actions.prepare(request, appointment.pk, "reschedule")

    def test_reschedule_four_companies_preserves_marks_and_moves_complete_interval(self):
        for slug in self.SLUGS:
            appointment = self.appointment(pagada=True, duracion_minutos=75,
                cirugia_fin_estimada=timezone.make_aware(datetime(2030, 1, 4, 11, 15)))
            original_service_duration = appointment.servicio_clinico.duracion_minutos
            request = self.request(slug)
            body = self.payload(request, appointment, "reschedule", {"nueva_fecha_hora": "2030-01-08T14:00",
                "nueva_fecha_hora_fin": "2030-01-08T15:30"})
            result = actions.submit(request, body, appointment.pk, "reschedule")
            self.assertEqual(result, actions.submit(request, body, appointment.pk, "reschedule"))
            appointment.refresh_from_db()
            self.assertEqual(timezone.localtime(appointment.fecha_hora).strftime("%Y-%m-%dT%H:%M"), "2030-01-08T14:00")
            self.assertEqual(timezone.localtime(appointment.cirugia_fin_estimada).strftime("%H:%M"), "15:30")
            self.assertEqual(appointment.duracion_minutos, 90)
            self.assertTrue(appointment.virtual and appointment.pagada)
            self.assertFalse(appointment.cortesia)
            self.assertEqual(appointment.servicio_clinico.duracion_minutos, original_service_duration)
            self.assertEqual(appointment.observacion.count("Cita reagendada desde agenda"), 1)
            self.assertEqual(appointment.cita_clinica.fecha_hora, appointment.fecha_hora)
            appointment.delete()

    def test_marks_save_only_authorized_fields_without_resetting_duration_metadata_or_notification_flags(self):
        actor = self.role("paid-only", puede_marcar_citas_pagadas=True)
        appointment = self.appointment(duracion_minutos=79, enviar_confirmacion_whatsapp=False,
            recordatorio_semana_whatsapp=False, opcion_servicio="Conservar opción ficticia", sesion_servicio=3)
        request = self.request(actor=actor)
        schema = actions.prepare(request, appointment.pk, "marks")
        self.assertEqual(set(self.fields(schema)), {"pagada"})
        body = {"fields": {"pagada": True}, "revision": schema["revision"], "submission_key": schema["submission_key"]}
        with self.captureOnCommitCallbacks(execute=True) as callbacks:
            actions.submit(request, body, appointment.pk, "marks")
        self.assertEqual(callbacks, [])
        appointment.refresh_from_db()
        self.assertTrue(appointment.pagada and appointment.virtual)
        self.assertEqual((appointment.duracion_minutos, appointment.opcion_servicio, appointment.sesion_servicio), (79, "Conservar opción ficticia", 3))
        self.assertFalse(appointment.enviar_confirmacion_whatsapp or appointment.recordatorio_semana_whatsapp)
        self.assertTrue(appointment.cita_clinica.pagada)
        with self.assertRaises(APIError):
            actions.submit(request, self.payload(request, appointment, "marks", {"cortesia": True}), appointment.pk, "marks")

    def test_opposite_uneditable_marker_stays_and_original_model_constraint_rejects_combination(self):
        actor = self.role("courtesy-only", puede_marcar_citas_cortesia=True)
        appointment = self.appointment(pagada=True)
        request = self.request(actor=actor)
        before = self.snapshot()
        with self.assertRaises(FormErrors):
            actions.submit(request, self.payload(request, appointment, "marks", {"cortesia": True}), appointment.pk, "marks")
        self.assertEqual(self.snapshot(), before)

    def test_state_action_cannot_cancel_without_cancel_permission(self):
        actor = self.role("state-only", puede_cambiar_estado_citas=True)
        appointment = self.appointment()
        request = self.request(actor=actor)
        choices = self.fields(actions.prepare(request, appointment.pk, "state"))["estado"]["choices"]
        self.assertNotIn("cancelada", {item["value"] for item in choices})
        with self.assertRaises(FormErrors):
            actions.submit(request, self.payload(request, appointment, "state", {"estado": "cancelada"}), appointment.pk, "state")
        actions.submit(request, self.payload(request, appointment, "state", {"estado": "realizada"}), appointment.pk, "state")
        appointment.refresh_from_db()
        self.assertEqual(appointment.estado, "realizada")
        self.assertEqual(appointment.cita_clinica.estado, "completada")

    def test_cancellation_keeps_record_and_reason_and_replay_does_not_duplicate_note_or_send(self):
        appointment = self.appointment()
        request = self.request()
        body = self.payload(request, appointment, "cancel", {"motivo": "Motivo ficticio QA"})
        send = __import__("crm.views", fromlist=["_enviar_aviso_cita_whatsapp"])._enviar_aviso_cita_whatsapp
        with self.captureOnCommitCallbacks(execute=True) as callbacks:
            result = actions.submit(request, body, appointment.pk, "cancel")
            self.assertFalse(send.called)
        self.assertEqual(len(callbacks), 1)
        send.assert_called_once()
        actions.submit(request, body, appointment.pk, "cancel")
        send.assert_called_once()
        appointment.refresh_from_db()
        self.assertEqual(appointment.estado, "cancelada")
        self.assertEqual(appointment.observacion.count("Cita cancelada desde agenda"), 1)
        self.assertIn("Motivo ficticio QA", appointment.observacion)
        self.assertEqual(result["id"], appointment.pk)

    def test_invalid_rescheduling_or_forbidden_extra_fields_never_save_or_notify(self):
        appointment = self.appointment()
        request = self.request()
        before = self.snapshot()
        for fields in ({"nueva_fecha_hora": "2030-01-08T15:00", "nueva_fecha_hora_fin": "2030-01-08T14:00"},
                       {"nueva_fecha_hora_fin": ""}):
            with self.assertRaises(FormErrors):
                actions.submit(request, self.payload(request, appointment, "reschedule", fields), appointment.pk, "reschedule")
        for action, fields in (("state", {"virtual": False}), ("marks", {"estado": "cancelada"}),
                               ("cancel", {"paciente": "1"}), ("reschedule", {"duracion_minutos": "5"})):
            with self.assertRaises(APIError):
                actions.submit(request, self.payload(request, appointment, action, fields), appointment.pk, action)
        self.assertEqual(self.snapshot(), before)

    def test_original_availability_and_overlap_rules_reject_rescheduling_with_private_safe_error(self):
        appointment = self.appointment()
        request = self.request()
        BloqueoDisponibilidadMedica.objects.create(empresa=self.hospital, profesional=self.professionals["hospital_mia"],
            fecha=date(2030, 1, 8), fecha_fin=date(2030, 1, 8), hora_inicio=time(14), hora_fin=time(16), motivo="PRIVATE-BLOCK-QA")
        before = self.snapshot()
        with self.assertRaises(FormErrors) as error:
            actions.submit(request, self.payload(request, appointment, "reschedule", {"nueva_fecha_hora": "2030-01-08T14:00",
                "nueva_fecha_hora_fin": "2030-01-08T15:00"}), appointment.pk, "reschedule")
        self.assertNotIn("PRIVATE-BLOCK-QA", str(error.exception.field_errors) + str(error.exception.non_field_errors))
        self.assertEqual(self.snapshot(), before)

    def test_servicios_mirror_scope_foreign_relations_and_source_device_are_rechecked(self):
        other = ProfesionalSalud.objects.create(empresa=self.hospital, nombre="Otro profesional QA")
        appointment = self.appointment(profesional_salud=other)
        with self.assertRaises(Http404):
            actions.prepare(self.request("serviciosmedicos"), appointment.pk, "state")
        CitaCliente.objects.filter(pk=appointment.pk).update(profesional_salud=self.professionals["medical_spa"])
        with self.assertRaises(Http404):
            actions.prepare(self.request(), appointment.pk, "state")
        request = self.request()
        request.clinica_native_check_source.return_value = False
        with self.assertRaises(PermissionDenied):
            actions.prepare(request, appointment.pk, "state")

    def test_cards_only_uses_own_selected_agenda_not_hospital_mirror(self):
        appointment = self.appointment("serviciosmedicos")
        request = self.request("serviciosmedicos", self.receptionist)
        schema = actions.prepare(request, appointment.pk, "reschedule")
        self.assertEqual(schema["scope"]["source_company_slug"], "serviciosmedicos")
        with self.assertRaises(Http404):
            actions.prepare(request, self.appointment().pk, "reschedule")

    def test_changed_revision_and_cross_action_grant_fail_before_save(self):
        appointment = self.appointment()
        request = self.request()
        body = self.payload(request, appointment, "state", {"estado": "confirmada"})
        with self.assertRaises(APIError):
            actions.submit(request, body, appointment.pk, "cancel")
        CitaCliente.objects.filter(pk=appointment.pk).update(virtual=False)
        with self.assertRaises(APIError) as error:
            actions.submit(request, body, appointment.pk, "state")
        self.assertEqual(error.exception.code, "revision_conflict")
        appointment.refresh_from_db()
        self.assertEqual(appointment.estado, "pendiente")

    def test_revoking_action_or_source_blocks_exact_replay(self):
        actor = self.role("revoke", puede_cambiar_estado_citas=True)
        appointment = self.appointment()
        request = self.request(actor=actor)
        body = self.payload(request, appointment, "state", {"estado": "confirmada"})
        actions.submit(request, body, appointment.pk, "state")
        RolSistema.objects.filter(pk=actor.rol_sistema_id).update(puede_cambiar_estado_citas=False)
        with self.assertRaises(PermissionDenied):
            actions.submit(request, body, appointment.pk, "state")
        request = self.request()
        body = self.payload(request, appointment, "state", {"estado": "realizada"})
        actions.submit(request, body, appointment.pk, "state")
        request.clinica_native_check_source.return_value = False
        with self.assertRaises(PermissionDenied):
            actions.submit(request, body, appointment.pk, "state")

    def test_sync_failure_rolls_back_domain_audit_receipt_and_postcommit_notification(self):
        appointment = self.appointment()
        request = self.request()
        body = self.payload(request, appointment, "reschedule", {"nueva_fecha_hora": "2030-01-08T14:00",
            "nueva_fecha_hora_fin": "2030-01-08T15:00"})
        before = self.snapshot()
        with self.captureOnCommitCallbacks(execute=True) as callbacks:
            with patch("crm.views._sincronizar_cita_clinica", side_effect=RuntimeError("Synthetic rollback")):
                with self.assertRaises(RuntimeError):
                    actions.submit(request, body, appointment.pk, "reschedule")
        self.assertEqual(callbacks, [])
        self.assertEqual(self.snapshot(), before)
        # The failed transaction did not consume the original submission key.
        self.assertEqual(actions.submit(request, body, appointment.pk, "reschedule")["id"], appointment.pk)

    def test_audit_actor_is_native_user_without_browser_audit_context(self):
        appointment = self.appointment()
        request = self.request()
        before = RegistroAuditoria.objects.count()
        actions.submit(request, self.payload(request, appointment, "marks", {"pagada": True}), appointment.pk, "marks")
        entries = RegistroAuditoria.objects.order_by("pk")[before:]
        self.assertTrue(entries)
        self.assertTrue(all(row.usuario_id == request.user.pk for row in entries))
