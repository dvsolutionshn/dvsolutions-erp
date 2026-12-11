"""Synthetic notes through existing specialty forms; no clinical transports."""

from copy import deepcopy
from datetime import datetime, timezone as datetime_timezone
import json
from unittest.mock import Mock, patch

from django.contrib.sessions.backends.db import SessionStore
from django.contrib.sessions.models import Session
from django.core.exceptions import PermissionDenied
from django.db import connection
from django.http import Http404
from django.test import RequestFactory, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from clinica.forms import HistoriaClinicaEspecialidadForm
from clinica.models import ClasificacionAlopecia, HistoriaClinicaEspecialidad, Paciente, ProfesionalSalud
from clinica.views import _guardar_historia_formulario
from core.audit_context import reset_audit_request, set_audit_request
from core.models import RegistroAuditoria, RolSistema, Usuario
from facturacion.models import Cliente
from crm.models import ProgramaCamaraHiperbarica, ProgramaTerapiaPostQuirurgica, SesionCamaraHiperbarica, SesionTerapiaPostQuirurgica
from crm.test_citas_virtuales import _VirtualFixtures

from . import auth, history_writes as writes, mutations
from .errors import APIError
from .write_forms import FormErrors


@override_settings(CLINICA_NATIVE_WRITES_ENABLED=True, TIME_ZONE="America/Tegucigalpa")
class NativeHistoryWriteTests(_VirtualFixtures):
    NOW = datetime(2026, 12, 10, 18, tzinfo=datetime_timezone.utc)

    def setUp(self):
        super().setUp()
        for patient in self.patients.values():
            patient.sexo = "masculino"
            patient.save(update_fields=["sexo"])
        patch.object(auth, "authenticate_request", side_effect=self.reauthenticate).start()
        self.addCleanup(patch.stopall)

    @staticmethod
    def reauthenticate(request):
        request.user = Usuario.objects.get(pk=request.user.pk)
        return request

    def request(self, slug="hospital_mia", actor=None):
        request = RequestFactory().get("/api/clinica/mobile/v1/patients/1/notes/specialty/enfermeria/form/")
        request.user = actor or self.admin
        request.empresa_erp = self.companies[slug]
        session = SessionStore()
        session.update({"clinica_audience": auth.AUDIENCE, "clinica_user": str(request.user.pk),
                        "clinica_company": request.empresa_erp.pk})
        session.save()
        request.clinica_native_session = session
        return request

    @staticmethod
    def fields(schema):
        return {field["name"]: field for section in schema["sections"] for field in section["fields"]}

    def note_fields(self, kind, **changes):
        data = {"fecha_atencion": "2030-01-04T10:00", "estado": "borrador"}
        if kind == "enfermeria":
            data["observaciones"] = "Nota sintética de enfermería"
        else:
            data.update(historia_enfermedad_actual="Evolución sintética", plan_tratamiento="Plan sintético")
        if kind == "capilar":
            data["alopecia_grado"] = "I"
        data.update(changes)
        return data

    def payload(self, request, kind, *, patient=None, note=None, fields=None):
        patient = patient or self.patients[request.empresa_erp.slug]
        schema = writes.prepare(request, patient.pk, kind, note.pk if note else None)
        return {"fields": self.note_fields(kind) if fields is None else fields,
                "revision": schema["revision"], "submission_key": schema["submission_key"]}

    def submit(self, request, kind, payload, *, patient=None, note=None):
        patient = patient or self.patients[request.empresa_erp.slug]
        return writes.submit(request, payload, patient.pk, kind, note.pk if note else None)

    def note(self, kind="enfermeria", slug="hospital_mia", **changes):
        values = {"empresa": self.companies[slug], "paciente": self.patients[slug],
                  "tipo": kind, "observaciones": "Nota original sintética", "creado_por": self.admin}
        values.update(changes)
        return HistoriaClinicaEspecialidad.objects.create(**values)

    @staticmethod
    def snapshot():
        return tuple(list(model.objects.order_by("pk").values()) for model in (
            HistoriaClinicaEspecialidad, ClasificacionAlopecia, Paciente, ProfesionalSalud,
            ProgramaCamaraHiperbarica, ProgramaTerapiaPostQuirurgica,
            SesionCamaraHiperbarica, SesionTerapiaPostQuirurgica, RegistroAuditoria,
        ))

    def test_default_off_foreign_scope_inactive_and_readonly_deny(self):
        request = self.request()
        with override_settings(CLINICA_NATIVE_WRITES_ENABLED=False):
            self.assertFalse(writes.permissions(request)["clinical_note_create"])
            with self.assertRaises(APIError) as caught:
                writes.prepare(request, self.patients["hospital_mia"].pk, "enfermeria")
            self.assertEqual(caught.exception.code, "native_writes_disabled")
        self.assertFalse(writes.permissions(self.request(actor=self.reader))["clinical_note_create"])
        with self.assertRaises(PermissionDenied):
            writes.prepare(self.request(actor=self.reader), self.patients["hospital_mia"].pk, "enfermeria")
        with self.assertRaises(Http404):
            writes.prepare(request, self.patients["medical_spa"].pk, "enfermeria")
        with self.assertRaises(Http404):
            writes.prepare(request, self.patients["hospital_mia"].pk, "general")
        Usuario.objects.filter(pk=self.admin.pk).update(retirado_control=True)
        self.admin.refresh_from_db()
        self.assertFalse(writes.can_create(self.request(), "enfermeria"))

    def test_schema_all_seven_types_in_four_companies_is_readonly_and_not_raw_json(self):
        before = self.snapshot()
        for slug in self.SLUGS:
            request = self.request(slug)
            for kind in writes.CREATE_TYPES:
                with self.subTest(company=slug, kind=kind), CaptureQueriesContext(connection) as recorded:
                    schema = writes.prepare(request, self.patients[slug].pk, kind)
                self.assertEqual(schema["scope"], {"patient_id": self.patients[slug].pk, "namespace": "specialty", "note_type": kind})
                self.assertEqual(schema["patient"], {"id": self.patients[slug].pk, "name": self.patients[slug].nombre})
                self.assertIsNone(schema["resource_id"])
                fields = self.fields(schema)
                self.assertLessEqual(len(fields), 150)
                self.assertFalse(set(fields) & {"datos_especialidad", "profesional", "creado_por", "actualizado_por", "empresa", "paciente"})
                self.assertFalse([row["sql"] for row in recorded
                                  if row["sql"].lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE"))
                                  and any(table in row["sql"] for table in ("clinica_", "crm_", "core_registroauditoria"))])
        self.assertEqual(before, self.snapshot())

    def test_seven_note_types_create_in_each_own_company_not_in_calendar_owner(self):
        for slug in self.SLUGS:
            request = self.request(slug)
            for kind in sorted(writes.CREATE_TYPES):
                with self.subTest(company=slug, kind=kind):
                    result = self.submit(request, kind, self.payload(request, kind))
                    note = HistoriaClinicaEspecialidad.objects.get(pk=result["id"])
                    self.assertEqual((note.empresa_id, note.paciente_id, note.tipo),
                                     (self.companies[slug].pk, self.patients[slug].pk, kind))
                    self.assertEqual(note.creado_por_id, self.admin.pk)
                    self.assertEqual(note.actualizado_por_id, self.admin.pk)
        self.assertEqual(HistoriaClinicaEspecialidad.objects.count(), 28)
        self.assertFalse(ProgramaCamaraHiperbarica.objects.exists())
        self.assertFalse(ProgramaTerapiaPostQuirurgica.objects.exists())
        self.assertFalse(SesionCamaraHiperbarica.objects.exists())
        self.assertFalse(SesionTerapiaPostQuirurgica.objects.exists())

    def test_edit_nine_types_preserves_json_and_does_not_clear_unpresented_fields(self):
        request = self.request()
        for kind in sorted(writes.EDIT_TYPES):
            with self.subTest(kind=kind):
                note = self.note(kind, datos_especialidad={"_legacy_attachment": "synthetic-existing-reference", "retired_answer": "retained"})
                fields = {"observaciones": "Nota actualizada"} if kind == "enfermeria" else {"historia_enfermedad_actual": "Actualización sintética"}
                if kind == "capilar":
                    fields["alopecia_grado"] = "I"
                body = self.payload(request, kind, note=note, fields=fields)
                result = self.submit(request, kind, body, note=note)
                self.assertEqual(result["id"], note.pk)
                note.refresh_from_db()
                self.assertEqual(note.datos_especialidad["_legacy_attachment"], "synthetic-existing-reference")
                self.assertEqual(note.datos_especialidad["retired_answer"], "retained")

    def test_autorship_is_session_bound_and_creator_remains_original_on_edit(self):
        self.professionals["hospital_mia"].usuario = self.admin
        self.professionals["hospital_mia"].save(update_fields=["usuario"])
        request = self.request()
        result = self.submit(request, "enfermeria", self.payload(request, "enfermeria"))
        note = HistoriaClinicaEspecialidad.objects.get(pk=result["id"])
        self.assertEqual(note.profesional_id, self.professionals["hospital_mia"].pk)
        editor = Usuario.objects.create_user(username="native-note-editor", empresa=self.hospital, es_administrador_empresa=True)
        professional = ProfesionalSalud.objects.create(empresa=self.hospital, usuario=editor, nombre="Profesional sintético")
        editor_request = self.request(actor=editor)
        body = self.payload(editor_request, "enfermeria", note=note, fields={"observaciones": "Editada"})
        self.submit(editor_request, "enfermeria", body, note=note)
        note.refresh_from_db()
        self.assertEqual(note.creado_por_id, self.admin.pk)
        self.assertEqual(note.actualizado_por_id, editor.pk)
        self.assertEqual(note.profesional_id, professional.pk)
        body = self.payload(editor_request, "enfermeria", note=note, fields={"creado_por": str(editor.pk)})
        with self.assertRaises(APIError):
            self.submit(editor_request, "enfermeria", body, note=note)

    def test_structured_capture_uses_original_choice_fields_and_original_validation(self):
        request = self.request()
        schema = writes.prepare(request, self.patients["hospital_mia"].pk, "capilar")
        fields = self.fields(schema)
        self.assertEqual(fields["capilar_patron_clinico"]["type"], "multichoice")
        body = self.payload(request, "capilar", fields=self.note_fields("capilar", capilar_patron_clinico=["otro"]))
        with self.assertRaises(FormErrors) as caught:
            self.submit(request, "capilar", body)
        self.assertIn("capilar_patron_clinico_otros", caught.exception.field_errors)
        self.assertFalse(HistoriaClinicaEspecialidad.objects.exists())
        body = self.payload(request, "capilar", fields=self.note_fields("capilar", capilar_patron_clinico=["otro"], capilar_patron_clinico_otros="Patrón sintético"))
        result = self.submit(request, "capilar", body)
        note = HistoriaClinicaEspecialidad.objects.get(pk=result["id"])
        self.assertEqual(note.datos_especialidad["capilar_patron_clinico"], ["otro"])
        self.assertEqual(note.datos_especialidad["capilar_patron_clinico_otros"], "Patrón sintético")
        self.assertTrue(ClasificacionAlopecia.objects.filter(historia=note).exists())

    def test_baseline_toggle_controls_bound_constructor_and_only_changes_new_snapshot(self):
        request = self.request()
        first_data = self.note_fields("capilar", capilar_patron_clinico=["otro"], capilar_patron_clinico_otros="Primera respuesta")
        first = HistoriaClinicaEspecialidad.objects.get(pk=self.submit(request, "capilar", self.payload(request, "capilar", fields=first_data))["id"])
        first_snapshot = deepcopy(first.datos_especialidad)
        schema = writes.prepare(request, first.paciente_id, "capilar")
        self.assertEqual(self.fields(schema)["capilar_patron_clinico"]["enabled_if"], {"field": "editar_respuestas_base", "value": True})
        # The original bound constructor ignores attempted answer changes when
        # the explicit existing toggle remains off.
        second_data = self.note_fields("capilar", capilar_patron_clinico=[], capilar_patron_clinico_otros="Injected without toggle")
        second = HistoriaClinicaEspecialidad.objects.get(pk=self.submit(request, "capilar", self.payload(request, "capilar", fields=second_data))["id"])
        self.assertEqual(second.datos_especialidad["capilar_patron_clinico_otros"], "Primera respuesta")
        third_data = self.note_fields("capilar", editar_respuestas_base=True, capilar_patron_clinico=["otro"], capilar_patron_clinico_otros="Cambio explícito")
        third = HistoriaClinicaEspecialidad.objects.get(pk=self.submit(request, "capilar", self.payload(request, "capilar", fields=third_data))["id"])
        self.assertEqual(third.datos_especialidad["capilar_patron_clinico_otros"], "Cambio explícito")
        first.refresh_from_db()
        self.assertEqual(first.datos_especialidad, first_snapshot)

    def test_first_capture_and_current_shared_plan_concurrency_fail_without_overwrite(self):
        request = self.request()
        stale = self.payload(request, "capilar")
        other = self.note_fields("capilar", capilar_patron_clinico=["otro"], capilar_patron_clinico_otros="Otra captura")
        self.submit(request, "capilar", self.payload(request, "capilar", fields=other))
        with self.assertRaises(APIError) as caught:
            self.submit(request, "capilar", stale)
        self.assertEqual(caught.exception.code, "revision_conflict")
        self.assertEqual(HistoriaClinicaEspecialidad.objects.count(), 1)
        stale = self.payload(request, "terapias")
        self.note("terapias", plan_tratamiento="Nuevo plan", datos_especialidad={"_plan_compartido": True})
        with self.assertRaises(APIError) as caught:
            self.submit(request, "terapias", stale)
        self.assertEqual(caught.exception.code, "revision_conflict")

    def test_hidden_version_raw_json_and_upload_fields_are_not_accepted(self):
        request = self.request()
        for name, value in (("version_respuestas_base", "forged"), ("datos_especialidad", "{}"), ("fotos", "fixture.jpg")):
            with self.subTest(field=name):
                body = self.payload(request, "capilar", fields={name: value})
                with self.assertRaises(APIError):
                    self.submit(request, "capilar", body)
        self.assertFalse(HistoriaClinicaEspecialidad.objects.exists())

    def test_retired_answers_and_original_json_are_preserved_in_partial_edit(self):
        note = self.note("capilar", datos_especialidad={"capilar_patron_clinico": ["retired-choice"], "retired-question": "retained"})
        request = self.request()
        body = self.payload(request, "capilar", note=note, fields={"historia_enfermedad_actual": "Actualización", "alopecia_grado": "I"})
        self.submit(request, "capilar", body, note=note)
        note.refresh_from_db()
        self.assertEqual(note.datos_especialidad["capilar_patron_clinico"], ["retired-choice"])
        self.assertEqual(note.datos_especialidad["retired-question"], "retained")

    def test_consumed_receipt_cannot_cross_note_type_or_patient(self):
        request = self.request()
        body = self.payload(request, "enfermeria")
        saved = self.submit(request, "enfermeria", body)
        self.assertEqual(self.submit(request, "enfermeria", body), saved)
        with self.assertRaises(APIError):
            self.submit(request, "terapias", body)
        other = Paciente.objects.create(empresa=self.hospital, nombre="Otro paciente sintético", expediente_codigo="NATIVE-NOTE-OTHER")
        with self.assertRaises(APIError):
            self.submit(request, "enfermeria", body, patient=other)
        self.assertEqual(HistoriaClinicaEspecialidad.objects.count(), 1)

    def test_nursing_finalization_confirmation_and_locked_state_are_existing_rules(self):
        request = self.request()
        schema = writes.prepare(request, self.patients["hospital_mia"].pk, "enfermeria")
        self.assertEqual(schema["submit_confirmation"]["field"], "estado")
        self.assertEqual(schema["submit_confirmation"]["value"], "finalizada")
        result = self.submit(request, "enfermeria", self.payload(request, "enfermeria", fields=self.note_fields("enfermeria", estado="finalizada")))
        note = HistoriaClinicaEspecialidad.objects.get(pk=result["id"])
        self.assertTrue(note.bloqueada)
        self.assertFalse(writes.can_edit(request, self.patients["hospital_mia"], note))
        with self.assertRaises(PermissionDenied):
            writes.prepare(request, note.paciente_id, note.tipo, note.pk)
        other = self.note("terapias", estado="finalizada")
        self.assertTrue(writes.can_edit(request, self.patients["hospital_mia"], other))

    def test_finalize_edit_unknown_result_can_confirm_receipt_but_never_save_twice(self):
        request = self.request()
        note = self.note()
        body = self.payload(request, "enfermeria", note=note, fields={"estado": "finalizada"})
        with patch.object(writes, "_guardar_historia_formulario", wraps=_guardar_historia_formulario) as saved:
            result = self.submit(request, "enfermeria", body, note=note)
            audit_count = RegistroAuditoria.objects.count()
            self.assertEqual(self.submit(request, "enfermeria", body, note=note), result)
            self.assertEqual(saved.call_count, 1)
            self.assertEqual(RegistroAuditoria.objects.count(), audit_count)
        with self.assertRaises(APIError):
            self.submit(request, "enfermeria", {**body, "fields": {"observaciones": "Different payload"}}, note=note)
        Usuario.objects.filter(pk=self.admin.pk).update(es_administrador_empresa=False, rol_sistema=self.readonly)
        with self.assertRaises(PermissionDenied):
            self.submit(request, "enfermeria", body, note=note)

    def test_grant_opened_before_someone_else_finalizes_cannot_modify_locked_note(self):
        request = self.request()
        note = self.note()
        body = self.payload(request, "enfermeria", note=note, fields={"observaciones": "Unsubmitted edit"})
        HistoriaClinicaEspecialidad.objects.filter(pk=note.pk).update(estado="finalizada")
        with self.assertRaises(APIError) as caught:
            self.submit(request, "enfermeria", body, note=note)
        self.assertEqual(caught.exception.status, 409)
        note.refresh_from_db()
        self.assertEqual(note.observaciones, "Nota original sintética")

    def test_foreign_note_or_professional_never_enters_edit_form(self):
        request = self.request()
        foreign = self.note(slug="medical_spa")
        with self.assertRaises(Http404):
            writes.prepare(request, self.patients["hospital_mia"].pk, foreign.tipo, foreign.pk)
        note = self.note(profesional=self.professionals["medical_spa"])
        with self.assertRaises(Http404):
            writes.prepare(request, note.paciente_id, note.tipo, note.pk)

    def test_limited_area_role_cannot_access_private_followups_or_other_specialties(self):
        role = RolSistema.objects.create(codigo="native-notes-nurse", nombre="Enfermería sintética",
            es_rol_clinico=True, usa_permisos_clinicos_granulares=True,
            usa_permisos_clinicos_v2=True, usa_permisos_acciones_v3=True,
            puede_ver_pacientes=True, puede_ver_enfermeria=True, puede_escribir_enfermeria=True,
            puede_ver_terapias=True, puede_escribir_terapias=True,
            puede_escribir_camara_hiperbarica=True, puede_escribir_postquirurgicas=True)
        actor = Usuario.objects.create_user(username="native-notes-nurse", empresa=self.hospital, rol_sistema=role)
        request = self.request(actor=actor)
        self.assertTrue(writes.can_create(request, "enfermeria"))
        self.assertFalse(writes.can_create(request, "capilar"))
        self.assertFalse(writes.can_create(request, "camara_hiperbarica"))
        self.assertFalse(writes.can_create(request, "terapias_postquirurgicas"))
        nursing = self.note()
        self.assertTrue(writes.can_edit(request, self.patients["hospital_mia"], nursing))
        private = self.note("terapias", historia_enfermedad_actual="PRIVATE")
        self.assertFalse(writes.can_edit(request, self.patients["hospital_mia"], private))
        shared = self.note("terapias", datos_especialidad={"_plan_compartido": True})
        self.assertFalse(writes.can_edit(request, self.patients["hospital_mia"], shared))
        with self.assertRaises(PermissionDenied):
            writes.prepare(request, private.paciente_id, private.tipo, private.pk)

    def test_legacy_expediente_and_granular_area_permissions_do_not_gain_global_rights(self):
        legacy_role = RolSistema.objects.create(codigo="native-notes-legacy", nombre="Legado", puede_expediente_clinico=True)
        legacy = Usuario.objects.create_user(username="native-notes-legacy", empresa=self.hospital, rol_sistema=legacy_role)
        self.assertTrue(writes.can_create(self.request(actor=legacy), "cirugia_plastica"))
        role = RolSistema.objects.create(codigo="native-notes-create-capilar", nombre="Captura capilar",
            es_rol_clinico=True, usa_permisos_clinicos_granulares=True,
            usa_permisos_clinicos_v2=True, usa_permisos_acciones_v3=True,
            puede_ver_pacientes=True, puede_crear_capilar=True)
        actor = Usuario.objects.create_user(username="native-notes-create-capilar", empresa=self.hospital, rol_sistema=role)
        request = self.request(actor=actor)
        self.assertTrue(writes.can_create(request, "capilar"))
        self.assertFalse(writes.can_create(request, "cirugia_plastica"))
        self.assertFalse(writes.can_edit(request, self.patients["hospital_mia"], self.note("capilar")))

    def test_save_failure_rolls_back_note_classification_patient_and_receipt(self):
        patient = self.patients["hospital_mia"]
        patient.sexo = ""
        patient.save(update_fields=["sexo"])
        request = self.request()
        fields = self.note_fields("capilar", paciente_sexo_confirmado="masculino")
        body = self.payload(request, "capilar", fields=fields)
        before = self.snapshot()
        with patch("clinica.views._actualizar_sexo_paciente_desde_capilar", side_effect=RuntimeError("Synthetic transaction failure")):
            with self.assertRaises(RuntimeError):
                self.submit(request, "capilar", body)
        self.assertEqual(before, self.snapshot())
        stored = Session.objects.get(session_key=request.clinica_native_session.session_key).get_decoded()
        self.assertNotIn("result_id", stored[mutations.SESSION_KEY][-1])

    def test_original_web_create_and_native_use_same_shared_save_helper(self):
        url = reverse("clinica_crear_historia_especialidad", args=[self.hospital.slug, self.patients["hospital_mia"].pk, "enfermeria"])
        with patch("clinica.views._guardar_historia_formulario", wraps=_guardar_historia_formulario) as saved:
            response = self.client.post(url, self.note_fields("enfermeria"))
            self.assertEqual(response.status_code, 302)
            self.assertEqual(saved.call_count, 1)
        request = self.request()
        body = self.payload(request, "enfermeria")
        with patch.object(writes, "_guardar_historia_formulario", wraps=_guardar_historia_formulario) as saved:
            self.submit(request, "enfermeria", body)
            self.assertEqual(saved.call_count, 1)

    def test_existing_audits_keep_patient_company_and_native_actor(self):
        request = self.request("medical_spa")
        body = self.payload(request, "enfermeria")
        request.method = "POST"
        token = set_audit_request(request)
        try:
            result = self.submit(request, "enfermeria", body)
        finally:
            reset_audit_request(token)
        entry = RegistroAuditoria.objects.filter(app_label="clinica", modelo="historiaclinicaespecialidad", objeto_id=str(result["id"]), accion="crear").get()
        self.assertEqual(entry.empresa_id, self.companies["medical_spa"].pk)
        self.assertEqual(entry.usuario_id, self.admin.pk)

    def test_long_legacy_text_is_readonly_and_preserved_on_partial_edit(self):
        text = "x" * 16001
        note = self.note(observaciones=text)
        request = self.request()
        schema = writes.prepare(request, note.paciente_id, note.tipo, note.pk)
        self.assertTrue(self.fields(schema)["observaciones"]["read_only"])
        body = self.payload(request, note.tipo, note=note, fields={"fecha_atencion": "2030-01-05T11:00"})
        self.submit(request, note.tipo, body, note=note)
        note.refresh_from_db()
        self.assertEqual(note.observaciones, text)

    def test_helper_and_constructor_reuse_original_validation_and_execute_in_transaction(self):
        patient = self.patients["hospital_mia"]
        form = HistoriaClinicaEspecialidadForm(self.note_fields("enfermeria"), empresa=self.hospital,
            usuario=self.admin, tipo="enfermeria", paciente=patient)
        self.assertTrue(form.is_valid(), form.errors)
        original = form.save
        def saving(*args, **kwargs):
            self.assertTrue(connection.in_atomic_block)
            self.assertEqual(kwargs, {"commit": False})
            return original(*args, **kwargs)
        with patch.object(form, "save", side_effect=saving) as saved:
            note = _guardar_historia_formulario(form, self.hospital, patient, "enfermeria", self.admin)
            saved.assert_called_once_with(commit=False)
        self.assertTrue(note.pk)

    def test_cards_only_role_cannot_bypass_the_original_clinical_middleware_boundary(self):
        role = RolSistema.objects.create(codigo="native-notes-cards-only", nombre="Tarjetas contradictorias",
            es_rol_clinico=True, usa_permisos_clinicos_granulares=True,
            usa_permisos_clinicos_v2=True, usa_permisos_acciones_v3=True,
            solo_tarjetas_pacientes=True, puede_ver_pacientes=True,
            puede_crear_capilar=True, puede_editar_capilar=True,
            puede_ver_enfermeria=True, puede_escribir_enfermeria=True)
        actor = Usuario.objects.create_user(username="native-notes-cards-only", empresa=self.hospital, rol_sistema=role)
        request = self.request(actor=actor)
        note = self.note()
        self.assertFalse(writes.can_create(request, "capilar"))
        self.assertFalse(writes.can_edit(request, self.patients["hospital_mia"], note))
        with self.assertRaises(PermissionDenied):
            writes.prepare(request, note.paciente_id, note.tipo)

    def test_create_only_role_does_not_receive_existing_answers_it_cannot_read(self):
        self.note("capilar", datos_especialidad={"capilar_patron_clinico": ["otro"], "capilar_patron_clinico_otros": "PRIVATE-OLD-ANSWERS"})
        role = RolSistema.objects.create(codigo="native-notes-initial-capture", nombre="Sólo captura",
            es_rol_clinico=True, usa_permisos_clinicos_granulares=True,
            usa_permisos_clinicos_v2=True, usa_permisos_acciones_v3=True,
            puede_ver_pacientes=True, puede_crear_capilar=True)
        actor = Usuario.objects.create_user(username="native-notes-initial-capture", empresa=self.hospital, rol_sistema=role)
        request = self.request(actor=actor)
        schema = writes.prepare(request, self.patients["hospital_mia"].pk, "capilar")
        fields = self.fields(schema)
        self.assertNotIn("editar_respuestas_base", fields)
        self.assertNotIn("capilar_patron_clinico", fields)
        self.assertNotIn("PRIVATE-OLD-ANSWERS", json.dumps(schema))
        body = self.payload(request, "capilar", fields=self.note_fields("capilar"))
        result = self.submit(request, "capilar", body)
        note = HistoriaClinicaEspecialidad.objects.get(pk=result["id"])
        self.assertEqual(note.datos_especialidad["capilar_patron_clinico_otros"], "PRIVATE-OLD-ANSWERS")

    def test_imported_foreign_or_orphan_patient_client_blocks_schema_and_stale_submit_without_repair(self):
        patient = self.patients["hospital_mia"]
        original_client = Paciente.objects.filter(pk=patient.pk).values_list("cliente_id", flat=True).get()
        Paciente.objects.filter(pk=patient.pk).update(sexo="")
        foreign = Cliente.objects.create(empresa=self.companies["virtual_outside"], nombre="Cliente externo sintético")
        request = self.request()
        body = self.payload(request, "capilar", fields=self.note_fields("capilar", paciente_sexo_confirmado="masculino"))
        try:
            for invalid_id in (foreign.pk, 2**62):
                with self.subTest(client_id=invalid_id):
                    # Imported contradictory data, never a real patient edit.
                    Paciente.objects.filter(pk=patient.pk).update(cliente_id=invalid_id)
                    before = self.snapshot(), list(Cliente.objects.order_by("pk").values())
                    with patch.object(writes, "_form", side_effect=AssertionError("No form may load before integrity validation")):
                        with self.assertRaises(Http404):
                            writes.prepare(request, patient.pk, "capilar")
                        with self.assertRaises(Http404):
                            self.submit(request, "capilar", body)
                    self.assertEqual(before, (self.snapshot(), list(Cliente.objects.order_by("pk").values())))
                    self.assertEqual(Paciente.objects.get(pk=patient.pk).cliente_id, invalid_id)
                    self.assertEqual(Paciente.objects.get(pk=patient.pk).sexo, "")
                    self.assertFalse(HistoriaClinicaEspecialidad.objects.exists())
                    self.assertFalse(ClasificacionAlopecia.objects.exists())
                    stored = Session.objects.get(session_key=request.clinica_native_session.session_key).get_decoded()
                    self.assertNotIn("result_id", stored[mutations.SESSION_KEY][-1])
        finally:
            # Preserve valid synthetic FK state before SQLite's teardown check.
            Paciente.objects.filter(pk=patient.pk).update(cliente_id=original_client)

    def test_missing_create_action_is_denied_before_any_patient_existence_lookup(self):
        request = self.request(actor=self.reader)
        for patient_id in (self.patients["hospital_mia"].pk, 2**62):
            with self.subTest(patient_id=patient_id), CaptureQueriesContext(connection) as recorded:
                with self.assertRaises(PermissionDenied):
                    writes.prepare(request, patient_id, "enfermeria")
            self.assertFalse([row["sql"] for row in recorded if 'FROM "clinica_paciente"' in row["sql"]])
