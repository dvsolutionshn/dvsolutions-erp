"""Respuestas reutilizables de especialidades, conservadas en cada atención.

La versión vive en el JSON existente: las notas anteriores conservan exactamente
las respuestas que estaban vigentes cuando se escribieron. Una atención nueva
no convierte sus textos clínicos en antecedentes ni modifica otras notas.
"""

from copy import deepcopy
from dataclasses import dataclass
from hashlib import sha256
import json
import uuid

from django.core import signing
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from core.clinical_permissions import (
    permiso_historia_por_tipo, rol_clinico_granular, rol_clinico_v2,
)
from .models import HistoriaClinicaEspecialidad


BASE_KEY = "_respuestas_base"
BASE_VERSION_SALT = "clinica.especialidad.respuestas-base.v1"
TEXT_FIELDS = frozenset({
    "motivo_consulta", "antecedentes", "historia_enfermedad_actual",
    "signos_vitales", "examen_fisico", "evaluacion_clinica", "diagnostico",
    "analisis_clinico", "procedimiento", "conducta", "plan_tratamiento",
    "indicaciones", "observaciones", "notas_privadas_doctor",
})


@dataclass(frozen=True)
class RespuestasBase:
    historia: object
    datos: dict
    version: str
    fecha: object
    metadata: dict


def extraer_respuestas(datos):
    """Mantener también preguntas retiradas, excluyendo textos y metadatos."""
    if not isinstance(datos, dict):
        return {}
    return {
        key: deepcopy(value)
        for key, value in datos.items()
        if isinstance(key, str) and not key.startswith("_") and key not in TEXT_FIELDS
    }


def tiene_respuestas(datos, campos):
    if not isinstance(datos, dict):
        return False
    marker = datos.get(BASE_KEY)
    if isinstance(marker, dict) and marker.get("version"):
        return True
    nombres = {nombre for nombre, *_resto in campos}
    nombres.update(f"{nombre}_otros" for nombre in tuple(nombres))
    return any(datos.get(nombre) not in (None, "", [], {}) for nombre in nombres) or any(
        value not in (None, "", [], {}) for value in extraer_respuestas(datos).values()
    )


def _base_desde_historia(historia):
    datos = extraer_respuestas(historia.datos_especialidad)
    marker = historia.datos_especialidad.get(BASE_KEY)
    if isinstance(marker, dict):
        try:
            fecha = parse_datetime(str(marker.get("fecha") or ""))
        except (ValueError, TypeError):
            fecha = None
        if fecha and timezone.is_naive(fecha):
            fecha = timezone.make_aware(fecha)
        version = str(marker.get("version") or "")
    else:
        fecha, version = None, ""
    if not version or not fecha:
        fecha = historia.fecha_creacion
        digest = sha256(json.dumps(datos, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:24]
        version = f"historica:{historia.pk}:{digest}"
        marker = {
            "version": version,
            "fecha": fecha.isoformat(),
            "usuario_id": historia.creado_por_id,
        }
    return RespuestasBase(historia, datos, version, fecha, deepcopy(marker))


def obtener_respuestas_base(empresa, paciente, tipo, campos):
    if not empresa or not paciente or not getattr(paciente, "pk", None) or not campos:
        return None
    if getattr(paciente, "empresa_id", None) != empresa.pk:
        return None
    registros = HistoriaClinicaEspecialidad.objects.filter(
        empresa=empresa, paciente=paciente, tipo=tipo,
    ).only("pk", "datos_especialidad", "fecha_creacion", "creado_por_id")
    bases = [_base_desde_historia(row) for row in registros if tiene_respuestas(row.datos_especialidad, campos)]
    return max(bases, key=lambda base: (base.fecha, base.historia.fecha_creacion, base.historia.pk), default=None)


def puede_editar_respuestas(usuario, empresa, tipo):
    if not usuario or not empresa or not getattr(usuario, "is_authenticated", False):
        return False
    if not usuario.puede_acceder_empresa(empresa):
        return False
    if rol_clinico_v2(usuario, empresa):
        permiso = permiso_historia_por_tipo(tipo, editar=True)
    else:
        permiso = "puede_editar_historia_clinica" if rol_clinico_granular(usuario, empresa) else "puede_expediente_clinico"
    return bool(permiso and usuario.tiene_permiso_erp(permiso, empresa))


def puede_ver_respuestas(usuario, empresa, tipo):
    if not usuario or not empresa or not getattr(usuario, "is_authenticated", False):
        return False
    if not usuario.puede_acceder_empresa(empresa):
        return False
    if rol_clinico_v2(usuario, empresa):
        permiso = permiso_historia_por_tipo(tipo)
    else:
        permiso = "puede_ver_historia_clinica" if rol_clinico_granular(usuario, empresa) else "puede_expediente_clinico"
    return bool(permiso and usuario.tiene_permiso_erp(permiso, empresa))


def firmar_version(empresa, paciente, tipo, version):
    return signing.dumps({
        "empresa": getattr(empresa, "pk", None),
        "paciente": getattr(paciente, "pk", None),
        "tipo": tipo,
        "version": version or "",
    }, salt=BASE_VERSION_SALT, compress=True)


def leer_version(token, empresa, paciente, tipo):
    data = signing.loads(token, salt=BASE_VERSION_SALT)
    if not isinstance(data, dict) or any(data.get(key) != value for key, value in (
        ("empresa", getattr(empresa, "pk", None)),
        ("paciente", getattr(paciente, "pk", None)),
        ("tipo", tipo),
    )):
        raise signing.BadSignature("La versión corresponde a otro formulario.")
    return data.get("version", "")


def nueva_metadata(usuario):
    return {
        "version": str(uuid.uuid4()),
        "fecha": timezone.now().isoformat(),
        "usuario_id": getattr(usuario, "pk", None),
    }
