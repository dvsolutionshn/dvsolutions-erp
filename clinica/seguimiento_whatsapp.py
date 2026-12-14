"""Consulta las salidas de WhatsApp registradas en el ERP."""

import json
from ast import literal_eval
from collections import Counter
from datetime import date, datetime, time, timedelta
from urllib.parse import urlencode

from django.apps import apps
from django.core.paginator import Paginator
from django.db.models import Q
from django.db.models.functions import Coalesce
from django.utils import timezone
from django.utils.dateparse import parse_date

from crm.models import EnvioCampania, NotificacionCitaWhatsApp, NotificacionCumpleanosWhatsApp

from .panel_envios_expedientes import _estados_whatsapp, _leer_lotes, _texto_busqueda
from .models import RecordatorioTratamientoWhatsApp


CATEGORIAS_WHATSAPP = (
    ("expedientes", "Expedientes"),
    ("recordatorios", "Recordatorios"),
    ("planificacion_cirugia", "Planificación de cirugía"),
    ("citas", "Avisos de citas"),
    ("promociones", "Promociones"),
    ("cumpleanos", "Cumpleaños"),
    ("otros", "Otros envíos"),
)
RECORDATORIOS = ("semana", "tres_dias", "dia")
FECHA_MINIMA = date(2000, 1, 1)
ESTADOS = {
    "enviado": "Enviado",
    "entregado": "Entregado",
    "fallido": "No entregado",
    "sin_confirmacion": "Sin confirmación de envío",
    "pendiente": "Pendiente",
    "omitido": "Omitido",
}
FILTROS = (
    ("enviado", "Enviados sin confirmar entrega"),
    ("entregado", "Entregados"),
    ("leido", "Leídos"),
    ("fallido", "No entregados"),
    ("sin_confirmacion", "Sin confirmación de envío"),
    ("pendiente", "Pendientes"),
    ("omitido", "Omitidos"),
)


def _leer_fecha(valor):
    try:
        return parse_date(valor or "")
    except ValueError:
        return None


def _intervalo(consulta):
    hoy = timezone.localdate()
    maxima = hoy + timedelta(days=365)
    hasta = min(max(_leer_fecha(consulta.get("hasta")) or hoy, FECHA_MINIMA), maxima)
    desde = _leer_fecha(consulta.get("desde")) or (hasta - timedelta(days=29))
    desde, hasta = sorted((min(max(desde, FECHA_MINIMA), maxima), hasta))
    desde = max(desde, hasta - timedelta(days=89))
    inicio = timezone.make_aware(datetime.combine(desde, time.min))
    limite = timezone.make_aware(datetime.combine(hasta + timedelta(days=1), time.min))
    return desde, hasta, inicio, limite


def _respuesta_datos(valor):
    if isinstance(valor, dict):
        return valor
    if not isinstance(valor, str) or not valor or len(valor) > 32768:
        return {}
    if valor.startswith("Prueba plantilla "):
        _, _, valor = valor.partition(": ")
    for leer in (json.loads, literal_eval):
        try:
            datos = leer(valor)
        except (SyntaxError, ValueError, RecursionError):
            continue
        return datos if isinstance(datos, dict) else {}
    return {}


def _respuesta_mensaje(respuesta):
    mensajes = respuesta.get("messages")
    if isinstance(mensajes, list) and mensajes and isinstance(mensajes[0], dict):
        return mensajes[0]
    return {}


def _id_mensaje(respuesta):
    identificador = _respuesta_mensaje(respuesta).get("id")
    if isinstance(identificador, str) and identificador.startswith("wamid.") and len(identificador) <= 255:
        return identificador
    return None


def _avisos_cita(empresa):
    return NotificacionCitaWhatsApp.objects.filter(cita__empresa=empresa).filter(
        Q(cita__paciente__isnull=True) | Q(cita__paciente__empresa=empresa),
        Q(cita__cliente__isnull=True) | Q(cita__cliente__empresa=empresa),
    )


def _promociones(empresa):
    return EnvioCampania.objects.filter(campania__empresa=empresa, cliente__empresa=empresa, canal="whatsapp")


def _cumpleanos(empresa):
    return NotificacionCumpleanosWhatsApp.objects.filter(empresa=empresa, cliente__empresa=empresa)


def _recordatorios_tratamiento(empresa):
    return RecordatorioTratamientoWhatsApp.objects.filter(empresa=empresa, paciente__empresa=empresa)


