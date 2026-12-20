"""Synthetic transaction/closed-contract tests; no provider or network access."""
import json
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django import forms
from django.contrib.sessions.backends.db import SessionStore
from django.contrib.sessions.models import Session
from django.core.exceptions import PermissionDenied
from django.db import DatabaseError, connection, transaction
from django.test import RequestFactory, SimpleTestCase, TransactionTestCase, override_settings

from core.models import Empresa, Usuario
from . import auth, clinical_delivery as api, delivery_contract as contract, mutations
from .errors import APIError


def scope(kind="recipe", channel="whatsapp", record=7):
    return {"kind": kind, "channel": channel, "patient_id": 3,
            "record_id": None if kind == "manuals" else record,
            "manual_ids": [11, 12] if kind == "manuals" else []}


class ClinicalDeliveryContractTests(SimpleTestCase):
    def test_closed_scope_combinations_and_sorted_bounded_manuals(self):
        for kind, channels in contract.CHANNELS.items():
            for channel in channels:
                self.assertEqual(contract.validate(scope(kind, channel)), scope(kind, channel))
        bad = [{**scope(), "kind": []}, {**scope(), "channel": []},
               {**scope(), "patient_id": True}, {**scope(), "patient_id": 2**63},
               {**scope(), "record_id": None}, {**scope(), "manual_ids": [1]},
               {**scope(), "company": "other"}, {**scope("manuals"), "manual_ids": []},
               {**scope("manuals"), "manual_ids": [12, 11]},
               {**scope("manuals"), "manual_ids": [11, 11]},
               {**scope("manuals"), "manual_ids": list(range(1, 82))},
               {**scope("manuals"), "record_id": 1}, scope("preconsultation", "correo")]
        for value in bad:
            with self.subTest(value=value), self.assertRaises(APIError):
                contract.validate(value)

    def test_receipts_derive_counts_and_never_claim_prepared_is_sent(self):
        for statuses, status in ((["sent", "sent"], "sent"), (["sent", "unknown"], "partial"),
                                 (["unknown", "not_attempted"], "unknown"), (["prepared", "prepared"], "prepared")):
            current = scope("manuals", "whatsapp_manual" if status == "prepared" else "whatsapp")
            raw = {"status": status, "accepted_count": statuses.count("sent"),
                   "items": [{"key": f"manual:{11 + index}", "status": value} for index, value in enumerate(statuses)]}
            if status == "prepared":
                raw["prepared_text"] = "Synthetic signed message, RAM only"
            receipt = contract.result(current, raw, ["manual:11", "manual:12"])
            self.assertEqual(receipt["sent"], status == "sent")
            self.assertFalse(receipt["retry_allowed"])
            self.assertNotIn("prepared_text", contract.result(current, raw, prepared_text=False))

    def test_malformed_or_foreign_results_fail_closed(self):
        valid = {"status": "sent", "accepted_count": 1, "items": [{"key": "recipe:7", "status": "sent"}]}
        bad = [{**valid, "accepted_count": True}, {**valid, "accepted_count": 0},
               {**valid, "status": "unknown"}, {**valid, "recipient": "PRIVATE"},
               {**valid, "items": []}, {**valid, "prepared_text": "PRIVATE"},
               {**valid, "items": [{"key": "https://example.invalid/private", "status": "sent"}]},
               {**valid, "items": [{"key": "recipe:7", "status": "delivered"}]}]
        for value in bad:
            with self.subTest(value=value), self.assertRaises(APIError):
                contract.result(scope(), value, ["recipe:7"])
        with self.assertRaises(APIError):
            contract.result(scope(), valid, ["recipe:8"])
        with self.assertRaises(APIError):
            contract.item_keys([{"key": "manual:11", "label": "x"}] * 2)
        self.assertEqual(len(contract.item_keys([{"key": f"manual:{index}", "label": "x"} for index in range(1, 82)])), 81)


