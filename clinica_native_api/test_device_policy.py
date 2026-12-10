"""Bounded policy-adapter tests; real installation integration is separate."""

from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.db import OperationalError
from django.http import JsonResponse
from django.test import RequestFactory, SimpleTestCase

from . import device_policy as policy


class NativeDevicePolicyTests(SimpleTestCase):
    def setUp(self):
        self.context = RequestFactory().get("/api/clinica/mobile/v1/patients/", secure=True, REMOTE_ADDR="192.0.2.60")
        self.context.COOKIES = {"untrusted_browser_cookie": "ignored"}
        self.context.session = {}
        self.context.user = SimpleNamespace(pk=7)
        self.company = SimpleNamespace(pk=3)
        self.access = SimpleNamespace(
            browser_cookie_name=lambda: "__Host-erp_device_token",
            get_security_state=Mock(return_value=None),
            policy_enabled=Mock(return_value=True),
            user_company_allowed=Mock(return_value=True),
            enroll_device=Mock(return_value=(object(), "n" * 43)),
            DeviceAccessError=type("SyntheticPolicyError", (Exception,), {}),
        )
        self.gate = SimpleNamespace(mark_company_authenticated=Mock(), enforce_device_access=Mock(return_value=None))
        self.loader = patch.object(policy, "_load_policy", return_value=SimpleNamespace(access=self.access, gate=self.gate))
        self.loader.start()
        self.addCleanup(self.loader.stop)

    def test_exact_existing_gate_receives_only_explicit_native_credential(self):
        self.assertIs(policy.enforce(self.context, self.company, "z" * 43), True)
        self.assertEqual(self.context.COOKIES, {"__Host-erp_device_token": "z" * 43})
        self.gate.enforce_device_access.assert_called_once_with(self.context, self.company)
        policy.enforce(self.context, self.company, None)
        self.assertEqual(self.context.COOKIES, {})
        self.access.enroll_device.assert_not_called()

    def test_gate_denials_return_machine_code_not_html_or_web_continuation(self):
        for code, status in (("authentication_required", 401), ("device_authorization_required", 403), ("password_change_required", 403), ("company_access_denied", 403)):
            with self.subTest(code=code):
                self.gate.enforce_device_access.return_value = JsonResponse({"code": code, "next_url": "https://not-for-native.invalid/private", "error": "PRIVATE-DETAIL"}, status=status)
                with self.assertRaises(policy.DevicePolicyDenied) as caught:
                    policy.enforce(self.context, self.company)
                self.assertEqual(caught.exception.code, code)
                self.assertEqual(caught.exception.status, status)
                self.assertNotIn("PRIVATE", caught.exception.message)
                self.assertNotIn("https://", caught.exception.message)

    def test_password_campaign_blocks_before_code_consumption(self):
        self.access.get_security_state.return_value = SimpleNamespace(cambio_clave_pendiente=True)
        with self.assertRaises(policy.DevicePolicyDenied) as caught:
            policy.enroll_selected(self.context, self.company, "EXPLICIT-CODE", "Mi equipo")
        self.assertEqual(caught.exception.code, "password_change_required")
        self.access.enroll_device.assert_not_called()
        self.access.get_security_state.assert_called_once_with(self.company, self.context.user, create=False)

    def test_explicit_code_uses_original_enrollment_without_reusing_browser_cookie(self):
        result = policy.enroll_selected(self.context, self.company, "EXPLICIT-CODE", "Mi equipo")
        self.assertEqual(result, "n" * 43)
        args, kwargs = self.access.enroll_device.call_args
        self.assertEqual(args, ("EXPLICIT-CODE", self.company, self.context.user))
        self.assertNotIn("browser_credential", kwargs)
        self.assertEqual(kwargs["ip"], "192.0.2.60")
        self.access.policy_enabled.return_value = False
        with self.assertRaises(policy.DevicePolicyDenied):
            policy.enroll_selected(self.context, self.company, "EXPLICIT-CODE", "Mi equipo")
        self.assertEqual(self.access.enroll_device.call_count, 1)

    def test_missing_or_incompatible_schema_database_fails_closed(self):
        self.gate.enforce_device_access.side_effect = OperationalError("SYNTHETIC private database detail")
        with self.assertRaises(policy.DevicePolicyUnavailable) as caught:
            policy.enforce(self.context, self.company)
        self.assertEqual(caught.exception.status, 503)
        self.assertNotIn("private", caught.exception.message)

    def test_missing_module_is_not_treated_as_inactive_policy(self):
        self.loader.stop()
        with patch.object(policy, "import_module", side_effect=ModuleNotFoundError("synthetic missing policy")):
            with self.assertRaises(policy.DevicePolicyUnavailable):
                policy._load_policy()
    def test_unapproved_source_hash_fails_before_model_or_policy_queries(self):
        with patch.object(policy.Path, "read_bytes", return_value=b"unreviewed-policy\r\n"), patch.object(policy.Path, "is_file", return_value=True):
            with self.assertRaises(policy.DevicePolicyUnavailable):
                policy._validate_source(SimpleNamespace(__file__="synthetic.py"), "core.device_access")
        self.assertEqual(set(policy.approved_module_sha256), {"core.device_access", "core.device_gate"})
        self.assertTrue(all(len(digest) == 64 for digest in policy.approved_module_sha256.values()))

    def test_fingerprint_normalizes_only_crlf(self):
        import hashlib
        expected = hashlib.sha256(b"synthetic\n").hexdigest()
        with patch.dict(policy.APPROVED_MODULE_SHA256, {"core.device_access": expected}), patch.object(policy.Path, "read_bytes", return_value=b"synthetic\r\n"), patch.object(policy.Path, "is_file", return_value=True):
            policy._validate_source(SimpleNamespace(__file__="synthetic.py"), "core.device_access")

    def test_reviewed_contract_uses_real_cookie_helper_name_and_signature(self):
        self.loader.stop()
        self.access.TARGET_COMPANIES = frozenset({"hospital_mia", "medical_spa"})
        self.access.authorized_device = lambda empresa, user, credential, touch=True: None
        self.gate.SESSION_VERSIONS_KEY = "device_access_versions"
        models = SimpleNamespace(**{
            name: SimpleNamespace(_meta=SimpleNamespace(get_field=Mock()))
            for name in ("PoliticaAccesoEquipo", "EstadoSeguridadAcceso", "EquipoAutorizado", "CodigoAutorizacionEquipo")
        })
        modules = {"core.device_access": self.access, "core.device_gate": self.gate, "core.models": models}
        with patch.object(policy, "import_module", side_effect=modules.__getitem__), patch.object(policy, "_validate_source"):
            adapter = policy._load_policy()
            self.assertIs(adapter.access, self.access)
            del self.access.browser_cookie_name
            with self.assertRaises(policy.DevicePolicyUnavailable):
                policy._load_policy()
