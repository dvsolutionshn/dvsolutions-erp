import calendar
from datetime import date, datetime, timedelta
import logging
import re
import unicodedata
import uuid
import json
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from urllib.parse import quote, urlencode

from django.contrib import messages
from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core import signing
from django.core.exceptions import ValidationError
from django.db.models import Count, Q
from django.db import transaction
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.views.decorators.http import require_POST, require_http_methods

from core.access import interfaz_clinica_activa
from core.models import Empresa
from core.clinical_permissions import datos_paciente_limitados, rol_acciones_v3, rol_clinico_v2
from contabilidad.models import CuentaFinanciera
from contabilidad.services import asegurar_cuentas_financieras_base_honduras
from facturacion.models import (
    BodegaInventario,
    Cliente,
    Factura,
    PagoFactura,
    Producto,
    TipoImpuesto,
)
from clinica.busqueda_pacientes import filtro_identidad_paciente
from clinica.clinical_workflow import clinical_workflow_view
from clinica.models import CitaClinica, Paciente, PacienteFotoEvolucion, PreconsultaClinica, ProfesionalSalud, ServicioClinico
from clinica.restricciones_citas import mensaje_restriccion

from .forms import (
    BloqueoDisponibilidadMedicaForm,
    CampaniaMarketingForm,
    CitaClienteForm,
    ConfiguracionCRMForm,
    PacienteRapidoCitaForm,
    PlantillaMensajeForm,
    ProgramaCamaraHiperbaricaForm,
    ProgramaTerapiaPostQuirurgicaForm,
    SesionCamaraHiperbaricaForm,
    SesionTerapiaPostQuirurgicaForm,
)
from .models import (
    BloqueoDisponibilidadMedica,
    CampaniaMarketing,
    CitaCirugiaFoto,
    CitaCliente,
    ConfiguracionCRM,
    EnvioCampania,
    OpcionServicioAgenda,
    PlantillaMensaje,
    ProgramaCamaraHiperbarica,
    ProgramaTerapiaPostQuirurgica,
    SesionCamaraHiperbarica,
    SesionTerapiaPostQuirurgica,
)
from .availability import citas_afectadas_por_bloqueo
from .appointment_notifications import procesar_notificacion, programar_notificaciones_cita
from .models import NotificacionCitaWhatsApp
from .services import (
    WhatsAppAPIError,
    enviar_imagen_whatsapp,
    enviar_mensaje_whatsapp_texto,
    enviar_plantilla_cita_whatsapp,
    enviar_plantilla_marketing_whatsapp,
    enviar_plantilla_whatsapp,
    subir_media_whatsapp,
)
from .tokens import leer_token_respuesta_cita
from .mobile_modules import construir_contexto_modulos_app, inicio_app_disponible, url_modulos_app
from .mobile_inventory import productos_inventario_app
from .mobile_appointment_controls import (
    autorizar_control_cita_app, es_control_cita_app, render_control_cita_app,
    validar_contexto_control_cita_app, validar_control_cita_app, volver_control_cita_app,
)


logger = logging.getLogger(__name__)

AGENDA_ESPEJO_SERVICIOSMEDICOS = {
    "origen": "hospital_mia",
    "profesional_tokens": ("luis", "gonz"),
}
EMPRESAS_AGENDA_CENTRAL_HOSPITAL_MIA = frozenset({
    "medical_spa",
    "luque_aestetic",
    "serviciosmedicos",
})


def _conflicto_numero_sesion(modelo, programa, numeros, sesion=None, *, fase=None):
    """Busca cualquier registro que ya ocupe una de las sesiones solicitadas."""
    numeros = {numero for numero in numeros if numero}
    if not programa or not numeros:
        return None
    consulta = modelo.objects.filter(programa=programa).filter(
        Q(numero_sesion__in=numeros) | Q(numero_sesion_adicional__in=numeros)
    )
    if fase is not None:
        consulta = consulta.filter(fase=fase)
    if sesion:
        consulta = consulta.exclude(pk=sesion.pk)
    return consulta.order_by("numero_sesion").first()


def _normalizar_texto_agenda(valor):
    texto = unicodedata.normalize("NFKD", valor or "")
    return "".join(caracter for caracter in texto if not unicodedata.combining(caracter)).lower()


def _empresa_origen_agenda(empresa):
    if empresa.slug == "serviciosmedicos":
        origen = Empresa.objects.filter(slug=AGENDA_ESPEJO_SERVICIOSMEDICOS["origen"]).first()
        if origen:
            return origen
    return empresa


def _empresa_origen_agenda_mobile(empresa):
    if empresa.slug in EMPRESAS_AGENDA_CENTRAL_HOSPITAL_MIA:
        origen = Empresa.objects.filter(slug=AGENDA_ESPEJO_SERVICIOSMEDICOS["origen"]).first()
        if origen:
            return origen
    return empresa


def _cita_pertenece_agenda_espejo(cita, empresa):
    if empresa.slug != "serviciosmedicos":
        return True
    nombre = _normalizar_texto_agenda(getattr(cita.profesional_salud, "nombre", "") or cita.responsable)
    return all(token in nombre for token in AGENDA_ESPEJO_SERVICIOSMEDICOS["profesional_tokens"])


def _profesional_pertenece_agenda_espejo(profesional, empresa):
    if empresa.slug != "serviciosmedicos":
        return True
    nombre = _normalizar_texto_agenda(getattr(profesional, "nombre", ""))
    return all(token in nombre for token in AGENDA_ESPEJO_SERVICIOSMEDICOS["profesional_tokens"])


def _puede_gestionar_bloqueos_otros(user, empresa):
    rol_v2 = rol_clinico_v2(user, empresa) or rol_acciones_v3(user, empresa)
    return bool(
        user.is_authenticated
        and user.puede_acceder_empresa(empresa)
        and (
            user.is_superuser
            or user.es_administrador_empresa
            or (
                rol_v2
                and any(
                    user.tiene_permiso_erp(permiso, empresa)
                    for permiso in (
                        "puede_crear_bloqueos_agenda",
                        "puede_editar_bloqueos_agenda",
                        "puede_eliminar_bloqueos_agenda",
                    )
                )
            )
            or user.tiene_permiso_erp("puede_citas", empresa)
            or user.tiene_permiso_erp("puede_configuracion_clinica", empresa)
        )
    )


def _puede_gestionar_bloqueo(user, empresa, profesional):
    if _puede_gestionar_bloqueos_otros(user, empresa):
        return True
    return bool(
        user.is_authenticated
        and user.puede_acceder_empresa(empresa)
        and profesional.usuario_id == user.id
    )


def _limitar_campos_especiales_cita(request, empresa, form):
    """Impide alterar pago/cortesía incluso mediante un POST construido a mano."""
    if not (rol_clinico_v2(request.user, empresa) or rol_acciones_v3(request.user, empresa)):
        return
    for campo, permiso in (
        ("pagada", "puede_marcar_citas_pagadas"),
        ("cortesia", "puede_marcar_citas_cortesia"),
    ):
        autorizado = request.user.tiene_permiso_erp(permiso, empresa)
        if request.method == "POST" and campo in request.POST and not autorizado:
            raise PermissionDenied(f"No tiene permiso para modificar el campo {campo} de la cita.")
        if not autorizado:
            form.fields.pop(campo, None)


def _empresa_desde_slug(empresa_slug):
    return get_object_or_404(Empresa, slug=empresa_slug, activa=True)


def _contacto_paciente_cita(paciente, usuario, *, datos_limitados):
    contacto = {
        "id": paciente.id,
        "nombre": paciente.nombre,
        "no_agendar": paciente.no_agendar,
        "restriccion_mensaje": mensaje_restriccion(paciente, usuario) if paciente.no_agendar else "",
    }
    if not datos_limitados:
        contacto.update({
            "documento": paciente.identidad or "",
            "expediente": paciente.expediente_codigo,
            "telefono": paciente.whatsapp or paciente.telefono or "",
            "correo": paciente.correo or "",
        })
    return contacto


def _proteger_agenda_mobile(request, empresa):
    if not request.user.is_authenticated:
        login_url = reverse("empresa_login", args=[empresa.slug])
        return redirect(f"{login_url}?{urlencode({'next': request.get_full_path()})}")
    if not request.user.puede_acceder_empresa(empresa):
        return HttpResponse("Acceso no autorizado.", status=403)
    tiene_acceso_app = (
        request.user.tiene_permiso_erp("puede_citas", empresa)
        or (rol_acciones_v3(request.user, empresa) and request.user.tiene_permiso_erp("puede_ver_calendario", empresa))
        or request.user.tiene_alguna_permision_facturacion_empresa(empresa)
        or request.user.tiene_alguna_permision_clinica_empresa(empresa)
    )
    if not tiene_acceso_app:
        return HttpResponse("Tu usuario no tiene permiso para usar la app movil de esta empresa.", status=403)
    return None


def _configuracion_crm(empresa):
    return ConfiguracionCRM.objects.get_or_create(empresa=empresa)[0]


def _asegurar_pacientes_empresas_clinicas(empresa):
    if not interfaz_clinica_activa(empresa):
        return
    from clinica.services_pacientes import asegurar_paciente_desde_cliente

    clientes_sin_paciente = (
        Cliente.objects.filter(empresa=empresa, activo=True)
        .exclude(nombre__iexact="Consumidor final")
        .filter(pacientes_clinicos__isnull=True)
        .distinct()
    )
    for cliente in clientes_sin_paciente.iterator():
        asegurar_paciente_desde_cliente(cliente)


def _fecha_agenda(valor):
    try:
        return date.fromisoformat(valor or "")
    except ValueError:
        return timezone.localdate()


def _es_cita_camara_hiperbarica(cita):
    texto = _normalizar_texto_agenda(
        cita.servicio_clinico.nombre if cita.servicio_clinico_id else cita.display_servicio
    )
    return "camara" in texto and "hiperbar" in texto


def _es_cita_terapia_postquirurgica(cita):
    texto = _normalizar_texto_agenda(
        cita.servicio_clinico.nombre if cita.servicio_clinico_id else cita.display_servicio
    )
    return any(
        referencia in texto
        for referencia in ("post cirugia", "post quirurg", "postquirurg")
    )


def _preparar_acceso_atencion_cita(cita):
    """Expone el destino clínico sin trasladar la atención al calendario."""
    fecha = timezone.localtime(cita.fecha_hora).date().isoformat()
    if _es_cita_camara_hiperbarica(cita):
        cita.atencion_url = (
            f"{reverse('agenda_camara_hiperbarica', args=[cita.empresa.slug])}"
            f"?fecha={fecha}&control_camara={cita.id}#documento-camara"
        )
        cita.atencion_label = "Abrir Cámara Hiperbárica"
    elif _es_cita_terapia_postquirurgica(cita):
        cita.atencion_url = (
            f"{reverse('agenda_terapias_postquirurgicas', args=[cita.empresa.slug])}"
            f"?fecha={fecha}&control_terapia={cita.id}#documento-terapia"
        )
        cita.atencion_label = "Abrir Terapias Post Quirúrgicas"
    else:
        cita.atencion_url = ""
        cita.atencion_label = ""
    return cita


def _contexto_terapias_postquirurgicas(empresa, request, fecha_seleccionada, *, cita_control_id=None):
    if empresa.slug != "hospital_mia":
        return {}
    citas = list(
        CitaCliente.objects.filter(
            empresa=empresa, fecha_hora__date=fecha_seleccionada, paciente__isnull=False
        ).select_related("paciente", "servicio_clinico", "profesional_salud").order_by("fecha_hora")
    )
    citas = [cita for cita in citas if _es_cita_terapia_postquirurgica(cita)]
    control_id = str(cita_control_id or request.GET.get("control_terapia") or "").strip()
    cita_control = None
    if control_id:
        try:
            cita_control = next((cita for cita in citas if cita.id == int(control_id)), None)
        except (TypeError, ValueError):
            pass

    programa = sesion = None
    historial = []
    programa_form = sesion_form = None
    numero_desde_cita = numero_actual = None
    if cita_control:
        sesion = SesionTerapiaPostQuirurgica.objects.filter(cita=cita_control).select_related("programa").first()
        programa = sesion.programa if sesion else ProgramaTerapiaPostQuirurgica.objects.filter(
            empresa=empresa, paciente=cita_control.paciente, activo=True
        ).first()
        if programa:
            historial = list(programa.sesiones.select_related("cita", "creado_por", "actualizado_por"))
        fase_actual = sesion.fase if sesion else (
            cita_control.fase_servicio if cita_control.fase_servicio in {1, 2} else 1
        )
        historial_fase = [item for item in historial if item.fase == fase_actual]
        usados = {
            numero
            for item in historial_fase
            for numero in (item.numero_sesion, item.numero_sesion_adicional)
            if numero
        }
        numero_desde_cita = cita_control.sesion_servicio if (cita_control.sesion_servicio or 0) >= 1 else None
        sugerido = numero_desde_cita
        if sugerido in usados and (not sesion or sesion.numero_sesion != sugerido):
            sugerido = None
        sesiones_habilitadas = programa.sesiones_habilitadas if programa else 30
        sugerido = sugerido or next(
            (numero for numero in range(1, sesiones_habilitadas + 1) if numero not in usados),
            sesiones_habilitadas,
        )
        numero_actual = None if sesion and sesion.bloqueada else (sesion.numero_sesion if sesion else sugerido)
        programa_form = ProgramaTerapiaPostQuirurgicaForm(instance=programa)
        sesion_form = SesionTerapiaPostQuirurgicaForm(
            instance=sesion,
            initial={
                "fase": sesion.fase if sesion else fase_actual,
                "numero_sesion": sesion.numero_sesion if sesion else sugerido,
            },
            bloqueada=bool(sesion and sesion.bloqueada),
        )
    if not cita_control:
        fase_actual = 1
        historial_fase = []
        sesiones_habilitadas = 30
    por_numero = {
        numero: item
        for item in historial_fase
        for numero in (item.numero_sesion, item.numero_sesion_adicional)
        if numero
    }
    return {
        "citas_terapias_post": citas,
        "cita_control_terapia": cita_control,
        "programa_terapia": programa,
        "programa_terapia_form": programa_form,
        "sesion_terapia": sesion,
        "sesion_terapia_form": sesion_form,
        "numero_sesion_desde_cita": numero_desde_cita,
        "historial_terapias_post": historial,
        "tablero_sesiones_terapia": [
            {"numero": numero, "registro": por_numero.get(numero), "actual": numero == numero_actual}
            for numero in range(1, sesiones_habilitadas + 1)
        ],
        "fase_terapia_actual": fase_actual,
        "sesiones_terapia_habilitadas": sesiones_habilitadas,
        "paciente_terapia_id": cita_control.paciente_id if cita_control else None,
        "sesiones_terapia_completadas": sum(
            len([numero for numero in (item.numero_sesion, item.numero_sesion_adicional) if numero])
            for item in historial_fase if item.estado == "finalizada"
        ),
    }


def _contexto_control_camara_hyperbarica(
    empresa,
    request,
    fecha_seleccionada,
    *,
    cita_control_id=None,
):
    if empresa.slug != "hospital_mia":
        return {}

    citas_del_dia = (
        CitaCliente.objects.filter(
            empresa=empresa,
            fecha_hora__date=fecha_seleccionada,
            paciente__isnull=False,
        )
        .select_related("paciente", "servicio_clinico", "profesional_salud")
        .order_by("fecha_hora")
    )
    citas_camara = [cita for cita in citas_del_dia if _es_cita_camara_hiperbarica(cita)]

    cita_control = None
    control_id = str(cita_control_id or request.GET.get("control_camara") or "").strip()
    if control_id:
        try:
            cita_control = next((cita for cita in citas_camara if cita.id == int(control_id)), None)
        except (TypeError, ValueError):
            cita_control = None

    programa = None
    sesion = None
    historial = []
    programa_form = None
    sesion_form = None
    if cita_control:
        sesion = (
            SesionCamaraHiperbarica.objects.filter(cita=cita_control)
            .select_related("programa", "creado_por", "actualizado_por")
            .first()
        )
        programa = sesion.programa if sesion else (
            ProgramaCamaraHiperbarica.objects.filter(
                empresa=empresa,
                paciente=cita_control.paciente,
                activo=True,
            ).first()
        )
        if programa:
            historial = list(
                programa.sesiones.select_related("cita", "creado_por", "actualizado_por").order_by("numero_sesion")
            )
        numeros_usados = {
            numero
            for registro in historial
            for numero in (registro.numero_sesion, registro.numero_sesion_adicional)
            if numero
        }
        sugerido = cita_control.sesion_servicio if 1 <= (cita_control.sesion_servicio or 0) <= 22 else None
        if sugerido in numeros_usados and (not sesion or sesion.numero_sesion != sugerido):
            sugerido = None
        if not sugerido:
            sugerido = next((numero for numero in range(1, 23) if numero not in numeros_usados), 22)
        numero_desde_cita = (
            cita_control.sesion_servicio
            if 1 <= (cita_control.sesion_servicio or 0) <= 22
            else None
        )
        programa_form = ProgramaCamaraHiperbaricaForm(instance=programa)
        sesion_form = SesionCamaraHiperbaricaForm(
            instance=sesion,
            initial={"numero_sesion": sesion.numero_sesion if sesion else sugerido},
            bloqueada=bool(sesion and sesion.bloqueada),
        )
    else:
        numero_desde_cita = None

    numero_actual = None
    if cita_control and not (sesion and sesion.estado == "finalizada"):
        numero_actual = sesion.numero_sesion if sesion else (numero_desde_cita or sugerido)

    por_numero = {
        numero: item
        for item in historial
        for numero in (item.numero_sesion, item.numero_sesion_adicional)
        if numero
    }
    contexto = {
        "citas_camara_hiperbarica": citas_camara,
        "cita_control_camara": cita_control,
        "programa_camara": programa,
        "programa_camara_form": programa_form,
        "sesion_camara": sesion,
        "sesion_camara_form": sesion_form,
        "numero_sesion_desde_cita": numero_desde_cita,
        "historial_camara": historial,
        "tablero_sesiones_camara": [
            {
                "numero": numero,
                "registro": por_numero.get(numero),
                "actual": numero == numero_actual,
            }
            for numero in range(1, 23)
        ],
        "sesiones_camara_completadas": sum(
            len([numero for numero in (item.numero_sesion, item.numero_sesion_adicional) if numero])
            for item in historial if item.estado == "finalizada"
        ),
    }
    return contexto


