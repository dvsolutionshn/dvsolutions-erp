"""Seguimiento de lotes de enlaces de Hospital Mía con registros de WhatsApp y del expediente."""

import json
import logging
import re
import unicodedata
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlencode

from django.apps import apps
from django.conf import settings
from django.core.paginator import Paginator
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from .models import Paciente, PreconsultaClinica
from .preconsulta_control import estado_control_preconsulta, puede_controlar_preconsultas, puede_ver_respuestas_preconsulta


logger = logging.getLogger(__name__)
DIRECTORIO_LOTES = "/var/lib/dvsolutions/envios-expedientes"
ESTADOS_ENVIO = {
    "entregado": "Entregado",
    "enviado": "Enviado",
    "fallido": "No entregado",
    "sin_confirmacion": "Sin confirmación de envío",
    "omitido": "Omitido",
}
FILTROS = (
    ("entregado", "Entregados"),
    ("enviado", "Enviados sin confirmar entrega"),
    ("fallido", "No entregados"),
    ("sin_confirmacion", "Sin confirmación de envío"),
    ("sin_abrir", "Sin apertura registrada"),
    ("abierto", "Enlace abierto"),
    ("en_progreso", "Formulario iniciado"),
    ("completado", "Expediente completado"),
)


def puede_ver_panel_envios_expedientes(usuario, empresa):
    return (
        empresa.slug == "hospital_mia"
        and usuario.tiene_permiso_erp("puede_configuracion_clinica", empresa)
        and puede_controlar_preconsultas(usuario, empresa)
        and puede_ver_respuestas_preconsulta(usuario, empresa)
    )


def _leer_lotes(empresa):
    directorio = Path(getattr(settings, "HOSPITAL_MIA_ENVIOS_EXPEDIENTES_DIR", DIRECTORIO_LOTES))
    lotes = []
    for archivo in directorio.glob("*.json"):
        if archivo.is_symlink() or not archivo.is_file() or not re.fullmatch(r"[a-z0-9-]{1,64}", archivo.stem):
            continue
        try:
            with archivo.open(encoding="utf-8") as contenido:
                lote = json.load(contenido)
            if (
                lote.get("version") != 1 or lote.get("empresa_id") != empresa.pk
                or lote.get("codigo") != archivo.stem or not isinstance(lote.get("registros"), list)
                or not isinstance(lote.get("nombre"), str) or not parse_datetime(lote.get("fecha", ""))
            ):
                continue
            lotes.append(lote)
        except (AttributeError, OSError, TypeError, ValueError):
            logger.warning("No se pudo leer un lote del panel de expedientes.")
    return lotes


def _estados_whatsapp(empresa, ids):
    if not ids:
        return {}
    try:
        mensaje_whatsapp = apps.get_model("crm", "MensajeWhatsAppWebhook")
    except LookupError:
        return {}
    return dict(mensaje_whatsapp.objects.filter(
        empresa=empresa, direccion="saliente", message_id__in=ids,
    ).values_list("message_id", "estado"))


def _estado_envio(registro, estados):
    mensaje_id = registro.get("id_whatsapp")
    codigo = estados.get(mensaje_id) if isinstance(mensaje_id, str) else None
    if codigo in {"read", "delivered"}:
        return "entregado"
    if codigo == "failed" or registro["estado"] == "rechazado":
        return "fallido"
    if codigo == "sent" or (registro["estado"] == "aceptado" and mensaje_id):
        return "enviado"
    if registro["estado"] == "omitido":
        return "omitido"
    return "sin_confirmacion"


def _seguimiento_formulario(enlace, ahora):
    if enlace is None:
        return "sin_enlace", "Sin enlace", False, False
    actividad = SimpleNamespace(
        fecha_primera_apertura=enlace.fecha_primera_apertura, cantidad_aperturas=enlace.cantidad_aperturas,
        paso_maximo=enlace.paso_maximo, intentos_envio=enlace.intentos_envio, ultimo_resultado=enlace.ultimo_resultado,
    )
    estado, etiqueta, _ = estado_control_preconsulta(enlace, ahora=ahora, actividad=actividad)
    completado = estado == "completado"
    iniciado = bool(completado or actividad.paso_maximo or actividad.intentos_envio)
    abierto = bool(iniciado or actividad.fecha_primera_apertura or actividad.cantidad_aperturas)
    if estado == "pendiente":
        estado, etiqueta = "sin_abrir", "Sin abrir"
    return estado, etiqueta, abierto, iniciado


