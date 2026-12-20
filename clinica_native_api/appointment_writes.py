"""Native appointment presentation over the original CRM form and save flow.

No catalog initializer, HTML view, extra patient copy, series or upload runs in
this adapter. The original ModelForm validation/save and CRM synchronization
remain authoritative. Only native writes use deferred post-commit notifications.
"""

from copy import copy
from dataclasses import dataclass
from datetime import date
import json

from django.conf import settings
from django.contrib.messages.storage.base import BaseStorage
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection
from django.db.models import Q
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.html import strip_tags

from core.clinical_permissions import pacientes_solo_tarjetas
from core.models import Empresa
from crm.forms import CitaClienteForm
from crm.models import OpcionServicioAgenda
from crm.models import CitaCliente
from crm.views import (
    _agenda_ver_detalles_clinicos, _cita_pertenece_agenda_espejo,
    _empresa_origen_agenda_mobile, _guardar_cita_formulario,
    _limitar_campos_especiales_cita, _permisos_accion_agenda,
    _profesional_pertenece_agenda_espejo,
    _datos_progreso_servicios_paciente,
)

from . import mutations, queries, write_forms
from .errors import APIError


_UNSUPPORTED = frozenset({
    "crear_serie", "cantidad_serie", "fotos_cirugia",
})
_NOTIFICATIONS = ("enviar_confirmacion_whatsapp", "recordatorio_semana_whatsapp",
    "recordatorio_tres_dias_whatsapp", "recordatorio_dia_whatsapp")
_LOOKUPS = frozenset({"paciente", "servicio_clinico", "profesional_salud"})
_SECTIONS = (
    ("Paciente y atención", ("paciente", "servicio_clinico", "profesional_salud")),
    ("Fecha y hora", ("fecha_cita", "hora_cita", "periodo_cita", "cirugia_hora_fin", "cirugia_periodo_fin")),
    ("Datos de la cita", ("estado", "virtual", "pagada", "cortesia", "observacion", "cirugia_detalle")),
    ("Notificaciones originales de la cita", _NOTIFICATIONS),
)
_DETAIL_KEYS = frozenset({"tipo", "clave", "opcion_id", "opcion_nombre", "fase", "sesion", "hora", "periodo"})


class _NativeAppointmentForm(CitaClienteForm):
    """Same validators, with non-identifying conflict messages for the API."""

    def _validar_disponibilidad_profesional(self, *args, **kwargs):
        try:
            return super()._validar_disponibilidad_profesional(*args, **kwargs)
        except ValidationError:
            raise ValidationError("El profesional no está disponible en el horario seleccionado.") from None

    def _validar_capacidad_recurso(self, *args, **kwargs):
        try:
            return super()._validar_capacidad_recurso(*args, **kwargs)
        except ValidationError:
            raise ValidationError("No hay capacidad disponible para este servicio en el horario seleccionado.") from None

    def _validar_traslapes_agenda_extendida(self, *args, **kwargs):
        try:
            return super()._validar_traslapes_agenda_extendida(*args, **kwargs)
        except ValidationError:
            raise ValidationError("El horario seleccionado se cruza con otra cita del profesional.") from None


@dataclass
class _Context:
    selected: Empresa
    source: Empresa
    instance: CitaCliente | None
    form: CitaClienteForm
    actions: dict


def permissions(request):
    denied = {"agenda_create": False, "agenda_edit": False}
    if not getattr(settings, "CLINICA_NATIVE_WRITES_ENABLED", False):
        return denied
    company = getattr(request, "empresa_erp", None)
    if not queries.capabilities(request.user, company)["agenda_read"]:
        return denied
    actions = _permisos_accion_agenda(request.user, company)
    return {"agenda_create": bool(actions["crear"]), "agenda_edit": bool(actions["editar"])}


def can_edit(request, appointment_id):
    try:
        _context(request, appointment_id)
        return True
    except (APIError, PermissionDenied, Http404, ValueError):
        return False


