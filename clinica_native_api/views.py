"""JSON boundaries only: no HTML rendering, clinical writes or cookie login."""

import json
import logging
from importlib import import_module
from datetime import date
from functools import wraps

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db import DatabaseError
from django.http import Http404, JsonResponse
from django.utils import timezone
from django.utils.functional import SimpleLazyObject
from django.utils.cache import add_never_cache_headers
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.debug import sensitive_variables

from .errors import APIError


# Installing a disabled transport must not eagerly import optional, newer
# clinical helpers and break unrelated web/PWA routes on an older release.
auth = SimpleLazyObject(lambda: import_module("clinica_native_api.auth"))
queries = SimpleLazyObject(lambda: import_module("clinica_native_api.queries"))


logger = logging.getLogger(__name__)


def _response(payload, status=200):
    response = JsonResponse(payload, status=status, json_dumps_params={"ensure_ascii": False})
    add_never_cache_headers(response)
    response["Referrer-Policy"] = "no-referrer"
    response["X-Content-Type-Options"] = "nosniff"
    response["Vary"] = "Authorization, X-Clinica-Device, X-Clinica-Source-Device"
    # This transport never establishes, imports or exports a browser session.
    return response


def _error(code, message, status):
    return _response({"ok": False, "code": code, "error": message}, status)


def endpoint(method, *, authenticated=True):
    def decorate(view):
        @csrf_exempt
        @wraps(view)
        @sensitive_variables()
        def boundary(request, *args, **kwargs):
            if not getattr(settings, "CLINICA_NATIVE_API_ENABLED", False):
                return _error("native_api_disabled", "La conexión nativa todavía no está habilitada.", 503)
            if request.method != method:
                response = _error("method_not_allowed", "Método no permitido.", 405)
                response["Allow"] = method
                return response
            # CSRF exemption is restricted to an explicit non-cookie transport.
            # Browser ambient credentials and cross-origin browser requests are
            # rejected even on login; CORS is deliberately not enabled.
            if request.COOKIES or any(request.META.get(key) for key in (
                "HTTP_ORIGIN", "HTTP_REFERER", "HTTP_SEC_FETCH_SITE", "HTTP_SEC_FETCH_MODE",
            )):
                return _error("browser_transport_not_allowed", "Usá el cliente nativo autorizado.", 403)
            if not request.is_secure() and not settings.DEBUG:
                return _error("https_required", "Se requiere una conexión HTTPS.", 403)
            if len(request.META.get("HTTP_AUTHORIZATION", "")) > 256:
                return _error("invalid_session", "Volvé a iniciar sesión.", 401)
            try:
                if authenticated:
                    auth.authenticate_request(request)
                payload = view(request, *args, **kwargs)
                return _response({"ok": True, **payload})
            except APIError as error:
                return _error(error.code, error.message, error.status)
            except PermissionDenied:
                return _error("permission_denied", "Tu usuario no tiene autorización para esta consulta.", 403)
            except Http404:
                return _error("not_found", "El registro no está disponible.", 404)
            except (ValueError, TypeError, json.JSONDecodeError):
                return _error("invalid_request", "Revisá los datos de la consulta.", 400)
            except DatabaseError:
                # Never expose database/schema/source details or request bodies.
                return _error("service_unavailable", "La conexión clínica no está disponible. Intentá más tarde.", 503)
            except Exception as error:
                # Do not attach request bodies, credentials, patient searches or
                # traceback locals to diagnostics from this clinical boundary.
                logger.error("native_api_request_failed kind=%s", type(error).__name__)
                return _error("service_unavailable", "La conexión clínica no está disponible. Intentá más tarde.", 503)
        return boundary
    return decorate


def _company(empresa):
    return {"slug": empresa.slug, "name": empresa.nombre, "initial": empresa.nombre[:1].upper()}


def _int_parameter(request, name, default, maximum):
    raw = request.GET.get(name, str(default))
    if not raw.isascii() or not raw.isdecimal() or len(raw) > 4:
        raise ValueError("Invalid integer")
    value = int(raw)
    if not 1 <= value <= maximum:
        raise ValueError("Invalid range")
    return value


def _query(request):
    value = (request.GET.get("q") or "").strip()
    if len(value) > 200 or any(ord(char) < 32 for char in value):
        raise ValueError("Invalid search")
    return value


@endpoint("POST", authenticated=False)
@sensitive_variables()
def login(request):
    if request.content_type != "application/json":
        raise auth.APIError("json_required", "Se requiere JSON.", status=415)
    raw = request.read(8193)
    if len(raw) > 8192:
        raise auth.APIError("request_too_large", "La solicitud es demasiado grande.", status=413)
    payload = json.loads(raw)
    if not isinstance(payload, dict):
        raise ValueError("Expected object")
    return auth.login_session(request, payload)


@endpoint("POST", authenticated=False)
def logout(request):
    auth.logout_session(request)
    return {}


@endpoint("GET")
def bootstrap(request):
    empresa = request.empresa_erp
    # The login's list is rebuilt on each bootstrap; it is not a permanent grant.
    companies = [
        _company(company)
        for company in request.user.empresas_operativas().filter(slug__in=auth.ALLOWED_COMPANIES, activa=True)
        if company.activa
        and (request.user.is_superuser or company.licencia_operativa)
    ]
    return {
        "company": _company(empresa),
        "user": {"id": request.user.pk, "display_name": request.user.get_full_name() or request.user.username},
        "companies": companies,
        "capabilities": queries.capabilities(request.user, empresa),
    }


@endpoint("GET")
def patients(request):
    result = queries.patient_list(
        request.user, request.empresa_erp, _query(request),
        _int_parameter(request, "page", 1, 9999),
        _int_parameter(request, "page_size", 25, 50),
    )
    return {"company": _company(request.empresa_erp), **result}


@endpoint("GET")
def patient(request, patient_id):
    return {"company": _company(request.empresa_erp), **queries.patient_detail(request.user, request.empresa_erp, patient_id)}


@endpoint("GET")
def agenda(request):
    raw = request.GET.get("date") or timezone.localdate().isoformat()
    if len(raw) != 10 or raw[4:5] != "-" or raw[7:8] != "-":
        raise ValueError("Invalid date")
    selected = date.fromisoformat(raw)
    period = request.GET.get("period", "all")
    if period not in {"all", "past", "future"}:
        raise ValueError("Invalid period")
    result = queries.agenda_list(
        request, request.empresa_erp, selected, _query(request), period,
        _int_parameter(request, "page", 1, 9999),
        _int_parameter(request, "page_size", 25, 50),
    )
    return {"company": _company(request.empresa_erp), **result}


@endpoint("GET")
def appointment(request, appointment_id):
    return {"company": _company(request.empresa_erp), **queries.appointment_detail(request, request.empresa_erp, appointment_id)}
