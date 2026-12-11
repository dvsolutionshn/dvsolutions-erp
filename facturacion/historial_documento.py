"""Lectura resumida del historial web de una factura, sin alterar su auditoría."""
import re
import uuid

from django.db.models import BigIntegerField, Case, CharField, F, Max, Q, Subquery, Value, When
from django.db.models.functions import Cast

from core.models import RegistroAuditoria
from .models import LineaFactura


_SOLICITUD_VACIA = uuid.UUID(int=0)
_MOTIVO_DE_RUTA = re.compile(
    r"^(?:crear|modificar|eliminar|relacion|creaci[oó]n|modificaci[oó]n) desde /",
    re.IGNORECASE,
)
_CAMPOS = (
    "id", "empresa_id", "usuario_id", "accion", "modelo", "objeto_id", "fecha",
    "motivo", "ruta", "identificador_solicitud",
    "usuario__username", "usuario__first_name", "usuario__last_name",
)


def _motivo(evento):
    motivo = (evento.motivo or "").strip()
    if not motivo or _MOTIVO_DE_RUTA.match(motivo) or motivo.casefold() in {
        "proceso automatico del sistema", "proceso automático del sistema",
    }:
        return ""
    return motivo


def _usuario(evento):
    usuario = evento.usuario
    return (usuario.get_full_name().strip() or usuario.username) if usuario else "Sistema"


def _clave(evento):
    solicitud = evento.identificador_solicitud
    if not solicitud or solicitud == _SOLICITUD_VACIA:
        return ("evento", evento.pk)
    return (str(solicitud), evento.usuario_id)


def _fila(eventos, *, creacion=False):
    ordenados = sorted(eventos, key=lambda evento: (evento.fecha, evento.pk))
    principal = ordenados[0] if creacion else ordenados[-1]
    motivo = next((_motivo(evento) for evento in reversed(ordenados) if _motivo(evento)), "")
    return {
        "accion": "crear" if creacion else "modificar",
        "etiqueta": "Creación" if creacion else "Modificación",
        "usuario": _usuario(principal),
        "fecha": principal.fecha,
        "motivo": motivo or "Sin motivo registrado",
    }


def preparar_historial_documento(factura, *, limite=6):
    """Devuelve la creación y las últimas ``limite`` modificaciones del documento.

    Los eventos de una misma solicitud y autor se muestran como una operación.
    Crear una línea, recalcular importes o guardar varias veces no genera filas
    adicionales cuando forma parte de la creación de la factura. No se fusionan
    solicitudes distintas por coincidir su hora o motivo. La auditoría completa
    conserva todos los eventos y cambios originales.
    """
    if not factura.pk or not factura.empresa_id:
        return []
    limite = max(0, min(int(limite), 50))
    auditoria = RegistroAuditoria.objects.filter(
        empresa_id=factura.empresa_id, app_label="facturacion",
    )
    documento = Q(modelo="factura", objeto_id=str(factura.pk))
    creacion = (
        auditoria.filter(documento, accion=RegistroAuditoria.ACCION_CREAR)
        .select_related("usuario").only(*_CAMPOS).order_by("fecha", "pk").first()
    )
    if creacion:
        filas = [_fila([creacion], creacion=True)]
    else:
        # El vendedor no prueba quién creó la factura; no inventar esa autoría.
        filas = [{
            "accion": "crear", "etiqueta": "Creación", "usuario": "Sin registro",
            "fecha": factura.fecha_creacion, "motivo": "Sin motivo registrado",
        }]
    if not limite:
        return filas

    lineas_actuales = (
        LineaFactura.objects.filter(factura_id=factura.pk, factura__empresa_id=factura.empresa_id)
        .annotate(id_auditoria=Cast("pk", output_field=CharField())).values("id_auditoria")
    )
    relacion_linea = Q(objeto_id__in=Subquery(lineas_actuales))
    for identificador in (factura.pk, str(factura.pk)):
        relacion_linea |= (
            Q(cambios__factura__nuevo=identificador)
            | Q(cambios__factura__anterior=identificador)
            | Q(cambios__registro_eliminado__anterior__factura=identificador)
        )
    eventos = auditoria.filter(documento | (Q(modelo="lineafactura") & relacion_linea))
    grupos = list(
        eventos.annotate(
            evento_sin_solicitud=Case(
                When(Q(identificador_solicitud__isnull=True) | Q(identificador_solicitud=_SOLICITUD_VACIA), then=F("pk")),
                default=Value(0), output_field=BigIntegerField(),
            ),
        ).values("identificador_solicitud", "usuario_id", "evento_sin_solicitud")
        .annotate(
            ultima_fecha=Max("fecha"), ultimo_id=Max("pk"),
            contiene_creacion=Max(Case(
                When(modelo="factura", accion=RegistroAuditoria.ACCION_CREAR, then=Value(1)),
                default=Value(0), output_field=BigIntegerField(),
            )),
        ).filter(contiene_creacion=0).order_by("-ultima_fecha", "-ultimo_id")[:limite]
    )
    if not grupos:
        return filas
    seleccion = Q()
    for grupo in grupos:
        if grupo["evento_sin_solicitud"]:
            seleccion |= Q(pk=grupo["evento_sin_solicitud"])
        else:
            seleccion |= Q(
                identificador_solicitud=grupo["identificador_solicitud"], usuario_id=grupo["usuario_id"],
            )
    agrupados = {}
    for evento in eventos.filter(seleccion).select_related("usuario").only(*_CAMPOS):
        agrupados.setdefault(_clave(evento), []).append(evento)
    modificaciones = [_fila(grupo) for grupo in agrupados.values()]
    modificaciones.sort(key=lambda fila: fila["fecha"], reverse=True)
    return filas + modificaciones