def _context(request, appointment_id=None, *, lock=False):
    if not getattr(settings, "CLINICA_NATIVE_WRITES_ENABLED", False):
        raise APIError("native_writes_disabled", "El registro nativo todavía no está habilitado.", 503)
    selected = getattr(request, "empresa_erp", None)
    action = "agenda_edit" if appointment_id is not None else "agenda_create"
    if not permissions(request)[action]:
        raise PermissionDenied("No tiene permiso para guardar citas.")
    source = selected if pacientes_solo_tarjetas(request.user, selected) else _empresa_origen_agenda_mobile(selected)
    check_source = getattr(request, "clinica_native_check_source", None)
    if not callable(check_source) or check_source(source) is not True:
        raise PermissionDenied("No se pudo validar el origen de la agenda.")
    if source.slug not in queries.EMPRESAS_CLINICAS_CON_ROLES or not source.activa:
        raise PermissionDenied("El origen de la agenda no está disponible.")
    if lock:
        if not connection.in_atomic_block:
            raise RuntimeError("Appointment mutation requires an atomic boundary")
        # Same-source native submissions serialize their existing availability
        # checks. Legacy web writes do not use this lock; no stronger guarantee
        # about concurrent web writers is claimed by the native adapter.
        # Retain native source serialization without blocking the KEY SHARE
        # checks of concurrent clinical FK inserts holding the patient lock.
        source = Empresa.objects.select_for_update(no_key=True).get(pk=source.pk)
    instance = None
    if appointment_id is not None:
        pk = queries._positive_integer(appointment_id, maximum=2**63 - 1)
        eligible = queries._appointments(source).filter(pk=pk).values("pk")
        queryset = CitaCliente.objects.filter(empresa=source, pk__in=eligible)
        if lock:
            queryset = queryset.select_for_update()
        instance = get_object_or_404(queryset, pk=pk)
        if selected.pk != source.pk and not _cita_pertenece_agenda_espejo(instance, selected):
            raise Http404("La cita no está disponible.")
    actions = _permisos_accion_agenda(request.user, selected)
    view_details = _agenda_ver_detalles_clinicos(request.user, selected, source)
    cards = pacientes_solo_tarjetas(request.user, selected)
    form = _NativeAppointmentForm(
        empresa=source, instance=instance, usuario=request.user,
        ocultar_datos_clinicos=not view_details,
        permitir_motivo_consulta=cards and actions["editar" if instance else "crear"],
        initialize_catalogs=False,
    )
    for name in _UNSUPPORTED:
        form.fields.pop(name, None)
    # The old mobile builder is offered only in the selected Hospital screen,
    # not merely because a satellite calendar resolves to its source company.
    if selected.slug != "hospital_mia":
        form.fields.pop("detalles_agenda", None)
        form.detalles_agenda_activos = False
    for name in _NOTIFICATIONS:
        if name in form.fields:
            # The shared original saver unconditionally turns these on for its
            # configured clinics. Do not promise that an unchecked box opts out.
            form.fields[name].disabled = True
            form.initial[name] = True
            form.fields[name].help_text = "El proceso original mantiene esta notificación activa. El envío depende de la configuración vigente de la empresa."
    form.fields["paciente"].queryset = form.fields["paciente"].queryset.filter(
        Q(cliente__isnull=True) | Q(cliente__empresa=source)
    )
    # Paciente.__str__ includes the record code. The appointment selector only
    # needs the display name, including for roles without general patient data.
    form.fields["paciente"].label_from_instance = lambda patient: patient.nombre
    special_request = copy(request)
    special_request.method = "GET"
    _limitar_campos_especiales_cita(special_request, selected, form)
    if not actions["estado"] and not actions["cancelar"]:
        form.fields.pop("estado", None)
    elif "estado" in form.fields and not actions["cancelar"] and (not instance or instance.estado != "cancelada"):
        form.fields["estado"].choices = [(value, label) for value, label in form.fields["estado"].choices if value != "cancelada"]
    return _Context(selected, source, instance, form, actions)


def _revision(request, context):
    values = None if context.instance is None else {
        field.attname: getattr(context.instance, field.attname)
        for field in context.instance._meta.concrete_fields
    }
    return mutations.fingerprint({
        "user": request.user.pk, "selected": context.selected.pk,
        "source": context.source.pk, "resource": context.instance.pk if context.instance else None,
        "values": values,
    })


def prepare(request, appointment_id=None):
    context = _context(request, appointment_id)
    if context.instance is None:
        raw = request.GET.get("date") or timezone.localdate().isoformat()
        if not isinstance(raw, str) or len(raw) != 10:
            raise ValueError("Invalid date")
        selected = date.fromisoformat(raw)
        if selected.isoformat() != raw:
            raise ValueError("Invalid date")
        context.form.initial["fecha_cita"] = selected
    revision = _revision(request, context)
    action = "appointment_edit" if appointment_id is not None else "appointment_create"
    resource_id = context.instance.pk if context.instance else None
    submission = mutations.issue(request, action, resource_id, revision)
    result = write_forms.form_schema(
        context.form, _SECTIONS, resource_id=resource_id,
        revision=revision, submission_key=submission,
    )
    result["appointment"] = metadata(request, context)
    if context.source.pk != context.selected.pk:
        result["source_company"] = {"slug": context.source.slug, "name": context.source.nombre,
            "initial": context.source.nombre[:1]}
    return result


