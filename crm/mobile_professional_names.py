"""Respect the configured doctor's spelling in the existing mobile choices.

The private agenda form consolidates allowed professionals with legacy labels.
Only the known Luis surname alias is adjusted here. Selection, identity,
permissions and the original nursing/team labels remain authoritative.
"""
from core.clinical_permissions import EMPRESAS_CLINICAS_CON_ROLES
from .forms import _normalizar_texto


def _nombre_comparable(value):
    parts = _normalizar_texto(value).replace(".", " ").split()
    if parts and parts[0] in {"dr", "dra", "doctor", "doctora"}:
        parts = parts[1:]
    return " ".join(parts)


def respetar_nombre_profesional_app(form, empresa):
    """Decorate one form field, without reading or changing its queryset."""
    if getattr(empresa, "slug", None) not in EMPRESAS_CLINICAS_CON_ROLES:
        return False
    source = getattr(form, "empresa", None) or empresa
    source_id = getattr(source, "pk", None)
    if source_id is None or getattr(source, "slug", None) not in EMPRESAS_CLINICAS_CON_ROLES:
        return False
    field = form.fields.get("profesional_salud")
    if field is None or not callable(getattr(field, "label_from_instance", None)):
        return False
    if getattr(field, "_clinic_professional_name_label", False):
        return True
    original_label = field.label_from_instance
    aliases = {"luis gonzales", "luis gonzalez"}

    def configured_label(professional):
        label = original_label(professional)
        name = getattr(professional, "nombre", None)
        if (getattr(professional, "empresa_id", None) == source_id
                and _nombre_comparable(label) in aliases
                and _nombre_comparable(name) in aliases):
            return name
        return label

    field.label_from_instance = configured_label
    field._clinic_professional_name_label = True
    return True
