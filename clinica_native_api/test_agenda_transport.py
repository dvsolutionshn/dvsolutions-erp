"""Native calendar/action boundaries; no deployed data or real transports."""

import json
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.contrib.sessions.models import Session
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings
from django.utils.functional import SimpleLazyObject

from . import mutations, test_mutations as existing, views
from .errors import APIError


class AgendaActionScopeTests(SimpleTestCase):
    def test_action_scope_is_exact_and_does_not_borrow_general_edit_intents(self):
        for action in ("reschedule", "state", "cancel", "marks"):
            for source in ("hospital_mia", "medical_spa", "luque_aestetic", "serviciosmedicos"):
                scope = {"appointment_id": 7, "action": action, "source_company_slug": source}
                self.assertEqual(mutations._scope("agenda_action", 7, scope), scope)
                for changed in ({**scope, "appointment_id": True}, {**scope, "appointment_id": 2**63},
                                {**scope, "appointment_id": 8}, {**scope, "action": "delete"},
                                {**scope, "action": []}, {**scope, "source_company_slug": "foreign"},
                                {**scope, "patient_name": "private"}, None):
                    with self.subTest(action=action, source=source, scope=changed), self.assertRaises(APIError):
                        mutations._scope("agenda_action", 7, changed)
                with self.assertRaises(APIError):
                    mutations._scope("appointment_edit", 7, scope)


class AgendaActionReceiptTests(TestCase):
    setUp = existing.SubmissionTests.setUp

    def test_action_and_source_binding_precedes_replay_and_preserves_old_response(self):
        scope = {"appointment_id": 7, "action": "reschedule", "source_company_slug": "hospital_mia"}
        key = mutations.issue(self.request, "agenda_action", 7, self.revision, scope=scope)
        body = {"fields": {"nota": "Texto ficticio privado"}, "revision": self.revision, "submission_key": key}
        save = Mock(return_value=7)
        kwargs = {"authorize": lambda: None, "revision": lambda _: self.revision, "save": save}
        first = mutations.execute(self.request, "agenda_action", 7, body, scope=scope, **kwargs)
        replay = mutations.execute(self.request, "agenda_action", 7, body, scope=scope, **kwargs)
        self.assertEqual(first, {"id": 7, "saved": True})
        self.assertEqual(first, replay)
        save.assert_called_once()
        for changed in ({**scope, "action": "marks"}, {**scope, "source_company_slug": "medical_spa"},
                        {**scope, "appointment_id": 8}):
            with self.assertRaises(APIError) as caught:
                mutations.execute(self.request, "agenda_action", changed["appointment_id"], body, scope=changed, **kwargs)
            self.assertEqual(caught.exception.code, "form_expired")
        stored = str(Session.objects.get(pk=self.session.session_key).get_decoded()[mutations.SESSION_KEY])
        self.assertNotIn("Texto ficticio", stored)
        self.assertNotIn("nota", stored)


