"""Hospital Mía patient booking availability and shared transactional guards.

Opening intervals must be explicitly configured; an empty diary does not imply
that a clinic or professional is open. No patient details leave this module.
"""
from contextlib import contextmanager
from datetime import datetime, time, timedelta
import json
from types import SimpleNamespace
import unicodedata

from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.db import DEFAULT_DB_ALIAS, transaction
from django.utils import timezone


COMPANY_SLUG = "hospital_mia"
ACTIVE_STATES = frozenset({"pendiente", "confirmada"})
SCHEDULE_FIELDS = frozenset({
    "empresa_id", "fecha_hora", "duracion_minutos", "cirugia_fin_estimada",
    "profesional_salud_id", "servicio_clinico_id", "reprogramada_publicamente",
})
REVISION_FIELDS = (SCHEDULE_FIELDS - {"reprogramada_publicamente"}) | {"paciente_id", "cliente_id"}
RESOURCE_CAPACITIES = {"tratamientos": 4, "camara_hiperbarica": 3, "terapias": 3, "spa": 6}
CONFLICT_MESSAGE = "Ese horario ya no está disponible. Seleccione otro espacio libre."


class PublicBookingUnavailable(Exception):
    """A public calendar cannot be offered safely with the current setup."""


def _normalized(value):
    return unicodedata.normalize("NFKD", str(value or "")).encode("ascii", "ignore").decode().lower()


def service_resource(service):
    if service is None:
        return None
    category = _normalized(service.categoria)
    name = _normalized(service.nombre)
    if any(word in name for word in ("post cirugia", "postquirurg", "post quirurg")):
        return None
    text = category + " " + name
    if "camara" in text or "hiperbar" in text:
        return "camara_hiperbarica"
    if "terapia" in text:
        return "terapias"
    if category == "spa" or "spa" in text:
        return "spa"
    if category in {"tratamiento", "procedimiento"} or any(word in text for word in ("tratamiento", "botox", "relleno")):
        return "tratamientos"
    return None


@contextmanager
def booking_lock(empresa_id, using=DEFAULT_DB_ALIAS):
    """All booking writers lock this existing row, including initially empty slots."""
    from core.models import Empresa
    with transaction.atomic(using=using):
        # No key columns are changed here. PostgreSQL NO KEY UPDATE still
        # serializes booking writers while permitting FK KEY SHARE checks from
        # the pre-existing patient-restriction audit transaction.
        Empresa.objects.using(using).select_for_update(no_key=True).only("pk").get(pk=empresa_id)
        yield


def _is_hospital(empresa_id, using):
    from core.models import Empresa
    return Empresa.objects.using(using).filter(pk=empresa_id, slug=COMPANY_SLUG).exists()


def appointment_duration(cita):
    if cita.cirugia_fin_estimada:
        duration = cita.cirugia_fin_estimada - cita.fecha_hora
    else:
        minutes = cita.duracion_minutos or getattr(cita.servicio_clinico, "duracion_minutos", None) or 30
        duration = timedelta(minutes=minutes)
    if duration <= timedelta(0) or duration > timedelta(days=7):
        raise PublicBookingUnavailable("La duración de esta cita requiere revisión de recepción.")
    return duration


def _aware(value):
    return isinstance(value, datetime) and timezone.is_aware(value)


