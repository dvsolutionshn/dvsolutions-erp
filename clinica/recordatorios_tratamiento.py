"""Programación de recordatorios independientes del calendario clínico."""

import logging
import os
import re
from datetime import timedelta
from urllib.error import HTTPError
from urllib.parse import urlsplit
from uuid import UUID

from django.apps import apps
from django.conf import settings
from django.core import signing
from django.db import transaction
from django.db.models import Q
from django.db.models.functions import Trim
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac

from crm.models import CitaCliente, ConfiguracionCRM
from crm.services import WhatsAppAPIError, _post_whatsapp, normalizar_telefono_hn

from .models import CitaClinica, Paciente, RecordatorioTratamientoWhatsApp
from .previsualizacion_enlaces_historia import _normalizar_contacto


logger = logging.getLogger(__name__)
HOSPITAL_MIA = "hospital_mia"
URL_RECORDATORIO = "clinica_agendar_recordatorio_tratamiento"
SAL_FIRMA = "clinica.recordatorio-tratamiento.whatsapp.v1"
SAL_CONTACTO = "clinica.recordatorio-tratamiento.destino.v1"
VIGENCIA_ENLACE = timedelta(days=15)
LIMITE_ENVIO_EN_PROCESO = timedelta(minutes=10)
ESPERA_CUOTA = timedelta(minutes=5)
INTENTOS_MAXIMOS = 4
ESTADO = RecordatorioTratamientoWhatsApp.Estado
TIPO = RecordatorioTratamientoWhatsApp.Tipo


def _activado(clave):
    valor = getattr(settings, clave, os.environ.get(clave, ""))
    return str(valor).strip().lower() in {"1", "true", "yes", "on"}


def recordatorios_tratamiento_activos():
    return _activado("HOSPITAL_MIA_RECORDATORIOS_TRATAMIENTO_ACTIVOS")


def _planificacion_cirugia_activa():
    return _activado("HOSPITAL_MIA_PLANIFICACION_CIRUGIA_ACTIVA")


def _configuracion_plantilla(sufijo):
    clave = f"WHATSAPP_PLANTILLA_{sufijo}"
    nombre = str(getattr(settings, clave, os.environ.get(clave, ""))).strip()
    clave_idioma = f"WHATSAPP_IDIOMA_{sufijo}"
    idioma = str(getattr(settings, clave_idioma, os.environ.get(clave_idioma, "es"))).strip()
    if not re.fullmatch(r"[a-z0-9_]{1,128}", nombre) or not re.fullmatch(r"[a-z]{2,3}(?:_[A-Z]{2})?", idioma):
        return None
    return nombre, idioma


def configuracion_plantilla_recordatorio():
    return _configuracion_plantilla("RECORDATORIO_TRATAMIENTO")


def _configuracion_whatsapp_empresa(empresa):
    if not (
        empresa.slug == HOSPITAL_MIA and empresa.activa and empresa.licencia_operativa
        and empresa.tiene_modulo_activo("clinica_medica")
    ):
        return None
    config = ConfiguracionCRM.objects.filter(empresa=empresa, whatsapp_activo=True).first()
    if config and (config.whatsapp_phone_number_id or "").strip() and (config.whatsapp_token or "").strip():
        return config
    return None


def configuracion_recordatorio_empresa(empresa):
    if not (recordatorios_tratamiento_activos() and configuracion_plantilla_recordatorio()):
        return None
    return _configuracion_whatsapp_empresa(empresa)


def configuracion_planificacion_cirugia_empresa(empresa):
    if not (_planificacion_cirugia_activa() and _configuracion_plantilla("PLANIFICACION_CIRUGIA")):
        return None
    return _configuracion_whatsapp_empresa(empresa)


