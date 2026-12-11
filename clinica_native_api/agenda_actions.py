"""Dedicated agenda actions over the original permissions, forms and saves.

Action-only staff never acquires the general appointment editor. No HTML view,
catalog initializer, series, file, invoice or physical deletion is invoked.
"""

from copy import copy
from dataclasses import dataclass

from django import forms
from django.conf import settings
from django.contrib.messages.storage.base import BaseStorage
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection
from django.http import Http404
from django.shortcuts import get_object_or_404

from core.audit_context import audit_scope
from core.models import Empresa
from crm.mobile_rescheduling import ReagendarCitaAppForm
from crm.models import CitaCliente
from crm.views import (
    _cita_pertenece_agenda_espejo, _guardar_cancelacion_cita,
    _guardar_estado_cita, _guardar_reagendado_cita,
    _limitar_campos_especiales_cita, _permisos_accion_agenda,
    _sincronizar_cita_clinica,
)

from . import mutations, queries, write_forms
from .errors import APIError


ACTIONS = {"reschedule": "Reagendar cita", "state": "Cambiar estado",
           "cancel": "Cancelar cita", "marks": "Pago y cortesía"}
_CAPS = {"reschedule": "agenda_reschedule", "state": "agenda_state", "cancel": "agenda_cancel"}
_MarksForm = forms.modelform_factory(CitaCliente, fields=("pagada", "cortesia"))


class _StateForm(forms.Form):
    estado = forms.ChoiceField(label="Estado", choices=CitaCliente.ESTADO_CHOICES)


class _CancelForm(_StateForm):
    motivo = forms.CharField(label="Motivo (opcional)", required=False, max_length=16000,
                             widget=forms.Textarea)


@dataclass
class _Context:
    selected: Empresa
    source: Empresa
    instance: CitaCliente
    action: str
    form: forms.Form
    allowed: dict


def _scope(request):
    if not getattr(settings, "CLINICA_NATIVE_WRITES_ENABLED", False):
        raise APIError("native_writes_disabled", "El registro nativo todavía no está habilitado.", 503)
    selected = getattr(request, "empresa_erp", None)
    readable = copy(request)
    readable.method = "GET"
    source, readonly, _ = queries._agenda_scope(readable, selected)
    if readonly:
        raise PermissionDenied("Tu rol sólo puede consultar la agenda.")
    return selected, source


def _allowed(request, selected):
    actions = _permisos_accion_agenda(request.user, selected)
    form = _MarksForm()
    readonly = copy(request)
    readonly.method = "GET"
    _limitar_campos_especiales_cita(readonly, selected, form)
    return {"reschedule": bool(actions["reagendar"]), "state": bool(actions["estado"]),
            "cancel": bool(actions["cancelar"]), "paid": "pagada" in form.fields,
            "courtesy": "cortesia" in form.fields}


def permissions(request):
    denied = {name: False for name in (*_CAPS.values(), "agenda_mark_paid", "agenda_mark_courtesy")}
    try:
        selected, _ = _scope(request)
        allowed = _allowed(request, selected)
    except (APIError, PermissionDenied, Http404, ValueError, AttributeError):
        return denied
    return {**{cap: allowed[action] for action, cap in _CAPS.items()},
            "agenda_mark_paid": allowed["paid"], "agenda_mark_courtesy": allowed["courtesy"]}


def _context(request, appointment_id, action, *, lock=False):
    if action not in ACTIONS:
        raise ValueError("La acción de agenda no es válida.")
    selected, source = _scope(request)
    allowed = _allowed(request, selected)
    if not (allowed["paid"] or allowed["courtesy"] if action == "marks" else allowed[action]):
        raise PermissionDenied("Tu rol no tiene permiso para ejecutar esta acción.")
    pk = queries._positive_integer(appointment_id, maximum=2**63 - 1)
    if lock:
        if not connection.in_atomic_block:
            raise RuntimeError("Agenda action requires an atomic boundary")
        source = Empresa.objects.select_for_update().get(pk=source.pk)
        eligible = queries._appointments(source).filter(pk=pk).values("pk")
        instance = get_object_or_404(CitaCliente.objects.select_for_update().filter(
            empresa=source, pk__in=eligible), pk=pk)
    else:
        instance = get_object_or_404(queries._appointments(source), pk=pk)
    if selected.pk != source.pk and not _cita_pertenece_agenda_espejo(instance, selected):
        raise Http404("La cita no está disponible.")
    if action == "reschedule":
        form = ReagendarCitaAppForm(cita=instance)
    elif action == "marks":
        form = _MarksForm(instance=instance)
        if not allowed["paid"]:
            form.fields.pop("pagada")
        if not allowed["courtesy"]:
            form.fields.pop("cortesia")
    else:
        form = (_CancelForm if action == "cancel" else _StateForm)(initial={
            "estado": "cancelada" if action == "cancel" else instance.estado})
        if action == "cancel":
            form.fields["estado"].choices = [("cancelada", "Cancelada")]
        elif not allowed["cancel"] and instance.estado != "cancelada":
            form.fields["estado"].choices = [(value, label) for value, label in CitaCliente.ESTADO_CHOICES if value != "cancelada"]
    return _Context(selected, source, instance, action, form, allowed)


