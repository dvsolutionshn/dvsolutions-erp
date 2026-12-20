"""Closed native workspace namespaces; never a generic model or URL dispatcher."""

from .errors import APIError


FEATURES = {
    "operations": frozenset({"suppliers", "purchases", "receipts", "product_photos", "invoices", "invoice_products"}),
    "administration": frozenset({"clinical", "professionals", "services", "agenda_catalog",
        "users", "roles", "company", "advanced", "communication", "recipe_templates", "manuals"}),
    "clinical": frozenset({"expenses", "antecedents", "evaluation", "tricopigmentation",
        "general", "preconsultations", "restrictions", "availability", "series", "photos", "patient_photos", "appointment_photos"}),
}
ACTIONS = frozenset({"create", "edit", "configure"})


def positive_id(value):
    return isinstance(value, int) and not isinstance(value, bool) and 0 < value <= 2**63 - 1


def feature(family, name):
    if not isinstance(family, str) or not isinstance(name, str) or name not in FEATURES.get(family, ()):
        raise APIError("invalid_request", "Esta función no está disponible.")
    return family, name


def scope(family, name, action, record_id=None, patient_id=None):
    feature(family, name)
    if (not isinstance(action, str) or action not in ACTIONS
            or (record_id is not None and not positive_id(record_id))
            or (patient_id is not None and not positive_id(patient_id))
            or (family != "clinical" and patient_id is not None)
            or (action == "create" and record_id is not None)
            or (action == "edit" and record_id is None)):
        raise APIError("invalid_request", "El contexto de la función no es válido.")
    if ((family == "operations" and (name == "receipts" or action == "configure"
            or (name in {"purchases", "invoices", "invoice_products"} and action != "create")))
            or (family == "administration" and name in {"clinical", "roles"})):
        raise APIError("invalid_request", "Esta función es de consulta.")
    return {"family": family, "feature": name, "action": action,
            "record_id": record_id, "patient_id": patient_id}


def validate_scope(value, resource_id):
    if not isinstance(value, dict) or set(value) != {"family", "feature", "action", "record_id", "patient_id"}:
        raise APIError("invalid_request", "El contexto de la función no es válido.")
    result = scope(value["family"], value["feature"], value["action"], value["record_id"], value["patient_id"])
    if result["record_id"] != resource_id:
        raise APIError("invalid_request", "El registro del formulario no coincide.")
    return result
