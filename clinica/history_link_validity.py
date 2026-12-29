"""Present the persisted deadline of a personal clinical-history invitation."""

from django.utils import timezone


def contexto_vigencia_enlace(preconsulta):
    """Opening or retrying a form must never move its saved expiration date."""
    zona = timezone.get_default_timezone()
    return {
        "enlace_vigencia_dias": 7,
        "enlace_fecha_expiracion": timezone.localtime(preconsulta.fecha_expiracion, zona),
        "enlace_zona_horaria": str(zona),
    }
