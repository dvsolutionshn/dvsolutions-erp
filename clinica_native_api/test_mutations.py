"""Synthetic tests of native submission receipts, rollback and scope isolation."""

from types import SimpleNamespace
from unittest.mock import Mock, patch
import socket

from django import forms
from django.contrib.sessions.backends.db import SessionStore
from django.contrib.sessions.models import Session
from django.test import RequestFactory, TestCase, SimpleTestCase
from django.utils import timezone

from core.models import Empresa, Usuario
from clinica.models import Paciente
from . import mutations, write_forms
from .errors import APIError


class SubmissionTests(TestCase):
    def setUp(self):
        self.company = Empresa.objects.create(nombre="Hospital sintético", slug="hospital_mia", tipo_solucion="clinica")
        self.user = Usuario.objects.create_user(username="native-synthetic", password="synthetic-only", empresa=self.company)
        self.request = RequestFactory().post("/api/clinica/mobile/v1/patients/", "{}", content_type="application/json")
        self.session = SessionStore()
        self.session.update({"clinica_audience": "clinica-native-v1", "clinica_user": str(self.user.pk), "clinica_company": self.company.pk})
        self.session.set_expiry(3600)
        self.session.save()
        self.request.clinica_native_session = self.session
        self.request.user = self.user
        self.request.empresa_erp = self.company
        self.reauthenticate = patch.object(mutations.auth, "authenticate_request").start()
        self.addCleanup(patch.stopall)
        self.revision = mutations.fingerprint([self.company.pk, self.user.pk, "create"])

    def payload(self, action="patient_create", record_id=None, fields=None):
        key = mutations.issue(self.request, action, record_id, self.revision)
        return {"fields": fields or {"nombre": "Paciente ficticio no exportable"}, "revision": self.revision, "submission_key": key}

    def execute(self, payload, save=None, revision=None, authorize=None, action="patient_create", record_id=None):
        return mutations.execute(self.request, action, record_id, payload,
            authorize=authorize or (lambda: self.company), revision=revision or (lambda context: self.revision),
            save=save or (lambda context, fields: Paciente.objects.create(empresa=context, nombre=fields["nombre"]).pk))

    def test_same_submission_replays_only_receipt_and_never_saves_twice(self):
        payload = self.payload()
        first = self.execute(payload)
        second = self.execute(payload, save=lambda *_: self.fail("Repeated save"))
        self.assertEqual(first, second)
        self.assertEqual(Paciente.objects.count(), 1)
        self.assertGreaterEqual(self.reauthenticate.call_count, 3)
        stored = Session.objects.get(pk=self.session.session_key).get_decoded()[mutations.SESSION_KEY]
        self.assertNotIn(payload["fields"]["nombre"], str(stored))
        self.assertEqual(set(stored[0]), {"key", "action", "resource_id", "revision", "expires", "payload_hash", "result_id"})

    def test_replay_changed_body_is_conflict(self):
        payload = self.payload()
        self.execute(payload)
        payload["fields"]["nombre"] = "Otro paciente ficticio"
        with self.assertRaises(APIError) as error:
            self.execute(payload)
        self.assertEqual(error.exception.code, "submission_conflict")
        self.assertEqual(Paciente.objects.count(), 1)

    def test_authorization_rechecked_even_for_completed_receipt(self):
        payload = self.payload()
        self.execute(payload)
        def denied():
            raise APIError("permission_denied", "No autorizado", 403)
        with self.assertRaises(APIError) as error:
            self.execute(payload, authorize=denied)
        self.assertEqual(error.exception.status, 403)

    def test_stale_revision_cannot_overwrite(self):
        payload = self.payload()
        with self.assertRaises(APIError) as error:
            self.execute(payload, revision=lambda _: mutations.fingerprint(["new-state"]))
        self.assertEqual(error.exception.code, "revision_conflict")
        self.assertFalse(Paciente.objects.exists())

    def test_failure_rolls_back_both_domain_save_and_receipt(self):
        payload = self.payload()
        def fail_after_save(context, fields):
            Paciente.objects.create(empresa=context, nombre=fields["nombre"])
            raise APIError("validation_error", "Sintético", 422)
        with self.assertRaises(APIError):
            self.execute(payload, save=fail_after_save)
        self.assertFalse(Paciente.objects.exists())
        self.assertNotIn("result_id", Session.objects.get(pk=self.session.session_key).get_decoded()[mutations.SESSION_KEY][0])
        self.assertTrue(self.execute(payload)["saved"])

    def test_grant_is_bound_to_action_record_company_and_session(self):
        payload = self.payload("patient_edit", 91)
        for action, record in [("patient_create", None), ("patient_edit", 92), ("appointment_edit", 91)]:
            with self.subTest(action=action, record=record), self.assertRaises(APIError) as error:
                self.execute(payload, action=action, record_id=record)
            self.assertEqual(error.exception.code, "form_expired")
        self.request.empresa_erp = SimpleNamespace(pk=self.company.pk + 1)
        with self.assertRaises(APIError) as error:
            self.execute(payload, action="patient_edit", record_id=91)
        self.assertEqual(error.exception.status, 401)

    def test_expired_grant_and_bounded_pending_forms(self):
        payload = self.payload()
        with patch.object(mutations.timezone, "now", return_value=timezone.now() + timezone.timedelta(seconds=901)):
            with self.assertRaises(APIError) as error:
                self.execute(payload)
            self.assertEqual(error.exception.code, "form_expired")
        for _ in range(mutations.MAX_GRANTS + 2):
            self.payload()
        stored = Session.objects.get(pk=self.session.session_key).get_decoded()[mutations.SESSION_KEY]
        self.assertEqual(len(stored), mutations.MAX_GRANTS)

    def test_invalid_payload_and_unknown_action_never_save(self):
        for payload in [{}, {"fields": {}, "revision": self.revision, "submission_key": "invalid"}, {"fields": {}, "revision": self.revision, "submission_key": "a" * 32, "company": "foreign"}]:
            with self.subTest(payload=payload), self.assertRaises(APIError):
                self.execute(payload)
        with self.assertRaises(APIError):
            mutations.issue(self.request, "invoice_create", None, self.revision)
        self.assertFalse(Paciente.objects.exists())

    def test_note_receipt_is_bound_to_patient_namespace_and_type_before_replay(self):
        scope = {"patient_id": 71, "namespace": "specialty", "note_type": "enfermeria"}
        key = mutations.issue(self.request, "history_note_create", 71, self.revision, scope=scope)
        payload = {"fields": {"observaciones": "Nota sintética"}, "revision": self.revision, "submission_key": key}
        saves = []
        def execute(note_scope, patient_id=71):
            return mutations.execute(self.request, "history_note_create", patient_id, payload,
                scope=note_scope, authorize=lambda: None, revision=lambda _: self.revision,
                save=lambda _context, _fields: (saves.append(True) or 19))
        self.assertEqual(execute(scope), {"id": 19, "saved": True})
        self.assertEqual(execute(scope), {"id": 19, "saved": True})
        for other, patient_id in [({**scope, "note_type": "terapias"}, 71), ({**scope, "patient_id": 72}, 72)]:
            with self.subTest(scope=other), self.assertRaises(APIError) as error:
                execute(other, patient_id)
            self.assertEqual(error.exception.code, "form_expired")
        self.assertEqual(len(saves), 1)
        grant = Session.objects.get(pk=self.session.session_key).get_decoded()[mutations.SESSION_KEY][0]
        self.assertEqual(grant["scope"], scope)
        self.assertNotIn(payload["fields"]["observaciones"], str(grant))

    def test_note_grants_reject_missing_scope_extra_private_metadata_or_mismatched_patient(self):
        scope = {"patient_id": 71, "namespace": "specialty", "note_type": "enfermeria"}
        for invalid in [None, {**scope, "namespace": "event"}, {**scope, "patient_id": True},
                        {**scope, "patient_id": 72}, {**scope, "note_type": "../private"},
                        {**scope, "patient_name": "Must not be stored"}]:
            with self.subTest(scope=invalid), self.assertRaises(APIError):
                mutations.issue(self.request, "history_note_create", 71, self.revision, scope=invalid)

    def test_recipe_and_document_receipts_bind_all_scope_fields_before_replay(self):
        cases = [("recipe_create", {"patient_id": 71, "namespace": "recipe"}, [{"patient_id": 72, "namespace": "recipe"}]),
                 ("document_create", {"patient_id": 71, "kind": "documento", "category": "laboratorio"}, [
                     {"patient_id": 72, "kind": "documento", "category": "laboratorio"},
                     {"patient_id": 71, "kind": "documento", "category": "incapacidad"},
                     {"patient_id": 71, "kind": "examen", "category": ""}])]
        for action, scope, other_scopes in cases:
            with self.subTest(action=action):
                key = mutations.issue(self.request, action, 71, self.revision, scope=scope)
                payload = {"fields": {"titulo": "Documento sintético"}, "revision": self.revision, "submission_key": key}
                kwargs = dict(authorize=lambda: None, revision=lambda _: self.revision, save=lambda *_: 29)
                self.assertTrue(mutations.execute(self.request, action, 71, payload, scope=scope, **kwargs)["saved"])
                for other in other_scopes:
                    with self.assertRaises(APIError) as error:
                        mutations.execute(self.request, action, other["patient_id"], payload, scope=other, **kwargs)
                    self.assertEqual(error.exception.code, "form_expired")
        stored = str(Session.objects.get(pk=self.session.session_key).get_decoded()[mutations.SESSION_KEY])
        self.assertNotIn("Documento sintético", stored)

    def test_document_grants_reject_private_metadata_unknown_context_or_traversal(self):
        scope = {"patient_id": 71, "kind": "examen", "category": ""}
        invalid = [None, {**scope, "kind": ["examen"]}, {**scope, "category": "unexpected"},
                   {**scope, "patient_id": True}, {**scope, "patient_id": 72},
                   {**scope, "kind": "documento", "category": "../private"}, {**scope, "file_path": "never-stored"}]
        for context in invalid:
            with self.subTest(scope=context), self.assertRaises(APIError):
                mutations.issue(self.request, "document_create", 71, self.revision, scope=context)