def _config(cita):
    if cita.empresa.slug != COMPANY_SLUG:
        raise PublicBookingUnavailable("La reprogramación pública no está disponible para esta agenda.")
    if ((getattr(cita, "paciente_id", None) and cita.paciente.empresa_id != cita.empresa_id)
            or (getattr(cita, "cliente_id", None) and cita.cliente.empresa_id != cita.empresa_id)):
        raise PublicBookingUnavailable("Recepción debe revisar la referencia de esta cita.")
    if not clinical_mirror_matches(cita):
        raise PublicBookingUnavailable("La cita se está actualizando. Contacte a recepción para revisar su horario.")
    provider = cita.profesional_salud
    service = cita.servicio_clinico
    if not provider or not provider.activo or provider.empresa_id != cita.empresa_id:
        raise PublicBookingUnavailable("Recepción debe revisar el profesional de esta cita.")
    if service and (not service.activo or service.empresa_id != cita.empresa_id):
        raise PublicBookingUnavailable("Recepción debe revisar el servicio de esta cita.")
    raw = getattr(settings, "HOSPITAL_MIA_PUBLIC_BOOKING_HOURS", None)
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (TypeError, ValueError):
            raise PublicBookingUnavailable("Los horarios de atención necesitan revisión.") from None
    if not isinstance(raw, dict) or not raw:
        raise PublicBookingUnavailable("Los horarios de atención aún no están configurados. Contacte a recepción.")
    try:
        step = int(raw.get("step_minutes", 15))
        horizon = int(raw.get("horizon_days", 60))
        notice = int(raw.get("minimum_notice_minutes", 0))
        if not 5 <= step <= 60 or not 1 <= horizon <= 90 or not 0 <= notice <= 60 * 24 * 30:
            raise ValueError
        clinic = _weekdays(raw.get("weekdays")) if "weekdays" in raw else None
        providers = raw.get("professionals", {})
        if not isinstance(providers, dict):
            raise ValueError
        specified = providers.get(str(provider.pk))
        if specified is not None:
            if isinstance(specified, dict) and "weekdays" in specified:
                specified = specified["weekdays"]
            professional = _weekdays(specified)
        else:
            professional = None
        if clinic is None and professional is None:
            raise ValueError
        effective = {}
        for weekday in range(7):
            if clinic is None:
                effective[weekday] = professional[weekday]
            elif professional is None:
                effective[weekday] = clinic[weekday]
            else:
                effective[weekday] = [
                    (max(a, c), min(b, d))
                    for a, b in clinic[weekday] for c, d in professional[weekday]
                    if max(a, c) < min(b, d)
                ]
        if not any(effective.values()):
            raise ValueError
        return {"hours": effective, "step": step, "horizon": horizon, "notice": notice}
    except (TypeError, ValueError, KeyError, OverflowError):
        raise PublicBookingUnavailable("Los horarios de atención necesitan revisión de recepción.") from None


def _minute(value, *, end=False):
    if not isinstance(value, str):
        raise ValueError
    parts = value.split(":")
    if len(parts) != 2 or any(len(part) != 2 or not part.isdigit() for part in parts):
        raise ValueError
    hour, minute = (int(part) for part in parts)
    if end and hour == 24 and minute == 0:
        return 24 * 60
    if not 0 <= hour <= 23 or not 0 <= minute <= 59:
        raise ValueError
    return hour * 60 + minute


def _weekdays(raw):
    if not isinstance(raw, dict) or not raw:
        raise ValueError
    result = {day: [] for day in range(7)}
    for key, intervals in raw.items():
        if str(key) not in {str(day) for day in range(7)} or not isinstance(intervals, list):
            raise ValueError
        day = int(key)
        for interval in intervals:
            if not isinstance(interval, (list, tuple)) or len(interval) != 2:
                raise ValueError
            start, end = _minute(interval[0]), _minute(interval[1], end=True)
            if start >= end:
                raise ValueError
            result[day].append((start, end))
        result[day].sort()
        if any(left[1] > right[0] for left, right in zip(result[day], result[day][1:])):
            raise ValueError
    return result


def public_booking_is_configured(cita):
    try:
        _config(cita)
        appointment_duration(cita)
        return True
    except PublicBookingUnavailable:
        return False


