from datetime import datetime, time, timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from facturacion.models import Cliente

from .constants import EMPRESA_RECORDATORIOS_CITA_AUTOMATICOS, EMPRESAS_WHATSAPP_CITAS
from .models import CitaCliente, ConfiguracionCRM, NotificacionCitaWhatsApp, NotificacionCumpleanosWhatsApp, PlantillaMensaje
from .services import WhatsAppAPIError, enviar_plantilla_cita_whatsapp, enviar_plantilla_marketing_whatsapp
from .tokens import construir_url_respuesta_cita

HORA_RECORDATORIO_CITA = time(9, 0)
TIPOS_RECORDATORIOS_AUTOMATICOS = {
    NotificacionCitaWhatsApp.TIPO_SEMANA,
    NotificacionCitaWhatsApp.TIPO_DIA,
}


def _numero_cita(cita):
    if cita.paciente_id:
        return cita.paciente.whatsapp or cita.paciente.telefono or ""
    if cita.cliente_id:
        return cita.cliente.telefono_whatsapp or cita.cliente.telefono or ""
    return ""


def programar_notificaciones_cita(cita, ahora=None):
    if cita.empresa.slug not in EMPRESAS_WHATSAPP_CITAS:
        return []
    ahora = ahora or timezone.now()
    zona = timezone.get_current_timezone()
    fecha_local = timezone.localtime(cita.fecha_hora, zona).date()
    automaticos = cita.empresa.slug == EMPRESA_RECORDATORIOS_CITA_AUTOMATICOS

    def a_las_nueve(dias_antes):
        fecha_recordatorio = fecha_local - timedelta(days=dias_antes)
        return timezone.make_aware(datetime.combine(fecha_recordatorio, HORA_RECORDATORIO_CITA), zona)

    reglas = [
        (NotificacionCitaWhatsApp.TIPO_CONFIRMACION, cita.enviar_confirmacion_whatsapp, ahora),
        (NotificacionCitaWhatsApp.TIPO_SEMANA, cita.recordatorio_semana_whatsapp, a_las_nueve(5)),
        (NotificacionCitaWhatsApp.TIPO_TRES_DIAS, cita.recordatorio_tres_dias_whatsapp, a_las_nueve(3)),
        (NotificacionCitaWhatsApp.TIPO_DIA, cita.recordatorio_dia_whatsapp, a_las_nueve(1)),
    ]
    resultado = []
    for tipo, activo, programada in reglas:
        if automaticos:
            activo = tipo in TIPOS_RECORDATORIOS_AUTOMATICOS
        existente = NotificacionCitaWhatsApp.objects.filter(cita=cita, tipo=tipo).first()
        if not activo:
            if existente and existente.estado in {"pendiente", "error"}:
                existente.estado = "omitido"
                existente.save(update_fields=["estado", "fecha_actualizacion"])
            continue
        # Si la cita fue creada después del momento de un recordatorio, no lo enviamos tarde.
        if not existente and tipo != NotificacionCitaWhatsApp.TIPO_CONFIRMACION and programada <= ahora:
            continue
        if not existente:
            notificacion = NotificacionCitaWhatsApp.objects.create(
                cita=cita, tipo=tipo, programada_para=programada
            )
        else:
            notificacion = existente
        # Solo reprogramamos avisos todavía futuros; los que ya vencieron deben
        # quedar disponibles para que el procesador los envíe y controle reintentos.
        if (
            notificacion.estado != "enviado"
            and programada > ahora
            and (
                notificacion.programada_para != programada
                or automaticos and notificacion.estado == "omitido"
                and cita.estado in {"pendiente", "confirmada"}
            )
        ):
            notificacion.programada_para = programada
            notificacion.estado = "pendiente"
            notificacion.intentos = 0
            notificacion.ultimo_error = ""
            notificacion.save(update_fields=["programada_para", "estado", "intentos", "ultimo_error", "fecha_actualizacion"])
        resultado.append(notificacion)
    return resultado


