"""Catálogo de recomendaciones: opciones originales y tipos de cada empresa."""

import calendar
from datetime import date, datetime, timedelta
import re

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from .models import TipoRecordatorioTratamiento


# Las opciones originales conservan su nombre y plazo. Consultarlas no crea datos.
REMINDER_PRESETS = (
    {'id':'0','treatment':'Retoque de Botox','months':4,'days':0,'label':'Botox','hint':'Retoque sugerido en 4 meses'},
    {'id':'1','treatment':'Retoque de Fillers','months':10,'days':0,'label':'Fillers','hint':'Retoque sugerido en 10 meses'},
    {'id':'2','treatment':'Control de Hilos tensores','months':10,'days':0,'label':'Hilos tensores','hint':'Control sugerido en 10 meses'},
    {'id':'3','treatment':'Control de Bioestimuladores Colageno','months':10,'days':0,'label':'Bioestimuladores Colageno','hint':'Control sugerido en 10 meses'},
    {'id':'4','treatment':'Seguimiento de Manchas','months':1,'days':0,'label':'Manchas','hint':'Seguimiento sugerido en 1 mes'},
    {'id':'5','treatment':'Seguimiento de Alopecia','months':1,'days':0,'label':'Alopecia','hint':'Seguimiento sugerido en 1 mes'},
    {'id':'6','treatment':'Control de Sueroterapia','months':2,'days':0,'label':'Sueroterapias','hint':'Control sugerido en 2 meses'},
    {'id':'7','treatment':'Revision post trasplante','months':3,'days':0,'label':'Revision post trasplante','hint':'Control sugerido cada 3 meses'},
    {'id':'8','treatment':'Seguimiento de Acne','months':1,'days':0,'label':'Acne','hint':'Seguimiento sugerido cada mes'},
    {'id':'9','treatment':'Control de Skinbooster','months':3,'days':0,'label':'Skinbooster','hint':'Control sugerido en 3 meses'},
    {'id':'10','treatment':'Control de PDRN salmon','months':1,'days':0,'label':'PDRN salmon','hint':'Control sugerido en 1 mes'},
    {'id':'11','treatment':'PRP facial','months':3,'days':0,'label':'PRP facial','hint':'Control sugerido cada 3 meses'},
    {'id':'12','treatment':'Exosomas','months':3,'days':0,'label':'Exosomas','hint':'Control sugerido cada 3 meses'},
    {'id':'13','treatment':'Rejuvenecimiento facial','months':10,'days':0,'label':'Rejuvenecimiento facial','hint':'Control sugerido en 10 meses'},
    {'id':'14','treatment':'Fototerapia LED','months':1,'days':0,'label':'Fototerapia LED','hint':'Control sugerido en 1 mes'},
    {'id':'15','treatment':'Radiofrecuencia facial Exilis','months':0,'days':7,'label':'Radiofrecuencia facial (Exilis)','hint':'Seguimiento semanal'},
    {'id':'16','treatment':'Radiofrecuencia fraccionada con microagujas Matrix Pro','months':3,'days':0,'label':'Matrix Pro','hint':'Control sugerido cada 3 meses'},
    {'id':'17','treatment':'IPL para manchas','months':2,'days':0,'label':'IPL para manchas','hint':'Control sugerido en 2 meses'},
    {'id':'18','treatment':'Laser CO2 fraccionado','months':3,'days':0,'label':'Laser CO2 fraccionado','hint':'Control sugerido en 3 meses'},
    {'id':'19','treatment':'Hollywood Peel','months':1,'days':0,'label':'Hollywood Peel','hint':'Control sugerido en 1 mes'},
    {'id':'20','treatment':'Spectra laser','months':2,'days':0,'label':'Spectra laser','hint':'Control sugerido en 2 meses'},
    {'id':'21','treatment':'Depilacion laser','months':1,'days':0,'label':'Depilacion laser','hint':'Sesion sugerida cada mes'},
    {'id':'22','treatment':'Reposicion linea cremas piel/cabello','months':3,'days':0,'label':'Reposicion cremas piel/cabello','hint':'Seguimiento sugerido cada 3 meses'},
    {'id':'23','treatment':'Paciente que no ha venido','months':7,'days':0,'label':'Paciente que no ha venido','hint':'Alerta sugerida en 7 meses'},
)


def etiqueta_plazo(meses, dias=0):
    if meses == 0 and dias == 7:
        return "1 semana"
    etiqueta = f"{meses} {'mes' if meses == 1 else 'meses'}"
    return etiqueta + (" y medio" if dias == 15 else "")


PLAZO_CHOICES = tuple(
    (f"m{meses}" + ("d15" if dias else ""), etiqueta_plazo(meses, dias))
    for meses in range(1, 13)
    for dias in ((0, 15) if meses < 12 else (0,))
)
_PLAZOS = {
    f"m{meses}" + ("d15" if dias else ""): (meses, dias)
    for meses in range(1, 13)
    for dias in ((0, 15) if meses < 12 else (0,))
}
_CUSTOM_KEY = re.compile(r"custom:([1-9][0-9]{0,18})\Z")