def clinical_mirror_matches(cita):
    """Do not act on a CRM snapshot that disagrees with its clinical record."""
    if not getattr(cita, "cita_clinica_id", None):
        return True
    try:
        clinical = cita.cita_clinica
    except ObjectDoesNotExist:
        return False
    state = {"solicitada": "pendiente", "confirmada": "confirmada", "en_atencion": "pendiente",
             "completada": "realizada", "cancelada": "cancelada", "no_asistio": "cancelada"}.get(clinical.estado)
    return bool(clinical.empresa_id == cita.empresa_id and clinical.paciente_id == cita.paciente_id
                and clinical.fecha_hora == cita.fecha_hora and clinical.profesional_id == cita.profesional_salud_id
                and clinical.servicio_id == cita.servicio_clinico_id and state == cita.estado)


def validate_public_booking_configuration(empresa):
    """Read-only activation prerequisite; per-appointment checks remain required."""
    from clinica.models import ProfesionalSalud
    if empresa.slug != COMPANY_SLUG:
        raise PublicBookingUnavailable("La reprogramación pública no está disponible para esta agenda.")
    configured = []
    providers = ProfesionalSalud.objects.filter(empresa=empresa, activo=True).only("id", "empresa_id", "activo")
    for provider in providers:
        proxy = SimpleNamespace(empresa=empresa, empresa_id=empresa.pk, profesional_salud=provider, servicio_clinico=None)
        try:
            configuration = _config(proxy)
        except PublicBookingUnavailable:
            continue
        configured.append(provider.pk)
    if not configured:
        raise PublicBookingUnavailable("Configure los horarios de atención de al menos un profesional antes de activar la agenda pública.")
    return {"configured_professional_ids": configured, "opening_hours_validated": True}


def _day_intervals(day, configuration):
    zone = timezone.get_current_timezone()
    midnight = timezone.make_aware(datetime.combine(day, time.min), zone)
    return [(midnight + timedelta(minutes=a), midnight + timedelta(minutes=b))
            for a, b in configuration["hours"][day.weekday()]]


def _appointment_rows(cita, *, end, using=DEFAULT_DB_ALIAS):
    """Read busy intervals once; never return patient fields in slot results."""
    from .models import CitaCliente
    rows = CitaCliente.objects.using(using).filter(empresa_id=cita.empresa_id, fecha_hora__lt=end).exclude(estado="cancelada")
    if cita.pk:
        rows = rows.exclude(pk=cita.pk)
    return rows.select_related("servicio_clinico").only(
        "id", "empresa_id", "profesional_salud_id", "fecha_hora", "duracion_minutos", "cirugia_fin_estimada",
        "servicio_clinico_id", "servicio_clinico__id", "servicio_clinico__nombre", "servicio_clinico__categoria",
        "servicio_clinico__duracion_minutos", "reprogramada_publicamente",
    )


