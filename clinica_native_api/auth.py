"""Company-bound, revocable native sessions, separate from browser sessions."""

from copy import copy
from datetime import timedelta
import re

from django.conf import settings
from django.contrib.auth import authenticate, load_backend
from django.contrib.auth.models import AnonymousUser
from django.contrib.sessions.backends.db import SessionStore
from django.db import DatabaseError
from django.db.models import Q
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac
from django.views.decorators.debug import sensitive_variables

from core.access import interfaz_clinica_activa
from core.models import Empresa
from . import device_policy
from .errors import APIError


COMPANY_SLUGS = frozenset({"hospital_mia", "medical_spa", "luque_aestetic", "serviciosmedicos"})
ALLOWED_COMPANIES = COMPANY_SLUGS
AUDIENCE = "clinica-native-v1"
SESSION_HOURS = 8
TOKEN_RE = re.compile(r"cln_([a-z0-9]{32})\Z")


def validate_transport(request):
    """Not a cookie endpoint, even if called with an otherwise valid bearer."""
    if request.COOKIES or request.META.get("HTTP_COOKIE"):
        raise APIError("native_client_required", "Usá la aplicación instalada para este acceso.", 403)
    browser_headers = ("HTTP_ORIGIN", "HTTP_REFERER", "HTTP_SEC_FETCH_SITE", "HTTP_SEC_FETCH_MODE", "HTTP_SEC_FETCH_DEST", "HTTP_SEC_FETCH_USER")
    if any(key in request.META for key in browser_headers):
        raise APIError("native_client_required", "Usá la aplicación instalada para este acceso.", 403)
    if not request.is_secure() and not (settings.DEBUG and getattr(settings, "CLINICA_NATIVE_ALLOW_INSECURE_TEST_TRANSPORT", False)):
        raise APIError("https_required", "Este acceso requiere una conexión segura.", 403)
    if settings.SESSION_ENGINE not in {"django.contrib.sessions.backends.db", "django.contrib.sessions.backends.cached_db"}:
        raise APIError("native_session_unavailable", "El acceso seguro no está disponible.", 503)


def _context(request, session, user=None):
    context = copy(request)
    context.META = dict(request.META)
    # The existing login throttle trusts X-Forwarded-For. The native adapter
    # deliberately supplies only the socket address and its own throttle scope.
    context.META.pop("HTTP_X_FORWARDED_FOR", None)
    context.COOKIES = {}
    context.session = session
    context.user = user or AnonymousUser()
    return context


def _company(slug):
    if not isinstance(slug, str) or slug not in COMPANY_SLUGS:
        raise APIError("company_access_denied", "Tu usuario no tiene acceso a esta empresa.", 403)
    company = Empresa.objects.filter(slug=slug, activa=True).first()
    if company is None or not interfaz_clinica_activa(company):
        raise APIError("company_access_denied", "Tu usuario no tiene acceso a esta empresa.", 403)
    return company


def _check_user_company(user, company):
    if not user.is_authenticated or not user.is_active or user.retirado_control:
        raise APIError("authentication_required", "Volvé a iniciar sesión para continuar.", 401)
    # Keep the ERP's existing superuser exception; device policy may be stricter.
    if not user.puede_acceder_empresa(company):
        raise APIError("company_access_denied", "Tu usuario no tiene acceso a esta empresa.", 403)
    if not user.is_superuser and not company.licencia_operativa:
        raise APIError("company_license_required", "La empresa no tiene una licencia operativa.", 403)


def _policy_call(function, *args, **kwargs):
    try:
        return function(*args, **kwargs)
    except (device_policy.DevicePolicyUnavailable, device_policy.DevicePolicyDenied) as exc:
        raise APIError(exc.code, exc.message, exc.status) from exc
    except DatabaseError as exc:
        raise APIError("native_session_unavailable", "El acceso seguro no está disponible.", 503) from exc


def _company_data(company):
    return {"slug": company.slug, "name": company.nombre, "initial": company.nombre[:1].upper()}


def _companies(user):
    companies = Empresa.objects.filter(slug__in=COMPANY_SLUGS, activa=True, tipo_solucion="clinica")
    if not user.is_superuser:
        companies = companies.filter(Q(pk=user.empresa_id) | Q(usuarios_con_acceso=user)).distinct()
    return [_company_data(company) for company in companies.order_by("nombre")]


def _source_company(company):
    from crm.views import _empresa_origen_agenda_mobile
    return _empresa_origen_agenda_mobile(company)


