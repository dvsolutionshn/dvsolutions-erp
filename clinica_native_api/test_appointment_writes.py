"""Synthetic native appointment writes; external transports are always stubbed."""

from datetime import date, datetime, timedelta, timezone as datetime_timezone
import json
from unittest.mock import Mock, patch
import uuid

from django.contrib.sessions.backends.db import SessionStore
from django.contrib.sessions.models import Session
from django.contrib import messages
from django.contrib.messages.storage.base import BaseStorage
from django.core.exceptions import PermissionDenied
from django.db import connection, transaction
from django.http import Http404
from django.test import RequestFactory, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from clinica.models import CitaClinica, Paciente, ProfesionalSalud, ServicioClinico
from core.audit_context import reset_audit_request, set_audit_request
from core.models import Empresa, RegistroAuditoria, RolSistema, Usuario
from crm.forms import CitaClienteForm
from crm.models import BloqueoDisponibilidadMedica, CitaCliente
from crm.test_citas_virtuales import _VirtualFixtures
from crm.views import _guardar_cita_formulario

from . import appointment_writes as writes, auth, mutations
from .errors import APIError
from .write_forms import FormErrors


@override_settings(CLINICA_NATIVE_WRITES_ENABLED=True, TIME_ZONE="America/Tegucigalpa")
class NativeAppointmentWriteTests(_VirtualFixtures):
    NOW = datetime(2026, 12, 10, 18, tzinfo=datetime_timezone.utc)
    DAY = "2030-01-04"

    def setUp(self):
        super().setUp()
        self.auth_mock = patch.object(auth, "authenticate_request", side_effect=self.reauthenticate).start()
        self.notify = patch("crm.views._programar_whatsapp_cita").start()
        self.addCleanup(patch.stopall)

    @staticmethod
    def reauthenticate(request):
        request.user = Usuario.objects.get(pk=request.user.pk)
        return request

    def request(self, slug="hospital_mia", user=None):
        request = RequestFactory().get(f"/api/clinica/mobile/v1/agenda/form/?date={self.DAY}")
        request.user = user or self.admin
        request.empresa_erp = self.companies[slug]
        request.clinica_native_check_source = Mock(return_value=True)
        session = SessionStore()
        session.update({"clinica_audience": auth.AUDIENCE, "clinica_company": request.empresa_erp.pk,
                        "clinica_user": str(request.user.pk)})
        session.save()
        request.clinica_native_session = session
        return request

    def fields(self, source="hospital_mia", **changes):
        fields = {
            "paciente": str(self.patients[source].pk),
            "servicio_clinico": str(self.services[source].pk),
            "profesional_salud": str(self.professionals[source].pk),
            "fecha_cita": self.DAY, "hora_cita": "10:00", "periodo_cita": "AM",
            "virtual": True, "pagada": False, "cortesia": False,
        }
        fields.update(changes)
        return fields

    def payload(self, request, fields=None, appointment_id=None):
        schema = writes.prepare(request, appointment_id)
        return {"fields": self.fields() if fields is None else fields,
                "revision": schema["revision"], "submission_key": schema["submission_key"]}

    @staticmethod
    def schema_fields(schema):
        return {item["name"]: item for section in schema["sections"] for item in section["fields"]}

    @staticmethod
    def clinical_snapshot():
        return tuple(list(model.objects.order_by("pk").values()) for model in (
            Paciente, ProfesionalSalud, ServicioClinico, CitaCliente, CitaClinica, RegistroAuditoria,
        ))

    def test_constructor_hook_defaults_to_original_catalog_initializer_and_opt_out_is_readonly(self):
        with patch("crm.forms.asegurar_profesionales_agenda_base") as initialize:
            CitaClienteForm(empresa=self.hospital, usuario=self.admin)
            initialize.assert_called_once_with(self.hospital)
            before = self.clinical_snapshot()
            initialize.reset_mock()
            CitaClienteForm(empresa=self.hospital, usuario=self.admin, initialize_catalogs=False)
            initialize.assert_not_called()
            self.assertEqual(before, self.clinical_snapshot())

    def test_schema_get_four_companies_has_no_clinical_catalog_patient_or_audit_writes(self):
        before = self.clinical_snapshot()
        for slug in self.SLUGS:
            request = self.request(slug)
            with CaptureQueriesContext(connection) as recorded:
                schema = writes.prepare(request)
            self.assertEqual(schema["schema_version"], 1)
            self.assertIsNone(schema["resource_id"])
            self.assertEqual(len(schema["revision"]), 64)
            self.assertEqual(len(schema["submission_key"]), 32)
            fields = self.schema_fields(schema)
            self.assertEqual(fields["fecha_cita"]["value"], self.DAY)
            self.assertEqual(fields["paciente"]["lookup"], {"field": "paciente"})
            self.assertNotIn("choices", fields["paciente"])
            self.assertFalse(set(fields) & writes._UNSUPPORTED)
            clinical_tables = ("clinica_", "crm_", "core_registroauditoria")
            self.assertFalse([row["sql"] for row in recorded
                              if row["sql"].lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE"))
                              and any(table in row["sql"] for table in clinical_tables)])
        self.assertEqual(before, self.clinical_snapshot())

    def test_default_off_readonly_and_foreign_company_are_denied(self):
        request = self.request()
        with override_settings(CLINICA_NATIVE_WRITES_ENABLED=False):
            self.assertEqual(writes.permissions(request), {"agenda_create": False, "agenda_edit": False})
            with self.assertRaises(APIError) as caught:
                writes.prepare(request)
            self.assertEqual(caught.exception.code, "native_writes_disabled")
        reader = self.request(user=self.reader)
        self.assertFalse(any(writes.permissions(reader).values()))
        with self.assertRaises(PermissionDenied):
            writes.prepare(reader)
        foreign = Usuario.objects.create_user(username="native-write-foreign", empresa=self.companies["virtual_outside"], es_administrador_empresa=True)
        with self.assertRaises(PermissionDenied):
            writes.prepare(self.request(user=foreign))

    def test_missing_or_denied_source_gate_blocks_schema_lookup_and_submission(self):
        request = self.request("serviciosmedicos")
        request.clinica_native_check_source.return_value = False
        for function in (lambda: writes.prepare(request), lambda: writes.options(request, "paciente")):
            with self.assertRaises(PermissionDenied):
                function()
        self.assertFalse(writes.can_edit(request, 1))
        del request.clinica_native_check_source
        with self.assertRaises(PermissionDenied):
            writes.prepare(request)

    def test_native_source_serialization_does_not_block_clinical_foreign_key_share(self):
        manager = Empresa.objects
        with transaction.atomic(), patch.object(manager, "select_for_update", wraps=manager.select_for_update) as lock:
            context = writes._context(self.request(), lock=True)
        self.assertEqual(context.source.pk, self.hospital.pk)
        lock.assert_called_once_with(no_key=True)

    def test_original_save_hook_still_notifies_immediately_by_default(self):
        form = CitaClienteForm(self.fields(estado="pendiente"), empresa=self.hospital, usuario=self.admin, initialize_catalogs=False)
        self.assertTrue(form.is_valid(), form.errors)
        with transaction.atomic():
            appointment, _ = _guardar_cita_formulario(self.request(), self.hospital, form)
            self.notify.assert_called_once()
            self.assertTrue(CitaClinica.objects.filter(pk=appointment.cita_clinica_id).exists())

    def test_deferred_notifications_do_not_run_on_rollback(self):
        form = CitaClienteForm(self.fields(estado="pendiente"), empresa=self.hospital, usuario=self.admin, initialize_catalogs=False)
        self.assertTrue(form.is_valid(), form.errors)
        before = (CitaCliente.objects.count(), CitaClinica.objects.count())
        with self.captureOnCommitCallbacks(execute=True) as callbacks:
            with self.assertRaises(RuntimeError), transaction.atomic():
                _guardar_cita_formulario(self.request(), self.hospital, form, defer_notifications=True)
                self.notify.assert_not_called()
                raise RuntimeError("Synthetic rollback")
        self.assertEqual(callbacks, [])
        self.notify.assert_not_called()
        self.assertEqual(before, (CitaCliente.objects.count(), CitaClinica.objects.count()))

    def test_admin_creates_from_four_clinics_in_central_source_with_real_sync_and_receipt(self):
        for index, slug in enumerate(self.SLUGS):
            request = self.request(slug)
            body = self.payload(request, self.fields(hora_cita=f"{9 + index:02d}:00", pagada=True))
            with self.captureOnCommitCallbacks(execute=True):
                result = writes.submit(request, body)
                self.assertTrue(result["saved"])
            appointment = CitaCliente.objects.get(pk=result["id"])
            self.assertEqual(appointment.empresa_id, self.hospital.pk)
            clinical = CitaClinica.objects.get(pk=appointment.cita_clinica_id)
            self.assertEqual(clinical.fecha_hora, appointment.fecha_hora)
            self.assertTrue(appointment.pagada and appointment.virtual and clinical.pagada and clinical.virtual)
            self.assertFalse(appointment.cortesia or clinical.cortesia)
            stored = Session.objects.get(session_key=request.clinica_native_session.session_key).get_decoded()
            grant = stored[mutations.SESSION_KEY][-1]
            self.assertEqual(grant["result_id"], appointment.pk)
            self.assertNotIn(self.patients["hospital_mia"].nombre, json.dumps(stored))
        self.assertEqual(self.notify.call_count, 4)

    def test_reception_creates_in_each_local_company_without_payment_permissions(self):
        for slug in self.SLUGS:
            request = self.request(slug, self.receptionist)
            schema = self.schema_fields(writes.prepare(request))
            self.assertNotIn("pagada", schema)
            self.assertNotIn("cortesia", schema)
            fields = self.fields(slug)
            fields.pop("pagada")
            fields.pop("cortesia")
            body = self.payload(request, fields)
            result = writes.submit(request, body)
            appointment = CitaCliente.objects.get(pk=result["id"])
            self.assertEqual(appointment.empresa_id, self.companies[slug].pk)
            self.assertTrue(appointment.virtual)
            editing = self.schema_fields(writes.prepare(request, appointment.pk))
            self.assertEqual(editing["paciente"]["value"]["label"], self.patients[slug].nombre)
            self.assertNotIn(self.patients[slug].expediente_codigo, editing["paciente"]["value"]["label"])

    def test_replay_is_single_save_and_changed_body_or_permission_does_not_reuse_grant(self):
        request = self.request()
        body = self.payload(request)
        with patch.object(writes, "_guardar_cita_formulario", wraps=_guardar_cita_formulario) as save:
            result = writes.submit(request, body)
            self.assertEqual(writes.submit(request, body), result)
            self.assertEqual(save.call_count, 1)
        changed = {**body, "fields": {**body["fields"], "virtual": False}}
        with self.assertRaises(APIError) as caught:
            writes.submit(request, changed)
        self.assertEqual(caught.exception.code, "submission_conflict")
        Usuario.objects.filter(pk=self.admin.pk).update(es_administrador_empresa=False, rol_sistema=self.readonly)
        with self.assertRaises(PermissionDenied):
            writes.submit(request, body)

    def test_stale_edit_revision_rejects_without_overwriting_other_writer(self):
        appointment = self.appointment()
        request = self.request()
        body = self.payload(request, {"virtual": False}, appointment.pk)
        CitaCliente.objects.filter(pk=appointment.pk).update(observacion="Other synthetic writer")
        with self.assertRaises(APIError) as caught:
            writes.submit(request, body, appointment.pk)
        self.assertEqual(caught.exception.code, "revision_conflict")
        appointment.refresh_from_db()
        self.assertEqual(appointment.observacion, "Other synthetic writer")
        self.assertTrue(appointment.virtual)

    def test_edit_preserves_legacy_session_fields_and_updates_existing_clinical_mirror(self):
        group = uuid.uuid4()
        appointment = self.appointment(opcion_servicio="Original treatment", fase_servicio=1,
                                       sesion_servicio=3, grupo_atencion=group, pagada=True)
        request = self.request()
        body = self.payload(request, {"virtual": False, "hora_cita": "11:00"}, appointment.pk)
        result = writes.submit(request, body, appointment.pk)
        self.assertEqual(result["id"], appointment.pk)
        appointment.refresh_from_db()
        self.assertEqual((appointment.opcion_servicio, appointment.fase_servicio, appointment.sesion_servicio, appointment.grupo_atencion),
                         ("Original treatment", 1, 3, group))
        self.assertTrue(appointment.pagada)
        self.assertFalse(appointment.virtual)
        self.assertEqual(timezone.localtime(appointment.fecha_hora).hour, 11)
        self.assertFalse(appointment.cita_clinica.virtual)

    def test_mirror_cannot_edit_or_assign_another_doctor_even_with_known_ids(self):
        other = ProfesionalSalud.objects.create(empresa=self.hospital, nombre="Other doctor")
        hidden = self.appointment(hour=9, profesional_salud=other)
        request = self.request("serviciosmedicos")
        self.assertFalse(writes.can_edit(request, hidden.pk))
        with self.assertRaises(Http404):
            writes.prepare(request, hidden.pk)
        body = self.payload(request, self.fields(profesional_salud=str(other.pk)))
        with self.assertRaises(PermissionDenied):
            writes.submit(request, body)
        result = writes.options(request, "profesional_salud")
        self.assertEqual([row["id"] for row in result["data"]["items"]], [self.professionals["hospital_mia"].pk])

    def test_foreign_patient_service_professional_and_restricted_patient_never_save(self):
        for field, foreign in (("paciente", self.patients["medical_spa"]),
                               ("servicio_clinico", self.services["medical_spa"]),
                               ("profesional_salud", self.professionals["medical_spa"])):
            with self.subTest(field=field):
                request = self.request()
                body = self.payload(request, self.fields(**{field: str(foreign.pk)}))
                with self.assertRaises(FormErrors):
                    writes.submit(request, body)
        Paciente.objects.filter(pk=self.patients["hospital_mia"].pk).update(no_agendar=True)
        request = self.request()
        body = self.payload(request)
        with self.assertRaises(FormErrors):
            writes.submit(request, body)
        self.assertFalse(CitaCliente.objects.exists())
        self.notify.assert_not_called()

    def test_payment_permissions_state_permissions_and_incompatible_marks_are_enforced(self):
        request = self.request(user=self.receptionist)
        body = self.payload(request, {"pagada": True})
        with self.assertRaises(APIError):
            writes.submit(request, body)
        request = self.request()
        body = self.payload(request, self.fields(pagada=True, cortesia=True))
        with self.assertRaises(FormErrors):
            writes.submit(request, body)
        self.assertFalse(CitaCliente.objects.exists())

    def test_virtual_courtesy_is_valid_without_payment_or_service_duration_changes(self):
        request = self.request()
        before = self.services["hospital_mia"].duracion_minutos
        body = self.payload(request, self.fields(cortesia=True, cirugia_hora_fin="12:15", cirugia_periodo_fin="PM"))
        result = writes.submit(request, body)
        appointment = CitaCliente.objects.get(pk=result["id"])
        self.assertTrue(appointment.virtual and appointment.cortesia)
        self.assertFalse(appointment.pagada)
        self.assertTrue(appointment.cita_clinica.virtual and appointment.cita_clinica.cortesia)
        self.assertEqual(timezone.localtime(appointment.cirugia_fin_estimada).strftime("%H:%M"), "12:15")
        self.services["hospital_mia"].refresh_from_db()
        self.assertEqual(self.services["hospital_mia"].duracion_minutos, before)

    def test_uneditable_payment_marker_is_preserved_and_opposite_marker_constraint_still_applies(self):
        role = RolSistema.objects.create(codigo="native-appointment-partial-payment", nombre="Edición parcial",
            es_rol_clinico=True, usa_permisos_clinicos_granulares=True,
            usa_permisos_clinicos_v2=True, usa_permisos_acciones_v3=True,
            puede_ver_calendario=True, puede_editar_citas=True, puede_marcar_citas_cortesia=True)
        actor = Usuario.objects.create_user(username="native-appointment-partial-payment", empresa=self.hospital, rol_sistema=role)
        appointment = self.appointment(pagada=True)
        request = self.request(user=actor)
        schema = self.schema_fields(writes.prepare(request, appointment.pk))
        self.assertNotIn("pagada", schema)
        self.assertNotIn("estado", schema)
        body = self.payload(request, {"virtual": False}, appointment.pk)
        writes.submit(request, body, appointment.pk)
        appointment.refresh_from_db()
        self.assertTrue(appointment.pagada)
        self.assertFalse(appointment.virtual)
        body = self.payload(request, {"cortesia": True}, appointment.pk)
        with self.assertRaises(FormErrors):
            writes.submit(request, body, appointment.pk)
        appointment.refresh_from_db()
        self.assertTrue(appointment.pagada)
        self.assertFalse(appointment.cortesia)
        body = self.payload(request, {"estado": "realizada"}, appointment.pk)
        with self.assertRaises(APIError):
            writes.submit(request, body, appointment.pk)

    def test_real_availability_block_and_capacity_rules_keep_conflict_details_private(self):
        BloqueoDisponibilidadMedica.objects.create(
            empresa=self.hospital, profesional=self.professionals["hospital_mia"],
            fecha=date(2030, 1, 4), fecha_fin=date(2030, 1, 4), dia_completo=True,
            motivo="PRIVATE-BLOCK-REASON",
        )
        request = self.request()
        body = self.payload(request)
        with self.assertRaises(FormErrors) as caught:
            writes.submit(request, body)
        self.assertNotIn("PRIVATE-BLOCK", str(caught.exception.field_errors))
        BloqueoDisponibilidadMedica.objects.all().delete()
        therapy = ServicioClinico.objects.create(empresa=self.hospital, nombre="Terapias QA", categoria="tratamiento", duracion_minutos=60)
        for _ in range(3):
            self.appointment(servicio_clinico=therapy)
        request = self.request()
        body = self.payload(request, self.fields(servicio_clinico=str(therapy.pk)))
        with self.assertRaises(FormErrors) as caught:
            writes.submit(request, body)
        self.assertNotIn(self.patients["hospital_mia"].nombre, str(caught.exception.field_errors))
        self.assertEqual(CitaCliente.objects.count(), 3)

    def test_sync_failure_rolls_back_appointment_receipt_and_notification(self):
        request = self.request()
        body = self.payload(request)
        with self.captureOnCommitCallbacks(execute=True) as callbacks:
            with patch("crm.views._sincronizar_cita_clinica", side_effect=RuntimeError("Synthetic sync failure")):
                with self.assertRaises(RuntimeError):
                    writes.submit(request, body)
        self.assertFalse(CitaCliente.objects.exists())
        self.assertFalse(CitaClinica.objects.exists())
        self.assertEqual(callbacks, [])
        self.notify.assert_not_called()
        stored = Session.objects.get(session_key=request.clinica_native_session.session_key).get_decoded()
        self.assertNotIn("result_id", stored[mutations.SESSION_KEY][-1])

    def test_options_are_source_scoped_bounded_and_plain_text(self):
        for index in range(30):
            Paciente.objects.create(empresa=self.hospital, nombre=f"<b>Lookup QA {index:02d}</b>", expediente_codigo=f"NW-{index}")
        request = self.request("medical_spa")
        result = writes.options(request, "paciente", "Lookup QA", page=2, page_size=25)
        self.assertEqual(result["meta"]["total"], 30)
        self.assertEqual(len(result["data"]["items"]), 5)
        self.assertFalse(result["meta"]["has_more"])
        self.assertFalse(any("<" in row["label"] for row in result["data"]["items"]))
        local = writes.options(self.request("medical_spa", self.receptionist), "paciente", "Lookup QA")
        self.assertEqual(local["meta"]["total"], 0)
        for field in ("cliente", "producto", "unknown"):
            with self.assertRaises(ValueError):
                writes.options(request, field)

    def test_original_validation_and_save_are_inherited_not_reimplemented(self):
        self.assertIs(writes._NativeAppointmentForm.clean, CitaClienteForm.clean)
        self.assertIs(writes._NativeAppointmentForm.save, CitaClienteForm.save)
        self.assertIs(writes._NativeAppointmentForm.__init__, CitaClienteForm.__init__)

    def test_existing_audit_signals_keep_native_actor_and_actual_source_company(self):
        request = self.request("medical_spa")
        body = self.payload(request)
        request.method = "POST"
        request.path = "/api/clinica/mobile/v1/agenda/"
        audit_token = set_audit_request(request)
        try:
            result = writes.submit(request, body)
        finally:
            reset_audit_request(audit_token)
        entry = RegistroAuditoria.objects.filter(app_label="crm", modelo="citacliente", objeto_id=str(result["id"]), accion="crear").get()
        self.assertEqual(entry.usuario_id, self.admin.pk)
        self.assertEqual(entry.empresa_id, self.hospital.pk)
        self.assertEqual(entry.metodo_http, "POST")
        self.assertEqual(entry.ruta, "/api/clinica/mobile/v1/agenda/")

    def test_notification_flash_messages_never_enter_the_native_requests_browser_storage(self):
        request = self.request()
        request._messages = BaseStorage(request)
        body = self.payload(request)
        self.notify.side_effect = lambda notifier_request, appointment: messages.success(notifier_request, "Synthetic internal notifier message")
        with self.captureOnCommitCallbacks(execute=True):
            writes.submit(request, body)
        self.notify.assert_called_once()
        notifier_request = self.notify.call_args.args[0]
        self.assertIsNot(notifier_request, request)
        self.assertFalse(request._messages.added_new)
        self.assertTrue(notifier_request._messages.added_new)
