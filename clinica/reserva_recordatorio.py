"""Agenda una cita real solo cuando se confirma un horario desde el recordatorio."""

import importlib
import re
from datetime import timedelta
from urllib.parse import quote

from django.conf import settings
from django.core import signing
from django.core.exceptions import FieldDoesNotExist, ValidationError
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import constant_time_compare
from django.utils.dateparse import parse_datetime
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_http_methods

from crm.models import CitaCliente, ConfiguracionCRM
from crm.services import normalizar_telefono_hn

from .models import CitaClinica, Paciente
from .restricciones_citas import validar_paciente_para_cita


RUTA = "clinica_agendar_recordatorio_tratamiento"
TEMPLATE = "clinica/agendar_recordatorio_tratamiento.html"
MODULO_AGENDA = "crm.public_booking_availability"
FIRMA_HORARIO = "clinica.reserva_recordatorio.horario.v1"
ZONA_HOSPITAL = "America/Tegucigalpa"


def _agenda_publica():
    try:
        return importlib.import_module(MODULO_AGENDA)
    except ModuleNotFoundError as exc:
        if exc.name != MODULO_AGENDA:
            raise
        return None


def _recepcion_url(empresa):
    telefono = getattr(settings, "HOSPITAL_MIA_RECEPCION_WHATSAPP", "")
    if not telefono:
        telefono = ConfiguracionCRM.objects.filter(empresa=empresa).values_list(
            "whatsapp_numero_conectado", flat=True,
        ).first()
    numero = normalizar_telefono_hn(telefono)
    if not re.fullmatch(r"[1-9][0-9]{7,14}", numero, flags=re.ASCII):
        return ""
    mensaje = quote("Hola. Necesito ayuda de recepción para agendar una cita en otro horario.")
    return f"https://wa.me/{numero}?text={mensaje}"


def disponibilidad_reserva_configurada(empresa):
    agenda = _agenda_publica()
    if agenda is None or not _recepcion_url(empresa):
        return False
    try:
        agenda.validate_public_booking_configuration(empresa)
    except agenda.PublicBookingUnavailable:
        return False
    return True


def _respuesta(request, estado, *, recepcion_url="", mensaje="", dias=(), fecha_cita=None, status=200):
    respuesta = render(request, TEMPLATE, {
        "estado": estado, "recepcion_url": recepcion_url, "mensaje": mensaje,
        "dias": dias, "fecha_cita": fecha_cita,
    }, status=status)
    return _privada(respuesta)


def _privada(respuesta):
    respuesta["Cache-Control"] = "private, no-store"
    respuesta["Referrer-Policy"] = "no-referrer"
    respuesta["X-Robots-Tag"] = "noindex, nofollow"
    return respuesta


def error_csrf_recordatorio(request):
    return _respuesta(
        request, "no_disponible", status=403,
        mensaje="No se pudo confirmar el horario. Abra otra vez el enlace de WhatsApp e inténtelo de nuevo.",
    )


def _candidata(recordatorio, ahora):
    paciente = recordatorio.paciente
    servicio = recordatorio.servicio
    profesional = recordatorio.profesional
    if (
        not recordatorio.empresa.activa or recordatorio.empresa.slug != "hospital_mia"
        or not paciente.activo or paciente.no_agendar or paciente.empresa_id != recordatorio.empresa_id
        or not servicio or not servicio.activo or servicio.empresa_id != recordatorio.empresa_id
        or not profesional or not profesional.activo or profesional.empresa_id != recordatorio.empresa_id
    ):
        return None
    return CitaCliente(
        empresa=recordatorio.empresa, paciente=paciente, servicio_clinico=servicio,
        profesional_salud=profesional, responsable=profesional.nombre[:120],
        titulo=servicio.nombre, estado="confirmada", tipo_paciente=CitaCliente.TipoPaciente.RECURRENTE,
        # El lector actual espera una fecha de origen futura y omite esa hora.
        # El ancla está fuera de su horizonte de hasta 90 días y jamás se guarda.
        fecha_hora=ahora + timedelta(days=365), duracion_minutos=servicio.duracion_minutos or 30,
        enviar_confirmacion_whatsapp=False, recordatorio_tres_dias_whatsapp=False,
    )


def _dias_disponibles(agenda, candidata, recordatorio, ahora):
    dias = []
    for dia in agenda.get_public_available_days(candidata, now=ahora):
        horarios = [{
            "valor": signing.dumps(
                {"recordatorio": recordatorio.pk, "empresa": recordatorio.empresa_id, "inicio": inicio.isoformat()},
                salt=FIRMA_HORARIO,
            ),
            "etiqueta": timezone.localtime(inicio).strftime("%I:%M %p"),
        } for inicio in dia["slots"]]
        dias.append({"fecha": dia["date"], "horarios": horarios})
    return dias