def procesar_notificacion(notificacion_id, ahora=None):
    ahora = ahora or timezone.now()
    with transaction.atomic():
        # PostgreSQL no permite aplicar FOR UPDATE sobre el lado nullable de
        # joins externos. Bloqueamos solo la fila de la notificacion y luego
        # cargamos la cita con sus relaciones opcionales para armar el mensaje.
        notificacion = NotificacionCitaWhatsApp.objects.select_for_update().get(id=notificacion_id)
        if notificacion.estado in {"enviado", "omitido"} or notificacion.programada_para > ahora:
            return notificacion
        cita = CitaCliente.objects.select_related(
            "empresa", "paciente", "cliente", "servicio_clinico", "profesional_salud"
        ).get(id=notificacion.cita_id)
        if cita.estado in {"cancelada", "realizada"} or cita.fecha_hora <= ahora:
            notificacion.estado = "omitido"
            notificacion.save(update_fields=["estado", "fecha_actualizacion"])
            return notificacion
        automaticos = cita.empresa.slug == EMPRESA_RECORDATORIOS_CITA_AUTOMATICOS
        if automaticos and notificacion.tipo not in TIPOS_RECORDATORIOS_AUTOMATICOS:
            notificacion.estado = "omitido"
            notificacion.save(update_fields=["estado", "fecha_actualizacion"])
            return notificacion
        config = ConfiguracionCRM.objects.filter(empresa=cita.empresa).first()
        if not config or not config.whatsapp_activo or not config.recordatorio_citas_activo:
            return notificacion
        local = timezone.localtime(cita.fecha_hora)
        aviso = {
            "confirmacion": "confirmación de cita",
            "semana": "recordatorio: faltan cinco dias",
            "tres_dias": "recordatorio: faltan tres dias",
            "dia": "recordatorio: su cita es mañana",
        }[notificacion.tipo]
        try:
            enlace_respuesta = (
                construir_url_respuesta_cita(cita, base_url=settings.PUBLIC_BASE_URL)
                if config.whatsapp_cita_incluir_enlace
                else None
            )
            respuesta = enviar_plantilla_cita_whatsapp(
                config,
                _numero_cita(cita),
                paciente=cita.display_cliente,
                aviso=aviso,
                fecha=local.strftime("%d/%m/%Y"),
                hora=local.strftime("%I:%M %p"),
                consulta=cita.display_servicio,
                profesional=cita.display_responsable,
                enlace=enlace_respuesta,
            )
        except WhatsAppAPIError as exc:
            notificacion.estado = "error"
            notificacion.intentos += 1
            notificacion.ultimo_error = str(exc)
            notificacion.save(update_fields=["estado", "intentos", "ultimo_error", "fecha_actualizacion"])
            return notificacion
        notificacion.estado = "enviado"
        notificacion.intentos += 1
        notificacion.ultimo_error = ""
        notificacion.respuesta = respuesta or {}
        notificacion.enviada_en = ahora
        notificacion.save(update_fields=["estado", "intentos", "ultimo_error", "respuesta", "enviada_en", "fecha_actualizacion"])
        return notificacion


def procesar_recordatorios_hospital_mia(ahora=None):
    ahora = ahora or timezone.now()
    citas = CitaCliente.objects.filter(
        empresa__slug__in=EMPRESAS_WHATSAPP_CITAS,
        fecha_hora__gt=ahora,
        estado__in=["pendiente", "confirmada"],
    ).select_related("empresa")
    for cita in citas.iterator():
        programar_notificaciones_cita(cita, ahora=ahora)
    pendientes = list(NotificacionCitaWhatsApp.objects.filter(
        cita__empresa__slug__in=EMPRESAS_WHATSAPP_CITAS,
        estado__in=["pendiente", "error"],
        intentos__lt=3,
        programada_para__lte=ahora,
    ).values_list("id", flat=True))
    resultados = [procesar_notificacion(notificacion_id, ahora=ahora) for notificacion_id in pendientes]
    resultado_cumpleanos = procesar_recordatorios_cumpleanos(ahora=ahora)
    return {
        "procesadas": len(resultados),
        "enviadas": sum(1 for item in resultados if item.estado == "enviado"),
        "errores": sum(1 for item in resultados if item.estado == "error"),
        "cumpleanos_procesadas": resultado_cumpleanos["procesadas"],
        "cumpleanos_enviadas": resultado_cumpleanos["enviadas"],
        "cumpleanos_errores": resultado_cumpleanos["errores"],
    }