@override_settings(CLINICA_NATIVE_API_ENABLED=True, CLINICA_NATIVE_WRITES_ENABLED=True, DEBUG=True)
class AgendaBoundaryTests(SimpleTestCase):
    def setUp(self):
        self.factory = RequestFactory()
        mock = patch.object(views.auth, "authenticate_request", side_effect=self.authorize)
        self.auth = mock.start()
        self.addCleanup(mock.stop)

    @staticmethod
    def authorize(request):
        request.user = SimpleNamespace(pk=1)
        request.empresa_erp = SimpleNamespace(slug="hospital_mia", nombre="Clínica ficticia")

    def request(self, method="get", query="", **headers):
        return getattr(self.factory, method)("/api/clinica/mobile/v1/agenda/" + query,
            **({"data": "{}", "content_type": "application/json"} if method == "post" else {}),
            HTTP_AUTHORIZATION="Bearer cln_synthetic", **headers)

    def assert_error(self, response, status, code):
        self.assertEqual(response.status_code, status)
        self.assertEqual(json.loads(response.content)["code"], code)
        self.assertIn("no-store", response["Cache-Control"])
        self.assertFalse(response.cookies)

    def unavailable(self):
        raise AssertionError("Blocked route loaded optional calendar/action dependency")

    @override_settings(CLINICA_NATIVE_API_ENABLED=False)
    def test_default_off_does_not_import_new_ranges_or_action_dependencies(self):
        with patch.object(views, "agenda_reads", SimpleLazyObject(self.unavailable)), \
             patch.object(views, "agenda_actions", SimpleLazyObject(self.unavailable)):
            self.assert_error(views.agenda(self.request(query="?view=year")), 503, "native_api_disabled")
            self.assert_error(views.agenda_action_form(self.request(), 7, "reschedule"), 503, "native_api_disabled")
            self.assert_error(views.agenda_action_save(self.request("post"), 7, "marks"), 503, "native_api_disabled")
        self.auth.assert_not_called()

    @override_settings(CLINICA_NATIVE_WRITES_ENABLED=False)
    def test_action_write_flag_precedes_auth_forms_grants_and_payload(self):
        with patch.object(views, "agenda_actions", SimpleLazyObject(self.unavailable)):
            self.assert_error(views.agenda_action_form(self.request(), 7, "state"), 503, "native_writes_disabled")
            self.assert_error(views.agenda_action_save(self.request("post"), 7, "cancel"), 503, "native_writes_disabled")
        self.auth.assert_not_called()

    def test_calendar_default_route_preserves_original_queries_while_explicit_views_use_range_adapter(self):
        with patch.object(views.queries, "agenda_list", return_value={"data": {"items": []}}) as legacy, \
             patch.object(views.agenda_reads, "listing", return_value={"data": {"items": []}}) as ranged:
            self.assertEqual(views.agenda(self.request(query="?date=2030-01-04")).status_code, 200)
            legacy.assert_called_once()
            ranged.assert_not_called()
            for name in ("day", "week", "month", "agenda", "upcoming", "year"):
                request = self.request(query=f"?date=2030-01-04&view={name}&q=Ficticio&period=future&page=2&page_size=5")
                self.assertEqual(views.agenda(request).status_code, 200)
                self.assertEqual(ranged.call_args.kwargs, {"view": name})
                self.assertEqual(ranged.call_args.args[3:], ("Ficticio", "future", 2, 5))
            self.assertEqual(legacy.call_count, 1)

    def test_unknown_or_duplicate_calendar_views_do_not_reach_range_queries(self):
        for query in ("?view=all", "?view=week&view=month", "?view=../", "?view="):
            with self.subTest(query=query), patch.object(views.agenda_reads, "listing") as read:
                self.assert_error(views.agenda(self.request(query=query)), 400, "invalid_request")
                read.assert_not_called()

    def test_dedicated_action_paths_bind_ids_and_action_from_route_not_body_or_query(self):
        with patch.object(views.agenda_actions, "prepare", return_value={"scope": {}}) as prepare:
            request = self.request(query="?appointment_id=9&action=delete")
            self.assertEqual(views.agenda_action_form(request, 7, "reschedule").status_code, 200)
            prepare.assert_called_once_with(request, 7, "reschedule")
        with patch.object(views.agenda_actions, "submit", return_value={"id": 7, "saved": True}) as save:
            request = self.request("post", "?appointment_id=9&action=delete")
            self.assertEqual(views.agenda_action_save(request, 7, "marks").status_code, 200)
            save.assert_called_once_with(request, {}, 7, "marks")

    def test_action_methods_and_ambient_browser_credentials_are_rejected(self):
        self.assert_error(views.agenda_action_form(self.request("post"), 7, "reschedule"), 405, "method_not_allowed")
        for method in ("get", "delete", "put"):
            self.assert_error(views.agenda_action_save(self.request(method), 7, "marks"), 405, "method_not_allowed")
        for headers in ({"HTTP_ORIGIN": "https://example.invalid"}, {"HTTP_COOKIE": "sessionid=browser"}):
            self.assert_error(views.agenda_action_form(self.request(**headers), 7, "reschedule"), 403, "browser_transport_not_allowed")
        self.auth.assert_not_called()
