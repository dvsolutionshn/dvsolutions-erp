"""Exact linked scopes and durable outcomes, without clinical payload storage."""

import json
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.contrib.sessions.models import Session
from django.core.exceptions import PermissionDenied
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings
from django.utils.functional import SimpleLazyObject

from clinica.models import Paciente
from . import mutations, test_mutations as existing, views
from .errors import APIError


SCOPE = {"patient_id": 7, "kind": "camara_hiperbarica", "program_id": 8,
         "session_id": 9, "appointment_id": 10, "source_company_slug": "hospital_mia"}


class LinkedScopeTests(SimpleTestCase):
    def test_scope_is_exact_and_pins_every_id_source_and_kind(self):
        self.assertEqual(mutations._scope("linked_control_edit", 9, SCOPE), SCOPE)
        for name in ("patient_id", "program_id", "session_id", "appointment_id"):
            for value in (True, False, 0, -1, 2**63, "7", None, []):
                with self.subTest(name=name, value=value), self.assertRaises(APIError):
                    mutations._scope("linked_control_edit", 9, {**SCOPE, name: value})
        for changed in ({**SCOPE, "source_company_slug": "medical_spa"}, {**SCOPE, "kind": []},
                        {**SCOPE, "kind": "../private"}, {**SCOPE, "patient_name": "private"},
                        {name: value for name, value in SCOPE.items() if name != "appointment_id"}, None):
            with self.subTest(scope=changed), self.assertRaises(APIError):
                mutations._scope("linked_control_edit", 9, changed)
        with self.assertRaises(APIError):
            mutations._scope("linked_control_edit", 11, SCOPE)


class LinkedReceiptTests(TestCase):
    setUp = existing.SubmissionTests.setUp

    def payload(self):
        key = mutations.issue(self.request, "linked_control_edit", 9, self.revision, scope=SCOPE)
        return {"fields": {"accion": "finalizar", "nota_enfermeria": "Contenido clínico ficticio no almacenable"},
                "revision": self.revision, "submission_key": key}

    def execute(self, payload, *, save=None, authorize=None, scope=None, resource_id=9):
        return mutations.execute(self.request, "linked_control_edit", resource_id, payload,
            authorize=authorize or (lambda: None), revision=lambda _: self.revision,
            save=save or (lambda *_: {"id": 9, "outcome": "draft_saved"}), scope=scope or SCOPE)

    def test_each_outcome_is_replayed_even_if_current_record_state_changes(self):
        for outcome in ("draft", "finalized", "draft_saved"):
            payload = self.payload()
            save = Mock(return_value={"id": 9, "outcome": outcome,
                "field_errors": {"firma_paciente": ["Error clínico sintético no almacenable"]},
                "non_field_errors": ["Observación ficticia no almacenable"]})
            result = self.execute(payload, save=save)
            replay = self.execute(payload, save=lambda *_: self.fail("Repeated save"))
            self.assertEqual((result["id"], result["saved"], result["outcome"], result["finalized"]),
                (9, True, outcome, outcome == "finalized"))
            self.assertEqual((replay["id"], replay["outcome"], replay["finalized"]), (9, outcome, outcome == "finalized"))
            self.assertEqual(replay["errors_need_reload"], outcome == "draft_saved")
            self.assertNotIn("field_errors", replay)
            self.assertNotIn("non_field_errors", replay)
            save.assert_called_once()
        stored = str(Session.objects.get(pk=self.session.session_key).get_decoded()[mutations.SESSION_KEY])
        for value in ("Contenido clínico", "Error clínico", "Observación ficticia", "firma_paciente", "field_errors"):
            self.assertNotIn(value, stored)
        self.assertIn("result_outcome", stored)

    def test_scope_and_exact_payload_are_checked_before_receipt_confirmation(self):
        payload = self.payload()
        self.execute(payload)
        for changes in ({"appointment_id": 11}, {"patient_id": 12}, {"program_id": 13},
                        {"kind": "terapias_postquirurgicas"}):
            authorize = Mock()
            with self.assertRaises(APIError):
                self.execute(payload, scope={**SCOPE, **changes}, authorize=authorize)
            authorize.assert_not_called()
        with self.assertRaises(APIError) as caught:
            self.execute({**payload, "fields": {"accion": "borrador"}})
        self.assertEqual(caught.exception.code, "submission_conflict")

    def test_replay_reauthorizes_and_cannot_restore_revoked_clinical_access(self):
        payload = self.payload()
        self.execute(payload)
        def denied():
            raise PermissionDenied("Clinical permission revoked")
        with self.assertRaises(PermissionDenied):
            self.execute(payload, authorize=denied)

    def test_invalid_internal_outcome_rolls_back_model_and_receipt(self):
        for result in (9, {"id": 9, "outcome": "unknown"}, {"id": 10, "outcome": "draft"},
                       {"id": 9, "outcome": "draft", "patient_name": "private"},
                       {"id": 9, "outcome": "draft", "field_errors": {"../../private": ["x"]}}):
            payload = self.payload()
            count = Paciente.objects.count()
            def save(*_):
                Paciente.objects.create(empresa=self.company, nombre="Borrador ficticio con rollback")
                return result
            with self.subTest(result=result), self.assertRaises(APIError):
                self.execute(payload, save=save)
            self.assertEqual(Paciente.objects.count(), count)
            grant = next(item for item in Session.objects.get(pk=self.session.session_key).get_decoded()[mutations.SESSION_KEY]
                         if item["key"] == payload["submission_key"])
            self.assertNotIn("result_id", grant)
            self.assertNotIn("result_outcome", grant)