def cirugia_programada_paciente(paciente, ahora=None):
    ahora = ahora or timezone.now()
    if CitaClinica.objects.filter(
        empresa_id=paciente.empresa_id, paciente=paciente, estado__in=("solicitada", "confirmada", "en_atencion"),
        fecha_hora__gte=ahora, servicio__empresa_id=paciente.empresa_id, servicio__categoria="cirugia",
        es_recordatorio_tratamiento=False,
    ).exists():
        return True
    titular = Q(paciente=paciente)
    if paciente.cliente_id:
        titular |= Q(paciente__isnull=True, cliente_id=paciente.cliente_id, cliente__empresa_id=paciente.empresa_id)
    return CitaCliente.objects.filter(
        titular, empresa_id=paciente.empresa_id, estado__in=("pendiente", "confirmada"), fecha_hora__gte=ahora,
    ).filter(
        Q(servicio_clinico__empresa_id=paciente.empresa_id, servicio_clinico__categoria="cirugia")
        | (Q(servicio_clinico__isnull=True) & Q(cirugia_detalle__isnull=False) & ~Q(cirugia_detalle="")),
    ).exists()


def _solicito_baja_whatsapp(empresa_id, numero, desde):
    try:
        mensajes = apps.get_model("crm", "MensajeWhatsAppWebhook")
    except LookupError:
        return False
    return mensajes.objects.filter(
        empresa_id=empresa_id, direccion="entrante",
        telefono_cliente__in=(numero, "+" + numero),
    ).alias(texto_limpio=Trim("texto")).filter(
        Q(fecha_meta__gte=desde) | Q(fecha_meta__isnull=True, fecha_creacion__gte=desde),
        Q(texto_limpio__iexact="BAJA") | Q(texto_limpio__iexact="STOP") | Q(texto_limpio__iexact="DARME DE BAJA"),
    ).exists()


def contacto_recordatorio_paciente(paciente):
    if not paciente.activo:
        return ""
    numero = next((
        destino for bruto in (paciente.whatsapp, paciente.telefono)
        if (destino := _normalizar_contacto(bruto, paciente.prefijo_telefono))
    ), "")
    if not numero or normalizar_telefono_hn(numero) != numero:
        return ""
    contactos = Paciente.objects.filter(empresa_id=paciente.empresa_id, activo=True).exclude(pk=paciente.pk)
    for whatsapp, telefono, prefijo in contactos.values_list("whatsapp", "telefono", "prefijo_telefono").iterator():
        if any(_normalizar_contacto(valor, prefijo) == numero for valor in (whatsapp, telefono) if valor):
            return ""
    return numero


def huella_contacto_recordatorio(numero):
    return salted_hmac(SAL_CONTACTO, numero, algorithm="sha256").hexdigest()


def token_recordatorio(recordatorio):
    return signing.Signer(salt=SAL_FIRMA).sign_object(
        {"empresa": recordatorio.empresa_id, "enlace": recordatorio.enlace_id.hex},
    )


def recordatorio_desde_token(token, *, bloquear=False):
    if not recordatorios_tratamiento_activos() or not isinstance(token, str) or len(token) > 250:
        return None
    try:
        datos = signing.Signer(salt=SAL_FIRMA).unsign_object(token)
        empresa_id, enlace_id = int(datos["empresa"]), UUID(datos["enlace"])
    except (KeyError, TypeError, ValueError, AttributeError, signing.BadSignature):
        return None
    consulta = RecordatorioTratamientoWhatsApp.objects
    if bloquear:
        consulta = consulta.select_for_update(of=("self",))
    recordatorio = consulta.filter(
        empresa_id=empresa_id, empresa__slug=HOSPITAL_MIA, empresa__activa=True, enlace_id=enlace_id,
        tipo=TIPO.TRATAMIENTO,
        paciente__empresa_id=empresa_id, paciente__activo=True, paciente__no_agendar=False,
        whatsapp_autorizado_en__lte=timezone.now(), estado__in=(ESTADO.ENVIADO, ESTADO.INCIERTO),
        vencimiento_enlace__gt=timezone.now(),
    ).first()
    if recordatorio is None or not recordatorio.empresa.licencia_operativa:
        return None
    telefono = contacto_recordatorio_paciente(recordatorio.paciente)
    if telefono and constant_time_compare(recordatorio.destino_huella, huella_contacto_recordatorio(telefono)):
        return recordatorio
    return None


def _origen_publico():
    origen = str(settings.PUBLIC_BASE_URL).rstrip("/")
    partes = urlsplit(origen)
    if partes.scheme == "https" and partes.hostname and not (
        partes.username or partes.password or partes.path or partes.query or partes.fragment
    ):
        return origen
    return ""


