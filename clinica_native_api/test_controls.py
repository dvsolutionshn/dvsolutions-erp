"""Synthetic direct camera/postoperative parity; no transport or patient data."""

from datetime import time
from unittest.mock import patch

from django import forms
from django.contrib.sessions.backends.db import SessionStore
from django.core.exceptions import PermissionDenied
from django.db import connection
from django.http import Http404
from django.test import RequestFactory, override_settings
from django.test.utils import CaptureQueriesContext

from clinica.models import HistoriaClinicaEspecialidad
from clinica.views import _guardar_control_especial_formularios
from core.models import Empresa, RegistroAuditoria, RolSistema, Usuario
from crm.test_citas_virtuales import _VirtualFixtures

from . import auth, controls as controls, mutations, write_forms
from .errors import APIError


@override_settings(CLINICA_NATIVE_WRITES_ENABLED=True)
class NativeControlsTests(_VirtualFixtures):
    def setUp(self):
        super().setUp()
        self.serial = 0
        mocked = patch.object(auth, "authenticate_request", side_effect=self.reauthenticate)
        mocked.start()
        self.addCleanup(mocked.stop)

    @staticmethod
    def reauthenticate(request):
        request.user = Usuario.objects.get(pk=request.user.pk)
        request.empresa_erp = Empresa.objects.get(pk=request.empresa_erp.pk)
        request.clinica_native_session = SessionStore(request.clinica_native_session.session_key)
        return request

    def request(self, slug="hospital_mia", actor=None):
        request = RequestFactory().get("/api/clinica/mobile/v1/patients/1/controls/camara_hiperbarica/", secure=True)
        request.user, request.empresa_erp = actor or self.admin, self.companies[slug]
        session = SessionStore()
        session.update({"clinica_audience": auth.AUDIENCE, "clinica_user": str(request.user.pk), "clinica_company": request.empresa_erp.pk})
        session.save()
        request.clinica_native_session = session
        return request

    def actor(self, *, legacy=False, **flags):
        self.serial += 1
        role = RolSistema.objects.create(codigo=f"native-control-{self.serial}", nombre="Control sintético",
            es_rol_clinico=True, usa_permisos_clinicos_granulares=not legacy,
            usa_permisos_clinicos_v2=not legacy, usa_permisos_acciones_v3=not legacy, **flags)
        user = Usuario.objects.create_user(username=f"native-control-{self.serial}", empresa=self.hospital, rol_sistema=role)
        user.empresas_acceso.add(*(self.companies[slug] for slug in self.SLUGS))
        return user

    @staticmethod
    def parameters(schema):
        return {key: value for key, value in schema["scope"].items() if key not in {"patient_id", "kind"}}

    @staticmethod
    def payload(schema, **fields):
        return {"fields": {"numero_sesion": "1", "accion": "borrador", **fields},
                "revision": schema["revision"], "submission_key": schema["submission_key"]}

    def create(self, request=None, kind="camara_hiperbarica", **fields):
        request = request or self.request()
        patient = self.patients[request.empresa_erp.slug]
        schema = controls.prepare(request, patient.pk, kind)
        response = controls.submit(request, self.payload(schema, **fields), patient.pk, kind, **self.parameters(schema))
        return controls.CONTROLES_APP[kind][3].objects.get(pk=response["id"]), request

    @staticmethod
    def snapshot():
        models = [RegistroAuditoria, HistoriaClinicaEspecialidad]
        for kind in controls.KINDS:
            models.extend(controls.CONTROLES_APP[kind][2:4])
        return tuple(list(model.objects.order_by("pk").values()) for model in models)

    def final_fields(self, kind):
        cls = controls.CONTROLES_APP[kind][5]
        form = cls()
        result = {"accion": "finalizar", "numero_sesion": "1"}
        for name in cls.CAMPOS_REQUERIDOS_FINALIZAR:
            field = form.fields[name]
            if isinstance(field, forms.MultipleChoiceField):
                result[name] = [next(str(value) for value, label in field.choices if value)]
            elif isinstance(field, forms.TimeField):
                result[name] = "11:00" if name == "hora_finalizacion" else "10:00"
            elif isinstance(field, forms.IntegerField):
                result[name] = "3" if name == "escala_dolor" else "30"
            else:
                result[name] = "Prueba QA"
        if kind == "terapias_postquirurgicas":
            result["fase"] = "1"
        return result

    def test_schemas_four_companies_use_original_fields_and_no_business_writes(self):
        before = self.snapshot()
        for slug in self.SLUGS:
            for kind in controls.KINDS:
                schema = controls.prepare(self.request(slug), self.patients[slug].pk, kind)
                offered = {field["name"] for section in schema["sections"] for field in section["fields"]}
                expected = set(controls.CONTROLES_APP[kind][4].base_fields) | set(controls.CONTROLES_APP[kind][5].base_fields) | {"accion"}
                self.assertEqual(offered, expected)
                self.assertEqual(schema["scope"]["patient_id"], self.patients[slug].pk)
                self.assertEqual(schema["scope"]["phase"], 1 if kind == "terapias_postquirurgicas" else None)
                self.assertEqual(schema["submit_confirmation"]["value"], "finalizar")
                self.assertFalse(offered.intersection({"empresa", "paciente", "cita", "creado_por", "fecha_sesion"}))
        self.assertEqual(before, self.snapshot())

    def test_original_save_helper_is_reused_in_both_controls_and_four_companies(self):
        for slug in self.SLUGS:
            for kind in controls.KINDS:
                with self.subTest(slug=slug, kind=kind), patch.object(controls, "_guardar_control_especial_formularios", wraps=_guardar_control_especial_formularios) as shared:
                    session, request = self.create(self.request(slug), kind, cirugia="Cirugía ficticia", nota_enfermeria="Nota sintética")
                shared.assert_called_once()
                self.assertEqual(session.empresa_id, request.empresa_erp.pk)
                self.assertEqual(session.paciente_id, self.patients[slug].pk)
                self.assertIsNone(session.cita_id)
                self.assertEqual(session.creado_por_id, self.admin.pk)
                self.assertEqual(session.programa.actualizado_por_id, self.admin.pk)
                self.assertEqual(session.nota_enfermeria, "Nota sintética")

    def test_combined_program_and_session_validation_returns_original_errors_without_write(self):
        request, patient = self.request(), self.patients["hospital_mia"]
        schema = controls.prepare(request, patient.pk, "camara_hiperbarica")
        before = self.snapshot()
        with self.assertRaises(write_forms.FormErrors) as caught:
            controls.submit(request, self.payload(schema, programa="otro", programa_otro="", numero_sesion="23"), patient.pk,
                            "camara_hiperbarica", **self.parameters(schema))
        self.assertIn("programa_otro", caught.exception.field_errors)
        self.assertIn("numero_sesion", caught.exception.field_errors)
        self.assertEqual(before, self.snapshot())

    def test_incomplete_finalization_never_autosaves_any_draft(self):
        for kind in controls.KINDS:
            request, patient = self.request(), self.patients["hospital_mia"]
            schema = controls.prepare(request, patient.pk, kind)
            before = self.snapshot()
            with self.assertRaises(write_forms.FormErrors) as caught:
                controls.submit(request, self.payload(schema, accion="finalizar"), patient.pk, kind, **self.parameters(schema))
            self.assertIn("firma_enfermeria", caught.exception.field_errors)
            self.assertEqual(before, self.snapshot())

    def test_finalization_blocks_edits_but_exact_receipt_confirms_without_a_second_save(self):
        for kind in controls.KINDS:
            request, patient = self.request(), self.patients["hospital_mia"]
            schema = controls.prepare(request, patient.pk, kind)
            payload = self.payload(schema, **self.final_fields(kind))
            try:
                first = controls.submit(request, payload, patient.pk, kind, **self.parameters(schema))
            except write_forms.FormErrors as error:
                self.fail(f"Synthetic {kind}: {error.field_errors} / {error.non_field_errors}")
            session = controls.CONTROLES_APP[kind][3].objects.get(pk=first["id"])
            self.assertTrue(session.bloqueada)
            before = self.snapshot()
            self.assertEqual(controls.submit(request, payload, patient.pk, kind, **self.parameters(schema)), first)
            self.assertEqual(before, self.snapshot())
            with self.assertRaises(APIError) as caught:
                controls.prepare(request, patient.pk, kind, session_id=session.pk)
            self.assertEqual(caught.exception.code, "control_locked")

    def test_edit_partial_fields_preserves_signatures_authorship_and_immutable_selected_scope(self):
        for kind in controls.KINDS:
            session, request = self.create(kind=kind, firma_enfermeria="Firma anterior", nota_enfermeria="Nota anterior")
            schema = controls.prepare(request, session.paciente_id, kind, session_id=session.pk)
            payload = {"fields": {"numero_sesion": "2", "nota_enfermeria": "Nota actualizada"}, "revision": schema["revision"], "submission_key": schema["submission_key"]}
            result = controls.submit(request, payload, session.paciente_id, kind, **self.parameters(schema))
            session.refresh_from_db()
            self.assertEqual(session.numero_sesion, 2)
            self.assertEqual(session.firma_enfermeria, "Firma anterior")
            self.assertEqual(session.creado_por_id, self.admin.pk)
            self.assertEqual(controls.submit(request, payload, session.paciente_id, kind, **self.parameters(schema)), result)

    def test_stale_program_or_session_cannot_overwrite_recent_changes(self):
        session, request = self.create()
        schema = controls.prepare(request, session.paciente_id, "camara_hiperbarica", session_id=session.pk)
        type(session.programa).objects.filter(pk=session.programa_id).update(indicacion="Cambio reciente ficticio")
        before = self.snapshot()
        with self.assertRaises(APIError) as caught:
            controls.submit(request, self.payload(schema), session.paciente_id, "camara_hiperbarica", **self.parameters(schema))
        self.assertEqual(caught.exception.code, "revision_conflict")
        self.assertEqual(before, self.snapshot())

    def test_cross_number_conflict_uses_original_checker_and_rollback(self):
        session, request = self.create(numero_sesion_adicional="2")
        schema = controls.prepare(request, session.paciente_id, "camara_hiperbarica", program_id=session.programa_id, number=2)
        before = self.snapshot()
        with self.assertRaises(write_forms.FormErrors):
            controls.submit(request, self.payload(schema, numero_sesion="2"), session.paciente_id, "camara_hiperbarica", **self.parameters(schema))
        self.assertEqual(before, self.snapshot())

    def test_slot_increment_original_receipt_only_adds_capacity_not_a_clinical_row(self):
        session, request = self.create(kind="terapias_postquirurgicas")
        schema = controls.prepare_slot(request, session.paciente_id, "terapias_postquirurgicas", session.programa_id)
        self.assertEqual(set(schema["scope"]), {"patient_id", "kind", "program_id"})
        payload = {"fields": {"confirmar": True}, "revision": schema["revision"], "submission_key": schema["submission_key"]}
        result = controls.submit_slot(request, payload, session.paciente_id, "terapias_postquirurgicas", session.programa_id)
        session.programa.refresh_from_db()
        self.assertEqual(session.programa.sesiones_habilitadas, 31)
        self.assertEqual(type(session).objects.count(), 1)
        self.assertEqual(controls.submit_slot(request, payload, session.paciente_id, "terapias_postquirurgicas", session.programa_id), result)
        session.programa.refresh_from_db()
        self.assertEqual(session.programa.sesiones_habilitadas, 31)

    def test_board_empty_readonly_and_slot_pagination_are_bounded_without_writes(self):
        reader = self.actor(puede_ver_camara_hiperbarica=True, puede_ver_postquirurgicas=True, solo_lectura_clinica=True)
        for kind in controls.KINDS:
            empty = controls.listing(self.request(actor=reader), self.patients["hospital_mia"].pk, kind)
            self.assertEqual(empty["data"]["programs"], [])
            self.assertFalse(empty["data"]["can_register"])
            session, unused = self.create(kind=kind)
            if kind == "terapias_postquirurgicas":
                type(session.programa).objects.filter(pk=session.programa_id).update(sesiones_habilitadas=100000)
            before = self.snapshot()
            board = controls.board(self.request(actor=reader), session.paciente_id, kind, session.programa_id, page_size=10)
            self.assertEqual(len(board["data"]["slots"]), 10)
            self.assertFalse(board["data"]["can_register"])
            self.assertFalse(board["data"]["can_add_slot"])
            self.assertTrue(board["meta"]["has_more"])
            self.assertEqual(before, self.snapshot())

    def test_card_only_readonly_cross_type_and_company_permissions_deny_writes(self):
        for flags in ({"solo_tarjetas_pacientes": True}, {"solo_lectura_clinica": True}):
            actor = self.actor(puede_ver_camara_hiperbarica=True, puede_escribir_camara_hiperbarica=True, **flags)
            with self.assertRaises(PermissionDenied):
                controls.prepare(self.request(actor=actor), self.patients["hospital_mia"].pk, "camara_hiperbarica")
        actor = self.actor(puede_escribir_camara_hiperbarica=True)
        caps = controls.permissions(self.request(actor=actor))
        self.assertTrue(caps["control_write_camara_hiperbarica"])
        self.assertFalse(caps["control_write_terapias_postquirurgicas"])
        with self.assertRaises(PermissionDenied):
            controls.prepare(self.request(actor=actor), self.patients["hospital_mia"].pk, "terapias_postquirurgicas")
        with self.assertRaises(Http404):
            controls.prepare(self.request(), self.patients["medical_spa"].pk, "camara_hiperbarica")
        with override_settings(CLINICA_NATIVE_WRITES_ENABLED=False), self.assertRaises(PermissionDenied):
            controls.prepare(self.request(), self.patients["hospital_mia"].pk, "camara_hiperbarica")

    def test_current_permissions_are_rechecked_even_for_a_prior_receipt(self):
        actor = self.actor(puede_escribir_camara_hiperbarica=True)
        request = self.request(actor=actor)
        patient = self.patients["hospital_mia"]
        schema = controls.prepare(request, patient.pk, "camara_hiperbarica")
        payload = self.payload(schema)
        controls.submit(request, payload, patient.pk, "camara_hiperbarica", **self.parameters(schema))
        RolSistema.objects.filter(pk=actor.rol_sistema_id).update(puede_escribir_camara_hiperbarica=False)
        before = self.snapshot()
        with self.assertRaises(PermissionDenied):
            controls.submit(request, payload, patient.pk, "camara_hiperbarica", **self.parameters(schema))
        self.assertEqual(before, self.snapshot())

    def test_foreign_or_orphan_program_and_appointment_are_denied_before_projection(self):
        session, request = self.create()
        for changes in ({"programa_id": 999999}, {"cita_id": 999999}, {"empresa_id": self.companies["medical_spa"].pk}):
            type(session).objects.filter(pk=session.pk).update(**changes)
            try:
                with self.assertRaises(PermissionDenied):
                    controls.listing(request, session.paciente_id, "camara_hiperbarica")
            finally:
                type(session).objects.filter(pk=session.pk).update(programa_id=session.programa_id, cita_id=None, empresa_id=self.hospital.pk)

    def test_linked_appointment_remains_read_only_and_original_scope_is_not_mirrored(self):
        for slug in self.SLUGS:
            session, request = self.create(self.request(slug))
            appointment = self.appointment(slug, titulo="Cámara hiperbárica", servicio_clinico=None)
            type(session).objects.filter(pk=session.pk).update(cita=appointment)
            detail = controls.detail(request, session.paciente_id, "camara_hiperbarica", session.pk)
            self.assertTrue(detail["appointment_linked"])
            self.assertFalse(detail["can_edit"])
            if slug != "hospital_mia":
                self.assertEqual(detail["sections"], [])
            with self.assertRaises(APIError) as caught:
                controls.prepare(request, session.paciente_id, "camara_hiperbarica", session_id=session.pk)
            self.assertEqual(caught.exception.code, "linked_control_read_only")
            session.refresh_from_db()
            self.assertEqual(session.cita_id, appointment.pk)

    def test_original_save_failure_rolls_back_program_session_and_receipt(self):
        request, patient = self.request(), self.patients["hospital_mia"]
        schema = controls.prepare(request, patient.pk, "camara_hiperbarica")
        before = self.snapshot()
        with patch.object(controls.CONTROLES_APP["camara_hiperbarica"][3], "save", side_effect=RuntimeError("Synthetic failure")):
            with self.assertRaises(RuntimeError):
                controls.submit(request, self.payload(schema), patient.pk, "camara_hiperbarica", **self.parameters(schema))
        self.assertEqual(before, self.snapshot())
        session = SessionStore(request.clinica_native_session.session_key)
        self.assertFalse(any("result_id" in grant for grant in session[mutations.SESSION_KEY]))

    def test_original_post_time_fields_and_non_empty_care_rules_are_preserved(self):
        request, patient = self.request(), self.patients["hospital_mia"]
        schema = controls.prepare(request, patient.pk, "terapias_postquirurgicas")
        with self.assertRaises(write_forms.FormErrors) as caught:
            controls.submit(request, self.payload(schema, hora_inicio="bad", cuidados_realizados=["otro"], cuidado_otro=""),
                            patient.pk, "terapias_postquirurgicas", **self.parameters(schema))
        self.assertIn("hora_inicio", caught.exception.field_errors)
        self.assertIn("cuidado_otro", caught.exception.field_errors)

    def test_partial_post_edit_preserves_existing_time_objects_and_exposes_minute_widgets(self):
        session, request = self.create(kind="terapias_postquirurgicas", hora_inicio="10:00", hora_finalizacion="11:00")
        type(session).objects.filter(pk=session.pk).update(hora_inicio=time(10, 0, 37))
        schema = controls.prepare(request, session.paciente_id, "terapias_postquirurgicas", session_id=session.pk)
        fields = {field["name"]: field for section in schema["sections"] for field in section["fields"]}
        self.assertEqual(fields["hora_inicio"]["value"], "10:00")
        payload = {"fields": {"nota_enfermeria": "Nota conservando horario"}, "revision": schema["revision"], "submission_key": schema["submission_key"]}
        controls.submit(request, payload, session.paciente_id, "terapias_postquirurgicas", **self.parameters(schema))
        session.refresh_from_db()
        self.assertEqual(session.hora_inicio, time(10, 0, 37))
        self.assertEqual(session.hora_finalizacion, time(11, 0))

    def test_nested_imported_json_selections_are_not_stringified_in_forms_or_detail(self):
        session, request = self.create(kind="terapias_postquirurgicas")
        type(session).objects.filter(pk=session.pk).update(estado_paciente={"private": "not-a-selection"})
        with self.assertRaises(PermissionDenied):
            controls.prepare(request, session.paciente_id, "terapias_postquirurgicas", session_id=session.pk)
        with self.assertRaises(PermissionDenied):
            controls.detail(request, session.paciente_id, "terapias_postquirurgicas", session.pk)

    def test_imported_duplicate_additional_numbers_are_rejected_instead_of_expanding_a_page(self):
        session, request = self.create(kind="terapias_postquirurgicas", numero_sesion_adicional="2")
        type(session).objects.create(programa=session.programa, empresa=self.hospital,
            paciente=self.patients["hospital_mia"], fase=1, numero_sesion=3, numero_sesion_adicional=2)
        with self.assertRaises(PermissionDenied):
            controls.board(request, session.paciente_id, "terapias_postquirurgicas", session.programa_id)
