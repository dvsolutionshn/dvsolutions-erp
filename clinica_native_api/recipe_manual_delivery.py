"""Original recipe/manual deliveries behind the durable native claim protocol.

No GET initializes configuration/history or sends. The caller commits its
unknown claim before perform(), which invokes the same original web helpers.
"""
from dataclasses import dataclass
from pathlib import PurePosixPath
from types import SimpleNamespace

from django import forms
from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db import connection
from django.db.models import Exists, OuterRef
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.utils.html import strip_tags
from django.views.decorators.debug import sensitive_variables

from clinica import views as original
from clinica.mobile_patients import permiso_pacientes_app
from clinica.models import EnvioManualPDF, ManualReceta, Paciente, ProfesionalSalud, RecetaMedica
from core.access import interfaz_clinica_activa, manuales_pdf_habilitados, permiso_clinica_desde_ruta
from core.audit_context import audit_scope
from core.clinical_permissions import datos_paciente_limitados, pacientes_solo_tarjetas, permiso_clinica_granular, rol_acciones_v3, rol_clinico_granular, rol_clinico_v2
from core.read_only_permissions import rol_solo_lectura
from crm.models import ConfiguracionCRM
from core.phone_prefixes import apply_phone_prefix
from facturacion.models import Cliente

from . import documents, mutations, product_writes, queries, recipes, registration_links
from .auth import ALLOWED_COMPANIES
from .errors import APIError


KINDS = frozenset({"recipe", "manuals"})
CHANNELS = frozenset({"whatsapp", "correo", "whatsapp_manual"})
MAX_DOCUMENTS = 80


def _base(request, *, write=True):
    user, company = getattr(request, "user", None), getattr(request, "empresa_erp", None)
    return bool(user and getattr(user, "is_authenticated", False) and user.is_active
        and not getattr(user, "retirado_control", False) and company and company.slug in ALLOWED_COMPANIES
        and company.activa and interfaz_clinica_activa(company) and user.puede_acceder_empresa(company)
        and (user.is_superuser or company.licencia_operativa) and company.tiene_modulo_activo("clinica_medica")
        and (not write or getattr(settings, "CLINICA_NATIVE_WRITES_ENABLED", False)
            and not rol_solo_lectura(user, company, "clinica")))


def _route(request, kind, *, read=False):
    company, user = request.empresa_erp, request.user
    path = "manuales-pdf/" if read else "pacientes/1/recetas/1/enviar-whatsapp/" if kind == "recipe" else "manuales-pdf/enviar/"
    method = "GET" if read else "POST"
    if user.is_superuser or user.es_administrador_empresa:
        return True
    role = rol_clinico_granular(user, company)
    permission = (permiso_clinica_granular(path, method, v2=bool(rol_clinico_v2(user, company)),
        v3=bool(rol_acciones_v3(user, company))) if role else permiso_clinica_desde_ruta(path, method))
    # The original middleware treats an unmapped legacy route as no additional
    # door, not a denial. The original explicit send/read guard still applies.
    return bool(permission != "__denegar__" and (not permission or user.tiene_permiso_erp(permission, company)))


def permissions(request):
    history_allowed = _history_allowed(request)
    if not _base(request):
        return {"clinical_delivery_recipe": False, "clinical_delivery_manuals": False,
            "clinical_delivery_manuals_history": history_allowed}
    company = request.empresa_erp
    return {"clinical_delivery_recipe": bool(not pacientes_solo_tarjetas(request.user, company)
        and _route(request, "recipe") and permiso_pacientes_app(request, company,
            "puede_enviar_recetas", "puede_expediente_clinico")),
        "clinical_delivery_manuals": bool(_route(request, "manuals") and manuales_pdf_habilitados(company)
            and original._puede_enviar_manuales_receta(request.user, company)),
        "clinical_delivery_manuals_history": history_allowed}


