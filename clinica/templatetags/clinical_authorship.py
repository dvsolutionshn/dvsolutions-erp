"""Nombres de autoría del registro, separados del profesional responsable."""

from collections.abc import Mapping

from django import template


register = template.Library()


@register.filter
def autor_registro(registro):
    """Mostrar al creador documentado sin atribuirle la nota a otro usuario."""
    if isinstance(registro, Mapping):
        usuario = registro.get("creado_por") or registro.get("creada_por")
    else:
        usuario = getattr(registro, "creado_por", None) or getattr(registro, "creada_por", None)
    if usuario is not None:
        nombre = usuario.get_full_name().strip()
        if nombre:
            return nombre
        identificador = (usuario.username or "").strip()
        if identificador:
            return identificador
    return "Autor no identificado"
