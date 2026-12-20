"""Original preconsultation and internal-expense delivery primitives.

Only the dedicated clinical delivery claim engine may call ``perform``. No
invitation, link, configuration, audit/history row or PDF is created by a read.
Bearer links and effective recipients are transient RAM inputs, never receipts.
"""

from dataclasses import dataclass
import re
from urllib.parse import urlsplit

from django import forms
from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db import connection
from django.shortcuts import get_object_or_404
from django.urls import Resolver404, resolve, reverse
from django.utils.crypto import constant_time_compare
from django.utils.html import strip_tags
from django.views.decorators.debug import sensitive_variables

from clinica import views as original
from clinica import views_gastos_adicionales as expenses_original
from clinica.historia_completitud import historia_general_completada
from clinica.models import CitaClinica, GastoAdicional, Paciente, PreconsultaClinica
from clinica.tokens import hash_token_preconsulta
from core.clinical_permissions import pacientes_solo_tarjetas
from core.read_only_permissions import rol_solo_lectura
from crm.models import ConfiguracionCRM
from crm.services import normalizar_telefono_hn
from facturacion.models import ConfiguracionFacturacionEmpresa, Factura, Producto, TipoImpuesto

from . import clinical_expenses, clinical_workspace, mutations, product_writes, registration_links, workspace_contract
from .errors import APIError


_SCOPE_KEYS = {"kind", "patient_id", "record_id", "manual_ids", "channel"}
_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}\Z")


@dataclass
class Context:
    request: object
    scope: dict
    company: object
    patient: object
    record: object
    config: object
    recipient: str
    can_read_contact: bool
    can_read_name: bool
    origin: str = ""
    version: str = ""


def _unavailable(message="El envío no está disponible con la información actual."):
    return APIError("delivery_unavailable", message, 409)


def _scope(scope):
    if (not isinstance(scope, dict) or set(scope) != _SCOPE_KEYS
            or not isinstance(scope.get("kind"), str) or scope["kind"] not in {"preconsultation", "expense"}
            or not workspace_contract.positive_id(scope.get("patient_id"))
            or not workspace_contract.positive_id(scope.get("record_id"))
            or scope.get("manual_ids") != []
            or not isinstance(scope.get("channel"), str)
            or scope.get("channel") not in ({"whatsapp"} if scope.get("kind") == "preconsultation" else {"whatsapp", "correo"})):
        raise APIError("invalid_request", "El contexto del envío no es válido.")
    return dict(scope)


def _contact_read(request):
    user, company = request.user, request.empresa_erp
    return bool(not pacientes_solo_tarjetas(user, company) and (
        user.is_superuser or user.es_administrador_empresa
        or user.tiene_permiso_erp("puede_ver_datos_generales_paciente", company)))


def permissions(request):
    from . import preconsultations
    return {"clinical_delivery_preconsultation": bool(preconsultations._allowed(request)[1]),
        "clinical_delivery_expenses": bool(getattr(settings, "CLINICA_NATIVE_WRITES_ENABLED", False)
            and clinical_expenses.permissions(request)["clinical_expense_share"])}


def target(request, kind, record_id):
    """Resolve only a known expense's technical send target, not a directory."""
    if kind != "expense" or not workspace_contract.positive_id(record_id):
        raise APIError("invalid_request", "El contexto del documento no es válido.")
    clinical_expenses._check(request, "expenses", "share")
    record = clinical_expenses._record(request.empresa_erp, record_id)
    scope = {"kind": "expense", "patient_id": record.paciente_id, "record_id": record.pk,
             "manual_ids": [], "channel": "correo"}
    # The original email channel allows entering an override even when the
    # patient has no registered contact; no PDF/configuration is initialized.
    current = context(request, scope)
    return {"kind": "expense", "patient_id": current.patient.pk, "record_id": current.record.pk}


def _crm(company, *, lock=False, template=False):
    rows = ConfiguracionCRM.objects.filter(empresa=company)
    if lock:
        rows = rows.select_for_update()
    config = rows.first()
    if (not config or not config.whatsapp_activo
            or not (config.whatsapp_token or "").strip()
            or not (config.whatsapp_phone_number_id or "").strip()
            or (template and not (config.whatsapp_plantilla_preconsulta or "").strip())):
        raise _unavailable("Configure la integración original de WhatsApp en CRM antes de enviar.")
    return config