def _detail_rows(value):
    if (not isinstance(value, list) or len(value) > 32
            or any(not isinstance(row, dict) or set(row) - _DETAIL_KEYS for row in value)):
        raise APIError("invalid_request", "Revisá los detalles de la atención; no se omitió ninguna opción.")
    for row in value:
        for name, item in row.items():
            if name in {"fase", "sesion"}:
                if item is not None and (isinstance(item, bool) or not isinstance(item, int) or not 0 < item <= 2**31 - 1):
                    raise APIError("invalid_request", "La fase o sesión no es válida.")
            elif not isinstance(item, str) or len(item) > 300 or "\x00" in item:
                raise APIError("invalid_request", "Revisá los valores del detalle de atención.")
    return value


def metadata(request, context):
    from . import appointment_auxiliaries
    enabled = "detalles_agenda" in context.form.fields and context.form.detalles_agenda_activos
    if enabled and context.form.fields["servicio_clinico"].queryset.count() > 500:
        raise APIError("form_unavailable", "El catálogo requiere una presentación específica; no se omitió ningún servicio.", 503)
    try:
        initial = _detail_rows(json.loads(context.form.initial.get("detalles_agenda") or "[]")) if enabled else []
    except (ValueError, TypeError, APIError):
        raise APIError("form_unavailable", "El detalle histórico requiere revisión; no se omitió ni reemplazó ninguna opción.", 503)
    auxiliary = appointment_auxiliaries.allowed(request, context)
    return {"details_enabled": bool(enabled), "max_details": 32, "initial_details": initial,
        "services": [{"id": service.pk, "kind": context.form._recurso_capacidad_servicio(service) or "none"}
            for service in context.form.fields["servicio_clinico"].queryset] if enabled else [],
        "hours": [{"value": value, "label": str(label)} for value, label in context.form.fields["hora_cita"].choices],
        "periods": [{"value": value, "label": str(label)} for value, label in context.form.fields["periodo_cita"].choices],
        "can_create_patient": auxiliary["patient"], "can_create_treatment": auxiliary["treatment"]}


def _treatment_choice(option):
    key = f"tratamiento-{option.pk}"
    return {"key": key, "kind": "tratamientos", "label": strip_tags(option.nombre), "completed": False,
        "values": {"tipo": "tratamientos", "clave": key, "opcion_id": str(option.pk), "opcion_nombre": option.nombre}}


def progress(request, patient_id, appointment_id=None):
    context = _context(request, appointment_id)
    if "detalles_agenda" not in context.form.fields or not context.form.detalles_agenda_activos:
        raise PermissionDenied("El detalle de atención no está disponible en esta agenda.")
    patient = get_object_or_404(context.form.fields["paciente"].queryset,
        pk=queries._positive_integer(patient_id, maximum=2**63 - 1))
    state = _datos_progreso_servicios_paciente(context.source, patient, context.form)
    count = state["terapias_habilitadas"]
    if count > 500:
        raise APIError("form_unavailable", "El programa supera la capacidad de presentación nativa; no se omitió ninguna sesión.", 503)
    choices = []
    for phase in (1, 2):
        for number in range(1, count + 1):
            key = f"terapia-{phase}-{number}"
            choices.append({"key": key, "kind": "terapias", "label": f"Fase {phase} · Sesión {number}",
                "values": {"tipo": "terapias", "clave": key, "fase": phase, "sesion": number},
                "completed": {"fase": phase, "sesion": number} in state["terapias"]})
    for number in range(1, 23):
        key = f"camara-{number}"
        choices.append({"key": key, "kind": "camara_hiperbarica", "label": f"Sesión {number}",
            "values": {"tipo": "camara", "clave": key, "sesion": number}, "completed": number in state["camara"]})
    for key, label in (("masaje", "Masaje"), ("hidroterapia", "Hidroterapia"), ("sauna", "Sauna"), ("vapor", "Vapor")):
        choices.append({"key": f"spa-{key}", "kind": "spa", "label": label, "completed": False,
            "values": {"tipo": "spa", "clave": f"spa-{key}", "opcion_id": key, "opcion_nombre": label}})
    return {"data": {"patient_id": patient.pk, "choices": choices, "therapy_capacity": count}}