@override_settings(CLINICA_NATIVE_API_ENABLED=True, CLINICA_NATIVE_WRITES_ENABLED=True, DEBUG=True)
class LinkedBoundaryTests(SimpleTestCase):
    def setUp(self):
        self.factory = RequestFactory()
        mock = patch.object(views.auth, "authenticate_request", side_effect=self.authorize)
        self.auth = mock.start()
        self.addCleanup(mock.stop)

    @staticmethod
    def authorize(request):
        request.user = SimpleNamespace(pk=1)
        request.empresa_erp = SimpleNamespace(slug="hospital_mia", nombre="Clínica ficticia")

    def request(self, method="get", **headers):
        return getattr(self.factory, method)("/api/clinica/mobile/v1/patients/7/controls/camara_hiperbarica/sessions/9/linked/",
            **({"data": "{}", "content_type": "application/json"} if method == "post" else {}),
            HTTP_AUTHORIZATION="Bearer cln_synthetic", **headers)

    def assert_error(self, response, status, code):
        self.assertEqual(response.status_code, status)
        self.assertEqual(json.loads(response.content)["code"], code)
        self.assertIn("no-store", response["Cache-Control"])
        self.assertFalse(response.cookies)

    def blocked_dependency(self):
        raise AssertionError("Blocked boundary loaded clinical dependency")

    @override_settings(CLINICA_NATIVE_API_ENABLED=False)
    def test_api_default_off_precedes_authentication_and_imports(self):
        with patch.object(views, "linked_controls", SimpleLazyObject(self.blocked_dependency)):
            self.assert_error(views.linked_control_form(self.request(), 7, "camara_hiperbarica", 9), 503, "native_api_disabled")
            self.assert_error(views.linked_control_save(self.request("post"), 7, "camara_hiperbarica", 9), 503, "native_api_disabled")
        self.auth.assert_not_called()

    @override_settings(CLINICA_NATIVE_WRITES_ENABLED=False)
    def test_writes_off_precedes_forms_payload_grants_and_imports(self):
        with patch.object(views, "linked_controls", SimpleLazyObject(self.blocked_dependency)):
            self.assert_error(views.linked_control_form(self.request(), 7, "camara_hiperbarica", 9), 503, "native_writes_disabled")
            self.assert_error(views.linked_control_save(self.request("post"), 7, "camara_hiperbarica", 9), 503, "native_writes_disabled")
        self.auth.assert_not_called()

    def test_methods_and_browser_ambient_credentials_do_not_reach_linked_editor(self):
        for view, method in ((views.linked_control_form, "post"), (views.linked_control_save, "get"),
                             (views.linked_control_save, "delete"), (views.linked_control_save, "put")):
            self.assert_error(view(self.request(method), 7, "camara_hiperbarica", 9), 405, "method_not_allowed")
        for headers in ({"HTTP_COOKIE": "sessionid=browser"}, {"HTTP_ORIGIN": "https://example.invalid"}):
            self.assert_error(views.linked_control_form(self.request(**headers), 7, "camara_hiperbarica", 9), 403, "browser_transport_not_allowed")
        self.auth.assert_not_called()

    def test_satellite_owned_linked_detail_does_not_acquire_a_hospital_policy_gate(self):
        for slug in ("medical_spa", "luque_aestetic", "serviciosmedicos"):
            def selected(request):
                self.authorize(request)
                request.empresa_erp.slug = slug
            with patch.object(views.auth, "authenticate_request", side_effect=selected), \
                 patch.object(views.controls, "detail", return_value={"appointment_linked": True, "can_edit": False}), \
                 patch.object(views, "linked_controls", SimpleLazyObject(self.blocked_dependency)):
                response = views.control_detail(self.request(), 7, "camara_hiperbarica", 9)
            self.assertEqual(response.status_code, 200)
            self.assertIsNone(json.loads(response.content)["data"]["linked_control"])