def _filas_registradas(empresa, categoria, inicio, limite):
    entre = {"fecha__gte": inicio, "fecha__lt": limite}
    if categoria in {"recordatorios", "citas"}:
        avisos = _avisos_cita(empresa)
        if categoria == "recordatorios":
            avisos = avisos.filter(tipo__in=RECORDATORIOS)
        else:
            avisos = avisos.exclude(tipo__in=RECORDATORIOS)
        avisos = avisos.annotate(fecha=Coalesce("enviada_en", "programada_para")).filter(**entre).order_by("pk")
        tipos = dict(NotificacionCitaWhatsApp.TIPO_CHOICES)
        for paciente, cliente, tipo, estado, respuesta, fecha, enviada in avisos.values_list(
            "cita__paciente__nombre", "cita__cliente__nombre", "tipo", "estado", "respuesta", "fecha", "enviada_en",
        ).iterator():
            yield paciente or cliente or "Destinatario no vinculado", tipos.get(tipo, "Aviso de cita"), estado, respuesta, fecha, enviada
    if categoria in {"recordatorios", "planificacion_cirugia"}:
        planificacion = categoria == "planificacion_cirugia"
        tipo = (RecordatorioTratamientoWhatsApp.Tipo.PLANIFICACION_CIRUGIA if planificacion
                else RecordatorioTratamientoWhatsApp.Tipo.TRATAMIENTO)
        tratamiento = _recordatorios_tratamiento(empresa).filter(tipo=tipo).annotate(
            fecha=Coalesce("enviada_en", "programada_para"),
        ).filter(**entre).order_by("pk")
        for paciente, estado, respuesta, fecha, enviada in tratamiento.values_list(
            "paciente__nombre", "estado", "respuesta", "fecha", "enviada_en",
        ).iterator():
            etiqueta = "Planificación de cirugía" if planificacion else "Seguimiento para agendar"
            yield paciente, etiqueta, estado, respuesta, fecha, enviada
    elif categoria == "promociones":
        promociones = _promociones(empresa).annotate(
            fecha=Coalesce("fecha_envio", "campania__fecha_programada", "campania__fecha_creacion"),
        ).filter(**entre).order_by("pk")
        for cliente, campania, estado, respuesta, fecha, enviada in promociones.values_list(
            "cliente__nombre", "campania__nombre", "estado", "respuesta", "fecha", "fecha_envio",
        ).iterator():
            es_prueba = isinstance(respuesta, str) and respuesta.startswith("Prueba plantilla ")
            tipo = f"Prueba · {campania}" if es_prueba else campania
            yield cliente, tipo, estado, respuesta, fecha, enviada
    elif categoria == "cumpleanos":
        avisos = _cumpleanos(empresa).annotate(fecha=Coalesce("enviada_en", "programada_para")).filter(**entre).order_by("pk")
        for cliente, estado, respuesta, fecha, enviada in avisos.values_list(
            "cliente__nombre", "estado", "respuesta", "fecha", "enviada_en",
        ).iterator():
            yield cliente, "Saludo de cumpleaños", estado, respuesta, fecha, enviada


def _ids_clasificados(empresa, ids):
    clasificados = {
        fila["id_whatsapp"] for lote in _leer_lotes(empresa) for fila in lote["registros"]
        if isinstance(fila, dict) and isinstance(fila.get("id_whatsapp"), str)
    }
    for notificaciones in (_avisos_cita(empresa), _cumpleanos(empresa), _recordatorios_tratamiento(empresa)):
        clasificados.update(notificaciones.filter(respuesta__messages__0__id__in=ids).values_list(
            "respuesta__messages__0__id", flat=True,
        ))
    # Las campañas históricas almacenan la respuesta de Meta como texto.
    promociones = _promociones(empresa).filter(respuesta__contains="wamid.").values_list("respuesta", flat=True)
    clasificados.update(
        identificador for respuesta in promociones.iterator()
        if (identificador := _id_mensaje(_respuesta_datos(respuesta))) in ids
    )
    return clasificados


def _otros_envios(empresa, inicio, limite):
    try:
        webhooks = apps.get_model("crm", "MensajeWhatsAppWebhook")
    except LookupError:
        return []
    eventos = list(webhooks.objects.filter(
        empresa=empresa, direccion="saliente", estado__in=("sent", "delivered", "read", "failed"),
    ).annotate(
        fecha=Coalesce("fecha_meta", "fecha_creacion"),
    ).filter(fecha__gte=inicio, fecha__lt=limite).values_list("message_id", "estado", "fecha"))
    if not eventos:
        return []
    conocidos = _ids_clasificados(empresa, {identificador for identificador, _, _ in eventos})
    filas = []
    for identificador, proveedor, fecha in eventos:
        if identificador not in conocidos:
            estado = _estado_envio("", {}, proveedor, identificador)
            filas.append(_fila("Destinatario no vinculado", "Mensaje sin categoría", fecha, None, estado, proveedor))
    return filas


