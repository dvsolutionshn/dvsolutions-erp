"""JSON boundaries only; optional native writes reuse existing clinical forms."""

import json
import logging
from pathlib import PurePosixPath
from importlib import import_module
from datetime import date
from functools import wraps

from django.conf import settings
from django.db import transaction
from django.core.exceptions import PermissionDenied, RequestDataTooBig, TooManyFieldsSent, TooManyFilesSent
from django.db import DatabaseError
from django.http import Http404, JsonResponse
from django.http.response import HttpResponseBase
from django.http.multipartparser import MultiPartParserError
from django.utils import timezone
from django.utils.http import content_disposition_header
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
appointment_auxiliaries = SimpleLazyObject(lambda: import_module("clinica_native_api.appointment_auxiliaries"))
history_reads = SimpleLazyObject(lambda: import_module("clinica_native_api.history_reads"))
history_writes = SimpleLazyObject(lambda: import_module("clinica_native_api.history_writes"))
recipes = SimpleLazyObject(lambda: import_module("clinica_native_api.recipes"))
documents = SimpleLazyObject(lambda: import_module("clinica_native_api.documents"))
treatments = SimpleLazyObject(lambda: import_module("clinica_native_api.treatments"))
controls = SimpleLazyObject(lambda: import_module("clinica_native_api.controls"))
linked_controls = SimpleLazyObject(lambda: import_module("clinica_native_api.linked_controls"))
agenda_reads = SimpleLazyObject(lambda: import_module("clinica_native_api.agenda_reads"))
agenda_actions = SimpleLazyObject(lambda: import_module("clinica_native_api.agenda_actions"))
registration_links = SimpleLazyObject(lambda: import_module("clinica_native_api.registration_links"))
inventory_reads = SimpleLazyObject(lambda: import_module("clinica_native_api.inventory_reads"))
product_writes = SimpleLazyObject(lambda: import_module("clinica_native_api.product_writes"))
stock_writes = SimpleLazyObject(lambda: import_module("clinica_native_api.stock_writes"))
operations = SimpleLazyObject(lambda: import_module("clinica_native_api.operations"))
administration = SimpleLazyObject(lambda: import_module("clinica_native_api.administration"))
clinical_workspace = SimpleLazyObject(lambda: import_module("clinica_native_api.clinical_workspace"))
preconsultations = SimpleLazyObject(lambda: import_module("clinica_native_api.preconsultations"))
native_agenda_extras = SimpleLazyObject(lambda: import_module("clinica_native_api.native_agenda_extras"))
administration_documents = SimpleLazyObject(lambda: import_module("clinica_native_api.administration_documents"))
native_photos = SimpleLazyObject(lambda: import_module("clinica_native_api.native_photos"))
invoices = SimpleLazyObject(lambda: import_module("clinica_native_api.invoices"))
invoice_actions = SimpleLazyObject(lambda: import_module("clinica_native_api.invoice_actions"))
invoice_delivery = SimpleLazyObject(lambda: import_module("clinica_native_api.invoice_delivery"))
clinical_delivery = SimpleLazyObject(lambda: import_module("clinica_native_api.clinical_delivery"))
_PHOTO_FEATURES = {"product_photos", "patient_photos", "appointment_photos"}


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


def endpoint(method, *, authenticated=True, writing=False, binary=False):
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
                if binary:
                    if not isinstance(payload, HttpResponseBase):
                        raise TypeError("Invalid clinical file response")
                    add_never_cache_headers(payload)
                    payload["Referrer-Policy"] = "no-referrer"
                    payload["X-Content-Type-Options"] = "nosniff"
                    payload["Vary"] = "Authorization, X-Clinica-Device, X-Clinica-Source-Device"
                    payload["X-Clinica-Company"] = request.empresa_erp.slug
                    payload["Content-Security-Policy"] = "default-src 'none'; sandbox"
                    # A binary transport must never export ambient web cookies.
                    payload.cookies.clear()
                    if "Set-Cookie" in payload:
                        del payload["Set-Cookie"]
                    return payload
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
            except RequestDataTooBig:
                return _error("request_too_large", "El formulario supera el límite permitido.", 413)
            except (MultiPartParserError, TooManyFieldsSent, TooManyFilesSent):
                return _error("invalid_request", "Revisá los campos del formulario.", 400)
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
              "clinical_note_create": False, "therapy_note_create": False,
              "agenda_quick_patient": False, "agenda_quick_treatment": False}
    if not getattr(settings, "CLINICA_NATIVE_WRITES_ENABLED", False):
        return denied
    return {**denied, **patient_writes.permissions(request), **appointment_writes.permissions(request),
            **appointment_auxiliaries.permissions(request),
            **history_writes.permissions(request), "therapy_note_create": history_writes.can_create(request, "terapias")}


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON field")
        result[key] = value
    return result