def _login_scope(company, username):
    # Unix-socket/proxy deployments can legitimately have an empty REMOTE_ADDR.
    # One user's typo must not lock every native user in the same company. Do
    # not put raw identifiers into cache keys or trust client forwarded headers.
    identifier_tag = salted_hmac(
        "clinica.native.login", username.strip().lower(), algorithm="sha256",
    ).hexdigest()[:24]
    return f"native/empresa:{company.slug}:{identifier_tag}"


@sensitive_variables()
def login_session(request, payload):
    validate_transport(request)
    if not isinstance(payload, dict):
        raise APIError("invalid_request", "Revisá los datos de acceso.")
    company = _company(payload.get("company_slug"))
    username, password = payload.get("username"), payload.get("password")
    if not isinstance(username, str) or not isinstance(password, str) or not username.strip() or len(username) > 254 or len(password) > 4096:
        raise APIError("invalid_credentials", "Usuario o contraseña incorrectos.", 401)
    context = _context(request, {})
    scope = _login_scope(company, username)
    from core.views import _clear_login_failures, _login_block_seconds, _register_login_failure
    if _login_block_seconds(scope, context) > 0:
        raise APIError("login_throttled", "Esperá unos minutos antes de volver a intentar.", 429)
    user = authenticate(context, username=username.strip(), password=password, empresa=company)
    if user is None or user.retirado_control or not user.puede_acceder_empresa(company):
        _register_login_failure(scope, context)
        raise APIError("invalid_credentials", "Usuario o contraseña incorrectos.", 401)
    context.user = user
    _check_user_company(user, company)
    _policy_call(device_policy.mark_authenticated, context, company)
    credential = payload.get("device_credential")
    if credential is not None and (not isinstance(credential, str) or len(credential) != 43):
        raise APIError("invalid_device_credential", "La autorización del dispositivo no es válida.", 403)
    new_credential = None
    if payload.get("device_code") is not None:
        code, name = payload.get("device_code"), payload.get("device_name", "Aplicación clínica")
        if not isinstance(code, str) or not code.strip() or len(code) > 256 or not isinstance(name, str) or not name.strip() or len(name) > 120:
            raise APIError("invalid_device_code", "Revisá el código y el nombre del dispositivo.")
        new_credential = _policy_call(device_policy.enroll_selected, context, company, code, name.strip())
        credential = new_credential
    _policy_call(device_policy.enforce, context, company, credential)

    # A verified login may snapshot the owner's security version, but never
    # approve its device or refresh a snapshot on a later GET. A blocked owner
    # must not prevent a patient's own-company list from being used.
    source = _source_company(company)
    source_ids = [company.pk]
    if source.pk != company.pk and source.slug in COMPANY_SLUGS and _policy_call(device_policy.policy_active, source):
        if _policy_call(device_policy.source_membership, user, source):
            source_user = authenticate(context, username=username.strip(), password=password, empresa=source)
            if source_user is not None and source_user.pk == user.pk:
                _policy_call(device_policy.mark_authenticated, context, source)
                source_ids.append(source.pk)

    expires = timezone.now() + timedelta(hours=SESSION_HOURS)
    result = {
        "expires_at": expires.isoformat(), "company": _company_data(company),
        "user": {"id": user.pk, "display_name": user.get_full_name() or user.username},
        "companies": _companies(user),
    }
    # Never persist raw passwords, approval codes or native device credentials.
    session = SessionStore()
    session.update(context.session)
    backend = getattr(user, "backend", None)
    if backend not in settings.AUTHENTICATION_BACKENDS:
        raise APIError("native_session_unavailable", "El acceso seguro no está disponible.", 503)
    session.update({"clinica_audience": AUDIENCE, "clinica_company": company.pk, "clinica_company_slug": company.slug, "clinica_sources": source_ids, "clinica_expires_at": expires.isoformat(), "clinica_user": str(user.pk), "clinica_backend": backend, "clinica_password_hash": user.get_session_auth_hash()})
    session.set_expiry(expires)
    # Deliberately NOT django.login: its _auth_user_* keys would make the same
    # session key usable as a browser cookie, bypassing the native audience.
    # The real Django authentication backend and password-state helper above
    # remain authoritative; native session keys never authenticate Django web.
    session.save()
    _clear_login_failures(scope, context)
    result["token"] = f"cln_{session.session_key}"
    if new_credential:
        result["device_credential"] = new_credential
    return result


