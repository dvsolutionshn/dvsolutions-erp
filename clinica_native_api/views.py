"""JSON boundaries only; optional native writes reuse existing clinical forms."""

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
patient_writes = SimpleLazyObject(lambda: import_module("clinica_native_api.patient_writes"))
appointment_writes = SimpleLazyObject(lambda: import_module("clinica_native_api.appointment_writes"))
history_reads = SimpleLazyObject(lambda: import_module("clinica_native_api.history_reads"))
history_writes = SimpleLazyObject(lambda: import_module("clinica_native_api.history_writes"))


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


def endpoint(method, *, authenticated=True, writing=False):
    methods = (method,) if isinstance(method, str) else tuple(method)
    def decorate(view):
        @csrf_exempt
        @wraps(view)
        @sensitive_variables()
        def boundary(request, *args, **kwargs):
            if not getattr(settings, "CLINICA_NATIVE_API_ENABLED", False):
                return _error("native_api_disabled", "La conexión nativa todavía no está habilitada.", 503)
            if request.method not in methods:
                response = _error("method_not_allowed", "Método no permitido.", 405)
                response["Allow"] = ", ".join(methods)
                return response
            if (writing or (len(methods) > 1 and request.method == "POST")) and not getattr(settings, "CLINICA_NATIVE_WRITES_ENABLED", False):
                return _error("native_writes_disabled", "El registro nativo todavía no está habilitado.", 503)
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
                if error.code == "validation_error":
                    return _response({"ok": False, "code": error.code, "error": error.message,
                                      "field_errors": getattr(error, "field_errors", {}),
                                      "non_field_errors": getattr(error, "non_field_errors", [])}, error.status)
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


def _write_payload(request):
    if request.content_type != "application/json":
        raise APIError("json_required", "Se requiere JSON.", 415)
    raw = request.read(65537)
    if len(raw) > 65536:
        raise APIError("request_too_large", "El formulario es demasiado grande.", 413)
    def unique_pairs(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate JSON field")
            result[key] = value
        return result
    value = json.loads(raw, object_pairs_hook=unique_pairs)
    if not isinstance(value, dict):
        raise ValueError("Expected object")
    return value


def _write_permissions(request):
    denied = {"patient_create": False, "patient_edit": False, "agenda_create": False, "agenda_edit": False,
              "clinical_note_create": False}
    if not getattr(settings, "CLINICA_NATIVE_WRITES_ENABLED", False):
        return denied
    return {**denied, **patient_writes.permissions(request), **appointment_writes.permissions(request),
            **history_writes.permissions(request)}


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
        "capabilities": {**queries.capabilities(request.user, empresa),
                         "clinical_record_read": history_reads.can_open(request), **_write_permissions(request)},
    }


@endpoint(("GET", "POST"))
def patients(request):
    if request.method == "POST":
        return {"company": _company(request.empresa_erp), "data": patient_writes.submit(request, _write_payload(request))}
    result = queries.patient_list(
        request.user, request.empresa_erp, _query(request),
        _int_parameter(request, "page", 1, 9999),
        _int_parameter(request, "page_size", 25, 50),
    )
    can_edit = bool(getattr(settings, "CLINICA_NATIVE_WRITES_ENABLED", False)
                    and patient_writes.permissions(request)["patient_edit"])
    can_view_record = history_reads.can_open(request)
    for item in result["data"]["items"]:
        item["can_edit"] = can_edit
        item["can_view_record"] = can_view_record
    return {"company": _company(request.empresa_erp), **result}


@endpoint(("GET", "POST"))
def patient(request, patient_id):
    if request.method == "POST":
        return {"company": _company(request.empresa_erp), "data": patient_writes.submit(request, _write_payload(request), patient_id=patient_id)}
    result = queries.patient_detail(request.user, request.empresa_erp, patient_id)
    result["data"]["can_edit"] = bool(getattr(settings, "CLINICA_NATIVE_WRITES_ENABLED", False)
                                           and patient_writes.permissions(request)["patient_edit"])
    result["data"]["can_view_record"] = history_reads.can_open(request)
    return {"company": _company(request.empresa_erp), **result}