def _multipart_payload(request):
    """Bounded, single-intent multipart only; Django streams uploaded files.

    No clear/remove flags, paths, company IDs or hidden form fields are accepted
    as multipart controls. Original ModelForms validate the clinical file types.
    Authentication and the write flag have already been checked by the boundary.
    """
    if request.content_type != "multipart/form-data":
        raise APIError("multipart_required", "Seleccioná un archivo desde el formulario.", 415)
    length = request.META.get("CONTENT_LENGTH", "")
    if not isinstance(length, str) or not length.isascii() or not length.isdecimal() or len(length) > 10:
        raise APIError("invalid_request", "No se pudo comprobar el tamaño del archivo.", 400)
    if int(length) > 32 * 1024 * 1024:
        raise APIError("request_too_large", "La carga supera el límite de la app. El archivo original se conserva.", 413)
    post, files = request.POST, request.FILES
    if set(post) != {"fields", "revision", "submission_key"} or any(len(post.getlist(key)) != 1 for key in post):
        raise APIError("invalid_request", "Revisá los campos del formulario.", 400)
    if len(files) > 2 or any(len(files.getlist(key)) != 1 for key in files):
        raise APIError("invalid_request", "Seleccioná un solo archivo para este registro.", 400)
    if len(post["fields"].encode("utf-8")) > 65536:
        raise APIError("request_too_large", "El formulario es demasiado grande.", 413)
    fields = json.loads(post["fields"], object_pairs_hook=_unique_pairs)
    if not isinstance(fields, dict):
        raise ValueError("Expected object")
    return {"fields": fields, "revision": post["revision"], "submission_key": post["submission_key"]}, files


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
                         **history_reads.capabilities(request), **history_reads.therapy_capabilities(request), **_write_permissions(request),
                         **recipes.permissions(request), **documents.permissions(request),
                         **treatments.permissions(request), **controls.permissions(request), **linked_controls.permissions(request),
                         **agenda_actions.permissions(request), **registration_links.permissions(request),
                         **inventory_reads.permissions(request), **product_writes.permissions(request),
                         **stock_writes.permissions(request), **_workspace_permissions(request)},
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
    can_view_recipes, can_view_documents = recipes.can_open(request), documents.can_open(request)
    workflow_flags = _patient_workflow_flags(request)
    for item in result["data"]["items"]:
        item["can_edit"] = can_edit
        item["can_view_record"] = can_view_record
        item["can_view_recipes"] = can_view_recipes
        item["can_view_documents"] = can_view_documents
        item.update(workflow_flags)
    return {"company": _company(request.empresa_erp), **result}


@endpoint(("GET", "POST"))
def patient(request, patient_id):
    if request.method == "POST":
        return {"company": _company(request.empresa_erp), "data": patient_writes.submit(request, _write_payload(request), patient_id=patient_id)}
    result = queries.patient_detail(request.user, request.empresa_erp, patient_id)
    result["data"]["can_edit"] = bool(getattr(settings, "CLINICA_NATIVE_WRITES_ENABLED", False)
                                           and patient_writes.permissions(request)["patient_edit"])
    result["data"]["can_view_record"] = history_reads.can_open(request)
    result["data"]["can_view_recipes"] = recipes.can_open(request)
    result["data"]["can_view_documents"] = documents.can_open(request)
    result["data"].update(_patient_workflow_flags(request))
    result["data"]["photos"] = native_photos.descriptor(request, "patient_photos", patient_id=patient_id)
    return {"company": _company(request.empresa_erp), **result}


def _patient_workflow_flags(request):
    flags = treatments.permissions(request)
    return {"can_view_treatments": flags["treatments_read"] or flags["treatment_create"],
            "can_view_plans": flags["plans_read"] or flags["plan_create"],
            "can_view_controls": controls.can_open(request)}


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
    view = request.GET.get("view")
    if view is not None and (len(request.GET.getlist("view")) != 1 or view not in {"day", "week", "month", "agenda", "upcoming", "year"}):
        raise ValueError("Invalid calendar view")
    reader = queries.agenda_list if view is None else agenda_reads.listing
    result = reader(
        request, request.empresa_erp, selected, _query(request), period,
        _int_parameter(request, "page", 1, 9999),
        _int_parameter(request, "page_size", 25, 50),
        **({"view": view} if view is not None else {}),
    )
    return {"company": _company(request.empresa_erp), **result}


@endpoint(("GET", "POST"))
def appointment(request, appointment_id):
    if request.method == "POST":
        return {"company": _company(request.empresa_erp), "data": appointment_writes.submit(request, _write_payload(request), appointment_id=appointment_id)}
    result = queries.appointment_detail(request, request.empresa_erp, appointment_id)
    result["data"]["can_edit"] = bool(getattr(settings, "CLINICA_NATIVE_WRITES_ENABLED", False)
                                           and appointment_writes.can_edit(request, appointment_id))
    result["data"]["linked_controls"] = linked_controls.by_appointment(request, appointment_id)
    result["data"]["control_actions"] = linked_controls.by_appointment_actions(request, appointment_id)
    result["data"]["actions"] = agenda_actions.descriptor(request, appointment_id)
    result["data"]["photos"] = native_photos.descriptor(request, "appointment_photos", record_id=appointment_id)
    return {"company": _company(request.empresa_erp), **result}


@endpoint("GET", writing=True)
def agenda_action_form(request, appointment_id, action):
    return {"company": _company(request.empresa_erp), "data": agenda_actions.prepare(request, appointment_id, action)}


@endpoint("POST", writing=True)
def agenda_action_save(request, appointment_id, action):
    return {"company": _company(request.empresa_erp),
            "data": agenda_actions.submit(request, _write_payload(request), appointment_id, action)}


