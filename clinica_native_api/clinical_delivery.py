"""Durable technical claims around original clinical send adapters.

No provider is invoked while a database transaction is held. Terminal claims
are never evicted/rearmed; recipients, tokens, links, PDFs and provider bodies
are never retained by this engine. This is session-bound replay protection,
not a permanent or cross-device exactly-once delivery guarantee.
"""
import re
import secrets
from importlib import import_module

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from django.utils.crypto import constant_time_compare
from django.utils.html import strip_tags
from django.views.decorators.debug import sensitive_variables

from . import auth, delivery_contract as contract, mutations
from .errors import APIError

SESSION_KEY = "clinica_native_clinical_delivery"
MAX_CLAIMS = 512
TTL_SECONDS = 900
_DIGEST = re.compile(r"[a-f0-9]{64}\Z")


def adapter(kind):
    if kind not in contract.CHANNELS:
        raise APIError("invalid_request", "El tipo de envío no está disponible.")
    return import_module("clinica_native_api." + (
        "recipe_manual_delivery" if kind in {"recipe", "manuals"} else "clinical_delivery_documents"))


def permissions(request):
    return {**adapter("recipe").permissions(request), **adapter("expense").permissions(request)}


def _claims(data):
    claims = data.get(SESSION_KEY, [])
    allowed = {"key", "scope", "revision", "expires", "status", "field_hash", "payload_hash", "result"}
    if not isinstance(claims, list) or len(claims) > MAX_CLAIMS:
        raise APIError("delivery_unavailable", "El historial técnico requiere revisión.", 503)
    for claim in claims:
        if (not isinstance(claim, dict) or set(claim) - allowed
                or not isinstance(claim.get("key"), str) or not mutations.KEY_PATTERN.fullmatch(claim["key"])
                or not isinstance(claim.get("revision"), str) or not _DIGEST.fullmatch(claim["revision"])
                or not isinstance(claim.get("expires"), int) or isinstance(claim["expires"], bool)
                or not isinstance(claim.get("status"), str) or claim["status"] not in {"ready", *contract.STATUSES}):
            raise APIError("delivery_unavailable", "El historial técnico requiere revisión.", 503)
        contract.validate(claim.get("scope"))
        for name in ("field_hash", "payload_hash"):
            if name in claim and (not isinstance(claim[name], str) or not _DIGEST.fullmatch(claim[name])):
                raise APIError("delivery_unavailable", "El historial técnico requiere revisión.", 503)
        if claim["status"] != "ready":
            if "payload_hash" not in claim or "result" not in claim:
                raise APIError("delivery_unavailable", "El historial técnico requiere revisión.", 503)
            value = contract.result(claim["scope"], claim["result"], prepared_text=False)
            if value["status"] != claim["status"] or "prepared_text" in claim["result"]:
                raise APIError("delivery_unavailable", "El historial técnico requiere revisión.", 503)
    if len({item["key"] for item in claims}) != len(claims):
        raise APIError("delivery_unavailable", "El historial técnico requiere revisión.", 503)
    return claims


def _store(row, data, native, claims):
    data[SESSION_KEY] = claims
    row.session_data = native.encode(data)
    row.save(update_fields=["session_data"])
    native[SESSION_KEY] = claims


def _blocked(claim):
    if claim["status"] != "ready":
        code = "delivery_sent" if claim["status"] == "sent" else "delivery_unknown"
        raise APIError(code, "Este envío ya tiene un resultado en la sesión. Revisalo antes de continuar.", 409)


def _fields(current, module):
    form = module.form(current)
    return {name: str(form[name].value() or "") for name in form.fields if name in {"email", "telefono"}}


def _identity(prepared):
    # Display-only masking decisions are not a distinct dispatch destination.
    return mutations.fingerprint({key: value for key, value in prepared.items() if key != "recipient_overridden"})