def _busy(cita, *, start, end, using=DEFAULT_DB_ALIAS):
    from clinica.models import CitaClinica
    busy = []
    for row in _appointment_rows(cita, end=end, using=using):
        row_end = row.cirugia_fin_estimada or row.fecha_hora + timedelta(
            minutes=row.duracion_minutos or getattr(row.servicio_clinico, "duracion_minutos", None) or 30)
        if row_end > start:
            busy.append({"crm_id": row.pk, "start": row.fecha_hora, "end": row_end, "professional": row.profesional_salud_id,
                         "resource": service_resource(row.servicio_clinico), "strict": row.reprogramada_publicamente})
    # Direct clinical saves can commit before their CRM mirror is synchronized.
    # Include orphans AND divergent mirrors; a consistent mirror is counted once.
    clinical = CitaClinica.objects.using(using).filter(
        empresa_id=cita.empresa_id, fecha_hora__lt=end,
    ).exclude(estado__in=["cancelada", "no_asistio"]).select_related("servicio", "cita_agenda").only(
        "id", "fecha_hora", "profesional_id", "servicio_id", "servicio__id", "servicio__nombre",
        "servicio__categoria", "servicio__duracion_minutos", "cita_agenda__id", "cita_agenda__fecha_hora",
        "cita_agenda__profesional_salud_id", "cita_agenda__servicio_clinico_id", "cita_agenda__estado",
        "cita_agenda__reprogramada_publicamente", "cita_agenda__duracion_minutos", "cita_agenda__cirugia_fin_estimada",
    )
    if cita.cita_clinica_id:
        clinical = clinical.exclude(pk=cita.cita_clinica_id)
    for row in clinical:
        try:
            mirror = row.cita_agenda
        except ObjectDoesNotExist:
            mirror = None
        if mirror and mirror.pk == cita.pk:
            continue
        duration = timedelta(minutes=getattr(row.servicio, "duracion_minutos", None) or 60)
        if mirror and mirror.servicio_clinico_id == row.servicio_id:
            mirror_duration = (mirror.cirugia_fin_estimada - mirror.fecha_hora if mirror.cirugia_fin_estimada
                               else timedelta(minutes=mirror.duracion_minutos or 60))
            duration = max(duration, mirror_duration)
        row_end = row.fecha_hora + duration
        if row_end > start:
            consistent = bool(mirror and mirror.estado != "cancelada" and mirror.fecha_hora == row.fecha_hora
                              and mirror.profesional_salud_id == row.profesional_id
                              and mirror.servicio_clinico_id == row.servicio_id)
            if consistent:
                prior = next((item for item in busy if item.get("crm_id") == mirror.pk), None)
                if prior:
                    prior["end"] = max(prior["end"], row_end)
                    continue
            busy.append({"start": row.fecha_hora, "end": row_end, "professional": row.profesional_id,
                         "resource": service_resource(row.servicio),
                         "strict": bool(mirror and mirror.reprogramada_publicamente)})
    return busy


def _blocked_intervals(cita, start, end, using=DEFAULT_DB_ALIAS):
    from .models import BloqueoDisponibilidadMedica
    if not cita.profesional_salud_id:
        return []
    rows = BloqueoDisponibilidadMedica.objects.using(using).filter(
        empresa_id=cita.empresa_id, profesional_id=cita.profesional_salud_id,
        fecha__lte=timezone.localtime(end).date(), fecha_fin__gte=timezone.localtime(start).date(),
    )
    zone = timezone.get_current_timezone()
    intervals = []
    for row in rows:
        first = timezone.make_aware(datetime.combine(row.fecha, time.min if row.dia_completo else row.hora_inicio), zone)
        last = timezone.make_aware(datetime.combine(
            row.fecha_fin + timedelta(days=1) if row.dia_completo else row.fecha_fin,
            time.min if row.dia_completo else row.hora_fin,
        ), zone)
        intervals.append((first, last))
    return intervals


def _free(cita, start, end, *, busy, blocks, strict):
    if any(start < b and end > a for a, b in blocks):
        return False
    overlaps = [row for row in busy if start < row["end"] and end > row["start"]]
    same_professional = [row for row in overlaps if row["professional"] == cita.profesional_salud_id
                         or row["professional"] is None or cita.profesional_salud_id is None]
    if strict and same_professional:
        return False
    if any(row["strict"] for row in same_professional):
        return False
    resource = service_resource(cita.servicio_clinico)
    if resource:
        # Count simultaneous use, not every appointment touching a long interval.
        related = [row for row in overlaps if row["resource"] == resource]
        points = {start, *(max(start, row["start"]) for row in related)}
        if any(sum(row["start"] <= point < row["end"] for row in related) >= RESOURCE_CAPACITIES[resource]
               for point in points):
            return False
    elif cita.profesional_salud_id and same_professional:
        return False
    return True


def _public_state(cita, now):
    if not _aware(now) or not _aware(cita.fecha_hora) or cita.estado not in ACTIVE_STATES or cita.fecha_hora <= now:
        raise PublicBookingUnavailable("Esta cita ya no admite reprogramación por este enlace.")