def programar_notificaciones_cumpleanos(ahora=None):
    ahora = ahora or timezone.now()
    zona = timezone.get_current_timezone()
    hoy = timezone.localtime(ahora, zona).date()
    creadas = 0
    empresas = ConfiguracionCRM.objects.filter(
        whatsapp_activo=True,
        recordatorio_cumpleanos_activo=True,
    ).select_related("empresa")
    for config in empresas:
        plantilla = PlantillaMensaje.objects.filter(
            empresa=config.empresa,
            tipo="cumpleanos",
            activa=True,
            canal__in=["whatsapp", "ambos"],
        ).order_by("nombre").first()
        if not plantilla:
            continue
        reglas = []
        if config.cumpleanos_recordatorio_7_dias:
            reglas.append(7)
        if config.cumpleanos_recordatorio_1_dia:
            reglas.append(1)
        for dias_antes in reglas:
            fecha_objetivo = hoy + timedelta(days=dias_antes)
            clientes = Cliente.objects.filter(
                empresa=config.empresa,
                activo=True,
                fecha_nacimiento__month=fecha_objetivo.month,
                fecha_nacimiento__day=fecha_objetivo.day,
            ).exclude(fecha_nacimiento__isnull=True)
            programada_para = timezone.make_aware(datetime.combine(hoy, HORA_RECORDATORIO_CITA), zona)
            for cliente in clientes.iterator():
                mensaje = plantilla.render(cliente=cliente)
                _, creado = NotificacionCumpleanosWhatsApp.objects.get_or_create(
                    empresa=config.empresa,
                    cliente=cliente,
                    dias_antes=dias_antes,
                    cumpleanos_fecha=fecha_objetivo,
                    defaults={
                        "plantilla": plantilla,
                        "programada_para": programada_para,
                        "mensaje": mensaje,
                    },
                )
                if creado:
                    creadas += 1
    return creadas


def procesar_notificacion_cumpleanos(notificacion_id, ahora=None):
    ahora = ahora or timezone.now()
    with transaction.atomic():
        notificacion = NotificacionCumpleanosWhatsApp.objects.select_for_update().select_related(
            "empresa", "cliente", "plantilla"
        ).get(id=notificacion_id)
        if notificacion.estado == "enviado" or notificacion.programada_para > ahora:
            return notificacion
        config = ConfiguracionCRM.objects.filter(empresa=notificacion.empresa).first()
        if not config or not config.whatsapp_activo or not config.recordatorio_cumpleanos_activo:
            return notificacion
        numero = notificacion.cliente.telefono_whatsapp or notificacion.cliente.telefono
        try:
            respuesta = enviar_plantilla_marketing_whatsapp(
                config,
                numero,
                nombre_cliente=notificacion.cliente.nombre,
                promocion=notificacion.mensaje,
                vigencia=f"cumpleaños {notificacion.cumpleanos_fecha:%d/%m/%Y}",
                enlace="responde a este mensaje",
            )
        except WhatsAppAPIError as exc:
            notificacion.estado = "error"
            notificacion.intentos += 1
            notificacion.ultimo_error = str(exc)
            notificacion.save(update_fields=["estado", "intentos", "ultimo_error", "fecha_actualizacion"])
            return notificacion
        notificacion.estado = "enviado"
        notificacion.intentos += 1
        notificacion.ultimo_error = ""
        notificacion.respuesta = respuesta or {}
        notificacion.enviada_en = ahora
        notificacion.save(update_fields=["estado", "intentos", "ultimo_error", "respuesta", "enviada_en", "fecha_actualizacion"])
        return notificacion


def procesar_recordatorios_cumpleanos(ahora=None):
    ahora = ahora or timezone.now()
    programar_notificaciones_cumpleanos(ahora=ahora)
    pendientes = list(NotificacionCumpleanosWhatsApp.objects.filter(
        estado__in=["pendiente", "error"],
        intentos__lt=3,
        programada_para__lte=ahora,
    ).values_list("id", flat=True))
    resultados = [procesar_notificacion_cumpleanos(notificacion_id, ahora=ahora) for notificacion_id in pendientes]
    return {
        "procesadas": len(resultados),
        "enviadas": sum(1 for item in resultados if item.estado == "enviado"),
        "errores": sum(1 for item in resultados if item.estado == "error"),
    }
