"""Native workflow transport and exact mutation scopes; no external services."""

import json
from types import SimpleNamespace
from unittest.mock import patch

from django.test import RequestFactory, SimpleTestCase, override_settings
from django.utils.functional import SimpleLazyObject

from . import history_reads, mutations, views
from .errors import APIError


class WorkflowScopeTests(SimpleTestCase):
    def test_typed_therapy_flags_do_not_infer_permissions_from_another_note_area(self):
        for readable, creatable, expected in (([], [], (False, False)),
                (["enfermeria"], ["capilar"], (False, False)),
                (["terapias"], [], (True, False)), ([], ["terapias"], (False, True))):
            scope = {"readable": readable, "creatable": creatable}
            with patch.object(history_reads, "_scope", return_value=(None, scope)):
                self.assertEqual(history_reads.therapy_capabilities(object()),
                    {"therapies_read": expected[0], "therapy_note_create": expected[1]})

    def test_treatment_and_plan_scopes_are_exact_patient_bound_and_not_interchangeable(self):
        for namespace in ("treatment", "plan"):
            action = namespace + "_create"
            scope = {"patient_id": 7, "namespace": namespace}
            self.assertEqual(mutations._scope(action, 7, scope), scope)
            for changed in ({**scope, "patient_id": True}, {**scope, "patient_id": 2**63},
                            {**scope, "namespace": "specialty"}, {**scope, "company": 1},
                            {**scope, "patient_id": 8}, {"namespace": namespace}, None):
                with self.subTest(action=action, scope=changed), self.assertRaises(APIError):
                    mutations._scope(action, 7, changed)

    def test_control_scope_pins_every_selection_without_boolean_or_unbounded_ids(self):
        for kind in ("camara_hiperbarica", "terapias_postquirurgicas"):
            scope = {"patient_id": 7, "kind": kind, "program_id": None, "session_id": None,
                     "phase": None if kind == "camara_hiperbarica" else 1, "number": None}
            self.assertEqual(mutations._scope("control_session_save", 7, scope), scope)
            for field in ("patient_id", "program_id", "session_id", "number"):
                for value in (True, False, 0, -1, 2**63, "2", []):
                    with self.subTest(kind=kind, field=field, value=value), self.assertRaises(APIError):
                        mutations._scope("control_session_save", 7, {**scope, field: value})
            for change in ({"phase": True}, {"phase": 0}, {"phase": 3}, {"phase": "1"},
                           {"kind": "general"}, {"kind": []}, {"company": 1}):
                with self.subTest(change=change), self.assertRaises(APIError):
                    mutations._scope("control_session_save", 7, {**scope, **change})
            with self.assertRaises(APIError):
                mutations._scope("control_session_save", 8, scope)
        with self.assertRaises(APIError):
            mutations._scope("control_session_save", 7, {**scope, "kind": "camara_hiperbarica", "phase": 1})

    def test_slot_scope_only_postoperative_existing_program(self):
        scope = {"patient_id": 7, "kind": "terapias_postquirurgicas", "program_id": 9}
        self.assertEqual(mutations._scope("control_slot_add", 7, scope), scope)
        for changes in ({"kind": "camara_hiperbarica"}, {"program_id": None}, {"program_id": True},
                        {"program_id": 2**63}, {"phase": 1}, {"patient_id": 8}):
            with self.subTest(changes=changes), self.assertRaises(APIError):
                mutations._scope("control_slot_add", 7, {**scope, **changes})

    def test_old_no_scope_revision_contract_is_unchanged(self):
        for action in ("patient_create", "appointment_create", "patient_edit", "appointment_edit"):
            self.assertIsNone(mutations._scope(action, 7))
            with self.assertRaises(APIError):
                mutations._scope(action, 7, {"patient_id": 7})