def get_public_available_days(cita, now=None):
    now = now or timezone.now()
    _public_state(cita, now)
    configuration = _config(cita)
    duration = appointment_duration(cita)
    first_day = timezone.localtime(now).date()
    end = timezone.make_aware(datetime.combine(first_day + timedelta(days=configuration["horizon"]), time.min))
    busy = _busy(cita, start=now, end=end, using=cita._state.db or DEFAULT_DB_ALIAS)
    blocks = _blocked_intervals(cita, now, end, using=cita._state.db or DEFAULT_DB_ALIAS)
    earliest = now + timedelta(minutes=configuration["notice"])
    days = []
    for offset in range(configuration["horizon"]):
        day = first_day + timedelta(days=offset)
        slots = []
        for opening, closing in _day_intervals(day, configuration):
            candidate = opening
            while candidate + duration <= closing:
                if candidate > earliest and candidate != cita.fecha_hora and _free(
                    cita, candidate, candidate + duration, busy=busy, blocks=blocks, strict=True,
                ):
                    slots.append(candidate)
                candidate += timedelta(minutes=configuration["step"])
        if slots:
            days.append({"date": day, "slots": slots})
            if len(days) == 3:
                break
    return days


def validate_public_slot(cita, inicio, now=None):
    """Re-read live occupancy and enforce one of the first three available days."""
    if not _aware(inicio):
        raise ValidationError(CONFLICT_MESSAGE)
    days = get_public_available_days(cita, now=now)
    if not any(inicio in day["slots"] for day in days):
        raise ValidationError(CONFLICT_MESSAGE)


def _validate_staff_slot(cita, using):
    start = cita.fecha_hora
    end = cita.cirugia_fin_estimada or start + timedelta(
        minutes=cita.duracion_minutos or getattr(cita.servicio_clinico, "duracion_minutos", None) or 30)
    if end <= start:
        raise ValidationError("La hora final debe ser posterior al inicio.")
    if cita.profesional_salud_id and cita.profesional_salud.empresa_id != cita.empresa_id:
        raise ValidationError("El profesional no pertenece a esta agenda.")
    if cita.servicio_clinico_id and cita.servicio_clinico.empresa_id != cita.empresa_id:
        raise ValidationError("El servicio no pertenece a esta agenda.")
    if not _free(cita, start, end, busy=_busy(cita, start=start, end=end, using=using),
                 blocks=_blocked_intervals(cita, start, end, using=using),
                 strict=bool(cita.reprogramada_publicamente or getattr(cita, "_public_booking_strict", False))):
        raise ValidationError(CONFLICT_MESSAGE)


def _validate_owners(cita):
    if cita.paciente_id and cita.paciente.empresa_id != cita.empresa_id:
        raise ValidationError("El paciente no pertenece a esta agenda.")
    if cita.cliente_id and cita.cliente.empresa_id != cita.empresa_id:
        raise ValidationError("El cliente no pertenece a esta agenda.")