def _descriptor(current, module, scope, claim, prepared=None, input_fields=None):
    described = module.describe(current, prepared)
    contract.item_keys(described.get("documents"))
    patient, recipient = described.get("patient"), described.get("recipient")
    if (not isinstance(patient, dict) or patient.get("id") != scope["patient_id"]
            or not isinstance(patient.get("name"), str) or not isinstance(recipient, dict)
            or not isinstance(recipient.get("display"), str) or not isinstance(recipient.get("masked"), bool)):
        raise APIError("delivery_unavailable", "El destinatario requiere revisión.", 503)
    fields, form = [], module.form(current)
    for name in ("email", "telefono"):
        if name in form.fields:
            if scope["kind"] != "expense":
                raise APIError("delivery_unavailable", "El formulario de envío requiere revisión.", 503)
            field = form.fields[name]
            fields.append({"name": name, "label": str(field.label or name),
                "type": "email" if name == "email" else "phone", "value": (input_fields[name] if input_fields and name in input_fields else str(form[name].value() or "")),
                "required": bool(field.required)})
    # Preview values are submitted again by the caller; the descriptor never
    # saves them to a grant. Display is the freshly validated effective target.
    return {"schema_version": 1, "scope": scope, "title": strip_tags(str(described["title"])),
        "revision": claim["revision"], "submission_key": claim["key"], "patient": patient,
        "recipient": recipient, "documents": described["documents"], "recipient_fields": fields,
        "transient_required_fields": ["enlace_publico"] if scope["kind"] == "preconsultation" else [],
        "warning": strip_tags(str(described.get("warning", ""))), "submit_label": "Preparar mensaje" if scope["channel"] == "whatsapp_manual" else "Enviar",
        "submit_confirmation": {"title": "Confirmar envío clínico", "message": "Revisá el destinatario y los documentos. No se reintentará automáticamente; un resultado desconocido requiere revisión.", "confirm_label": "Confirmar"},
        "status": "ready", "retry_allowed": False}


@sensitive_variables()
def prepare(request, scope, *, fields=None):
    scope = contract.validate(scope)
    if not getattr(settings, "CLINICA_NATIVE_WRITES_ENABLED", False):
        raise APIError("native_writes_disabled", "El envío nativo no está habilitado.", 503)
    module = adapter(scope["kind"])
    if fields is not None and scope["kind"] != "expense":
        raise APIError("invalid_request", "Este envío no admite editar su destinatario.")
    with transaction.atomic():
        row, data, native = mutations._locked_session(request)
        current = module.context(request, scope, lock=True)
        claims = _claims(data)
        for claim in claims:
            if claim["scope"] == scope:
                _blocked(claim)
        now = int(timezone.now().timestamp())
        claims = [item for item in claims if item["status"] != "ready" or
                  (item["expires"] > now and item["scope"] != scope)]
        if len(claims) >= MAX_CLAIMS:
            raise APIError("delivery_capacity", "La sesión alcanzó su límite seguro de envíos.", 409)
        # An expense with no registered contact must still open its original
        # override form. Only the explicit preview binds its effective target.
        prepared = None if scope["kind"] == "preconsultation" or (scope["kind"] == "expense" and fields is None) else module.validate_fields(current, fields if fields is not None else _fields(current, module))
        claim = {"key": secrets.token_hex(16), "scope": scope, "revision": module.revision(request, current),
                 "expires": now + TTL_SECONDS, "status": "ready"}
        if prepared is not None:
            claim["field_hash"] = _identity(prepared)
        result = _descriptor(current, module, scope, claim, prepared, fields)
        result["requires_preview"] = scope["kind"] == "expense" and "field_hash" not in claim
        claims.append(claim)
        _store(row, data, native, claims)
    return result


def _payload(payload):
    if (not isinstance(payload, dict) or set(payload) != {"fields", "revision", "submission_key"}
            or not isinstance(payload.get("fields"), dict) or payload["fields"].get("confirm") is not True
            or not isinstance(payload.get("revision"), str) or not _DIGEST.fullmatch(payload["revision"])
            or not isinstance(payload.get("submission_key"), str) or not mutations.KEY_PATTERN.fullmatch(payload["submission_key"])):
        raise APIError("invalid_request", "Confirmá el envío desde su formulario vigente.")
    return payload["fields"], payload["revision"], payload["submission_key"]