@endpoint("GET", writing=True)
def patient_form(request, patient_id=None):
    return {"company": _company(request.empresa_erp), "data": patient_writes.prepare(request, patient_id=patient_id)}


@endpoint("GET", writing=True)
def registration_link_form(request):
    return {"company": _company(request.empresa_erp), "data": registration_links.prepare(request)}


def _optional_inventory_id(request, name="product_id"):
    if name not in request.GET:
        return None
    values = request.GET.getlist(name)
    raw = values[0]
    if (len(values) != 1 or not raw.isascii() or not raw.isdecimal() or len(raw) > 19
            or not 0 < int(raw) <= 2**63 - 1 or str(int(raw)) != raw):
        raise ValueError("Invalid inventory context")
    return int(raw)


def _inventory_mode(request):
    modes = request.GET.getlist("mode")
    if len(modes) > 1 or (modes and modes[0] not in {"catalog", "stock"}):
        raise ValueError("Invalid inventory mode")
    return modes[0] if modes else "catalog"


@endpoint(("GET", "POST"))
def products(request):
    if request.method == "POST":
        result = product_writes.submit(request, _write_payload(request))
        # Only the result of this authorized create, not a catalog lookup right.
        # A replay may confirm an ID whose record was subsequently removed.
        from facturacion.models import Producto
        from django.utils.html import strip_tags
        created = Producto.objects.filter(pk=result["id"], empresa=request.empresa_erp, eliminado=False).first()
        if created is not None:
            result = {**result, "selected": {"id": created.pk, "label": strip_tags(created.nombre)}}
        return {"company": _company(request.empresa_erp), "data": result}
    filters = request.GET.getlist("filter")
    if len(filters) > 1 or (filters and filters[0] not in {"all", "low", "empty", "expiring"}):
        raise ValueError("Invalid stock filter")
    result = inventory_reads.listing(request, mode=_inventory_mode(request), q=_query(request),
        stock_filter=filters[0] if filters else "all", page=_int_parameter(request, "page", 1, 9999),
        page_size=_int_parameter(request, "page_size", 25, 50))
    return {"company": _company(request.empresa_erp), **result}


@endpoint(("GET", "POST"))
def product(request, product_id):
    if request.method == "POST":
        return {"company": _company(request.empresa_erp),
                "data": product_writes.submit(request, _write_payload(request), product_id=product_id)}
    result = inventory_reads.detail(request, product_id, mode=_inventory_mode(request))
    result["data"]["photos"] = native_photos.descriptor(request, "product_photos", record_id=product_id)
    return {"company": _company(request.empresa_erp), **result}


@endpoint("GET", writing=True)
def product_form(request, product_id=None):
    return {"company": _company(request.empresa_erp), "data": product_writes.prepare(request, product_id=product_id)}


@endpoint("GET", writing=True)
def product_options(request):
    result = product_writes.options(request, request.GET.get("field", ""), _query(request),
        _int_parameter(request, "page", 1, 9999), _int_parameter(request, "page_size", 25, 50),
        product_id=_optional_inventory_id(request, "resource_id"))
    return {"company": _company(request.empresa_erp), **result}


@endpoint("GET")
def product_stock(request, product_id):
    result = inventory_reads.stock(request, product_id, page=_int_parameter(request, "page", 1, 9999),
        page_size=_int_parameter(request, "page_size", 25, 50))
    return {"company": _company(request.empresa_erp), **result}


@endpoint("GET")
def product_warehouses(request, product_id):
    result = inventory_reads.warehouses(request, product_id, page=_int_parameter(request, "page", 1, 9999),
        page_size=_int_parameter(request, "page_size", 25, 50))
    return {"company": _company(request.empresa_erp), **result}


@endpoint("GET")
def inventory_history(request, product_id=None):
    if product_id is None:
        product_id = _optional_inventory_id(request)
    elif "product_id" in request.GET:
        raise ValueError("Product history is already scoped by its route")
    result = inventory_reads.history(request, product_id, movement_type=request.GET.get("type", ""),
        date_from=request.GET.get("date_from", ""), date_to=request.GET.get("date_to", ""),
        page=_int_parameter(request, "page", 1, 9999), page_size=_int_parameter(request, "page_size", 25, 50))
    return {"company": _company(request.empresa_erp), **result}


@endpoint("GET", writing=True)
def stock_operation_form(request, operation):
    return {"company": _company(request.empresa_erp),
            "data": stock_writes.prepare(request, operation, product_id=_optional_inventory_id(request))}


@endpoint("GET", writing=True)
def stock_operation_options(request, operation):
    result = stock_writes.options(request, operation, request.GET.get("field", ""), _query(request),
        _int_parameter(request, "page", 1, 9999), _int_parameter(request, "page_size", 25, 50),
        product_id=_optional_inventory_id(request))
    return {"company": _company(request.empresa_erp), **result}


@endpoint("POST", writing=True)
def stock_operation_save(request, operation):
    return {"company": _company(request.empresa_erp),
            "data": stock_writes.submit(request, operation, _write_payload(request), product_id=_optional_inventory_id(request))}