def _history_allowed(request):
    return bool(_base(request, write=False) and manuales_pdf_habilitados(request.empresa_erp)
        and _route(request, "manuals", read=True)
        and original._puede_consultar_manual_receta(request.user, request.empresa_erp))


def _scope(scope):
    if not isinstance(scope, dict) or set(scope) != {"kind", "patient_id", "record_id", "manual_ids", "channel"}:
        raise APIError("invalid_request", "El contexto de envío no es válido.")
    positive = lambda value: isinstance(value, int) and not isinstance(value, bool) and 0 < value <= 2**63 - 1
    kind, channel, ids = scope.get("kind"), scope.get("channel"), scope.get("manual_ids")
    if (not isinstance(kind, str) or kind not in KINDS or not isinstance(channel, str) or channel not in CHANNELS
            or not positive(scope.get("patient_id")) or not isinstance(ids, list)
            or len(ids) > MAX_DOCUMENTS or any(not positive(pk) for pk in ids) or sorted(set(ids)) != ids
            or (kind == "recipe" and (not positive(scope.get("record_id")) or ids or channel == "whatsapp_manual"))
            or (kind == "manuals" and (scope.get("record_id") is not None or not ids))):
        raise APIError("invalid_request", "La selección de documentos o canal no es válida.")
    return dict(scope)


@dataclass
class Context:
    request: object
    scope: dict
    company: object
    patient: object
    record: object
    manuals: list
    recipient: str
    masked: bool
    show_patient: bool
    crm: object
    origin: str = ""
    version: str = ""


def _file_state(manual, company):
    field = manual.archivo
    if not field or PurePosixPath(field.name).suffix.lower() != ".pdf":
        raise APIError("delivery_unavailable", "Un manual no tiene un PDF disponible.", 409)
    documents._safe_path(field, f"clinica/manuales_recetas/empresa_{company.pk}/")
    try:
        size = field.size
        if size <= 0 or size > documents.MAX_READ_BYTES:
            raise APIError("delivery_unavailable", "Un PDF supera la capacidad de envío nativa.", 409)
        try:
            modified = field.storage.get_modified_time(field.name).isoformat()
        except (NotImplementedError, AttributeError):
            modified = None
    except (OSError, ValueError):
        raise APIError("delivery_unavailable", "Un manual no tiene un PDF disponible.", 409)
    return {"name": field.name, "size": size, "modified": modified}