@endpoint(("GET", "POST"))
def agenda(request):
    if request.method == "POST":
        return {"company": _company(request.empresa_erp), "data": appointment_writes.submit(request, _write_payload(request))}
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


@endpoint(("GET", "POST"))
def appointment(request, appointment_id):
    if request.method == "POST":
        return {"company": _company(request.empresa_erp), "data": appointment_writes.submit(request, _write_payload(request), appointment_id=appointment_id)}
    result = queries.appointment_detail(request, request.empresa_erp, appointment_id)
    result["data"]["can_edit"] = bool(getattr(settings, "CLINICA_NATIVE_WRITES_ENABLED", False)
                                           and appointment_writes.can_edit(request, appointment_id))
    return {"company": _company(request.empresa_erp), **result}


@endpoint("GET", writing=True)
def patient_form(request, patient_id=None):
    return {"company": _company(request.empresa_erp), "data": patient_writes.prepare(request, patient_id=patient_id)}


@endpoint("GET", writing=True)
def appointment_form(request, appointment_id=None):
    return {"company": _company(request.empresa_erp), "data": appointment_writes.prepare(request, appointment_id=appointment_id)}


@endpoint("GET", writing=True)
def appointment_options(request):
    field = request.GET.get("field", "")
    if not field or len(field) > 80 or any(not (character.isascii() and (character.isalnum() or character == "_")) for character in field):
        raise ValueError("Invalid field")
    appointment_id = None
    if "resource_id" in request.GET:
        value = request.GET["resource_id"]
        if not value.isascii() or not value.isdecimal() or len(value) > 19 or not 1 <= int(value) <= 2**63 - 1:
            raise ValueError("Invalid resource")
        appointment_id = int(value)
    result = appointment_writes.options(request, field, _query(request),
        _int_parameter(request, "page", 1, 9999), _int_parameter(request, "page_size", 25, 50),
        appointment_id=appointment_id)
    return {"company": _company(request.empresa_erp), **result}


@endpoint("GET")
def clinical_record(request, patient_id):
    return {"company": _company(request.empresa_erp), "data": history_reads.hub(request, patient_id)}


@endpoint("GET")
def clinical_general(request, patient_id):
    return {"company": _company(request.empresa_erp), "data": history_reads.general(request, patient_id)}


@endpoint("GET")
def clinical_notes(request, patient_id):
    if request.GET.get("namespace", "specialty") != "specialty":
        raise ValueError("Invalid namespace")
    kind = request.GET.get("type") or None
    if kind is not None and (len(kind) > 40 or not all(character.isascii() and (character.isalnum() or character == "_") for character in kind)):
        raise ValueError("Invalid note type")
    result = history_reads.notes(request, patient_id, kind=kind, q=_query(request),
        page=_int_parameter(request, "page", 1, 9999), page_size=_int_parameter(request, "page_size", 25, 50))
    return {"company": _company(request.empresa_erp), **result}


@endpoint("GET", writing=True)
def clinical_note_form(request, patient_id, note_type, note_id=None):
    return {"company": _company(request.empresa_erp),
            "data": history_writes.prepare(request, patient_id, note_type, note_id=note_id)}


@endpoint("POST", writing=True)
def clinical_note_create(request, patient_id, note_type):
    return {"company": _company(request.empresa_erp),
            "data": history_writes.submit(request, _write_payload(request), patient_id, note_type)}


@endpoint(("GET", "POST"))
def clinical_note_detail(request, patient_id, note_type, note_id):
    if request.method == "POST":
        return {"company": _company(request.empresa_erp),
                "data": history_writes.submit(request, _write_payload(request), patient_id, note_type, note_id=note_id)}
    return {"company": _company(request.empresa_erp),
            "data": history_reads.detail(request, patient_id, note_type, note_id)}