def _workspace_module(family, feature=None):
    from .workspace_contract import FEATURES
    if family not in FEATURES or (feature is not None and feature not in FEATURES[family]):
        raise ValueError("Invalid workspace function")
    if feature in _PHOTO_FEATURES:
        return native_photos
    if family == "operations" and feature in {"invoices", "invoice_products"}:
        return invoices
    if family == "clinical" and feature == "preconsultations":
        return preconsultations
    if family == "clinical" and feature == "series":
        return native_agenda_extras
    if family == "administration" and feature in {"recipe_templates", "manuals"}:
        return administration_documents
    return {"operations": operations, "administration": administration, "clinical": clinical_workspace}[family]


def _workspace_modules():
    return (operations, administration, clinical_workspace, preconsultations, native_agenda_extras, administration_documents, invoices)


def _workspace_permissions(request):
    return {**{key: value for module in _workspace_modules()
            for key, value in module.permissions(request).items()}, **native_photos.permissions(request),
            **invoice_actions.permissions(request), **invoice_delivery.permissions(request),
            **clinical_delivery.permissions(request)}


def _clinical_delivery_scope(request, kind, channel):
    from .delivery_contract import validate
    _workspace_query(request, {"patient_id", "record_id", "manual_ids"})
    raw = request.GET.get("manual_ids", "")
    if len(raw) > 1680:
        raise ValueError("Invalid manual selection")
    manuals = []
    if raw:
        for value in raw.split(","):
            if not value.isascii() or not value.isdecimal() or not 0 < int(value) <= 2**63 - 1 or str(int(value)) != value:
                raise ValueError("Invalid manual selection")
            manuals.append(int(value))
    return validate({"kind": kind, "channel": channel, "patient_id": _optional_inventory_id(request, "patient_id"),
        "record_id": _optional_inventory_id(request, "record_id"), "manual_ids": manuals})


@endpoint("GET", writing=True)
def clinical_delivery_form(request, kind, channel):
    scope = _clinical_delivery_scope(request, kind, channel)
    return {"company": _company(request.empresa_erp), "data": clinical_delivery.prepare(request, scope)}


@endpoint("POST", writing=True)
def clinical_delivery_preview(request, kind, channel):
    scope = _clinical_delivery_scope(request, kind, channel)
    payload = _write_payload(request)
    if set(payload) != {"fields"} or not isinstance(payload["fields"], dict):
        raise ValueError("Invalid delivery preview")
    return {"company": _company(request.empresa_erp),
            "data": clinical_delivery.prepare(request, scope, fields=payload["fields"])}


@transaction.non_atomic_requests
@endpoint("POST", writing=True)
def clinical_delivery_send(request, kind, channel):
    scope = _clinical_delivery_scope(request, kind, channel)
    return {"company": _company(request.empresa_erp),
            "data": clinical_delivery.submit(request, scope, _write_payload(request))}


@endpoint("GET")
def clinical_delivery_status(request, kind, channel):
    scope = _clinical_delivery_scope(request, kind, channel)
    return {"company": _company(request.empresa_erp), "data": clinical_delivery.status(request, scope)}


@endpoint("GET")
def clinical_delivery_channels(request, kind):
    from .delivery_contract import CHANNELS
    if kind not in CHANNELS:
        raise ValueError("Invalid delivery kind")
    module, channels = clinical_delivery.adapter(kind), []
    labels = {"whatsapp": "WhatsApp", "correo": "Correo electrónico", "whatsapp_manual": "Preparar mensaje de WhatsApp"}
    for channel in sorted(CHANNELS[kind]):
        scope = _clinical_delivery_scope(request, kind, channel)
        try:
            module.context(request, scope)
        except (PermissionDenied, Http404):
            continue
        except APIError as error:
            if error.code in {"delivery_unavailable", "form_unavailable", "native_writes_disabled"}:
                continue
            raise
        channels.append({"value": channel, "label": labels[channel]})
    return {"company": _company(request.empresa_erp), "data": {"channels": channels}}


@endpoint("GET")
def clinical_delivery_options(request, kind):
    if kind not in {"recipe", "manuals"}:
        raise ValueError("Invalid delivery selector")
    _workspace_query(request, {"field", "patient_id", "q", "page", "page_size"})
    result = clinical_delivery.adapter(kind).choices(request, kind, request.GET.get("field", ""),
        patient_id=_optional_inventory_id(request, "patient_id"), q=_query(request),
        page=_int_parameter(request, "page", 1, 9999), page_size=_int_parameter(request, "page_size", 25, 50))
    return {"company": _company(request.empresa_erp), **result}


@endpoint("GET")
def clinical_delivery_expense_context(request, record_id):
    _workspace_query(request, set())
    return {"company": _company(request.empresa_erp),
            "data": clinical_delivery.adapter("expense").target(request, "expense", record_id)}


@endpoint("GET")
def clinical_delivery_history(request):
    _workspace_query(request, {"patient_id", "page", "page_size"})
    result = clinical_delivery.adapter("manuals").history(request,
        patient_id=_optional_inventory_id(request, "patient_id"),
        page=_int_parameter(request, "page", 1, 9999), page_size=_int_parameter(request, "page_size", 25, 50))
    return {"company": _company(request.empresa_erp), **result}


def _invoice_action_context(request, invoice_id, action, *, options=False):
    from .invoice_action_contract import scope
    _workspace_query(request, {"payment_id"} | ({"field", "q", "page", "page_size"} if options else set()))
    return scope(invoice_id, action, _optional_inventory_id(request, "payment_id"))