@sensitive_variables()
def context(request, scope, lock=False, replay=False):
    scope = _scope(scope)
    if not permissions(request)["clinical_delivery_recipe" if scope["kind"] == "recipe" else "clinical_delivery_manuals"]:
        raise PermissionDenied("No tiene permiso para enviar estos documentos en la empresa activa.")
    if lock and not connection.in_atomic_block:
        raise RuntimeError("Clinical delivery authorization requires its claim transaction")
    company = request.empresa_erp
    patients = Paciente.objects.filter(empresa=company)
    if scope["kind"] == "manuals":
        patients = patients.filter(activo=True)
    if lock:
        patients = patients.select_for_update(no_key=True)
    patient = get_object_or_404(patients, pk=scope["patient_id"])
    if patient.cliente_id and not Cliente.objects.filter(empresa=company, pk=patient.cliente_id).exists():
        raise PermissionDenied("El paciente contiene una relación incompatible con la empresa.")
    record = None
    if scope["kind"] == "recipe":
        rows = recipes._safe_recipes(company, patient)
        if lock:
            rows = rows.select_for_update(no_key=True)
        record = get_object_or_404(rows, pk=scope["record_id"])
        manuals = list(record.manuales.order_by("titulo", "pk"))
    else:
        rows = ManualReceta.objects.filter(empresa=company, activo=True, pk__in=scope["manual_ids"]).order_by("titulo", "pk")
        if lock:
            rows = rows.select_for_update(no_key=True)
        manuals = list(rows)
        if len(manuals) != len(scope["manual_ids"]):
            raise Http404
    if len(manuals) > MAX_DOCUMENTS:
        raise APIError("delivery_unavailable", "El lote supera la capacidad nativa; no se omitió ningún documento.", 409)
    for manual in manuals:
        _file_state(manual, company)
    contact_restricted = datos_paciente_limitados(request.user, company)
    show_patient = bool(scope["kind"] == "recipe" or permiso_pacientes_app(request, company, "puede_ver_pacientes", "puede_pacientes")
        or permiso_pacientes_app(request, company, "puede_ver_datos_generales_paciente", "puede_pacientes"))
    masked = bool(contact_restricted or not show_patient)
    crm = ConfiguracionCRM.objects.filter(empresa=company).first()
    if scope["channel"] == "correo":
        recipient = (patient.correo or "").strip() if scope["kind"] == "manuals" else patient.correo or ""
        if not recipient:
            raise APIError("delivery_unavailable", "El paciente no tiene correo registrado.", 409)
    elif scope["channel"] == "whatsapp_manual" and contact_restricted:
        recipient = ""
    else:
        phone = patient.whatsapp or patient.telefono or ""
        recipient = apply_phone_prefix(phone, patient.prefijo_telefono) if scope["kind"] == "manuals" else phone
        if not recipient:
            raise APIError("delivery_unavailable", "El paciente no tiene teléfono o WhatsApp registrado.", 409)
    if scope["channel"] == "whatsapp" and (crm is None or not crm.whatsapp_activo
            or not (crm.whatsapp_token or "").strip() or not (crm.whatsapp_phone_number_id or "").strip()):
        raise APIError("delivery_unavailable", "WhatsApp Cloud API no está configurado para esta empresa.", 409)
    origin = ""
    if scope["channel"] == "whatsapp_manual":
        try:
            origin = registration_links._canonical_origin()
        except APIError as error:
            if error.code != "registration_origin_unavailable":
                raise
            raise APIError("delivery_unavailable", "El origen seguro para preparar enlaces no está configurado.", 409) from None
    result = Context(request, scope, company, patient, record, manuals, recipient, bool(masked), show_patient, crm, origin)
    result.version = _revision_value(request, result)
    return result


@sensitive_variables()
def _revision_value(request, current):
    digest = product_writes._digest
    record = current.record
    return mutations.fingerprint({"scope": current.scope, "actor": request.user.pk,
        "company": digest(type(current.company).objects.filter(pk=current.company.pk)),
        "patient": digest(Paciente.objects.filter(empresa=current.company, pk=current.patient.pk)),
        "recipe": digest(RecetaMedica.objects.filter(pk=record.pk)) if record else None,
        "professional": digest(ProfesionalSalud.objects.filter(empresa=current.company, pk=record.profesional_id)) if record else None,
        "author": digest(type(request.user).objects.filter(pk=record.creada_por_id),
            ("id", "username", "first_name", "last_name")) if record else None,
        "lines": digest(record.detalles_medicamentos.all()) if record else [],
        "products": digest(record.productos.all()) if record else [],
        "manuals": digest(ManualReceta.objects.filter(empresa=current.company, pk__in=[item.pk for item in current.manuals])),
        "files": [_file_state(item, current.company) for item in current.manuals],
        "crm": digest(ConfiguracionCRM.objects.filter(empresa=current.company)), "permissions": permissions(request),
        "recipient": current.recipient, "origin": current.origin,
        "mail": {name: getattr(settings, name, None) for name in ("EMAIL_BACKEND", "DEFAULT_FROM_EMAIL",
            "EMAIL_HOST", "EMAIL_PORT", "EMAIL_USE_TLS", "EMAIL_USE_SSL", "EMAIL_HOST_USER")}})


def revision(request, current):
    return current.version


def form(current):
    result = forms.Form()
    result.fields["confirm"] = forms.BooleanField(label="Confirmo el canal, destinatario y documentos de este envío")
    return result


