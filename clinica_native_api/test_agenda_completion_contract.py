"""Closed agenda intents and technical receipts; no database or transports."""
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.core.exceptions import PermissionDenied
from django.test import RequestFactory, SimpleTestCase, override_settings
from django.utils import timezone

from . import mutations, views
from .errors import APIError


def create_scope():
    return {"patient_id": 9, "kind": "camara_hiperbarica", "program_id": None,
            "session_id": None, "appointment_id": 7, "source_company_slug": "hospital_mia"}


class AgendaCompletionScopeTests(SimpleTestCase):
    def test_auxiliary_scope_is_closed_and_bound_to_parent_and_source(self):
        for parent in (None, 7):
            for kind in ("patient", "treatment"):
                scope = {"kind": kind, "appointment_id": parent, "source_company_slug": "hospital_mia"}
                self.assertEqual(mutations._scope("appointment_auxiliary", parent, scope), scope)
                for change in ({"kind": "service"}, {"appointment_id": True}, {"appointment_id": 8},
                        {"source_company_slug": []}, {"source_company_slug": "other"}, {"company_id": 1}):
                    with self.subTest(change=change), self.assertRaises(APIError):
                        mutations._scope("appointment_auxiliary", parent, {**scope, **change})

    def test_first_linked_scope_has_no_assignable_program_or_session(self):
        scope = create_scope()
        self.assertEqual(mutations._scope("linked_control_create", 7, scope), scope)
        for change in ({"program_id": 1}, {"session_id": 1}, {"patient_id": True},
                {"patient_id": 0}, {"appointment_id": 8}, {"source_company_slug": "medical_spa"},
                {"kind": "other"}, {"company_id": 1}):
            with self.subTest(change=change), self.assertRaises(APIError):
                mutations._scope("linked_control_create", 7, {**scope, **change})
        with self.assertRaises(APIError):
            mutations._scope("linked_control_edit", 7, scope)


class AgendaCompletionReceiptTests(SimpleTestCase):
    def intent(self, action, resource_id, scope=None):
        payload = {"fields": {"accion": "borrador"}, "revision": "a" * 64, "submission_key": "b" * 32}
        grant = {"key": payload["submission_key"], "action": action, "resource_id": resource_id,
                 "revision": payload["revision"], "expires": timezone.now().timestamp() + 1000}
        if scope is not None:
            grant["scope"] = scope
        data = {mutations.SESSION_KEY: [grant]}
        handles = [patch.object(mutations.transaction, "atomic", side_effect=lambda: nullcontext()),
                   patch.object(mutations, "_locked_session", return_value=(object(), data, object())),
                   patch.object(mutations, "_store")]
        for handle in handles:
            handle.start()
            self.addCleanup(handle.stop)
        return payload, grant

    def test_first_linked_receipt_acknowledges_new_session_without_recreating_it(self):
        scope = create_scope()
        payload, grant = self.intent("linked_control_create", 7, scope)
        authorize, save = Mock(return_value=object()), Mock(return_value={"id": 21, "outcome": "draft"})
        first = mutations.execute(object(), "linked_control_create", 7, payload, authorize=authorize,
            revision=lambda _: payload["revision"], save=save, scope=scope)
        self.assertEqual(first["id"], 21)
        self.assertEqual(grant["resource_id"], 7)
        self.assertEqual(grant["result_id"], 21)
        replay = mutations.execute(object(), "linked_control_create", 7, payload, authorize=authorize,
            revision=Mock(side_effect=AssertionError("No mutable rerevision on matching receipt")), save=save, scope=scope)
        self.assertEqual(replay["id"], 21)
        authorize.assert_called_with(replay=True)
        self.assertEqual(save.call_count, 1)

    def test_first_linked_fallback_receipt_never_stores_clinical_errors(self):
        scope = create_scope()
        payload, grant = self.intent("linked_control_create", 7, scope)
        save = Mock(return_value={"id": 21, "outcome": "draft_saved",
            "field_errors": {"observaciones": ["SYNTHETIC-SENSITIVE-ERROR"]}})
        first = mutations.execute(object(), "linked_control_create", 7, payload, authorize=Mock(),
            revision=lambda _: payload["revision"], save=save, scope=scope)
        self.assertTrue(first["field_errors"])
        self.assertNotIn("SYNTHETIC-SENSITIVE-ERROR", str(grant))
        replay = mutations.execute(object(), "linked_control_create", 7, payload, authorize=Mock(),
            revision=Mock(), save=save, scope=scope)
        self.assertTrue(replay["errors_need_reload"])
        self.assertNotIn("field_errors", replay)
        self.assertEqual(save.call_count, 1)

    def test_changed_intent_and_revoked_access_never_reuse_first_control_receipt(self):
        scope = create_scope()
        payload, grant = self.intent("linked_control_create", 7, scope)
        save = Mock(return_value={"id": 21, "outcome": "finalized"})
        mutations.execute(object(), "linked_control_create", 7, payload, authorize=Mock(),
            revision=lambda _: payload["revision"], save=save, scope=scope)
        authorize = Mock()
        with self.assertRaises(APIError):
            mutations.execute(object(), "linked_control_create", 7, {**payload, "fields": {}},
                authorize=authorize, revision=Mock(), save=save, scope=scope)
        authorize.assert_not_called()
        with self.assertRaises(PermissionDenied):
            mutations.execute(object(), "linked_control_create", 7, payload,
                authorize=Mock(side_effect=PermissionDenied), revision=Mock(), save=save, scope=scope)
        self.assertEqual(save.call_count, 1)

    def test_multi_attention_receipt_replays_exact_created_ids_not_a_group_query(self):
        payload, grant = self.intent("appointment_create", None)
        save = Mock(return_value={"id": 21, "outcome": "appointments_created", "created_ids": [21, 22, 23]})
        first = mutations.execute(object(), "appointment_create", None, payload, authorize=Mock(),
            revision=lambda _: payload["revision"], save=save)
        replay = mutations.execute(object(), "appointment_create", None, payload, authorize=Mock(),
            revision=Mock(), save=save)
        self.assertEqual(first, replay)
        self.assertEqual(first["count"], 3)
        self.assertEqual(grant["appointment_created_ids"], [21, 22, 23])
        self.assertNotIn("fields", grant)
        self.assertEqual(save.call_count, 1)

    def test_multi_attention_result_rejects_ambiguous_or_unbounded_ids(self):
        for ids in ([], [1, 1], [True], [2, 1], list(range(1, 34))):
            with self.subTest(ids=ids), self.assertRaises(APIError):
                mutations._appointment_result({"id": 1, "outcome": "appointments_created", "created_ids": ids})
        with self.assertRaises(APIError):
            mutations._appointment_result({"id": 1, "outcome": "appointments_created", "created_ids": [1], "phone": "private"})