@override_settings(CLINICA_NATIVE_WRITES_ENABLED=True)
class ClinicalDeliveryClaimsTests(TransactionTestCase):
    def setUp(self):
        self.company = Empresa.objects.create(nombre="Synthetic clinic", slug="hospital_mia", tipo_solucion="clinica")
        self.user = Usuario.objects.create_user(username="delivery-synthetic", password="synthetic-only", empresa=self.company)
        self.version = mutations.fingerprint("synthetic-version")
        self.allowed = True
        self.module = SimpleNamespace(context=Mock(side_effect=self.context), revision=lambda *_: self.version,
            form=self.form, describe=self.describe, validate_fields=self.validate, perform=Mock(side_effect=self.perform))
        adapter = patch.object(api, "adapter", return_value=self.module)
        adapter.start()
        self.addCleanup(adapter.stop)
        fresh = patch.object(auth, "authenticate_request", side_effect=self.refresh)
        self.authentication = fresh.start()
        self.addCleanup(fresh.stop)
        self.request = self.new_request()

    def refresh(self, request):
        if not self.allowed:
            raise PermissionDenied("Synthetic authorization revoked")
        request.clinica_native_session = SessionStore(request.clinica_native_session.session_key)
        return request

    def new_request(self):
        request = RequestFactory().post("/api/clinica/mobile/v1/delivery/recipe/whatsapp/", secure=True)
        request.user, request.empresa_erp = self.user, self.company
        native = SessionStore()
        native.update({"clinica_audience": auth.AUDIENCE, "clinica_user": str(self.user.pk), "clinica_company": self.company.pk})
        native.save()
        request.clinica_native_session = native
        return request

    def context(self, request, current, **kwargs):
        if not self.allowed:
            raise PermissionDenied("Synthetic denied")
        return SimpleNamespace(scope=current)

    def form(self, context):
        fields = {"confirm": forms.BooleanField(required=True)}
        if context.scope["kind"] == "expense":
            fields["email"] = forms.EmailField(required=False, initial="private@example.invalid")
        return type("SyntheticDeliveryForm", (forms.Form,), fields)()

    def describe(self, context, prepared=None):
        current = context.scope
        keys = ([f"manual:{pk}" for pk in current["manual_ids"]] if current["kind"] == "manuals" else
                [f"{current['kind']}:{current['record_id']}"])
        return {"title": "Synthetic delivery", "patient": {"id": 3, "name": "PRIVATE-SYNTHETIC-NAME"},
                "recipient": {"display": (prepared or {}).get("recipient", "private@example.invalid"), "masked": False},
                "documents": [{"key": key, "label": "Synthetic document"} for key in keys]}

    def validate(self, context, fields):
        allowed = {"confirm"} | ({"email"} if context.scope["kind"] == "expense" else
                                  {"enlace_publico"} if context.scope["kind"] == "preconsultation" else set())
        if not isinstance(fields, dict) or set(fields) - allowed:
            raise APIError("invalid_request", "Synthetic closed fields")
        return {"recipient": fields.get("email", "private@example.invalid").strip().lower(),
                **({"enlace_publico": fields.get("enlace_publico", "")} if context.scope["kind"] == "preconsultation" else {})}

    def perform(self, context, prepared):
        self.assertFalse(connection.in_atomic_block)
        self.assertEqual(self.claims()[-1]["status"], "unknown")
        items = [{"key": row["key"], "status": "sent"} for row in self.describe(context)["documents"]]
        return {"status": "sent", "accepted_count": len(items), "items": items}

    def claims(self, request=None):
        current = request or self.request
        return Session.objects.get(pk=current.clinica_native_session.session_key).get_decoded().get(api.SESSION_KEY, [])

    def persist(self, claims):
        native = SessionStore(self.request.clinica_native_session.session_key)
        native[api.SESSION_KEY] = claims
        native.save()

    def payload(self, current=None, fields=None, preview=False):
        current = current or scope()
        descriptor = api.prepare(self.request, current, fields=fields if preview else None)
        return {"revision": descriptor["revision"], "submission_key": descriptor["submission_key"],
                "fields": {"confirm": True, **(fields or {})}}

    def test_four_companies_commit_unknown_before_transport_and_replay_without_resend(self):
        for slug in ("hospital_mia", "medical_spa", "luque_aestetic", "serviciosmedicos"):
            self.company.slug = slug
            self.company.save(update_fields=["slug"])
            self.request = self.new_request()
            self.module.perform.reset_mock()
            payload = self.payload()
            first = api.submit(self.request, scope(), payload)
            self.assertEqual(first["status"], "sent")
            self.assertEqual(api.submit(self.request, scope(), payload), first)
            self.assertEqual(api.status(self.request, scope()), first)
            self.module.perform.assert_called_once()
            self.assertNotIn("private", json.dumps(self.claims()).lower())
            with self.assertRaises(APIError) as caught:
                api.prepare(self.request, scope())
            self.assertEqual(caught.exception.code, "delivery_sent")

    def test_transport_error_and_partial_never_rearm_or_expose_details(self):
        for outcome in (RuntimeError("PRIVATE-RECIPIENT-TOKEN-ERROR"),
                {"status": "partial", "accepted_count": 1,
                 "items": [{"key": "manual:11", "status": "sent"}, {"key": "manual:12", "status": "unknown"}]}):
            self.request = self.new_request()
            self.module.perform.reset_mock()
            self.module.perform.side_effect = outcome if isinstance(outcome, Exception) else None
            self.module.perform.return_value = outcome
            payload = self.payload(scope("manuals"))
            result = api.submit(self.request, scope("manuals"), payload)
            self.assertEqual(result["status"], "unknown" if isinstance(outcome, Exception) else "partial")
            self.assertEqual(api.submit(self.request, scope("manuals"), payload), result)
            self.assertNotIn("PRIVATE", json.dumps(result) + json.dumps(self.claims()))
            with self.assertRaises(APIError):
                api.prepare(self.request, scope("manuals"))
            self.module.perform.assert_called_once()

    def test_prepared_signed_text_only_in_first_response_not_storage_replay_or_status(self):
        current = scope("manuals", "whatsapp_manual")
        self.module.perform.side_effect = None
        self.module.perform.return_value = {"status": "prepared", "accepted_count": 0,
            "items": [{"key": "manual:11", "status": "prepared"}, {"key": "manual:12", "status": "prepared"}],
            "prepared_text": "PRIVATE-SIGNED-URL-ONLY-IN-RAM"}
        payload = self.payload(current)
        first = api.submit(self.request, current, payload)
        self.assertEqual(first["prepared_text"], "PRIVATE-SIGNED-URL-ONLY-IN-RAM")
        self.assertFalse(first["sent"])
        self.assertNotIn("PRIVATE", json.dumps(self.claims()))
        for result in (api.submit(self.request, current, payload), api.status(self.request, current)):
            self.assertNotIn("prepared_text", result)
        self.module.perform.assert_called_once()

    def test_expense_requires_explicit_preview_and_binds_normalized_override(self):
        current = scope("expense", "correo")
        descriptor = api.prepare(self.request, current)
        self.assertTrue(descriptor["requires_preview"])
        body = {"fields": {"confirm": True, "email": "override@example.invalid"},
                "revision": descriptor["revision"], "submission_key": descriptor["submission_key"]}
        with self.assertRaises(APIError) as caught:
            api.submit(self.request, current, body)
        self.assertEqual(caught.exception.code, "delivery_preview_required")
        raw = " OVERRIDE@example.invalid "
        descriptor = api.prepare(self.request, current, fields={"email": raw})
        self.assertFalse(descriptor["requires_preview"])
        self.assertEqual(descriptor["recipient_fields"][0]["value"], raw)
        body.update(revision=descriptor["revision"], submission_key=descriptor["submission_key"])
        self.assertTrue(api.submit(self.request, current, body)["sent"])
        self.assertNotIn("example.invalid", json.dumps(self.claims()))

    def test_expense_changed_destination_invalidates_preview_without_transport(self):
        current = scope("expense", "correo")
        body = self.payload(current, {"email": "one@example.invalid"}, preview=True)
        body["fields"]["email"] = "two@example.invalid"
        with self.assertRaises(APIError) as caught:
            api.submit(self.request, current, body)
        self.assertEqual(caught.exception.code, "revision_conflict")
        self.module.perform.assert_not_called()
        self.assertEqual(self.claims()[0]["status"], "ready")

    def test_preconsultation_link_never_stored_in_claim_and_changed_replay_conflicts(self):
        current = scope("preconsultation")
        body = self.payload(current, {"enlace_publico": "https://example.invalid/PRIVATE-INVITATION-TOKEN"})
        first = api.submit(self.request, current, body)
        self.assertTrue(first["sent"])
        self.assertNotIn("PRIVATE", json.dumps(self.claims()))
        body["fields"]["enlace_publico"] += "changed"
        with self.assertRaises(APIError) as caught:
            api.submit(self.request, current, body)
        self.assertEqual(caught.exception.code, "submission_conflict")
        self.module.perform.assert_called_once()

    def test_claim_commit_failure_cannot_reach_provider_and_final_failure_stays_unknown(self):
        body = self.payload()
        with patch.object(api, "_store", side_effect=DatabaseError("Synthetic claim failure")), self.assertRaises(DatabaseError):
            api.submit(self.request, scope(), body)
        self.module.perform.assert_not_called()
        self.assertEqual(self.claims()[0]["status"], "ready")
        original = api._store
        def fail_final(row, data, native, claims):
            if claims[-1]["status"] == "sent":
                raise DatabaseError("Synthetic receipt failure")
            return original(row, data, native, claims)
        with patch.object(api, "_store", side_effect=fail_final):
            first = api.submit(self.request, scope(), body)
        self.assertEqual(first["status"], "unknown")
        self.assertEqual(api.submit(self.request, scope(), body), first)
        self.module.perform.assert_called_once()

    def test_revocation_before_claim_and_after_commit_never_transports(self):
        body = self.payload()
        self.allowed = False
        with self.assertRaises(PermissionDenied):
            api.submit(self.request, scope(), body)
        self.assertEqual(self.claims()[0]["status"], "ready")
        self.allowed = True
        original = api._store
        def revoke_after_commit(row, data, native, claims):
            original(row, data, native, claims)
            self.allowed = False
        with patch.object(api, "_store", side_effect=revoke_after_commit):
            first = api.submit(self.request, scope(), body)
        self.assertEqual(first["status"], "unknown")
        self.assertEqual(self.claims()[0]["status"], "unknown")
        self.module.perform.assert_not_called()
        with self.assertRaises(PermissionDenied):
            api.status(self.request, scope())

    def test_revisions_expiry_foreign_session_and_confirmation_fail_before_transport(self):
        body = self.payload()
        self.version = mutations.fingerprint("changed")
        with self.assertRaises(APIError):
            api.submit(self.request, scope(), body)
        self.version = body["revision"]
        for value in (False, "true", 1, None):
            with self.assertRaises(APIError):
                api.submit(self.request, scope(), {**body, "fields": {"confirm": value}})
        with self.assertRaises(APIError):
            api.submit(self.new_request(), scope(), body)
        claims = self.claims()
        claims[0]["expires"] = 0
        self.persist(claims)
        with self.assertRaises(APIError) as caught:
            api.submit(self.request, scope(), body)
        self.assertEqual(caught.exception.code, "form_expired")
        self.module.perform.assert_not_called()

    def test_terminal_capacity_never_evicts_or_expires_receipts(self):
        self.payload()
        seed = self.claims()[0]
        terminals = [{**deepcopy(seed), "key": f"{index + 1:032x}",
            "scope": scope(record=index + 20), "expires": 0, "status": "unknown",
            "payload_hash": mutations.fingerprint(index),
            "result": {"status": "unknown", "accepted_count": 0,
                       "items": [{"key": f"recipe:{index + 20}", "status": "unknown"}]}}
            for index in range(api.MAX_CLAIMS)]
        self.persist(terminals)
        with self.assertRaises(APIError) as caught:
            api.prepare(self.request, scope())
        self.assertEqual(caught.exception.code, "delivery_capacity")
        self.assertEqual(self.claims(), terminals)
        self.assertEqual(mutations.MAX_GRANTS, 16)
        self.module.perform.assert_not_called()

    def test_malformed_metadata_and_nested_transaction_fail_closed(self):
        body = self.payload()
        valid = self.claims()
        for changed in ({"extra": "PRIVATE"}, {"status": []}, {"scope": {"kind": "recipe"}},
                        {"field_hash": False}, {"key": "wrong"}):
            self.persist([{**deepcopy(valid[0]), **changed}])
            with self.assertRaises(APIError):
                api.submit(self.request, scope(), body)
        self.persist(valid)
        with transaction.atomic(), self.assertRaises(RuntimeError):
            api.submit(self.request, scope(), body)
        self.module.perform.assert_not_called()

    def test_status_is_read_only_without_grant_or_transport(self):
        with self.assertRaises(APIError) as caught:
            api.status(self.request, scope())
        self.assertEqual(caught.exception.code, "not_found")
        self.assertEqual(self.claims(), [])
        self.module.perform.assert_not_called()
