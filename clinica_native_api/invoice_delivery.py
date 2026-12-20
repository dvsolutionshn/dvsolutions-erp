"""Explicit original invoice delivery, with a committed no-auto-retry claim.

Cloud API uploads/messages are not transactional. An unknown claim is committed
before either provider call; it is never rolled back or rearmed by this adapter.
This prevents replay within the current native Session, not across new/expired
sessions or the original web app, and does not promise exactly-once delivery.
Each native Session retains at most 512 technical delivery claims. Terminal
sent/unknown claims are never evicted to rearm delivery; a full history fails
closed. This workday-sized storage bound grants no send permission or rate
override, and is separate from the generic mutation-form grant limit.
"""

import secrets
from dataclasses import dataclass

from django import forms
from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db import connection, transaction
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.crypto import constant_time_compare
from django.views.decorators.debug import sensitive_variables

from core.models import ConfiguracionAvanzadaEmpresa, Empresa
from core.read_only_permissions import rol_solo_lectura
from crm.models import ConfiguracionCRM
from crm.services import normalizar_telefono_hn
from facturacion import views as original
from facturacion.models import ConfiguracionFacturacionEmpresa, Factura, Producto, TipoImpuesto

from . import invoice_action_contract, invoices, mutations, operations, product_writes, queries, write_forms
from .errors import APIError


SESSION_KEY = "clinica_native_invoice_delivery"
MAX_CLAIMS = 512
TTL_SECONDS = 900


@dataclass
class _Context:
    company: Empresa
    invoice: Factura
    billing: ConfiguracionFacturacionEmpresa
    crm: ConfiguracionCRM
    phone: str
    route: str


def _id(value):
    return queries._positive_integer(value, maximum=2**63 - 1)


def _scope(invoice_id):
    return invoice_action_contract.scope(_id(invoice_id), "send")


def _route(request):
    if not (operations._base(request) and getattr(settings, "CLINICA_NATIVE_WRITES_ENABLED", False)
            and not rol_solo_lectura(request.user, request.empresa_erp, "facturacion")):
        return None
    # The original general and POS routes have different legacy permissions.
    # Neither a PDF/printing grant nor a cached capability authorizes sending.
    if operations._route(request, "1/enviar-whatsapp/", "POST"):
        return "general"
    if operations._route(request, "pos/facturas/1/enviar-whatsapp/", "POST"):
        return "pos"
    return None


def permissions(request):
    return {"invoice_send": bool(_route(request))}


@sensitive_variables()
def _context(request, invoice_id, *, lock=False):
    invoice_id = _id(invoice_id)
    route = _route(request)
    if not route:
        raise PermissionDenied("No tiene permiso para enviar facturas en la empresa activa.")
    company = request.empresa_erp
    if lock:
        if not connection.in_atomic_block:
            raise RuntimeError("Invoice delivery claim requires a transaction")
        # Original invoice writers lock Factura before accounting Empresa.
        # Delivery must not introduce a reverse Empresa -> Factura lock order.
        get_object_or_404(Factura.objects.select_for_update(), pk=invoice_id, empresa=company)
        # Keep the existing configuration present while the original local PDF
        # helper performs its historical get_or_create lookup.
    invoice = invoices._invoice(company, invoice_id)
    if invoice.estado == "borrador":
        raise APIError("delivery_unavailable", "Valida o emite la factura antes de enviarla por WhatsApp.", 409)
    billing_rows = ConfiguracionFacturacionEmpresa.objects.filter(empresa=company)
    advanced_rows = ConfiguracionAvanzadaEmpresa.objects.filter(empresa=company)
    crm_rows = ConfiguracionCRM.objects.filter(empresa=company)
    if lock:
        billing_rows, advanced_rows, crm_rows = (rows.select_for_update() for rows in
            (billing_rows, advanced_rows, crm_rows))
    billing, advanced, crm = billing_rows.first(), advanced_rows.first(), crm_rows.first()
    if billing is None or advanced is None:
        raise APIError("delivery_unavailable", "La configuración de facturación no está disponible.", 503)
    if not crm or not crm.whatsapp_activo or not (crm.whatsapp_token or "").strip() or not (crm.whatsapp_phone_number_id or "").strip():
        raise APIError("delivery_unavailable", "Activa y configura WhatsApp Cloud API en CRM antes de enviar facturas.", 409)
    phone = invoice.cliente.telefono_whatsapp or invoice.cliente.telefono or ""
    if not normalizar_telefono_hn(phone):
        raise APIError("delivery_unavailable", "El cliente no tiene telefono o WhatsApp registrado.", 409)
    return _Context(company, invoice, billing, crm, phone, route)


