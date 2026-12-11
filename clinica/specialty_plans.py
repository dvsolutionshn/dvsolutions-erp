"""Lectura compartida de planes sin duplicar notas ni abrir historias privadas."""

from dataclasses import dataclass

from django.core.exceptions import PermissionDenied
from django.db.models import Q

from core.clinical_permissions import EMPRESAS_CLINICAS_CON_ROLES, rol_clinico_granular
from .models import HistoriaClinicaEspecialidad


PLAN_SHARED_KEY = "_plan_compartido"


@dataclass(frozen=True)
class PlanEspecialidadLectura:
    id: int
    empresa_id: int
    paciente_id: int
    texto: str
    fecha_creacion: object
    autor_nombre: str
    especialidad: str
    estado: str
    modelo_registro: str = "clinica.historiaclinicaespecialidad"
    es_plan_especialidad: bool = True

    @property
    def pk(self):
        return self.id

    @property
    def responsable_display(self):
        return self.autor_nombre


def actualizar_plan_compartido(historia, *, plan_anterior="", nuevo=False):
    """Marcar sólo planes separados guardados expresamente por un profesional.

    Editar otros datos de una historia antigua no publica su texto combinado.
    Esta función prepara la instancia; su guardado conserva la transacción y
    la auditoría del formulario existente.
    """
    plan = historia.plan_tratamiento or ""
    comparable = lambda texto: (texto or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if historia.tipo != "enfermeria" and comparable(plan) and (nuevo or comparable(plan) != comparable(plan_anterior)):
        datos = dict(historia.datos_especialidad) if isinstance(historia.datos_especialidad, dict) else {}
        datos[PLAN_SHARED_KEY] = True
        historia.datos_especialidad = datos
    return historia


def puede_consultar_planes(usuario, empresa):
    if not usuario or not getattr(usuario, "is_authenticated", False) or not usuario.puede_acceder_empresa(empresa):
        return False
    permiso = "puede_ver_planes_tratamiento" if rol_clinico_granular(usuario, empresa) else "puede_pacientes"
    return usuario.tiene_permiso_erp(permiso, empresa)


def planes_especialidad_lectura(empresa, paciente, usuario, consulta=""):
    """Consultar únicamente el texto compartido y su autoría, nunca la historia.

    El texto combinado de versiones antiguas no se publica automáticamente:
    requiere que el formulario haya confirmado un plan separado y compartido.
    """
    if not puede_consultar_planes(usuario, empresa):
        raise PermissionDenied("No tiene permiso para consultar planes clínicos.")
    if empresa.slug not in EMPRESAS_CLINICAS_CON_ROLES:
        return []
    if paciente.empresa_id != empresa.pk:
        raise PermissionDenied("El paciente no pertenece a esta empresa.")
    historias = HistoriaClinicaEspecialidad.objects.filter(
        empresa_id=empresa.pk, paciente_id=paciente.pk,
        **{f"datos_especialidad__{PLAN_SHARED_KEY}": True},
    ).exclude(tipo="enfermeria").exclude(plan_tratamiento="")
    if consulta:
        historias = historias.filter(
            Q(plan_tratamiento__icontains=consulta)
            | Q(creado_por__first_name__icontains=consulta)
            | Q(creado_por__last_name__icontains=consulta)
            | Q(creado_por__username__icontains=consulta)
        )
    tipos = dict(HistoriaClinicaEspecialidad.TIPO_CHOICES)
    rows = historias.values(
        "id", "empresa_id", "paciente_id", "tipo", "estado", "plan_tratamiento", "fecha_creacion",
        "creado_por__first_name", "creado_por__last_name", "creado_por__username",
    )
    resultado = []
    for row in rows:
        autor = " ".join(part.strip() for part in (
            row["creado_por__first_name"] or "", row["creado_por__last_name"] or "",
        ) if part.strip()) or row["creado_por__username"] or "Autor no identificado"
        resultado.append(PlanEspecialidadLectura(
            id=row["id"], empresa_id=row["empresa_id"], paciente_id=row["paciente_id"],
            texto=row["plan_tratamiento"], fecha_creacion=row["fecha_creacion"],
            autor_nombre=autor, especialidad=tipos.get(row["tipo"], "Especialidad"),
            estado=dict(HistoriaClinicaEspecialidad.ESTADO_CHOICES).get(row["estado"], "Guardado"),
        ))
    return resultado


def reunir_planes_lectura(manuales, empresa, paciente, usuario, consulta=""):
    planes = [*manuales, *planes_especialidad_lectura(empresa, paciente, usuario, consulta)]
    return sorted(planes, key=lambda plan: (
        plan.fecha_creacion, plan.pk, getattr(plan, "es_plan_especialidad", False),
    ), reverse=True)
