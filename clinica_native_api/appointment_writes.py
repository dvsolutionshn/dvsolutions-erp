"""Native appointment presentation over the original CRM form and save flow.

No catalog initializer, HTML view, extra patient copy, series or upload runs in
this adapter. The original ModelForm validation/save and CRM synchronization
remain authoritative. Only native writes use deferred post-commit notifications.
"""

from copy import copy
from dataclasses import dataclass
from datetime import date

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
from crm.models import CitaCliente
from crm.views import (
    _agenda_ver_detalles_clinicos, _cita_pertenece_agenda_espejo,
    _empresa_origen_agenda_mobile, _guardar_cita_formulario,
    _limitar_campos_especiales_cita, _permisos_accion_agenda,
    _profesional_pertenece_agenda_espejo,
)

from . import mutations, queries, write_forms
from .errors import APIError


_UNSUPPORTED = frozenset({
    "crear_serie", "cantidad_serie", "detalles_agenda", "fotos_cirugia",
    "enviar_confirmacion_whatsapp", "recordatorio_semana_whatsapp",
    "recordatorio_tres_dias_whatsapp", "recordatorio_dia_whatsapp",
})
_LOOKUPS = frozenset({"paciente", "servicio_clinico", "profesional_salud"})
_SECTIONS = (
    ("Paciente y atención", ("paciente", "servicio_clinico", "profesional_salud")),
    ("Fecha y hora", ("fecha_cita", "hora_cita", "periodo_cita", "cirugia_hora_fin", "cirugia_periodo_fin")),
    ("Datos de la cita", ("estado", "virtual", "pagada", "cortesia", "observacion", "cirugia_detalle")),
)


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
        source = Empresa.objects.select_for_update().get(pk=source.pk)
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
    # Omitted legacy treatment/session metadata remains on the original model.
    form.detalles_agenda_activos = False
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
    return write_forms.form_schema(
        context.form, _SECTIONS, resource_id=resource_id,
        revision=revision, submission_key=submission,
    )


def options(request, field, q="", page=1, page_size=25, appointment_id=None):
    context = _context(request, appointment_id)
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
        data = write_forms.read_values(form, fields, allowed_names={name for _, names in _SECTIONS for name in names})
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
            saved, _ = _guardar_cita_formulario(
                notification_request, context.source, form, context.instance, defer_notifications=True,
            )
        except ValidationError:
            form.add_error(None, "No se pudo guardar la cita. Revisá la disponibilidad y las restricciones del paciente.")
            write_forms.validation_error(form)
        return saved.pk

    return mutations.execute(
        request, action, appointment_id, payload,
        authorize=lambda: _context(request, appointment_id, lock=True),
        revision=lambda context: _revision(request, context), save=save,
    )
