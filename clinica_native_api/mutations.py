"""Bounded, company/session-bound mutation grants and transactional receipts.

No new model, clinical payload cache, cookie authentication or automatic retry.
The existing DB Session row serializes native submissions, and its receipt is
committed in the SAME transaction as the existing clinical save helpers.
"""

import json
import re
import secrets

from django.contrib.sessions.models import Session
from django.db import transaction
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac

from . import auth
from .errors import APIError


SESSION_KEY = "clinica_native_mutations"
MAX_GRANTS = 16
TTL_SECONDS = 900
KEY_PATTERN = re.compile(r"[a-f0-9]{32}\Z")
ACTIONS = frozenset({"patient_create", "patient_edit", "appointment_create", "appointment_edit",
                     "history_note_create", "history_note_edit", "recipe_create", "document_create",
                     "treatment_create", "plan_create", "control_session_save", "control_slot_add", "linked_control_edit", "linked_control_create", "agenda_action", "appointment_auxiliary",
                     "registration_link_create", "product_create", "product_edit", "stock_operation", "workspace_save", "invoice_action"})
LINKED_OUTCOMES = frozenset({"draft", "finalized", "draft_saved"})


def fingerprint(parts):
    encoded = json.dumps(parts, sort_keys=True, separators=(",", ":"), ensure_ascii=True, default=str)
    return salted_hmac("clinica.native.revision.v1", encoded, algorithm="sha256").hexdigest()


def _locked_session(request):
    native = getattr(request, "clinica_native_session", None)
    key = getattr(native, "session_key", None)
    if not key:
        raise APIError("authentication_required", "Volvé a iniciar sesión.", 401)
    row = Session.objects.select_for_update().filter(session_key=key, expire_date__gt=timezone.now()).first()
    if row is None:
        raise APIError("authentication_required", "Volvé a iniciar sesión.", 401)
    # Fresh policy and permission context, not a cached bootstrap capability.
    auth.authenticate_request(request)
    data = row.get_decoded()
    if (data.get("clinica_audience") != auth.AUDIENCE
            or str(data.get("clinica_user")) != str(request.user.pk)
            or data.get("clinica_company") != request.empresa_erp.pk):
        raise APIError("authentication_required", "Volvé a iniciar sesión.", 401)
    return row, data, request.clinica_native_session


def _store(row, data, native):
    row.session_data = native.encode(data)
    row.save(update_fields=["session_data"])
    native[SESSION_KEY] = data[SESSION_KEY]


