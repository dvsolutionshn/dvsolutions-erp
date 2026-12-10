"""Adapter to the installation's approved device policy, never a replacement.

An absent, changed or incomplete policy is an unavailable dependency, not an
inactive policy. No grant, exemption or security version is created by reads.
"""

from hashlib import sha256
from importlib import import_module
from inspect import signature
from pathlib import Path
from types import SimpleNamespace
import json

from django.db import DatabaseError
from django.core.exceptions import FieldDoesNotExist


APPROVED_MODULE_SHA256 = {
    "core.device_access": "494d4915e85c7ebb85fe9c48bd82472954780fe1f1c327cea9f6802abcbab88d",
    "core.device_gate": "6706434478a19bed19fd82e599130f7b2ee188f0dfcb59cd3e7e5e7fe6d045b5",
}
# Public metadata for installation verification; these are source hashes only.
approved_module_sha256 = APPROVED_MODULE_SHA256


class DevicePolicyUnavailable(Exception):
    code = "device_policy_unavailable"
    status = 503
    message = "La seguridad de acceso no está disponible. Contactá al administrador."


class DevicePolicyDenied(Exception):
    def __init__(self, code, message, status=403):
        self.code, self.message, self.status = code, message, status
        super().__init__(message)


def _validate_source(module, module_name):
    path = Path(module.__file__)
    if path.suffix != ".py" or not path.is_file():
        raise DevicePolicyUnavailable()
    normalized = path.read_bytes().replace(b"\r\n", b"\n")
    if sha256(normalized).hexdigest() != APPROVED_MODULE_SHA256[module_name]:
        raise DevicePolicyUnavailable()


def _load_policy():
    """Fail closed even on an installation where the policy is not published."""
    try:
        access = import_module("core.device_access")
        gate = import_module("core.device_gate")
        for name, module in (("core.device_access", access), ("core.device_gate", gate)):
            _validate_source(module, name)
        if access.TARGET_COMPANIES != frozenset({"hospital_mia", "medical_spa"}):
            raise DevicePolicyUnavailable()
        required = (
            (access.policy_enabled, (None,), {}),
            (access.browser_cookie_name, (), {}),
            (access.user_company_allowed, (None, None), {}),
            (access.get_security_state, (None, None), {"create": False}),
            (access.authorized_device, (None, None, None), {"touch": False}),
            (access.enroll_device, (None, None, None), {"device_name": "", "ip": None, "user_agent": ""}),
            (gate.mark_company_authenticated, (None, None), {}),
            (gate.enforce_device_access, (None, None), {"allow_enrollment": False, "allow_password_change": False}),
        )
        for function, args, kwargs in required:
            signature(function).bind(*args, **kwargs)
        if not isinstance(gate.SESSION_VERSIONS_KEY, str):
            raise DevicePolicyUnavailable()
        models = import_module("core.models")
        schema = {
            "PoliticaAccesoEquipo": ("empresa", "activa", "minutos_codigo", "dias_autorizacion"),
            "EstadoSeguridadAcceso": ("empresa", "usuario", "requiere_equipo", "exento_vinculacion", "version", "cambio_clave_pendiente"),
            "EquipoAutorizado": ("empresa", "usuario", "credencial_hash", "version_seguridad", "revocado", "fecha_expiracion"),
            "CodigoAutorizacionEquipo": ("empresa", "usuario", "codigo_hash", "version_seguridad", "revocado", "fecha_uso", "fecha_expiracion"),
        }
        for name, fields in schema.items():
            model = getattr(models, name)
            for field in fields:
                model._meta.get_field(field)
        return SimpleNamespace(access=access, gate=gate)
    except DevicePolicyUnavailable:
        raise
    except (ImportError, AttributeError, TypeError, ValueError, OSError, LookupError, FieldDoesNotExist) as exc:
        raise DevicePolicyUnavailable() from exc


def _call(function, *args, **kwargs):
    try:
        return function(*args, **kwargs)
    except DatabaseError as exc:
        raise DevicePolicyUnavailable() from exc


def _request_with_credential(context, credential):
    # Context is already an isolated request. Incoming browser cookies never
    # enter it. Its only cookie is this explicitly supplied native credential.
    policy = _load_policy()
    name = policy.access.browser_cookie_name()
    context.COOKIES = {name: credential} if credential else {}
    context.META["HTTP_ACCEPT"] = "application/json"
    return policy


def _translate_denial(response):
    if response is None:
        return True
    try:
        body = json.loads(response.content)
        code = body.get("code", "device_authorization_required")
    except (ValueError, TypeError, AttributeError):
        raise DevicePolicyUnavailable()
    messages = {
        "authentication_required": "Volvé a iniciar sesión para continuar.",
        "device_authorization_required": "Este dispositivo necesita autorización para esta empresa.",
        "password_change_required": "Completá el cambio de contraseña en el acceso seguro del sistema.",
        "company_access_denied": "Tu usuario no tiene acceso a esta empresa.",
    }
    # Never expose HTML redirects, web continuation URLs or private exception text.
    status = 401 if response.status_code == 401 else 403
    raise DevicePolicyDenied(code, messages.get(code, "No tenés autorización para consultar esta empresa."), status)


def mark_authenticated(context, empresa):
    policy = _load_policy()
    _call(policy.gate.mark_company_authenticated, context, empresa)


def policy_active(empresa):
    policy = _load_policy()
    return bool(_call(policy.access.policy_enabled, empresa))


def source_membership(user, empresa):
    policy = _load_policy()
    return bool(_call(policy.access.user_company_allowed, user, empresa))


def enforce(context, empresa, credential=None):
    policy = _request_with_credential(context, credential)
    return _translate_denial(_call(policy.gate.enforce_device_access, context, empresa))


def enroll_selected(context, empresa, code, name):
    """Only an explicit, pre-issued code can create a native device approval."""
    policy = _load_policy()
    state = _call(policy.access.get_security_state, empresa, context.user, create=False)
    # Avoid consuming a code whose new secret could not be returned because the
    # password campaign still blocks the final gate. No password changes here.
    if state and state.cambio_clave_pendiente:
        raise DevicePolicyDenied("password_change_required", "Completá el cambio de contraseña en el acceso seguro del sistema.")
    if not _call(policy.access.policy_enabled, empresa):
        raise DevicePolicyDenied("device_enrollment_unavailable", "La autorización de equipos no está habilitada en esta empresa.")
    try:
        _, credential = _call(
            policy.access.enroll_device, code, empresa, context.user,
            device_name=name, ip=context.META.get("REMOTE_ADDR"),
            user_agent=context.META.get("HTTP_USER_AGENT", "")[:500],
        )
    except policy.access.DeviceAccessError as exc:
        raise DevicePolicyDenied(exc.code, exc.message) from exc
    return credential
