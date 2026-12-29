"""Captura nueva de tres textos, sin consultar el historial de especialidades."""

from types import SimpleNamespace

from django import forms
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from django.utils.cache import patch_vary_headers
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from core.access import interfaz_clinica_activa
from core.clinical_permissions import (
    EMPRESAS_CLINICAS_CON_ROLES, PERMISOS_CAPTURA_ESPECIALIDADES, TIPOS_CAPTURA_ESPECIALIDADES,
    puede_abrir_expediente_limitado,
)
from core.models import Empresa
from core.read_only_permissions import rol_solo_lectura

from .autoria import asignar_autoria_clinica
from .clinical_workflow import METADATA_NAME, clinical_workflow_view
from .mobile_patients import es_pacientes_app, render_pacientes_app
from .models import HistoriaClinicaEspecialidad, Paciente
from .specialty_plans import actualizar_plan_compartido


CAPTURE_FIELDS = ("historia_enfermedad_actual", "diagnostico", "plan_tratamiento")
CAPTURE_ROUTE = "clinica_captura_especialidad"


class CapturaEspecialidadForm(forms.Form):
    historia_enfermedad_actual = forms.CharField(
        label="Historia de la enfermedad actual", required=False, max_length=300000,
        widget=forms.Textarea(attrs={"rows": 6, "placeholder": "Describa la evolución y los hallazgos de esta atención."}),
    )
    diagnostico = forms.CharField(
        label="Diagnóstico", required=False, max_length=300000,
        widget=forms.Textarea(attrs={"rows": 4, "placeholder": "Diagnóstico o diagnósticos clínicos."}),
    )
    plan_tratamiento = forms.CharField(
        label="Plan y tratamiento", required=False, max_length=300000,
        widget=forms.Textarea(attrs={"rows": 6, "placeholder": "Escriba el tratamiento, las indicaciones y el seguimiento de esta atención."}),
    )

    def clean(self):
        cleaned = super().clean()
        if not any(cleaned.get(name) for name in CAPTURE_FIELDS):
            raise forms.ValidationError("Escriba al menos uno de los tres campos antes de guardar.")
        return cleaned


def puede_capturar_especialidad(usuario, empresa, tipo=None):
    permiso = PERMISOS_CAPTURA_ESPECIALIDADES.get(tipo) if isinstance(tipo, str) else None
    return bool(
        permiso and empresa and empresa.activa and empresa.slug in EMPRESAS_CLINICAS_CON_ROLES
        and getattr(usuario, "is_authenticated", False) and usuario.is_active
        and usuario.puede_acceder_empresa(empresa)
        and (usuario.is_superuser or empresa.licencia_operativa)
        and interfaz_clinica_activa(empresa) and empresa.tiene_modulo_activo("clinica_medica")
        and not rol_solo_lectura(usuario, empresa, "clinica")
        and usuario.tiene_permiso_erp(permiso, empresa)
    )


def validar_contrato_captura(scope):
    """Un permiso de captura nunca acepta contratos de lectura o edición."""
    fields = scope.get("fields")
    if (
        scope.get("kind") != "especialidad_captura"
        or scope.get("tipo") not in TIPOS_CAPTURA_ESPECIALIDADES
        or scope.get("route") != CAPTURE_ROUTE
        or scope.get("object") is not None
        or scope.get("fingerprint") != ""
        or scope.get("action") != ""
        or scope.get("bindings") != {}
        or scope.get("query") != {}
        or scope.get("source_query") != {}
        or scope.get("context") != {}
        or scope.get("control_context") != {}
        or scope.get("program_fingerprint") != ""
        or type(scope.get("app")) is not bool
        or not isinstance(fields, dict)
        or set(fields) != set(CAPTURE_FIELDS)
        or any(
            not isinstance(fields[name], dict)
            or set(fields[name]) != {"canonical", "multiple"}
            or fields[name]["canonical"] != name or fields[name]["multiple"] is not False
            for name in CAPTURE_FIELDS
        )
    ):
        raise PermissionDenied("El contrato de captura no permite consultar o editar registros anteriores.")
    expected = reverse(CAPTURE_ROUTE, args=[scope["slug"], scope["patient"], scope["tipo"]])
    if scope.get("path") != expected:
        raise PermissionDenied("La captura no corresponde a este paciente o especialidad.")


