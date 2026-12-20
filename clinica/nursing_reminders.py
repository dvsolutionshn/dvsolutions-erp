"""Acceso al programador de recordatorios sin abrir la ficha general."""

from types import SimpleNamespace

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils import timezone
from django.utils.cache import patch_vary_headers
from django.views.decorators.http import require_safe

from core.clinical_permissions import puede_abrir_expediente_limitado
from core.models import Empresa
from .mobile_patients import es_pacientes_app, render_pacientes_app
from .models import Paciente
from .specialty_reminders import puede_programar_recordatorios_enfermeria


@login_required
@require_safe
def recordatorios_paciente(request, empresa_slug, paciente_id):
    empresa = get_object_or_404(Empresa, slug=empresa_slug, activa=True)
    if not puede_programar_recordatorios_enfermeria(request.user, empresa):
        raise PermissionDenied("No tiene permiso para programar recordatorios de este paciente.")
    if (
        set(request.GET) - {"app"}
        or ("app" in request.GET and request.GET.getlist("app") != ["1"])
        or request.POST or request.FILES or request.body
    ):
        raise PermissionDenied("Parámetros de recordatorios no válidos.")
    paciente = get_object_or_404(
        Paciente.objects.only("id", "empresa_id", "nombre", "foto_perfil"),
        empresa=empresa, pk=paciente_id,
    )
    modo_app = es_pacientes_app(request, empresa)
    if puede_abrir_expediente_limitado(request.user, empresa):
        vista, argumentos, etiqueta = "clinica_paciente_expediente", [empresa.slug, paciente.pk], "Volver al expediente"
    elif request.user.tiene_permiso_erp("puede_ver_datos_generales_paciente", empresa):
        vista, argumentos, etiqueta = "clinica_paciente_detalle", [empresa.slug, paciente.pk], "Volver al expediente"
    elif request.user.tiene_permiso_erp("puede_ver_pacientes", empresa):
        vista, argumentos, etiqueta = "clinica_pacientes", [empresa.slug], "Volver a pacientes"
    elif modo_app:
        vista, argumentos, etiqueta = "agenda_mobile_modules_screen", [empresa.slug], "Volver a funciones"
    else:
        vista, argumentos, etiqueta = "dashboard", [empresa.slug], "Volver al inicio"
    regreso = reverse(vista, args=argumentos)
    if modo_app and vista.startswith("clinica_"):
        regreso += "?app=1"
    # La presentación recibe sólo los datos de identificación visual permitidos.
    paciente_visible = SimpleNamespace(
        pk=paciente.pk, id=paciente.pk, empresa_id=empresa.pk,
        nombre=paciente.nombre, foto_perfil=paciente.foto_perfil,
    )
    respuesta = render_pacientes_app(
        request, empresa, "clinica/nursing_reminders.html", "clinica/mobile_nursing_reminders.html", {
            "empresa": empresa, "paciente": paciente_visible,
            "reminder_attention_default": timezone.localtime().strftime("%Y-%m-%dT%H:%M"),
            "recordatorios_back_url": regreso, "recordatorios_back_label": etiqueta,
        },
    )
    respuesta["Cache-Control"] = "private, no-store"
    patch_vary_headers(respuesta, ("Cookie",))
    return respuesta