def describe(current, prepared=None):
    items = ([{"key": f"recipe:{current.record.pk}", "label": "Receta médica"}] if current.record else [])
    items += [{"key": f"manual:{item.pk}", "label": strip_tags(item.titulo)} for item in current.manuals]
    display = ("Correo registrado del paciente" if current.scope["channel"] == "correo" else "WhatsApp registrado del paciente") if current.masked else current.recipient
    return {"title": "Enviar receta y manuales" if current.record else "Enviar manuales PDF",
        "patient": {"id": current.patient.pk, "name": strip_tags(current.patient.nombre) if current.show_patient else "Paciente seleccionado"},
        "recipient": {"display": display, "masked": current.masked}, "documents": items,
        "warning": "Se utilizará el proceso original. No se reintentará automáticamente ni se confirma la entrega al paciente."
            if current.scope["channel"] != "whatsapp_manual" else "Se prepararán enlaces firmados para copiar expresamente; esto no confirma un envío ni entrega."}


def validate_fields(current, fields):
    if (not isinstance(fields, dict) or set(fields) - {"confirm"}
            or "confirm" in fields and not isinstance(fields["confirm"], bool)):
        raise APIError("invalid_request", "Confirmá explícitamente el envío desde el formulario actual.")
    return {"recipient": current.recipient}


@sensitive_variables()
def perform(current, prepared):
    if connection.in_atomic_block:
        raise RuntimeError("Provider transport must run after the durable delivery claim commits")
    fresh = context(current.request, current.scope)
    if revision(current.request, fresh) != revision(current.request, current):
        raise APIError("delivery_unavailable", "La información del envío cambió antes de contactar al proveedor.", 409)
    current = fresh
    if prepared != {"recipient": current.recipient}:
        raise APIError("invalid_request", "El destinatario no coincide con el formulario confirmado.")
    keys = [item["key"] for item in describe(current)["documents"]]
    accepted = []
    status, extra = "unknown", {}
    try:
        with audit_scope(user=current.request.user, reason="Envío clínico nativo confirmado"):
            if current.record:
                if current.scope["channel"] == "correo":
                    if original._enviar_receta_correo_original(current.company, current.patient, current.record) != 1:
                        raise APIError("delivery_unavailable", "No fue posible confirmar la aceptación del correo.", 409)
                    accepted = list(keys)
                else:
                    original._enviar_receta_whatsapp_original(current.company, current.patient, current.record,
                        current.crm, current.recipient, on_accepted=lambda: accepted.append(keys[len(accepted)]))
                status = "sent"
            else:
                link_request = (SimpleNamespace(build_absolute_uri=lambda path: current.origin + path)
                    if current.scope["channel"] == "whatsapp_manual" else current.request)
                result = original._procesar_envio_manuales_pdf_original(link_request, current.company, current.patient,
                    current.manuals, current.request.user, current.scope["channel"], current.recipient,
                    on_accepted=lambda: accepted.append(keys[len(accepted)]), log_errors=False,
                    require_confirmation=True,
                    generic_error_detail="No fue posible confirmar el envío de todos los documentos; revisá el resultado antes de intentar otro envío.")
                state = result["envio"].estado
                if state == EnvioManualPDF.ESTADO_PREPARADO:
                    status, extra = "prepared", {"prepared_text": result["texto"]}
                elif state == EnvioManualPDF.ESTADO_ENVIADO:
                    status, accepted = "sent", list(keys)
                elif result["enviados"]:
                    status, accepted = "partial", keys[:result["enviados"]]
    except Exception:
        status = "partial" if accepted else "unknown"
    return {"status": status, "accepted_count": len(accepted),
        "items": [{"key": key, "status": "prepared" if status == "prepared" else "sent" if key in accepted else "unknown"} for key in keys], **extra}