def _hora_elegida(request, recordatorio):
    valores = request.POST.getlist("horario")
    if len(valores) != 1 or len(valores[0]) > 512:
        return None
    try:
        datos = signing.loads(valores[0], salt=FIRMA_HORARIO, max_age=3600)
        if datos.get("recordatorio") != recordatorio.pk or datos.get("empresa") != recordatorio.empresa_id:
            return None
        inicio = parse_datetime(datos.get("inicio", ""))
    except (AttributeError, signing.BadSignature, TypeError, ValueError, OverflowError):
        return None
    return inicio if inicio and timezone.is_aware(inicio) else None


def _recibo(request, recordatorio, recepcion_url):
    cita = CitaClinica.objects.filter(
        pk=recordatorio.cita_clinica_agendada_id, empresa_id=recordatorio.empresa_id,
        paciente_id=recordatorio.paciente_id,
    ).exclude(estado__in=("cancelada", "no_asistio")).only("fecha_hora").first()
    if cita:
        return _respuesta(request, "confirmada", recepcion_url=recepcion_url, fecha_cita=cita.fecha_hora)
    return _respuesta(
        request, "no_disponible", recepcion_url=recepcion_url,
        mensaje="Este enlace ya se utilizó. Contacte a recepción para consultar su cita.",
    )


def _confirmar(agenda, empresa_id, token, inicio):
    from crm.appointment_notifications import programar_notificaciones_cita
    from crm.views import _sincronizar_cita_clinica
    from .recordatorios_tratamiento import (
        contacto_recordatorio_paciente, huella_contacto_recordatorio, recordatorio_desde_token,
    )

    with agenda.booking_lock(empresa_id):
        recordatorio = recordatorio_desde_token(token, bloquear=True)
        if recordatorio is None or recordatorio.empresa_id != empresa_id:
            return False
        if recordatorio.fecha_agendada or recordatorio.cita_clinica_agendada_id:
            return True
        paciente = Paciente.objects.select_for_update().get(pk=recordatorio.paciente_id, empresa_id=empresa_id)
        recordatorio.paciente = paciente
        numero = contacto_recordatorio_paciente(paciente)
        if not numero or not constant_time_compare(recordatorio.destino_huella, huella_contacto_recordatorio(numero)):
            return False
        validar_paciente_para_cita(recordatorio.paciente_id, empresa_id, bloquear=True)
        ahora = timezone.now()
        candidata = _candidata(recordatorio, ahora)
        if candidata is None:
            raise agenda.PublicBookingUnavailable
        agenda.validate_public_slot(candidata, inicio, now=ahora)
        candidata.fecha_hora = inicio
        candidata._public_booking_strict = True
        try:
            CitaCliente._meta.get_field("reprogramada_publicamente")
        except FieldDoesNotExist:
            pass
        else:
            # En producción este indicador protege el horario también de guardados posteriores.
            candidata.reprogramada_publicamente = True
        candidata.save()
        _sincronizar_cita_clinica(candidata)
        candidata.cita_clinica.canal = "whatsapp"
        candidata.cita_clinica.save(update_fields=["canal"])
        recordatorio.cita_clinica_agendada = candidata.cita_clinica
        recordatorio.fecha_agendada = inicio
        recordatorio.save(update_fields=["cita_clinica_agendada", "fecha_agendada"])
        programar_notificaciones_cita(candidata)
        return True


@require_http_methods(("GET", "HEAD", "POST"))
@csrf_protect
def agendar_recordatorio_tratamiento(request, token):
    from .recordatorios_tratamiento import recordatorio_desde_token

    with timezone.override(ZONA_HOSPITAL):
        recordatorio = recordatorio_desde_token(token)
        if recordatorio is None:
            return _respuesta(request, "enlace_invalido", status=410)
        recepcion_url = _recepcion_url(recordatorio.empresa)
        if recordatorio.fecha_agendada or recordatorio.cita_clinica_agendada_id:
            return _recibo(request, recordatorio, recepcion_url)
        ahora = timezone.now()
        agenda = _agenda_publica()
        candidata = _candidata(recordatorio, ahora) if agenda else None
        if candidata is None:
            return _respuesta(request, "no_disponible", recepcion_url=recepcion_url)
        estado, status = "disponible", 200
        if request.method == "POST":
            estado, status = "horario_ocupado", 409
            inicio = _hora_elegida(request, recordatorio)
            if inicio is not None:
                try:
                    if not _confirmar(agenda, recordatorio.empresa_id, token, inicio):
                        return _respuesta(request, "enlace_invalido", status=410)
                    respuesta = redirect(reverse(RUTA, args=[token]))
                    respuesta.status_code = 303
                    return _privada(respuesta)
                except agenda.PublicBookingUnavailable:
                    return _respuesta(request, "no_disponible", recepcion_url=recepcion_url)
                except (Paciente.DoesNotExist, ValidationError):
                    pass
        try:
            dias = _dias_disponibles(agenda, candidata, recordatorio, ahora)
        except agenda.PublicBookingUnavailable:
            dias = []
        mensaje = "Ese horario ya no está disponible. Elija otro horario o escríbale a recepción." if estado == "horario_ocupado" else ""
        return _respuesta(
            request, estado if dias else "no_disponible", dias=dias,
            recepcion_url=recepcion_url, mensaje=mensaje, status=status,
        )