def calcular_fecha_recomendacion(base_date, meses, dias):
    """Sumar meses de calendario con ajuste de fin de mes, y luego los días."""
    if (
        not isinstance(base_date, date) or isinstance(base_date, datetime)
        or type(meses) is not int or type(dias) is not int
        or not ((meses, dias) == (0, 7)
                or (1 <= meses <= 12 and dias in (0, 15) and not (meses == 12 and dias)))
    ):
        raise ValidationError("Revise la fecha de atención y el plazo de la recomendación.")
    try:
        indice_mes = base_date.year * 12 + base_date.month - 1 + meses
        year, mes_cero = divmod(indice_mes, 12)
        month = mes_cero + 1
        day = min(base_date.day, calendar.monthrange(year, month)[1])
        return date(year, month, day) + timedelta(days=dias)
    except (OverflowError, ValueError):
        raise ValidationError("La fecha recomendada queda fuera del rango permitido.") from None


def _opcion_personalizada(tipo):
    plazo_label = etiqueta_plazo(tipo.meses, tipo.dias)
    return {
        "id": f"custom:{tipo.pk}", "label": tipo.nombre, "treatment": tipo.nombre,
        "months": tipo.meses, "days": tipo.dias,
        "hint": f"Recomendar en {plazo_label}", "plazo_label": plazo_label,
    }


def _opcion_original(preset):
    return {
        **preset, "id": f"builtin:{preset['id']}",
        "plazo_label": etiqueta_plazo(preset["months"], preset["days"]),
    }


def catalogo_recordatorios(empresa):
    """Leer las opciones sin sembrar registros ni modificar citas existentes."""
    return [
        *(_opcion_original(preset) for preset in REMINDER_PRESETS),
        *(_opcion_personalizada(tipo) for tipo in TipoRecordatorioTratamiento.objects.filter(
            empresa=empresa, activo=True,
        ).order_by("nombre", "pk")),
    ]


def resolver_tipo_recordatorio(empresa, key):
    """Resolver una identidad del catálogo autorizado, nunca un plazo del cliente."""
    if isinstance(key, str):
        for preset in REMINDER_PRESETS:
            if key == f"builtin:{preset['id']}":
                return _opcion_original(preset)
        match = _CUSTOM_KEY.fullmatch(key)
        if match and int(match[1]) <= 2**63 - 1:
            tipo = TipoRecordatorioTratamiento.objects.filter(
                pk=int(match[1]), empresa=empresa, activo=True,
            ).first()
            if tipo is not None:
                return _opcion_personalizada(tipo)
    raise ValidationError("Seleccione un tipo de recordatorio disponible en esta empresa.")


def _tipo_existente(tipo, meses, dias):
    if (tipo.meses, tipo.dias) != (meses, dias):
        raise ValidationError({
            "nombre": "Ya existe un tipo con este nombre y otro plazo. Su plazo original se conserva.",
        })
    return tipo, False


def crear_tipo_recordatorio(*, empresa, usuario, nombre, plazo):
    """Crear una vez; repetir el mismo nombre y plazo devuelve el mismo tipo."""
    if not isinstance(plazo, str) or plazo not in _PLAZOS:
        raise ValidationError({"plazo": "Seleccione un plazo de la lista."})
    if not isinstance(nombre, str):
        raise ValidationError({"nombre": "Indique el nombre del tipo de recordatorio."})
    nombre, clave = TipoRecordatorioTratamiento.normalizar_nombre(nombre)
    if not nombre:
        raise ValidationError({"nombre": "Indique el nombre del tipo de recordatorio."})
    if len(nombre) > 180 or len(clave) > 180:
        raise ValidationError({"nombre": "Use un nombre de hasta 180 caracteres."})
    meses, dias = _PLAZOS[plazo]
    tipo = TipoRecordatorioTratamiento(
        empresa=empresa, nombre=nombre, clave_normalizada=clave,
        meses=meses, dias=dias, creado_por=usuario,
    )
    tipo.full_clean(validate_unique=False, validate_constraints=False)
    existente = TipoRecordatorioTratamiento.objects.filter(empresa=empresa, clave_normalizada=clave).first()
    if existente is not None:
        return _tipo_existente(existente, meses, dias)
    try:
        # Este bloque sólo protege la creación del tipo. No alcanza al calendario.
        with transaction.atomic():
            tipo.save(force_insert=True)
    except IntegrityError:
        existente = TipoRecordatorioTratamiento.objects.filter(empresa=empresa, clave_normalizada=clave).first()
        if existente is None:
            raise
        return _tipo_existente(existente, meses, dias)
    return tipo, True
