"""Invoice intent/receipt boundaries with no real records or delivery."""
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.core.exceptions import PermissionDenied
from django.http import HttpResponse, HttpResponseRedirect
from django.test import RequestFactory, SimpleTestCase, override_settings
from django.utils import timezone

from . import invoice_action_contract as contract, mutations, views
from .errors import APIError


class InvoiceActionScopeTests(SimpleTestCase):
    def test_closed_scope_binds_invoice_action_and_payment(self):
        for action in contract.ACTIONS:
            payment = 2 if action in contract.PAYMENT_ACTIONS else None
            value = contract.scope(1, action, payment)
            self.assertEqual(set(value), {"invoice_id", "action", "payment_id"})
            if action == "send":
                with self.assertRaises(APIError):
                    mutations._scope("invoice_action", 1, value)
            else:
                self.assertEqual(mutations._scope("invoice_action", 1, value), value)

    def test_scope_rejects_unbound_ids_unknown_fields_and_payment_confusion(self):
        good = contract.scope(1, "edit")
        values = [{**good, "invoice_id": True}, {**good, "invoice_id": 0},
                  {**good, "invoice_id": 2}, {**good, "action": "delete"},
                  {**good, "company_id": 2}, {**good, "payment_id": 2},
                  {**good, "action": "payment_void"},
                  {**good, "action": "payment_edit", "payment_id": True}]
        for value in values:
            with self.subTest(value=value), self.assertRaises(APIError):
                contract.validate(value, 1)


class InvoiceReceiptBoundaryTests(SimpleTestCase):
    def setup_intent(self, action="void", *, complete=False):
        scope = contract.scope(1, action)
        payload = {"fields": {"motivo": "Motivo ficticio"}, "revision": "a" * 64, "submission_key": "b" * 32}
        grant = {"key": payload["submission_key"], "action": "invoice_action", "resource_id": 1,
                 "scope": scope, "revision": payload["revision"], "expires": timezone.now().timestamp() + 1000}
        if complete:
            grant.update(result_id=1, payload_hash=mutations.fingerprint({"action": "invoice_action", "id": 1,
                "fields": payload["fields"], "revision": payload["revision"], "scope": scope}))
        data = {mutations.SESSION_KEY: [grant]}
        first = patch.object(mutations.transaction, "atomic", side_effect=lambda: nullcontext())
        second = patch.object(mutations, "_locked_session", return_value=(object(), data, object()))
        third = patch.object(mutations, "_store")
        first.start(); second.start(); stored = third.start()
        for handle in (first, second, third):
            self.addCleanup(handle.stop)
        return scope, payload, grant, stored

    def test_unused_grant_runs_full_authorization_and_commits_same_invoice_receipt(self):
        scope, payload, grant, stored = self.setup_intent()
        authorize, save = Mock(return_value=object()), Mock(return_value=1)
        result = mutations.execute(object(), "invoice_action", 1, payload, authorize=authorize,
            revision=lambda context: payload["revision"], save=save, scope=scope)
        self.assertEqual(result, {"id": 1, "saved": True})
        authorize.assert_called_once_with()
        self.assertEqual(grant["result_id"], 1)
        stored.assert_called_once()

    def test_completed_void_and_delete_replay_reauthorize_without_reexecuting(self):
        for action in ("void", "delete_draft", "delete_historical"):
            with self.subTest(action=action):
                scope, payload, grant, stored = self.setup_intent(action, complete=True)
                authorize, save = Mock(return_value=None), Mock()
                self.assertEqual(mutations.execute(object(), "invoice_action", 1, payload,
                    authorize=authorize, revision=Mock(), save=save, scope=scope), {"id": 1, "saved": True})
                authorize.assert_called_once_with(replay=True)
                save.assert_not_called(); stored.assert_not_called()

    def test_revoked_permission_blocks_even_a_matching_committed_receipt(self):
        scope, payload, grant, stored = self.setup_intent("delete_draft", complete=True)
        save = Mock()
        with self.assertRaises(PermissionDenied):
            mutations.execute(object(), "invoice_action", 1, payload,
                authorize=Mock(side_effect=PermissionDenied), revision=Mock(), save=save, scope=scope)
        save.assert_not_called(); stored.assert_not_called()

    def test_changed_body_cannot_use_deleted_target_replay_mode(self):
        scope, payload, grant, stored = self.setup_intent("delete_historical", complete=True)
        payload["fields"] = {"motivo": "Otro motivo ficticio"}
        authorize, save = Mock(), Mock()
        with self.assertRaises(APIError) as failure:
            mutations.execute(object(), "invoice_action", 1, payload, authorize=authorize,
                revision=Mock(), save=save, scope=scope)
        self.assertEqual(failure.exception.code, "submission_conflict")
        authorize.assert_not_called(); save.assert_not_called(); stored.assert_not_called()

    def test_unexpected_result_invoice_is_never_receipted(self):
        scope, payload, grant, stored = self.setup_intent()
        with self.assertRaises(APIError):
            mutations.execute(object(), "invoice_action", 1, payload, authorize=Mock(),
                revision=lambda context: payload["revision"], save=Mock(return_value=2), scope=scope)
        stored.assert_not_called()
        self.assertNotIn("result_id", grant)