def descriptor(request, appointment_id):
    result = []
    for action, label in ACTIONS.items():
        try:
            _context(request, appointment_id, action)
        except (APIError, PermissionDenied, Http404, ValueError, AttributeError):
            continue
        result.append({"action": action, "label": label, "can_execute": True})
    return result


def _identity(context):
    return {"appointment_id": context.instance.pk, "action": context.action,
            "source_company_slug": context.source.slug}


def _revision(request, context):
    return mutations.fingerprint({"selected": context.selected.pk, "user": request.user.pk,
        "scope": _identity(context), "values": {
            field.attname: getattr(context.instance, field.attname)
            for field in context.instance._meta.concrete_fields}})


def prepare(request, appointment_id, action):
    context = _context(request, appointment_id, action)
    revision, scope = _revision(request, context), _identity(context)
    key = mutations.issue(request, "agenda_action", context.instance.pk, revision, scope=scope)
    schema = write_forms.form_schema(context.form, [(ACTIONS[action], list(context.form.fields))],
        resource_id=context.instance.pk, revision=revision, submission_key=key)
    schema["scope"] = scope
    if action == "cancel":
        schema["submit_confirmation"] = {"field": "estado", "value": "cancelada",
            "title": "Cancelar cita", "message": "La cita quedará cancelada y se conservará su historial. Se usará el aviso original cuando esté configurado.",
            "confirm_label": "Cancelar cita"}
    elif action == "state" and any(value == "cancelada" for value, _ in context.form.fields["estado"].choices):
        schema["submit_confirmation"] = {"field": "estado", "value": "cancelada", "title": "Cancelar cita",
            "message": "La cita quedará cancelada sin eliminar su registro.", "confirm_label": "Cambiar estado"}
    return schema


def submit(request, payload, appointment_id, action):
    initial = _context(request, appointment_id, action)
    identity = _identity(initial)

    def authorize():
        context = _context(request, appointment_id, action, lock=True)
        if _identity(context) != identity:
            raise APIError("revision_conflict", "El origen de la cita cambió. Volvé a cargarla.", 409)
        return context

    def save(context, fields):
        data = write_forms.read_values(context.form, fields)
        form = context.form
        if action == "reschedule":
            form = ReagendarCitaAppForm(data, cita=context.instance)
        elif action == "marks":
            form = _MarksForm(data=data, instance=context.instance)
            for name in ("pagada", "cortesia"):
                if name not in context.form.fields:
                    form.fields.pop(name)
        else:
            form.data, form.is_bound, form._errors = data, True, None
        if not form.is_valid():
            write_forms.validation_error(form)
        message_request = copy(request)
        message_request._messages = BaseStorage(message_request)
        with audit_scope(user=request.user, reason="Acción de agenda desde aplicación clínica nativa"):
            if action == "reschedule":
                _guardar_reagendado_cita(message_request, context.instance,
                    form.cleaned_data["nueva_fecha_hora"], nuevo_fin=form.cleaned_data["nueva_fecha_hora_fin"],
                    duracion_minutos=form.cleaned_data["duracion_minutos"], fin_anterior=form.fin_anterior,
                    atomic=True, defer_notifications=True)
            elif action == "cancel":
                _guardar_cancelacion_cita(message_request, context.instance,
                    form.cleaned_data["motivo"].strip(), defer_notifications=True)
            elif action == "state":
                estado = form.cleaned_data["estado"]
                if estado != context.instance.estado and estado == "cancelada" and not context.allowed["cancel"]:
                    raise PermissionDenied("Tu rol no tiene permiso para cancelar la cita.")
                _guardar_estado_cita(context.instance, estado, defer_notifications=True)
            else:
                try:
                    context.instance.validate_constraints()
                except ValidationError:
                    form.add_error(None, "Una cita de cortesía no puede marcarse también como pagada.")
                    write_forms.validation_error(form)
                context.instance.save(update_fields=list(context.form.fields))
                _sincronizar_cita_clinica(context.instance)
        return context.instance.pk

    return mutations.execute(request, "agenda_action", initial.instance.pk, payload,
        authorize=authorize, revision=lambda context: _revision(request, context), save=save, scope=identity)