def validar_solicitud_captura(request):
    """Rechazar campos y contextos ajenos, incluso antes de un reenvío."""
    if (
        set(request.GET) - {"app"}
        or ("app" in request.GET and request.GET.getlist("app") != ["1"])
        or request.FILES
    ):
        raise PermissionDenied("Parámetros de captura no válidos.")
    if request.method in {"GET", "HEAD"}:
        if request.POST or request.body:
            raise PermissionDenied("La consulta no admite contenido adicional.")
        return
    allowed = {*CAPTURE_FIELDS, "estado", "app", "csrfmiddlewaretoken", METADATA_NAME}
    if (
        request.content_type not in {"application/x-www-form-urlencoded", "multipart/form-data"}
        or set(request.POST) - allowed
        or any(len(request.POST.getlist(name)) != 1 for name in request.POST)
        or ("app" in request.POST and request.POST.getlist("app") != ["1"])
        or request.POST.get("estado", "borrador") not in {"borrador", "finalizada"}
    ):
        raise PermissionDenied("Esta captura sólo admite los tres textos autorizados.")


def _regreso(request, empresa, paciente):
    if puede_abrir_expediente_limitado(request.user, empresa):
        route, args = "clinica_paciente_expediente", [empresa.slug, paciente.pk]
    else:
        route, args = "clinica_pacientes", [empresa.slug]
    url = reverse(route, args=args)
    return url + "?app=1" if es_pacientes_app(request, empresa) else url


@login_required
@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
@clinical_workflow_view
@transaction.atomic
def captura_especialidad(request, empresa_slug, paciente_id, tipo):
    empresa = get_object_or_404(Empresa, slug=empresa_slug, activa=True)
    if tipo not in TIPOS_CAPTURA_ESPECIALIDADES:
        raise Http404("Especialidad no disponible para esta captura.")
    if not puede_capturar_especialidad(request.user, empresa, tipo):
        raise PermissionDenied("No tiene permiso para registrar estos textos de especialidad.")
    validar_solicitud_captura(request)
    if request.method == "POST" and not getattr(request, "_clinical_workflow_received", None):
        raise PermissionDenied("Vuelva a abrir la captura antes de guardar para confirmar la solicitud.")
    paciente = get_object_or_404(
        Paciente.objects.only("pk", "empresa_id", "nombre", "foto_perfil"),
        pk=paciente_id, empresa=empresa,
    )
    form = CapturaEspecialidadForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        # Siempre insertar una atención nueva. Ningún identificador ni texto
        # anterior interviene en esta captura.
        historia = HistoriaClinicaEspecialidad(
            empresa=empresa, paciente=paciente, tipo=tipo,
            fecha_atencion=timezone.now(), estado=request.POST.get("estado", "borrador"),
            **{name: form.cleaned_data[name] for name in CAPTURE_FIELDS},
        )
        asignar_autoria_clinica(historia, empresa, request.user)
        actualizar_plan_compartido(historia, nuevo=True)
        historia.save()
        return redirect(_regreso(request, empresa, paciente))
    # La plantilla recibe sólo identificación visual; no puede provocar una
    # lectura diferida de documentos, teléfonos o datos del expediente.
    paciente_visible = SimpleNamespace(
        pk=paciente.pk, id=paciente.pk, empresa_id=empresa.pk,
        nombre=paciente.nombre, foto_perfil=paciente.foto_perfil,
    )
    ahora = timezone.localtime()
    response = render_pacientes_app(
        request, empresa, "clinica/limited_specialty_entry.html", "clinica/mobile_limited_specialty_entry.html", {
            "empresa": empresa, "paciente": paciente_visible, "form": form,
            "tipo": tipo, "tipo_nombre": dict(HistoriaClinicaEspecialidad.TIPO_CHOICES)[tipo],
            "capture_back_url": _regreso(request, empresa, paciente),
            "capture_author": request.user.get_full_name().strip() or request.user.get_username(),
            "capture_date": ahora,
            "capture_reminder_attention": ahora.strftime("%Y-%m-%dT%H:%M"),
        },
    )
    response["Cache-Control"] = "private, no-store"
    patch_vary_headers(response, ("Cookie",))
    return response
