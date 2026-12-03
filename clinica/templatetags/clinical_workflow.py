"""Metadatos firmados de un formulario clínico editable."""

import json

from django import template
from django.template.loader import render_to_string
from django.utils.safestring import mark_safe
from django.templatetags.static import static
from django.utils.html import format_html

from clinica.clinical_workflow import build_workflow_config


register = template.Library()


@register.simple_tag(takes_context=True)
def clinical_workflow_assets(context):
    request = context.get("request")
    if request is None or getattr(request, "_clinical_workflow_assets", False):
        return ""
    request._clinical_workflow_assets = True
    return format_html('<link rel="stylesheet" href="{}"><script src="{}" defer></script>',
                       static("clinica/clinical_workflow.css") + "?v=cw20261202",
                       static("clinica/clinical_workflow.js") + "?v=cw20261202")


@register.simple_tag(takes_context=True)
def clinical_workflow(context, form, empresa, paciente, kind, **kwargs):
    request = context.get("request")
    if request is None:
        return ""
    config = build_workflow_config(request, form, empresa, paciente, kind, **kwargs)
    if config is None:
        return ""
    assets = not getattr(request, "_clinical_workflow_assets", False)
    request._clinical_workflow_assets = True
    return mark_safe(render_to_string("clinica/includes/clinical_workflow_fields.html", {
        "workflow_config": config,
        "workflow_initial_metadata": json.dumps(config["initial_metadata"], ensure_ascii=True),
        "workflow_assets": assets,
    }, request=request))