@sensitive_variables()
def _revision(request, context):
    digest, invoice, company = product_writes._digest, context.invoice, context.company
    return mutations.fingerprint({"company": digest(Empresa.objects.filter(pk=company.pk)),
        "actor": request.user.pk, "route": context.route,
        "invoice": digest(Factura.objects.filter(pk=invoice.pk, empresa=company)),
        "client": digest(type(invoice.cliente).objects.filter(pk=invoice.cliente_id, empresa=company)),
        "lines": digest(invoice.lineas.all()),
        "products": digest(Producto.objects.filter(pk__in=invoice.lineas.values("producto_id"))),
        "taxes": digest(TipoImpuesto.objects.filter(pk__in=invoice.lineas.values("impuesto_id"))),
        "billing": digest(ConfiguracionFacturacionEmpresa.objects.filter(empresa=company)),
        "advanced": digest(ConfiguracionAvanzadaEmpresa.objects.filter(empresa=company)),
        "crm": digest(ConfiguracionCRM.objects.filter(empresa=company))})


def _claims(data):
    claims = data.get(SESSION_KEY, [])
    if not isinstance(claims, list) or len(claims) > MAX_CLAIMS:
        raise APIError("delivery_unavailable", "No se pudo confirmar el historial de envío de esta sesión.", 503)
    for item in claims:
        if (not isinstance(item, dict) or set(item) != {"key", "scope", "revision", "expires", "status"}
                or not isinstance(item["key"], str) or not mutations.KEY_PATTERN.fullmatch(item["key"])
                or not isinstance(item["revision"], str) or len(item["revision"]) != 64
                or not isinstance(item["expires"], int) or isinstance(item["expires"], bool)
                or not isinstance(item["status"], str) or item["status"] not in {"ready", "unknown", "sent"}
                or not isinstance(item["scope"], dict) or set(item["scope"]) != {"invoice_id", "action", "payment_id"}
                or item["scope"]["action"] != "send" or item["scope"]["payment_id"] is not None
                or isinstance(item["scope"]["invoice_id"], bool) or not isinstance(item["scope"]["invoice_id"], int)
                or not 0 < item["scope"]["invoice_id"] <= 2**63 - 1):
            raise APIError("delivery_unavailable", "No se pudo confirmar el historial de envío de esta sesión.", 503)
    return claims


def _store(row, data, native, claims):
    data[SESSION_KEY] = claims
    row.session_data = native.encode(data)
    row.save(update_fields=["session_data"])
    native[SESSION_KEY] = claims


def _blocked(claim):
    if claim["status"] == "sent":
        raise APIError("delivery_sent", "Esta sesión ya confirmó el envío. No se enviará otra vez.", 409)
    if claim["status"] == "unknown":
        raise APIError("delivery_unknown", "No se pudo confirmar el envío. Verificá WhatsApp antes de decidir otro envío manual; no se reintentará automáticamente.", 409)


def status(request, invoice_id):
    """Current non-sending presentation; no provider details or new grants."""
    state = "unavailable"
    try:
        context = _context(request, invoice_id)
        native = getattr(request, "clinica_native_session", None)
        claims = _claims(native or {})
        state = next((claim["status"] for claim in claims
            if claim["scope"] == _scope(context.invoice.pk) and claim["status"] in {"sent", "unknown"}), "ready")
    except (APIError, PermissionDenied, Http404, ValueError):
        pass
    return {"status": state, "label": {"ready": "Listo para enviar por WhatsApp",
        "sent": "Envío confirmado en esta sesión", "unknown": "Envío sin confirmar; verificá WhatsApp antes de otro envío manual",
        "unavailable": "Envío por WhatsApp no disponible"}[state], "retry_allowed": False}


def available(request, invoice_id):
    return status(request, invoice_id)["status"] == "ready"


