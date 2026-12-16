"""Creación compartida de recordatorios del expediente y sus accesos clínicos."""

from dataclasses import dataclass, field

from django.core.exceptions import ValidationError

from .models import CitaClinica, ProfesionalSalud


@dataclass
class ResultadoRecordatorios:
    creadas: int = 0
    errores: list = field(default_factory=list)
    advertencias: list = field(default_factory=list)
    citas: list = field(default_factory=list)
    restriccion: bool = False


def programar_recordatorios_tratamiento(
    *, empresa, paciente, usuario, tratamientos, fechas, horas, periodos,
    profesionales_ids, notas,
):
    """Conservar el motor por filas y la sincronización originales del expediente.

    Los llamadores autorizan el acceso y deciden su respuesta (HTML o JSON).
    Cada guardado conserva la validación de NO AGENDAR del modelo; una fila
    inválida no altera los recordatorios que ya existían.
    """
    from . import views

    if paciente.empresa_id != empresa.pk:
        raise ValidationError("El paciente no pertenece a la empresa del recordatorio.")
    resultado = ResultadoRecordatorios()
    total_filas = max(len(tratamientos), len(fechas), len(horas), len(periodos), len(profesionales_ids), len(notas))
    for index in range(total_filas):
        tratamiento = (tratamientos[index] if index < len(tratamientos) else "").strip()
        fecha_texto = (fechas[index] if index < len(fechas) else "").strip()
        hora_texto = (horas[index] if index < len(horas) else "").strip()
        periodo = (periodos[index] if index < len(periodos) else "").strip().upper()
        profesional_id = (profesionales_ids[index] if index < len(profesionales_ids) else "").strip()
        nota = (notas[index] if index < len(notas) else "").strip()
        if not any([tratamiento, fecha_texto, hora_texto, profesional_id, nota]):
            continue
        fila = index + 1
        if not tratamiento:
            resultado.errores.append(f"Fila {fila}: indique el tratamiento o seguimiento.")
            continue
        if not fecha_texto:
            resultado.errores.append(f"Fila {fila}: seleccione la fecha.")
            continue
        if not hora_texto or periodo not in {"AM", "PM"}:
            resultado.errores.append(f"Fila {fila}: seleccione hora y AM/PM.")
            continue
        profesional = None
        if profesional_id:
            profesional = ProfesionalSalud.objects.filter(id=profesional_id, empresa=empresa, activo=True).first()
            if not profesional:
                resultado.errores.append(f"Fila {fila}: el profesional seleccionado no esta disponible.")
                continue
        try:
            fecha_hora = views._fecha_hora_recordatorio_desde_post(fecha_texto, hora_texto, periodo)
        except ValueError:
            resultado.errores.append(f"Fila {fila}: fecha u hora invalida.")
            continue
        cita = CitaClinica(
            empresa=empresa, paciente=paciente, profesional=profesional,
            fecha_hora=fecha_hora, estado="confirmada", canal="recepcion",
            motivo=f"Recordatorio: {tratamiento}", es_recordatorio_tratamiento=True,
            tratamiento_recordatorio=tratamiento,
            observaciones=nota or "Seguimiento programado desde expediente clinico.",
        )
        cita._restriccion_usuario = usuario
        try:
            cita.save()
        except ValidationError as exc:
            resultado.errores.extend(exc.messages)
            resultado.restriccion = getattr(exc, "code", None) == "paciente_no_agendar"
            break
        try:
            views._sincronizar_agenda_desde_cita_clinica(cita)
        except Exception:
            views.logger.exception("No se pudo sincronizar recordatorio clinico %s", cita.id)
            resultado.advertencias.append(
                "Uno de los recordatorios se guardo, pero no pudo sincronizarse con WhatsApp/agenda externa."
            )
        resultado.creadas += 1
        resultado.citas.append(cita)
    return resultado