def _filas_lote(empresa, registros):
    por_paciente = {}
    for fila in registros:
        if (
            isinstance(fila, dict) and type(fila.get("paciente_id")) is int
            and fila.get("estado") in ("aceptado", "retenido", "rechazado", "incierto", "omitido", "en_curso")
            and (fila.get("enlace_id") is None or type(fila["enlace_id"]) is int)
        ):
            por_paciente.setdefault(fila["paciente_id"], fila)
    if not por_paciente:
        return []
    pacientes = dict(Paciente.objects.filter(empresa=empresa, pk__in=por_paciente).values_list("pk", "nombre"))
    enlaces = PreconsultaClinica.objects.filter(
        empresa=empresa, paciente_id__in=pacientes, cita__isnull=True, tipo="general",
        pk__in=[fila["enlace_id"] for fila in por_paciente.values() if fila.get("enlace_id")],
    ).only(
        "id", "paciente_id", "estado", "fecha_expiracion", "fecha_completada", "fecha_primera_apertura",
        "fecha_ultima_actividad", "fecha_ultimo_intento", "cantidad_aperturas", "paso_maximo", "intentos_envio", "ultimo_resultado",
    ).in_bulk()
    estados = _estados_whatsapp(empresa, {
        fila["id_whatsapp"] for fila in por_paciente.values() if isinstance(fila.get("id_whatsapp"), str)
    })
    ahora = timezone.now()
    filas = []
    for paciente_id, fila in por_paciente.items():
        if paciente_id not in pacientes:
            continue
        enlace = enlaces.get(fila.get("enlace_id"))
        if fila.get("enlace_id") and (enlace is None or enlace.paciente_id != paciente_id):
            continue
        envio = _estado_envio(fila, estados)
        formulario, etiqueta, abierto, iniciado = _seguimiento_formulario(enlace, ahora)
        actividad = [
            enlace.fecha_primera_apertura, enlace.fecha_ultima_actividad,
            enlace.fecha_ultimo_intento, enlace.fecha_completada,
        ] if enlace else []
        filas.append({
            "nombre": pacientes[paciente_id], "envio_estado": envio, "envio_etiqueta": ESTADOS_ENVIO[envio],
            "formulario_estado": formulario, "formulario_etiqueta": etiqueta, "abierto": abierto,
            "iniciado": iniciado, "primera_apertura": enlace.fecha_primera_apertura if enlace else None,
            "completado_en": enlace.fecha_completada if enlace else None,
            "ultima_actividad": max(filter(None, actividad), default=None),
        })
    return filas


def _texto_busqueda(valor):
    return "".join(
        caracter for caracter in unicodedata.normalize("NFKD", valor.casefold()) if not unicodedata.combining(caracter)
    )


def contexto_panel_envios(empresa, consulta):
    lotes = sorted(
        ({**lote, "fecha": timezone.make_aware(fecha) if timezone.is_naive(fecha) else fecha}
         for lote in _leer_lotes(empresa) if (fecha := parse_datetime(lote["fecha"]))),
        key=lambda lote: lote["fecha"], reverse=True,
    )
    codigo = consulta.get("lote")
    lote = next((lote for lote in lotes if lote["codigo"] == codigo), lotes[0] if lotes else None)
    filas = _filas_lote(empresa, lote["registros"]) if lote else []
    pedidos = Counter(fila["envio_estado"] for fila in filas)
    resumen = {
        "total": len(filas), "enviados": pedidos["enviado"] + pedidos["entregado"], "entregados": pedidos["entregado"],
        "fallidos": pedidos["fallido"], "sin_confirmacion": pedidos["sin_confirmacion"], "omitidos": pedidos["omitido"],
        "abiertos": sum(fila["abierto"] for fila in filas), "iniciados": sum(fila["iniciado"] for fila in filas),
        "completados": sum(fila["formulario_estado"] == "completado" for fila in filas),
    }
    busqueda = (consulta.get("q") or "").strip()[:100]
    filtro = consulta.get("estado", "")
    if filtro not in dict(FILTROS):
        filtro = ""
    texto = _texto_busqueda(busqueda)
    if texto:
        filas = [fila for fila in filas if texto in _texto_busqueda(fila["nombre"])]
    if filtro == "abierto":
        filas = [fila for fila in filas if fila["abierto"]]
    elif filtro == "en_progreso":
        filas = [fila for fila in filas if fila["iniciado"] and fila["formulario_estado"] != "completado"]
    elif filtro == "sin_abrir":
        filas = [fila for fila in filas if not fila["abierto"] and fila["formulario_estado"] != "sin_enlace"]
    elif filtro:
        filas = [fila for fila in filas if filtro in (fila["envio_estado"], fila["formulario_estado"])]
    filas.sort(key=lambda fila: _texto_busqueda(fila["nombre"]))
    pagina = Paginator(filas, 25).get_page(consulta.get("pagina") or consulta.get("page"))
    modo_app = consulta.get("app") == "1"
    parametros = urlencode({
        clave: valor for clave, valor in {
            "lote": lote["codigo"] if lote else "", "q": busqueda, "estado": filtro,
            "app": "1" if modo_app else "",
        }.items()
        if valor
    })
    metadatos = [{clave: item[clave] for clave in ("codigo", "nombre", "fecha")} for item in lotes]
    return {
        "empresa": empresa, "lotes": metadatos, "lote": next((item for item in metadatos if lote and item["codigo"] == lote["codigo"]), None),
        "resumen": resumen, "filas": pagina.object_list, "pagina": pagina, "parametros": parametros,
        "busqueda": busqueda, "filtro": filtro, "filtros": FILTROS, "modo_app": modo_app,
    }