def _scope(action, resource_id, scope=None):
    if action not in ACTIONS or (resource_id is not None and (isinstance(resource_id, bool) or not isinstance(resource_id, int) or resource_id <= 0)):
        raise APIError("invalid_request", "La operación no es válida.")
    if action == "workspace_save":
        from .workspace_contract import validate_scope
        return validate_scope(scope, resource_id)
    if action == "invoice_action":
        from .invoice_action_contract import validate
        return validate(scope, resource_id)
    if action == "registration_link_create":
        if resource_id is not None or scope is not None:
            raise APIError("invalid_request", "El enlace nuevo no admite un paciente o contexto externo.")
        return None
    if action in {"product_create", "product_edit"}:
        if scope is not None or (action == "product_create" and resource_id is not None) or (action == "product_edit" and not _positive_id(resource_id)):
            raise APIError("invalid_request", "El contexto del producto no es válido.")
        return None
    if action == "stock_operation":
        if (not isinstance(scope, dict) or set(scope) != {"operation", "product_id"}
                or not isinstance(scope.get("operation"), str) or scope["operation"] not in {"lot", "entry", "adjust", "transfer"}
                or scope["product_id"] != resource_id
                or (scope["product_id"] is not None and not _positive_id(scope["product_id"]))):
            raise APIError("invalid_request", "El contexto de inventario no es válido.")
        return dict(scope)
    if action == "agenda_action":
        if (not isinstance(scope, dict) or set(scope) != {"appointment_id", "action", "source_company_slug"}
                or not _positive_id(scope.get("appointment_id")) or resource_id != scope["appointment_id"]
                or not isinstance(scope.get("action"), str) or scope["action"] not in {"reschedule", "state", "cancel", "marks"}
                or not isinstance(scope.get("source_company_slug"), str)
                or scope["source_company_slug"] not in {"hospital_mia", "medical_spa", "luque_aestetic", "serviciosmedicos"}):
            raise APIError("invalid_request", "El contexto de la acción de agenda no es válido.")
        return dict(scope)
    if action == "appointment_auxiliary":
        if (not isinstance(scope, dict) or set(scope) != {"kind", "appointment_id", "source_company_slug"}
                or not isinstance(scope.get("kind"), str) or scope["kind"] not in {"patient", "treatment"}
                or scope.get("appointment_id") != resource_id
                or (resource_id is not None and not _positive_id(resource_id))
                or not isinstance(scope.get("source_company_slug"), str)
                or scope["source_company_slug"] not in {"hospital_mia", "medical_spa", "luque_aestetic", "serviciosmedicos"}):
            raise APIError("invalid_request", "El contexto del alta auxiliar de la cita no es válido.")
        return dict(scope)
    if action == "linked_control_create":
        if (not isinstance(scope, dict) or set(scope) != {
                "patient_id", "kind", "program_id", "session_id", "appointment_id", "source_company_slug"}
                or any(not _positive_id(scope.get(name)) for name in ("patient_id", "appointment_id"))
                or scope.get("appointment_id") != resource_id
                or scope.get("program_id") is not None or scope.get("session_id") is not None
                or scope.get("source_company_slug") != "hospital_mia"
                or not isinstance(scope.get("kind"), str)
                or scope["kind"] not in {"camara_hiperbarica", "terapias_postquirurgicas"}):
            raise APIError("invalid_request", "El contexto del primer control con cita no es válido.")
        return dict(scope)
    if action == "linked_control_edit":
        if (not isinstance(scope, dict) or set(scope) != {
                "patient_id", "kind", "program_id", "session_id", "appointment_id", "source_company_slug"}
                or any(not _positive_id(scope.get(name)) for name in ("patient_id", "program_id", "session_id", "appointment_id"))
                or scope.get("session_id") != resource_id or scope.get("source_company_slug") != "hospital_mia"
                or not isinstance(scope.get("kind"), str)
                or scope["kind"] not in {"camara_hiperbarica", "terapias_postquirurgicas"}):
            raise APIError("invalid_request", "El contexto de la atención vinculada no es válido.")
        return dict(scope)
    if action in {"treatment_create", "plan_create"}:
        namespace = "treatment" if action == "treatment_create" else "plan"
        if (not isinstance(scope, dict) or set(scope) != {"patient_id", "namespace"}
                or scope.get("namespace") != namespace or not _positive_id(scope.get("patient_id"))
                or resource_id != scope["patient_id"]):
            raise APIError("invalid_request", "El contexto del tratamiento no es válido.")
        return dict(scope)
    if action in {"control_session_save", "control_slot_add"}:
        keys = ({"patient_id", "kind", "program_id", "session_id", "phase", "number"}
                if action == "control_session_save" else {"patient_id", "kind", "program_id"})
        if (not isinstance(scope, dict) or set(scope) != keys
                or not _positive_id(scope.get("patient_id")) or resource_id != scope["patient_id"]
                or not isinstance(scope.get("kind"), str)
                or scope["kind"] not in {"camara_hiperbarica", "terapias_postquirurgicas"}
                or (scope.get("program_id") is not None and not _positive_id(scope["program_id"]))):
            raise APIError("invalid_request", "El contexto del control no es válido.")
        if action == "control_slot_add":
            if scope["kind"] != "terapias_postquirurgicas" or not _positive_id(scope["program_id"]):
                raise APIError("invalid_request", "El programa no es válido.")
        elif (scope["session_id"] is not None and not _positive_id(scope["session_id"])) or (
                scope["number"] is not None and not _positive_id(scope["number"])) or (
                scope["phase"] is not None and (isinstance(scope["phase"], bool)
                or not isinstance(scope["phase"], int) or scope["phase"] not in {1, 2})) or (
                scope["kind"] == "camara_hiperbarica" and scope["phase"] is not None):
            raise APIError("invalid_request", "La sesión del control no es válida.")
        return dict(scope)
    if action in {"recipe_create", "document_create"}:
        expected = {"patient_id", "namespace"} if action == "recipe_create" else {"patient_id", "kind", "category"}
        if (not isinstance(scope, dict) or set(scope) != expected
                or isinstance(scope.get("patient_id"), bool) or not isinstance(scope.get("patient_id"), int)
                or not 0 < scope["patient_id"] <= 2**63 - 1 or resource_id != scope["patient_id"]):
            raise APIError("invalid_request", "El contexto clínico no es válido.")
        if action == "recipe_create" and scope["namespace"] != "recipe":
            raise APIError("invalid_request", "El contexto de la receta no es válido.")
        if action == "document_create" and (
                not isinstance(scope["kind"], str) or scope["kind"] not in {"examen", "evolucion", "consentimiento", "documento"}
                or not isinstance(scope["category"], str) or len(scope["category"]) > 40
                or (scope["kind"] != "documento" and scope["category"] != "")
                or (scope["kind"] == "documento" and not re.fullmatch(r"[a-z][a-z0-9_]{0,39}", scope["category"]))):
            raise APIError("invalid_request", "La categoría del documento no es válida.")
        return dict(scope)
    if action.startswith("history_note_"):
        if (not isinstance(scope, dict) or set(scope) != {"patient_id", "namespace", "note_type"}
                or scope.get("namespace") != "specialty" or isinstance(scope.get("patient_id"), bool)
                or not isinstance(scope.get("patient_id"), int) or not 0 < scope["patient_id"] <= 2**63 - 1
                or not isinstance(scope.get("note_type"), str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,39}", scope["note_type"])
                or (action == "history_note_create" and resource_id != scope["patient_id"])):
            raise APIError("invalid_request", "El contexto de la nota no es válido.")
        return dict(scope)
    if scope is not None:
        raise APIError("invalid_request", "La operación no admite este contexto.")
    return None


