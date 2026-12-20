"""Closed record-bound invoice intents, never a generic financial dispatcher."""
from .errors import APIError


ACTIONS = frozenset({"edit", "date", "fiscal", "void", "delete_draft", "delete_historical",
                     "payment_create", "payment_edit", "payment_void", "send"})
PAYMENT_ACTIONS = frozenset({"payment_edit", "payment_void"})
DELETE_ACTIONS = frozenset({"delete_draft", "delete_historical"})


def positive_id(value):
    return isinstance(value, int) and not isinstance(value, bool) and 0 < value <= 2**63 - 1


def scope(invoice_id, action, payment_id=None, *, allow_send=True):
    if (not positive_id(invoice_id) or not isinstance(action, str) or action not in ACTIONS
            or (not allow_send and action == "send")
            or (action in PAYMENT_ACTIONS and not positive_id(payment_id))
            or (action not in PAYMENT_ACTIONS and payment_id is not None)):
        raise APIError("invalid_request", "La acción de factura no es válida.")
    return {"invoice_id": invoice_id, "action": action, "payment_id": payment_id}


def validate(value, resource_id, *, allow_send=False):
    if not isinstance(value, dict) or set(value) != {"invoice_id", "action", "payment_id"}:
        raise APIError("invalid_request", "El contexto de la factura no es válido.")
    result = scope(value["invoice_id"], value["action"], value["payment_id"], allow_send=allow_send)
    if result["invoice_id"] != resource_id:
        raise APIError("invalid_request", "La factura no coincide con la acción.")
    return result