@endpoint("GET", writing=True)
def invoice_action_form(request, invoice_id, action):
    context = _invoice_action_context(request, invoice_id, action)
    result = (invoice_delivery.prepare(request, invoice_id) if action == "send" else
        invoice_actions.prepare(request, invoice_id, action, payment_id=context["payment_id"]))
    return {"company": _company(request.empresa_erp), "data": result}


@endpoint("GET", writing=True)
def invoice_action_options(request, invoice_id, action):
    context = _invoice_action_context(request, invoice_id, action, options=True)
    if action == "send":
        raise ValueError("Delivery does not accept relation lookups")
    result = invoice_actions.options(request, invoice_id, action, request.GET.get("field", ""),
        payment_id=context["payment_id"], q=_query(request),
        page=_int_parameter(request, "page", 1, 9999), page_size=_int_parameter(request, "page_size", 25, 50))
    return {"company": _company(request.empresa_erp), **result}


@transaction.non_atomic_requests
@endpoint("POST", writing=True)
def invoice_action_save(request, invoice_id, action):
    context = _invoice_action_context(request, invoice_id, action)
    payload = _write_payload(request)
    # External delivery commits its one-time claim BEFORE transport, outside
    # transactional domain mutations and ATOMIC_REQUESTS.
    result = (invoice_delivery.submit(request, invoice_id, payload) if action == "send" else
        invoice_actions.submit(request, invoice_id, action, payload, payment_id=context["payment_id"]))
    return {"company": _company(request.empresa_erp), "data": result}


@endpoint(("GET", "HEAD"), binary=True)
def invoice_payment_receipt(request, invoice_id, payment_id):
    _workspace_query(request, set())
    return _protected_document_response(request, invoice_actions.receipt(request, invoice_id, payment_id))


def _workspace_query(request, allowed):
    if set(request.GET) - set(allowed) or any(len(request.GET.getlist(name)) != 1 for name in request.GET):
        raise ValueError("Invalid workspace query")
    return _optional_inventory_id(request, "patient_id")


def _workspace_write_context(request, family, feature, *, options=False):
    from .workspace_contract import scope
    patient_id = _workspace_query(request, {"action", "record_id", "patient_id"}
        | ({"field", "q", "page", "page_size"} if options else set()))
    return scope(family, feature, request.GET.get("action", ""),
                 _optional_inventory_id(request, "record_id"), patient_id)


@endpoint("GET")
def workspace_catalog(request):
    _workspace_query(request, set())
    modules = [entry for module in _workspace_modules() for entry in module.catalog(request)]
    return {"company": _company(request.empresa_erp), "data": {"modules": modules}}


@endpoint(("GET", "POST"))
def workspace_collection(request, family, feature):
    module = _workspace_module(family, feature)
    if request.method == "POST":
        context = _workspace_write_context(request, family, feature)
        if feature in _PHOTO_FEATURES:
            module._context(request, feature, context["action"], context["record_id"], context["patient_id"])
            payload, files = _multipart_payload(request)
            return {"company": _company(request.empresa_erp), "data": module.submit(request, feature,
                context["action"], payload, record_id=context["record_id"], patient_id=context["patient_id"], files=files)}
        if family == "administration" and feature == "manuals":
            # Only this closed feature accepts an optional PDF. Check its
            # existing write permission/record before parsing an upload body.
            module._context(request, feature, context["action"], context["record_id"], context["patient_id"])
            if request.content_type == "multipart/form-data":
                payload, files = _multipart_payload(request)
            else:
                payload, files = _write_payload(request), None
            return {"company": _company(request.empresa_erp), "data": module.submit(request, feature,
                context["action"], payload, record_id=context["record_id"], patient_id=context["patient_id"], files=files)}
        return {"company": _company(request.empresa_erp), "data": module.submit(request, feature,
            context["action"], _write_payload(request), record_id=context["record_id"], patient_id=context["patient_id"])}
    if feature in _PHOTO_FEATURES:
        context = _workspace_photo_context(request, family, feature, listing=True)
        result = native_photos.listing(request, feature, context["action"], record_id=context["record_id"],
            patient_id=context["patient_id"], page=_int_parameter(request, "page", 1, 9999),
            page_size=_int_parameter(request, "page_size", 25, 50))
        return {"company": _company(request.empresa_erp), **result}
    patient_id = _workspace_query(request, {"q", "page", "page_size", "patient_id"})
    if family != "clinical" and patient_id is not None:
        raise ValueError("Unexpected patient context")
    result = module.listing(request, feature, q=_query(request), patient_id=patient_id,
        page=_int_parameter(request, "page", 1, 9999), page_size=_int_parameter(request, "page_size", 25, 50))
    return {"company": _company(request.empresa_erp), **result}


@endpoint("GET")
def workspace_detail(request, family, feature, record_id):
    if feature in _PHOTO_FEATURES:
        raise Http404
    patient_id = _workspace_query(request, {"patient_id"})
    if family != "clinical" and patient_id is not None:
        raise ValueError("Unexpected patient context")
    result = _workspace_module(family, feature).detail(request, feature, record_id, patient_id=patient_id)
    return {"company": _company(request.empresa_erp), "data": result}