@sensitive_variables()
def context(request, scope, lock=False, replay=False):
    scope = _scope(scope)
    company = getattr(request, "empresa_erp", None)
    if not (getattr(settings, "CLINICA_NATIVE_WRITES_ENABLED", False)
            and company
            and not rol_solo_lectura(request.user, company, "clinica")):
        raise PermissionDenied("No tiene permiso para enviar documentos de esta empresa.")
    if lock and not connection.in_atomic_block:
        raise RuntimeError("Clinical delivery authorization lock requires a transaction")
    if scope["kind"] == "preconsultation":
        if not clinical_workspace._base(request):
            raise PermissionDenied("No tiene acceso al módulo clínico de esta empresa.")
    else:
        # Original GA middleware branches before the general clinical module
        # gate. Its own module and send privilege are sufficient.
        clinical_expenses._check(request, "expenses", "share")
    patients = Paciente.objects.filter(empresa=company)
    # Invitation generation already locks its patient before revoking rows.
    if lock and scope["kind"] == "preconsultation":
        patients = patients.select_for_update()
    patient = get_object_or_404(patients, pk=scope["patient_id"])
    if scope["kind"] == "preconsultation":
        rows = PreconsultaClinica.objects.filter(empresa=company, paciente=patient)
        if lock:
            rows = rows.select_for_update()
        record = get_object_or_404(rows, pk=scope["record_id"])
        delegated = (record.sin_datos_previos and record.tipo == "general"
                     and original._puede_enviar_enlace_delegado(request.user, company))
        if not (delegated or original._puede_enviar_preconsulta_heredada(request.user, company)):
            raise PermissionDenied("No tiene permiso para enviar este formulario.")
        if record.cita_id and not CitaClinica.objects.filter(pk=record.cita_id, empresa=company, paciente=patient).exists():
            raise PermissionDenied("El formulario contiene una cita ajena a su empresa o paciente.")
        if not replay and (not record.vigente or (
                record.tipo == "general" and historia_general_completada(company, patient))):
            raise _unavailable("El formulario ya no está vigente o su historia general ya fue completada.")
        config = _crm(company, lock=lock, template=True)
        recipient = patient.whatsapp or patient.telefono or ""
        if not normalizar_telefono_hn(recipient):
            raise _unavailable("El paciente no tiene WhatsApp o teléfono registrado.")
        origin = registration_links._canonical_origin()
    else:
        # This is the original send action, not a list/read/PDF privilege.
        record = clinical_expenses._record(company, scope["record_id"], patient, lock)
        recipient = ((patient.whatsapp or patient.telefono or "") if scope["channel"] == "whatsapp"
                     else (patient.correo or "")).strip()
        config = _crm(company, lock=lock) if scope["channel"] == "whatsapp" else None
        origin = ""
    contact_read = _contact_read(request)
    name_read = bool(scope["kind"] == "preconsultation" or contact_read
        or request.user.tiene_permiso_erp("puede_ver_gastos_adicionales", company)
        or request.user.tiene_permiso_erp("puede_ver_pacientes", company))
    current = Context(request, scope, company, patient, record, config, recipient, contact_read, name_read, origin)
    current.version = _fingerprint(request, current)
    return current