@override_settings(CLINICA_NATIVE_API_ENABLED=True, CLINICA_NATIVE_WRITES_ENABLED=True)
class AgendaCompletionTransportTests(SimpleTestCase):
    def request(self, method="get", path="/native/"):
        request = getattr(RequestFactory(), method)(path, secure=True, content_type="application/json")
        request.empresa_erp = SimpleNamespace(slug="hospital_mia", nombre="Clínica ficticia")
        return request

    def test_browser_transport_never_dispatches_auxiliary_or_control_writes(self):
        with patch.object(views.auth, "authenticate_request") as authenticate, \
                patch.object(views, "appointment_auxiliaries", SimpleNamespace(submit=Mock())) as auxiliary:
            for callback, args in ((views.appointment_auxiliary_save, ("patient",)),
                    (views.appointment_control, (7, "camara_hiperbarica"))):
                request = self.request("post")
                request.COOKIES["sessionid"] = "ambient"
                self.assertEqual(callback(request, *args).status_code, 403)
            authenticate.assert_not_called()
            auxiliary.submit.assert_not_called()

    def test_duplicate_or_noncanonical_parent_query_never_reaches_auxiliary(self):
        with patch.object(views.auth, "authenticate_request"), \
                patch.object(views, "appointment_auxiliaries", SimpleNamespace(prepare=Mock())) as auxiliary:
            for query in ("?appointment_id=01", "?appointment_id=7&appointment_id=8", "?company=other"):
                self.assertEqual(views.appointment_auxiliary_form(self.request(path="/native/" + query), "patient").status_code, 400)
            auxiliary.prepare.assert_not_called()

    @override_settings(CLINICA_NATIVE_WRITES_ENABLED=False)
    def test_readonly_control_detail_does_not_need_native_write_activation(self):
        reader = Mock(return_value={"id": 7, "sections": []})
        with patch.object(views.auth, "authenticate_request"), \
                patch.object(views, "linked_controls", SimpleNamespace(detail=reader, prepare_create=Mock())) as controls:
            self.assertEqual(views.appointment_control(self.request(), 7, "camara_hiperbarica").status_code, 200)
            self.assertEqual(views.appointment_control_form(self.request(), 7, "camara_hiperbarica").status_code, 503)
            controls.prepare_create.assert_not_called()
            reader.assert_called_once()