def save_appointment_safely(cita, save, *, using=DEFAULT_DB_ALIAS, update_fields=None, save_kwargs=None):
    """Close the validation/write gap for public, reception and integration saves."""
    from .models import CitaCliente
    original_company = CitaCliente.objects.using(using).filter(pk=cita.pk).values_list(
        "empresa_id", flat=True).first() if cita.pk else None
    if (original_company and original_company != cita.empresa_id
            and (_is_hospital(original_company, using) or _is_hospital(cita.empresa_id, using))):
        raise ValidationError("No se puede cambiar la empresa de una cita existente.")
    if not cita.empresa_id or not _is_hospital(cita.empresa_id, using):
        return save()
    with booking_lock(cita.empresa_id, using=using):
        original = CitaCliente.objects.using(using).filter(pk=cita.pk).values(
            *(SCHEDULE_FIELDS | REVISION_FIELDS), "estado", "gestion_publica_revision", "cita_clinica_id").first() if cita.pk else None
        if original and original["empresa_id"] != cita.empresa_id:
            raise ValidationError("No se puede cambiar la empresa de una cita existente.")
        if original and original["reprogramada_publicamente"]:
            cita.reprogramada_publicamente = True
        writes = None if update_fields is None else {
            name + "_id" if name in {"empresa", "profesional_salud", "servicio_clinico", "paciente", "cliente", "cita_clinica"} else name
            for name in update_fields}
        if original and writes is not None:
            # A status-only save from a preloaded form must not leave its caller
            # holding an old date that could later overwrite the clinical mirror.
            for field in SCHEDULE_FIELDS | REVISION_FIELDS | {"estado", "cita_clinica_id"}:
                if field not in writes:
                    setattr(cita, field, original[field])
        effective_state = cita.estado if writes is None or "estado" in writes or original is None else original["estado"]
        if original:
            revision_changed = any(
                (writes is None or field in writes) and getattr(cita, field) != original[field]
                for field in REVISION_FIELDS)
            revision_changed = revision_changed or ((original["estado"] in ACTIVE_STATES) != (effective_state in ACTIVE_STATES))
            cita.gestion_publica_revision = original["gestion_publica_revision"] + int(revision_changed)
            if revision_changed and update_fields is not None:
                if save_kwargs is None:
                    raise ValidationError("La revisión de la cita no se pudo guardar.")
                save_kwargs["update_fields"] = set(update_fields) | {"gestion_publica_revision"}
        else:
            cita.gestion_publica_revision = 0
        changed = original is None or any(
            (writes is None or field in writes) and getattr(cita, field) != original[field]
            for field in SCHEDULE_FIELDS)
        owner_changed = original is None or any(
            (writes is None or field in writes) and getattr(cita, field) != original[field]
            for field in {"paciente_id", "cliente_id"})
        reopened = bool(original and original["estado"] not in ACTIVE_STATES and cita.estado in ACTIVE_STATES
                        and (writes is None or "estado" in writes))
        # Saving a note/status on historical or already confirmed appointments
        # must not retroactively invalidate a legitimate legacy agenda.
        effective_start = cita.fecha_hora if writes is None or "fecha_hora" in writes or original is None else original["fecha_hora"]
        if effective_state in ACTIVE_STATES and effective_start > timezone.now():
            if changed or owner_changed or reopened:
                _validate_owners(cita)
            if changed or reopened:
                _validate_staff_slot(cita, using)
        return save()


def save_availability_block_safely(block, save, *, using=DEFAULT_DB_ALIAS):
    if not block.empresa_id or not _is_hospital(block.empresa_id, using):
        return save()
    with booking_lock(block.empresa_id, using=using):
        if block.profesional_id and block.profesional.empresa_id != block.empresa_id:
            raise ValidationError("El profesional no pertenece a esta agenda.")
        return save()