@sensitive_variables()
def _fingerprint(request, current):
    digest, company, patient, record = product_writes._digest, current.company, current.patient, current.record
    common = {"scope": current.scope, "actor": request.user.pk,
        "company": digest(type(company).objects.filter(pk=company.pk)),
        "patient": digest(Paciente.objects.filter(pk=patient.pk, empresa=company),
                          ("id", "empresa_id", "nombre", "primer_nombre", "correo", "whatsapp", "telefono", "identidad", "expediente_codigo")),
        "crm": digest(ConfiguracionCRM.objects.filter(empresa=company)) if current.config else None,
        "contact_read": current.can_read_contact, "name_read": current.can_read_name}
    if current.scope["kind"] == "preconsultation":
        common.update({"record": digest(PreconsultaClinica.objects.filter(pk=record.pk, empresa=company),
            ("id", "empresa_id", "paciente_id", "cita_id", "tipo", "sin_datos_previos", "token_hash", "estado", "fecha_expiracion")),
            "origin": current.origin,
            "completed_general": historia_general_completada(company, patient)})
    else:
        common.update({"record": digest(GastoAdicional.objects.filter(pk=record.pk, empresa=company)),
            "lines": digest(record.lineas.all()),
            # The original PDF's informational tax breakdown reads the current
            # product/tax settings, not only historical expense-line totals.
            "products": digest(Producto.objects.filter(pk__in=record.lineas.values("producto_id"))),
            "taxes": digest(TipoImpuesto.objects.filter(pk__in=record.lineas.values("producto__impuesto_predeterminado_id"))),
            "invoice_label": digest(Factura.objects.filter(pk=record.factura_id, empresa=company), ("id", "numero_factura", "estado")),
            "converted_by": digest(type(request.user).objects.filter(pk=record.convertido_por_id), ("id", "username", "first_name", "last_name")),
            "billing": digest(ConfiguracionFacturacionEmpresa.objects.filter(empresa=company)),
            "mail": {name: getattr(settings, name, None) for name in ("EMAIL_BACKEND", "DEFAULT_FROM_EMAIL",
                "EMAIL_HOST", "EMAIL_PORT", "EMAIL_USE_TLS", "EMAIL_USE_SSL", "EMAIL_HOST_USER")}})
    return mutations.fingerprint(common)


def revision(request, current):
    # Preserve the authorized snapshot across the intent commit. Re-querying
    # both old and fresh contexts here would hide concurrent source changes.
    return current.version


def form(current):
    result = forms.Form(initial={"confirm": False})
    if current.scope["kind"] == "preconsultation":
        result.fields["enlace_publico"] = forms.CharField(label="Enlace seguro recién generado", max_length=2048,
            widget=forms.HiddenInput(), help_text="Se usa sólo el enlace generado en esta pantalla; no se crea ni reemplaza otro.")
    elif current.scope["channel"] == "correo":
        result.fields["email"] = forms.EmailField(label="Correo destinatario", required=False, max_length=254,
            initial=current.recipient if current.can_read_contact else "",
            help_text="Deje vacío para usar el correo registrado del paciente.")
    else:
        result.fields["telefono"] = forms.CharField(label="WhatsApp destinatario", required=False, max_length=80,
            initial=current.recipient if current.can_read_contact else "",
            help_text="Deje vacío para usar el WhatsApp o teléfono registrado del paciente.")
    result.fields["confirm"] = forms.BooleanField(label="Confirmo el destinatario y el envío", required=True)
    return result


def _masked(value, channel):
    if not value:
        return "No registrado"
    if channel == "correo":
        local, separator, domain = value.partition("@")
        return (local[:1] + "***@" + domain[:1] + "***") if separator else "***"
    digits = normalizar_telefono_hn(value)
    return "***" + digits[-4:] if digits else "***"


def describe(current, prepared=None):
    overridden = bool(prepared and prepared.get("recipient_overridden"))
    recipient = prepared["recipient"] if prepared else current.recipient
    masked = not (current.can_read_contact or overridden)
    if current.scope["kind"] == "preconsultation":
        title = "Enviar formulario de historia clínica"
        documents = [{"key": f"preconsultation:{current.record.pk}", "label": current.record.get_tipo_display()}]
        warning = "Se enviará el enlace existente. No se genera otro enlace ni se revoca un formulario anterior."
    else:
        title = "Enviar gastos adicionales"
        documents = [{"key": f"expense:{current.record.pk}:pdf", "label": f"{current.record.numero}.pdf"}]
        warning = "Documento clínico interno no fiscal. Revise el destinatario antes de confirmar."
    return {"title": title, "patient": {"id": current.patient.pk, "name": strip_tags(current.patient.nombre) if current.can_read_name else "Paciente"},
        "recipient": {"display": _masked(recipient, current.scope["channel"]) if masked else (recipient or "No registrado"), "masked": masked},
        "documents": documents, "warning": warning}