def _positive_id(value):
    return isinstance(value, int) and not isinstance(value, bool) and 0 < value <= 2**63 - 1


def _workspace_result(result, scope):
    """Closed technical receipts; never persist a URL, token or clinical body."""
    if not isinstance(result, dict) or not _positive_id(result.get("id")):
        raise APIError("service_unavailable", "No se pudo confirmar el resultado guardado.", 503)
    if (set(result) == {"id", "outcome"} and result.get("outcome") == "saved_requires_review"):
        return {**result, "saved": True}
    ids = result.get("created_ids")
    if (set(result) != {"id", "outcome", "created_ids"}
            or result.get("outcome") != "series_created"
            or scope != {"family": "clinical", "feature": "series", "action": "create", "record_id": None, "patient_id": None}
            or not isinstance(ids, list) or not 2 <= len(ids) <= 30
            or any(not _positive_id(pk) for pk in ids) or len(set(ids)) != len(ids) or ids[0] != result["id"]):
        raise APIError("service_unavailable", "No se pudo confirmar la serie guardada.", 503)
    return {**result, "saved": True, "count": len(ids)}


def _linked_result(result):
    """Only an enum/id is durable; original validation errors stay response-only."""
    if (not isinstance(result, dict) or set(result) - {"id", "outcome", "field_errors", "non_field_errors"}
            or not _positive_id(result.get("id")) or not isinstance(result.get("outcome"), str)
            or result["outcome"] not in LINKED_OUTCOMES):
        raise APIError("service_unavailable", "No se pudo confirmar el resultado de la atención.", 503)
    fields, general = result.get("field_errors", {}), result.get("non_field_errors", [])
    def messages(value):
        return isinstance(value, list) and len(value) <= 80 and all(isinstance(item, str) and len(item) <= 16000 for item in value)
    if (not isinstance(fields, dict) or len(fields) > 150 or not messages(general)
            or any(not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,79}", name) or not messages(value)
                   for name, value in fields.items())):
        raise APIError("service_unavailable", "No se pudo confirmar la validación de la atención.", 503)
    return {"id": result["id"], "saved": True, "outcome": result["outcome"],
            "finalized": result["outcome"] == "finalized", "field_errors": fields,
            "non_field_errors": general, "errors_need_reload": False}