@sensitive_variables()
def prepare(request, invoice_id):
    scope = _scope(invoice_id)
    with transaction.atomic():
        row, data, native = mutations._locked_session(request)
        context = _context(request, scope["invoice_id"])
        claims = _claims(data)
        for claim in claims:
            if claim["scope"] == scope:
                _blocked(claim)
        now = int(timezone.now().timestamp())
        # Terminal claims are never dropped to make room for a fresh send.
        claims = [claim for claim in claims if claim["status"] != "ready"
            or (claim["expires"] > now and claim["scope"] != scope)]
        if len(claims) >= MAX_CLAIMS:
            raise APIError("delivery_capacity", "Esta sesión alcanzó su límite de envíos. Revisá los resultados antes de continuar.", 409)
        revision, key = _revision(request, context), secrets.token_hex(16)
        claims.append({"key": key, "scope": scope, "revision": revision,
            "expires": now + TTL_SECONDS, "status": "ready"})
        _store(row, data, native, claims)
    form = forms.Form(initial={"recipient": context.phone, "confirm": False})
    form.fields["recipient"] = forms.CharField(label="WhatsApp del cliente registrado", disabled=True)
    form.fields["confirm"] = forms.BooleanField(label="Confirmo el envío de esta factura al WhatsApp registrado")
    schema = write_forms.form_schema(form, [("Enviar factura por WhatsApp", ("recipient", "confirm"))],
        resource_id=context.invoice.pk, revision=revision, submission_key=key)
    schema.update(scope=scope, title="Enviar factura por WhatsApp", submit_label="Enviar por WhatsApp",
        delivery={"status": "ready", "retry_allowed": False},
        submit_confirmation={"always": True, "title": "Enviar factura por WhatsApp",
            "message": "Se enviará el PDF original al WhatsApp registrado del cliente. El envío no se puede deshacer ni se reintentará automáticamente.",
            "confirm_label": "Enviar por WhatsApp"})
    return schema


def _payload(payload):
    if (not isinstance(payload, dict) or set(payload) != {"fields", "revision", "submission_key"}
            or not isinstance(payload.get("fields"), dict) or set(payload["fields"]) != {"confirm"}
            or payload["fields"]["confirm"] is not True
            or not isinstance(payload.get("submission_key"), str) or not mutations.KEY_PATTERN.fullmatch(payload["submission_key"])
            or not isinstance(payload.get("revision"), str) or len(payload["revision"]) != 64):
        raise APIError("invalid_request", "Confirmá explícitamente el envío desde el formulario actual.")
    return payload["submission_key"], payload["revision"]


def _result(invoice_id, status):
    return {"id": invoice_id, "status": status, "sent": status == "sent", "retry_allowed": False}


@sensitive_variables()
def submit(request, invoice_id, payload):
    scope = _scope(invoice_id)
    key, supplied_revision = _payload(payload)
    # A containing transaction could roll back the claim AFTER a real send.
    # durable=True refuses that situation (including ATOMIC_REQUESTS).
    with transaction.atomic(durable=True):
        row, data, native = mutations._locked_session(request)
        claims = _claims(data)
        claim = next((item for item in claims if constant_time_compare(item["key"], key)), None)
        if (claim is None or claim["scope"] != scope
                or not constant_time_compare(claim["revision"], supplied_revision)):
            raise APIError("form_expired", "Volvé a abrir el formulario de envío.", 409)
        context = _context(request, scope["invoice_id"], lock=True)
        # Replays still reauthorize the tenant/device/original send permission.
        if claim["status"] in {"sent", "unknown"}:
            return _result(context.invoice.pk, claim["status"])
        if claim["expires"] <= timezone.now().timestamp():
            raise APIError("form_expired", "Volvé a abrir el formulario de envío.", 409)
        if not constant_time_compare(_revision(request, context), supplied_revision):
            raise APIError("revision_conflict", "La factura, el destinatario o la configuración cambió. Volvé a revisar el envío.", 409)
        template = original._resolver_plantilla_factura(context.billing, context.company)
        filename = original._nombre_factura_pdf(context.invoice)
        pdf_bytes = original._generar_factura_pdf_bytes(context.company, context.invoice, template)
        # Local rendering may read related data. Fail stale rather than send a
        # PDF whose underlying recipient/configuration changed during rendering.
        if not constant_time_compare(_revision(request, context), supplied_revision):
            raise APIError("revision_conflict", "La factura o su configuración cambió. Volvé a revisar el envío.", 409)
        claim["status"] = "unknown"
        _store(row, data, native, claims)
    try:
        original._enviar_documento_factura_whatsapp(context.company, context.invoice, context.crm,
            context.phone, filename, pdf_bytes)
    except Exception:
        # Never return/log provider errors: they may contain tokens, phone
        # numbers or a full provider response. Even upload failures stay unknown.
        return _result(context.invoice.pk, "unknown")
    try:
        with transaction.atomic(durable=True):
            row, data, native = mutations._locked_session(request)
            claims = _claims(data)
            claim = next((item for item in claims if item["key"] == key and item["scope"] == scope), None)
            if claim is None or claim["status"] != "unknown":
                return _result(context.invoice.pk, "unknown")
            claim["status"] = "sent"
            _store(row, data, native, claims)
    except Exception:
        # The provider already ran; failure to confirm its receipt must never
        # turn into an invitation to issue the same external command again.
        return _result(context.invoice.pk, "unknown")
    return _result(context.invoice.pk, "sent")