def _workspace_photo_context(request, family, feature, *, listing=False):
    if feature not in _PHOTO_FEATURES:
        raise ValueError("Not a photo function")
    from .workspace_contract import scope
    patient_id = _workspace_query(request, {"action", "record_id", "patient_id"}
        | ({"page", "page_size"} if listing else {"photo_id"}))
    return scope(family, feature, request.GET.get("action", ""), _optional_inventory_id(request, "record_id"), patient_id)


@endpoint(("GET", "HEAD"), binary=True)
def workspace_photo_file(request, family, feature):
    _workspace_module(family, feature)
    context = _workspace_photo_context(request, family, feature)
    # The request action describes the closed record context, not write rights.
    native_photos._scope(feature, context["action"], context["record_id"], context["patient_id"])
    file = native_photos.file(request, feature, record_id=context["record_id"], patient_id=context["patient_id"],
        photo_id=_optional_inventory_id(request, "photo_id"))
    from clinica.mobile_annexes import respuesta_archivo_anexo_app
    response = respuesta_archivo_anexo_app(request, request.empresa_erp, file)
    if response.status_code in (200, 206):
        response["Content-Type"] = documents.native_mime_type(file.name)
        response["Content-Disposition"] = content_disposition_header(False, "foto" + PurePosixPath(file.name).suffix.lower())
    return response


@endpoint("GET", writing=True)
def workspace_form(request, family, feature):
    context = _workspace_write_context(request, family, feature)
    result = _workspace_module(family, feature).prepare(request, feature, context["action"],
        record_id=context["record_id"], patient_id=context["patient_id"])
    return {"company": _company(request.empresa_erp), "data": result}


@endpoint("GET", writing=True)
def workspace_options(request, family, feature):
    context = _workspace_write_context(request, family, feature, options=True)
    result = _workspace_module(family, feature).options(request, feature, context["action"],
        request.GET.get("field", ""), record_id=context["record_id"], patient_id=context["patient_id"],
        q=_query(request), page=_int_parameter(request, "page", 1, 9999), page_size=_int_parameter(request, "page_size", 25, 50))
    return {"company": _company(request.empresa_erp), **result}


@endpoint(("GET", "HEAD"), binary=True)
def workspace_document(request, family, feature, record_id):
    invoice_document = family == "operations" and feature == "invoices"
    patient_id = _workspace_query(request, {"patient_id", "kind"} if invoice_document else {"patient_id"})
    if family != "clinical" and patient_id is not None:
        raise ValueError("Unexpected patient context")
    module = _workspace_module(family, feature)
    if not hasattr(module, "document"):
        raise Http404("No document")
    if invoice_document:
        kind = request.GET.get("kind", "pdf")
        if kind not in {"pdf", "ticket"}:
            raise ValueError("Invalid invoice document kind")
        response = module.document(request, feature, record_id, patient_id=patient_id, kind=kind)
    else:
        response = module.document(request, feature, record_id, patient_id=patient_id)
    return _protected_document_response(request, response)


def _protected_document_response(request, response):
    # Original views may deny/redirect; never transport HTML or a web login as PDF.
    if (not isinstance(response, HttpResponseBase) or response.status_code != 200
            or response.get("Content-Type", "").split(";", 1)[0].lower() != "application/pdf"):
        if isinstance(response, HttpResponseBase) and response.status_code in {401, 403, 404}:
            raise PermissionDenied
        raise APIError("service_unavailable", "No se pudo preparar el documento autorizado.", 503)
    response["Content-Disposition"] = 'inline; filename="documento.pdf"'
    if request.method == "HEAD":
        response.content = b""
    return response


@endpoint("POST", writing=True)
def registration_link_create(request):
    return {"company": _company(request.empresa_erp),
            "data": registration_links.submit(request, _write_payload(request))}


@endpoint("GET", writing=True)
def appointment_form(request, appointment_id=None):
    return {"company": _company(request.empresa_erp), "data": appointment_writes.prepare(request, appointment_id=appointment_id)}


@endpoint("GET", writing=True)
def appointment_options(request):
    _workspace_query(request, {"field", "resource_id", "q", "page", "page_size"})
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


@endpoint("GET", writing=True)
def appointment_progress(request):
    _workspace_query(request, {"patient_id", "appointment_id"})
    patient_id = _optional_inventory_id(request, "patient_id")
    if patient_id is None:
        raise ValueError("Patient is required")
    result = appointment_writes.progress(request, patient_id,
        appointment_id=_optional_inventory_id(request, "appointment_id"))
    return {"company": _company(request.empresa_erp), **result}


@endpoint("GET")
def appointment_controls(request, kind):
    _workspace_query(request, {"date", "q", "page", "page_size"})
    result = linked_controls.listing(request, kind, date=request.GET.get("date"), q=_query(request),
        page=_int_parameter(request, "page", 1, 9999), page_size=_int_parameter(request, "page_size", 25, 50))
    return {"company": _company(request.empresa_erp), **result}


@endpoint("GET", writing=True)
def appointment_auxiliary_form(request, kind):
    _workspace_query(request, {"appointment_id"})
    return {"company": _company(request.empresa_erp), "data": appointment_auxiliaries.prepare(request, kind,
        appointment_id=_optional_inventory_id(request, "appointment_id"))}


