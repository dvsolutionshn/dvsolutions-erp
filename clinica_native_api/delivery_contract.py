"""Closed technical identity for explicit original clinical deliveries."""
import re

from .errors import APIError

KEYS = {"kind", "patient_id", "record_id", "manual_ids", "channel"}
CHANNELS = {"recipe": {"whatsapp", "correo"},
            "manuals": {"whatsapp", "correo", "whatsapp_manual"},
            "preconsultation": {"whatsapp"}, "expense": {"whatsapp", "correo"}}
ITEM_KEY = re.compile(r"(?:recipe|manual|preconsultation|expense):[1-9][0-9]{0,18}(?::[a-z][a-z0-9_]{0,30})?\Z")
STATUSES = {"sent", "partial", "unknown", "prepared"}
ITEM_STATUSES = {"sent", "unknown", "not_attempted", "prepared"}


def positive(value):
    return isinstance(value, int) and not isinstance(value, bool) and 0 < value <= 2**63 - 1


def validate(value):
    if (not isinstance(value, dict) or set(value) != KEYS
            or not isinstance(value.get("kind"), str) or value["kind"] not in CHANNELS
            or not isinstance(value.get("channel"), str) or value["channel"] not in CHANNELS[value["kind"]]
            or not positive(value.get("patient_id"))):
        raise APIError("invalid_request", "El contexto del envío no es válido.")
    manuals = value.get("manual_ids")
    if (not isinstance(manuals, list) or len(manuals) > 80 or any(not positive(pk) for pk in manuals)
            or manuals != sorted(set(manuals))
            or (value["kind"] == "manuals" and (value.get("record_id") is not None or not manuals))
            or (value["kind"] != "manuals" and (not positive(value.get("record_id")) or manuals))):
        raise APIError("invalid_request", "La selección documental no es válida.")
    return {**value, "manual_ids": list(manuals)}


def item_keys(documents):
    if (not isinstance(documents, list) or not 1 <= len(documents) <= 81
            or any(not isinstance(row, dict) or set(row) != {"key", "label"}
                   or not isinstance(row.get("key"), str) or not ITEM_KEY.fullmatch(row["key"])
                   or not isinstance(row.get("label"), str) or len(row["label"]) > 1000 for row in documents)):
        raise APIError("delivery_unavailable", "La selección documental requiere revisión.", 503)
    keys = [row["key"] for row in documents]
    if len(set(keys)) != len(keys):
        raise APIError("delivery_unavailable", "La selección documental requiere revisión.", 503)
    return keys


def result(scope, value, expected_keys=None, *, prepared_text=True):
    scope = validate(scope)
    if (not isinstance(value, dict) or set(value) - {"status", "accepted_count", "items", "prepared_text"}
            or not isinstance(value.get("status"), str) or value["status"] not in STATUSES
            or not isinstance(value.get("accepted_count"), int) or isinstance(value["accepted_count"], bool)
            or not isinstance(value.get("items"), list) or not 1 <= len(value["items"]) <= 81):
        raise APIError("delivery_unavailable", "No se pudo confirmar el resultado del envío.", 503)
    items = value["items"]
    for row in items:
        if (not isinstance(row, dict) or set(row) != {"key", "status"}
                or not isinstance(row.get("key"), str) or not ITEM_KEY.fullmatch(row["key"])
                or not isinstance(row.get("status"), str) or row["status"] not in ITEM_STATUSES):
            raise APIError("delivery_unavailable", "No se pudo confirmar el resultado del envío.", 503)
    keys = [row["key"] for row in items]
    sent = sum(row["status"] == "sent" for row in items)
    derived = ("sent" if sent == len(items) else "partial" if sent else
               "prepared" if all(row["status"] == "prepared" for row in items) else "unknown")
    if (len(set(keys)) != len(keys) or expected_keys is not None and keys != expected_keys
            or value["accepted_count"] != sent or value["status"] != derived
            or (derived == "prepared" and scope["channel"] != "whatsapp_manual")):
        raise APIError("delivery_unavailable", "No se pudo confirmar el resultado del envío.", 503)
    text = value.get("prepared_text")
    if text is not None and (derived != "prepared" or not isinstance(text, str) or not text or len(text) > 100000):
        raise APIError("delivery_unavailable", "No se pudo confirmar el mensaje preparado.", 503)
    response = {"scope": scope, "status": derived, "sent": derived == "sent", "accepted_count": sent,
                "retry_allowed": False, "items": [dict(row) for row in items]}
    if prepared_text and text is not None:
        response["prepared_text"] = text
    return response