@sensitive_variables()
def submit(request, scope, payload):
    scope = contract.validate(scope)
    if not getattr(settings, "CLINICA_NATIVE_WRITES_ENABLED", False):
        raise APIError("native_writes_disabled", "El envío nativo no está habilitado.", 503)
    fields, revision, key = _payload(payload)
    module = adapter(scope["kind"])
    payload_hash = mutations.fingerprint({"scope": scope, "revision": revision, "fields": fields})
    with transaction.atomic(durable=True):
        row, data, native = mutations._locked_session(request)
        claims = _claims(data)
        claim = next((item for item in claims if constant_time_compare(item["key"], key)), None)
        if claim is None or claim["scope"] != scope or not constant_time_compare(claim["revision"], revision):
            raise APIError("form_expired", "Volvé a abrir el envío.", 409)
        current = module.context(request, scope, lock=True, replay=claim["status"] != "ready")
        if claim["status"] != "ready":
            if not constant_time_compare(claim.get("payload_hash", ""), payload_hash):
                raise APIError("submission_conflict", "Este intento ya fue utilizado. Revisá el resultado.", 409)
            return contract.result(scope, claim["result"], prepared_text=False)
        if claim["expires"] <= timezone.now().timestamp():
            raise APIError("form_expired", "Volvé a abrir el envío.", 409)
        if not constant_time_compare(module.revision(request, current), revision):
            raise APIError("revision_conflict", "El documento, destinatario o configuración cambió.", 409)
        prepared = module.validate_fields(current, fields)
        if scope["kind"] == "expense" and "field_hash" not in claim:
            raise APIError("delivery_preview_required", "Revisá el destinatario antes de confirmar el envío.", 409)
        if "field_hash" in claim and not constant_time_compare(claim["field_hash"], _identity(prepared)):
            raise APIError("revision_conflict", "Revisá de nuevo el destinatario antes de confirmar.", 409)
        keys = contract.item_keys(module.describe(current, prepared)["documents"])
        value = {"status": "unknown", "accepted_count": 0,
                 "items": [{"key": item, "status": "unknown"} for item in keys]}
        claim.update(status="unknown", payload_hash=payload_hash, result=value)
        _store(row, data, native, claims)
    # The claim is committed and all locks released BEFORE original domain
    # history/provider code. Any local/provider failure stays quarantined.
    try:
        auth.authenticate_request(request)
        fresh = module.context(request, scope)
        if not constant_time_compare(module.revision(request, fresh), revision):
            raise APIError("revision_conflict", "La autorización o información cambió antes del envío.", 409)
        fresh_prepared = module.validate_fields(fresh, fields)
        if not constant_time_compare(_identity(fresh_prepared), _identity(prepared)):
            raise APIError("revision_conflict", "El destinatario cambió antes del envío.", 409)
        value = module.perform(fresh, fresh_prepared)
        response = contract.result(scope, value, keys)
    except Exception:
        return contract.result(scope, claim["result"], keys, prepared_text=False)
    try:
        with transaction.atomic(durable=True):
            row, data, native = mutations._locked_session(request)
            claims = _claims(data)
            saved = next((item for item in claims if item["key"] == key and item["scope"] == scope), None)
            if saved is None or saved["status"] != "unknown":
                return contract.result(scope, claim["result"], keys, prepared_text=False)
            saved.update(status=response["status"], result={name: value[name] for name in ("status", "accepted_count", "items")})
            _store(row, data, native, claims)
    except Exception:
        return contract.result(scope, claim["result"], keys, prepared_text=False)
    return response


def status(request, scope):
    scope = contract.validate(scope)
    adapter(scope["kind"]).context(request, scope, replay=True)
    with transaction.atomic():
        _, data, _ = mutations._locked_session(request)
        claims = _claims(data)
        claim = next((item for item in reversed(claims) if item["scope"] == scope and item["status"] != "ready"), None)
        if claim is None:
            raise APIError("not_found", "No hay un resultado de envío registrado en esta sesión.", 404)
        return contract.result(scope, claim["result"], prepared_text=False)