def choices(request, kind, field, patient_id=None, q="", page=1, page_size=25):
    if not isinstance(kind, str) or kind not in KINDS or not permissions(request)["clinical_delivery_recipe" if kind == "recipe" else "clinical_delivery_manuals"]:
        raise PermissionDenied("No tiene permiso para seleccionar estos documentos.")
    company = request.empresa_erp
    q, page, page_size = queries._parameters(q, page, page_size)
    if field == "patient":
        if not permiso_pacientes_app(request, company, "puede_ver_pacientes", "puede_pacientes"):
            raise PermissionDenied("El permiso de envío no concede un directorio de pacientes.")
        rows = Paciente.objects.filter(empresa=company, activo=True).order_by("nombre", "pk")
        if q:
            rows = rows.filter(nombre__icontains=q)
        label = lambda row: row.nombre
    elif field == "document" and kind == "manuals":
        rows = ManualReceta.objects.filter(empresa=company, activo=True).order_by("titulo", "pk")
        if q:
            rows = rows.filter(titulo__icontains=q)
        label = lambda row: row.titulo
    elif field == "document" and kind == "recipe":
        if not recipes.permissions(request)["recipes_read"]:
            raise PermissionDenied("El permiso de envío no concede un listado de recetas.")
        patient = get_object_or_404(Paciente, empresa=company, pk=queries._positive_integer(patient_id, maximum=2**63 - 1))
        rows = recipes._safe_recipes(company, patient).order_by("-fecha", "-pk")
        label = lambda row: f"Receta {row.fecha.isoformat()}"
    else:
        raise APIError("invalid_request", "El selector no está disponible.")
    total, start = rows.count(), (page - 1) * page_size
    selected = list(rows[start:start + page_size + 1])
    more = len(selected) > page_size
    return {"data": {"kind": kind, "field": field, "items": [{"id": row.pk, "label": strip_tags(label(row))} for row in selected[:page_size]]},
        "meta": {"page": page, "page_size": page_size, "total": total, "has_more": more, "next_page": page + 1 if more else None}}


options = choices


def history(request, patient_id=None, page=1, page_size=25):
    """Original manual-reader history, without recipient/provider/private URLs."""
    if not _history_allowed(request):
        raise PermissionDenied("No tiene permiso para consultar el historial de manuales.")
    company = request.empresa_erp
    _, page, page_size = queries._parameters("", page, page_size)
    own_manuals = ManualReceta.objects.filter(empresa=company).values("pk")
    invalid = EnvioManualPDF.manuales.through.objects.filter(enviomanualpdf_id=OuterRef("pk")).exclude(manualreceta_id__in=own_manuals)
    rows = (EnvioManualPDF.objects.filter(empresa=company, paciente__empresa=company)
        .alias(_foreign_manual=Exists(invalid)).filter(_foreign_manual=False)
        .prefetch_related("manuales").order_by("-fecha_envio", "-pk"))
    if patient_id is not None:
        patient = get_object_or_404(Paciente, empresa=company,
            pk=queries._positive_integer(patient_id, maximum=2**63 - 1))
        rows = rows.filter(paciente=patient)
    total, start = rows.count(), (page - 1) * page_size
    selected = list(rows[start:start + page_size + 1])
    items = []
    for row in selected[:page_size]:
        manuals = list(row.manuales.all())
        if len(manuals) > MAX_DOCUMENTS:
            raise APIError("delivery_unavailable", "Un envío histórico supera la capacidad nativa; no se omitieron documentos.", 409)
        items.append({"id": row.pk, "date": row.fecha_envio.isoformat(), "channel": row.canal,
            "state": row.estado, "documents": [{"key": f"manual:{item.pk}", "label": strip_tags(item.titulo)} for item in manuals]})
    more = len(selected) > page_size
    return {"data": {"items": items}, "meta": {"page": page, "page_size": page_size,
        "total": total, "has_more": more, "next_page": page + 1 if more else None}}
