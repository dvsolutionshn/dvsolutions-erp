"""Seguimiento médico junto a los controles existentes, sin alterar sesiones."""

from urllib.parse import urlencode

from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils import timezone

from core.clinical_permissions import historial_paciente_limitado
from .mobile_patients import es_pacientes_app


TIPOS_CONTROL = frozenset({"camara_hiperbarica", "terapias_postquirurgicas"})


def es_seguimiento_control(request, tipo):
    return tipo in TIPOS_CONTROL and request.GET.get("seccion") == "seguimiento"


def validar_seguimiento_control(request, empresa, paciente, tipo):
    from .mobile_controls import CONTROLES_APP, _identificador

    if tipo not in TIPOS_CONTROL or historial_paciente_limitado(request.user, empresa):
        raise PermissionDenied("No tiene permiso para escribir el seguimiento médico privado.")
    if set(request.GET) - {"app", "seccion", "programa", "fase"} or any(
        len(request.GET.getlist(name)) != 1 for name in request.GET
    ):
        raise PermissionDenied("La selección de seguimiento clínico no es válida.")
    if request.GET.get("fase") and (tipo != "terapias_postquirurgicas" or request.GET["fase"] not in {"1", "2"}):
        raise PermissionDenied("La fase del seguimiento no es válida.")
    programa_id = _identificador(request.GET.get("programa", ""))
    if programa_id:
        get_object_or_404(CONTROLES_APP[tipo][2], pk=programa_id, empresa=empresa, paciente=paciente)
    if request.method == "POST":
        permitidos = {"csrfmiddlewaretoken", "app", "fecha_atencion", "historia_enfermedad_actual", "diagnostico", "plan_tratamiento", "estado"}
        if set(request.POST) - permitidos or any(len(request.POST.getlist(name)) != 1 for name in request.POST):
            raise PermissionDenied("El seguimiento no modifica programas ni sesiones.")
        if es_pacientes_app(request, empresa) and request.POST.getlist("app") != ["1"]:
            raise PermissionDenied("El seguimiento móvil requiere su contexto de aplicación.")


def url_tablero_seguimiento(request, empresa, paciente, tipo, *, formulario=False):
    query = {}
    if formulario:
        query["seccion"] = "seguimiento"
    if es_pacientes_app(request, empresa):
        query["app"] = "1"
    for name in ("programa", "fase"):
        if request.GET.get(name):
            query[name] = request.GET[name]
    base = reverse("clinica_crear_historia_especialidad", args=[empresa.slug, paciente.pk, tipo])
    return base + ("?" + urlencode(query) if query else "")


def contexto_seguimiento_control(request, empresa, paciente, tipo):
    from .forms import HistoriaClinicaEspecialidadForm
    from .views import _puede_historia_tipo, _seguimiento_especialidad

    if tipo not in TIPOS_CONTROL or historial_paciente_limitado(request.user, empresa):
        return {}
    crear = _puede_historia_tipo(request.user, empresa, tipo, crear=True)
    leer = _puede_historia_tipo(request.user, empresa, tipo)
    if not (crear or leer):
        return {}
    form = HistoriaClinicaEspecialidadForm(
        empresa=empresa, usuario=request.user, paciente=paciente, tipo=tipo,
        seccion="seguimiento", initial={"fecha_atencion": timezone.localtime()},
    ) if crear else None
    return {
        "followup_tipo": tipo, "followup_can_create": crear, "followup_can_read": leer,
        "followup_form": form,
        "followup_histories": _seguimiento_especialidad(paciente, empresa, tipo, request.user) if leer else [],
        "followup_post_url": url_tablero_seguimiento(request, empresa, paciente, tipo, formulario=True),
        "followup_modo_app": es_pacientes_app(request, empresa),
    }