def validate_clinical_booking_write(clinical, using=DEFAULT_DB_ALIAS):
    """For CitaClinica writers, called while holding the same company lock."""
    from .models import CitaCliente
    if clinical.estado in {"cancelada", "no_asistio", "completada"} or clinical.fecha_hora <= timezone.now():
        return
    mirrored = CitaCliente.objects.using(using).filter(cita_clinica_id=clinical.pk).first() if clinical.pk else None
    origin_id = (getattr(clinical, "_crm_agenda_origin_id", None)
                 or getattr(clinical, "_cita_agenda_origen_id", None))
    if mirrored is None and origin_id:
        mirrored = CitaCliente.objects.using(using).filter(pk=origin_id, empresa_id=clinical.empresa_id).first()
        if (mirrored is None or mirrored.paciente_id != clinical.paciente_id
                or mirrored.cita_clinica_id not in {None, clinical.pk}):
            raise ValidationError("La referencia de la cita no corresponde a esta agenda.")
    if mirrored and mirrored.empresa_id != clinical.empresa_id:
        raise ValidationError("La referencia de la cita no corresponde a esta agenda.")
    original_start = mirrored.fecha_hora if mirrored else None
    original_duration = (mirrored.cirugia_fin_estimada - mirrored.fecha_hora
                         if mirrored and mirrored.cirugia_fin_estimada else None)
    preserved_minutes = mirrored.duracion_minutos if mirrored and mirrored.servicio_clinico_id == clinical.servicio_id else None
    candidate = mirrored or CitaCliente(empresa_id=clinical.empresa_id, cita_clinica_id=clinical.pk)
    candidate.paciente_id = clinical.paciente_id
    candidate.fecha_hora = clinical.fecha_hora
    candidate.profesional_salud_id = clinical.profesional_id
    candidate.servicio_clinico_id = clinical.servicio_id
    candidate.duracion_minutos = max(preserved_minutes or 0, getattr(clinical.servicio, "duracion_minutos", None) or 60)
    if mirrored and original_start == clinical.fecha_hora:
        # Existing extended procedure bounds remain applicable to status edits.
        pass
    elif mirrored:
        candidate.cirugia_fin_estimada = clinical.fecha_hora + original_duration if original_duration else None
    _validate_owners(candidate)
    _validate_staff_slot(candidate, using)


@contextmanager
def guard_clinical_booking_write(clinical, using=None, update_fields=None):
    """Wrap CitaClinica.save so direct clinical and CRM writers serialize alike."""
    from clinica.models import CitaClinica
    using = using or clinical._state.db or DEFAULT_DB_ALIAS
    original_company = CitaClinica.objects.using(using).filter(pk=clinical.pk).values_list(
        "empresa_id", flat=True).first() if clinical.pk else None
    if (original_company and original_company != clinical.empresa_id
            and (_is_hospital(original_company, using) or _is_hospital(clinical.empresa_id, using))):
        raise ValidationError("No se puede cambiar la empresa de una cita existente.")
    if not clinical.empresa_id or not _is_hospital(clinical.empresa_id, using):
        yield
        return
    with booking_lock(clinical.empresa_id, using=using):
        fields = {"empresa_id", "fecha_hora", "profesional_id", "servicio_id", "paciente_id"}
        original = CitaClinica.objects.using(using).filter(pk=clinical.pk).values(
            *fields, "estado").first() if clinical.pk else None
        if original and original["empresa_id"] != clinical.empresa_id:
            raise ValidationError("No se puede cambiar la empresa de una cita existente.")
        writes = None if update_fields is None else {
            name + "_id" if name in {"empresa", "profesional", "servicio", "paciente"} else name
            for name in update_fields}
        if original and writes is not None:
            for field in fields | {"estado"}:
                if field not in writes:
                    setattr(clinical, field, original[field])
        changed = original is None or any(
            (writes is None or field in writes) and getattr(clinical, field) != original[field]
            for field in fields)
        inactive = {"cancelada", "no_asistio", "completada"}
        reopened = bool(original and original["estado"] in inactive and clinical.estado not in inactive
                        and (writes is None or "estado" in writes))
        if changed or reopened:
            validate_clinical_booking_write(clinical, using=using)
        yield
        # A clinical save may commit before legacy view-level CRM synchronization.
        # Revoke older links immediately, including A→B→A and owner reversals.
        effective_state = clinical.estado if writes is None or "estado" in writes or original is None else original["estado"]
        closed_transition = bool(original and ((original["estado"] in inactive) != (effective_state in inactive)))
        if original and (changed or closed_transition):
            from django.db.models import F
            from .models import CitaCliente
            CitaCliente.objects.using(using).filter(
                cita_clinica_id=clinical.pk, empresa_id=clinical.empresa_id,
            ).update(gestion_publica_revision=F("gestion_publica_revision") + 1)
