import re

from django.db.models import Q, Value
from django.db.models.functions import Replace, Upper
from django.db.models.lookups import Exact


def filtro_nombre_paciente(consulta):
    """Todas las palabras deben aparecer en el nombre, en cualquier orden."""
    filtro = Q()
    for palabra in str(consulta or "").split():
        filtro &= Q(nombre__icontains=palabra)
    return filtro


def filtro_identidad_paciente(consulta):
    numero = re.sub(r"[\s-]+", "", str(consulta or ""))
    if not numero.isascii() or not re.fullmatch(r"[A-Za-z0-9._/]+", numero) or not any(caracter.isdecimal() for caracter in numero):
        return None
    identidad = Upper(Replace(Replace("identidad", Value("-"), Value("")), Value(" "), Value("")))
    return Q(Exact(identidad, Value(numero.upper())))