@sensitive_variables()
def _link(current, value):
    if not isinstance(value, str) or not value or len(value) > 2048 or value != value.strip():
        raise APIError("invalid_request", "Usá el enlace seguro recién generado en esta pantalla.")
    try:
        parsed = urlsplit(value)
        destination = resolve(parsed.path)
        token = destination.kwargs.get("token", "")
        if (destination.url_name != "clinica_preconsulta_publica" or not isinstance(token, str)
                or not _TOKEN.fullmatch(token) or parsed.query or parsed.fragment
                or value != f"{current.origin}{reverse('clinica_preconsulta_publica', args=[token])}"
                or not current.record.vigente
                or not constant_time_compare(hash_token_preconsulta(token), current.record.token_hash)):
            raise ValueError("Invalid invitation")
    except (ValueError, Resolver404):
        raise APIError("invalid_request", "El enlace no corresponde a este formulario vigente.") from None
    return f"{current.origin}{reverse('clinica_preconsulta_publica', args=[token])}"


@sensitive_variables()
def validate_fields(current, fields):
    name = "enlace_publico" if current.scope["kind"] == "preconsultation" else (
        "email" if current.scope["channel"] == "correo" else "telefono")
    if (not isinstance(fields, dict) or set(fields) not in ({name}, {name, "confirm"})
            or ("confirm" in fields and not isinstance(fields["confirm"], bool))
            or not isinstance(fields.get(name), str)):
        raise APIError("invalid_request", "Revise los datos del envío.")
    if name == "enlace_publico":
        return {"enlace_publico": _link(current, fields[name]), "recipient": current.recipient, "recipient_overridden": False}
    raw_input = fields[name]
    raw = raw_input.strip()
    if len(raw) > (254 if name == "email" else 80):
        raise APIError("invalid_request", "El destinatario no es válido.")
    # Preserve the original POST fallback: an actually empty override uses
    # the registered contact; whitespace alone is not an implicit send there.
    recipient = (raw_input or current.recipient).strip()
    if name == "email":
        field = forms.EmailField(max_length=254)
        try:
            recipient = field.clean(recipient)
        except forms.ValidationError:
            raise APIError("invalid_request", "Indique un correo válido o agréguelo en la ficha del paciente.") from None
    else:
        recipient = normalizar_telefono_hn(recipient)
        if not recipient or not recipient.isascii() or not recipient.isdecimal() or not 8 <= len(recipient) <= 15:
            raise APIError("invalid_request", "Indique un teléfono válido para WhatsApp.")
    return {"recipient": recipient, "recipient_overridden": bool(raw_input and raw != current.recipient)}


@sensitive_variables()
def perform(current, prepared):
    if connection.in_atomic_block:
        raise RuntimeError("Provider transport must run after the durable delivery claim commits")
    # Recheck the original invitation and authorization after the intent commit.
    # A concurrent expiry/revocation or contact/config change must not send an
    # obsolete link. Its already-committed claim remains conservatively unknown.
    fresh = context(current.request, current.scope)
    if revision(current.request, fresh) != revision(current.request, current):
        raise _unavailable("La información del envío cambió antes de contactar al proveedor.")
    key = describe(fresh, prepared)["documents"][0]["key"]
    if fresh.scope["kind"] == "preconsultation":
        link = _link(fresh, prepared["enlace_publico"])
        original.enviar_plantilla_preconsulta_whatsapp(fresh.config, fresh.recipient,
            paciente=fresh.patient.nombre, tipo_preconsulta=fresh.record.get_tipo_display(), enlace=link)
    elif fresh.scope["channel"] == "correo":
        expenses_original._enviar_gasto_adicional_correo(fresh.company, fresh.record, prepared["recipient"])
    else:
        expenses_original._enviar_gasto_adicional_whatsapp(fresh.company, fresh.record, fresh.config, prepared["recipient"])
    return {"status": "sent", "accepted_count": 1, "items": [{"key": key, "status": "sent"}]}
