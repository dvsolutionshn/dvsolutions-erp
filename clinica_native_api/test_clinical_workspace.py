"""Remaining native clinical interfaces, synthetic domain and in-memory receipts."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone as utc_timezone
from unittest.mock import patch

from django.contrib.sessions.backends.db import SessionStore
from django.core.exceptions import PermissionDenied
from django.db import connection
from django.http import Http404
from django.test import RequestFactory, SimpleTestCase, override_settings
from django.test.utils import CaptureQueriesContext

from clinica.forms import FUNCIONES_ORGANICAS_SISTEMAS
from clinica.models import AntecedenteAdicionalHistorial, AntecedenteAdicionalPaciente, HistoriaClinicaEspecialidad, Paciente, PreconsultaClinica
from core.models import RolSistema, Usuario
from crm.models import BloqueoDisponibilidadMedica
from crm.test_citas_virtuales import _VirtualFixtures

from . import auth, clinical_workspace as workspace, mutations, workspace_contract
from .errors import APIError
from .write_forms import FormErrors


class WorkspaceClosedScopeTests(SimpleTestCase):
    def test_scope_is_closed_and_bound_before_grants(self):
        accepted = workspace_contract.scope("clinical", "antecedents", "configure", None, 1)
        self.assertEqual(mutations._scope("workspace_save", None, accepted), accepted)
        for value in ({**accepted, "model": "Usuario"}, {**accepted, "patient_id": True},
                {**accepted, "record_id": 2}, {**accepted, "family": "../core"},
                {**accepted, "action": "delete"}, {**accepted, "feature": "unknown"},
                {**accepted, "patient_id": 2**63}):
            with self.subTest(value=value), self.assertRaises(APIError):
                mutations._scope("workspace_save", None, value)
        for feature in ("roles", "clinical"):
            with self.assertRaises(APIError):
                workspace_contract.scope("administration", feature, "configure")
        with self.assertRaises(APIError):
            workspace_contract.scope("operations", "receipts", "create")


@override_settings(CLINICA_NATIVE_WRITES_ENABLED=True, TIME_ZONE="America/Tegucigalpa")
class NativeClinicalWorkspaceTests(_VirtualFixtures):
    NOW = datetime(2026, 12, 19, 16, tzinfo=utc_timezone.utc)

    def setUp(self):
        super().setUp()
        mocked = patch.object(auth, "authenticate_request", side_effect=self.reauthenticate)
        mocked.start()
        self.addCleanup(mocked.stop)

    @staticmethod
    def reauthenticate(request):
        request.user = Usuario.objects.get(pk=request.user.pk)
        return request

    def request(self, slug="hospital_mia", actor=None):
        request = RequestFactory().get("/api/clinica/mobile/v1/workspace/clinical/antecedents/form/")
        request.user, request.empresa_erp = actor or self.admin, self.companies[slug]
        request.clinica_native_check_source = lambda company: True
        session = SessionStore()
        session.update({"clinica_audience": auth.AUDIENCE, "clinica_user": str(request.user.pk),
                        "clinica_company": request.empresa_erp.pk})
        session.save()
        request.clinica_native_session = session
        return request

    def payload(self, request, feature, fields, *, action=None, record_id=None, patient_id=None):
        action = action or ("create" if feature in {"evaluation", "tricopigmentation", "availability"} else "configure")
        if feature != "availability" and patient_id is None:
            patient_id = self.patients[request.empresa_erp.slug].pk
        schema = workspace.prepare(request, feature, action, record_id, patient_id)
        return {"fields": fields, "revision": schema["revision"], "submission_key": schema["submission_key"]}

    def submit(self, request, feature, fields, *, action=None, record_id=None, patient_id=None):
        action = action or ("create" if feature in {"evaluation", "tricopigmentation", "availability"} else "configure")
        if feature != "availability" and patient_id is None:
            patient_id = self.patients[request.empresa_erp.slug].pk
        body = self.payload(request, feature, fields, action=action, record_id=record_id, patient_id=patient_id)
        return workspace.submit(request, feature, action, body, record_id, patient_id), body

    @staticmethod
    def snapshot():
        return tuple(list(model.objects.order_by("pk").values()) for model in (
            Paciente, PreconsultaClinica, HistoriaClinicaEspecialidad,
            AntecedenteAdicionalPaciente, AntecedenteAdicionalHistorial, BloqueoDisponibilidadMedica))

    def test_four_company_prepare_and_read_have_no_domain_get_writes(self):
        before = self.snapshot()
        for slug in self.SLUGS:
            request, patient_id = self.request(slug), self.patients[slug].pk
            for feature, action in (("evaluation", "create"), ("tricopigmentation", "create"),
                    ("antecedents", "configure"), ("general", "configure"), ("restrictions", "create")):
                with CaptureQueriesContext(connection) as sql:
                    schema = workspace.prepare(request, feature, action, patient_id=patient_id)
                self.assertEqual(schema["scope"]["patient_id"], patient_id)
                self.assertFalse([row for row in sql if row["sql"].lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE"))
                    and any(table in row["sql"] for table in ("clinica_", "crm_", "facturacion_", "core_configuracion"))])
            for feature in ("antecedents", "restrictions", "general"):
                self.assertIn("items", workspace.listing(request, feature, patient_id=patient_id)["data"])
        self.assertEqual(self.snapshot(), before)

    def test_four_company_specialized_captures_preserve_structured_fields_and_replay(self):
        for slug in self.SLUGS:
            request, patient_id = self.request(slug), self.patients[slug].pk
            for feature in ("evaluation", "tricopigmentation"):
                fields = {"fecha_atencion": "2026-12-19T10:00", "estado": "borrador",
                    "historia_enfermedad_actual": "Atención sintética", "plan_tratamiento": "Plan de prueba"}
                if feature == "evaluation":
                    fields.update({f"funcion_{key}": "normal" for key, _label in FUNCIONES_ORGANICAS_SISTEMAS})
                    fields.update(examen_peso="68kg", examen_fisico="Examen sintético")
                else:
                    fields.update(numero_sesion="1", zona_tratada="Zona de prueba", pigmento="Color ficticio", proxima_sesion="2027-01-15")
                result, body = self.submit(request, feature, fields)
                note = HistoriaClinicaEspecialidad.objects.get(pk=result["id"])
                self.assertEqual((note.empresa_id, note.paciente_id), (self.companies[slug].pk, patient_id))
                self.assertEqual(note.tipo, workspace._TYPES[feature])
                count = HistoriaClinicaEspecialidad.objects.count()
                self.assertEqual(workspace.submit(request, feature, "create", body, patient_id=patient_id), result)
                self.assertEqual(HistoriaClinicaEspecialidad.objects.count(), count)
                self.assertTrue(workspace.detail(request, feature, note.pk, patient_id=patient_id)["sections"])

    def test_antecedents_audit_before_after_and_exact_receipt(self):
        for slug in self.SLUGS:
            request, patient = self.request(slug), self.patients[slug]
            first, _body = self.submit(request, "antecedents", {"contenido": "Primer antecedente sintético"})
            second, body = self.submit(request, "antecedents", {"contenido": "Segundo antecedente sintético"})
            rows = AntecedenteAdicionalHistorial.objects.filter(empresa=self.companies[slug], paciente=patient).order_by("pk")
            self.assertEqual(rows.count(), 2)
            self.assertEqual(rows.last().texto_anterior, "Primer antecedente sintético")
            self.assertEqual(workspace.submit(request, "antecedents", "configure", body, patient_id=patient.pk), second)
            self.assertEqual(rows.count(), 2)
            self.assertEqual(first["id"], patient.pk)

    def test_restrictions_independent_actions_do_not_toggle_or_cancel_on_replay(self):
        actor_role = RolSistema.objects.create(codigo="native-restrict-only", nombre="Restricción sintética", es_rol_clinico=True,
            usa_permisos_clinicos_granulares=True, usa_permisos_clinicos_v2=True,
            usa_permisos_acciones_v3=True, puede_restringir_citas_paciente=True)
        actor = Usuario.objects.create_user(username="native-restrict-only", empresa=self.hospital, rol_sistema=actor_role)
        actor.empresas_acceso.add(self.hospital)
        request, patient = self.request(actor=actor), self.patients["hospital_mia"]
        result, body = self.submit(request, "restrictions", {"motivo": "Restricción ficticia", "confirmar": True}, action="create")
        patient.refresh_from_db()
        self.assertTrue(patient.no_agendar)
        self.assertEqual(workspace.submit(request, "restrictions", "create", body, patient_id=patient.pk), result)
        self.assertEqual(patient.historial_restricciones_citas.count(), 1)
        with self.assertRaises(PermissionDenied):
            workspace.prepare(request, "restrictions", "configure", patient_id=patient.pk)
        detail = workspace.detail(request, "restrictions", patient.historial_restricciones_citas.first().pk, patient_id=patient.pk)
        self.assertNotIn("Restricción ficticia", str(detail))

    def test_invalid_and_receipt_storage_failure_leave_no_clinical_writes(self):
        request, patient = self.request(), self.patients["hospital_mia"]
        before = self.snapshot()
        body = self.payload(request, "evaluation", {"estado": "borrador"})
        with self.assertRaises(FormErrors):
            workspace.submit(request, "evaluation", "create", body, patient_id=patient.pk)
        self.assertEqual(self.snapshot(), before)
        body = self.payload(request, "antecedents", {"contenido": "No debe persistir"})
        with patch.object(mutations, "_store", side_effect=RuntimeError("Synthetic receipt store failure")), self.assertRaises(RuntimeError):
            workspace.submit(request, "antecedents", "configure", body, patient_id=patient.pk)
        self.assertEqual(self.snapshot(), before)

    def test_changed_patient_revision_and_foreign_patient_are_blocked(self):
        request, patient = self.request(), self.patients["hospital_mia"]
        body = self.payload(request, "antecedents", {"contenido": "No sobrescribir"})
        Paciente.objects.filter(pk=patient.pk).update(nombre="Nombre sintético actualizado")
        with self.assertRaises(APIError) as conflict:
            workspace.submit(request, "antecedents", "configure", body, patient_id=patient.pk)
        self.assertEqual(conflict.exception.status, 409)
        with self.assertRaises(Http404):
            workspace.prepare(request, "antecedents", "configure", patient_id=self.patients["medical_spa"].pk)

    def test_readonly_and_card_only_do_not_gain_specialized_capture(self):
        for actor in (self.reader, self.receptionist):
            request = self.request(actor=actor)
            with self.assertRaises(PermissionDenied):
                workspace.prepare(request, "evaluation", "create", patient_id=self.patients["hospital_mia"].pk)
        with override_settings(CLINICA_NATIVE_WRITES_ENABLED=False):
            self.assertFalse(workspace._allowed(self.request(), "antecedents")[1])

    def test_availability_four_company_source_and_conflict_validation(self):
        for index, slug in enumerate(self.SLUGS):
            request = self.request(slug)
            fields = {"profesional": str(self.professionals["hospital_mia"].pk),
                "fecha": f"2030-02-{index+1:02d}", "fecha_fin": f"2030-02-{index+1:02d}",
                "dia_completo": True, "motivo": "No disponible sintético"}
            result, body = self.submit(request, "availability", fields)
            block = BloqueoDisponibilidadMedica.objects.get(pk=result["id"])
            self.assertEqual(block.empresa_id, self.hospital.pk)
            self.assertEqual(workspace.submit(request, "availability", "create", body), result)
            self.assertTrue(workspace.listing(request, "availability")["data"]["items"])
        denied = self.request("medical_spa")
        denied.clinica_native_check_source = lambda company: False
        with self.assertRaises(PermissionDenied):
            workspace.prepare(denied, "availability", "create")

    def test_no_body_context_authority_or_hidden_approval_fields(self):
        request, patient = self.request(), self.patients["hospital_mia"]
        for fields in ({"contenido": "X", "empresa": "1"}, {"contenido": "X", "actualizado_por": "1"}):
            body = self.payload(request, "antecedents", fields)
            with self.assertRaises(APIError):
                workspace.submit(request, "antecedents", "configure", body, patient_id=patient.pk)
        self.assertFalse(AntecedenteAdicionalPaciente.objects.exists())

    def general_body(self, request, patient):
        from clinica.test_mobile_general_history import MobileGeneralHistoryIntegrationTests as original
        schema = workspace.prepare(request, "general", "configure", patient_id=patient.pk)
        available = {field["name"]: field for section in schema["sections"] for field in section["fields"]}
        fields = original.data(original, paciente=patient, mobile=False)
        fields = {key: (True if available[key]["type"] == "boolean" and value == "on" else value)
                  for key, value in fields.items() if key in available and not available[key]["read_only"]}
        return {"fields": fields, "revision": schema["revision"], "submission_key": schema["submission_key"]}

    def test_four_company_general_completion_retains_unoffered_answers_and_exact_replay(self):
        from clinica.test_mobile_general_history import MobileGeneralHistoryIntegrationTests as original
        for index, slug in enumerate(self.SLUGS):
            request, patient = self.request(slug), self.patients[slug]
            patient.identidad = f"08011992004{index:02d}"
            patient.save(update_fields=["identidad"])
            record = PreconsultaClinica.objects.create(empresa=self.companies[slug], paciente=patient,
                tipo="general", token_hash=f"native-general-{slug}", token_preview="INERT-QA",
                fecha_expiracion=self.NOW + timedelta(days=5), datos_generales=deepcopy(original.DATA),
                motivo_consulta="Texto histórico no ofrecido", medicamentos_habituales=["histórico"],
                medicamentos_habituales_detalle="Conservar")
            body = self.general_body(request, patient)
            result = workspace.submit(request, "general", "configure", body, patient_id=patient.pk)
            record.refresh_from_db()
            self.assertEqual((record.pk, record.estado), (result["id"], "completada"))
            self.assertEqual(record.motivo_consulta, "Texto histórico no ofrecido")
            self.assertEqual(record.medicamentos_habituales, ["histórico"])
            # The doctor explicitly answered medicamentos_respuesta="no" in
            # this fixture. The ORIGINAL Form.save intentionally clears its
            # derived detail; preserving that field would contradict the form.
            self.assertEqual(record.medicamentos_habituales_detalle, "")
            self.assertEqual(record.datos_generales["formulario_general"]["unknown_general"], original.DATA["formulario_general"]["unknown_general"])
            self.assertEqual(workspace.submit(request, "general", "configure", body, patient_id=patient.pk), result)
            self.assertEqual(PreconsultaClinica.objects.filter(paciente=patient).count(), 1)

    def test_general_completion_keeps_pending_public_invitation_open(self):
        request, patient = self.request(), self.patients["hospital_mia"]
        patient.identidad = "0801199200499"
        patient.save(update_fields=["identidad"])
        record = PreconsultaClinica.objects.create(empresa=self.hospital, paciente=patient, tipo="general",
            token_hash="native-public-link-stays-pending", token_preview="INERT-QA",
            fecha_expiracion=self.NOW + timedelta(days=5), datos_generales={})
        result = workspace.submit(request, "general", "configure", self.general_body(request, patient), patient_id=patient.pk)
        record.refresh_from_db()
        self.assertEqual(record.estado, "pendiente")
        self.assertNotEqual(record.pk, result["id"])
        self.assertEqual(PreconsultaClinica.objects.get(pk=result["id"]).estado, "completada")

    def test_availability_with_existing_appointments_needs_explicit_conflict_confirmation(self):
        request = self.request()
        self.appointment()
        fields = {"profesional": str(self.professionals["hospital_mia"].pk), "fecha": "2030-01-04",
            "fecha_fin": "2030-01-04", "dia_completo": True, "motivo": "Bloqueo sintético"}
        body = self.payload(request, "availability", fields)
        with self.assertRaises(FormErrors):
            workspace.submit(request, "availability", "create", body)
        self.assertFalse(BloqueoDisponibilidadMedica.objects.exists())
        body["fields"]["confirmar_conflictos"] = True
        result = workspace.submit(request, "availability", "create", body)
        self.assertTrue(result["saved"])
