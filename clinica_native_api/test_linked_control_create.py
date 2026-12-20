"""First linked registrations and protected appointment reads; no live transport."""
from copy import deepcopy
from unittest.mock import patch

from django.contrib.sessions.models import Session
from django.core.exceptions import PermissionDenied
from django.db import connection
from django.http import Http404
from django.test import override_settings
from django.test.utils import CaptureQueriesContext

from clinica.models import ServicioClinico
from core.models import Empresa, RegistroAuditoria
from crm.test_citas_virtuales import _VirtualFixtures
from crm.views import _guardar_control_cita_formularios
from . import auth, controls, linked_controls as api, test_linked_controls as fixture, write_forms
from .errors import APIError


@override_settings(CLINICA_NATIVE_WRITES_ENABLED=True)
class NativeLinkedControlCreateTests(_VirtualFixtures):
    actor = fixture.NativeLinkedControlTests.actor
    request = fixture.NativeLinkedControlTests.request
    linked = fixture.NativeLinkedControlTests.linked
    reauthenticate = staticmethod(fixture.NativeLinkedControlTests.reauthenticate)
    payload = staticmethod(fixture.NativeLinkedControlTests.payload)
    snapshot = staticmethod(fixture.NativeLinkedControlTests.snapshot)
    final_fields = fixture.NativeLinkedControlTests.final_fields

    def setUp(self):
        super().setUp()
        self.serial = 0
        guard = patch.object(auth, "authenticate_request", side_effect=self.reauthenticate)
        guard.start()
        self.addCleanup(guard.stop)

    def new_appointment(self, kind="camara_hiperbarica", number=1, slug="hospital_mia"):
        service = ServicioClinico.objects.create(empresa=self.companies[slug],
            nombre="Cámara hiperbárica QA" if kind == "camara_hiperbarica" else "Terapia postquirúrgica QA")
        return self.appointment(slug, servicio_clinico=service, sesion_servicio=number,
            fase_servicio=2 if kind == "terapias_postquirurgicas" else None)

    def create(self, request, appointment, kind, **fields):
        schema = api.prepare_create(request, appointment.pk, kind)
        return api.submit_create(request, appointment.pk, kind, self.payload(schema, **fields)), schema

    def test_four_company_create_forms_actions_and_detail_are_pure_and_scope_is_immutable(self):
        for kind in controls.KINDS:
            appointment = self.new_appointment(kind)
            before = self.snapshot()
            for slug in self.SLUGS:
                request = self.request(slug)
                with CaptureQueriesContext(connection) as captured:
                    schema = api.prepare_create(request, appointment.pk, kind)
                    detail = api.detail(request, appointment.pk, kind)
                    actions = api.by_appointment_actions(request, appointment.pk)
                domain_writes = [row["sql"] for row in captured if row["sql"].lstrip().upper().startswith(
                    ("INSERT", "UPDATE", "DELETE")) and "django_session" not in row["sql"]]
                self.assertEqual(domain_writes, [])
                self.assertEqual(schema["resource_id"], appointment.pk)
                self.assertEqual(schema["scope"], {"patient_id": appointment.paciente_id, "kind": kind,
                    "program_id": None, "session_id": None, "appointment_id": appointment.pk,
                    "source_company_slug": "hospital_mia"})
                self.assertTrue(detail["can_create"])
                self.assertIsNone(detail["linked_control"])
                self.assertEqual(len(actions), 1)
                self.assertTrue(actions[0]["can_read"])
                self.assertTrue(actions[0]["can_create"])
                offered = {field["name"]: field for section in schema["sections"] for field in section["fields"]}
                self.assertTrue(offered["numero_sesion"]["read_only"])
                self.assertFalse(set(offered) & {"cita", "programa_id", "empresa", "paciente", "creado_por"})
            self.assertEqual(before, self.snapshot())

    def test_first_registration_four_selected_companies_reuses_original_save_and_replays_once(self):
        for index, slug in enumerate(self.SLUGS):
            for kind in controls.KINDS:
                appointment, request = self.new_appointment(kind, index + 1), self.request(slug)
                schema = api.prepare_create(request, appointment.pk, kind)
                payload = self.payload(schema, nota_enfermeria="Nota primera atención ficticia")
                with patch.object(api, "_guardar_control_cita_formularios", wraps=_guardar_control_cita_formularios) as save:
                    result = api.submit_create(request, appointment.pk, kind, payload)
                    before = self.snapshot()
                    replay = api.submit_create(request, appointment.pk, kind, payload)
                    save.assert_called_once()
                self.assertEqual(before, self.snapshot())
                self.assertEqual(result["id"], replay["id"])
                self.assertEqual(result["outcome"], "draft")
                self.assertEqual(result["linked_control"]["scope"]["session_id"], result["id"])
                self.assertEqual(result["linked_control"]["scope"]["appointment_id"], appointment.pk)
                model = api._config(kind)["modelo_sesion"]
                session = model.objects.get(pk=result["id"])
                self.assertEqual((session.empresa_id, session.paciente_id, session.cita_id),
                    (self.hospital.pk, appointment.paciente_id, appointment.pk))
                self.assertEqual(session.numero_sesion, index + 1)
                self.assertEqual(api._config(kind)["modelo_programa"].objects.count(), 1)
                self.assertEqual(model.objects.filter(cita=appointment).count(), 1)
                self.assertEqual(RegistroAuditoria.objects.filter(empresa=self.hospital, objeto_id=str(session.pk),
                    modelo=session._meta.model_name,
                    motivo="Primer control con cita desde aplicación clínica nativa").count(), 1)
                self.assertTrue(RegistroAuditoria.objects.filter(objeto_id=str(session.pk)).exists())
                with self.assertRaises(APIError) as caught:
                    api.prepare_create(request, appointment.pk, kind)
                self.assertEqual(caught.exception.code, "linked_control_exists")
                stored = str(Session.objects.get(pk=request.clinica_native_session.session_key).get_decoded())
                self.assertNotIn("Nota primera atención ficticia", stored)
                self.assertNotIn("linked_control'", stored)

    def test_type_day_listing_is_bounded_readonly_and_does_not_build_forms_or_require_calendar(self):
        for kind in controls.KINDS:
            appointments = [self.new_appointment(kind, index + 1) for index in range(3)]
            actor = self.actor(**{api._config(kind)["ver"]: True})
            request = self.request(actor=actor)
            self.assertTrue(api.permissions(request)[f"linked_control_read_{kind}"])
            self.assertFalse(actor.tiene_permiso_erp("puede_ver_calendario", self.hospital))
            before = self.snapshot()
            with patch.object(api, "_appointment_context", side_effect=AssertionError("No forms in list")):
                page = api.listing(request, kind, date="2030-01-04", page_size=1, page=2, q="Virtual")
            self.assertEqual(before, self.snapshot())
            self.assertEqual(page["meta"]["total"], 3)
            self.assertEqual(len(page["data"]["items"]), 1)
            item = page["data"]["items"][0]
            self.assertEqual(item["appointment_id"], appointments[1].pk)
            self.assertFalse(item["control_action"]["can_create"])
            self.assertTrue(item["control_action"]["can_read"])
            self.assertEqual(api.listing(request, kind, date="2030-01-05")["meta"]["total"], 0)
            with self.assertRaises(ValueError):
                api.listing(request, kind, page_size=51)

    def test_first_technical_audit_failure_rolls_back_program_session_and_receipt(self):
        appointment, request = self.new_appointment(), self.request()
        schema = api.prepare_create(request, appointment.pk, "camara_hiperbarica")
        payload = self.payload(schema, nota_enfermeria="Nota no confirmada QA")
        create_audit = RegistroAuditoria.objects.create
        def fail_technical(**kwargs):
            if kwargs.get("motivo") == "Primer control con cita desde aplicación clínica nativa":
                raise RuntimeError("Synthetic mandatory audit unavailable")
            return create_audit(**kwargs)
        before = self.snapshot()
        with patch.object(RegistroAuditoria.objects, "create", side_effect=fail_technical), self.assertRaises(RuntimeError):
            api.submit_create(request, appointment.pk, "camara_hiperbarica", payload)
        self.assertEqual(before, self.snapshot())
        stored = Session.objects.get(pk=request.clinica_native_session.session_key).get_decoded()
        self.assertNotIn("result_id", stored[api.mutations.SESSION_KEY][-1])
        self.assertTrue(api.submit_create(request, appointment.pk, "camara_hiperbarica", payload)["saved"])

    def test_first_complete_finalization_can_replay_locked_result_without_another_save(self):
        for kind in controls.KINDS:
            appointment, request = self.new_appointment(kind), self.request()
            schema = api.prepare_create(request, appointment.pk, kind)
            fields = self.final_fields(kind)
            fields.pop("numero_sesion", None)
            fields.pop("fase", None)
            payload = self.payload(schema, **fields)
            result = api.submit_create(request, appointment.pk, kind, payload)
            self.assertEqual(result["outcome"], "finalized")
            before = self.snapshot()
            replay = api.submit_create(request, appointment.pk, kind, payload)
            self.assertEqual(before, self.snapshot())
            self.assertEqual(replay["id"], result["id"])
            self.assertFalse(replay["linked_control"]["can_edit"])

    def test_source_company_lock_is_fk_compatible_for_first_create_and_existing_edit(self):
        appointment, request = self.new_appointment(), self.request()
        schema = api.prepare_create(request, appointment.pk, "camara_hiperbarica")
        source_lock = Empresa.objects.select_for_update
        with patch.object(Empresa.objects, "select_for_update", wraps=source_lock) as locked:
            result = api.submit_create(request, appointment.pk, "camara_hiperbarica", self.payload(schema))
            self.assertTrue(locked.call_args_list)
            self.assertTrue(all(call.kwargs == {"no_key": True} for call in locked.call_args_list))
        edit = api.prepare(request, appointment.paciente_id, "camara_hiperbarica", result["id"])
        with patch.object(Empresa.objects, "select_for_update", wraps=source_lock) as locked:
            api.submit(request, self.payload(edit, nota_enfermeria="Edición QA"), appointment.paciente_id,
                "camara_hiperbarica", result["id"])
            self.assertTrue(locked.call_args_list)
            self.assertTrue(all(call.kwargs == {"no_key": True} for call in locked.call_args_list))

    def test_first_finalize_falls_back_to_committed_draft_and_then_existing_editor_finalizes(self):
        for kind in controls.KINDS:
            appointment, request = self.new_appointment(kind), self.request()
            result, schema = self.create(request, appointment, kind, accion="finalizar", nota_enfermeria="Borrador QA")
            self.assertEqual(result["outcome"], "draft_saved")
            self.assertFalse(result["finalized"])
            self.assertTrue(result["field_errors"])
            self.assertIsNotNone(result["linked_control"])
            session_id = result["id"]
            edit = api.prepare(request, appointment.paciente_id, kind, session_id)
            fields = self.final_fields(kind)
            fields.pop("numero_sesion", None)
            fields.pop("fase", None)
            completed = api.submit(request, self.payload(edit, **fields), appointment.paciente_id, kind, session_id)
            self.assertEqual(completed["outcome"], "finalized")
            detail = api.detail(request, appointment.pk, kind)
            self.assertTrue(detail["locked"])
            self.assertFalse(detail["can_create"])
            self.assertFalse(detail["linked_control"]["can_edit"])

    def test_readonly_and_area_read_only_can_consult_finalized_without_calendar_or_directory_grants(self):
        session = self.linked(estado="finalizada", nota_enfermeria="Atención finalizada QA")
        for flags in ({"puede_ver_camara_hiperbarica": True},
                {"puede_ver_camara_hiperbarica": True, "puede_escribir_camara_hiperbarica": True,
                 "solo_lectura_clinica": True}):
            actor = self.actor(**flags)
            request = self.request(actor=actor)
            detail = api.detail(request, session.cita_id, "camara_hiperbarica")
            self.assertTrue(detail["locked"])
            self.assertIn("Atención finalizada QA", str(detail["sections"]))
            self.assertFalse(detail["can_create"])
            self.assertFalse(detail["linked_control"]["can_edit"])
            with self.assertRaises(PermissionDenied):
                api.prepare_create(request, session.cita_id, "camara_hiperbarica")

    def test_stale_program_appointment_and_concurrent_existing_session_never_overwrite(self):
        appointment, request = self.new_appointment(), self.request()
        schema = api.prepare_create(request, appointment.pk, "camara_hiperbarica")
        type(appointment).objects.filter(pk=appointment.pk).update(sesion_servicio=2)
        before = self.snapshot()
        with self.assertRaises(APIError) as caught:
            api.submit_create(request, appointment.pk, "camara_hiperbarica", self.payload(schema))
        self.assertEqual(caught.exception.code, "revision_conflict")
        self.assertEqual(before, self.snapshot())
        schema = api.prepare_create(request, appointment.pk, "camara_hiperbarica")
        config = api._config("camara_hiperbarica")
        program = config["modelo_programa"].objects.create(empresa=self.hospital, paciente=appointment.paciente)
        with self.assertRaises(APIError) as caught:
            api.submit_create(request, appointment.pk, "camara_hiperbarica", self.payload(schema))
        self.assertEqual(caught.exception.code, "revision_conflict")
        schema = api.prepare_create(request, appointment.pk, "camara_hiperbarica")
        config["modelo_sesion"].objects.create(empresa=self.hospital, paciente=appointment.paciente,
            programa=program, cita=appointment, numero_sesion=2)
        before = self.snapshot()
        with self.assertRaises(APIError) as caught:
            api.submit_create(request, appointment.pk, "camara_hiperbarica", self.payload(schema))
        self.assertEqual(caught.exception.code, "linked_control_exists")
        self.assertEqual(before, self.snapshot())

    def test_foreign_appointment_patient_classifier_mirror_and_source_gate_fail_closed(self):
        request = self.request()
        foreign = self.new_appointment(slug="medical_spa")
        with self.assertRaises(Http404):
            api.prepare_create(request, foreign.pk, "camara_hiperbarica")
        own = self.new_appointment()
        with self.assertRaises(PermissionDenied):
            api.detail(request, own.pk, "terapias_postquirurgicas")
        type(own).objects.filter(pk=own.pk).update(paciente=self.patients["medical_spa"])
        with self.assertRaises(Http404):
            api.prepare_create(request, own.pk, "camara_hiperbarica")
        own = self.new_appointment()
        mirror = self.request("serviciosmedicos")
        self.professionals["hospital_mia"].nombre = "Otro profesional QA"
        self.professionals["hospital_mia"].save(update_fields=["nombre"])
        with self.assertRaises(Http404):
            api.detail(mirror, own.pk, "camara_hiperbarica")
        def denied(source):
            raise APIError("source_device_authorization_required", "Origen no aprobado", 403)
        request.clinica_native_check_source = denied
        with patch.object(controls, "_integrity") as read:
            with self.assertRaises(APIError):
                api.by_appointment_actions(request, own.pk)
            read.assert_not_called()

    def test_fixed_fields_payload_changes_revocation_and_failed_save_do_not_rearm_or_partially_create(self):
        actor = self.actor(puede_ver_camara_hiperbarica=True, puede_escribir_camara_hiperbarica=True)
        appointment, request = self.new_appointment(), self.request(actor=actor)
        schema = api.prepare_create(request, appointment.pk, "camara_hiperbarica")
        for name in ("numero_sesion", "cita", "programa_id", "empresa", "source_company_slug"):
            with self.assertRaises(APIError):
                api.submit_create(request, appointment.pk, "camara_hiperbarica", self.payload(schema, **{name: "2"}))
        payload = self.payload(schema, nota_enfermeria="Fallo sintético QA")
        before = self.snapshot()
        def fail(*args, **kwargs):
            _guardar_control_cita_formularios(*args, **kwargs)
            raise RuntimeError("Synthetic audit/storage failure")
        with patch.object(api, "_guardar_control_cita_formularios", side_effect=fail), self.assertRaises(RuntimeError):
            api.submit_create(request, appointment.pk, "camara_hiperbarica", payload)
        self.assertEqual(before, self.snapshot())
        saved = api.submit_create(request, appointment.pk, "camara_hiperbarica", payload)
        changed = deepcopy(payload)
        changed["fields"]["nota_enfermeria"] = "Changed replay QA"
        with self.assertRaises(APIError) as caught:
            api.submit_create(request, appointment.pk, "camara_hiperbarica", changed)
        self.assertEqual(caught.exception.code, "submission_conflict")
        type(actor.rol_sistema).objects.filter(pk=actor.rol_sistema_id).update(puede_escribir_camara_hiperbarica=False)
        with self.assertRaises(PermissionDenied):
            api.submit_create(request, appointment.pk, "camara_hiperbarica", payload)
        self.assertEqual(api._config("camara_hiperbarica")["modelo_sesion"].objects.get(pk=saved["id"]).nota_enfermeria,
            "Fallo sintético QA")