def _estado_envio(local, respuesta, proveedor, identificador):
    if proveedor in {"read", "delivered"}:
        return "entregado"
    if proveedor == "failed" or local == "error":
        return "fallido"
    if proveedor == "sent":
        return "enviado"
    if local in {"pendiente", "preparado"}:
        return "pendiente"
    if local in {"omitido", "cancelado"}:
        return "omitido"
    if local == "enviado" and identificador and _respuesta_mensaje(respuesta).get("message_status") != "held_for_quality_assessment":
        return "enviado"
    return "sin_confirmacion"


def _fila(nombre, tipo, fecha, enviada, estado, proveedor):
    return {
        "nombre": nombre, "tipo": tipo, "fecha": fecha, "fecha_envio": enviada,
        "envio_estado": estado, "envio_etiqueta": "Leído" if proveedor == "read" else ESTADOS[estado],
        "leido": proveedor == "read",
    }


def _filas(empresa, categoria, inicio, limite):
    if categoria == "otros":
        return _otros_envios(empresa, inicio, limite)
    registrados = [
        (nombre, tipo, local, _respuesta_datos(respuesta), fecha, enviada)
        for nombre, tipo, local, respuesta, fecha, enviada in _filas_registradas(empresa, categoria, inicio, limite)
    ]
    estados = _estados_whatsapp(empresa, {
        identificador for _, _, _, respuesta, _, _ in registrados if (identificador := _id_mensaje(respuesta))
    })
    filas = []
    for nombre, tipo, local, respuesta, fecha, enviada in registrados:
        identificador = _id_mensaje(respuesta)
        proveedor = estados.get(identificador)
        webhook = respuesta.get("webhook")
        if identificador and not proveedor and isinstance(webhook, dict):
            proveedor = webhook.get("status")
        estado = _estado_envio(local, respuesta, proveedor, identificador)
        filas.append(_fila(nombre, tipo, fecha, enviada, estado, proveedor))
    return filas


def contexto_categoria(empresa, consulta):
    categoria = consulta.get("categoria") or ""
    if categoria not in dict(CATEGORIAS_WHATSAPP) or categoria == "expedientes":
        categoria = "recordatorios"
    desde, hasta, inicio, limite = _intervalo(consulta)
    filas = _filas(empresa, categoria, inicio, limite)
    estados = Counter(fila["envio_estado"] for fila in filas)
    resumen = {
        "total": len(filas), "enviados": estados["enviado"] + estados["entregado"], "entregados": estados["entregado"],
        "leidos": sum(fila["leido"] for fila in filas), "fallidos": estados["fallido"],
        "sin_confirmacion": estados["sin_confirmacion"], "pendientes": estados["pendiente"], "omitidos": estados["omitido"],
    }
    busqueda = (consulta.get("q") or "").strip()[:100]
    filtro = consulta.get("estado", "")
    if filtro not in dict(FILTROS):
        filtro = ""
    if busqueda:
        texto = _texto_busqueda(busqueda)
        filas = [fila for fila in filas if texto in _texto_busqueda(fila["nombre"])]
    if filtro == "leido":
        filas = [fila for fila in filas if fila["leido"]]
    elif filtro:
        filas = [fila for fila in filas if fila["envio_estado"] == filtro]
    filas.sort(key=lambda fila: fila["fecha"], reverse=True)
    pagina = Paginator(filas, 25).get_page(consulta.get("pagina") or consulta.get("page"))
    modo_app = consulta.get("app") == "1"
    parametros = urlencode({
        clave: valor for clave, valor in {
            "categoria": categoria, "desde": desde.isoformat(), "hasta": hasta.isoformat(), "q": busqueda,
            "estado": filtro, "app": "1" if modo_app else "",
        }.items() if valor
    })
    return {
        "empresa": empresa, "categoria": categoria, "categoria_nombre": dict(CATEGORIAS_WHATSAPP)[categoria],
        "resumen": resumen, "filas": pagina.object_list, "pagina": pagina, "parametros": parametros,
        "busqueda": busqueda, "filtro": filtro, "filtros": FILTROS, "desde": desde, "hasta": hasta, "modo_app": modo_app,
    }