def _linked_receipt(grant):
    outcome = grant.get("result_outcome")
    if not _positive_id(grant.get("result_id")) or not isinstance(outcome, str) or outcome not in LINKED_OUTCOMES:
        raise APIError("service_unavailable", "No se pudo confirmar el resultado guardado.", 503)
    return {"id": grant["result_id"], "saved": True, "outcome": outcome,
            "finalized": outcome == "finalized", "errors_need_reload": outcome == "draft_saved"}


def _appointment_result(result):
    """Exact technical IDs of the original multi-attention save, never its body."""
    ids = result.get("created_ids") if isinstance(result, dict) else None
    if (not isinstance(result, dict) or set(result) != {"id", "outcome", "created_ids"}
            or result.get("outcome") != "appointments_created" or not _positive_id(result.get("id"))
            or not isinstance(ids, list) or not 1 <= len(ids) <= 32
            or any(not _positive_id(pk) for pk in ids) or len(set(ids)) != len(ids) or ids[0] != result["id"]):
        raise APIError("service_unavailable", "No se pudo confirmar el grupo de citas guardado.", 503)
    return {**result, "saved": True, "count": len(ids)}


def issue(request, action, resource_id, revision, *, scope=None):
    scope = _scope(action, resource_id, scope)
    with transaction.atomic():
        row, data, native = _locked_session(request)
        now = int(timezone.now().timestamp())
        grants = [item for item in data.get(SESSION_KEY, []) if isinstance(item, dict) and item.get("expires", 0) > now]
        key = secrets.token_hex(16)
        grant = {"key": key, "action": action, "resource_id": resource_id,
                 "revision": revision, "expires": now + TTL_SECONDS}
        if scope is not None:
            grant["scope"] = scope
        grants.append(grant)
        data[SESSION_KEY] = grants[-MAX_GRANTS:]
        _store(row, data, native)
        return key