@endpoint("POST", writing=True)
def appointment_auxiliary_save(request, kind):
    _workspace_query(request, {"appointment_id"})
    return {"company": _company(request.empresa_erp), "data": appointment_auxiliaries.submit(request, kind,
        _write_payload(request), appointment_id=_optional_inventory_id(request, "appointment_id"))}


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


@endpoint(("GET", "POST"))
def patient_recipes(request, patient_id):
    if request.method == "POST":
        return {"company": _company(request.empresa_erp), "data": recipes.submit(request, _write_payload(request), patient_id)}
    return {"company": _company(request.empresa_erp), **recipes.list_recipes(request, patient_id, q=_query(request),
        page=_int_parameter(request, "page", 1, 9999), page_size=_int_parameter(request, "page_size", 25, 50))}


@endpoint("GET", writing=True)
def recipe_form(request, patient_id):
    return {"company": _company(request.empresa_erp), "data": recipes.prepare(request, patient_id)}


@endpoint("GET", writing=True)
def recipe_options(request, patient_id):
    return {"company": _company(request.empresa_erp), **recipes.options(request, patient_id,
        request.GET.get("field", ""), q=_query(request), page=_int_parameter(request, "page", 1, 9999),
        page_size=_int_parameter(request, "page_size", 25, 50))}


@endpoint("GET", writing=True)
def recipe_template(request, patient_id, template_id):
    return {"company": _company(request.empresa_erp), **recipes.template_detail(request, patient_id, template_id)}


@endpoint("GET")
def recipe_detail(request, patient_id, recipe_id):
    return {"company": _company(request.empresa_erp), **recipes.detail(request, patient_id, recipe_id)}


@endpoint(("GET", "HEAD"), binary=True)
def recipe_pdf(request, patient_id, recipe_id):
    return recipes.pdf(request, patient_id, recipe_id)


@endpoint("GET")
def patient_documents(request, patient_id):
    return {"company": _company(request.empresa_erp), **documents.listing(request, patient_id,
        kind=request.GET.get("kind", "examen"), category=request.GET.get("category") or None, q=_query(request),
        page=_int_parameter(request, "page", 1, 9999), page_size=_int_parameter(request, "page_size", 25, 50))}


def _treatment_listing(request, patient_id=None):
    return {"company": _company(request.empresa_erp), **treatments.list_treatments(request,
        q=_query(request), state=request.GET.get("state", ""), page=_int_parameter(request, "page", 1, 9999),
        page_size=_int_parameter(request, "page_size", 25, 50), patient_id=patient_id)}


@endpoint("GET")
def clinical_treatments(request):
    return _treatment_listing(request)


@endpoint(("GET", "POST"))
def patient_treatments(request, patient_id):
    if request.method == "POST":
        return {"company": _company(request.empresa_erp), "data": treatments.submit(request, _write_payload(request), patient_id)}
    return _treatment_listing(request, patient_id)


@endpoint("GET")
def treatment_detail(request, treatment_id):
    return {"company": _company(request.empresa_erp), **treatments.treatment_detail(request, treatment_id)}


@endpoint("GET", writing=True)
def treatment_form(request, patient_id):
    return {"company": _company(request.empresa_erp), "data": treatments.prepare(request, patient_id)}


@endpoint("GET", writing=True)
def treatment_options(request, patient_id=None):
    return {"company": _company(request.empresa_erp), **treatments.options(request, request.GET.get("field", ""),
        q=_query(request), page=_int_parameter(request, "page", 1, 9999),
        page_size=_int_parameter(request, "page_size", 25, 50), patient_id=patient_id)}


@endpoint(("GET", "POST"))
def patient_plans(request, patient_id):
    if request.method == "POST":
        return {"company": _company(request.empresa_erp), "data": treatments.submit(request, _write_payload(request), patient_id, "plan")}
    return {"company": _company(request.empresa_erp), **treatments.list_plans(request, patient_id, q=_query(request),
        page=_int_parameter(request, "page", 1, 9999), page_size=_int_parameter(request, "page_size", 25, 50))}


@endpoint("GET", writing=True)
def plan_form(request, patient_id):
    return {"company": _company(request.empresa_erp), "data": treatments.prepare(request, patient_id, "plan")}


@endpoint("GET")
def plan_detail(request, patient_id, namespace, plan_id):
    return {"company": _company(request.empresa_erp), **treatments.plan_detail(request, patient_id, namespace, plan_id)}


def _optional_control_int(request, name, maximum=2**63 - 1):
    values = request.GET.getlist(name)
    if not values:
        return None
    raw = values[0]
    if (len(values) != 1 or not raw.isascii() or not raw.isdecimal()
            or len(raw) > 19 or raw.startswith("0") or not 0 < int(raw) <= maximum):
        raise ValueError("Invalid control selection")
    return int(raw)


def _control_selection(request, *, session_id=None, form=False):
    selected = _optional_control_int(request, "session_id")
    if selected is not None and (not form or session_id is not None) and selected != session_id:
        raise ValueError("Inconsistent session selection")
    return {"program_id": _optional_control_int(request, "program_id"),
            "session_id": session_id if session_id is not None else selected,
            "phase": _optional_control_int(request, "phase", 2),
            "number": _optional_control_int(request, "number")}