def _enviar_plantilla(config, numero, plantilla, recordatorio, enlace):
    nombre, idioma = plantilla
    paciente = recordatorio.paciente
    nombre_paciente = (paciente.primer_nombre or paciente.nombre or "").split()
    parametros = [nombre_paciente[0] if nombre_paciente else "paciente"]
    if recordatorio.tipo == TIPO.TRATAMIENTO:
        parametros.extend((
            " ".join(recordatorio.tratamiento.split()),
            recordatorio.fecha_recomendada.strftime("%d/%m/%Y"),
            enlace,
        ))
    return _post_whatsapp(config, {
        "messaging_product": "whatsapp",
        "recipient_type": "individual",
        "to": numero,
        "type": "template",
        "template": {
            "name": nombre,
            "language": {"code": idioma},
            "components": [{
                "type": "body", "parameters": [{"type": "text", "text": valor} for valor in parametros],
            }],
        },
    })


def _actualizar_intento(recordatorio, estado, **campos):
    return RecordatorioTratamientoWhatsApp.objects.filter(
        pk=recordatorio.pk, estado=ESTADO.EN_PROCESO, ultimo_intento_en=recordatorio.ultimo_intento_en,
    ).update(estado=estado, fecha_actualizacion=timezone.now(), **campos)


def _reclamar_recordatorio(empresa, tipo, recordatorio_id, ahora, origen):
    with transaction.atomic():
        recordatorio = RecordatorioTratamientoWhatsApp.objects.select_for_update().filter(
            pk=recordatorio_id, empresa=empresa, tipo=tipo, estado=ESTADO.PENDIENTE, programada_para__lte=ahora,
        ).first()
        if recordatorio is None:
            return None, None, None
        paciente = recordatorio.paciente
        numero = contacto_recordatorio_paciente(paciente) if paciente.empresa_id == empresa.pk and not paciente.no_agendar else ""
        motivo_omision = ""
        if (
            recordatorio.whatsapp_autorizado_en > ahora or not numero
            or not constant_time_compare(recordatorio.destino_huella, huella_contacto_recordatorio(numero))
        ):
            motivo_omision = "El contacto autorizado cambió, está compartido o el paciente no puede agendar."
        elif tipo == TIPO.PLANIFICACION_CIRUGIA:
            if _solicito_baja_whatsapp(empresa.pk, numero, recordatorio.whatsapp_autorizado_en):
                motivo_omision = "El paciente solicitó la baja de WhatsApp."
            elif cirugia_programada_paciente(paciente, ahora):
                motivo_omision = "El paciente ya tiene una cirugía programada."
        if motivo_omision:
            recordatorio.estado = ESTADO.OMITIDO
            recordatorio.ultimo_error = motivo_omision
            recordatorio.save(update_fields=["estado", "ultimo_error", "fecha_actualizacion"])
            return None, None, ESTADO.OMITIDO
        enlace = ""
        if tipo == TIPO.TRATAMIENTO:
            enlace = origen + reverse(URL_RECORDATORIO, args=[token_recordatorio(recordatorio)])
            recordatorio.vencimiento_enlace = ahora + VIGENCIA_ENLACE
        recordatorio.estado = ESTADO.EN_PROCESO
        recordatorio.intentos += 1
        recordatorio.ultimo_intento_en = ahora
        recordatorio.save(update_fields=[
            "estado", "intentos", "ultimo_intento_en", "vencimiento_enlace", "fecha_actualizacion",
        ])
        return recordatorio, (numero, enlace), None