@override_settings(CLINICA_NATIVE_API_ENABLED=True, CLINICA_NATIVE_WRITES_ENABLED=True, DEBUG=True)
class WorkflowBoundaryTests(SimpleTestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.company = SimpleNamespace(slug="hospital_mia", nombre="Clínica sintética")
        mock = patch.object(views.auth, "authenticate_request", side_effect=self.authorize)
        self.auth = mock.start()
        self.addCleanup(mock.stop)

    def authorize(self, request):
        request.empresa_erp = self.company
        request.user = SimpleNamespace(pk=1)

    def request(self, method="get", query=""):
        return getattr(self.factory, method)("/api/clinica/mobile/v1/treatments/" + query,
            **({"data": "{}", "content_type": "application/json"} if method == "post" else {}),
            HTTP_AUTHORIZATION="Bearer cln_synthetic")

    def assert_error(self, response, status, code):
        self.assertEqual(response.status_code, status)
        self.assertEqual(json.loads(response.content)["code"], code)
        self.assertIn("no-store", response["Cache-Control"])
        self.assertFalse(response.cookies)

    @staticmethod
    def routes():
        return [(views.clinical_treatments, ()), (views.patient_treatments, (7,)),
                (views.treatment_detail, (9,)), (views.treatment_form, (7,)),
                (views.treatment_options, ()), (views.treatment_options, (7,)),
                (views.patient_plans, (7,)), (views.plan_form, (7,)),
                (views.plan_detail, (7, "manual", 9)),
                (views.clinical_controls, (7, "camara_hiperbarica")),
                (views.control_board, (7, "terapias_postquirurgicas", 9)),
                (views.control_form, (7, "camara_hiperbarica")),
                (views.control_detail, (7, "camara_hiperbarica", 10)),
                (views.control_slot_form, (7, "terapias_postquirurgicas", 9))]

    @override_settings(CLINICA_NATIVE_API_ENABLED=False)
    def test_new_routes_are_disabled_before_auth_or_optional_imports(self):
        def unavailable():
            raise AssertionError("Disabled API imported a clinical dependency")
        with patch.object(views, "treatments", SimpleLazyObject(unavailable)), \
             patch.object(views, "controls", SimpleLazyObject(unavailable)):
            for view, args in self.routes():
                with self.subTest(view=view.__name__):
                    self.assert_error(view(self.request(), *args), 503, "native_api_disabled")
            for view, args in ((views.control_create, (7, "camara_hiperbarica")),
                               (views.control_slot_add, (7, "terapias_postquirurgicas", 9))):
                self.assert_error(view(self.request("post"), *args), 503, "native_api_disabled")
        self.auth.assert_not_called()

    @override_settings(CLINICA_NATIVE_WRITES_ENABLED=False)
    def test_write_flag_precedes_forms_grants_payload_and_domain_dependencies(self):
        def unavailable():
            raise AssertionError("Disabled writes imported a clinical dependency")
        with patch.object(views, "treatments", SimpleLazyObject(unavailable)), \
             patch.object(views, "controls", SimpleLazyObject(unavailable)):
            for view, method, args in [(views.treatment_form, "get", (7,)),
                    (views.treatment_options, "get", ()), (views.plan_form, "get", (7,)),
                    (views.patient_treatments, "post", (7,)), (views.patient_plans, "post", (7,)),
                    (views.control_form, "get", (7, "camara_hiperbarica")),
                    (views.control_detail, "post", (7, "camara_hiperbarica", 10)),
                    (views.control_create, "post", (7, "camara_hiperbarica")),
                    (views.control_slot_form, "get", (7, "terapias_postquirurgicas", 9)),
                    (views.control_slot_add, "post", (7, "terapias_postquirurgicas", 9))]:
                self.assert_error(view(self.request(method), *args), 503, "native_writes_disabled")
        self.auth.assert_not_called()

    def test_mutating_detail_and_delete_methods_are_not_available(self):
        for view, args in self.routes():
            for method in ("delete", "patch", "put"):
                self.assert_error(view(self.request(method), *args), 405, "method_not_allowed")
        for view, args in [(views.treatment_detail, (9,)), (views.plan_detail, (7, "manual", 9))]:
            self.assert_error(view(self.request("post"), *args), 405, "method_not_allowed")
        self.auth.assert_not_called()

    def test_lists_forward_only_bounded_parameters_and_authenticated_company(self):
        with patch.object(views.treatments, "list_treatments", return_value={"data": {"items": []}}) as read:
            request = self.request(query="?q=Ficticio&state=activo&page=2&page_size=5&company=foreign")
            response = views.patient_treatments(request, 7)
            read.assert_called_once_with(request, q="Ficticio", state="activo", page=2, page_size=5, patient_id=7)
            self.assertEqual(json.loads(response.content)["company"]["slug"], "hospital_mia")
        for query in ("?q=" + "x" * 201, "?page=0", "?page=10000", "?page_size=51"):
            with patch.object(views.treatments, "list_treatments") as read:
                self.assert_error(views.clinical_treatments(self.request(query=query)), 400, "invalid_request")
                read.assert_not_called()

    def test_control_form_selection_is_single_canonical_and_bound_to_the_path(self):
        with patch.object(views.controls, "prepare", return_value={"scope": {}}) as prepare:
            request = self.request(query="?program_id=9&session_id=10&phase=2&number=4")
            response = views.control_form(request, 7, "terapias_postquirurgicas")
            self.assertEqual(response.status_code, 200)
            prepare.assert_called_once_with(request, 7, "terapias_postquirurgicas",
                program_id=9, session_id=10, phase=2, number=4)
        with patch.object(views.controls, "submit", return_value={"saved": True, "id": 10}) as save:
            request = self.request("post", "?program_id=9&phase=2&number=4")
            self.assertEqual(views.control_detail(request, 7, "terapias_postquirurgicas", 10).status_code, 200)
            save.assert_called_once_with(request, {}, 7, "terapias_postquirurgicas",
                program_id=9, session_id=10, phase=2, number=4)
        for query in ("?program_id=01", "?program_id=0", "?program_id=9223372036854775808",
                      "?phase=3", "?number=1&number=2", "?session_id=10&session_id=10"):
            with self.subTest(query=query), patch.object(views.controls, "prepare") as prepare:
                self.assert_error(views.control_form(self.request(query=query), 7, "terapias_postquirurgicas"), 400, "invalid_request")
                prepare.assert_not_called()
        for view, args, query in ((views.control_create, (7, "camara_hiperbarica"), "?session_id=10"),
                                 (views.control_detail, (7, "camara_hiperbarica", 10), "?session_id=11")):
            with patch.object(views.controls, "submit") as save:
                self.assert_error(view(self.request("post", query), *args), 400, "invalid_request")
                save.assert_not_called()

    def test_browser_transport_cannot_reach_new_workflows(self):
        for view, args in self.routes():
            request = self.request()
            request.COOKIES["sessionid"] = "ambient-browser"
            self.assert_error(view(request, *args), 403, "browser_transport_not_allowed")
        self.auth.assert_not_called()
