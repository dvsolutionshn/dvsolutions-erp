"""Native original invitations: synthetic records, no live transport."""
import json
from unittest.mock import patch

from django.core.exceptions import PermissionDenied
from django.contrib.sessions.models import Session
from django.contrib.sessions.backends.db import SessionStore
from django.http import Http404
from django.test import RequestFactory, override_settings
from django.test.utils import CaptureQueriesContext
from django.db import connection

from clinica.models import CitaClinica, PreconsultaClinica
from core.models import Usuario
from crm.test_citas_virtuales import _VirtualFixtures
from . import auth, mutations, preconsultations as pre
from .errors import APIError
from .write_forms import FormErrors


@override_settings(PUBLIC_BASE_URL="https://clinic.example", ACCESS_PUBLIC_BASE_URL="", CLINICA_NATIVE_WRITES_ENABLED=True)
class NativePreconsultationTests(_VirtualFixtures):
    def setUp(self):
        super().setUp()
        refresh = patch.object(auth, "authenticate_request", side_effect=self.reauthenticate)
        refresh.start()
        self.addCleanup(refresh.stop)

    @staticmethod
    def reauthenticate(request):
        request.user = Usuario.objects.get(pk=request.user.pk)
        return request

    def request(self, slug="hospital_mia", actor=None):
        request = RequestFactory().get("/api/clinica/mobile/v1/workspace/clinical/preconsultations/")
        request.user, request.empresa_erp = actor or self.admin, self.companies[slug]
        request.clinica_native_check_source = lambda company: True
        session = SessionStore()
        session.update({"clinica_audience": auth.AUDIENCE, "clinica_user": str(request.user.pk), "clinica_company": request.empresa_erp.pk})
        session.save()
        request.clinica_native_session = session
        return request

    def body(self, request, patient_id, fields=None):
        form = pre.prepare(request, "preconsultations", "create", patient_id=patient_id)
        return {"fields": fields or {"tipo": "general"}, "revision": form["revision"], "submission_key": form["submission_key"]}

    def submit_link(self, request, patient_id, body):
        return pre.submit(request, "preconsultations", "create", body, patient_id=patient_id)

    def test_all_four_original_invitations_replay_without_token_persistence(self):
        for slug in self.SLUGS:
            request, patient = self.request(slug), self.patients[slug]
            body = self.body(request, patient.pk)
            first = self.submit_link(request, patient.pk, body)
            self.assertTrue(first["token_available"])
            self.assertTrue(first["url"].startswith("https://clinic.example/"))
            item = PreconsultaClinica.objects.get(pk=first["id"])
            self.assertEqual((item.empresa_id, item.paciente_id, item.creada_por_id), (patient.empresa_id, patient.pk, request.user.pk))
            self.assertEqual(item.estado, "pendiente")
            raw = first["url"].rstrip("/").rsplit("/", 1)[1]
            durable = json.dumps(Session.objects.get(session_key=request.clinica_native_session.session_key).get_decoded())
            self.assertNotIn(raw, durable)
            self.assertNotIn(first["url"], durable)
            replay = self.submit_link(request, patient.pk, body)
            self.assertEqual(replay["id"], first["id"])
            self.assertIsNone(replay["url"])
            self.assertFalse(replay["token_available"])
            self.assertEqual(PreconsultaClinica.objects.filter(empresa=patient.empresa, paciente=patient).count(), 1)

    def test_original_replacement_revokes_only_matching_pending_invitation(self):
        request, patient = self.request(), self.patients["hospital_mia"]
        first = self.submit_link(request, patient.pk, self.body(request, patient.pk))
        second = self.submit_link(request, patient.pk, self.body(request, patient.pk))
        self.assertNotEqual(first["id"], second["id"])
        self.assertEqual(PreconsultaClinica.objects.get(pk=first["id"]).estado, "revocada")

    def test_patient_scope_and_unknown_fields_do_not_create_records(self):
        request, patient = self.request(), self.patients["hospital_mia"]
        with self.assertRaises(Http404):
            self.body(request, self.patients["medical_spa"].pk)
        body = self.body(request, patient.pk, {"tipo": "general", "url": "https://bad.example"})
        with self.assertRaises(APIError):
            self.submit_link(request, patient.pk, body)
        self.assertEqual(PreconsultaClinica.objects.count(), 0)

    def test_two_appointments_require_explicit_selection_and_foreign_is_rejected(self):
        request, patient = self.request(), self.patients["hospital_mia"]
        first = CitaClinica.objects.create(empresa=patient.empresa, paciente=patient, fecha_hora=self.NOW)
        CitaClinica.objects.create(empresa=patient.empresa, paciente=patient, fecha_hora=self.NOW)
        with self.assertRaises(FormErrors):
            self.submit_link(request, patient.pk, self.body(request, patient.pk))
        result = self.submit_link(request, patient.pk, self.body(request, patient.pk, {"tipo": "general", "cita_id": str(first.pk)}))
        self.assertEqual(PreconsultaClinica.objects.get(pk=result["id"]).cita_id, first.pk)
        foreign = self.patients["medical_spa"]
        other = CitaClinica.objects.create(empresa=foreign.empresa, paciente=foreign, fecha_hora=self.NOW)
        with self.assertRaises(FormErrors):
            self.submit_link(request, patient.pk, self.body(request, patient.pk, {"tipo": "general", "cita_id": str(other.pk)}))

    def test_readonly_and_invalid_origin_block_before_invitation_creation(self):
        request = self.request(actor=self.reader)
        with self.assertRaises(PermissionDenied):
            self.body(request, self.patients["hospital_mia"].pk)
        with override_settings(PUBLIC_BASE_URL="http://clinic.example"):
            with self.assertRaises(APIError):
                self.body(self.request(), self.patients["hospital_mia"].pk)
        self.assertEqual(PreconsultaClinica.objects.count(), 0)

    def test_receipt_storage_failure_rolls_back_invitation_and_revocation(self):
        request, patient = self.request(), self.patients["hospital_mia"]
        first = self.submit_link(request, patient.pk, self.body(request, patient.pk))
        body = self.body(request, patient.pk)
        with patch.object(mutations, "_store", side_effect=RuntimeError("synthetic rollback")):
            with self.assertRaises(RuntimeError):
                self.submit_link(request, patient.pk, body)
        self.assertEqual(PreconsultaClinica.objects.count(), 1)
        self.assertEqual(PreconsultaClinica.objects.get(pk=first["id"]).estado, "pendiente")

    def test_metadata_projection_has_no_contact_answers_or_secret(self):
        request, patient = self.request(), self.patients["hospital_mia"]
        result = self.submit_link(request, patient.pk, self.body(request, patient.pk))
        item = PreconsultaClinica.objects.get(pk=result["id"])
        item.datos_generales = {"private_answer": "PRIVATE-ANSWER-QA"}
        item.save(update_fields=["datos_generales"])
        data = json.dumps([pre.listing(request, "preconsultations", patient_id=patient.pk),
            pre.detail(request, "preconsultations", item.pk, patient_id=patient.pk)])
        for forbidden in ("PRIVATE-ANSWER-QA", "PRIVATE-CONTACT-QA", item.token_hash, result["url"]):
            self.assertNotIn(forbidden, data)
        self.assertEqual(pre.options(request, "preconsultations", "create", "cita_id", patient_id=patient.pk, q="2026-99-99")["data"]["items"], [])

    def test_delegate_only_generates_general_without_prefilling_private_answers(self):
        self.reception.puede_enviar_enlace_historia_clinica = True
        self.reception.save(update_fields=["puede_enviar_enlace_historia_clinica"])
        request, patient = self.request(actor=self.receptionist), self.patients["hospital_mia"]
        # Existing private answers are not a prerequisite for a delegated link.
        administrator = self.request()
        existing = self.submit_link(administrator, patient.pk, self.body(administrator, patient.pk))
        PreconsultaClinica.objects.filter(pk=existing["id"]).update(datos_generales={"private_answer": "PRIVATE-ANSWER-QA"})
        with CaptureQueriesContext(connection) as captured:
            body = self.body(request, patient.pk)
            saved = self.submit_link(request, patient.pk, body)
        for query in captured:
            sql = query["sql"]
            if sql.lstrip().upper().startswith("SELECT") and '"clinica_preconsultaclinica"' in sql:
                projection = sql.split(" FROM ", 1)[0]
                if '"datos_generales"' in projection:
                    # Only the original completed-history eligibility check
                    # may inspect completed answers; revisions never fetch them.
                    self.assertIn("'completada'", sql)
        invitation = PreconsultaClinica.objects.get(pk=saved["id"])
        self.assertTrue(invitation.sin_datos_previos)
        self.assertEqual(invitation.datos_generales, {})
        with self.assertRaises(FormErrors):
            self.submit_link(request, patient.pk, self.body(request, patient.pk, {"tipo": "tricopigmentacion"}))

    def test_delegate_monitoring_only_sees_own_links_and_foreign_appointment_is_quarantined(self):
        self.reception.puede_enviar_enlace_historia_clinica = True
        self.reception.save(update_fields=["puede_enviar_enlace_historia_clinica"])
        admin, patient = self.request(), self.patients["hospital_mia"]
        first = self.submit_link(admin, patient.pk, self.body(admin, patient.pk))
        request = self.request(actor=self.receptionist)
        self.assertEqual(pre.listing(request, "preconsultations", patient_id=patient.pk)["data"]["items"], [])
        with self.assertRaises(Http404):
            pre.detail(request, "preconsultations", first["id"], patient_id=patient.pk)
        second = self.submit_link(request, patient.pk, self.body(request, patient.pk))
        listed = pre.listing(request, "preconsultations", patient_id=patient.pk)["data"]["items"]
        self.assertEqual([row["id"] for row in listed], [second["id"]])
        foreign = self.patients["medical_spa"]
        appointment = CitaClinica.objects.create(empresa=foreign.empresa, paciente=foreign, fecha_hora=self.NOW)
        PreconsultaClinica.objects.filter(pk=second["id"]).update(cita=appointment)
        with self.assertRaises(PermissionDenied):
            pre.listing(request, "preconsultations", patient_id=patient.pk)