@override_settings(CLINICA_NATIVE_API_ENABLED=True, CLINICA_NATIVE_WRITES_ENABLED=True)
class InvoiceActionTransportTests(SimpleTestCase):
    def setUp(self):
        self.company = SimpleNamespace(pk=1, slug="hospital_mia", nombre="Clínica ficticia")
        self.actions = SimpleNamespace(prepare=Mock(return_value={}), options=Mock(return_value={"data": {}, "meta": {}}),
            submit=Mock(return_value={"id": 1, "saved": True}),
            receipt=Mock(return_value=HttpResponse(b"%PDF synthetic", content_type="application/pdf")))
        self.delivery = SimpleNamespace(prepare=Mock(return_value={}),
            submit=Mock(return_value={"id": 1, "status": "sent", "sent": True, "retry_allowed": False}))
        for target, value in (("invoice_actions", self.actions), ("invoice_delivery", self.delivery),
                              ("auth", SimpleNamespace(authenticate_request=lambda request: request))):
            adapter = patch.object(views, target, value); adapter.start(); self.addCleanup(adapter.stop)

    def request(self, query="", *, post=False, **headers):
        factory = RequestFactory()
        request = (factory.post("/" + query, '{"fields":{"confirm":true},"revision":"r","submission_key":"s"}',
            content_type="application/json", secure=True, **headers) if post else factory.get("/" + query, secure=True, **headers))
        request.empresa_erp = self.company
        return request

    def test_send_dispatches_directly_not_to_transactional_invoice_mutations(self):
        self.assertEqual(views.invoice_action_save(self.request(post=True), 1, "send").status_code, 200)
        self.delivery.submit.assert_called_once()
        self.actions.submit.assert_not_called()
        self.assertIn("default", views.invoice_action_save._non_atomic_requests)

    def test_invoice_payment_context_is_closed_before_adapter_dispatch(self):
        for query, action in (("?payment_id=2", "edit"), ("?company_id=2", "date"),
                              ("?payment_id=2&payment_id=3", "payment_edit"), ("", "payment_void")):
            with self.subTest(query=query):
                self.assertEqual(views.invoice_action_form(self.request(query), 1, action).status_code, 400)
        self.assertEqual(views.invoice_action_form(self.request("?payment_id=2"), 1, "payment_edit").status_code, 200)
        self.actions.prepare.assert_called_once()

    def test_disabled_write_flag_and_ambient_browser_fail_before_delivery(self):
        with override_settings(CLINICA_NATIVE_WRITES_ENABLED=False):
            self.assertEqual(views.invoice_action_save(self.request(post=True), 1, "send").status_code, 503)
        self.assertEqual(views.invoice_action_save(self.request(post=True, HTTP_COOKIE="sessionid=browser"), 1, "send").status_code, 403)
        self.delivery.submit.assert_not_called()

    def test_receipt_never_exports_html_redirect_or_cookie(self):
        response = views.invoice_payment_receipt(self.request(), 1, 2)
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response["Cache-Control"])
        self.assertFalse(response.cookies)
        for invalid in (HttpResponseRedirect("/login/"), HttpResponse("Login", content_type="text/html")):
            self.actions.receipt.return_value = invalid
            self.assertEqual(views.invoice_payment_receipt(self.request(), 1, 2).status_code, 503)