class NativeFormTests(SimpleTestCase):
    class ExampleForm(forms.Form):
        name = forms.CharField(label="Nombre", max_length=80, initial="Previo")
        enabled = forms.BooleanField(required=False, initial=True)
        choice = forms.ChoiceField(choices=[("one", "Uno"), ("two", "Dos")], initial="one")
        multiple = forms.MultipleChoiceField(choices=[("a", "A"), ("b", "B")], required=False, initial=["a"])
        birth = forms.DateField(required=False)
        secret = forms.CharField(widget=forms.HiddenInput, initial="derived")
        readonly = forms.CharField(disabled=True, initial="protected")
        attachment = forms.FileField(required=False)

    def test_schema_uses_native_types_and_does_not_expose_files_hidden_or_html(self):
        form = self.ExampleForm()
        schema = write_forms.form_schema(form, [("Datos", list(form.fields))], resource_id=None, revision="a" * 64, submission_key="b" * 32)
        fields = {item["name"]: item for item in schema["sections"][0]["fields"]}
        self.assertNotIn("secret", fields)
        self.assertNotIn("attachment", fields)
        self.assertEqual(fields["enabled"]["value"], True)
        self.assertEqual(fields["multiple"]["type"], "multichoice")
        self.assertEqual(fields["choice"]["choices"][0], {"value": "one", "label": "Uno"})
        self.assertTrue(fields["readonly"]["read_only"])

    def test_json_false_empty_multiselect_and_omitted_fields_are_distinct(self):
        form = self.ExampleForm()
        data = write_forms.read_values(form, {"enabled": False, "multiple": []})
        bound = self.ExampleForm(data)
        self.assertTrue(bound.is_valid(), bound.errors)
        self.assertFalse(bound.cleaned_data["enabled"])
        self.assertEqual(bound.cleaned_data["multiple"], [])
        self.assertEqual(bound.cleaned_data["name"], "Previo")
        self.assertEqual(bound.cleaned_data["readonly"], "protected")

    def test_mass_assignment_hidden_readonly_files_and_wrong_scalar_types_rejected(self):
        for values in [{"empresa": "foreign"}, {"secret": "evil"}, {"readonly": "evil"}, {"attachment": "path"}, {"enabled": "false"}, {"multiple": "a"}, {"name": {"value": "nested"}}]:
            with self.subTest(values=values), self.assertRaises(APIError):
                write_forms.read_values(self.ExampleForm(), values)

    def test_validation_errors_are_plain_bounded_field_errors(self):
        form = self.ExampleForm({"name": "", "choice": "bad"})
        self.assertFalse(form.is_valid())
        with self.assertRaises(write_forms.FormErrors) as error:
            write_forms.validation_error(form)
        self.assertEqual(error.exception.status, 422)
        self.assertIn("name", error.exception.field_errors)
        self.assertNotIn("<ul", str(error.exception.field_errors))

    def test_legacy_long_text_is_readonly_and_omission_preserves_it_exactly(self):
        class LegacyForm(forms.Form):
            note = forms.CharField(widget=forms.Textarea, initial="x" * 16001)
            name = forms.CharField(initial="Original")
        form = LegacyForm()
        schema = write_forms.form_schema(form, [("Datos", list(form.fields))], resource_id=1, revision="a" * 64, submission_key="b" * 32)
        note = schema["sections"][0]["fields"][0]
        self.assertTrue(note["read_only"])
        self.assertEqual(note["value"], "x" * 16001)
        data = write_forms.read_values(form, {"name": "Otro"})
        self.assertEqual(data["note"], "x" * 16001)
        with self.assertRaises(APIError):
            write_forms.read_values(form, {"note": "Replacement"})

    def test_runner_network_guards_survive_legacy_patch_stopall(self):
        connect, create = socket.socket.connect, socket.create_connection
        # Assert before invoking anything: even a regressed guard never causes
        # this test itself to attempt a real network connection.
        self.assertIsInstance(connect, Mock)
        self.assertIsInstance(create, Mock)
        self.assertIsInstance(connect.side_effect, AssertionError)
        self.assertIsInstance(create.side_effect, AssertionError)
        patch.stopall()
        self.assertIs(socket.socket.connect, connect)
        self.assertIs(socket.create_connection, create)
        with self.assertRaises(AssertionError):
            socket.create_connection(("198.51.100.1", 443))