@endpoint("GET")
def clinical_controls(request, patient_id, kind):
    return {"company": _company(request.empresa_erp), **controls.listing(request, patient_id, kind,
        page=_int_parameter(request, "page", 1, 9999), page_size=_int_parameter(request, "page_size", 25, 50))}


@endpoint("GET")
def control_board(request, patient_id, kind, program_id):
    return {"company": _company(request.empresa_erp), **controls.board(request, patient_id, kind, program_id,
        phase=_optional_control_int(request, "phase", 2), page=_int_parameter(request, "page", 1, 9999),
        page_size=_int_parameter(request, "page_size", 25, 50))}


@endpoint("GET", writing=True)
def control_form(request, patient_id, kind):
    return {"company": _company(request.empresa_erp),
            "data": controls.prepare(request, patient_id, kind, **_control_selection(request, form=True))}


@endpoint("POST", writing=True)
def control_create(request, patient_id, kind):
    return {"company": _company(request.empresa_erp),
            "data": controls.submit(request, _write_payload(request), patient_id, kind, **_control_selection(request))}


@endpoint(("GET", "POST"))
def control_detail(request, patient_id, kind, session_id):
    if request.method == "POST":
        return {"company": _company(request.empresa_erp), "data": controls.submit(request,
            _write_payload(request), patient_id, kind, **_control_selection(request, session_id=session_id))}
    data = controls.detail(request, patient_id, kind, session_id)
    # This endpoint reads a selected-company clinical record, not a mirror.
    # Satellite-owned historical sessions must not acquire a new Hospital gate.
    data["linked_control"] = linked_controls.descriptor(request, patient_id, kind, session_id) if (
        data["appointment_linked"] and request.empresa_erp.slug == "hospital_mia") else None
    return {"company": _company(request.empresa_erp), "data": data}


@endpoint("GET", writing=True)
def linked_control_form(request, patient_id, kind, session_id):
    return {"company": _company(request.empresa_erp), "data": linked_controls.prepare(request, patient_id, kind, session_id)}


@endpoint("POST", writing=True)
def linked_control_save(request, patient_id, kind, session_id):
    return {"company": _company(request.empresa_erp),
            "data": linked_controls.submit(request, _write_payload(request), patient_id, kind, session_id)}


@endpoint("GET", writing=True)
def appointment_control_form(request, appointment_id, kind):
    _workspace_query(request, set())
    return {"company": _company(request.empresa_erp),
            "data": linked_controls.prepare_create(request, appointment_id, kind)}


@endpoint(("GET", "POST"))
def appointment_control(request, appointment_id, kind):
    _workspace_query(request, set())
    if request.method == "POST":
        return {"company": _company(request.empresa_erp),
                "data": linked_controls.submit_create(request, appointment_id, kind, _write_payload(request))}
    return {"company": _company(request.empresa_erp), "data": linked_controls.detail(request, appointment_id, kind)}


@endpoint("GET", writing=True)
def control_slot_form(request, patient_id, kind, program_id):
    return {"company": _company(request.empresa_erp), "data": controls.prepare_slot(request, patient_id, kind, program_id)}


@endpoint("POST", writing=True)
def control_slot_add(request, patient_id, kind, program_id):
    return {"company": _company(request.empresa_erp),
            "data": controls.submit_slot(request, _write_payload(request), patient_id, kind, program_id)}


@endpoint("GET", writing=True)
def document_creation_catalog(request, patient_id):
    return {"company": _company(request.empresa_erp), "data": documents.creation_catalog(request, patient_id)}


@endpoint("GET", writing=True)
def document_form(request, patient_id, kind):
    return {"company": _company(request.empresa_erp), "data": documents.prepare(request, patient_id, kind,
        category=request.GET.get("category") or None)}


@endpoint("POST", writing=True)
def document_create(request, patient_id, kind):
    payload, files = _multipart_payload(request)
    return {"company": _company(request.empresa_erp), "data": documents.submit(request, payload, files, patient_id, kind,
        category=request.GET.get("category") or None)}


@endpoint("GET")
def document_detail(request, patient_id, kind, document_id):
    return {"company": _company(request.empresa_erp), "data": documents.detail(request, patient_id, kind, document_id)}


@endpoint(("GET", "HEAD"), binary=True)
def document_file(request, patient_id, kind, document_id):
    from clinica.mobile_annexes import respuesta_archivo_anexo_app
    file = documents.file(request, patient_id, kind, document_id, part=request.GET.get("part", "archivo"))
    response = respuesta_archivo_anexo_app(request, request.empresa_erp, file)
    if response.status_code in (200, 206):
        response["Content-Type"] = documents.native_mime_type(file.name)
    return response


@endpoint("GET")
def clinical_manuals(request):
    return {"company": _company(request.empresa_erp), **documents.manuals(request, q=_query(request),
        page=_int_parameter(request, "page", 1, 9999), page_size=_int_parameter(request, "page_size", 25, 50))}


@endpoint("GET")
def clinical_manual(request, manual_id):
    return {"company": _company(request.empresa_erp), "data": documents.manual_detail(request, manual_id)}


@endpoint(("GET", "HEAD"), binary=True)
def clinical_manual_file(request, manual_id):
    from clinica.mobile_annexes import respuesta_archivo_anexo_app
    file = documents.manual_file(request, manual_id)
    return respuesta_archivo_anexo_app(request, request.empresa_erp, file)
