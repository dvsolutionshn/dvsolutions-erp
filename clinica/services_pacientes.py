from contextvars import ContextVar
from functools import wraps

from django.db import transaction
from django.db.models import F

from .models import Paciente


EMPRESAS_PACIENTES_COMPARTIDOS = frozenset({
    "hospital_mia",
    "medical_spa",
    "luque_aestetic",
    "serviciosmedicos",
})

_documento_paciente_origen = ContextVar("documento_paciente_origen", default=None)


def propagar_tipo_documento_paciente(funcion):
    """Transporta el origen explícito durante las señales del cliente compartido."""
    @wraps(funcion)
    def sincronizar(paciente, *args, **kwargs):
        origen = (
            paciente.pk, paciente.empresa_id, (paciente.identidad or "").strip(), paciente.tipo_id,
        )
        token = _documento_paciente_origen.set(origen)
        try:
            return funcion(paciente, *args, **kwargs)
        finally:
            _documento_paciente_origen.reset(token)
    return sincronizar


def _tipo_documento_para_paciente_nuevo(cliente, identidad):
    """Copiar sólo un tipo conocido de una fuente inequívoca del mismo perfil."""
    from facturacion.models import Cliente

    if not identidad or not cliente.perfil_compartido_id:
        return "dni"
    tipos_validos = dict(Paciente.TIPO_ID_CHOICES)
    origen = _documento_paciente_origen.get()
    if origen is not None:
        paciente_id, empresa_id, documento, tipo_id = origen
        if (paciente_id and tipo_id in tipos_validos and documento.casefold() == identidad.casefold()
                and Paciente.objects.filter(
                    pk=paciente_id, empresa_id=empresa_id, identidad__iexact=identidad,
                    tipo_id=tipo_id, activo=True,
                ).exists()
                and Cliente.objects.filter(
                    empresa_id=empresa_id, empresa__slug__in=EMPRESAS_PACIENTES_COMPARTIDOS,
                    perfil_compartido_id=cliente.perfil_compartido_id, rtn__iexact=identidad,
                    activo=True,
                ).exists()):
            return tipo_id
    tipos = list(Paciente.objects.filter(
        empresa__slug__in=EMPRESAS_PACIENTES_COMPARTIDOS,
        cliente__empresa_id=F("empresa_id"), cliente__perfil_compartido_id=cliente.perfil_compartido_id,
        identidad__iexact=identidad, cliente__rtn__iexact=identidad,
        activo=True, cliente__activo=True, tipo_id__in=tipos_validos,
    ).order_by().values_list("tipo_id", flat=True).distinct()[:2])
    return tipos[0] if len(tipos) == 1 else "dni"


def _codigo_expediente_disponible(empresa):
    identificador = f"{empresa.slug or ''} {empresa.nombre or ''}".lower()
    if "mia" in identificador:
        prefijo = "MIA"
    elif "medical" in identificador or "spa" in identificador:
        prefijo = "MMS"
    elif "luque" in identificador:
        prefijo = "LQ"
    elif "serviciosmedicos" in identificador or "servicios medicos" in identificador:
        prefijo = "SM"
    else:
        prefijo = "EXP"
    consecutivo = Paciente.objects.filter(empresa=empresa).count() + 1
    while True:
        codigo = f"{prefijo}-{consecutivo:05d}"
        if not Paciente.objects.filter(empresa=empresa, expediente_codigo=codigo).exists():
            return codigo
        consecutivo += 1


def asegurar_paciente_desde_cliente(cliente):
    if (
        cliente.empresa.slug not in EMPRESAS_PACIENTES_COMPARTIDOS
        or (cliente.nombre or "").strip().casefold() == "consumidor final"
    ):
        return None, False

    identidad = (cliente.rtn or "").strip()
    with transaction.atomic():
        paciente = Paciente.objects.filter(empresa=cliente.empresa, cliente=cliente).first()
        if not paciente and identidad:
            paciente = Paciente.objects.filter(
                empresa=cliente.empresa,
                identidad__iexact=identidad,
            ).first()
        if not paciente and cliente.nombre:
            paciente = Paciente.objects.filter(
                empresa=cliente.empresa,
                nombre__iexact=cliente.nombre.strip(),
            ).first()

        if not cliente.activo:
            if paciente and paciente.activo:
                paciente.activo = False
                if not paciente.cliente_id:
                    paciente.cliente = cliente
                    paciente.save(update_fields=["activo", "cliente", "fecha_actualizacion"])
                else:
                    paciente.save(update_fields=["activo", "fecha_actualizacion"])
            return paciente, False

        datos = {
            "cliente": cliente,
            "identidad": identidad,
            "nombre": cliente.nombre,
            "fecha_nacimiento": cliente.fecha_nacimiento,
            "telefono": cliente.telefono or "",
            "whatsapp": cliente.telefono_whatsapp or cliente.telefono or "",
            "correo": cliente.correo or "",
            "direccion": cliente.direccion or "",
            "municipio": cliente.ciudad or "",
            "acepta_promociones": cliente.acepta_promociones,
            "activo": cliente.activo,
        }
        if not paciente:
            paciente = Paciente.objects.create(
                empresa=cliente.empresa,
                expediente_codigo=_codigo_expediente_disponible(cliente.empresa),
                tipo_id=_tipo_documento_para_paciente_nuevo(cliente, identidad),
                **datos,
            )
            return paciente, True

        cambios = []
        for campo, valor in datos.items():
            if getattr(paciente, campo) != valor:
                setattr(paciente, campo, valor)
                cambios.append(campo)
        if cambios:
            paciente.save(update_fields=cambios + ["fecha_actualizacion"])
        return paciente, False