def _bearer(request):
    authorization = request.META.get("HTTP_AUTHORIZATION", "")
    if not authorization.startswith("Bearer "):
        raise APIError("authentication_required", "Volvé a iniciar sesión para continuar.", 401)
    match = TOKEN_RE.fullmatch(authorization[7:])
    if match is None:
        raise APIError("authentication_required", "Volvé a iniciar sesión para continuar.", 401)
    return match.group(1)


@sensitive_variables()
def authenticate_request(request):
    validate_transport(request)
    session = SessionStore(session_key=_bearer(request))
    try:
        if session.get("clinica_audience") != AUDIENCE:
            raise APIError("authentication_required", "Volvé a iniciar sesión para continuar.", 401)
        from django.utils.dateparse import parse_datetime
        expires = parse_datetime(session.get("clinica_expires_at", ""))
        if expires is None or timezone.is_naive(expires) or expires <= timezone.now():
            raise APIError("authentication_required", "Volvé a iniciar sesión para continuar.", 401)
        backend_path = session.get("clinica_backend")
        if backend_path not in settings.AUTHENTICATION_BACKENDS:
            raise APIError("authentication_required", "Volvé a iniciar sesión para continuar.", 401)
        context = _context(request, session)
        user = load_backend(backend_path).get_user(session.get("clinica_user"))
        if user is None or not constant_time_compare(user.get_session_auth_hash(), session.get("clinica_password_hash", "")):
            session.delete()
            raise APIError("authentication_required", "Volvé a iniciar sesión para continuar.", 401)
        context.user = user
        company = _company(session.get("clinica_company_slug"))
        if company.pk != session.get("clinica_company"):
            raise APIError("company_access_denied", "Tu usuario no tiene acceso a esta empresa.", 403)
        _check_user_company(context.user, company)
        _policy_call(device_policy.enforce, context, company, request.META.get("HTTP_X_CLINICA_DEVICE"))
    except DatabaseError as exc:
        raise APIError("native_session_unavailable", "El acceso seguro no está disponible.", 503) from exc
    context.company = context.empresa_erp = company
    context.clinica_native_session = session

    def check_source(source):
        try:
            if source.slug not in COMPANY_SLUGS or not source.activa or not interfaz_clinica_activa(source):
                raise APIError("company_access_denied", "Tu usuario no tiene acceso a esta empresa.", 403)
            # An inactive owner's gate historically permits the legitimate
            # mirror without membership in that owner. Preserve that policy.
            if _policy_call(device_policy.policy_active, source):
                if source.pk not in session.get("clinica_sources", []):
                    raise APIError("authentication_required", "Volvé a iniciar sesión para consultar la agenda compartida.", 401)
                if not _policy_call(device_policy.source_membership, context.user, source):
                    raise APIError("company_access_denied", "Tu usuario no tiene acceso a esta empresa.", 403)
            source_context = _context(context, session, context.user)
            header = "HTTP_X_CLINICA_DEVICE" if source.pk == company.pk else "HTTP_X_CLINICA_SOURCE_DEVICE"
            _policy_call(device_policy.enforce, source_context, source, request.META.get(header))
            return True
        except APIError as error:
            source_codes = {
                "device_authorization_required": "source_device_authorization_required",
                "password_change_required": "source_password_change_required",
                "company_access_denied": "source_access_denied",
                "authentication_required": "source_authentication_required",
            }
            # A denial of Hospital's mirror must not revoke an otherwise valid
            # Servicios Médicos session or prevent its own patient list. The
            # underlying policy/status are unchanged, and no data was read.
            if source.pk != company.pk and error.code in source_codes:
                raise APIError(source_codes[error.code], error.message, error.status) from error
            raise

    context.clinica_native_check_source = check_source
    request.user = context.user
    request.company = request.empresa_erp = company
    request.clinica_native_session = session
    request.clinica_native_check_source = check_source
    return context


def logout_session(request):
    # Revoking one's bearer must still work after a device/password has been
    # revoked. This endpoint returns no clinical data and never grants access.
    validate_transport(request)
    session = SessionStore(session_key=_bearer(request))
    try:
        if session.get("clinica_audience") != AUDIENCE:
            raise APIError("authentication_required", "Volvé a iniciar sesión para continuar.", 401)
        session.delete()
    except DatabaseError as exc:
        raise APIError("native_session_unavailable", "El acceso seguro no está disponible.", 503) from exc
