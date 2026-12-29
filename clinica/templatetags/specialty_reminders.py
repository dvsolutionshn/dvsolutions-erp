"""Acceso autorizado y ligero al diálogo de recordatorios de especialidades."""

from collections.abc import Mapping

from django import template
from django.core.exceptions import ValidationError
from django.template.loader import render_to_string
from django.utils.safestring import mark_safe

from clinica.specialty_reminders import _fecha_atencion, puede_usar_recordatorios_especialidad, url_recordatorios_especialidad


register = template.Library()


def _value(value, name):
    return value.get(name) if isinstance(value, Mapping) else getattr(value, name, None)


@register.simple_tag(takes_context=True)
def specialty_reminder_button(context, empresa, paciente, tipo, *, captura=False, fecha_atencion=""):
    request = context.get("request")
    if request is None or not empresa or not paciente:
        return ""
    patient_id = _value(paciente, "pk") or _value(paciente, "id")
    company_id = _value(empresa, "pk") or _value(empresa, "id")
    patient_company_id = _value(paciente, "empresa_id")
    if not patient_id or not company_id or (patient_company_id is not None and patient_company_id != company_id):
        return ""
    if type(captura) is not bool:
        return ""
    if captura:
        try:
            _fecha_atencion(fecha_atencion, required=True)
        except ValidationError:
            return ""
    permissions = getattr(request, "_specialty_reminder_permissions", None)
    if permissions is None:
        permissions = request._specialty_reminder_permissions = {}
    key = (company_id, tipo, captura)
    if key not in permissions:
        permissions[key] = puede_usar_recordatorios_especialidad(request.user, empresa, tipo, captura=captura)
    if not permissions[key]:
        return ""
    assets = not getattr(request, "_specialty_reminder_assets", False)
    request._specialty_reminder_assets = True
    modo_app = request.GET.get("app") == "1" or bool(context.get("modo_app"))
    url = url_recordatorios_especialidad(empresa, patient_id, tipo, app=modo_app, captura=captura)
    return mark_safe(render_to_string("clinica/includes/specialty_reminder_button.html", {
        "reminder_url": url, "specialty_reminders_url": url,
        "reminder_assets": assets, "tipo": tipo,
        "reminder_attention_value": fecha_atencion if captura else "",
    }, request=request))