def execute(request, action, resource_id, payload, *, authorize, revision, save, scope=None):
    scope = _scope(action, resource_id, scope)
    if not isinstance(payload, dict) or set(payload) != {"fields", "revision", "submission_key"}:
        raise APIError("invalid_request", "Revisá la solicitud del formulario.")
    key = payload.get("submission_key")
    supplied_revision = payload.get("revision")
    fields = payload.get("fields")
    if not isinstance(key, str) or not KEY_PATTERN.fullmatch(key) or not isinstance(supplied_revision, str) or len(supplied_revision) != 64 or not isinstance(fields, dict):
        raise APIError("invalid_request", "Volvé a abrir el formulario para continuar.")
    # HMAC, not a raw/unsalted PHI digest, and never the submitted clinical body.
    payload_parts = {"action": action, "id": resource_id, "fields": fields, "revision": supplied_revision}
    if scope is not None:
        payload_parts["scope"] = scope
    payload_hash = fingerprint(payload_parts)
    with transaction.atomic():
        row, data, native = _locked_session(request)
        grants = data.get(SESSION_KEY, [])
        grant = next((item for item in grants if isinstance(item, dict) and constant_time_compare(str(item.get("key", "")), key)), None)
        if (grant is None or grant.get("expires", 0) <= timezone.now().timestamp()
                or grant.get("action") != action or grant.get("resource_id") != resource_id
                or grant.get("scope") != scope
                or not constant_time_compare(str(grant.get("revision", "")), supplied_revision)):
            raise APIError("form_expired", "Este formulario venció. Volvé a abrirlo antes de guardar.", 409)
        # A completed invoice command may have intentionally annulled or removed
        # its target. Only its matching committed receipt permits replay-mode
        # authorization; fresh actor/tenant/route policy still applies, never a
        # new write or mutable state eligibility bypass for an unused grant.
        if action == "invoice_action" and "result_id" in grant:
            if (not _positive_id(grant.get("result_id")) or grant.get("result_id") != resource_id
                    or not constant_time_compare(str(grant.get("payload_hash", "")), payload_hash)):
                raise APIError("submission_conflict", "Este intento ya fue utilizado. Revisá la factura.", 409)
            context = authorize(replay=True)
        elif action == "linked_control_create" and "result_id" in grant:
            # A matching first-registration receipt acknowledges the session it
            # already created; it can never overwrite that session or initialize
            # another one. Fresh source/actor/area authorization still applies.
            if (not _positive_id(grant.get("result_id"))
                    or not constant_time_compare(str(grant.get("payload_hash", "")), payload_hash)):
                raise APIError("submission_conflict", "Este intento ya fue utilizado. Revisá el control.", 409)
            context = authorize(replay=True)
        else:
            context = authorize()
        if "result_id" in grant:
            if not constant_time_compare(str(grant.get("payload_hash", "")), payload_hash):
                raise APIError("submission_conflict", "Este intento ya fue utilizado. Consultá el registro antes de continuar.", 409)
            if action in {"linked_control_edit", "linked_control_create"}:
                return _linked_receipt(grant)
            if action == "appointment_create" and "appointment_created_ids" in grant:
                return _appointment_result({"id": grant["result_id"], "outcome": "appointments_created",
                                            "created_ids": grant["appointment_created_ids"]})
            result = {"id": grant["result_id"], "saved": True}
            if action == "workspace_save" and "workspace_outcome" in grant:
                saved_result = {"id": grant["result_id"], "outcome": grant["workspace_outcome"]}
                if grant["workspace_outcome"] == "series_created":
                    saved_result["created_ids"] = grant.get("workspace_created_ids")
                result = _workspace_result(saved_result, scope)
            return result
        if not constant_time_compare(str(revision(context)), supplied_revision):
            raise APIError("revision_conflict", "El registro cambió desde otra sesión. Volvé a abrirlo para no sobrescribir cambios.", 409)
        result_id = save(context, fields)
        if action == "invoice_action" and result_id != resource_id:
            raise APIError("service_unavailable", "No se pudo confirmar la factura seleccionada.", 503)
        linked = _linked_result(result_id) if action in {"linked_control_edit", "linked_control_create"} else None
        if linked is not None:
            result_id = linked["id"]
            if action == "linked_control_edit" and result_id != resource_id:
                raise APIError("service_unavailable", "No se pudo confirmar la sesión seleccionada.", 503)
        appointment_result = None
        if action == "appointment_create" and isinstance(result_id, dict):
            appointment_result = _appointment_result(result_id)
            result_id = appointment_result["id"]
        workspace_review = None
        if action == "workspace_save" and isinstance(result_id, dict):
            workspace_review = _workspace_result(result_id, scope)
            result_id = result_id["id"]
        if isinstance(result_id, bool) or not isinstance(result_id, int) or result_id <= 0:
            raise APIError("service_unavailable", "No se pudo confirmar el guardado.", 503)
        grant.update({"payload_hash": payload_hash, "result_id": result_id})
        if linked is not None:
            grant["result_outcome"] = linked["outcome"]
        if appointment_result is not None:
            grant["appointment_created_ids"] = appointment_result["created_ids"]
        if workspace_review is not None:
            grant["workspace_outcome"] = workspace_review["outcome"]
            if workspace_review["outcome"] == "series_created":
                grant["workspace_created_ids"] = workspace_review["created_ids"]
        data[SESSION_KEY] = grants
        _store(row, data, native)
        return linked if linked is not None else appointment_result if appointment_result is not None else workspace_review if workspace_review is not None else {"id": result_id, "saved": True}
