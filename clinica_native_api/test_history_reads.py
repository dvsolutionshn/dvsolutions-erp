"""Synthetic clinical projections; no real patients, files or transports."""

from datetime import datetime, timedelta, timezone as datetime_timezone
import json
from unittest.mock import patch

from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import PermissionDenied
from django.db import connection
from django.http import Http404
from django.test import RequestFactory, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from clinica.forms import (
    EXAMEN_FISICO_CAMPOS, FORMULARIOS_ESTRUCTURADOS, FUNCIONES_ORGANICAS_SISTEMAS,
    HistoriaClinicaEspecialidadForm,
)
from clinica.mobile_preconsultas import _secciones_seguras
from clinica.models import CitaClinica, HistoriaClinicaEspecialidad, Paciente, PreconsultaClinica, ProfesionalSalud
from clinica.views import _secciones_preconsulta_usuario
from core.models import RegistroAuditoria, RolSistema, Usuario
from crm.test_citas_virtuales import _VirtualFixtures

from . import history_reads as reads


@override_settings(CLINICA_NATIVE_WRITES_ENABLED=True, TIME_ZONE="America/Tegucigalpa")
class NativeHistoryReadTests(_VirtualFixtures):
    NOW = datetime(2026, 12, 10, 18, tzinfo=datetime_timezone.utc)

    def setUp(self):
        super().setUp()
        self.serial = 0

    def request(self, slug="hospital_mia", actor=None):
        request = RequestFactory().get("/api/clinica/mobile/v1/patients/1/record/", secure=True)
        request.user, request.empresa_erp = actor or self.admin, self.companies[slug]
        return request

    def actor(self, *, legacy=False, **permissions):
        self.serial += 1
        role = RolSistema.objects.create(
            codigo=f"native-record-role-{self.serial}", nombre="Rol de expediente sintético",
            es_rol_clinico=True, usa_permisos_clinicos_granulares=not legacy,
            usa_permisos_clinicos_v2=not legacy, usa_permisos_acciones_v3=not legacy,
            **permissions,
        )
        user = Usuario.objects.create_user(username=f"native-record-user-{self.serial}",
                                          empresa=self.hospital, rol_sistema=role)
        user.empresas_acceso.add(*(self.companies[slug] for slug in self.SLUGS))
        return user

    def note(self, kind="capilar", slug="hospital_mia", **changes):
        values = {"empresa": self.companies[slug], "paciente": self.patients[slug],
                  "tipo": kind, "fecha_atencion": self.NOW, "creado_por": self.admin,
                  "actualizado_por": self.admin, "profesional": self.professionals[slug],
                  "observaciones": "Observación sintética autorizada"}
        values.update(changes)
        return HistoriaClinicaEspecialidad.objects.create(**values)

    def questionnaire(self, slug="hospital_mia", **changes):
        self.serial += 1
        values = {"empresa": self.companies[slug], "paciente": self.patients[slug],
                  "tipo": "general", "estado": "completada", "fecha_completada": self.NOW,
                  "fecha_expiracion": self.NOW + timedelta(days=2), "token_hash": f"{self.serial:064x}",
                  "token_preview": "SYNTHETIC-ONLY", "creada_por": self.admin,
                  "motivo_consulta": "Motivo general sintético", "consentimiento_datos": True,
                  "datos_generales": {"formulario_general": {"diagnostico_medico": "no"}}}
        values.update(changes)
        return PreconsultaClinica.objects.create(**values)

    @staticmethod
    def body(result):
        return json.dumps(result, ensure_ascii=False, sort_keys=True)

    @staticmethod
    def flattened(result):
        return {field["label"]: field["value"] for section in result["sections"] for field in section["fields"]}

    @staticmethod
    def snapshot():
        return tuple(list(model.objects.order_by("pk").values()) for model in (
            HistoriaClinicaEspecialidad, PreconsultaClinica, Paciente, ProfesionalSalud, RegistroAuditoria,
        ))

    def test_four_companies_have_own_hub_list_detail_without_clinical_mirrors(self):
        for slug in self.SLUGS:
            self.note(slug=slug, motivo_consulta=f"Motivo sintético exclusivo {slug}")
        for slug in self.SLUGS:
            with self.subTest(company=slug):
                request, patient = self.request(slug), self.patients[slug]
                hub = reads.hub(request, patient.pk)
                self.assertEqual(hub["patient"]["id"], patient.pk)
                self.assertEqual(hub["patient"]["record_code"], patient.expediente_codigo)
                self.assertEqual(hub["projection"], "full")
                self.assertEqual(len(hub["note_types"]), 9)
                self.assertTrue(hub["can_read_general"])
                listing = reads.notes(request, patient.pk)
                self.assertEqual(listing["meta"]["total"], 1)
                item = listing["data"]["items"][0]
                self.assertEqual(item["namespace"], "specialty")
                self.assertNotIn("sections", item)
                detail = reads.detail(request, patient.pk, "capilar", item["id"])
                self.assertIn(f"Motivo sintético exclusivo {slug}", self.body(detail))
                self.assertEqual(detail["occurred_at"], "2026-12-10T12:00:00")
                self.assertNotIn("PRIVATE-CONTACT-QA", self.body(hub))
                other = next(code for code in self.SLUGS if code != slug)
                with self.assertRaises(Http404):
                    reads.hub(self.request(slug), self.patients[other].pk)

    def test_area_roles_only_count_and_read_their_existing_area_permission(self):
        actor = self.actor(puede_ver_capilar=True, puede_ver_datos_generales_paciente=True)
        capilar, hidden = self.note("capilar"), self.note("cirugia_plastica", diagnostico="PRIVATE-OTHER-AREA")
        request = self.request(actor=actor)
        hub = reads.hub(request, capilar.paciente_id)
        self.assertEqual([(row["type"], row["total"]) for row in hub["note_types"]], [("capilar", 1)])
        self.assertFalse(hub["can_read_general"])
        listing = reads.notes(request, capilar.paciente_id)
        self.assertEqual([item["id"] for item in listing["data"]["items"]], [capilar.pk])
        self.assertFalse(listing["data"]["items"][0]["can_edit"])
        with self.assertRaises(PermissionDenied):
            reads.detail(request, hidden.paciente_id, hidden.tipo, hidden.pk)
        with self.assertRaises(PermissionDenied):
            reads.general(request, hidden.paciente_id)
        self.assertNotIn("PRIVATE-OTHER-AREA", self.body(hub) + self.body(listing))

    def test_create_only_hub_exposes_no_historical_counts_or_general_data(self):
        actor = self.actor(puede_crear_capilar=True)
        note = self.note()
        request = self.request(actor=actor)
        self.assertTrue(reads.can_open(request))
        self.assertEqual(reads.capabilities(request), {"clinical_record_read": True, "clinical_note_create": True})
        with CaptureQueriesContext(connection) as queries:
            hub = reads.hub(request, note.paciente_id)
        self.assertEqual(hub["note_types"], [{"namespace": "specialty", "type": "capilar", "label": "Capilar",
                                              "can_read": False, "can_create": True}])
        self.assertFalse(hub["can_read_general"])
        self.assertNotIn("record_code", hub["patient"])
        self.assertFalse(any("COUNT(" in row["sql"].upper() for row in queries))
        for callback in (lambda: reads.notes(request, note.paciente_id),
                         lambda: reads.detail(request, note.paciente_id, note.tipo, note.pk),
                         lambda: reads.general(request, note.paciente_id)):
            with self.assertRaises(PermissionDenied):
                callback()

    def test_card_only_contradictory_read_and_write_flags_do_not_open_record(self):
        actor = self.actor(solo_tarjetas_pacientes=True, puede_ver_pacientes=True,
                           puede_ver_datos_generales_paciente=True, puede_ver_historia_clinica=True,
                           puede_ver_capilar=True, puede_crear_capilar=True, puede_editar_capilar=True)
        request = self.request(actor=actor)
        self.assertFalse(reads.can_open(request))
        self.assertEqual(reads.capabilities(request), {"clinical_record_read": False, "clinical_note_create": False})
        with self.assertRaises(PermissionDenied):
            reads.hub(request, self.patients["hospital_mia"].pk)

    def test_limited_nursing_only_shows_its_bitacora_and_never_legacy_private_columns(self):
        actor = self.actor(puede_ver_pacientes=True, puede_ver_enfermeria=True, puede_escribir_enfermeria=True)
        note = self.note("enfermeria", motivo_consulta="PRIVATE-LEGACY-MOTIVE", diagnostico="PRIVATE-NURSING-DIAGNOSIS",
                         antecedentes="PRIVATE-NURSING-ANTECEDENT", plan_tratamiento="PRIVATE-OLD-PLAN")
        request = self.request(actor=actor)
        hub = reads.hub(request, note.paciente_id)
        self.assertEqual(hub["projection"], "limited")
        self.assertFalse(hub["can_read_general"])
        self.assertNotIn("record_code", hub["patient"])
        detail = reads.detail(request, note.paciente_id, note.tipo, note.pk)
        self.assertEqual(self.flattened(detail), {"Nota de enfermería": note.observaciones})
        self.assertNotIn("PRIVATE-", self.body(detail))
        self.assertTrue(detail["can_edit"])
        note.observaciones = ""
        note.save()
        legacy = reads.detail(self.request(actor=actor), note.paciente_id, note.tipo, note.pk)
        self.assertEqual(self.flattened(legacy), {"Nota de enfermería": "PRIVATE-OLD-PLAN"})

    def test_limited_therapy_only_shows_explicitly_shared_authorized_plan(self):
        note = self.note("terapias", historia_enfermedad_actual="PRIVATE-HEA", plan_tratamiento="SHARED-PLAN",
                         datos_especialidad={"_plan_compartido": True})
        for plans in (False, True):
            with self.subTest(plan_permission=plans):
                actor = self.actor(puede_ver_pacientes=True, puede_ver_terapias=True,
                                   puede_ver_planes_tratamiento=plans, puede_escribir_terapias=True)
                result = reads.detail(self.request(actor=actor), note.paciente_id, note.tipo, note.pk)
                self.assertNotIn("PRIVATE-HEA", self.body(result))
                self.assertEqual("SHARED-PLAN" in self.body(result), plans)
                self.assertFalse(result["can_edit"])
        note.datos_especialidad = {"_plan_compartido": False}
        note.save()
        self.assertNotIn("SHARED-PLAN", self.body(reads.detail(self.request(actor=actor), note.paciente_id, note.tipo, note.pk)))

    def test_limited_operational_camera_and_post_permissions_never_read_medical_note_bodies(self):
        actor = self.actor(puede_ver_pacientes=True, puede_ver_camara_hiperbarica=True, puede_ver_postquirurgicas=True)
        self.assertFalse(reads.can_open(self.request(actor=actor)))
        for kind in ("camara_hiperbarica", "terapias_postquirurgicas"):
            note = self.note(kind, observaciones="PRIVATE-MEDICAL-FOLLOWUP")
            with self.assertRaises(PermissionDenied):
                reads.detail(self.request(actor=actor), note.paciente_id, kind, note.pk)

    def test_v2_section_redaction_reuses_original_text_helper_without_mutating_notes(self):
        actor = self.actor(puede_ver_capilar=True, puede_ver_datos_generales_paciente=True)
        note = self.note(antecedentes="PRIVATE-ANTECEDENT", historia_enfermedad_actual="PRIVATE-HEA",
                         signos_vitales="PRIVATE-SIGNS", examen_fisico="PRIVATE-EXAM",
                         diagnostico="PRIVATE-DIAGNOSIS", analisis_clinico="PRIVATE-ANALYSIS",
                         plan_tratamiento="Visible treatment", observaciones="Valor clínico < 5; sin HTML ejecutable")
        before = self.snapshot()
        result = reads.detail(self.request(actor=actor), note.paciente_id, note.tipo, note.pk)
        self.assertNotIn("PRIVATE-", self.body(result))
        self.assertIn("Visible treatment", self.body(result))
        self.assertIn("Valor clínico < 5", self.body(result))
        self.assertEqual(self.snapshot(), before)

    def test_readonly_and_nursing_lock_preserve_read_without_false_edit_affordances(self):
        readonly = self.actor(puede_ver_capilar=True, puede_editar_capilar=True,
                              puede_ver_datos_generales_paciente=True, solo_lectura_clinica=True)
        capilar = self.note(estado="finalizada")
        result = reads.detail(self.request(actor=readonly), capilar.paciente_id, capilar.tipo, capilar.pk)
        self.assertFalse(result["locked"])
        self.assertFalse(result["can_edit"])
        self.assertTrue(reads.detail(self.request(), capilar.paciente_id, capilar.tipo, capilar.pk)["can_edit"])
        nursing = self.note("enfermeria", estado="finalizada")
        result = reads.detail(self.request(), nursing.paciente_id, nursing.tipo, nursing.pk)
        self.assertTrue(result["locked"])
        self.assertFalse(result["can_edit"])

    def test_legacy_existing_expediente_permission_keeps_all_nine_read_areas(self):
        actor = self.actor(legacy=True, puede_expediente_clinico=True)
        note = self.note(diagnostico="Legado autorizado")
        hub = reads.hub(self.request(actor=actor), note.paciente_id)
        self.assertEqual(len(hub["note_types"]), 9)
        self.assertIn("Legado autorizado", self.body(reads.detail(self.request(actor=actor), note.paciente_id, note.tipo, note.pk)))

    def test_structured_answers_use_note_snapshot_and_known_labels_not_latest_other_notes(self):
        field, label, options, multiple = FORMULARIOS_ESTRUCTURADOS["capilar"][0]
        code, choice_label = options[0]
        old = self.note(datos_especialidad={field: [code] if multiple else code, f"{field}_otros": "Snapshot complement",
                                            "_private_metadata": "PRIVATE-METADATA", "unknown": "PRIVATE-UNKNOWN",
                                            "file_url": "https://invalid.test/PRIVATE-FILE", "token": "PRIVATE-TOKEN"},
                        notas_privadas_doctor="PRIVATE-DOCTOR")
        self.note(datos_especialidad={field: "PRIVATE-NEWER-ANSWER"}, fecha_atencion=self.NOW + timedelta(days=1))
        with patch("clinica.specialty_followup.obtener_respuestas_base", side_effect=AssertionError("No latest baseline lookup")):
            result = reads.detail(self.request(), old.paciente_id, old.tipo, old.pk)
        fields = self.flattened(result)
        self.assertIn(str(choice_label), fields[str(label)])
        self.assertIn("Snapshot complement", fields[str(label)])
        self.assertNotIn("PRIVATE-", self.body(result))
        self.assertTrue(all(isinstance(item["value"], str) for section in result["sections"] for item in section["fields"]))

    def test_evaluation_and_tricopigmentacion_known_snapshot_fields_respect_exam_permission(self):
        function, function_label = FUNCIONES_ORGANICAS_SISTEMAS[0]
        exam, exam_label = EXAMEN_FISICO_CAMPOS[0]
        note = self.note("evaluacion_integral", datos_especialidad={"funciones_generales": "Funciones sintéticas",
                         "funciones_organicas": {function: {"estado": "normal", "detalle": "Detalle sintético"}, "unknown": {"detalle": "PRIVATE-FUNCTION"}},
                         "examen_fisico": {exam: "PRIVATE-EXAM", "unknown": "PRIVATE-EXAM-UNKNOWN"}})
        actor = self.actor(puede_ver_evaluacion_integral=True, puede_ver_datos_generales_paciente=True)
        result = reads.detail(self.request(actor=actor), note.paciente_id, note.tipo, note.pk)
        self.assertIn(function_label, self.body(result))
        self.assertNotIn("PRIVATE-", self.body(result))
        admin = reads.detail(self.request(), note.paciente_id, note.tipo, note.pk)
        self.assertEqual(self.flattened(admin)[f"Examen físico · {exam_label}"], "PRIVATE-EXAM")
        trico = self.note("tricopigmentacion", datos_especialidad={"numero_sesion": "3", "pigmento": "Pigmento sintético", "private": "PRIVATE-TRICO"})
        result = reads.detail(self.request(), trico.paciente_id, trico.tipo, trico.pk)
        self.assertIn("Pigmento sintético", self.body(result))
        self.assertNotIn("PRIVATE-TRICO", self.body(result))

    def test_malformed_recognized_snapshot_shapes_are_denied_without_json_stringification(self):
        field = FORMULARIOS_ESTRUCTURADOS["capilar"][0][0]
        cases = [("capilar", {field: {"private": "DO-NOT-STRINGIFY"}}),
                 ("evaluacion_integral", {"funciones_organicas": ["DO-NOT-STRINGIFY"]}),
                 ("evaluacion_integral", {"funciones_organicas": {FUNCIONES_ORGANICAS_SISTEMAS[0][0]: ["DO-NOT-STRINGIFY"]}}),
                 ("evaluacion_integral", {"examen_fisico": {EXAMEN_FISICO_CAMPOS[0][0]: {"private": "DO-NOT-STRINGIFY"}}}),
                 ("tricopigmentacion", {"pigmento": {"private": "DO-NOT-STRINGIFY"}})]
        for kind, data in cases:
            with self.subTest(kind=kind, data=data):
                note = self.note(kind, datos_especialidad=data)
                with self.assertRaises(PermissionDenied):
                    reads.detail(self.request(), note.paciente_id, kind, note.pk)

    def test_corrupt_note_company_and_professional_fail_before_filter_counts_or_projection(self):
        patient = self.patients["hospital_mia"]
        note = self.note("cirugia_plastica")
        for changes in ({"empresa_id": self.companies["medical_spa"].pk},
                        {"profesional_id": self.professionals["medical_spa"].pk}, {"profesional_id": 99999999}):
            with self.subTest(changes=changes):
                HistoriaClinicaEspecialidad.objects.filter(pk=note.pk).update(**changes)
                try:
                    with self.assertRaises(PermissionDenied):
                        reads.notes(self.request(), patient.pk, kind="capilar")
                finally:
                    HistoriaClinicaEspecialidad.objects.filter(pk=note.pk).update(empresa_id=self.hospital.pk,
                        profesional_id=self.professionals["hospital_mia"].pk)

    def test_shared_or_external_author_does_not_impose_an_invented_home_company_constraint(self):
        author = Usuario.objects.create_user(username="outside-shared-author", empresa=self.companies["virtual_outside"], first_name="Autor", last_name="Compartido")
        note = self.note(creado_por=author, actualizado_por=author)
        result = reads.detail(self.request(), note.paciente_id, note.tipo, note.pk)
        self.assertEqual(result["author"], "Autor Compartido")
        self.assertTrue(any(row["value"] == "Autor Compartido" for row in result["audit"]))

    def test_eager_relation_changed_after_scope_check_still_cannot_leak_a_foreign_professional(self):
        note = self.note()
        validator = reads.validar_historias_lectura_app

        def concurrent_import(*args):
            validator(*args)
            HistoriaClinicaEspecialidad.objects.filter(pk=note.pk).update(
                profesional_id=self.professionals["medical_spa"].pk)

        with patch.object(reads, "validar_historias_lectura_app", side_effect=concurrent_import):
            for callback in (lambda: reads.notes(self.request(), note.paciente_id),
                             lambda: reads.detail(self.request(), note.paciente_id, note.tipo, note.pk)):
                HistoriaClinicaEspecialidad.objects.filter(pk=note.pk).update(
                    profesional_id=self.professionals["hospital_mia"].pk)
                with self.assertRaises(PermissionDenied):
                    callback()

    def test_pagination_and_label_only_search_are_bounded_and_do_not_infer_hidden_bodies(self):
        for index in range(7):
            self.note(observaciones=f"PRIVATE-BODY-SEARCH-{index}")
        patient = self.patients["hospital_mia"]
        listing = reads.notes(self.request(), patient.pk, page_size=3)
        self.assertEqual(len(listing["data"]["items"]), 3)
        self.assertEqual(listing["meta"]["total"], 7)
        self.assertTrue(listing["meta"]["has_more"])
        self.assertEqual(listing["meta"]["next_page"], 2)
        self.assertNotIn("PRIVATE-BODY-SEARCH", self.body(listing))
        self.assertEqual(reads.notes(self.request(), patient.pk, q="PRIVATE-BODY-SEARCH")["meta"]["total"], 0)
        self.assertEqual(reads.notes(self.request(), patient.pk, q="capilar")["meta"]["total"], 7)
        for changes in ({"page_size": 51}, {"page_size": True}, {"page": 0}, {"page": 10001},
                        {"q": "x" * 201}, {"q": "bad\nquery"}, {"kind": "private"}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                reads.notes(self.request(), patient.pk, **changes)

    def test_list_queries_and_repeated_hub_capabilities_do_not_scale_per_note_or_patient(self):
        actor = self.actor(puede_ver_capilar=True, puede_editar_capilar=True,
                           puede_ver_datos_generales_paciente=True)
        note = self.note()
        cold = self.request(actor=Usuario.objects.get(pk=actor.pk))
        with CaptureQueriesContext(connection) as permission_queries:
            self.assertTrue(reads.can_open(cold))
        # One original per-company role lookup, its fallback role and the
        # module check suffice for every area/section capability.
        self.assertLessEqual(len(permission_queries), 3)
        with CaptureQueriesContext(connection) as first:
            reads.notes(self.request(actor=actor), note.paciente_id)
        for unused in range(8):
            self.note()
        with CaptureQueriesContext(connection) as many:
            result = reads.notes(self.request(actor=actor), note.paciente_id)
        self.assertEqual(len(result["data"]["items"]), 9)
        self.assertEqual(len(first), len(many))
        self.assertLessEqual(len(many), 9)
        request = self.request(actor=actor)
        reads.can_open(request)
        with self.assertNumQueries(0):
            for unused in range(40):
                self.assertTrue(reads.can_open(request))

    def test_reads_do_not_initialize_forms_services_save_or_change_existing_rows(self):
        note = self.note()
        self.questionnaire()
        before = self.snapshot()
        with patch.object(HistoriaClinicaEspecialidadForm, "__init__", side_effect=AssertionError("No ModelForm on a read")), \
                patch("clinica.models.asegurar_profesionales_agenda_base", side_effect=AssertionError("No initializer")), \
                CaptureQueriesContext(connection) as queries:
            request = self.request()
            reads.hub(request, note.paciente_id)
            reads.notes(request, note.paciente_id)
            reads.detail(request, note.paciente_id, note.tipo, note.pk)
            reads.general(request, note.paciente_id)
        self.assertFalse(any(row["sql"].lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE")) for row in queries))
        self.assertEqual(self.snapshot(), before)

    def test_general_uses_original_projection_only_latest_completed_general_and_no_public_metadata(self):
        self.questionnaire(motivo_consulta="OLD-COMPLETED", fecha_completada=self.NOW - timedelta(days=1))
        record = self.questionnaire(datos_generales={"nombres": "Nombre sintético", "formulario_general": {"diagnostico_medico": "no", "examen_peso": "70"},
                                   "unknown": "PRIVATE-UNKNOWN", "foto_url": "https://invalid.test/PRIVATE-FILE", "token": "PRIVATE-PUBLIC-TOKEN"})
        self.questionnaire(estado="pendiente", motivo_consulta="PRIVATE-PENDING", fecha_completada=self.NOW + timedelta(days=2))
        self.questionnaire(tipo="capilar", motivo_consulta="PRIVATE-SPECIALTY-QUESTIONNAIRE", fecha_completada=self.NOW + timedelta(days=2))
        result = reads.general(self.request(), record.paciente_id)
        expected = _secciones_seguras(record, lambda value: _secciones_preconsulta_usuario(value, self.admin, self.hospital))
        expected_fields = {field["label"]: reads._text(field.get("value")) for section in expected for field in section.get("campos", []) if field.get("value") not in (None, "", [])}
        self.assertEqual(self.flattened(result), expected_fields)
        self.assertTrue(result["available"])
        self.assertFalse(result["pending_completion"])
        self.assertEqual(result["completed_at"], "2026-12-10T12:00:00")
        self.assertNotIn("PRIVATE-", self.body(result))
        self.assertNotIn("OLD-COMPLETED", self.body(result))
        self.assertNotIn("token", self.body(result))

    def test_general_empty_or_basic_initial_registration_is_not_a_completed_clinical_answer(self):
        patient = self.patients["hospital_mia"]
        result = reads.general(self.request(), patient.pk)
        self.assertFalse(result["available"])
        self.assertTrue(result["pending_completion"])
        self.assertEqual(result["sections"], [])
        self.questionnaire(motivo_consulta="", datos_generales={"formulario_general_pendiente_doctor": True,
                           "formulario_general": {"motivo_categoria": ["no_aplica"], "pendiente_doctor_desde_paso": 2}})
        result = reads.general(self.request(), patient.pk)
        self.assertTrue(result["available"])
        self.assertTrue(result["pending_completion"])
        self.assertEqual(result["sections"], [])

    def test_general_uses_section_permissions_and_refuses_foreign_appointment_or_malformed_answers(self):
        actor = self.actor(puede_ver_historia_clinica=True, puede_ver_datos_generales_paciente=True)
        record = self.questionnaire(antecedentes_personales_detalle="PRIVATE-GENERAL-ANTECEDENT", datos_generales={
            "formulario_general": {"diagnostico_medico": "si", "diagnostico_medico_detalle": "PRIVATE-GENERAL-DIAGNOSIS", "examen_peso": "PRIVATE-GENERAL-EXAM"}})
        result = reads.general(self.request(actor=actor), record.paciente_id)
        self.assertNotIn("PRIVATE-", self.body(result))
        foreign = CitaClinica.objects.create(empresa=self.companies["medical_spa"], paciente=self.patients["medical_spa"], fecha_hora=self.NOW, motivo="Sintética")
        PreconsultaClinica.objects.filter(pk=record.pk).update(cita=foreign)
        with self.assertRaises(PermissionDenied):
            reads.general(self.request(), record.paciente_id)
        for data in ({"formulario_general": ["PRIVATE-MALFORMED"]}, {"formulario_general": {"diagnostico_medico": {"private": "PRIVATE-MALFORMED"}}}):
            PreconsultaClinica.objects.filter(pk=record.pk).update(cita=None, datos_generales=data)
            with self.assertRaises(PermissionDenied):
                reads.general(self.request(), record.paciente_id)
        PreconsultaClinica.objects.filter(pk=record.pk).update(cita_id=99999999)
        try:
            with self.assertRaises(PermissionDenied):
                reads.general(self.request(), record.paciente_id)
        finally:
            PreconsultaClinica.objects.filter(pk=record.pk).update(cita=None)

    def test_inactive_membership_license_company_scope_and_anonymous_fail_closed(self):
        patient = self.patients["hospital_mia"]
        outside = self.request("virtual_outside")
        self.assertFalse(reads.can_open(outside))
        request = self.request()
        request.user = AnonymousUser()
        self.assertFalse(reads.can_open(request))
        outsider = Usuario.objects.create_user(username="native-record-outsider", empresa=self.companies["virtual_outside"], es_administrador_empresa=True)
        self.assertFalse(reads.can_open(self.request(actor=outsider)))
        self.admin.is_active = False
        self.assertFalse(reads.can_open(self.request()))
        self.admin.is_active = True
        self.hospital.estado_licencia = "suspendida"
        self.assertFalse(reads.can_open(self.request()))
        with self.assertRaises(PermissionDenied):
            reads.hub(self.request(), patient.pk)
