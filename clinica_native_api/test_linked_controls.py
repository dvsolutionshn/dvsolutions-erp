"""Synthetic source-scoped linked controls; no accounts, transport or PHI."""

from unittest.mock import patch

from django.contrib.sessions.backends.db import SessionStore
from django.contrib.sessions.models import Session
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.test import override_settings
from django.urls import reverse

from clinica.models import ServicioClinico
from core.models import Empresa, RegistroAuditoria, Usuario
from crm import test_citas_virtuales as virtual_tests
from crm.views import _guardar_control_cita_formularios

from . import auth, controls, linked_controls, test_controls as control_tests, write_forms
from .errors import APIError


@override_settings(CLINICA_NATIVE_WRITES_ENABLED=True)
class NativeLinkedControlTests(virtual_tests._VirtualFixtures):
    actor = control_tests.NativeControlsTests.actor
    final_fields = control_tests.NativeControlsTests.final_fields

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
        request = control_tests.NativeControlsTests.request(self, slug, actor)
        request.clinica_native_check_source = lambda source: True
        return request

    def linked(self, kind="camara_hiperbarica", slug="hospital_mia", number=1, **fields):
        company, patient = self.companies[slug], self.patients[slug]
        service = ServicioClinico.objects.create(empresa=company,
            nombre="Cámara hiperbárica QA" if kind == "camara_hiperbarica" else "Terapia postquirúrgica QA")
        appointment = self.appointment(slug, servicio_clinico=service, sesion_servicio=number,
            fase_servicio=2 if kind == "terapias_postquirurgicas" else None)
        config = linked_controls._config(kind)
        program = config["modelo_programa"].objects.create(empresa=company, paciente=patient, creado_por=self.admin)
        session = config["modelo_sesion"].objects.create(empresa=company, paciente=patient, programa=program,
            cita=appointment, numero_sesion=number, creado_por=self.admin,
            **({"fase": 2} if kind == "terapias_postquirurgicas" else {}), **fields)
        return session

    @staticmethod
    def payload(schema, **fields):
        return {"fields": fields, "revision": schema["revision"], "submission_key": schema["submission_key"]}

    @staticmethod
    def snapshot():
        models = [RegistroAuditoria]
        for kind in controls.KINDS:
            models.extend(controls.CONTROLES_APP[kind][2:4])
        return tuple(list(model.objects.order_by("pk").values()) for model in models)

    def test_four_selected_companies_delegate_only_existing_hospital_session_without_business_get_writes(self):
        for kind in controls.KINDS:
            session = self.linked(kind)
            before = self.snapshot()
            for slug in self.SLUGS:
                request = self.request(slug)
                schema = linked_controls.prepare(request, session.paciente_id, kind, session.pk)
                self.assertEqual(schema["resource_id"], session.pk)
                self.assertEqual(schema["scope"], {"patient_id": session.paciente_id, "kind": kind,
                    "program_id": session.programa_id, "session_id": session.pk, "appointment_id": session.cita_id,
                    "source_company_slug": "hospital_mia"})
                offered = {field["name"]: field for section in schema["sections"] for field in section["fields"]}
                self.assertTrue(offered["numero_sesion"]["read_only"])
                if kind == "terapias_postquirurgicas":
                    self.assertTrue(offered["fase"]["read_only"])
                descriptor = linked_controls.descriptor(request, session.paciente_id, kind, session.pk)
                self.assertTrue(descriptor["can_edit"])
                self.assertEqual(descriptor["source_company"]["slug"], "hospital_mia")
                self.assertEqual(linked_controls.by_appointment(request, session.cita_id), [descriptor])
            self.assertEqual(before, self.snapshot())

    def test_draft_partial_edit_four_companies_uses_original_save_and_preserves_ownership_link_and_fixed_metadata(self):
        for slug in self.SLUGS:
            for kind in controls.KINDS:
                session = self.linked(kind, firma_enfermeria="Firma previa QA")
                request = self.request(slug)
                schema = linked_controls.prepare(request, session.paciente_id, kind, session.pk)
                with patch.object(linked_controls, "_guardar_control_cita_formularios", wraps=_guardar_control_cita_formularios) as shared:
                    result = linked_controls.submit(request, self.payload(schema, nota_enfermeria=f"Nota QA {slug}"),
                        session.paciente_id, kind, session.pk)
                shared.assert_called_once()
                session.refresh_from_db()
                self.assertEqual({key: result[key] for key in ("id", "saved", "outcome", "finalized")},
                    {"id": session.pk, "saved": True, "outcome": "draft", "finalized": False})
                self.assertFalse(result.get("field_errors"))
                self.assertEqual(session.empresa_id, self.hospital.pk)
                self.assertEqual(session.cita_id, schema["scope"]["appointment_id"])
                self.assertEqual(session.numero_sesion, 1)
                self.assertEqual(session.firma_enfermeria, "Firma previa QA")
                self.assertEqual(session.creado_por_id, self.admin.pk)
                self.assertEqual(session.actualizado_por_id, self.admin.pk)
                self.assertEqual(session.nota_enfermeria, f"Nota QA {slug}")

    def test_incomplete_finalization_is_explicit_committed_draft_with_receipt_and_no_phi_session_cache(self):
        for kind in controls.KINDS:
            session, request = self.linked(kind), self.request()
            schema = linked_controls.prepare(request, session.paciente_id, kind, session.pk)
            payload = self.payload(schema, accion="finalizar", nota_enfermeria="PRIVATE-DRAFT-QA")
            first = linked_controls.submit(request, payload, session.paciente_id, kind, session.pk)
            session.refresh_from_db()
            self.assertFalse(first["finalized"])
            self.assertTrue(first["saved"])
            self.assertEqual(first["outcome"], "draft_saved")
            self.assertIn("firma_enfermeria", first["field_errors"])
            self.assertEqual(session.estado, "borrador")
            self.assertEqual(session.nota_enfermeria, "PRIVATE-DRAFT-QA")
            before = self.snapshot()
            replay = linked_controls.submit(request, payload, session.paciente_id, kind, session.pk)
            self.assertEqual(replay["id"], session.pk)
            self.assertEqual(replay["outcome"], "draft_saved")
            self.assertTrue(replay["errors_need_reload"])
            self.assertNotIn("field_errors", replay)
            self.assertEqual(before, self.snapshot())
            decoded = str(Session.objects.get(session_key=request.clinica_native_session.session_key).get_decoded())
            self.assertNotIn("PRIVATE-DRAFT-QA", decoded)
            self.assertNotIn("field_errors", decoded)
            self.assertNotIn("firma_enfermeria", decoded)

    def test_complete_finalize_locks_and_exact_receipt_does_not_finalize_twice(self):
        for kind in controls.KINDS:
            session, request = self.linked(kind), self.request()
            schema = linked_controls.prepare(request, session.paciente_id, kind, session.pk)
            fields = self.final_fields(kind)
            fields.pop("numero_sesion", None)
            fields.pop("fase", None)
            payload = self.payload(schema, **fields)
            result = linked_controls.submit(request, payload, session.paciente_id, kind, session.pk)
            session.refresh_from_db()
            self.assertEqual(result["outcome"], "finalized")
            self.assertTrue(result["finalized"])
            self.assertTrue(session.bloqueada)
            before = self.snapshot()
            replay = linked_controls.submit(request, payload, session.paciente_id, kind, session.pk)
            self.assertEqual({key: replay[key] for key in ("id", "saved", "outcome", "finalized")},
                             {key: result[key] for key in ("id", "saved", "outcome", "finalized")})
            self.assertEqual(before, self.snapshot())
            with self.assertRaises(APIError) as caught:
                linked_controls.prepare(request, session.paciente_id, kind, session.pk)
            self.assertEqual(caught.exception.code, "control_locked")

    def test_invalid_program_or_invalid_draft_never_autosaves(self):
        for kind in controls.KINDS:
            session, request = self.linked(kind), self.request()
            for fields in ({"fecha_cirugia": "invalid", "accion": "finalizar"},
                           {"numero_sesion_adicional": "0", "accion": "finalizar"}):
                schema = linked_controls.prepare(request, session.paciente_id, kind, session.pk)
                before = self.snapshot()
                with self.assertRaises(write_forms.FormErrors):
                    linked_controls.submit(request, self.payload(schema, **fields), session.paciente_id, kind, session.pk)
                self.assertEqual(before, self.snapshot())

    def test_fixed_fields_and_managed_ids_are_never_assignable(self):
        for kind in controls.KINDS:
            session, request = self.linked(kind), self.request()
            for name in ("numero_sesion", "cita", "programa_id", "empresa", "creado_por", "source_company_slug", *(("fase",) if kind == "terapias_postquirurgicas" else ())):
                schema = linked_controls.prepare(request, session.paciente_id, kind, session.pk)
                before = self.snapshot()
                with self.assertRaises(APIError) as caught:
                    linked_controls.submit(request, self.payload(schema, **{name: "2"}), session.paciente_id, kind, session.pk)
                self.assertEqual(caught.exception.code, "invalid_request")
                self.assertEqual(before, self.snapshot())

    def test_stale_appointment_program_and_session_changes_conflict_without_overwrite(self):
        for target in ("appointment", "program", "session"):
            session, request = self.linked(), self.request()
            schema = linked_controls.prepare(request, session.paciente_id, "camara_hiperbarica", session.pk)
            model, identifier, changes = ((type(session.cita), session.cita_id, {"sesion_servicio": 2}) if target == "appointment"
                else (type(session.programa), session.programa_id, {"cirugia": "Cambio QA"}) if target == "program"
                else (type(session), session.pk, {"nota_enfermeria": "Cambio QA"}))
            model.objects.filter(pk=identifier).update(**changes)
            before = self.snapshot()
            with self.assertRaises(APIError) as caught:
                linked_controls.submit(request, self.payload(schema, nota_enfermeria="Intento QA"), session.paciente_id, "camara_hiperbarica", session.pk)
            self.assertEqual(caught.exception.code, "revision_conflict")
            self.assertEqual(before, self.snapshot())

    def test_original_duplicate_additional_number_prevents_both_save_and_autosave(self):
        for kind in controls.KINDS:
            session, request = self.linked(kind), self.request()
            type(session).objects.create(empresa=self.hospital, paciente=session.paciente, programa=session.programa,
                numero_sesion=3, **({"fase": 2} if kind == "terapias_postquirurgicas" else {}))
            for action in ("borrador", "finalizar"):
                schema = linked_controls.prepare(request, session.paciente_id, kind, session.pk)
                before = self.snapshot()
                with self.assertRaises(write_forms.FormErrors):
                    linked_controls.submit(request, self.payload(schema, numero_sesion_adicional="3", accion=action), session.paciente_id, kind, session.pk)
                self.assertEqual(before, self.snapshot())

    def test_hospital_area_writer_needs_neither_calendar_read_nor_appointment_edit(self):
        writer = self.actor(puede_ver_camara_hiperbarica=True, puede_escribir_camara_hiperbarica=True)
        session = self.linked()
        request = self.request(actor=writer)
        schema = linked_controls.prepare(request, session.paciente_id, "camara_hiperbarica", session.pk)
        self.assertFalse(writer.tiene_permiso_erp("puede_ver_calendario", self.hospital))
        self.assertFalse(writer.tiene_permiso_erp("puede_editar_citas", self.hospital))
        result = linked_controls.submit(request, self.payload(schema, nota_enfermeria="Enfermería QA"), session.paciente_id, "camara_hiperbarica", session.pk)
        self.assertTrue(result["saved"])

    def test_read_write_readonly_cards_and_legacy_policy_intersection(self):
        for flags, allowed in (({"puede_ver_camara_hiperbarica": True}, False),
            ({"puede_escribir_camara_hiperbarica": True}, False),
            ({"puede_ver_camara_hiperbarica": True, "puede_escribir_camara_hiperbarica": True}, True),
            ({"puede_ver_camara_hiperbarica": True, "puede_escribir_camara_hiperbarica": True, "solo_lectura_clinica": True}, False),
            ({"puede_ver_camara_hiperbarica": True, "puede_escribir_camara_hiperbarica": True, "solo_lectura_agenda": True}, False),
            ({"puede_ver_camara_hiperbarica": True, "puede_escribir_camara_hiperbarica": True, "solo_tarjetas_pacientes": True}, False)):
            writer, session = self.actor(**flags), self.linked()
            with self.subTest(flags=flags):
                request = self.request(actor=writer)
                if allowed:
                    linked_controls.prepare(request, session.paciente_id, "camara_hiperbarica", session.pk)
                else:
                    with self.assertRaises(PermissionDenied):
                        linked_controls.prepare(request, session.paciente_id, "camara_hiperbarica", session.pk)
        for flags, allowed in (({"puede_citas": True}, False), ({"puede_pacientes": True}, False),
                               ({"puede_citas": True, "puede_pacientes": True}, True)):
            user, session = self.actor(legacy=True, **flags), self.linked()
            if allowed:
                linked_controls.prepare(self.request(actor=user), session.paciente_id, "camara_hiperbarica", session.pk)
            else:
                with self.assertRaises(PermissionDenied):
                    linked_controls.prepare(self.request(actor=user), session.paciente_id, "camara_hiperbarica", session.pk)

    def test_satellite_owned_linked_sessions_do_not_gain_hospital_editing(self):
        for slug in self.SLUGS[1:]:
            for kind in controls.KINDS:
                session = self.linked(kind, slug)
                with self.assertRaises(Http404):
                    linked_controls.prepare(self.request(slug), session.paciente_id, kind, session.pk)

    def test_source_gate_precedes_clinical_queries_and_survives_descriptor_boundary(self):
        session = self.linked()
        request = self.request("serviciosmedicos")
        def denied(source):
            raise APIError("source_device_authorization_required", "Se requiere autorización del equipo.", 403)
        request.clinica_native_check_source = denied
        with patch.object(linked_controls, "_config", wraps=linked_controls._config), patch.object(controls, "_integrity") as integrity:
            for operation in (lambda: linked_controls.prepare(request, session.paciente_id, "camara_hiperbarica", session.pk),
                              lambda: linked_controls.descriptor(request, session.paciente_id, "camara_hiperbarica", session.pk),
                              lambda: linked_controls.by_appointment(request, session.cita_id)):
                with self.assertRaises(APIError) as caught:
                    operation()
                self.assertEqual(caught.exception.code, "source_device_authorization_required")
            integrity.assert_not_called()

    def test_mirror_filter_and_foreign_or_orphaned_relations_fail_closed(self):
        session = self.linked()
        type(session.cita).objects.filter(pk=session.cita_id).update(profesional_salud=self.professionals["medical_spa"])
        before = self.snapshot()
        with self.assertRaises(Http404):
            linked_controls.prepare(self.request(), session.paciente_id, "camara_hiperbarica", session.pk)
        self.assertEqual(before, self.snapshot())
        session = self.linked()
        self.professionals["hospital_mia"].nombre = "Otro profesional QA"
        self.professionals["hospital_mia"].save(update_fields=["nombre"])
        with self.assertRaises(Http404):
            linked_controls.prepare(self.request("serviciosmedicos"), session.paciente_id, "camara_hiperbarica", session.pk)
        # Other central clinics do not invent Servicios' professional predicate.
        linked_controls.prepare(self.request("medical_spa"), session.paciente_id, "camara_hiperbarica", session.pk)

    def test_permission_revocation_blocks_existing_grant_and_receipt(self):
        writer = self.actor(puede_ver_camara_hiperbarica=True, puede_escribir_camara_hiperbarica=True)
        session, request = self.linked(), self.request(actor=writer)
        schema = linked_controls.prepare(request, session.paciente_id, "camara_hiperbarica", session.pk)
        payload = self.payload(schema, nota_enfermeria="Nota QA")
        linked_controls.submit(request, payload, session.paciente_id, "camara_hiperbarica", session.pk)
        type(writer.rol_sistema).objects.filter(pk=writer.rol_sistema_id).update(puede_escribir_camara_hiperbarica=False)
        before = self.snapshot()
        with self.assertRaises(PermissionDenied):
            linked_controls.submit(request, payload, session.paciente_id, "camara_hiperbarica", session.pk)
        self.assertEqual(before, self.snapshot())

    def test_failed_shared_save_rolls_back_data_and_does_not_consume_grant(self):
        session, request = self.linked(), self.request()
        schema = linked_controls.prepare(request, session.paciente_id, "camara_hiperbarica", session.pk)
        payload = self.payload(schema, nota_enfermeria="Nota QA")
        original = _guardar_control_cita_formularios
        def fail(*args, **kwargs):
            original(*args, **kwargs)
            raise RuntimeError("Synthetic storage failure")
        before = self.snapshot()
        with patch.object(linked_controls, "_guardar_control_cita_formularios", side_effect=fail), self.assertRaises(RuntimeError):
            linked_controls.submit(request, payload, session.paciente_id, "camara_hiperbarica", session.pk)
        self.assertEqual(before, self.snapshot())
        self.assertTrue(linked_controls.submit(request, payload, session.paciente_id, "camara_hiperbarica", session.pk)["saved"])

    def test_original_web_post_still_uses_shared_helper_and_autosaves_incomplete_finalize(self):
        for kind, route in (("camara_hiperbarica", "agenda_camara_hiperbarica_guardar"),
                            ("terapias_postquirurgicas", "agenda_terapias_postquirurgicas_guardar")):
            session = self.linked(kind)
            data = {"accion": "finalizar", "programa_id": str(session.programa_id), "numero_sesion": "1",
                    "nota_enfermeria": "Borrador web QA"}
            if kind == "terapias_postquirurgicas":
                data["fase"] = "2"
            with patch("crm.views._guardar_control_cita_formularios", wraps=_guardar_control_cita_formularios) as shared:
                response = self.client.post(reverse(route, args=["hospital_mia", session.cita_id]), data)
            self.assertEqual(response.status_code, 200)
            shared.assert_called_once()
            session.refresh_from_db()
            self.assertEqual(session.estado, "borrador")
            self.assertEqual(session.nota_enfermeria, "Borrador web QA")