def _procesar_recordatorio(empresa, tipo, recordatorio_id, ahora, origen, config, plantilla):
    recordatorio, destino, estado = _reclamar_recordatorio(empresa, tipo, recordatorio_id, ahora, origen)
    if recordatorio is None:
        return estado
    try:
        respuesta = _enviar_plantilla(config, destino[0], plantilla, recordatorio, destino[1])
    except WhatsAppAPIError as error:
        causa = error.__cause__
        if isinstance(causa, HTTPError) and 400 <= causa.code < 500 and causa.code != 408:
            if causa.code == 429 and recordatorio.intentos < INTENTOS_MAXIMOS:
                _actualizar_intento(
                    recordatorio, ESTADO.PENDIENTE,
                    ultimo_error="WhatsApp aplicó un límite temporal de envíos.", vencimiento_enlace=None,
                )
                return ESTADO.PENDIENTE
            estado = ESTADO.ERROR
            _actualizar_intento(
                recordatorio, estado, ultimo_error=f"WhatsApp rechazó el envío (HTTP {causa.code}).",
                vencimiento_enlace=None,
            )
        else:
            estado = ESTADO.INCIERTO
            _actualizar_intento(recordatorio, estado, ultimo_error="WhatsApp no confirmó el envío.")
        return estado
    except Exception:
        logger.error("Error inesperado en el envío de un recordatorio de tratamiento.")
        _actualizar_intento(recordatorio, ESTADO.INCIERTO, ultimo_error="WhatsApp no confirmó el envío.")
        return ESTADO.INCIERTO
    mensajes = respuesta.get("messages", []) if isinstance(respuesta, dict) else []
    mensaje = mensajes[0] if isinstance(mensajes, list) and mensajes and isinstance(mensajes[0], dict) else {}
    message_id = mensaje.get("id")
    if not isinstance(message_id, str) or not re.fullmatch(r"wamid\.[A-Za-z0-9=/+_-]{1,249}", message_id):
        _actualizar_intento(recordatorio, ESTADO.INCIERTO, ultimo_error="WhatsApp no devolvió un identificador de envío.")
        return ESTADO.INCIERTO
    recibo = {"id": message_id}
    if mensaje.get("message_status") in {"accepted", "held_for_quality_assessment"}:
        recibo["message_status"] = mensaje["message_status"]
    _actualizar_intento(recordatorio, ESTADO.ENVIADO, enviada_en=ahora, respuesta={"messages": [recibo]})
    return ESTADO.ENVIADO


def _procesar_cola(empresa, tipo, ahora, limite, origen, config, plantilla, resumen):
    registros = RecordatorioTratamientoWhatsApp.objects.filter(empresa=empresa, tipo=tipo)
    resumen["incierto"] += registros.filter(
        estado=ESTADO.EN_PROCESO, ultimo_intento_en__lt=ahora - LIMITE_ENVIO_EN_PROCESO,
    ).update(
        estado=ESTADO.INCIERTO, fecha_actualizacion=ahora, ultimo_error="El envío quedó sin confirmación.",
    )
    pendientes = registros.filter(
        estado=ESTADO.PENDIENTE, programada_para__lte=ahora,
    ).exclude(
        ultimo_intento_en__gt=ahora - ESPERA_CUOTA,
    )
    ids = list(pendientes.order_by("programada_para", "pk").values_list("pk", flat=True)[:limite])
    for recordatorio_id in ids:
        estado = _procesar_recordatorio(empresa, tipo, recordatorio_id, ahora, origen, config, plantilla)
        if estado == ESTADO.PENDIENTE:
            break
        if estado is not None:
            resumen[estado] += 1
        if estado == ESTADO.ERROR:
            break


def procesar_recordatorios_tratamiento(ahora=None, *, limite=30):
    resumen = dict.fromkeys(("enviado", "error", "incierto", "omitido"), 0)
    if not (recordatorios_tratamiento_activos() or _planificacion_cirugia_activa()):
        return resumen
    from core.models import Empresa
    from .reserva_recordatorio import disponibilidad_reserva_configurada

    empresa = Empresa.objects.filter(slug=HOSPITAL_MIA, activa=True).first()
    if not empresa:
        return resumen
    ahora = ahora or timezone.now()
    config = configuracion_recordatorio_empresa(empresa)
    origen = _origen_publico() if config else ""
    if config and origen and disponibilidad_reserva_configurada(empresa):
        _procesar_cola(empresa, TIPO.TRATAMIENTO, ahora, limite, origen, config, configuracion_plantilla_recordatorio(), resumen)

    config_cirugia = configuracion_planificacion_cirugia_empresa(empresa)
    if config_cirugia:
        plantilla = _configuracion_plantilla("PLANIFICACION_CIRUGIA")
        _procesar_cola(empresa, TIPO.PLANIFICACION_CIRUGIA, ahora, limite, "", config_cirugia, plantilla, resumen)
    return resumen
