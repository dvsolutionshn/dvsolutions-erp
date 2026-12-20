"""Synthetic original advanced appointment and parent-bound auxiliary parity."""
from copy import deepcopy
import json
from unittest.mock import patch

from django.apps import apps
from django.contrib.sessions.models import Session
from django.core.exceptions import PermissionDenied
from django.db import connection, transaction
from django.http import Http404
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from clinica.models import Paciente, ServicioClinico
from core.models import RolSistema, Usuario
from crm import views as original
from crm.models import CitaCliente, OpcionServicioAgenda
from crm.test_citas_virtuales import _VirtualFixtures

from . import appointment_auxiliaries as aux, appointment_writes as writes, auth, mutations
from .errors import APIError
from . import test_appointment_writes as fixture
from .write_forms import FormErrors


@override_settings(CLINICA_NATIVE_WRITES_ENABLED=True, TIME_ZONE="America/Tegucigalpa")
class NativeAdvancedAppointmentCases(_VirtualFixtures):
    DAY = "2030-01-04"
    request = fixture.NativeAppointmentWriteTests.request
    fields = fixture.NativeAppointmentWriteTests.fields
    payload = fixture.NativeAppointmentWriteTests.payload
    schema_fields = staticmethod(fixture.NativeAppointmentWriteTests.schema_fields)

    def setUp(self):
        super().setUp()
        refreshed = patch.object(auth, "authenticate_request", side_effect=self.refresh)
        refreshed.start()
        self.addCleanup(refreshed.stop)
        self.spa = ServicioClinico.objects.create(empresa=self.hospital, nombre="Spa", categoria="spa", duracion_minutos=60)
        self.therapy = ServicioClinico.objects.create(empresa=self.hospital, nombre="Terapias", categoria="tratamiento", duracion_minutos=60)
        self.camera = ServicioClinico.objects.create(empresa=self.hospital, nombre="Cámara hiperbárica", categoria="tratamiento", duracion_minutos=60)
        self.treatment = ServicioClinico.objects.create(empresa=self.hospital, nombre="Tratamientos", categoria="tratamiento", duracion_minutos=60)

    @staticmethod
    def refresh(request):
        request.user = Usuario.objects.get(pk=request.user.pk)
        return request

    @staticmethod
    def snapshot():
        return {model._meta.label_lower: list(model._base_manager.order_by("pk").values())
            for model in apps.get_models(include_auto_created=True) if model is not Session}

    def child_payload(self, request, kind, fields, appointment_id=None):
        schema = aux.prepare(request, kind, appointment_id)
        return {"fields": fields, "revision": schema["revision"], "submission_key": schema["submission_key"]}

    def patient_fields(self, suffix="1"):
        return {"tipo_id": "dni", "identidad": f"08011999123{suffix.zfill(2)}", "primer_nombre": "Paciente", "primer_apellido": f"Sintético{suffix}",
            "telefono": "99887766", "whatsapp": "99887766", "sexo": "femenino"}

    @staticmethod
    def details():
        return [{"tipo": "spa", "clave": "spa-masaje", "opcion_id": "masaje", "opcion_nombre": "Masaje", "hora": "10:00", "periodo": "AM"},
            {"tipo": "spa", "clave": "spa-sauna", "opcion_id": "sauna", "opcion_nombre": "Sauna", "hora": "11:00", "periodo": "AM"}]

    def test_four_company_schema_options_and_progress_are_domain_read_only(self):
        before = self.snapshot()
        with patch("crm.forms.asegurar_profesionales_agenda_base", side_effect=AssertionError("GET cannot initialize")):
            with CaptureQueriesContext(connection) as capture:
                for slug in self.SLUGS:
                    request = self.request(slug)
                    schema = writes.prepare(request)
                    self.assertEqual(schema["appointment"]["details_enabled"], slug == "hospital_mia")
                    for name in writes._NOTIFICATIONS:
                        field = self.schema_fields(schema)[name]
                        self.assertTrue(field["value"])
                        self.assertTrue(field["read_only"])
                        self.assertIn("original", field["help_text"])
                    aux.prepare(request, "patient")
                data = writes.progress(self.request(), self.patients["hospital_mia"].pk)["data"]
                self.assertEqual(data["therapy_capacity"], 30)
                self.assertEqual(len(data["choices"]), 86)
                writes.options(self.request(), "tratamiento_agenda")
        writes_sql = [row["sql"] for row in capture if row["sql"].lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE"))
            and "django_session" not in row["sql"]]
        self.assertEqual(writes_sql, [])
        self.assertEqual(before, self.snapshot())

    def test_multiple_details_original_save_exact_ids_replay_and_group(self):
        request = self.request()
        body = self.payload(request, self.fields(servicio_clinico=str(self.spa.pk), appointment_details=self.details()))
        with patch.object(writes, "_guardar_cita_formulario", wraps=original._guardar_cita_formulario) as save:
            result = writes.submit(request, body)
            self.assertEqual(result, writes.submit(request, body))
            save.assert_called_once()
        self.assertEqual(result["count"], 2)
        rows = list(CitaCliente.objects.filter(pk__in=result["created_ids"]).order_by("fecha_hora"))
        self.assertEqual([row.opcion_servicio for row in rows], ["Masaje", "Sauna"])
        self.assertEqual([timezone.localtime(row.fecha_hora).hour for row in rows], [10, 11])
        self.assertEqual(len({row.grupo_atencion for row in rows}), 1)
        self.assertTrue(all(row.cita_clinica_id for row in rows))
        stored = Session.objects.get(session_key=request.clinica_native_session.session_key).get_decoded()
        self.assertNotIn("Masaje", json.dumps(stored))

    def test_single_phase_session_and_visible_time_use_original_parser(self):
        request = self.request()
        fields = self.fields(servicio_clinico=str(self.therapy.pk), hora_cita="11:15", appointment_details=[
            {"tipo": "terapias", "clave": "terapia-2-4", "fase": 2, "sesion": 4, "hora": "09:00", "periodo": "AM"}])
        result = writes.submit(request, self.payload(request, fields))
        row = CitaCliente.objects.get(pk=result["id"])
        self.assertEqual((row.fase_servicio, row.sesion_servicio), (2, 4))
        self.assertEqual(timezone.localtime(row.fecha_hora).strftime("%H:%M"), "11:15")

    def test_invalid_duplicate_overlap_foreign_treatment_and_hidden_fields_do_not_save(self):
        foreign = OpcionServicioAgenda.objects.create(empresa=self.companies["medical_spa"], categoria="tratamientos", nombre="Externo")
        vectors = [self.details() * 17, [{**self.details()[0], "empresa": "999"}], [self.details()[0], self.details()[0]],
            [self.details()[0], {**self.details()[1], "hora": "10:00"}],
            [{"tipo": "tratamientos", "clave": f"tratamiento-{foreign.pk}", "opcion_id": str(foreign.pk), "hora": "10:00", "periodo": "AM"}]]
        for index, details in enumerate(vectors):
            request = self.request()
            fields = self.fields(servicio_clinico=str(self.treatment.pk if index == 4 else self.spa.pk), appointment_details=details)
            with self.assertRaises((APIError, FormErrors)):
                writes.submit(request, self.payload(request, fields))
        self.assertFalse(CitaCliente.objects.exists())

    def test_mirror_and_cards_never_acquire_hospital_detail_or_quick_treatment_grants(self):
        for request in (self.request("medical_spa"), self.request("serviciosmedicos"), self.request("medical_spa", self.receptionist)):
            schema = writes.prepare(request)
            self.assertFalse(schema["appointment"]["details_enabled"])
            self.assertFalse(schema["appointment"]["can_create_treatment"])
            with self.assertRaises(PermissionDenied):
                writes.progress(request, self.patients["hospital_mia"].pk)
            with self.assertRaises(PermissionDenied):
                aux.prepare(request, "treatment")
        request = self.request(user=self.receptionist)
        self.assertFalse(writes.prepare(request)["appointment"]["can_create_patient"])
        with self.assertRaises(PermissionDenied):
            aux.prepare(request, "patient")

    def test_original_progress_completion_and_foreign_patient_guards(self):
        self.appointment(servicio_clinico=self.camera, sesion_servicio=3, estado="realizada")
        result = writes.progress(self.request(), self.patients["hospital_mia"].pk)["data"]
        self.assertTrue(next(row for row in result["choices"] if row["key"] == "camara-3")["completed"])
        with self.assertRaises(Http404):
            writes.progress(self.request(), self.patients["medical_spa"].pk)

    def test_inline_patient_uses_exact_quick_form_source_and_parent_grant_survives(self):
        request = self.request("medical_spa")
        parent = writes.prepare(request)
        fields = self.patient_fields()
        payload = self.child_payload(request, "patient", fields)
        result = aux.submit(request, "patient", payload)
        self.assertEqual(result, aux.submit(request, "patient", payload))
        row = Paciente.objects.get(pk=result["id"])
        self.assertEqual(row.empresa_id, self.hospital.pk)
        self.assertEqual(row.cliente.empresa_id, self.hospital.pk)
        self.assertEqual(result["selected"], {"id": row.pk, "label": row.nombre})
        body = {"fields": self.fields(paciente=str(row.pk)), "revision": parent["revision"], "submission_key": parent["submission_key"]}
        self.assertTrue(writes.submit(request, body)["saved"])

    def test_inline_treatment_original_reactivation_and_selection_without_parent_reset(self):
        row = OpcionServicioAgenda.objects.create(empresa=self.hospital, categoria="tratamientos", nombre="Tratamiento previo", activo=False)
        request = self.request()
        parent = writes.prepare(request)
        payload = self.child_payload(request, "treatment", {"nombre": "  Tratamiento   previo "})
        result = aux.submit(request, "treatment", payload)
        self.assertEqual(result["id"], row.pk)
        self.assertEqual(result, aux.submit(request, "treatment", payload))
        row.refresh_from_db()
        self.assertTrue(row.activo)
        details = writes.options(request, "tratamiento_agenda")["data"]["items"][0]["details"]["values"]
        details.update(hora="10:00", periodo="AM")
        body = {"fields": self.fields(servicio_clinico=str(self.treatment.pk), appointment_details=[details]),
            "revision": parent["revision"], "submission_key": parent["submission_key"]}
        self.assertTrue(writes.submit(request, body)["saved"])

    def test_auxiliary_receipt_failure_rolls_back_patient_client_and_audit(self):
        request = self.request()
        payload = self.child_payload(request, "patient", self.patient_fields())
        before = self.snapshot()
        with patch.object(mutations, "_store", side_effect=RuntimeError("Synthetic receipt failure")):
            with self.assertRaises(RuntimeError):
                aux.submit(request, "patient", payload)
        self.assertEqual(before, self.snapshot())

    def test_edit_only_actor_has_aggregate_auxiliary_capability_and_parent_scoped_form(self):
        role = RolSistema.objects.create(codigo="advanced-editonly", nombre="Edit only",
            es_rol_clinico=True, usa_permisos_clinicos_granulares=True, usa_permisos_clinicos_v2=True,
            usa_permisos_acciones_v3=True, puede_ver_calendario=True, puede_editar_citas=True, puede_citas=True)
        actor = Usuario.objects.create_user(username="advanced-editonly", empresa=self.hospital, rol_sistema=role)
        row = self.appointment()
        request = self.request(user=actor)
        self.assertTrue(aux.permissions(request)["agenda_quick_patient"])
        with self.assertRaises(PermissionDenied):
            aux.prepare(request, "patient")
        self.assertEqual(aux.prepare(request, "patient", row.pk)["scope"]["appointment_id"], row.pk)

    def test_revoked_source_or_parent_permission_blocks_fresh_auxiliary_and_receipt(self):
        request = self.request()
        payload = self.child_payload(request, "treatment", {"nombre": "Tratamiento nuevo"})
        request.clinica_native_check_source.return_value = False
        with self.assertRaises(PermissionDenied):
            aux.submit(request, "treatment", payload)
        request.clinica_native_check_source.return_value = True
        aux.submit(request, "treatment", payload)
        Usuario.objects.filter(pk=self.admin.pk).update(es_administrador_empresa=False, rol_sistema=self.readonly)
        with self.assertRaises(PermissionDenied):
            aux.submit(request, "treatment", payload)
