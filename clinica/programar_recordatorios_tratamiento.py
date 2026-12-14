"""Alta y consulta interna de los recordatorios de tratamiento por WhatsApp."""

import unicodedata

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_date

from core.access import interfaz_clinica_activa
from core.clinical_permissions import rol_clinico_granular

from .models import Paciente, ProfesionalSalud, RecordatorioTratamientoWhatsApp, ServicioClinico
from .recordatorios_tratamiento import (
    configuracion_recordatorio_empresa, contacto_recordatorio_paciente, huella_contacto_recordatorio,
)
from .restricciones_citas import validar_paciente_para_cita


EMPRESA_RECORDATORIOS_TRATAMIENTO = "hospital_mia"
CATEGORIAS_RESERVABLES = ("consulta", "control", "procedimiento", "tratamiento", "spa")
CAMPOS_FILA = ("tratamiento", "fecha", "hora", "periodo", "fecha_recomendada", "profesional", "servicio", "nota")


def puede_programar_recordatorios_tratamiento(usuario, empresa):
    permiso = "puede_crear_recordatorios_paciente" if rol_clinico_granular(usuario, empresa) else "puede_pacientes"
    return (
        empresa.slug == EMPRESA_RECORDATORIOS_TRATAMIENTO and empresa.activa
        and interfaz_clinica_activa(empresa) and empresa.tiene_modulo_activo("clinica_medica")
        and usuario.puede_acceder_empresa(empresa) and (usuario.is_superuser or empresa.licencia_operativa)
        and usuario.tiene_permiso_erp(permiso, empresa)
    )


def _servicios(empresa):
    return ServicioClinico.objects.filter(
        empresa=empresa, activo=True, categoria__in=CATEGORIAS_RESERVABLES,
        duracion_minutos__gt=0, duracion_minutos__lte=480,
    )


def contexto_recordatorios_tratamiento(usuario, empresa, paciente):
    if not puede_programar_recordatorios_tratamiento(usuario, empresa):
        return {}
    from .reserva_recordatorio import disponibilidad_reserva_configurada

    return {
        "recordatorios_whatsapp_activos": True,
        "recordatorios_whatsapp_configurados": bool(
            configuracion_recordatorio_empresa(empresa) and disponibilidad_reserva_configurada(empresa)
        ),
        "recordatorios_whatsapp": RecordatorioTratamientoWhatsApp.objects.filter(
            empresa=empresa, paciente=paciente,
        ).select_related("profesional", "servicio").order_by("-programada_para", "-pk")[:30],
        "servicios_recordatorios": _servicios(empresa).order_by("nombre", "pk"),
    }


def _seleccion_id(valor):
    if valor.isascii() and valor.isdecimal() and len(valor) <= 18:
        return int(valor)
    return None


def _nombre_catalogo(texto):
    return " ".join(
        "".join(caracter for caracter in unicodedata.normalize("NFKD", texto.casefold()) if not unicodedata.combining(caracter)).split()
    )


def _filas_solicitadas(empresa, datos, armar_fecha_hora):
    columnas = {campo: datos.getlist(f"{campo}[]") for campo in CAMPOS_FILA}
    cantidad = max(map(len, columnas.values()))
    if cantidad > 30:
        raise ValidationError("Programe hasta 30 recordatorios por vez.")
    profesionales = ProfesionalSalud.objects.filter(empresa=empresa, activo=True).in_bulk()
    servicios = _servicios(empresa).in_bulk()
    nombres_servicio = {}
    for opcion in servicios.values():
        nombres_servicio.setdefault(_nombre_catalogo(opcion.nombre), []).append(opcion)
    recordatorios = []
    errores = []
    ahora = timezone.now()
    for indice in range(cantidad):
        fila = {
            campo: valores[indice].strip() if indice < len(valores) else ""
            for campo, valores in columnas.items()
        }
        if not any(fila[campo] for campo in CAMPOS_FILA if campo != "periodo"):
            continue
        try:
            tratamiento = fila["tratamiento"]
            if not tratamiento or len(tratamiento) > 180:
                raise ValidationError("Indique el tratamiento o seguimiento (hasta 180 caracteres).")
            if len(fila["nota"]) > 2000:
                raise ValidationError("La nota interna debe tener hasta 2000 caracteres.")
            try:
                programada = armar_fecha_hora(fila["fecha"], fila["hora"], fila["periodo"])
            except (ValueError, OverflowError):
                raise ValidationError("Seleccione una fecha, hora y AM o PM para el envío.") from None
            if programada < ahora.replace(second=0, microsecond=0):
                raise ValidationError("La hora de envío ya pasó.")
            try:
                recomendada = parse_date(fila["fecha_recomendada"])
            except ValueError:
                recomendada = None
            if (
                recomendada is None or recomendada < timezone.localdate(programada)
                or recomendada.year > ahora.year + 10
            ):
                raise ValidationError("Indique una fecha recomendada igual o posterior a la fecha de envío.")
            profesional = profesionales.get(_seleccion_id(fila["profesional"]))
            if not profesional:
                raise ValidationError("Seleccione un profesional activo de Hospital Mía.")
            if fila["servicio"]:
                servicio = servicios.get(_seleccion_id(fila["servicio"]))
            else:
                coincidencias = nombres_servicio.get(_nombre_catalogo(tratamiento), [])
                servicio = coincidencias[0] if len(coincidencias) == 1 else None
            if not servicio:
                raise ValidationError("Seleccione el servicio que el paciente podrá reservar en la agenda.")
        except ValidationError as error:
            errores.append(f"Fila {indice + 1}. {error.messages[0]}")
            continue
        recordatorios.append({
            "tratamiento": tratamiento, "programada_para": programada,
            "profesional": profesional, "servicio": servicio, "nota": fila["nota"], "fecha_recomendada": recomendada,
        })
    if errores:
        raise ValidationError(errores)
    if not recordatorios:
        raise ValidationError("Agregue al menos un recordatorio con fecha y hora de envío.")
    return recordatorios


def programar_recordatorios_whatsapp(*, usuario, empresa, paciente_id, datos, armar_fecha_hora):
    if not puede_programar_recordatorios_tratamiento(usuario, empresa):
        raise PermissionDenied("No tiene permiso para programar recordatorios de tratamiento.")
    creados = 0
    with transaction.atomic():
        paciente = Paciente.objects.select_for_update().filter(pk=paciente_id, empresa=empresa, activo=True).first()
        if paciente is None:
            raise ValidationError("Seleccione un paciente activo de Hospital Mía.")
        validar_paciente_para_cita(paciente.pk, empresa.pk, usuario=usuario)
        if datos.getlist("whatsapp_autorizado") != ["1"]:
            raise ValidationError("Confirme que el paciente aceptó recibir el recordatorio por WhatsApp.")
        filas = _filas_solicitadas(empresa, datos, armar_fecha_hora)
        numero = contacto_recordatorio_paciente(paciente)
        if not numero:
            raise ValidationError("El paciente necesita un número de WhatsApp válido que no esté compartido.")
        huella = huella_contacto_recordatorio(numero)
        for fila in filas:
            _, creado = RecordatorioTratamientoWhatsApp.objects.get_or_create(
                empresa=empresa, paciente=paciente, tratamiento=fila["tratamiento"], programada_para=fila["programada_para"],
                defaults={
                    "profesional": fila["profesional"], "servicio": fila["servicio"], "nota": fila["nota"],
                    "creada_por": usuario, "whatsapp_autorizado_en": timezone.now(), "destino_huella": huella,
                    "fecha_recomendada": fila["fecha_recomendada"],
                },
            )
            creados += creado
    return creados