def options(request, field, q="", page=1, page_size=25, appointment_id=None):
    context = _context(request, appointment_id)
    if field == "tratamiento_agenda":
        if "detalles_agenda" not in context.form.fields or not context.form.detalles_agenda_activos:
            raise PermissionDenied("El catálogo no está disponible en esta agenda.")
        q, page, page_size = queries._parameters(q, page, page_size)
        rows = OpcionServicioAgenda.objects.filter(empresa=context.source, categoria="tratamientos", activo=True).order_by("nombre", "pk")
        if q:
            rows = rows.filter(nombre__icontains=q)
        start, total = (page - 1) * page_size, rows.count()
        selected = list(rows[start:start + page_size + 1])
        more = len(selected) > page_size
        return {"data": {"items": [{"id": item.pk, "label": strip_tags(item.nombre), "details": _treatment_choice(item)} for item in selected[:page_size]]},
            "meta": {"page": page, "page_size": page_size, "total": total, "has_more": more, "next_page": page + 1 if more else None}}
    if field not in _LOOKUPS or field not in context.form.fields:
        raise ValueError("Invalid lookup field")
    q, page, page_size = queries._parameters(q, page, page_size)
    queryset = context.form.fields[field].queryset.order_by("nombre", "pk")
    for term in q.split():
        queryset = queryset.filter(nombre__icontains=term)
    start = (page - 1) * page_size
    mirror_professional = field == "profesional_salud" and context.selected.pk != context.source.pk and context.selected.slug == "serviciosmedicos"
    if mirror_professional:
        records, total = [], 0
        for row in queryset.iterator(chunk_size=200):
            if not _profesional_pertenece_agenda_espejo(row, context.selected):
                continue
            if start <= total < start + page_size + 1:
                records.append(row)
            total += 1
    else:
        total = queryset.count()
        records = list(queryset[start:start + page_size + 1])
    more = len(records) > page_size
    return {
        "data": {"items": [{"id": row.pk, "label": strip_tags(row.nombre)} for row in records[:page_size]]},
        "meta": {"page": page, "page_size": page_size, "has_more": more,
                 "next_page": page + 1 if more else None, "total": total},
    }


def submit(request, payload, appointment_id=None):
    if appointment_id is not None:
        appointment_id = queries._positive_integer(appointment_id, maximum=2**63 - 1)
    action = "appointment_edit" if appointment_id is not None else "appointment_create"

    def save(context, fields):
        form = context.form
        data = read_values(context, fields)
        previous = context.instance.estado if context.instance else "pendiente"
        new = data.get("estado") or previous
        if new != previous and not context.actions["cancelar" if new == "cancelada" else "estado"]:
            raise PermissionDenied("No tiene permiso para cambiar el estado de la cita.")
        form.data, form.is_bound = data, True
        form._errors = None
        if not form.is_valid():
            write_forms.validation_error(form)
        try:
            # Pruned payment fields retain their persisted values. Validate the
            # original model constraints too, including those excluded by the
            # ModelForm because a particular payment mark was not editable.
            form.instance.validate_constraints()
        except ValidationError:
            form.add_error(None, "Las marcas o los datos de la cita no son compatibles. Revisá el formulario.")
            write_forms.validation_error(form)
        professional = form.cleaned_data.get("profesional_salud")
        if context.selected.pk != context.source.pk and not _profesional_pertenece_agenda_espejo(professional, context.selected):
            raise PermissionDenied("No tiene permiso para asignar este profesional.")
        try:
            notification_request = copy(request)
            # The original notifier also adds browser flash messages. Keep
            # those ephemeral and off the middleware's original request so a
            # native response never exports them as a browser messages cookie.
            notification_request._messages = BaseStorage(notification_request)
            saved, created = _guardar_cita_formulario(
                notification_request, context.source, form, context.instance, defer_notifications=True,
            )
        except (ValidationError, ValueError):
            form.add_error(None, "No se pudo guardar la cita. Revisá la disponibilidad y las restricciones del paciente.")
            write_forms.validation_error(form)
        if len(created) > 1:
            return {"id": saved.pk, "outcome": "appointments_created", "created_ids": [item.pk for item in created]}
        return saved.pk

    result = mutations.execute(
        request, action, appointment_id, payload,
        authorize=lambda: _context(request, appointment_id, lock=True),
        revision=lambda context: _revision(request, context), save=save,
    )
    if "created_ids" in result:
        # Receipt IDs never confer source/calendar access after a role switch.
        context = _context(request, appointment_id)
        ids = result["created_ids"]
        rows = queries._appointments(context.source).filter(pk__in=ids)
        if set(rows.values_list("pk", flat=True)) != set(ids) or (context.selected.pk != context.source.pk
                and any(not _cita_pertenece_agenda_espejo(item, context.selected) for item in rows)):
            raise PermissionDenied("Las citas no pertenecen al origen autorizado actualmente.")
    return result


def read_values(context, fields, *, allowed_names=None):
    if not isinstance(fields, dict):
        raise APIError("invalid_request", "Revisá el formulario de la cita.")
    values = {name: value for name, value in fields.items() if name != "appointment_details"}
    allowed = allowed_names or {name for _, names in _SECTIONS for name in names}
    data = write_forms.read_values(context.form, values, allowed_names=allowed)
    if "appointment_details" in fields:
        if "detalles_agenda" not in context.form.fields or not context.form.detalles_agenda_activos:
            raise PermissionDenied("Esta agenda no permite modificar el detalle de atención.")
        data["detalles_agenda"] = json.dumps(_detail_rows(fields["appointment_details"]), ensure_ascii=False)
    return data