def _contexto_calendario(
    empresa,
    request,
    form,
    *,
    modo_agenda=False,
    vista_predeterminada="mes",
    empresa_agenda=None,
    diferir_contactos_app=False,
):
    from core.clinical_permissions import pacientes_solo_tarjetas

    empresa_agenda = empresa_agenda or _empresa_origen_agenda(empresa)
    agenda_solo_consulta = _agenda_solo_consulta(request.user, empresa)
    agenda_permisos_accion = _permisos_accion_agenda(request.user, empresa)
    agenda_ver_detalles_clinicos = _agenda_ver_detalles_clinicos(request.user, empresa, empresa_agenda)
    es_clinica = bool(
        empresa_agenda.tipo_solucion == "clinica"
        or empresa_agenda.tiene_modulo_activo("clinica_medica")
    )
    agenda_espejo = empresa_agenda.id != empresa.id
    vista = request.GET.get("vista", vista_predeterminada)
    if vista not in {"mes", "semana", "dia", "anio", "agenda", "proximas"}:
        vista = "mes"
    seleccionada = _fecha_agenda(request.GET.get("fecha"))
    filtro_servicio = (request.GET.get("servicio") or "").strip()
    filtro_profesional = (request.GET.get("profesional") or "").strip()
    filtro_estado = (request.GET.get("estado") or "").strip()
    paciente_historial_id = (request.GET.get("paciente_historial") or "").strip()
    meses = ["", "enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre"]
    if vista == "proximas":
        inicio = max(seleccionada, timezone.localdate())
        fin = inicio + timedelta(days=60)
        anterior, siguiente = inicio - timedelta(days=30), inicio + timedelta(days=30)
        titulo_periodo = "Próximas citas"
    elif vista == "agenda":
        inicio = seleccionada
        fin = inicio + timedelta(days=30)
        anterior, siguiente = inicio - timedelta(days=30), inicio + timedelta(days=30)
        titulo_periodo = f"Agenda desde {inicio:%d/%m/%Y}"
    elif vista == "anio":
        inicio = date(seleccionada.year, 1, 1)
        fin = date(seleccionada.year, 12, 31)
        anterior = date(seleccionada.year - 1, seleccionada.month, min(seleccionada.day, 28))
        siguiente = date(seleccionada.year + 1, seleccionada.month, min(seleccionada.day, 28))
        titulo_periodo = str(seleccionada.year)
    elif vista == "mes":
        inicio = seleccionada.replace(day=1)
        fin = (inicio.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
        anterior = (inicio - timedelta(days=1)).replace(day=1)
        siguiente = fin + timedelta(days=1)
        titulo_periodo = f"{meses[seleccionada.month]} {seleccionada.year}"
    elif vista == "semana":
        inicio = seleccionada - timedelta(days=seleccionada.weekday())
        fin = inicio + timedelta(days=6)
        anterior, siguiente = inicio - timedelta(days=7), inicio + timedelta(days=7)
        titulo_periodo = f"{inicio:%d/%m/%Y} — {fin:%d/%m/%Y}"
    else:
        inicio = fin = seleccionada
        anterior, siguiente = seleccionada - timedelta(days=1), seleccionada + timedelta(days=1)
        titulo_periodo = seleccionada.strftime("%d/%m/%Y")

    citas_qs = (
        CitaCliente.objects.filter(
            empresa=empresa_agenda, fecha_hora__date__gte=inicio, fecha_hora__date__lte=fin
        )
        .select_related("cliente", "producto", "paciente", "servicio_clinico", "profesional_salud")
        .order_by("fecha_hora")
    )
    if agenda_ver_detalles_clinicos:
        citas_qs = citas_qs.prefetch_related("fotos_cirugia")
    if agenda_espejo and empresa.slug == "serviciosmedicos":
        citas_qs = citas_qs.filter(Q(profesional_salud__nombre__icontains="Luis") | Q(responsable__icontains="Luis"))
    if filtro_servicio:
        try:
            citas_qs = citas_qs.filter(servicio_clinico_id=int(filtro_servicio))
        except (TypeError, ValueError):
            filtro_servicio = ""
    if filtro_profesional:
        try:
            citas_qs = citas_qs.filter(profesional_salud_id=int(filtro_profesional))
        except (TypeError, ValueError):
            filtro_profesional = ""
    if filtro_estado:
        if filtro_estado in dict(CitaCliente.ESTADO_CHOICES):
            citas_qs = citas_qs.filter(estado=filtro_estado)
        else:
            filtro_estado = ""
    if paciente_historial_id:
        try:
            citas_qs = citas_qs.filter(paciente_id=int(paciente_historial_id))
        except (TypeError, ValueError):
            paciente_historial_id = ""
    citas = [
        _preparar_acceso_atencion_cita(cita)
        for cita in citas_qs
        if _cita_pertenece_agenda_espejo(cita, empresa)
    ]
    bloqueos_qs = (
        BloqueoDisponibilidadMedica.objects.filter(
            empresa=empresa_agenda,
            fecha__lte=fin,
            fecha_fin__gte=inicio,
        )
        .select_related("profesional", "creado_por")
        .order_by("fecha", "hora_inicio", "profesional__nombre")
    )
    if agenda_espejo and empresa.slug == "serviciosmedicos":
        bloqueos_qs = bloqueos_qs.filter(profesional__nombre__icontains="Luis")
    if filtro_profesional:
        bloqueos_qs = bloqueos_qs.filter(profesional_id=int(filtro_profesional))
    bloqueos = list(bloqueos_qs)
    puede_gestionar_otros_bloqueos = _puede_gestionar_bloqueos_otros(request.user, empresa_agenda)
    rol_v2 = rol_clinico_v2(request.user, empresa) or rol_acciones_v3(request.user, empresa)
    puede_crear_bloqueos = bool(
        not rol_v2 or request.user.tiene_permiso_erp("puede_crear_bloqueos_agenda", empresa)
    )
    puede_editar_bloqueos = bool(
        not rol_v2 or request.user.tiene_permiso_erp("puede_editar_bloqueos_agenda", empresa)
    )
    puede_eliminar_bloqueos = bool(
        not rol_v2 or request.user.tiene_permiso_erp("puede_eliminar_bloqueos_agenda", empresa)
    )
    for bloqueo in bloqueos:
        gestion_base = _puede_gestionar_bloqueo(request.user, empresa_agenda, bloqueo.profesional)
        bloqueo.puede_editar = gestion_base and puede_editar_bloqueos
        bloqueo.puede_eliminar = gestion_base and puede_eliminar_bloqueos
    bloqueo_editando = None
    bloqueo_editar_id = (request.GET.get("editar_bloqueo") or "").strip()
    if bloqueo_editar_id:
        try:
            candidato = BloqueoDisponibilidadMedica.objects.select_related("profesional").get(
                empresa=empresa_agenda,
                pk=int(bloqueo_editar_id),
            )
        except (BloqueoDisponibilidadMedica.DoesNotExist, TypeError, ValueError):
            candidato = None
        if candidato and puede_editar_bloqueos and _puede_gestionar_bloqueo(request.user, empresa_agenda, candidato.profesional):
            bloqueo_editando = candidato
    bloqueo_form_kwargs = {
        "empresa": empresa_agenda,
        "usuario": request.user,
        "puede_gestionar_otros": puede_gestionar_otros_bloqueos,
        "instance": bloqueo_editando,
    }
    if not bloqueo_editando:
        bloqueo_form_kwargs["initial"] = {"fecha": seleccionada, "fecha_fin": seleccionada}
    bloqueo_form = BloqueoDisponibilidadMedicaForm(**bloqueo_form_kwargs)
    puede_gestionar_bloqueos_base = bool(
        puede_gestionar_otros_bloqueos
        or ProfesionalSalud.objects.filter(empresa=empresa_agenda, activo=True, usuario=request.user).exists()
    )
    puede_gestionar_bloqueos = puede_gestionar_bloqueos_base and bool(
        puede_crear_bloqueos or (bloqueo_editando and puede_editar_bloqueos)
    )

    filtros_query = urlencode({
        clave: valor
        for clave, valor in {
            "servicio": filtro_servicio,
            "profesional": filtro_profesional,
            "estado": filtro_estado,
            "paciente_historial": paciente_historial_id,
        }.items()
        if valor
    })
    filtros_query = f"&{filtros_query}" if filtros_query else ""
    filtros_activos = bool(filtro_servicio or filtro_profesional or filtro_estado)
    por_fecha = {}
    for cita in citas:
        clave = timezone.localtime(cita.fecha_hora).date()
        por_fecha.setdefault(clave, []).append(cita)
    bloqueos_por_fecha = {}
    for bloqueo in bloqueos:
        dia_bloqueado = max(bloqueo.fecha, inicio)
        ultimo_dia_bloqueado = min(bloqueo.fecha_fin, fin)
        while dia_bloqueado <= ultimo_dia_bloqueado:
            bloqueos_por_fecha.setdefault(dia_bloqueado, []).append(bloqueo)
            dia_bloqueado += timedelta(days=1)

    semanas = []
    if vista == "mes":
        calendario = calendar.Calendar(firstweekday=0)
        for semana in calendario.monthdatescalendar(seleccionada.year, seleccionada.month):
            semanas.append([
                {"fecha": dia, "es_mes": dia.month == seleccionada.month, "es_hoy": dia == timezone.localdate(), "citas": por_fecha.get(dia, []), "bloqueos": bloqueos_por_fecha.get(dia, [])}
                for dia in semana
            ])
    meses_agenda = []
    if vista == "anio":
        for numero_mes in range(1, 13):
            primer_dia = date(seleccionada.year, numero_mes, 1)
            citas_mes = [
                cita for cita in citas
                if timezone.localtime(cita.fecha_hora).date().month == numero_mes
            ]
            meses_agenda.append({
                "fecha": primer_dia,
                "nombre": meses[numero_mes],
                "total": len(citas_mes),
                "citas": citas_mes[:4],
            })
    dias = [
        {"fecha": dia, "es_hoy": dia == timezone.localdate(), "citas": por_fecha.get(dia, []), "bloqueos": bloqueos_por_fecha.get(dia, [])}
        for dia in (inicio + timedelta(days=i) for i in range((fin - inicio).days + 1))
    ]
    paciente_busqueda_inicial = None
    pacientes_busqueda = []
    cliente_busqueda_inicial = None
    clientes_busqueda = []
    paciente_id_inicial = form["paciente"].value() if es_clinica and "paciente" in form.fields else None
    cliente_id_inicial = form["cliente"].value() if not es_clinica and "cliente" in form.fields else None
    datos_limitados = datos_paciente_limitados(request.user, empresa)
    puede_listar_pacientes = not datos_limitados or request.user.tiene_permiso_erp("puede_ver_pacientes", empresa)
    if es_clinica and "paciente" in form.fields:
        campo_paciente = form.fields["paciente"]
        if datos_limitados or agenda_solo_consulta:
            campo_paciente.label_from_instance = lambda paciente: paciente.nombre
        if not puede_listar_pacientes:
            campo_paciente.queryset = campo_paciente.queryset.filter(pk=form.instance.paciente_id)
        # modo_agenda is also used by PC. Only the explicit mobile caller may
        # defer editor choices, after any POST validation has already finished.
        if diferir_contactos_app and modo_agenda and request.method == "GET" and not agenda_solo_consulta:
            from .mobile_pwa_panels import enabled as paneles_pwa_habilitados

            if paneles_pwa_habilitados(empresa):
                campo_paciente.queryset = (campo_paciente.queryset.filter(pk=paciente_id_inicial)
                    if paciente_id_inicial else campo_paciente.queryset.none())
        pacientes_busqueda = [
            {"id": paciente.id, "nombre": paciente.nombre} if agenda_solo_consulta
            else _contacto_paciente_cita(paciente, request.user, datos_limitados=datos_limitados)
            for paciente in campo_paciente.queryset
        ]
    if not agenda_solo_consulta and not es_clinica and "cliente" in form.fields:
        campo_cliente = form.fields["cliente"]
        if not puede_listar_pacientes:
            campo_cliente.queryset = campo_cliente.queryset.filter(pk=form.instance.cliente_id)
        clientes_busqueda = [
            {
                "id": cliente.id,
                "nombre": cliente.nombre,
                **({} if datos_limitados else {
                    "documento": cliente.rtn or "",
                    "expediente": "",
                    "telefono": cliente.telefono_whatsapp or cliente.telefono or "",
                    "correo": cliente.correo or "",
                }),
            }
            for cliente in campo_cliente.queryset
        ]

    paciente_historial = None
    citas_historial_futuras = []
    citas_historial_pasadas = []
    if es_clinica and paciente_historial_id and puede_listar_pacientes:
        try:
            paciente_historial = Paciente.objects.filter(
                empresa=empresa_agenda,
                activo=True,
                id=int(paciente_historial_id),
            ).first()
        except (TypeError, ValueError):
            paciente_historial_id = ""
            paciente_historial = None
    if paciente_historial:
        ahora_historial = timezone.now()
        citas_historial_qs = (
            CitaCliente.objects.filter(empresa=empresa_agenda, paciente=paciente_historial)
            .select_related("paciente", "cliente", "servicio_clinico", "producto", "profesional_salud")
            .order_by("fecha_hora")
        )
        if agenda_ver_detalles_clinicos:
            citas_historial_qs = citas_historial_qs.prefetch_related("fotos_cirugia")
        citas_historial = [
            _preparar_acceso_atencion_cita(cita) for cita in citas_historial_qs
            if _cita_pertenece_agenda_espejo(cita, empresa)
        ]
        citas_historial_futuras = [cita for cita in citas_historial if cita.fecha_hora >= ahora_historial][:25]
        citas_historial_pasadas = [cita for cita in reversed(citas_historial) if cita.fecha_hora < ahora_historial][:25]
    if paciente_id_inicial:
        try:
            paciente_busqueda_inicial = Paciente.objects.filter(
                empresa=empresa_agenda,
                id=paciente_id_inicial,
            ).first()
        except (TypeError, ValueError):
            paciente_busqueda_inicial = None
    if cliente_id_inicial:
        try:
            cliente_busqueda_inicial = Cliente.objects.filter(
                empresa=empresa,
                id=cliente_id_inicial,
            ).first()
        except (TypeError, ValueError):
            cliente_busqueda_inicial = None
    servicios_clinicos_meta = []
    servicios_filtro = []
    profesionales_filtro = []
    if es_clinica:
        servicios_filtro = list(ServicioClinico.objects.filter(empresa=empresa_agenda, activo=True).order_by("nombre"))
        servicios_clinicos_meta = [
            {"id": servicio.id, "nombre": servicio.nombre, "categoria": servicio.categoria, "color_calendario": servicio.color_calendario}
            for servicio in servicios_filtro
        ]
        profesionales_filtro = list(ProfesionalSalud.objects.filter(empresa=empresa_agenda, activo=True).order_by("nombre"))
        if agenda_espejo:
            profesionales_filtro = [
                profesional for profesional in profesionales_filtro
                if _profesional_pertenece_agenda_espejo(profesional, empresa)
            ]

    contexto = {
        "empresa": empresa, "form": form, "citas": citas, "modo_agenda": modo_agenda,
        "agenda_empresa": empresa_agenda,
        "agenda_espejo": agenda_espejo,
        "agenda_solo_consulta": agenda_solo_consulta,
        "agenda_permisos_accion": agenda_permisos_accion,
        "agenda_ver_detalles_clinicos": agenda_ver_detalles_clinicos,
        "solo_tarjetas_pacientes": pacientes_solo_tarjetas(request.user, empresa),
        "datos_paciente_limitados": datos_limitados,
        "vista": vista, "fecha_seleccionada": seleccionada, "titulo_periodo": titulo_periodo,
        "fecha_anterior": anterior, "fecha_siguiente": siguiente, "semanas": semanas, "dias": dias,
        "meses_agenda": meses_agenda,
        "cita_editando": getattr(form, "instance", None) if getattr(form, "instance", None) and form.instance.pk else None,
        "estados_cita": CitaCliente.ESTADO_CHOICES,
        "es_clinica": es_clinica,
        "es_hospital_mia": empresa.slug in CitaClienteForm.EMPRESAS_WHATSAPP_CITAS,
        "permite_crear_tipo_consulta": empresa.slug == "hospital_mia",
        "detalles_agenda_hospital_mia": empresa.slug == "hospital_mia",
        "opciones_tratamiento_agenda": list(
            OpcionServicioAgenda.objects.filter(
                empresa=empresa, categoria="tratamientos", activo=True
            ).order_by("orden", "nombre")
        ) if empresa.slug == "hospital_mia" else [],
        "paciente_rapido_form": PacienteRapidoCitaForm(empresa=empresa_agenda) if es_clinica else None,
        "paciente_busqueda_inicial": paciente_busqueda_inicial,
        "pacientes_busqueda": pacientes_busqueda,
        "cliente_busqueda_inicial": cliente_busqueda_inicial,
        "clientes_busqueda": clientes_busqueda,
        "agenda_contactos_busqueda": pacientes_busqueda if es_clinica else clientes_busqueda,
        "agenda_cirugia_extendida": empresa.slug in CitaClienteForm.EMPRESAS_CIRUGIA_EXTENDIDA,
        "servicios_clinicos_meta": servicios_clinicos_meta,
        "servicios_filtro": servicios_filtro,
        "profesionales_filtro": profesionales_filtro,
        "filtro_servicio": filtro_servicio,
        "filtro_profesional": filtro_profesional,
        "filtro_estado": filtro_estado,
        "filtros_query": filtros_query,
        "filtros_activos": filtros_activos,
        "paciente_historial": paciente_historial,
        "paciente_historial_id": paciente_historial_id,
        "citas_historial_futuras": citas_historial_futuras,
        "citas_historial_pasadas": citas_historial_pasadas,
        "bloqueos": bloqueos,
        "bloqueo_form": bloqueo_form,
        "bloqueo_editando": bloqueo_editando,
        "puede_gestionar_bloqueos": puede_gestionar_bloqueos,
        "puede_crear_bloqueos": puede_gestionar_bloqueos_base and puede_crear_bloqueos,
    }
    return contexto


def _guardar_cita_formulario(request, empresa, form, objeto=None, *, defer_notifications=False):
    detalles = form.cleaned_data.get("detalles_agenda_limpios") or []
    inicios_serie = form.cleaned_data.get("inicios_serie") or []
    if objeto and len(detalles) > 1:
        raise ValueError("Al editar una cita solo puede conservarse una opción por registro.")
    with transaction.atomic():
        cita_base = form.save(commit=False)
        cita_base.empresa = empresa
        if empresa.slug in CitaClienteForm.EMPRESAS_WHATSAPP_CITAS:
            cita_base.enviar_confirmacion_whatsapp = True
            cita_base.recordatorio_semana_whatsapp = True
            cita_base.recordatorio_tres_dias_whatsapp = True
            cita_base.recordatorio_dia_whatsapp = True
        grupo = cita_base.grupo_atencion or (uuid.uuid4() if detalles or inicios_serie else None)
        creadas = []
        if inicios_serie:
            detalle_base = detalles[0] if detalles else {
                "opcion": "",
                "fase": None,
                "sesion": None,
            }
            filas = []
            for indice_serie, inicio_serie in enumerate(inicios_serie):
                detalle_serie = dict(detalle_base)
                detalle_serie["inicio"] = inicio_serie
                if detalle_serie.get("sesion"):
                    detalle_serie["sesion"] += indice_serie
                filas.append(detalle_serie)
        else:
            filas = detalles or [None]
        for indice, detalle in enumerate(filas):
            if indice == 0:
                cita = cita_base
            else:
                cita = CitaCliente(
                    empresa=empresa,
                    cliente=cita_base.cliente,
                    paciente=cita_base.paciente,
                    producto=cita_base.producto,
                    servicio_clinico=cita_base.servicio_clinico,
                    profesional_salud=cita_base.profesional_salud,
                    responsable=cita_base.responsable,
                    estado=cita_base.estado,
                    pagada=cita_base.pagada,
                    cortesia=cita_base.cortesia,
                    virtual=cita_base.virtual,
                    observacion=cita_base.observacion,
                    duracion_minutos=cita_base.duracion_minutos,
                    enviar_confirmacion_whatsapp=False,
                    recordatorio_semana_whatsapp=cita_base.recordatorio_semana_whatsapp,
                    recordatorio_tres_dias_whatsapp=cita_base.recordatorio_tres_dias_whatsapp,
                    recordatorio_dia_whatsapp=cita_base.recordatorio_dia_whatsapp,
                )
            if detalle:
                cita.fecha_hora = detalle["inicio"]
                cita.grupo_atencion = grupo
                cita.opcion_servicio = detalle["opcion"] or None
                cita.fase_servicio = detalle["fase"]
                cita.sesion_servicio = detalle["sesion"]
                cita.titulo = cita.display_servicio
            cita._restriccion_usuario = request.user
            cita.save()
            _sincronizar_cita_clinica(cita)
            creadas.append(cita)
        _guardar_fotos_cirugia_cita(cita_base, form.cleaned_data.get("fotos_cirugia"), request.user)
    def notify_saved_appointments():
        _programar_whatsapp_cita(request, cita_base)
        for cita_adicional in creadas[1:]:
            try:
                programar_notificaciones_cita(cita_adicional)
            except Exception:
                logger.exception("No se pudieron programar recordatorios para la cita %s de una serie", cita_adicional.pk)

    if defer_notifications:
        transaction.on_commit(notify_saved_appointments, robust=True)
    else:
        notify_saved_appointments()
    return cita_base, creadas


def _sincronizar_cita_clinica(cita):
    if not cita.paciente_id:
        return
    estados = {
        "pendiente": "solicitada", "confirmada": "confirmada",
        "realizada": "completada", "cancelada": "cancelada",
    }
    detalle_cirugia = ""
    if cita.cirugia_detalle:
        detalle_cirugia = f"Detalle de cirugia: {cita.cirugia_detalle}"
        if cita.cirugia_fin_estimada:
            detalle_cirugia = (
                f"{detalle_cirugia}\nFin estimado: "
                f"{timezone.localtime(cita.cirugia_fin_estimada):%d/%m/%Y %I:%M %p}."
            )
    observaciones = "\n".join(parte for parte in [detalle_cirugia, cita.observacion or ""] if parte).strip()
    # ``CitaClinica.motivo`` es un CharField de 220 caracteres. Las
    # observaciones acumulan el historial de cancelaciones/reagendamientos y
    # pueden crecer sin limite; copiarlas como motivo provoca un DataError en
    # PostgreSQL. El historial ya se conserva completo en ``observaciones``.
    motivo = (cita.cirugia_detalle or cita.titulo or "")[:220]
    valores = {
        "empresa": cita.empresa,
        "paciente": cita.paciente,
        "profesional": cita.profesional_salud,
        "servicio": cita.servicio_clinico,
        "fecha_hora": cita.fecha_hora,
        "estado": estados.get(cita.estado, "solicitada"),
        "pagada": cita.pagada,
        "cortesia": cita.cortesia,
        "virtual": cita.virtual,
        "canal": "recepcion",
        "motivo": motivo,
        "observaciones": observaciones,
    }
    if cita.cita_clinica_id:
        for campo, valor in valores.items():
            setattr(cita.cita_clinica, campo, valor)
        cita.cita_clinica.save()
    else:
        espejo_clinico = CitaClinica(**valores)
        espejo_clinico._cita_agenda_origen_id = cita.pk
        espejo_clinico.save()
        cita.cita_clinica = espejo_clinico
        cita.save(update_fields=["cita_clinica"])


def _guardar_fotos_cirugia_cita(cita, archivos, usuario):
    if cita.empresa.slug not in CitaClienteForm.EMPRESAS_CIRUGIA_EXTENDIDA or not archivos:
        return
    for archivo in archivos:
        content_type = (getattr(archivo, "content_type", "") or "").lower()
        nombre_archivo = (getattr(archivo, "name", "") or "").lower()
        es_video = content_type.startswith("video/") or nombre_archivo.endswith((".mp4", ".mov", ".webm", ".m4v"))
        es_imagen = content_type.startswith("image/") or nombre_archivo.endswith((".jpg", ".jpeg", ".png", ".webp", ".heic"))
        if not (es_imagen or es_video):
            continue
        adjunto = CitaCirugiaFoto.objects.create(
            cita=cita,
            empresa=cita.empresa,
            imagen=archivo,
            creado_por=usuario,
        )
        if cita.paciente_id:
            descripcion = (
                f"Archivo cargado al programar cirugia el "
                f"{timezone.localtime(cita.fecha_hora):%d/%m/%Y %I:%M %p}."
            )
            if cita.cirugia_detalle:
                descripcion = f"{descripcion}\nDetalle: {cita.cirugia_detalle}"
            datos_evolucion = {
                "empresa": cita.empresa,
                "paciente": cita.paciente,
                "tipo": "preoperatorio",
                "titulo": f"{'Video' if es_video else 'Foto'} antes de operacion - {cita.display_servicio}",
                "descripcion": descripcion,
                "fecha": timezone.now(),
                "creado_por": usuario,
            }
            if es_video:
                datos_evolucion["video"] = adjunto.imagen.name
            else:
                datos_evolucion["imagen"] = adjunto.imagen.name
            PacienteFotoEvolucion.objects.create(**datos_evolucion)


def _programar_whatsapp_cita(request, cita):
    try:
        notificaciones = programar_notificaciones_cita(cita)
        confirmacion = next(
            (item for item in notificaciones if item.tipo == NotificacionCitaWhatsApp.TIPO_CONFIRMACION),
            None,
        )
        if not confirmacion or confirmacion.estado == "enviado":
            return
        resultado = procesar_notificacion(confirmacion.id)
        if resultado.estado == "enviado":
            messages.success(request, "Confirmación de la cita enviada por WhatsApp.")
        elif resultado.estado == "error":
            messages.warning(request, f"La cita se guardó, pero WhatsApp respondió con error: {resultado.ultimo_error}")
    except Exception:
        # Una falla externa de Meta, red o configuración nunca debe impedir que
        # recepción registre la cita. El detalle completo queda en el log.
        logger.exception("No se pudo procesar WhatsApp para la cita %s", cita.pk)
        messages.warning(
            request,
            "La cita se guardó correctamente, pero WhatsApp no pudo procesarse ahora. "
            "El recordatorio podrá reintentarse automáticamente.",
        )


def cita_respuesta_publica(request, token):
    try:
        datos = leer_token_respuesta_cita(token)
    except (signing.BadSignature, signing.SignatureExpired):
        return render(
            request,
            "crm/cita_respuesta_publica.html",
            {"estado_pagina": "invalido"},
            status=410,
        )

    cita = get_object_or_404(
        CitaCliente.objects.select_related(
            "empresa", "paciente", "cliente", "servicio_clinico", "profesional_salud", "cita_clinica"
        ),
        id=datos.get("cita_id"),
        empresa__slug=datos.get("empresa"),
    )
    local = timezone.localtime(cita.fecha_hora)
    contexto = {
        "estado_pagina": "formulario",
        "empresa": cita.empresa,
        "cita": cita,
        "fecha_local": local,
    }
    if request.method == "POST":
        accion = request.POST.get("accion")
        if accion == "confirmar":
            cita.estado = "confirmada"
            nota = f"Paciente confirmó asistencia desde enlace público el {timezone.localtime(timezone.now()):%d/%m/%Y %I:%M %p}."
            cita.observacion = f"{cita.observacion}\n{nota}".strip() if cita.observacion else nota
            cita.save(update_fields=["estado", "observacion"])
            _sincronizar_cita_clinica(cita)
            contexto["estado_pagina"] = "confirmada"
        elif accion == "cancelar":
            motivo = (request.POST.get("motivo") or "").strip()
            cita.estado = "cancelada"
            nota = f"Paciente canceló desde enlace público el {timezone.localtime(timezone.now()):%d/%m/%Y %I:%M %p}."
            if motivo:
                nota = f"{nota} Motivo: {motivo}"
            cita.observacion = f"{cita.observacion}\n{nota}".strip() if cita.observacion else nota
            cita.save(update_fields=["estado", "observacion"])
            cita.notificaciones_whatsapp.filter(estado__in=["pendiente", "error"]).update(estado="omitido")
            _sincronizar_cita_clinica(cita)
            contexto["estado_pagina"] = "cancelada"
        else:
            contexto["error"] = "Selecciona si confirmas o cancelas la cita."
    return render(request, "crm/cita_respuesta_publica.html", contexto)


@login_required
def crm_dashboard(request, empresa_slug):
    empresa = _empresa_desde_slug(empresa_slug)
    hoy = timezone.localdate()
    manana = hoy + timezone.timedelta(days=1)
    config = _configuracion_crm(empresa)
    clientes = Cliente.objects.filter(empresa=empresa, activo=True)
    total_clientes = clientes.count()
    aceptan_promos = clientes.filter(acepta_promociones=True).count()
    tasa_promos = round((aceptan_promos / total_clientes) * 100) if total_clientes else 0
    cumpleanos_manana = clientes.filter(
        fecha_nacimiento__month=manana.month,
        fecha_nacimiento__day=manana.day,
    ).order_by("nombre")
    proximos_cumpleanos = []
    clientes_con_fecha = clientes.exclude(fecha_nacimiento__isnull=True).only(
        "nombre", "telefono", "telefono_whatsapp", "fecha_nacimiento"
    )
    for cliente in clientes_con_fecha:
        try:
            fecha_cumple = cliente.fecha_nacimiento.replace(year=hoy.year)
        except ValueError:
            fecha_cumple = cliente.fecha_nacimiento.replace(year=hoy.year, day=28)
        if fecha_cumple < hoy:
            try:
                fecha_cumple = fecha_cumple.replace(year=hoy.year + 1)
            except ValueError:
                fecha_cumple = fecha_cumple.replace(year=hoy.year + 1, day=28)
        dias_faltantes = (fecha_cumple - hoy).days
        if 0 <= dias_faltantes <= 30:
            proximos_cumpleanos.append({
                "cliente": cliente,
                "fecha": fecha_cumple,
                "dias": dias_faltantes,
            })
    proximos_cumpleanos = sorted(proximos_cumpleanos, key=lambda item: (item["dias"], item["cliente"].nombre))[:8]
    fecha_alerta = hoy + timezone.timedelta(days=config.dias_alerta_producto)
    productos_alerta = Producto.objects.filter(
        empresa=empresa,
        activo=True,
        fecha_alerta__isnull=False,
        fecha_alerta__lte=fecha_alerta,
    ).order_by("fecha_alerta")[:8]
    etiquetas_fuente = {
        "facebook": "Facebook",
        "instagram": "Instagram",
        "x": "X",
        "tiktok": "TikTok",
        "youtube": "YouTube",
        "google": "Google",
        "whatsapp": "WhatsApp",
        "referencia": "Referencia",
        "otro": "Otro",
    }
    fuentes_preconsulta = [
        {
            "fuente": etiquetas_fuente.get(item["datos_generales__referido_por"], item["datos_generales__referido_por"] or "No indicado"),
            "total": item["total"],
        }
        for item in PreconsultaClinica.objects.filter(
            empresa=empresa,
            datos_generales__referido_por__isnull=False,
        )
        .exclude(datos_generales__referido_por="")
        .values("datos_generales__referido_por")
        .annotate(total=Count("id"))
        .order_by("-total", "datos_generales__referido_por")[:8]
    ]
    return render(
        request,
        "crm/dashboard.html",
        {
            "empresa": empresa,
            "config": config,
            "resumen": {
                "clientes": total_clientes,
                "aceptan_promos": aceptan_promos,
                "tasa_promos": tasa_promos,
                "campanias": CampaniaMarketing.objects.filter(empresa=empresa).count(),
                "campanias_enviadas": CampaniaMarketing.objects.filter(empresa=empresa, estado="enviada").count(),
                "plantillas_activas": PlantillaMensaje.objects.filter(empresa=empresa, activa=True).count(),
            },
            "cumpleanos_manana": cumpleanos_manana,
            "proximos_cumpleanos": proximos_cumpleanos,
            "productos_alerta": productos_alerta,
            "fuentes_preconsulta": fuentes_preconsulta,
        },
    )


@login_required
def configuracion_crm(request, empresa_slug):
    from .mobile_crm_configuration import (
        adaptar_formulario_crm_app, autorizar_configuracion_crm_app,
        contexto_configuracion_crm_app, es_configuracion_crm_app,
        render_configuracion_crm_app, volver_configuracion_crm_app,
    )

    empresa = _empresa_desde_slug(empresa_slug)
    modo_app = es_configuracion_crm_app(request)
    if modo_app:
        autorizar_configuracion_crm_app(request, empresa)
    if modo_app and request.method in {"GET", "HEAD"}:
        config = ConfiguracionCRM.objects.filter(empresa=empresa).first() or ConfiguracionCRM(empresa=empresa)
    else:
        # POST conserva el inicializador original, incluso antes de validar.
        config = _configuracion_crm(empresa)
    contexto_app = contexto_configuracion_crm_app(request, empresa, config) if modo_app else None
    form = ConfiguracionCRMForm(request.POST or None, instance=config)
    if modo_app:
        adaptar_formulario_crm_app(form)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Configuracion CRM actualizada correctamente.")
        if modo_app:
            return volver_configuracion_crm_app(empresa)
        return redirect("crm_dashboard", empresa_slug=empresa.slug)
    if modo_app:
        return render_configuracion_crm_app(request, form, contexto_app)
    response = render(
        request,
        "crm/form.html",
        {
            "empresa": empresa,
            "form": form,
            "titulo": "Configuracion CRM",
            "meta_whatsapp_app_id": settings.META_WHATSAPP_APP_ID,
            "meta_whatsapp_config_id": settings.META_WHATSAPP_CONFIG_ID,
            "meta_whatsapp_graph_version": settings.META_WHATSAPP_GRAPH_VERSION,
            "meta_whatsapp_ready": bool(
                settings.META_WHATSAPP_APP_ID
                and settings.META_WHATSAPP_CONFIG_ID
                and settings.META_WHATSAPP_APP_SECRET
            ),
        },
    )
    response["Cross-Origin-Opener-Policy"] = "same-origin-allow-popups"
    return response


@login_required
@require_POST
def conectar_whatsapp_meta(request, empresa_slug):
    from .mobile_crm_configuration import denegar_accion_crm_no_adaptada_app

    denegar_accion_crm_no_adaptada_app(request)
    empresa = _empresa_desde_slug(empresa_slug)
    if not settings.META_WHATSAPP_APP_SECRET:
        return JsonResponse(
            {"ok": False, "error": "Falta configurar el secreto de la app de Meta en el servidor."},
            status=503,
        )

    try:
        payload = json.loads(request.body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return JsonResponse({"ok": False, "error": "Respuesta de Meta no valida."}, status=400)

    denegar_accion_crm_no_adaptada_app(request, payload)
    code = str(payload.get("code") or "").strip()
    waba_id = str(payload.get("waba_id") or "").strip()
    phone_number_id = str(payload.get("phone_number_id") or "").strip()
    if not code or not waba_id or not phone_number_id:
        return JsonResponse({"ok": False, "error": "Meta no devolvio todos los datos del numero."}, status=400)

    query = urlencode(
        {
            "client_id": settings.META_WHATSAPP_APP_ID,
            "client_secret": settings.META_WHATSAPP_APP_SECRET,
            "code": code,
        }
    )
    token_url = f"https://graph.facebook.com/{settings.META_WHATSAPP_GRAPH_VERSION}/oauth/access_token?{query}"
    try:
        with urlopen(Request(token_url, method="GET"), timeout=20) as response:
            token_payload = json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        logger.warning("Meta Embedded Signup token exchange failed: HTTP %s", exc.code)
        return JsonResponse({"ok": False, "error": "Meta no pudo completar la autorizacion."}, status=502)
    except (URLError, TimeoutError, UnicodeDecodeError, json.JSONDecodeError):
        logger.exception("Meta Embedded Signup token exchange failed")
        return JsonResponse({"ok": False, "error": "No fue posible comunicarse con Meta."}, status=502)

    access_token = str(token_payload.get("access_token") or "").strip()
    if not access_token:
        return JsonResponse({"ok": False, "error": "Meta no entrego el token de acceso."}, status=502)

    phone_url = (
        f"https://graph.facebook.com/{settings.META_WHATSAPP_GRAPH_VERSION}/"
        f"{quote(phone_number_id, safe='')}?fields=id,display_phone_number,verified_name"
    )
    try:
        phone_request = Request(
            phone_url,
            headers={"Authorization": f"Bearer {access_token}"},
            method="GET",
        )
        with urlopen(phone_request, timeout=20) as response:
            phone_payload = json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        logger.warning("Meta phone verification failed: HTTP %s", exc.code)
        return JsonResponse({"ok": False, "error": "Meta no pudo verificar el numero autorizado."}, status=502)
    except (URLError, TimeoutError, UnicodeDecodeError, json.JSONDecodeError):
        logger.exception("Meta phone verification failed")
        return JsonResponse({"ok": False, "error": "No fue posible verificar el numero con Meta."}, status=502)

    verified_phone_id = str(phone_payload.get("id") or "").strip()
    display_phone_number = str(phone_payload.get("display_phone_number") or "").strip()
    if verified_phone_id != phone_number_id or not display_phone_number:
        return JsonResponse({"ok": False, "error": "Meta devolvio un numero diferente al autorizado."}, status=502)

    config = _configuracion_crm(empresa)
    config.whatsapp_business_account_id = waba_id
    config.whatsapp_phone_number_id = phone_number_id
    config.whatsapp_numero_conectado = display_phone_number
    config.whatsapp_token = access_token
    config.whatsapp_activo = True
    config.save(
        update_fields=[
            "whatsapp_business_account_id",
            "whatsapp_phone_number_id",
            "whatsapp_numero_conectado",
            "whatsapp_token",
            "whatsapp_activo",
        ]
    )
    return JsonResponse({
        "ok": True,
        "message": f"Numero real {display_phone_number} conectado correctamente.",
        "display_phone_number": display_phone_number,
    })


@login_required
@require_POST
def enviar_prueba_whatsapp(request, empresa_slug):
    from .mobile_crm_configuration import denegar_accion_crm_no_adaptada_app

    denegar_accion_crm_no_adaptada_app(request)
    empresa = _empresa_desde_slug(empresa_slug)
    config = _configuracion_crm(empresa)
    if not config.whatsapp_activo:
        messages.error(request, "Activa WhatsApp en la configuracion CRM antes de enviar pruebas.")
        return redirect("crm_configuracion", empresa_slug=empresa.slug)
    try:
        respuesta = enviar_plantilla_whatsapp(config, config.whatsapp_numero_prueba)
        messages.success(request, f"Prueba enviada correctamente. Respuesta Meta: {respuesta}")
    except WhatsAppAPIError as exc:
        messages.error(request, f"No se pudo enviar la prueba WhatsApp. {exc}")
    return redirect("crm_configuracion", empresa_slug=empresa.slug)


@login_required
def plantillas(request, empresa_slug):
    empresa = _empresa_desde_slug(empresa_slug)
    plantilla_id = request.POST.get("plantilla_id") or request.GET.get("editar")
    plantilla_obj = get_object_or_404(PlantillaMensaje, id=plantilla_id, empresa=empresa) if plantilla_id else None
    form = PlantillaMensajeForm(request.POST or None, request.FILES or None, instance=plantilla_obj)
    if request.method == "POST" and form.is_valid():
        plantilla = form.save(commit=False)
        plantilla.empresa = empresa
        plantilla.save()
        messages.success(request, "Plantilla actualizada correctamente." if plantilla_obj else "Plantilla guardada correctamente.")
        return redirect("crm_plantillas", empresa_slug=empresa.slug)
    plantillas_qs = PlantillaMensaje.objects.filter(empresa=empresa)
    resumen_tipos = {
        "total": plantillas_qs.count(),
        "activas": plantillas_qs.filter(activa=True).count(),
        "cumpleanos": plantillas_qs.filter(tipo="cumpleanos", activa=True).count(),
        "promocion": plantillas_qs.filter(tipo="promocion", activa=True).count(),
    }
    return render(
        request,
        "crm/plantillas.html",
        {
            "empresa": empresa,
            "form": form,
            "plantillas": plantillas_qs,
            "plantilla_obj": plantilla_obj,
            "resumen_tipos": resumen_tipos,
        },
    )


@login_required
def campanias(request, empresa_slug):
    empresa = _empresa_desde_slug(empresa_slug)
    campanias_qs = CampaniaMarketing.objects.filter(empresa=empresa).select_related("plantilla")
    return render(request, "crm/campanias.html", {"empresa": empresa, "campanias": campanias_qs})


@login_required
def crear_campania(request, empresa_slug):
    empresa = _empresa_desde_slug(empresa_slug)
    form = CampaniaMarketingForm(request.POST or None, empresa=empresa)
    if request.method == "POST" and form.is_valid():
        campania = form.save(commit=False)
        campania.empresa = empresa
        campania.creado_por = request.user
        campania.save()
        messages.success(request, "Campania creada correctamente.")
        return redirect("crm_ver_campania", empresa_slug=empresa.slug, campania_id=campania.id)
    return render(request, "crm/form.html", {"empresa": empresa, "form": form, "titulo": "Nueva Campania"})


@login_required
def ver_campania(request, empresa_slug, campania_id):
    empresa = _empresa_desde_slug(empresa_slug)
    campania = get_object_or_404(CampaniaMarketing.objects.select_related("plantilla"), id=campania_id, empresa=empresa)
    envios = campania.envios.select_related("cliente")
    return render(request, "crm/ver_campania.html", {"empresa": empresa, "campania": campania, "envios": envios})


@login_required
@require_POST
def preparar_envios_campania(request, empresa_slug, campania_id):
    empresa = _empresa_desde_slug(empresa_slug)
    campania = get_object_or_404(CampaniaMarketing.objects.select_related("plantilla"), id=campania_id, empresa=empresa)
    if not campania.plantilla:
        messages.error(request, "La campania necesita una plantilla para preparar envios.")
        return redirect("crm_ver_campania", empresa_slug=empresa.slug, campania_id=campania.id)
    creados = 0
    for cliente in campania.clientes_objetivo():
        envio, creado = EnvioCampania.objects.get_or_create(
            campania=campania,
            cliente=cliente,
            canal=campania.plantilla.canal if campania.plantilla.canal != "ambos" else "whatsapp",
            defaults={"mensaje": campania.plantilla.render(cliente=cliente), "estado": "preparado"},
        )
        if creado:
            creados += 1
        elif envio.estado == "pendiente":
            envio.mensaje = campania.plantilla.render(cliente=cliente)
            envio.estado = "preparado"
            envio.save(update_fields=["mensaje", "estado"])
    messages.success(request, f"Envios preparados para {creados} cliente(s) nuevos.")
    return redirect("crm_ver_campania", empresa_slug=empresa.slug, campania_id=campania.id)


def _resumen_promocion(campania, envio):
    mensaje = (envio.mensaje or "").replace("\r", " ").replace("\n", " ").strip()
    if mensaje:
        return mensaje[:900]
    if campania.plantilla and campania.plantilla.mensaje:
        return campania.plantilla.mensaje[:900]
    return campania.nombre


def _vigencia_promocion(campania):
    if campania.fecha_programada:
        return timezone.localtime(campania.fecha_programada).strftime("%d/%m/%Y")
    return "por tiempo limitado"


def _enlace_whatsapp_empresa(config, empresa):
    numero = "".join(ch for ch in (config.whatsapp_numero_prueba or "") if ch.isdigit())
    if numero:
        return f"https://wa.me/{numero}"
    slug = getattr(empresa, "slug", "") or "empresa"
    return f"responde a este mensaje o visita el enlace de {slug}"


@login_required
@require_POST
def enviar_campania_plantilla_prueba(request, empresa_slug, campania_id):
    empresa = _empresa_desde_slug(empresa_slug)
    config = _configuracion_crm(empresa)
    campania = get_object_or_404(CampaniaMarketing.objects.select_related("plantilla"), id=campania_id, empresa=empresa)
    if not config.whatsapp_activo:
        messages.error(request, "Activa WhatsApp Cloud API en la configuracion CRM antes de enviar la prueba masiva.")
        return redirect("crm_ver_campania", empresa_slug=empresa.slug, campania_id=campania.id)

    envios = campania.envios.select_related("cliente")
    if not envios.exists():
        messages.error(request, "No hay envios preparados. Primero prepara los mensajes para todos.")
        return redirect("crm_ver_campania", empresa_slug=empresa.slug, campania_id=campania.id)

    enviados = 0
    errores = 0
    nombre_plantilla = config.whatsapp_plantilla_prueba or "hello_world"
    idioma = config.whatsapp_idioma_plantilla or "en_US"
    for envio in envios:
        numero = envio.cliente.telefono_whatsapp or envio.cliente.telefono
        try:
            respuesta = enviar_plantilla_whatsapp(config, numero, nombre_plantilla=nombre_plantilla, idioma=idioma)
            envio.estado = "enviado"
            envio.respuesta = f"Prueba plantilla {nombre_plantilla}: {respuesta}"
            envio.fecha_envio = timezone.now()
            envio.save(update_fields=["estado", "respuesta", "fecha_envio"])
            enviados += 1
        except WhatsAppAPIError as exc:
            envio.estado = "error"
            envio.respuesta = f"Prueba plantilla {nombre_plantilla}: {exc}"
            envio.save(update_fields=["estado", "respuesta"])
            errores += 1

    if errores:
        messages.warning(request, f"Prueba masiva procesada: {enviados} enviado(s), {errores} con error.")
    else:
        messages.success(request, f"Prueba masiva enviada correctamente a {enviados} cliente(s) con {nombre_plantilla}.")
    return redirect("crm_ver_campania", empresa_slug=empresa.slug, campania_id=campania.id)


@login_required
@require_POST
def enviar_campania_whatsapp_api(request, empresa_slug, campania_id):
    empresa = _empresa_desde_slug(empresa_slug)
    config = _configuracion_crm(empresa)
    campania = get_object_or_404(CampaniaMarketing.objects.select_related("plantilla"), id=campania_id, empresa=empresa)
    if not config.whatsapp_activo:
        messages.error(request, "Activa WhatsApp Cloud API en la configuracion CRM antes de enviar campanias.")
        return redirect("crm_ver_campania", empresa_slug=empresa.slug, campania_id=campania.id)

    envios = campania.envios.select_related("cliente").exclude(estado="enviado")
    if not envios.exists():
        messages.error(request, "No hay envios pendientes. Primero prepara los mensajes para todos.")
        return redirect("crm_ver_campania", empresa_slug=empresa.slug, campania_id=campania.id)

    media_id = None
    if campania.plantilla and campania.plantilla.imagen_promocional:
        try:
            media_id = subir_media_whatsapp(config, campania.plantilla.imagen_promocional)
        except WhatsAppAPIError as exc:
            messages.error(request, f"No se pudo subir la imagen promocional a WhatsApp. {exc}")
            return redirect("crm_ver_campania", empresa_slug=empresa.slug, campania_id=campania.id)

    enviados = 0
    errores = 0
    usar_plantilla_marketing = bool(config.whatsapp_plantilla_marketing)
    for envio in envios:
        numero = envio.cliente.telefono_whatsapp or envio.cliente.telefono
        try:
            if usar_plantilla_marketing:
                respuesta = enviar_plantilla_marketing_whatsapp(
                    config,
                    numero,
                    nombre_cliente=envio.cliente.nombre,
                    promocion=_resumen_promocion(campania, envio),
                    vigencia=_vigencia_promocion(campania),
                    enlace=_enlace_whatsapp_empresa(config, empresa),
                    media_id=media_id,
                )
            elif media_id:
                respuesta = enviar_imagen_whatsapp(config, numero, media_id, envio.mensaje)
            else:
                respuesta = enviar_mensaje_whatsapp_texto(config, numero, envio.mensaje)
            envio.estado = "enviado"
            envio.respuesta = str(respuesta)
            envio.fecha_envio = timezone.now()
            envio.save(update_fields=["estado", "respuesta", "fecha_envio"])
            enviados += 1
        except WhatsAppAPIError as exc:
            envio.estado = "error"
            envio.respuesta = str(exc)
            envio.save(update_fields=["estado", "respuesta"])
            errores += 1

    if errores:
        messages.warning(request, f"Campania procesada: {enviados} enviado(s), {errores} con error.")
    else:
        campania.estado = "enviada"
        campania.save(update_fields=["estado"])
        messages.success(request, f"Campania enviada correctamente a {enviados} cliente(s).")
    return redirect("crm_ver_campania", empresa_slug=empresa.slug, campania_id=campania.id)


def _permisos_accion_agenda(usuario, empresa):
    from core.clinical_permissions import rol_clinico_granular
    from core.read_only_permissions import rol_solo_lectura

    campos = {
        "crear": "puede_crear_citas", "editar": "puede_editar_citas",
        "reagendar": "puede_reagendar_citas", "cancelar": "puede_cancelar_citas",
        "estado": "puede_cambiar_estado_citas", "eliminar": "puede_eliminar_citas",
    }
    if rol_solo_lectura(usuario, empresa, "agenda"):
        return dict.fromkeys(campos, False)
    if not (rol_clinico_granular(usuario, empresa) or rol_acciones_v3(usuario, empresa)):
        return dict.fromkeys(campos, True)
    if not rol_acciones_v3(usuario, empresa):
        for accion in ("reagendar", "cancelar", "estado"):
            campos[accion] = "puede_editar_citas"
    return {accion: usuario.tiene_permiso_erp(campo, empresa) for accion, campo in campos.items()}


def _agenda_ver_detalles_clinicos(usuario, empresa, empresa_agenda):
    from core.clinical_permissions import pacientes_solo_tarjetas

    return (
        not _agenda_solo_consulta(usuario, empresa)
        and not pacientes_solo_tarjetas(usuario, empresa)
        and (
            empresa.pk == empresa_agenda.pk
            or usuario.puede_acceder_empresa(empresa_agenda)
            and not pacientes_solo_tarjetas(usuario, empresa_agenda)
        )
    )


def _agenda_solo_consulta(usuario, empresa):
    from core.clinical_permissions import EMPRESAS_CLINICAS_CON_ROLES, rol_clinico_granular
    from core.read_only_permissions import rol_solo_lectura

    if rol_solo_lectura(usuario, empresa, "agenda"):
        return True
    if empresa.slug not in EMPRESAS_CLINICAS_CON_ROLES or not (
        rol_clinico_granular(usuario, empresa) or rol_acciones_v3(usuario, empresa)
    ):
        return False
    permisos_operativos = (
        "puede_crear_citas", "puede_editar_citas", "puede_reagendar_citas",
        "puede_cambiar_estado_citas", "puede_cancelar_citas", "puede_eliminar_citas",
        "puede_marcar_citas_pagadas", "puede_marcar_citas_cortesia",
        "puede_crear_bloqueos_agenda", "puede_editar_bloqueos_agenda", "puede_eliminar_bloqueos_agenda",
    )
    return usuario.tiene_permiso_erp("puede_ver_calendario", empresa) and not any(
        usuario.tiene_permiso_erp(permiso, empresa) for permiso in permisos_operativos
    )


def _formulario_agenda(request, empresa, empresa_agenda=None):
    from core.clinical_permissions import pacientes_solo_tarjetas

    empresa_agenda = empresa_agenda or empresa
    solo_consulta = _agenda_solo_consulta(request.user, empresa)
    if solo_consulta and request.method not in {"GET", "HEAD", "OPTIONS"}:
        raise PermissionDenied("Tu rol solo puede consultar las citas.")
    permisos = _permisos_accion_agenda(request.user, empresa)
    solo_tarjetas = pacientes_solo_tarjetas(request.user, empresa)
    if empresa.pk != empresa_agenda.pk and solo_tarjetas:
        permisos = dict.fromkeys(permisos, False)
    if request.method == "POST":
        cita_id = request.POST.get("cita_id")
        if not permisos["editar" if cita_id else "crear"]:
            raise PermissionDenied("Tu rol no tiene permiso para guardar esta cita.")
    else:
        cita_id = request.GET.get("editar") if permisos["editar"] and not solo_consulta else None
    objeto = get_object_or_404(CitaCliente, empresa=empresa_agenda, id=cita_id) if cita_id else None
    if request.method == "POST":
        estado_anterior = objeto.estado if objeto else "pendiente"
        estado_nuevo = request.POST.get("estado") or estado_anterior
        if estado_nuevo != estado_anterior and not permisos["cancelar" if estado_nuevo == "cancelada" else "estado"]:
            raise PermissionDenied("Tu rol no tiene permiso para cambiar el estado de esta cita.")
    form = CitaClienteForm(
        request.POST or None, request.FILES or None, empresa=empresa_agenda, instance=objeto, usuario=request.user,
        ocultar_datos_clinicos=not _agenda_ver_detalles_clinicos(request.user, empresa, empresa_agenda),
        permitir_motivo_consulta=solo_tarjetas and permisos["editar" if objeto else "crear"],
    )
    _limitar_campos_especiales_cita(request, empresa, form)
    if not permisos["estado"] and not permisos["cancelar"]:
        form.fields.pop("estado", None)
    elif "estado" in form.fields and not permisos["cancelar"] and (not objeto or objeto.estado != "cancelada"):
        form.fields["estado"].choices = [
            (valor, etiqueta) for valor, etiqueta in form.fields["estado"].choices if valor != "cancelada"
        ]
    return form, objeto


@login_required
def citas(request, empresa_slug):
    empresa = _empresa_desde_slug(empresa_slug)
    form, objeto = _formulario_agenda(request, empresa)
    if request.method == "POST" and form.is_valid():
        try:
            cita, creadas = _guardar_cita_formulario(request, empresa, form, objeto)
        except ValidationError as exc:
            form.add_error(None, exc)
        else:
            messages.success(request, f"{len(creadas)} cita(s) guardada(s) correctamente.")
            return redirect("crm_citas", empresa_slug=empresa.slug)
    return render(request, "crm/citas.html", _contexto_calendario(empresa, request, form))


@login_required
def agenda_citas(request, empresa_slug):
    from core.clinical_permissions import pacientes_solo_tarjetas

    empresa = _empresa_desde_slug(empresa_slug)
    if not _agenda_solo_consulta(request.user, empresa):
        _asegurar_pacientes_empresas_clinicas(empresa)
    form, objeto = _formulario_agenda(request, empresa)
    if request.method == "POST" and form.is_valid():
        try:
            cita, creadas = _guardar_cita_formulario(request, empresa, form, objeto)
        except ValidationError as exc:
            form.add_error(None, exc)
        else:
            messages.success(request, "Cita actualizada correctamente." if objeto else f"{len(creadas)} cita(s) guardada(s) correctamente.")
            return redirect("agenda_citas", empresa_slug=empresa.slug)
    origen = empresa if pacientes_solo_tarjetas(request.user, empresa) else None
    return render(request, "crm/citas.html", _contexto_calendario(
        empresa, request, form, modo_agenda=True, empresa_agenda=origen,
    ))


@login_required
@require_POST
def guardar_bloqueo_disponibilidad(request, empresa_slug):
    from .mobile_availability import (
        es_disponibilidad_app, preparar_disponibilidad_app,
        render_disponibilidad_app, validar_citas_disponibilidad_app,
        volver_disponibilidad_app,
    )

    empresa = _empresa_desde_slug(empresa_slug)
    modo_app = es_disponibilidad_app(request, empresa)
    empresa_agenda = preparar_disponibilidad_app(request, empresa) if modo_app else _empresa_origen_agenda(empresa)
    bloqueo_id = (request.POST.get("bloqueo_id") or "").strip()
    bloqueo = None
    if bloqueo_id:
        bloqueo = get_object_or_404(
            BloqueoDisponibilidadMedica.objects.select_related("profesional"),
            empresa=empresa_agenda,
            pk=bloqueo_id,
        )
        if not _puede_gestionar_bloqueo(request.user, empresa_agenda, bloqueo.profesional):
            return HttpResponse("No tiene permiso para editar este bloqueo.", status=403)
    puede_otros = _puede_gestionar_bloqueos_otros(request.user, empresa_agenda)
    form = BloqueoDisponibilidadMedicaForm(
        request.POST,
        empresa=empresa_agenda,
        usuario=request.user,
        puede_gestionar_otros=puede_otros,
        instance=bloqueo,
    )
    if form.is_valid():
        profesional = form.cleaned_data["profesional"]
        if not _puede_gestionar_bloqueo(request.user, empresa_agenda, profesional):
            return HttpResponse("No tiene permiso para gestionar bloqueos de este profesional.", status=403)
        if modo_app:
            validar_citas_disponibilidad_app(empresa_agenda, profesional)
        afectadas = citas_afectadas_por_bloqueo(
            empresa=empresa_agenda,
            profesional=profesional,
            fecha=form.cleaned_data["fecha"],
            fecha_fin=form.cleaned_data["fecha_fin"],
            dia_completo=form.cleaned_data["dia_completo"],
            hora_inicio=form.cleaned_data.get("hora_inicio"),
            hora_fin=form.cleaned_data.get("hora_fin"),
        )
        if afectadas and request.POST.get("confirmar_conflictos") != "1":
            if modo_app:
                return render_disponibilidad_app(request, empresa, empresa_agenda, form, bloqueo, afectadas)
            return render(
                request,
                "crm/bloqueo_disponibilidad_form.html",
                {
                    "empresa": empresa,
                    "empresa_agenda": empresa_agenda,
                    "bloqueo_form": form,
                    "bloqueo": bloqueo,
                    "citas_afectadas": afectadas,
                },
            )
        registro = _guardar_bloqueo_formulario(form, empresa_agenda, request.user)
        messages.success(
            request,
            "Bloqueo de disponibilidad actualizado." if bloqueo else "Horario marcado como No disponible.",
        )
        if modo_app:
            return volver_disponibilidad_app(request, empresa, registro.fecha)
        if request.POST.get("regresar_a") == "app":
            return redirect(
                f"{reverse('agenda_mobile', args=[empresa.slug])}?vista=dia&fecha={registro.fecha.isoformat()}#disponibilidad-medica"
            )
        return redirect(
            f"{reverse('agenda_citas', args=[empresa.slug])}?vista=dia&fecha={registro.fecha.isoformat()}#disponibilidad-medica"
        )
    if modo_app:
        return render_disponibilidad_app(request, empresa, empresa_agenda, form, bloqueo, status=400)
    return render(
        request,
        "crm/bloqueo_disponibilidad_form.html",
        {
            "empresa": empresa,
            "empresa_agenda": empresa_agenda,
            "bloqueo_form": form,
            "bloqueo": bloqueo,
            "citas_afectadas": [],
        },
        status=400,
    )


def _guardar_bloqueo_formulario(form, empresa, usuario):
    """Original availability save after permission/conflict confirmation."""
    registro = form.save(commit=False)
    registro.empresa = empresa
    if not registro.creado_por_id:
        registro.creado_por = usuario
    registro.save()
    return registro


@login_required
@require_POST
def eliminar_bloqueo_disponibilidad(request, empresa_slug, bloqueo_id):
    from .mobile_availability import es_disponibilidad_app, preparar_disponibilidad_app, volver_disponibilidad_app

    empresa = _empresa_desde_slug(empresa_slug)
    modo_app = es_disponibilidad_app(request, empresa)
    empresa_agenda = preparar_disponibilidad_app(
        request, empresa, eliminar=True, bloqueo_id=bloqueo_id,
    ) if modo_app else _empresa_origen_agenda(empresa)
    bloqueo = get_object_or_404(
        BloqueoDisponibilidadMedica.objects.select_related("profesional"),
        empresa=empresa_agenda,
        pk=bloqueo_id,
    )
    if not _puede_gestionar_bloqueo(request.user, empresa_agenda, bloqueo.profesional):
        return HttpResponse("No tiene permiso para eliminar este bloqueo.", status=403)
    fecha = bloqueo.fecha.isoformat()
    bloqueo.delete()
    messages.success(request, "Bloqueo de disponibilidad eliminado.")
    if modo_app:
        return volver_disponibilidad_app(request, empresa, fecha)
    if request.POST.get("regresar_a") == "app":
        return redirect(f"{reverse('agenda_mobile', args=[empresa.slug])}?vista=dia&fecha={fecha}#disponibilidad-medica")
    return redirect(f"{reverse('agenda_citas', args=[empresa.slug])}?vista=dia&fecha={fecha}#disponibilidad-medica")


@login_required
def camara_hiperbarica(request, empresa_slug):
    empresa = _empresa_desde_slug(empresa_slug)
    autorizar_control_cita_app(request, empresa, "camara_hiperbarica")
    if empresa.slug != "hospital_mia":
        return HttpResponse("Este módulo clínico solo está habilitado para Hospital Mia.", status=404)
    if not request.user.puede_acceder_empresa(empresa):
        return HttpResponse("Acceso no autorizado.", status=403)

    puede_consultar = (
        request.user.is_superuser
        or request.user.es_administrador_empresa
        or request.user.tiene_permiso_erp("puede_citas", empresa)
        or request.user.tiene_alguna_permision_clinica_empresa(empresa)
    )
    if not puede_consultar:
        return HttpResponse("Tu usuario no tiene permiso para consultar controles clínicos.", status=403)

    fecha_seleccionada = _fecha_agenda(request.GET.get("fecha"))
    validar_contexto_control_cita_app(request, empresa, "camara_hiperbarica", fecha_seleccionada, _es_cita_camara_hiperbarica)
    contexto = {
        "empresa": empresa,
        "fecha_seleccionada": fecha_seleccionada,
        "fecha_anterior": fecha_seleccionada - timedelta(days=1),
        "fecha_siguiente": fecha_seleccionada + timedelta(days=1),
    }
    contexto.update(_contexto_control_camara_hyperbarica(empresa, request, fecha_seleccionada))
    return render_control_cita_app(request, empresa, "camara_hiperbarica", "crm/camara_hiperbarica.html", contexto)


def _guardar_control_cita_formularios(programa_form, sesion_form, empresa, cita, usuario, estado, *, postquirurgica=False):
    """Guardado original de controles con cita; compartido sin cambiar el flujo web."""
    with transaction.atomic():
        programa_guardado = programa_form.save(commit=False)
        programa_guardado.empresa = empresa
        programa_guardado.paciente = cita.paciente
        if not programa_guardado.pk:
            programa_guardado.creado_por = usuario
        programa_guardado.actualizado_por = usuario
        if postquirurgica:
            programa_guardado.sesiones_habilitadas = max(
                programa_guardado.sesiones_habilitadas,
                sesion_form.cleaned_data["numero_sesion"],
                sesion_form.cleaned_data.get("numero_sesion_adicional") or 0,
                30,
            )
        programa_guardado.save()
        sesion_guardada = sesion_form.save(commit=False)
        sesion_guardada.programa = programa_guardado
        sesion_guardada.empresa = empresa
        sesion_guardada.paciente = cita.paciente
        sesion_guardada.cita = cita
        sesion_guardada.estado = estado
        if not sesion_guardada.pk:
            sesion_guardada.creado_por = usuario
        sesion_guardada.actualizado_por = usuario
        sesion_guardada.save()
    return programa_guardado, sesion_guardada


@login_required
@require_POST
@clinical_workflow_view
def guardar_control_camara_hiperbarica(request, empresa_slug, cita_id):
    empresa = _empresa_desde_slug(empresa_slug)
    autorizar_control_cita_app(request, empresa, "camara_hiperbarica", cita_id)
    if empresa.slug != "hospital_mia":
        return HttpResponse("Este control clínico solo está habilitado para Hospital Mia.", status=404)
    if not request.user.puede_acceder_empresa(empresa):
        return HttpResponse("Acceso no autorizado.", status=403)
    puede_trabajar = (
        request.user.is_superuser
        or request.user.es_administrador_empresa
        or request.user.tiene_permiso_erp("puede_citas", empresa)
        or request.user.tiene_alguna_permision_clinica_empresa(empresa)
    )
    if not puede_trabajar:
        return HttpResponse("Tu usuario no tiene permiso para registrar controles clínicos.", status=403)

    cita = get_object_or_404(
        CitaCliente.objects.select_related("paciente", "servicio_clinico"),
        empresa=empresa,
        id=cita_id,
        paciente__isnull=False,
    )
    validar_control_cita_app(request, empresa, "camara_hiperbarica", cita, _es_cita_camara_hiperbarica)
    if not _es_cita_camara_hiperbarica(cita):
        return HttpResponse("La cita seleccionada no corresponde a cámara hiperbárica.", status=400)

    sesion = SesionCamaraHiperbarica.objects.filter(cita=cita).select_related("programa").first()
    if sesion and sesion.bloqueada:
        messages.warning(request, "La sesión ya fue finalizada y permanece bloqueada para proteger el historial clínico.")
        if es_control_cita_app(request, empresa):
            return volver_control_cita_app(request, empresa, "camara_hiperbarica", cita)
        return redirect(
            f"{reverse('agenda_camara_hiperbarica', args=[empresa.slug])}?fecha={cita.fecha_hora:%Y-%m-%d}"
            f"&control_camara={cita.id}#documento-camara"
        )

    programa = sesion.programa if sesion else None
    programa_id = (request.POST.get("programa_id") or "").strip()
    if programa_id and not programa:
        try:
            programa = ProgramaCamaraHiperbarica.objects.filter(
                id=int(programa_id),
                empresa=empresa,
                paciente=cita.paciente,
                activo=True,
            ).first()
        except (TypeError, ValueError):
            programa = None

    finalizar = request.POST.get("accion") == "finalizar"
    programa_form = ProgramaCamaraHiperbaricaForm(request.POST, instance=programa)
    datos_sesion = request.POST.copy()
    numero_sesion_desde_cita = (
        cita.sesion_servicio if 1 <= (cita.sesion_servicio or 0) <= 22 else None
    )
    if numero_sesion_desde_cita:
        datos_sesion["numero_sesion"] = str(numero_sesion_desde_cita)
    sesion_form = SesionCamaraHiperbaricaForm(
        datos_sesion,
        instance=sesion,
        finalizar=finalizar,
    )
    # Valide ambos formularios siempre. El operador necesita ver todos los
    # campos pendientes en una sola respuesta, no solo el primer error.
    programa_valido = programa_form.is_valid()
    sesion_valida = sesion_form.is_valid()
    formularios_validos = programa_valido and sesion_valida
    if formularios_validos:
        numero_sesion = sesion_form.cleaned_data["numero_sesion"]
        numero_adicional = sesion_form.cleaned_data.get("numero_sesion_adicional")
        programa_para_duplicado = programa or ProgramaCamaraHiperbarica.objects.filter(
            empresa=empresa,
            paciente=cita.paciente,
            activo=True,
        ).first()
        if programa_para_duplicado:
            duplicada = _conflicto_numero_sesion(
                SesionCamaraHiperbarica,
                programa_para_duplicado,
                (numero_sesion, numero_adicional),
                sesion,
            )
            if duplicada:
                sesion_form.add_error(
                    "numero_sesion_adicional" if duplicada.numero_sesion in {numero_adicional} or duplicada.numero_sesion_adicional in {numero_adicional} else "numero_sesion",
                    "Una de las sesiones seleccionadas ya está registrada en este programa.",
                )
                formularios_validos = False

    if formularios_validos:
        with transaction.atomic():
            programa_guardado, sesion_guardada = _guardar_control_cita_formularios(
                programa_form, sesion_form, empresa, cita, request.user,
                "finalizada" if finalizar else "borrador",
            )
            if finalizar:
                messages.success(
                    request,
                    f"Sesión {sesion_guardada.numero_sesion} finalizada y bloqueada correctamente.",
                )
            else:
                messages.success(request, f"Borrador de la sesión {sesion_guardada.numero_sesion} guardado.")
    else:
        borrador_guardado_automaticamente = False
        # Si se intentó finalizar una sesión incompleta, preserve de inmediato
        # todo lo capturado en la base de datos. Se vuelve a validar como
        # borrador porque los campos clínicos solo son obligatorios al cerrar.
        if finalizar and programa_valido:
            borrador_form = SesionCamaraHiperbaricaForm(
                datos_sesion,
                instance=sesion,
                finalizar=False,
            )
            if borrador_form.is_valid():
                numero_borrador = borrador_form.cleaned_data["numero_sesion"]
                numero_adicional_borrador = borrador_form.cleaned_data.get("numero_sesion_adicional")
                programa_para_duplicado = programa or ProgramaCamaraHiperbarica.objects.filter(
                    empresa=empresa,
                    paciente=cita.paciente,
                    activo=True,
                ).first()
                duplicada = _conflicto_numero_sesion(
                    SesionCamaraHiperbarica,
                    programa_para_duplicado,
                    (numero_borrador, numero_adicional_borrador),
                    sesion,
                )

                if not duplicada:
                    with transaction.atomic():
                        programa_guardado, sesion_guardada = _guardar_control_cita_formularios(
                            programa_form, borrador_form, empresa, cita, request.user, "borrador",
                        )
                    programa = programa_guardado
                    sesion = sesion_guardada
                    borrador_guardado_automaticamente = True

        errores = []
        for formulario in (programa_form, sesion_form):
            for campo, mensajes_campo in formulario.errors.items():
                etiqueta = formulario.fields[campo].label if campo in formulario.fields else "Formulario"
                errores.extend(f"{etiqueta}: {mensaje}" for mensaje in mensajes_campo)
        if borrador_guardado_automaticamente:
            messages.error(
                request,
                "La sesión no se finalizó porque faltan datos. Todo lo escrito quedó guardado "
                "automáticamente como borrador; complete los campos marcados en rojo.",
            )
        else:
            messages.error(
                request,
                "Revise los campos marcados en rojo. La información escrita se conserva en pantalla.",
            )

        fecha = timezone.localtime(cita.fecha_hora).date()
        contexto = {
            "empresa": empresa,
            "fecha_seleccionada": fecha,
            "fecha_anterior": fecha - timedelta(days=1),
            "fecha_siguiente": fecha + timedelta(days=1),
            "errores_control_camara": errores,
        }
        contexto.update(
            _contexto_control_camara_hyperbarica(
                empresa,
                request,
                fecha,
                cita_control_id=cita.id,
            )
        )
        contexto.update({
            "programa_camara": programa,
            "programa_camara_form": programa_form,
            "sesion_camara": sesion,
            "sesion_camara_form": sesion_form,
            "numero_sesion_desde_cita": numero_sesion_desde_cita,
        })
        return render_control_cita_app(request, empresa, "camara_hiperbarica", "crm/camara_hiperbarica.html", contexto, borrador_guardado_automaticamente)

    fecha = timezone.localtime(cita.fecha_hora).date().isoformat()
    if es_control_cita_app(request, empresa):
        return volver_control_cita_app(request, empresa, "camara_hiperbarica", cita)
    return redirect(
        f"{reverse('agenda_camara_hiperbarica', args=[empresa.slug])}?fecha={fecha}"
        f"&control_camara={cita.id}#documento-camara"
    )


@login_required
def terapias_postquirurgicas(request, empresa_slug):
    empresa = _empresa_desde_slug(empresa_slug)
    autorizar_control_cita_app(request, empresa, "terapias_postquirurgicas")
    if empresa.slug != "hospital_mia":
        return HttpResponse("Este módulo clínico solo está habilitado para Hospital Mia.", status=404)
    if not request.user.puede_acceder_empresa(empresa):
        return HttpResponse("Acceso no autorizado.", status=403)
    if not (
        request.user.is_superuser or request.user.es_administrador_empresa
        or request.user.tiene_permiso_erp("puede_citas", empresa)
        or request.user.tiene_alguna_permision_clinica_empresa(empresa)
    ):
        return HttpResponse("Tu usuario no tiene permiso para consultar controles clínicos.", status=403)
    fecha = _fecha_agenda(request.GET.get("fecha"))
    validar_contexto_control_cita_app(request, empresa, "terapias_postquirurgicas", fecha, _es_cita_terapia_postquirurgica)
    contexto = {
        "empresa": empresa, "fecha_seleccionada": fecha,
        "fecha_anterior": fecha - timedelta(days=1), "fecha_siguiente": fecha + timedelta(days=1),
    }
    contexto.update(_contexto_terapias_postquirurgicas(empresa, request, fecha))
    return render_control_cita_app(request, empresa, "terapias_postquirurgicas", "crm/terapias_postquirurgicas.html", contexto)


@login_required
@require_POST
@clinical_workflow_view
def guardar_terapia_postquirurgica(request, empresa_slug, cita_id):
    empresa = _empresa_desde_slug(empresa_slug)
    autorizar_control_cita_app(request, empresa, "terapias_postquirurgicas", cita_id)
    if empresa.slug != "hospital_mia":
        return HttpResponse("Este control clínico solo está habilitado para Hospital Mia.", status=404)
    if not request.user.puede_acceder_empresa(empresa):
        return HttpResponse("Acceso no autorizado.", status=403)
    if not (
        request.user.is_superuser or request.user.es_administrador_empresa
        or request.user.tiene_permiso_erp("puede_citas", empresa)
        or request.user.tiene_alguna_permision_clinica_empresa(empresa)
    ):
        return HttpResponse("Tu usuario no tiene permiso para registrar controles clínicos.", status=403)
    cita = get_object_or_404(
        CitaCliente.objects.select_related("paciente", "servicio_clinico"),
        empresa=empresa, id=cita_id, paciente__isnull=False,
    )
    validar_control_cita_app(request, empresa, "terapias_postquirurgicas", cita, _es_cita_terapia_postquirurgica)
    if not _es_cita_terapia_postquirurgica(cita):
        return HttpResponse("La cita seleccionada no corresponde a terapias post quirúrgicas.", status=400)
    sesion = SesionTerapiaPostQuirurgica.objects.filter(cita=cita).select_related("programa").first()
    fecha_iso = timezone.localtime(cita.fecha_hora).date().isoformat()
    regreso = (
        f"{reverse('agenda_terapias_postquirurgicas', args=[empresa.slug])}?fecha={fecha_iso}"
        f"&control_terapia={cita.id}#documento-terapia"
    )
    if sesion and sesion.bloqueada:
        messages.warning(request, "La sesión ya fue finalizada y permanece bloqueada.")
        if es_control_cita_app(request, empresa):
            return volver_control_cita_app(request, empresa, "terapias_postquirurgicas", cita)
        return redirect(regreso)
    programa = sesion.programa if sesion else None
    programa_id = (request.POST.get("programa_id") or "").strip()
    if programa_id and not programa:
        programa = ProgramaTerapiaPostQuirurgica.objects.filter(
            id=programa_id, empresa=empresa, paciente=cita.paciente, activo=True
        ).first()
    if not programa:
        programa = ProgramaTerapiaPostQuirurgica.objects.filter(
            empresa=empresa, paciente=cita.paciente, activo=True
        ).first()
    finalizar = request.POST.get("accion") == "finalizar"
    programa_form = ProgramaTerapiaPostQuirurgicaForm(request.POST, instance=programa)
    datos = request.POST.copy()
    numero_cita = cita.sesion_servicio if (cita.sesion_servicio or 0) >= 1 else None
    fase_cita = cita.fase_servicio if cita.fase_servicio in {1, 2} else None
    if numero_cita:
        datos["numero_sesion"] = str(numero_cita)
    if fase_cita:
        datos["fase"] = str(fase_cita)
    sesion_form = SesionTerapiaPostQuirurgicaForm(datos, instance=sesion, finalizar=finalizar)
    programa_valido = programa_form.is_valid()
    sesion_valida = sesion_form.is_valid()
    validos = programa_valido and sesion_valida
    if validos:
        programa_actual = programa or ProgramaTerapiaPostQuirurgica.objects.filter(
            empresa=empresa, paciente=cita.paciente, activo=True
        ).first()
        if programa_actual:
            duplicada = _conflicto_numero_sesion(
                SesionTerapiaPostQuirurgica,
                programa_actual,
                (
                    sesion_form.cleaned_data["numero_sesion"],
                    sesion_form.cleaned_data.get("numero_sesion_adicional"),
                ),
                sesion,
                fase=sesion_form.cleaned_data["fase"],
            )
            if duplicada:
                sesion_form.add_error("numero_sesion_adicional", "Una de las sesiones seleccionadas ya está registrada en el programa.")
                validos = False

    def guardar(programa_limpio, sesion_limpia, estado):
        return _guardar_control_cita_formularios(
            programa_limpio, sesion_limpia, empresa, cita, request.user, estado, postquirurgica=True,
        )

    if validos:
        _, guardada = guardar(programa_form, sesion_form, "finalizada" if finalizar else "borrador")
        messages.success(
            request,
            f"Sesión {guardada.numero_sesion} finalizada y vinculada al expediente."
            if finalizar else f"Borrador de la sesión {guardada.numero_sesion} guardado.",
        )
        if es_control_cita_app(request, empresa):
            return volver_control_cita_app(request, empresa, "terapias_postquirurgicas", cita)
        return redirect(regreso)

    borrador_guardado = False
    if finalizar and programa_valido:
        borrador_form = SesionTerapiaPostQuirurgicaForm(datos, instance=sesion, finalizar=False)
        if borrador_form.is_valid():
            programa_actual = programa or ProgramaTerapiaPostQuirurgica.objects.filter(
                empresa=empresa, paciente=cita.paciente, activo=True
            ).first()
            duplicada = _conflicto_numero_sesion(
                SesionTerapiaPostQuirurgica,
                programa_actual,
                (
                    borrador_form.cleaned_data["numero_sesion"],
                    borrador_form.cleaned_data.get("numero_sesion_adicional"),
                ),
                sesion,
                fase=borrador_form.cleaned_data["fase"],
            )
            if not duplicada:
                programa, sesion = guardar(programa_form, borrador_form, "borrador")
                borrador_guardado = True
    errores = []
    for formulario in (programa_form, sesion_form):
        for campo, lista in formulario.errors.items():
            etiqueta = formulario.fields[campo].label if campo in formulario.fields else "Formulario"
            errores.extend(f"{etiqueta}: {mensaje}" for mensaje in lista)
    messages.error(
        request,
        "No se finalizó la sesión. Todo lo escrito quedó guardado como borrador; complete los campos en rojo."
        if borrador_guardado else "Revise los campos marcados en rojo. La información se conserva en pantalla.",
    )
    fecha = timezone.localtime(cita.fecha_hora).date()
    contexto = {
        "empresa": empresa, "fecha_seleccionada": fecha,
        "fecha_anterior": fecha - timedelta(days=1), "fecha_siguiente": fecha + timedelta(days=1),
        "errores_terapia_post": errores,
    }
    contexto.update(_contexto_terapias_postquirurgicas(empresa, request, fecha, cita_control_id=cita.id))
    contexto.update({
        "programa_terapia": programa, "programa_terapia_form": programa_form,
        "sesion_terapia": sesion, "sesion_terapia_form": sesion_form,
        "numero_sesion_desde_cita": numero_cita,
    })
    return render_control_cita_app(request, empresa, "terapias_postquirurgicas", "crm/terapias_postquirurgicas.html", contexto, borrador_guardado)


def _mobile_pwa_patients_payload(request, empresa, empresa_agenda, contexto, ahora, pacientes_activos_qs=None):
    """Original mobile patient-card projection, loaded only when its panel opens."""
    if pacientes_activos_qs is None:
        pacientes_activos_qs = Paciente.objects.filter(empresa=empresa, activo=True)
    directorio_externo = contexto["datos_paciente_limitados"] or contexto["solo_tarjetas_pacientes"]
    limite_pacientes_app = 320 if contexto["pacientes_app_premium"] else 120
    pacientes_app_qs = list(
        pacientes_activos_qs.select_related("cliente", "empresa")
        .order_by("-fecha_actualizacion", "nombre")[:limite_pacientes_app]
    ) if not directorio_externo else []
    pacientes_agenda_por_perfil = {}
    pacientes_agenda_por_identidad = {}
    pacientes_agenda_por_nombre = {}
    if pacientes_app_qs and empresa_agenda.id != empresa.id:
        for paciente_agenda in Paciente.objects.filter(
            empresa=empresa_agenda,
            activo=True,
        ).select_related("cliente", "empresa"):
            perfil_id = getattr(paciente_agenda.cliente, "perfil_compartido_id", None)
            if perfil_id:
                pacientes_agenda_por_perfil[str(perfil_id)] = paciente_agenda
            if paciente_agenda.identidad:
                pacientes_agenda_por_identidad[paciente_agenda.identidad.strip().casefold()] = paciente_agenda
            if paciente_agenda.nombre:
                clave_nombre = paciente_agenda.nombre.strip().casefold()
                pacientes_agenda_por_nombre[clave_nombre] = (
                    None if clave_nombre in pacientes_agenda_por_nombre else paciente_agenda
                )

    def _paciente_en_agenda(paciente):
        if empresa_agenda.id == empresa.id:
            return paciente
        perfil_id = getattr(paciente.cliente, "perfil_compartido_id", None)
        if perfil_id and str(perfil_id) in pacientes_agenda_por_perfil:
            return pacientes_agenda_por_perfil[str(perfil_id)]
        identidad = (paciente.identidad or "").strip().casefold()
        if identidad and identidad in pacientes_agenda_por_identidad:
            return pacientes_agenda_por_identidad[identidad]
        return pacientes_agenda_por_nombre.get((paciente.nombre or "").strip().casefold())

    paciente_agenda_por_paciente = {
        paciente.id: _paciente_en_agenda(paciente)
        for paciente in pacientes_app_qs
    }
    paciente_local_por_agenda_id = {
        paciente_agenda.id: paciente_id
        for paciente_id, paciente_agenda in paciente_agenda_por_paciente.items()
        if paciente_agenda
    }
    pacientes_agenda_ids = list(paciente_local_por_agenda_id)
    proximas_por_paciente = {}
    frecuencia_por_paciente = {}
    if contexto["pacientes_app_premium"] and pacientes_agenda_ids:
        proximas_pacientes_qs = (
            CitaCliente.objects.filter(
                empresa=empresa_agenda,
                paciente_id__in=pacientes_agenda_ids,
                fecha_hora__gte=ahora,
                estado__in=["pendiente", "confirmada"],
            )
            .select_related("servicio_clinico", "producto", "profesional_salud")
            .order_by("fecha_hora")
        )
        for cita in proximas_pacientes_qs:
            paciente_local_id = paciente_local_por_agenda_id.get(cita.paciente_id)
            if paciente_local_id:
                proximas_por_paciente.setdefault(paciente_local_id, cita)
        frecuencia_por_paciente = {
            paciente_local_por_agenda_id[fila["paciente_id"]]: fila["total"]
            for fila in CitaCliente.objects.filter(
                empresa=empresa_agenda,
                paciente_id__in=pacientes_agenda_ids,
            )
            .values("paciente_id")
            .annotate(total=Count("id"))
            if fila["paciente_id"] in paciente_local_por_agenda_id
        }

    def _foto_paciente_app(paciente):
        if not paciente.foto_perfil:
            return ""
        try:
            return paciente.foto_perfil.url
        except ValueError:
            return ""

    permisos_restriccion_app = {
        permiso: request.user.tiene_permiso_erp(permiso, empresa)
        for permiso in (
            "puede_restringir_citas_paciente", "puede_habilitar_citas_paciente",
            "puede_ver_motivo_restriccion_paciente",
        )
    }

    def _payload_paciente_app(paciente):
        proxima = proximas_por_paciente.get(paciente.id)
        paciente_agenda = paciente_agenda_por_paciente.get(paciente.id)
        fecha_actualizacion = timezone.localtime(paciente.fecha_actualizacion)
        telefono = paciente.whatsapp or paciente.telefono or ""
        alergias = (paciente.alergias or "").strip()
        alergias_sin_alerta = {
            "no",
            "no aplica",
            "ninguna",
            "ninguno",
            "n/a",
            "na",
            "sin alergias",
            "no refiere",
        }
        alergico_app = bool(
            paciente.es_alergico
            and (not alergias or alergias.casefold() not in alergias_sin_alerta)
        )
        payload = {
            "id": paciente.id,
            "nombre": paciente.nombre,
            "documento": paciente.identidad or "",
            "expediente": paciente.expediente_codigo,
            "telefono": telefono,
            "correo": paciente.correo or "",
            "edad": paciente.edad,
            "sexo": paciente.get_sexo_display(),
            "rh": paciente.rh or "No indicado",
            "alergico": alergico_app,
            "alergias": alergias,
            "foto": _foto_paciente_app(paciente),
            "actualizado": fecha_actualizacion.strftime("%d/%m/%Y"),
            "actualizado_iso": fecha_actualizacion.isoformat(),
            "frecuencia": frecuencia_por_paciente.get(paciente.id, 0),
            "cliente_id": paciente.cliente_id,
            "agenda_paciente_id": paciente_agenda.id if paciente_agenda else None,
            "agenda_expediente": paciente_agenda.expediente_codigo if paciente_agenda else "",
            "url": reverse("clinica_paciente_detalle", args=[empresa.slug, paciente.id]),
            "no_agendar": paciente.no_agendar,
            "restriccion_mensaje": mensaje_restriccion(paciente, request.user) if paciente.no_agendar else "",
            "agenda_no_agendar": bool(paciente_agenda and paciente_agenda.no_agendar),
            "agenda_restriccion_mensaje": (
                mensaje_restriccion(paciente_agenda, request.user)
                if paciente_agenda and paciente_agenda.no_agendar else ""
            ),
            "restriccion_url": (
                f"{reverse('clinica_restringir_citas_paciente', args=[paciente.empresa.slug, paciente.pk])}?app=1&origen=agenda"
                if permisos_restriccion_app["puede_restringir_citas_paciente"] and not paciente.no_agendar else ""
            ),
            "habilitar_citas_url": (
                f"{reverse('clinica_habilitar_citas_paciente', args=[paciente.empresa.slug, paciente.pk])}?app=1&origen=agenda"
                if permisos_restriccion_app["puede_habilitar_citas_paciente"] and paciente.no_agendar else ""
            ),
            "historial_restricciones_url": (
                f"{reverse('clinica_restringir_citas_paciente', args=[paciente.empresa.slug, paciente.pk])}?app=1&origen=agenda"
                if any(permisos_restriccion_app.values()) else ""
            ),
        }
        if permisos_restriccion_app["puede_ver_motivo_restriccion_paciente"]:
            payload["motivo_no_agendar"] = paciente.motivo_no_agendar
        if contexto["pacientes_app_premium"]:
            payload["links"] = {
                "resumen": f'{payload["url"]}#resumen-clinico',
                "historia": reverse("clinica_historial_clinico_consolidado", args=[empresa.slug, paciente.id]),
                "visitas": f'{payload["url"]}#historial-clinico',
                "signos": f'{payload["url"]}#signos-vitales',
                "diagnosticos": f'{payload["url"]}#diagnosticos',
                "evolucion": reverse("clinica_evolucion_paciente", args=[empresa.slug, paciente.id]),
                "recetas": reverse("clinica_recetas_paciente", args=[empresa.slug, paciente.id]),
                "examenes": reverse("clinica_examenes_paciente", args=[empresa.slug, paciente.id]),
                "archivos": reverse("clinica_documentos_categoria_paciente", args=[empresa.slug, paciente.id, "documento"]),
                "consentimientos": reverse("clinica_consentimientos_paciente", args=[empresa.slug, paciente.id]),
                "seguimientos": reverse("clinica_seguimientos_paciente", args=[empresa.slug, paciente.id]),
                "citas": f'{payload["url"]}#citas',
                "facturacion": f'{payload["url"]}#facturacion',
                "pagos": f'{payload["url"]}#pagos',
                "notas": f'{payload["url"]}#historial-clinico',
            }
            payload["proxima_cita"] = (
                {
                    "fecha": timezone.localtime(proxima.fecha_hora).strftime("%d/%m/%Y"),
                    "hora": timezone.localtime(proxima.fecha_hora).strftime("%I:%M %p"),
                    "fecha_iso": timezone.localtime(proxima.fecha_hora).isoformat(),
                    "servicio": proxima.display_servicio,
                    "profesional": proxima.display_responsable,
                    "estado": proxima.get_estado_display(),
                }
                if proxima
                else None
            )
        return payload

    contexto["pacientes_app_payload"] = [
        _payload_paciente_app(paciente)
        for paciente in pacientes_app_qs
    ]
    return contexto["pacientes_app_payload"]


def agenda_mobile(request, empresa_slug):
    from core.clinical_permissions import pacientes_solo_tarjetas
    from . import mobile_pwa_panels

    empresa = _empresa_desde_slug(empresa_slug)
    acceso_denegado = _proteger_agenda_mobile(request, empresa)
    if acceso_denegado:
        return acceso_denegado
    empresa_agenda = empresa if pacientes_solo_tarjetas(request.user, empresa) else _empresa_origen_agenda_mobile(empresa)
    if "pwa_panel" in request.GET:
        return mobile_pwa_panels.panel_response(request, empresa, empresa_agenda)
    pwa_lazy = mobile_pwa_panels.lazy_request(request, empresa)
    if not _agenda_solo_consulta(request.user, empresa):
        _asegurar_pacientes_empresas_clinicas(empresa)
        if empresa_agenda.id != empresa.id:
            _asegurar_pacientes_empresas_clinicas(empresa_agenda)
    form, objeto = _formulario_agenda(request, empresa, empresa_agenda)
    if request.method == "POST" and form.is_valid():
        try:
            cita, creadas = _guardar_cita_formulario(request, empresa_agenda, form, objeto)
        except ValidationError as exc:
            form.add_error(None, exc)
        else:
            messages.success(request, "Cita actualizada correctamente." if objeto else f"{len(creadas)} cita(s) creada(s) correctamente.")
            fecha = timezone.localtime(cita.fecha_hora).date().isoformat()
            vista_regreso = request.GET.get("vista") or request.POST.get("vista") or "dia"
            if vista_regreso not in {"dia", "semana", "mes", "anio", "agenda", "proximas"}:
                vista_regreso = "dia"
            return redirect(f"{reverse('agenda_mobile', args=[empresa.slug])}?vista={vista_regreso}&fecha={fecha}")

    contexto = _contexto_calendario(
        empresa,
        request,
        form,
        modo_agenda=True,
        vista_predeterminada="dia",
        empresa_agenda=empresa_agenda,
        diferir_contactos_app=pwa_lazy,
    )
    contexto["pwa_lazy_panels"] = pwa_lazy
    contexto["pwa_panel_url"] = reverse("agenda_mobile", args=[empresa.slug])
    from .mobile_availability import disponibilidad_disponible_app
    from core.clinical_permissions import EMPRESAS_CLINICAS_CON_ROLES

    if empresa.slug in EMPRESAS_CLINICAS_CON_ROLES and interfaz_clinica_activa(empresa):
        contexto["puede_gestionar_bloqueos"] = bool(
            contexto.get("puede_gestionar_bloqueos")
            and disponibilidad_disponible_app(request, empresa, empresa_agenda)
        )
    contexto["empresas_app_switch"] = [
        {
            "id": empresa_disponible.id,
            "nombre": empresa_disponible.nombre,
            "slug": empresa_disponible.slug,
            "actual": empresa_disponible.id == empresa.id,
            "url": reverse("agenda_mobile", args=[empresa_disponible.slug]),
            "puede_facturar": request.user.tiene_alguna_permision_facturacion_empresa(empresa_disponible),
        }
        for empresa_disponible in request.user.empresas_operativas()
    ]
    seleccionada = contexto["fecha_seleccionada"]
    dias_semana = ["Lun", "Mar", "Mié", "Jue", "Vie", "Sáb", "Dom"]
    dias_semana_largos = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
    meses = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre"]
    for dia_contexto in contexto.get("dias", []):
        fecha_dia = dia_contexto["fecha"]
        dia_contexto["dia_corto"] = dias_semana[fecha_dia.weekday()]
        dia_contexto["titulo_mobile"] = (
            f"{dias_semana_largos[fecha_dia.weekday()]} "
            f"{fecha_dia.day} de {meses[fecha_dia.month - 1]}"
        )
    contexto["titulo_fecha_mobile"] = (
        f"{dias_semana_largos[seleccionada.weekday()]}, "
        f"{seleccionada.day} de {meses[seleccionada.month - 1]}"
    )
    inicio_tira = seleccionada - timedelta(days=3)
    fin_tira = seleccionada + timedelta(days=3)
    empresa_agenda = contexto["agenda_empresa"]
    agenda_espejo = contexto["agenda_espejo"]
    citas_tira = CitaCliente.objects.filter(
        empresa=empresa_agenda,
        fecha_hora__date__gte=inicio_tira,
        fecha_hora__date__lte=fin_tira,
    ).select_related("profesional_salud")
    if agenda_espejo and empresa.slug == "serviciosmedicos":
        citas_tira = citas_tira.filter(Q(profesional_salud__nombre__icontains="Luis") | Q(responsable__icontains="Luis"))
    if contexto.get("filtro_servicio"):
        citas_tira = citas_tira.filter(servicio_clinico_id=contexto["filtro_servicio"])
    if contexto.get("filtro_profesional"):
        citas_tira = citas_tira.filter(profesional_salud_id=contexto["filtro_profesional"])
    if agenda_espejo:
        conteos = {}
        for cita in citas_tira:
            if not _cita_pertenece_agenda_espejo(cita, empresa):
                continue
            clave = timezone.localtime(cita.fecha_hora).date()
            conteos[clave] = conteos.get(clave, 0) + 1
    else:
        conteos = {
            fila["fecha_hora__date"]: fila["total"]
            for fila in citas_tira.values("fecha_hora__date").annotate(total=Count("id"))
        }
    bloqueos_tira = BloqueoDisponibilidadMedica.objects.filter(
        empresa=empresa_agenda,
        fecha__lte=fin_tira,
        fecha_fin__gte=inicio_tira,
    )
    if agenda_espejo and empresa.slug == "serviciosmedicos":
        bloqueos_tira = bloqueos_tira.filter(profesional__nombre__icontains="Luis")
    if contexto.get("filtro_profesional"):
        bloqueos_tira = bloqueos_tira.filter(profesional_id=contexto["filtro_profesional"])
    dias_bloqueados_tira = set()
    for bloqueo in bloqueos_tira:
        dia_bloqueado = max(bloqueo.fecha, inicio_tira)
        ultimo_dia = min(bloqueo.fecha_fin, fin_tira)
        while dia_bloqueado <= ultimo_dia:
            dias_bloqueados_tira.add(dia_bloqueado)
            dia_bloqueado += timedelta(days=1)
    contexto["dias_moviles"] = [
        {
            "fecha": inicio_tira + timedelta(days=indice),
            "dia_corto": dias_semana[(inicio_tira + timedelta(days=indice)).weekday()],
            "total": conteos.get(inicio_tira + timedelta(days=indice), 0),
            "bloqueado": inicio_tira + timedelta(days=indice) in dias_bloqueados_tira,
        }
        for indice in range(7)
    ]
    ahora = timezone.now()
    proximas_qs = (
        CitaCliente.objects.filter(
            empresa=empresa_agenda,
            fecha_hora__gte=ahora,
            fecha_hora__lte=ahora + timedelta(hours=24),
        )
        .select_related("paciente", "cliente", "servicio_clinico", "producto", "profesional_salud")
        .order_by("fecha_hora")
    )
    if agenda_espejo and empresa.slug == "serviciosmedicos":
        proximas_qs = proximas_qs.filter(Q(profesional_salud__nombre__icontains="Luis") | Q(responsable__icontains="Luis"))
    proximas = [
        cita for cita in proximas_qs[:50]
        if _cita_pertenece_agenda_espejo(cita, empresa)
    ][:20]
    contexto["proximas_app"] = [
        {
            "id": cita.id,
            "title": f"Cita: {cita.display_cliente}",
            "body": f"{cita.display_servicio} · {timezone.localtime(cita.fecha_hora).strftime('%I:%M %p')}",
            "at": int(cita.fecha_hora.timestamp() * 1000),
            "url": f"{reverse('agenda_mobile', args=[empresa.slug])}?fecha={timezone.localtime(cita.fecha_hora).date().isoformat()}",
        }
        for cita in proximas
    ]
    citas_hoy_qs = CitaCliente.objects.filter(
        empresa=empresa_agenda,
        fecha_hora__date=timezone.localdate(),
    ).select_related("profesional_salud")
    if agenda_espejo and empresa.slug == "serviciosmedicos":
        citas_hoy_qs = citas_hoy_qs.filter(Q(profesional_salud__nombre__icontains="Luis") | Q(responsable__icontains="Luis"))
    citas_hoy = [
        cita for cita in citas_hoy_qs
        if _cita_pertenece_agenda_espejo(cita, empresa)
    ]
    contexto["citas_hoy_total"] = len(citas_hoy)
    contexto["pendientes_hoy"] = sum(1 for cita in citas_hoy if cita.estado in ["pendiente", "confirmada"])
    contexto["hospital_mia_app_premium"] = interfaz_clinica_activa(empresa)
    datos_limitados = contexto["datos_paciente_limitados"]
    directorio_externo = datos_limitados or contexto["solo_tarjetas_pacientes"]
    contexto["pacientes_app_premium"] = contexto["hospital_mia_app_premium"] and not directorio_externo
    pacientes_activos_qs = Paciente.objects.filter(empresa=empresa, activo=True)
    puede_listar_pacientes = not directorio_externo or (
        empresa.tiene_modulo_activo("clinica_medica") and request.user.tiene_permiso_erp("puede_ver_pacientes", empresa)
    )
    if directorio_externo and puede_listar_pacientes:
        contexto["pacientes_app_limitados_url"] = f"{reverse('clinica_pacientes', args=[empresa.slug])}?app=1"
    contexto["pacientes_app_total"] = pacientes_activos_qs.count() if puede_listar_pacientes else 0
    contexto["pacientes_recientes_app"] = [] if directorio_externo else pacientes_activos_qs.order_by("-fecha_actualizacion", "-id")[:4]
    contexto["pacientes_app_payload"] = ([] if pwa_lazy else
        _mobile_pwa_patients_payload(request, empresa, empresa_agenda, contexto, ahora, pacientes_activos_qs))
    impuestos_qs = TipoImpuesto.objects.filter(activo=True).order_by("nombre")
    impuesto_default = impuestos_qs.first()
    contexto["productos_app_payload"] = ([] if pwa_lazy else
        mobile_pwa_panels.quick_products_payload(empresa, impuesto_default))
    puede_ver_productos_app = bool(
        empresa.slug in EMPRESAS_CLINICAS_CON_ROLES
        and interfaz_clinica_activa(empresa)
        and empresa.tiene_modulo_activo("facturacion")
        and request.user.tiene_permiso_erp("puede_inventario", empresa)
    )
    contexto["puede_ver_productos_app"] = puede_ver_productos_app
    contexto["puede_alimentar_productos_app"] = bool(
        puede_ver_productos_app
        and empresa.slug == "hospital_mia"
        and request.user.tiene_permiso_erp("puede_ajustar_inventario", empresa)
    )
    contexto["inventario_productos_app_payload"] = []
    if puede_ver_productos_app and not pwa_lazy:
        contexto["inventario_productos_app_payload"] = productos_inventario_app(empresa)
    contexto["pwa_inventory_total"] = (Producto.objects.filter(
        empresa=empresa, activo=True, eliminado=False, controla_inventario=True, tipo_item="producto",
    ).count() if pwa_lazy and puede_ver_productos_app else 0)
    from facturacion.mobile_kardex import kardex_disponible_app
    from facturacion.mobile_product_management import gestion_productos_disponible_app, url_gestion_producto_app

    gestion_productos_app = gestion_productos_disponible_app(request, empresa)
    contexto["app_product_create_url"] = (
        url_gestion_producto_app("crear_producto_facturacion", empresa)
        if puede_ver_productos_app and gestion_productos_app["crear"] else ""
    )
    contexto["app_inventory_products_url"] = (
        reverse("agenda_mobile_inventory", args=[empresa.slug])
        if kardex_disponible_app(request, empresa) else ""
    )
    contexto["inventario_productos_app_editar_urls"] = {}
    if contexto["inventario_productos_app_payload"] and gestion_productos_app["editar"]:
        contexto["inventario_productos_app_editar_urls"] = {
            str(producto["id"]): url_gestion_producto_app("editar_producto_facturacion", empresa, {"id": producto["id"]})
            for producto in contexto["inventario_productos_app_payload"]
        }
    contexto["puede_editar_productos_app"] = (bool(contexto["pwa_inventory_total"] and gestion_productos_app["editar"])
        if pwa_lazy else bool(contexto["inventario_productos_app_editar_urls"]))
    contexto["impuestos_app_payload"] = [
        {
            "id": impuesto.id,
            "nombre": impuesto.nombre,
            "porcentaje": float(impuesto.porcentaje or 0),
        }
        for impuesto in impuestos_qs
    ]
    contexto["bodegas_app_payload"] = [
        {"id": bodega.id, "nombre": bodega.nombre}
        for bodega in BodegaInventario.objects.filter(empresa=empresa, activa=True).order_by("tipo", "nombre")
    ]
    try:
        asegurar_cuentas_financieras_base_honduras(empresa)
    except Exception:
        logger.exception("No se pudieron asegurar cuentas financieras para app movil de %s", empresa.id)
    cuentas_app_qs = CuentaFinanciera.objects.filter(empresa=empresa, activa=True).order_by("tipo", "nombre")
    contexto["cuentas_app_payload"] = [
        {"id": cuenta.id, "nombre": cuenta.nombre, "tipo": cuenta.tipo}
        for cuenta in cuentas_app_qs
    ]
    contexto["metodos_pago_app"] = PagoFactura.METODOS
    contexto["fecha_factura_hoy_app"] = timezone.localdate().isoformat()
    puede_ver_facturas_app = bool(
        empresa.tiene_modulo_activo("facturacion")
        and request.user.tiene_permiso_erp("puede_ver_facturas", empresa)
    )
    facturas_app_qs = (
        Factura.objects.filter(empresa=empresa)
        .select_related("cliente")
        .order_by("-fecha_emision", "-id")
        if puede_ver_facturas_app
        else Factura.objects.none()
    )
    contexto["pwa_invoice_total"] = facturas_app_qs.count() if pwa_lazy else 0
    contexto["facturas_app"] = ([] if pwa_lazy else
        mobile_pwa_panels.invoice_rows(empresa, facturas_app_qs))
    contexto["precios_incluyen_impuesto_app"] = bool(empresa.slug in {"hospital_mia", "medical_spa", "luque_aestetic", "serviciosmedicos"})
    contexto["app_scope_url"] = reverse("dashboard", args=[empresa.slug])
    contexto.update(construir_contexto_modulos_app(request, empresa))
    contexto["busqueda_facturas_app"] = (
        empresa.slug in EMPRESAS_CLINICAS_CON_ROLES and contexto["hospital_mia_app_premium"]
    )
    from .mobile_appointment_search import construir_contexto_busqueda_citas_app

    contexto.update(construir_contexto_busqueda_citas_app(
        request,
        empresa,
        empresa_agenda,
        es_clinica=contexto["es_clinica"],
        agenda_solo_consulta=contexto["agenda_solo_consulta"],
        agenda_ver_detalles_clinicos=contexto["agenda_ver_detalles_clinicos"],
    ))
    contexto["citas_busqueda_calendario_url"] = (
        f"{reverse('agenda_mobile', args=[empresa.slug])}?"
        f"{urlencode({'vista': contexto['vista'], 'fecha': seleccionada.isoformat(), 'app': 'agenda'})}"
        f"{contexto['filtros_query']}#agenda-app"
    )
    response = render(request, "crm/agenda_mobile.html", contexto)
    response["Cache-Control"] = "no-cache, no-store, must-revalidate"
    response["Pragma"] = "no-cache"
    response["Expires"] = "0"
    return response


@require_http_methods(["GET"])
def agenda_mobile_inventory(request, empresa_slug):
    from facturacion.mobile_product_management import gestion_productos_disponible_app, url_gestion_producto_app
    from facturacion.mobile_stock_operations import acciones_stock_app, url_stock_app

    empresa = _empresa_desde_slug(empresa_slug)
    acceso_denegado = _proteger_agenda_mobile(request, empresa)
    if acceso_denegado is not None:
        return acceso_denegado
    contexto = construir_contexto_modulos_app(request, empresa)
    if not contexto["puede_ver_modulos_app"]:
        return HttpResponse("Inventario móvil no disponible para esta empresa.", status=404)
    if not empresa.tiene_modulo_activo("facturacion") or not request.user.tiene_permiso_erp("puede_inventario", empresa):
        return HttpResponse("No tienes permiso para consultar inventario.", status=403)
    inicio = reverse("agenda_mobile", args=[empresa.slug])
    gestion = gestion_productos_disponible_app(request, empresa)
    acciones = acciones_stock_app(request, empresa)
    productos_app = productos_inventario_app(empresa)
    filas_productos_app = []
    for producto in productos_app:
        fila = {"producto": producto}
        if acciones:
            fila["app_stock_entry_url"] = url_stock_app(empresa, producto=producto["id"])
        if gestion["editar"]:
            fila["app_product_edit_url"] = url_gestion_producto_app("editar_producto_facturacion", empresa, {"id": producto["id"]})
        filas_productos_app.append(fila)
    response = render(request, "crm/mobile_inventory.html", {
        "empresa": empresa,
        "app_base_url": inicio,
        "app_invoices_url": f"{inicio}#facturas-app",
        "app_modules_url": url_modulos_app(request, empresa),
        "app_home_disponible": inicio_app_disponible(request, empresa),
        "app_patients_url": f"{reverse('clinica_pacientes', args=[empresa.slug])}?app=1",
        "productos": productos_app,
        "mobile_inventory_rows": filas_productos_app,
        **acciones,
        "app_product_create_url": url_gestion_producto_app("crear_producto_facturacion", empresa) if gestion["crear"] else "",
        "app_existing_stock_entry_url": f"{inicio}#productos-app" if empresa.slug == "hospital_mia" and inicio_app_disponible(request, empresa) and request.user.tiene_permiso_erp("puede_ajustar_inventario", empresa) else "",
    })
    response["Cache-Control"] = "no-cache, no-store, must-revalidate"
    response["Pragma"] = "no-cache"
    response["Expires"] = "0"
    return response


@require_http_methods(["GET"])
def agenda_mobile_modules_screen(request, empresa_slug):
    """Acceso adicional sin calendario ni datos de pacientes en el catálogo."""
    from core.mobile_users import usuarios_disponibles_app
    from facturacion.mobile_transfers import transferencia_disponible_app
    from facturacion.mobile_suppliers import proveedores_disponibles_app

    empresa = _empresa_desde_slug(empresa_slug)
    acceso_denegado = _proteger_agenda_mobile(request, empresa)
    if acceso_denegado is not None and not (
        transferencia_disponible_app(request, empresa)
        or any(proveedores_disponibles_app(request, empresa).values())
        or usuarios_disponibles_app(request, empresa)
    ):
        return acceso_denegado
    contexto = construir_contexto_modulos_app(request, empresa)
    if not contexto["puede_ver_modulos_app"]:
        return HttpResponse("Módulos móviles no disponibles para esta empresa.", status=404)
    inicio = reverse("agenda_mobile", args=[empresa.slug])
    contexto.update({
        "empresa": empresa, "app_base_url": inicio,
        "app_invoices_url": f"{inicio}#facturas-app",
        "app_patients_url": f"{reverse('clinica_pacientes', args=[empresa.slug])}?app=1",
        "app_modules_url": reverse("agenda_mobile_modules_screen", args=[empresa.slug]),
        "app_home_disponible": acceso_denegado is None and inicio_app_disponible(request, empresa) and (request.user.is_superuser or empresa.licencia_operativa),
        "app_hide_agenda_navigation": usuarios_disponibles_app(request, empresa) and not (request.user.is_superuser or empresa.licencia_operativa),
        "app_hide_patient_navigation": usuarios_disponibles_app(request, empresa) and not (request.user.is_superuser or empresa.licencia_operativa),
        "modulos_standalone": True,
    })
    response = render(request, "crm/mobile_modules.html", contexto)
    response["Cache-Control"] = "no-cache, no-store, must-revalidate"
    response["Pragma"] = "no-cache"
    response["Expires"] = "0"
    return response


@require_http_methods(["GET"])
def agenda_mobile_modules(request, empresa_slug):
    """Capacidades de presentación, sin datos clínicos ni permisos nuevos."""
    from core.mobile_users import usuarios_disponibles_app
    from facturacion.mobile_transfers import transferencia_disponible_app
    from facturacion.mobile_suppliers import proveedores_disponibles_app

    empresa = _empresa_desde_slug(empresa_slug)
    response = _proteger_agenda_mobile(request, empresa)
    acceso_modulos_adicional = response is not None and (
        transferencia_disponible_app(request, empresa)
        or any(proveedores_disponibles_app(request, empresa).values())
        or usuarios_disponibles_app(request, empresa)
    )
    if usuarios_disponibles_app(request, empresa) and not (request.user.is_superuser or empresa.licencia_operativa):
        acceso_modulos_adicional = True
    if response is None or acceso_modulos_adicional:
        contexto = construir_contexto_modulos_app(request, empresa)
        if not contexto["puede_ver_modulos_app"]:
            response = JsonResponse({"error": "Módulos móviles no disponibles para esta empresa."}, status=404)
        else:
            response = JsonResponse({
                "version": 1,
                "empresa": {"slug": empresa.slug, "nombre": empresa.nombre},
                "modulos": contexto["modulos_app"],
                "inicio_url": reverse("agenda_mobile_modules_screen" if acceso_modulos_adicional else "agenda_mobile", args=[empresa.slug]),
            })
    response["Cache-Control"] = "no-cache, no-store, must-revalidate"
    response["Pragma"] = "no-cache"
    response["Expires"] = "0"
    return response


def agenda_mobile_manifest(request, empresa_slug):
    empresa = _empresa_desde_slug(empresa_slug)
    acceso_denegado = _proteger_agenda_mobile(request, empresa)
    if acceso_denegado:
        return acceso_denegado
    inicio = reverse("agenda_mobile", args=[empresa.slug])
    icono = empresa.logo.url if empresa.logo else "/static/crm/hospital-mia-app.svg"
    icon_type = "image/svg+xml"
    if icono.lower().endswith((".jpg", ".jpeg")):
        icon_type = "image/jpeg"
    elif icono.lower().endswith(".png"):
        icon_type = "image/png"
    return JsonResponse(
        {
            "name": f"Agenda · {empresa.nombre}",
            "short_name": empresa.nombre[:24],
            "description": "Calendario móvil de citas conectado a DV Solutions ERP.",
            "id": inicio,
            "start_url": inicio,
            "scope": reverse("dashboard", args=[empresa.slug]),
            "display": "standalone",
            "orientation": "portrait-primary",
            "background_color": "#f4f8fb",
            "theme_color": "#12324a",
            "icons": [
                {"src": icono, "sizes": "192x192", "type": icon_type, "purpose": "any"},
                {"src": icono, "sizes": "512x512", "type": icon_type, "purpose": "any maskable"},
            ],
        },
        content_type="application/manifest+json",
    )


def agenda_mobile_service_worker(request, empresa_slug):
    empresa = _empresa_desde_slug(empresa_slug)
    acceso_denegado = _proteger_agenda_mobile(request, empresa)
    if acceso_denegado:
        return acceso_denegado
    inicio = reverse("agenda_mobile", args=[empresa.slug])
    script = f"""
const APP_HOME = {inicio!r};
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", event => event.waitUntil(self.clients.claim()));
self.addEventListener("notificationclick", event => {{
  event.notification.close();
  const target = event.notification.data?.url || APP_HOME;
  event.waitUntil(self.clients.matchAll({{type:"window", includeUncontrolled:true}}).then(clients => {{
    const visible = clients.find(client => "focus" in client);
    if (visible) {{ visible.navigate(target); return visible.focus(); }}
    return self.clients.openWindow(target);
  }}));
}});
self.addEventListener("message", event => {{
  if (event.data?.type !== "SHOW_APPOINTMENT") return;
  const payload = event.data.payload || {{}};
  self.registration.showNotification(payload.title || "Próxima cita", {{
    body: payload.body || "",
    icon: payload.icon || "/static/crm/hospital-mia-app.svg",
    badge: "/static/crm/hospital-mia-app.svg",
    tag: `cita-${{payload.id || "agenda"}}`,
    data: {{url: payload.url || APP_HOME}},
  }});
}});
"""
    if empresa.slug in {"hospital_mia", "medical_spa", "luque_aestetic", "serviciosmedicos"}:
        # Recovery is confined to the installed clinical APP entrypoint. Other
        # companies retain their original notification-only worker.
        from django.template.loader import render_to_string

        script = render_to_string("crm/mobile_app_service_worker.js", {"app_home": inicio})
    response = HttpResponse(script, content_type="application/javascript")
    response["Service-Worker-Allowed"] = reverse("dashboard", args=[empresa.slug])
    response["Cache-Control"] = "no-cache, no-store, must-revalidate"
    return response


@login_required
def buscar_pacientes_cita(request, empresa_slug):
    from core.clinical_permissions import pacientes_solo_tarjetas

    empresa_operativa = _empresa_desde_slug(empresa_slug)
    if not request.user.puede_acceder_empresa(empresa_operativa):
        return JsonResponse({"results": [], "error": "Acceso no autorizado."}, status=403)
    if not (
        request.user.tiene_permiso_erp("puede_citas", empresa_operativa)
        or request.user.tiene_alguna_permision_facturacion_empresa(empresa_operativa)
        or request.user.tiene_alguna_permision_clinica_empresa(empresa_operativa)
    ):
        return JsonResponse({"results": [], "error": "Sin permiso para gestionar citas."}, status=403)
    empresa = (
        empresa_operativa if pacientes_solo_tarjetas(request.user, empresa_operativa)
        else _empresa_origen_agenda_mobile(empresa_operativa)
    )

    query = " ".join((request.GET.get("q") or "").split())
    pacientes = Paciente.objects.filter(empresa=empresa, activo=True)
    datos_limitados = datos_paciente_limitados(request.user, empresa_operativa)
    identidad = None
    if (
        datos_limitados
        and request.user.tiene_permiso_erp("puede_buscar_pacientes_por_identidad", empresa_operativa)
        and request.user.puede_acceder_empresa(empresa)
        and request.user.tiene_permiso_erp("puede_buscar_pacientes_por_identidad", empresa)
    ):
        identidad = filtro_identidad_paciente(query)
    if identidad is not None:
        if any(caracter.isalpha() for caracter in query):
            por_nombre = Q()
            for termino in query.split():
                por_nombre &= Q(nombre__icontains=termino)
            identidad |= por_nombre
        pacientes = pacientes.filter(identidad)
    else:
        for termino in query.split():
            filtro = Q(nombre__icontains=termino)
            if not datos_limitados:
                filtro |= (
                    Q(primer_nombre__icontains=termino) | Q(segundo_nombre__icontains=termino)
                    | Q(primer_apellido__icontains=termino) | Q(segundo_apellido__icontains=termino)
                    | Q(identidad__icontains=termino) | Q(expediente_codigo__icontains=termino)
                    | Q(telefono__icontains=termino) | Q(whatsapp__icontains=termino) | Q(correo__icontains=termino)
                )
            pacientes = pacientes.filter(filtro)
    orden = ("nombre", "pk") if datos_limitados else ("-fecha_creacion", "nombre")
    respuesta = JsonResponse({
        "results": [
            _contacto_paciente_cita(paciente, request.user, datos_limitados=datos_limitados)
            for paciente in pacientes.order_by(*orden)[:12]
        ]
    })
    if datos_limitados:
        respuesta["Cache-Control"] = "private, no-store"
    return respuesta


@login_required
def buscar_clientes_cita(request, empresa_slug):
    empresa_operativa = _empresa_desde_slug(empresa_slug)
    if not request.user.puede_acceder_empresa(empresa_operativa):
        return JsonResponse({"results": [], "error": "Acceso no autorizado."}, status=403)
    if not (
        request.user.tiene_permiso_erp("puede_citas", empresa_operativa)
        or request.user.tiene_alguna_permision_facturacion_empresa(empresa_operativa)
        or request.user.tiene_alguna_permision_clinica_empresa(empresa_operativa)
    ):
        return JsonResponse({"results": [], "error": "Sin permiso para gestionar citas."}, status=403)
    empresa = _empresa_origen_agenda_mobile(empresa_operativa)

    query = " ".join((request.GET.get("q") or "").split())
    clientes = Cliente.objects.filter(empresa=empresa, activo=True)
    if datos_paciente_limitados(request.user, empresa_operativa):
        for termino in query.split():
            clientes = clientes.filter(nombre__icontains=termino)
        return JsonResponse({"results": list(clientes.order_by("nombre", "pk").values("id", "nombre")[:12])})
    for termino in query.split():
        clientes = clientes.filter(
            Q(nombre__icontains=termino)
            | Q(rtn__icontains=termino)
            | Q(telefono__icontains=termino)
            | Q(telefono_whatsapp__icontains=termino)
            | Q(correo__icontains=termino)
        )
    clientes = clientes.order_by("-id", "nombre")[:12]
    return JsonResponse({
        "results": [
            {
                "id": cliente.id,
                "nombre": cliente.nombre,
                "documento": cliente.rtn or "",
                "expediente": "",
                "telefono": cliente.telefono_whatsapp or cliente.telefono or "",
                "correo": cliente.correo or "",
            }
            for cliente in clientes
        ]
    })


def _guardar_paciente_rapido_cita(empresa, form, usuario):
    """Original quick-patient save, shared without rendering or new authority."""
    from clinica.views import _proximo_codigo_expediente, _sincronizar_cliente_facturacion_paciente

    with transaction.atomic():
        Empresa.objects.select_for_update().get(pk=empresa.pk)
        codigo = _proximo_codigo_expediente(empresa)
        prefijo, numero = codigo.rsplit("-", 1)
        while Paciente.objects.filter(empresa=empresa, expediente_codigo=codigo).exists():
            numero = str(int(numero) + 1).zfill(5)
            codigo = f"{prefijo}-{numero}"

        paciente = form.save(commit=False)
        paciente.empresa = empresa
        paciente.expediente_codigo = codigo
        paciente.creado_por = usuario
        paciente.activo = True
        paciente.save()
        _sincronizar_cliente_facturacion_paciente(paciente)

    return paciente


@login_required
@require_POST
def crear_paciente_rapido_cita(request, empresa_slug):
    from core.clinical_permissions import pacientes_solo_tarjetas

    empresa_operativa = _empresa_desde_slug(empresa_slug)
    if not request.user.puede_acceder_empresa(empresa_operativa):
        return JsonResponse({"ok": False, "error": "Acceso no autorizado."}, status=403)
    if pacientes_solo_tarjetas(request.user, empresa_operativa):
        return JsonResponse({"ok": False, "error": "Tu rol solo puede consultar tarjetas de pacientes."}, status=403)
    if not (
        request.user.tiene_permiso_erp("puede_citas", empresa_operativa)
        or request.user.tiene_alguna_permision_facturacion_empresa(empresa_operativa)
        or request.user.tiene_alguna_permision_clinica_empresa(empresa_operativa)
    ):
        return JsonResponse({"ok": False, "error": "Sin permiso para crear pacientes desde citas."}, status=403)
    empresa = _empresa_origen_agenda_mobile(empresa_operativa)
    es_clinica = empresa.tipo_solucion == "clinica" or empresa.tiene_modulo_activo("clinica_medica")
    if not es_clinica:
        return JsonResponse(
            {"ok": False, "error": "La creación de pacientes solo está disponible para empresas clínicas."},
            status=403,
        )

    form = PacienteRapidoCitaForm(request.POST, empresa=empresa)
    if not form.is_valid():
        errores = {
            campo: [str(error) for error in lista]
            for campo, lista in form.errors.items()
        }
        return JsonResponse(
            {"ok": False, "error": "Revisa los datos indicados.", "errors": errores},
            status=400,
        )

    paciente = _guardar_paciente_rapido_cita(empresa, form, request.user)

    contacto = {"id": paciente.id, "nombre": paciente.nombre}
    if not datos_paciente_limitados(request.user, empresa_operativa):
        contacto.update({
            "expediente": paciente.expediente_codigo,
            "documento": paciente.identidad or "",
            "telefono": paciente.whatsapp or paciente.telefono or "",
            "label": str(paciente),
        })
    return JsonResponse({"ok": True, "paciente": contacto})


@login_required
@require_POST
def crear_tipo_consulta_rapido(request, empresa_slug):
    empresa = _empresa_desde_slug(empresa_slug)
    if empresa.slug != "hospital_mia":
        return JsonResponse(
            {"ok": False, "error": "Esta función está disponible únicamente en Hospital Mía."},
            status=403,
        )
    if not request.user.puede_acceder_empresa(empresa):
        return JsonResponse({"ok": False, "error": "Acceso no autorizado."}, status=403)
    if not (
        request.user.is_superuser
        or request.user.tiene_permiso_erp("puede_citas", empresa)
        or request.user.tiene_permiso_erp("puede_configuracion_clinica", empresa)
    ):
        return JsonResponse(
            {"ok": False, "error": "Tu usuario no tiene permiso para administrar tipos de consulta."},
            status=403,
        )

    nombre = " ".join((request.POST.get("nombre") or "").split())
    categoria = (request.POST.get("categoria") or "consulta").strip()
    duracion_texto = (request.POST.get("duracion_minutos") or "30").strip()
    color_calendario = (request.POST.get("color_calendario") or "").strip().upper()
    categorias = dict(ServicioClinico.CATEGORIA_CHOICES)
    errores = {}
    if len(nombre) < 3:
        errores["nombre"] = ["Escribe un nombre de al menos 3 caracteres."]
    elif len(nombre) > 180:
        errores["nombre"] = ["El nombre no puede superar 180 caracteres."]
    if categoria not in categorias:
        errores["categoria"] = ["Selecciona una categoría válida."]
    if color_calendario and not re.fullmatch(r"#[0-9A-F]{6}", color_calendario):
        errores["color_calendario"] = ["Selecciona un color válido para el calendario."]
    try:
        duracion_minutos = int(duracion_texto)
        if duracion_minutos < 5 or duracion_minutos > 720:
            raise ValueError
    except (TypeError, ValueError):
        errores["duracion_minutos"] = ["La duración debe estar entre 5 y 720 minutos."]
    if errores:
        return JsonResponse(
            {"ok": False, "error": "Revisa los datos indicados.", "errors": errores},
            status=400,
        )

    servicio = ServicioClinico.objects.filter(empresa=empresa, nombre__iexact=nombre).first()
    creado = servicio is None
    if servicio is None:
        servicio = ServicioClinico.objects.create(
            empresa=empresa,
            nombre=nombre,
            categoria=categoria,
            duracion_minutos=duracion_minutos,
            color_calendario=color_calendario,
            activo=True,
        )
    else:
        servicio.nombre = nombre
        servicio.categoria = categoria
        servicio.duracion_minutos = duracion_minutos
        servicio.color_calendario = color_calendario
        servicio.activo = True
        servicio.save(update_fields=["nombre", "categoria", "duracion_minutos", "color_calendario", "activo"])

    return JsonResponse({
        "ok": True,
        "creado": creado,
        "servicio": {
            "id": servicio.id,
            "nombre": servicio.nombre,
            "categoria": servicio.categoria,
            "categoria_label": servicio.get_categoria_display(),
            "duracion_minutos": servicio.duracion_minutos,
            "color_calendario": servicio.color_calendario,
        },
    })


def _validar_nombre_tratamiento_rapido(nombre):
    """Original whitespace/length validation, shared by both presentations."""
    nombre = " ".join((nombre or "").split())
    if len(nombre) < 3 or len(nombre) > 180:
        raise ValidationError("Escriba un nombre de tratamiento entre 3 y 180 caracteres.")
    return nombre


def _guardar_tratamiento_rapido_agenda(empresa, nombre, usuario):
    """Original treatment option lookup/reactivation; caller authorizes its scope."""
    opcion, creada = OpcionServicioAgenda.objects.get_or_create(
        empresa=empresa,
        categoria="tratamientos",
        nombre__iexact=nombre,
        defaults={"nombre": nombre, "creado_por": usuario, "activo": True},
    )
    if not creada and not opcion.activo:
        opcion.activo = True
        opcion.save(update_fields=["activo"])
    return opcion, creada


@login_required
@require_POST
def crear_tratamiento_rapido(request, empresa_slug):
    empresa = _empresa_desde_slug(empresa_slug)
    if empresa.slug != "hospital_mia" or not request.user.puede_acceder_empresa(empresa):
        return JsonResponse({"ok": False, "error": "Acceso no autorizado."}, status=403)
    if not (
        request.user.is_superuser
        or request.user.tiene_permiso_erp("puede_citas", empresa)
        or request.user.tiene_permiso_erp("puede_configuracion_clinica", empresa)
    ):
        return JsonResponse({"ok": False, "error": "No tiene permiso para agregar tratamientos."}, status=403)
    try:
        nombre = _validar_nombre_tratamiento_rapido(request.POST.get("nombre"))
    except ValidationError as exc:
        return JsonResponse(
            {"ok": False, "error": exc.messages[0]},
            status=400,
        )
    opcion, creada = _guardar_tratamiento_rapido_agenda(empresa, nombre, request.user)
    return JsonResponse({"ok": True, "creada": creada, "opcion": {"id": opcion.id, "nombre": opcion.nombre}})


def _datos_progreso_servicios_paciente(empresa, paciente, formulario_recurso):
    """Original read-only progress query; native supplies an uninitialized form."""
    paciente_id = paciente.pk
    completadas = CitaCliente.objects.filter(
        empresa=empresa,
        paciente=paciente,
        estado="realizada",
        sesion_servicio__isnull=False,
    ).select_related("servicio_clinico")
    terapias = []
    camara = []
    for cita in completadas:
        recurso = formulario_recurso._recurso_capacidad_servicio(cita.servicio_clinico)
        if recurso == "terapias" and cita.fase_servicio:
            terapias.append({"fase": cita.fase_servicio, "sesion": cita.sesion_servicio})
        elif recurso == "camara_hiperbarica":
            camara.append(cita.sesion_servicio)
    programa_terapia = ProgramaTerapiaPostQuirurgica.objects.filter(
        empresa=empresa, paciente_id=paciente_id, activo=True
    ).first()
    return {
        "ok": True,
        "terapias": terapias,
        "camara": camara,
        "terapias_habilitadas": max(30, programa_terapia.sesiones_habilitadas) if programa_terapia else 30,
    }


@login_required
def progreso_servicios_paciente(request, empresa_slug):
    empresa = _empresa_desde_slug(empresa_slug)
    if empresa.slug != "hospital_mia" or not request.user.puede_acceder_empresa(empresa):
        return JsonResponse({"ok": False, "error": "Acceso no autorizado."}, status=403)
    try:
        paciente_id = int(request.GET.get("paciente") or 0)
    except (TypeError, ValueError):
        paciente_id = 0
    paciente = Paciente.objects.filter(empresa=empresa, activo=True, id=paciente_id).first()
    if not paciente:
        return JsonResponse({"ok": False, "error": "Seleccione un paciente válido."}, status=400)
    formulario_recurso = CitaClienteForm(empresa=empresa)
    return JsonResponse(_datos_progreso_servicios_paciente(empresa, paciente, formulario_recurso))


def _numero_contacto_cita(cita):
    if cita.paciente_id:
        return cita.paciente.whatsapp or cita.paciente.telefono or ""
    if cita.cliente_id:
        return cita.cliente.telefono_whatsapp or cita.cliente.telefono or ""
    return ""


def _enviar_aviso_cita_whatsapp(cita, *, aviso):
    config = ConfiguracionCRM.objects.filter(empresa=cita.empresa).first()
    if not config or not config.whatsapp_activo:
        raise WhatsAppAPIError("WhatsApp API no esta activo en CRM.")
    local = timezone.localtime(cita.fecha_hora)
    return enviar_plantilla_cita_whatsapp(
        config,
        _numero_contacto_cita(cita),
        paciente=cita.display_cliente,
        aviso=aviso,
        fecha=local.strftime("%d/%m/%Y"),
        hora=local.strftime("%I:%M %p"),
        consulta=cita.display_servicio,
        profesional=cita.display_responsable,
    )


def _redirect_agenda_accion(request, empresa):
    movil = request.POST.get("return_to") == "mobile"
    vista = request.POST.get("vista", "dia" if movil else "mes")
    fecha = request.POST.get("fecha", timezone.localdate().isoformat())
    destino = reverse("agenda_mobile" if movil else "agenda_citas", args=[empresa.slug])
    return redirect(f"{destino}?{urlencode({'vista': vista, 'fecha': fecha})}")


def _guardar_cancelacion_cita(request, cita, motivo, *, defer_notifications=False):
    """Original cancellation save; native callers defer only its notification."""
    nota = f"Cita cancelada desde agenda el {timezone.localtime(timezone.now()):%d/%m/%Y %I:%M %p}."
    if motivo:
        nota = f"{nota} Motivo: {motivo}"
    cita.estado = "cancelada"
    cita.observacion = f"{cita.observacion}\n{nota}".strip() if cita.observacion else nota
    cita.save(update_fields=["estado", "observacion"])
    cita.notificaciones_whatsapp.filter(estado__in=["pendiente", "error"]).update(estado="omitido")
    _sincronizar_cita_clinica(cita)
    def notify():
        try:
            _enviar_aviso_cita_whatsapp(cita, aviso="cita cancelada")
            messages.success(request, "Cita cancelada y aviso enviado por WhatsApp.")
        except WhatsAppAPIError as exc:
            messages.warning(request, f"Cita cancelada, pero no se pudo enviar WhatsApp: {exc}")
    if defer_notifications:
        transaction.on_commit(notify, robust=True)
    else:
        notify()
    return cita


@login_required
@require_POST
def cancelar_cita_whatsapp(request, empresa_slug, cita_id):
    empresa = _empresa_desde_slug(empresa_slug)
    cita = get_object_or_404(CitaCliente.objects.select_related("paciente", "cliente", "servicio_clinico", "profesional_salud"), empresa=empresa, id=cita_id)
    motivo = (request.POST.get("motivo") or "").strip()
    _guardar_cancelacion_cita(request, cita, motivo)
    return _redirect_agenda_accion(request, empresa)


@login_required
@require_POST
def reagendar_cita_whatsapp(request, empresa_slug, cita_id):
    from .mobile_rescheduling import EMPRESAS_REAGENDADO_APP, ReagendarCitaAppForm

    empresa = _empresa_desde_slug(empresa_slug)
    cita = get_object_or_404(CitaCliente.objects.select_related("paciente", "cliente", "servicio_clinico", "profesional_salud"), empresa=empresa, id=cita_id)
    reagendado_app = request.POST.get("return_to") == "mobile" and empresa.slug in EMPRESAS_REAGENDADO_APP
    if reagendado_app and (
        not request.user.puede_acceder_empresa(empresa)
        or not _permisos_accion_agenda(request.user, empresa)["reagendar"]
    ):
        raise PermissionDenied("Tu rol no tiene permiso para reagendar citas en esta empresa.")
    nueva_fecha_raw = request.POST.get("nueva_fecha_hora")
    if not nueva_fecha_raw:
        fecha_form = (request.POST.get("nueva_fecha") or "").strip()
        hora_form = (request.POST.get("nueva_hora") or "").strip()
        periodo_form = (request.POST.get("nueva_periodo") or "AM").strip().upper()
        try:
            hora_num, minuto_num = [int(parte) for parte in hora_form.split(":", 1)]
            if periodo_form == "PM" and hora_num != 12:
                hora_num += 12
            if periodo_form == "AM" and hora_num == 12:
                hora_num = 0
            nueva_fecha_raw = f"{fecha_form}T{hora_num:02d}:{minuto_num:02d}"
        except (TypeError, ValueError):
            nueva_fecha_raw = ""
    if reagendado_app:
        datos = request.POST.copy()
        datos["nueva_fecha_hora"] = nueva_fecha_raw or ""
        form = ReagendarCitaAppForm(datos, cita=cita)
        if not form.is_valid():
            for errores in form.errors.values():
                for error in errores:
                    messages.error(request, error)
            destino = reverse("agenda_mobile", args=[empresa.slug])
            fecha_original = timezone.localtime(cita.fecha_hora).date().isoformat()
            return redirect(f"{destino}?vista=dia&fecha={fecha_original}&app=agenda#agenda-app")
        nueva_fecha = form.cleaned_data["nueva_fecha_hora"]
    else:
        # Keep the existing web and other-company request contract unchanged.
        nueva_fecha = parse_datetime(nueva_fecha_raw or "")
        if not nueva_fecha:
            messages.error(request, "Selecciona una nueva fecha y hora valida para reagendar.")
            return _redirect_agenda_accion(request, empresa)
        if timezone.is_naive(nueva_fecha):
            nueva_fecha = timezone.make_aware(nueva_fecha, timezone.get_current_timezone())
    _guardar_reagendado_cita(request, cita, nueva_fecha,
        nuevo_fin=form.cleaned_data["nueva_fecha_hora_fin"] if reagendado_app else None,
        duracion_minutos=form.cleaned_data["duracion_minutos"] if reagendado_app else None,
        fin_anterior=form.fin_anterior if reagendado_app else None, atomic=reagendado_app)
    local = timezone.localtime(cita.fecha_hora)
    vista = "agenda_mobile" if request.POST.get("return_to") == "mobile" else "agenda_citas"
    return redirect(f"{reverse(vista, args=[empresa.slug])}?vista=dia&fecha={local.date().isoformat()}")


def _guardar_reagendado_cita(request, cita, nueva_fecha, *, nuevo_fin=None,
                              duracion_minutos=None, fin_anterior=None, atomic=False,
                              defer_notifications=False):
    """Share the original interval save without rebuilding its form rules."""
    from contextlib import nullcontext

    campos_actualizados = ["fecha_hora", "estado", "observacion"]
    if fin_anterior is not None:
        cita.cirugia_fin_estimada = nuevo_fin
        cita.duracion_minutos = duracion_minutos
        campos_actualizados.extend(["cirugia_fin_estimada", "duracion_minutos"])
    fecha_anterior = timezone.localtime(cita.fecha_hora)
    cita.fecha_hora = nueva_fecha
    cita.estado = "confirmada" if cita.estado == "cancelada" else cita.estado
    nota = (
        f"Cita reagendada desde agenda el {timezone.localtime(timezone.now()):%d/%m/%Y %I:%M %p}. "
        f"Antes: {fecha_anterior:%d/%m/%Y %I:%M %p}. Nueva: {timezone.localtime(nueva_fecha):%d/%m/%Y %I:%M %p}."
    )
    if fin_anterior is not None:
        nota = (
            f"{nota} Fin anterior: {timezone.localtime(fin_anterior):%d/%m/%Y %I:%M %p}. "
            f"Nuevo fin: {timezone.localtime(cita.cirugia_fin_estimada):%d/%m/%Y %I:%M %p}."
        )
    cita.observacion = f"{cita.observacion}\n{nota}".strip() if cita.observacion else nota
    with (transaction.atomic() if atomic else nullcontext()):
        cita.save(update_fields=campos_actualizados)
        _sincronizar_cita_clinica(cita)
    def notify():
        programar_notificaciones_cita(cita)
        try:
            _enviar_aviso_cita_whatsapp(cita, aviso="cita reagendada")
            messages.success(request, "Cita reagendada y aviso enviado por WhatsApp.")
        except WhatsAppAPIError as exc:
            messages.warning(request, f"Cita reagendada, pero no se pudo enviar WhatsApp: {exc}")
    if defer_notifications:
        transaction.on_commit(notify, robust=True)
    else:
        notify()
    return cita


def _guardar_estado_cita(cita, estado, *, defer_notifications=False):
    cita.estado = estado
    cita.save(update_fields=["estado"])
    _sincronizar_cita_clinica(cita)
    if defer_notifications:
        transaction.on_commit(lambda: programar_notificaciones_cita(cita), robust=True)
    else:
        programar_notificaciones_cita(cita)
    return cita


@login_required
@require_POST
def actualizar_estado_cita(request, empresa_slug, cita_id):
    empresa = _empresa_desde_slug(empresa_slug)
    cita = get_object_or_404(CitaCliente, empresa=empresa, id=cita_id)
    estado = request.POST.get("estado")
    if estado == "cancelada" and not _permisos_accion_agenda(request.user, empresa)["cancelar"]:
        raise PermissionDenied("Tu rol no tiene permiso para cancelar citas.")
    estados_validos = {codigo for codigo, _ in CitaCliente.ESTADO_CHOICES}
    if estado not in estados_validos:
        messages.error(request, "El estado solicitado no es válido.")
    else:
        _guardar_estado_cita(cita, estado)
        messages.success(request, f"Cita marcada como {cita.get_estado_display()}.")
    regreso_movil = request.POST.get("return_to") == "mobile"
    vista = request.POST.get("vista", "dia" if regreso_movil else "mes")
    fecha = request.POST.get("fecha", timezone.localdate().isoformat())
    url = reverse("agenda_mobile" if regreso_movil else "agenda_citas", args=[empresa.slug])
    return redirect(f"{url}?vista={vista}&fecha={fecha}")


@login_required
@require_http_methods(["GET", "POST"])
def eliminar_cita(request, empresa_slug, cita_id):
    empresa = _empresa_desde_slug(empresa_slug)
    cita = get_object_or_404(CitaCliente, empresa=empresa, id=cita_id)
    datos_regreso = request.POST if request.method == "POST" else request.GET
    regreso_movil = datos_regreso.get("return_to") == "mobile"
    vista = datos_regreso.get("vista", "dia" if regreso_movil else "mes")
    fecha = datos_regreso.get("fecha", timezone.localtime(cita.fecha_hora).date().isoformat())
    url = reverse("agenda_mobile" if regreso_movil else "agenda_citas", args=[empresa.slug])

    if request.method == "GET":
        return render(request, "crm/confirmar_eliminar_cita.html", {
            "empresa": empresa,
            "cita": cita,
            "vista": vista,
            "fecha": fecha,
            "regreso_movil": regreso_movil,
            "cancel_url": f"{url}?vista={vista}&fecha={fecha}",
        })

    motivo = (request.POST.get("motivo_eliminacion") or "").strip()

    if len(motivo) < 5:
        messages.error(request, "Explica el motivo de la eliminación con al menos 5 caracteres.")
        return redirect(f"{url}?vista={vista}&fecha={fecha}")

    referencia = cita.display_servicio or cita.titulo
    paciente = cita.display_cliente
    cita_clinica = cita.cita_clinica
    with transaction.atomic():
        # Los recordatorios de WhatsApp se eliminan en cascada junto con la cita.
        cita.delete()
        # La agenda clínica es el registro operativo vinculado; no debe quedar huérfano.
        if cita_clinica:
            cita_clinica.delete()

    messages.success(request, f"Cita eliminada: {referencia} · {paciente}.")
    return redirect(f"{url}?vista={vista}&fecha={fecha}")
