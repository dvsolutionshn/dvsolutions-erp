"""Existing appointment-linked controls, under the original Hospital policy.

The selected native company remains immutable. A central/mirror entry delegates
only to Hospital's existing control authorization, never to a same-named patient
or a satellite's permission. No GET creates programs, sessions or appointments.
"""

from copy import copy
from dataclasses import dataclass
from datetime import time

from django import forms
from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist, PermissionDenied
from django.db import connection
from django.forms.utils import ErrorDict
from django.http import Http404
from django.shortcuts import get_object_or_404

from clinica.mobile_controls import _secciones
from clinica.mobile_patients import permiso_pacientes_app
from clinica.models import Paciente
from core.access import interfaz_clinica_activa
from core.audit_context import audit_scope
from core.clinical_permissions import pacientes_solo_tarjetas
from core.models import Empresa
from core.read_only_permissions import rol_solo_lectura
from crm.mobile_appointment_controls import CONTROLES_CITA_APP, controles_cita_disponibles_app, _validar_cita
from crm.models import CitaCliente
from crm.views import (
    _agenda_solo_consulta, _agenda_ver_detalles_clinicos,
    _cita_pertenece_agenda_espejo, _conflicto_numero_sesion,
    _empresa_origen_agenda_mobile, _es_cita_camara_hiperbarica,
    _es_cita_terapia_postquirurgica, _guardar_control_cita_formularios,
)

from . import controls, mutations, queries, write_forms
from .auth import ALLOWED_COMPANIES
from .errors import APIError


KINDS = tuple(CONTROLES_CITA_APP)


def _config(kind):
    if kind not in KINDS:
        raise Http404("Este control ligado a una cita no está disponible.")
    return CONTROLES_CITA_APP[kind]


def _source(request, *, policy=True):
    selected, user = getattr(request, "empresa_erp", None), getattr(request, "user", None)
    if not (user and getattr(user, "is_authenticated", False)
            and getattr(user, "is_active", False) and not getattr(user, "retirado_control", False)
            and selected and selected.slug in ALLOWED_COMPANIES and selected.activa
            and interfaz_clinica_activa(selected)
            and user.puede_acceder_empresa(selected) and (user.is_superuser or selected.licencia_operativa)
            and not pacientes_solo_tarjetas(user, selected)):
        raise PermissionDenied("No tiene acceso a este control clínico.")
    source = _empresa_origen_agenda_mobile(selected)
    if selected.pk != source.pk and not queries.capabilities(user, selected)["agenda_read"]:
        raise PermissionDenied("No tiene permiso para consultar esta agenda compartida.")
    if selected.pk != source.pk and (_agenda_solo_consulta(user, selected)
            or not _agenda_ver_detalles_clinicos(user, selected, source)):
        raise PermissionDenied("La atención clínica no está habilitada en esta agenda compartida.")
    if not (source.slug == "hospital_mia" and source.activa and interfaz_clinica_activa(source)
            and user.puede_acceder_empresa(source) and (user.is_superuser or source.licencia_operativa)
            and source.tiene_modulo_activo("clinica_medica") and source.tiene_modulo_activo("agenda_citas")
            and not pacientes_solo_tarjetas(user, source)):
        raise PermissionDenied("El circuito original del control no está autorizado.")
    if policy:
        callback = getattr(request, "clinica_native_check_source", None)
        if not callable(callback) or callback(source) is not True:
            raise PermissionDenied("No se pudo validar el acceso al origen de este control.")
    return selected, source


def _access(request, source, kind):
    config = _config(kind)
    context = copy(request)
    context.empresa_erp = source
    available = {row["codigo"] for row in controles_cita_disponibles_app(context, source)}
    read = kind in available
    write = bool(read and getattr(settings, "CLINICA_NATIVE_WRITES_ENABLED", False)
        and all(not rol_solo_lectura(request.user, company, module)
                for company in (request.empresa_erp, source) for module in ("clinica", "agenda"))
        and permiso_pacientes_app(context, source, config["escribir"], "puede_pacientes"))
    return read, write


def permissions(request):
    try:
        _, source = _source(request, policy=False)
        access = {kind: _access(request, source, kind) for kind in KINDS}
    except (APIError, PermissionDenied, Http404, ObjectDoesNotExist, AttributeError):
        access = {kind: (False, False) for kind in KINDS}
    return {"linked_controls_read": any(row[0] for row in access.values()),
            "linked_control_write": any(row[1] for row in access.values()),
            **{f"linked_control_write_{kind}": value[1] for kind, value in access.items()}}


@dataclass
class _Context:
    selected: object
    source: object
    kind: str
    appointment: object
    patient: object
    program: object
    session: object
    program_form: object
    session_form: object
    form: object
    fixed: dict


def _context(request, patient_id, kind, session_id, *, write=False, lock=False):
    config = _config(kind)
    selected, source = _source(request)
    allowed = _access(request, source, kind)
    if not allowed[1 if write else 0]:
        raise PermissionDenied("No tiene permiso para esta acción del control ligado a una cita.")
    if lock:
        if not connection.in_atomic_block:
            raise RuntimeError("Linked control mutation requires an atomic boundary")
        source = Empresa.objects.select_for_update().get(pk=source.pk)
    patient_id = queries._positive_integer(patient_id, maximum=2**63 - 1)
    session_id = queries._positive_integer(session_id, maximum=2**63 - 1)
    if lock:
        # Legacy workflow and direct native controls also lock Patient first.
        # Their internal program/session order differs; serializing the same
        # patient before either row avoids introducing that lock inversion here.
        get_object_or_404(Paciente.objects.select_for_update().only("pk"), pk=patient_id, empresa=source)
    sessions = config["modelo_sesion"].objects.filter(empresa=source, paciente_id=patient_id, cita_id__isnull=False)
    session = get_object_or_404(sessions, pk=session_id)
    # Guard orphan/imported relationships before exposing even a display name.
    try:
        patient = session.paciente
        if patient.empresa_id != source.pk:
            raise PermissionDenied("La sesión contiene una relación no compatible.")
        programs = config["modelo_programa"].objects.filter(empresa=source, paciente=patient)
        if lock:
            programs = programs.select_for_update()
        program = get_object_or_404(programs, pk=session.programa_id)
        if lock:
            session = get_object_or_404(sessions.select_for_update(), pk=session_id)
            if session.programa_id != program.pk:
                raise APIError("revision_conflict", "El programa de la sesión cambió. Volvé a abrir el control.", 409)
        appointments = queries._appointments(source)
        if lock:
            # Related nullable joins cannot participate in a PostgreSQL FOR
            # UPDATE; lock the appointment row alone after the safe projection.
            eligible = appointments.filter(pk=session.cita_id).values("pk")
            appointment = get_object_or_404(CitaCliente.objects.select_for_update().filter(pk__in=eligible), pk=session.cita_id)
        else:
            appointment = get_object_or_404(appointments, pk=session.cita_id)
        _validar_cita(source, appointment)
    except ObjectDoesNotExist as error:
        raise PermissionDenied("La sesión contiene una relación no disponible.") from error
    if appointment.paciente_id != patient_id:
        raise PermissionDenied("La cita no corresponde a este paciente.")
    if selected.pk != source.pk and not _cita_pertenece_agenda_espejo(appointment, selected):
        raise Http404("La atención no está disponible en esta agenda compartida.")
    classifier = _es_cita_camara_hiperbarica if kind == "camara_hiperbarica" else _es_cita_terapia_postquirurgica
    if not classifier(appointment):
        raise PermissionDenied("La cita no corresponde a este control clínico.")
    controls._integrity(source, patient, kind)
    controls._session_shape(session, kind)
    fixed = {}
    number = appointment.sesion_servicio
    if number and (kind != "camara_hiperbarica" or 1 <= number <= 22):
        fixed["numero_sesion"] = number
    if kind == "terapias_postquirurgicas" and appointment.fase_servicio in {1, 2}:
        fixed["fase"] = appointment.fase_servicio
    program_form = config["form_programa"](instance=program)
    session_form = config["form_sesion"](instance=session, initial=fixed)
    form = forms.Form()
    form.fields = {**program_form.fields, **session_form.fields,
                  "accion": forms.ChoiceField(label="Guardar control", choices=(("borrador", "Guardar borrador"), ("finalizar", "Finalizar y bloquear")), initial="borrador")}
    form.initial = {**{name: program_form[name].value() for name in program_form.fields},
                    **{name: session_form[name].value() for name in session_form.fields}, "accion": "borrador"}
    # Fixed appointment metadata is display-only and can never be mass-assigned.
    for name in fixed:
        form.fields[name].disabled = True
    return _Context(selected, source, kind, appointment, patient, program, session, program_form, session_form, form, fixed)


def _scope(context):
    return {"patient_id": context.patient.pk, "kind": context.kind, "program_id": context.program.pk,
            "session_id": context.session.pk, "appointment_id": context.appointment.pk,
            "source_company_slug": context.source.slug}


def _revision(context):
    def values(row):
        return {field.attname: getattr(row, field.attname) for field in row._meta.concrete_fields}
    return mutations.fingerprint({"selected": context.selected.pk, "scope": _scope(context),
        "appointment": values(context.appointment), "program": values(context.program), "session": values(context.session)})


def descriptor(request, patient_id, kind, session_id):
    try:
        context = _context(request, patient_id, kind, session_id)
    except (PermissionDenied, Http404, ObjectDoesNotExist, ValueError):
        return None
    return {"scope": _scope(context), "can_edit": bool(_access(request, context.source, kind)[1] and not context.session.bloqueada),
            "source_company": {"slug": context.source.slug, "name": context.source.nombre,
                               "initial": context.source.nombre[:1].upper()}, "locked": context.session.bloqueada}


def by_appointment(request, appointment_id):
    try:
        selected, source = _source(request, policy=False)
    except PermissionDenied:
        return []
    readable = {kind for kind in KINDS if _access(request, source, kind)[0]}
    if not readable:
        return []
    selected, source = _source(request)
    appointment_id = queries._positive_integer(appointment_id, maximum=2**63 - 1)
    appointment = get_object_or_404(queries._appointments(source), pk=appointment_id)
    if selected.pk != source.pk and not _cita_pertenece_agenda_espejo(appointment, selected):
        raise Http404("La atención no está disponible en esta agenda compartida.")
    result = []
    for kind, config in CONTROLES_CITA_APP.items():
        if kind not in readable:
            continue
        session = config["modelo_sesion"].objects.filter(cita=appointment, empresa=source, paciente_id=appointment.paciente_id).first()
        if session is not None:
            item = descriptor(request, appointment.paciente_id, kind, session.pk)
            if item is not None:
                result.append(item)
    return result


def prepare(request, patient_id, kind, session_id):
    context = _context(request, patient_id, kind, session_id, write=True)
    if context.session.bloqueada:
        raise APIError("control_locked", "La sesión finalizada está bloqueada.", 409)
    revision, scope = _revision(context), _scope(context)
    key = mutations.issue(request, "linked_control_edit", context.session.pk, revision, scope=scope)
    sections = [(row["titulo"], [item["field"].name for item in row["campos"]])
                for form, is_program in ((context.program_form, True), (context.session_form, False))
                for row in _secciones(form, programa=is_program)]
    schema = write_forms.form_schema(context.form, [*sections, ("Acción", ["accion"])],
        resource_id=context.session.pk, revision=revision, submission_key=key)
    for section in schema["sections"]:
        for field in section["fields"]:
            value = context.form[field["name"]].value()
            if field["type"] == "time" and isinstance(value, time):
                field["value"] = value.strftime("%H:%M")
    schema.update({"scope": scope, "patient": {"id": context.patient.pk, "name": context.patient.nombre},
        "submit_confirmation": {"field": "accion", "value": "finalizar", "title": "Finalizar control con cita",
            "message": "La sesión finalizada quedará bloqueada. Si faltan datos y el formulario original lo permite, se guardará un borrador sin finalizar.", "confirm_label": "Finalizar sesión"}})
    return schema


def _errors(context, program_form, session_form):
    combined = forms.Form()
    combined.fields, combined.is_bound, combined.cleaned_data, combined._errors = context.form.fields, True, {}, ErrorDict()
    for original in (program_form, session_form):
        for name, messages in original.errors.items():
            for message in messages:
                combined.add_error(None if name == "__all__" else name, message)
    return write_forms.FormErrors(combined)


def _duplicate(context, form):
    return _conflicto_numero_sesion(_config(context.kind)["modelo_sesion"], context.program,
        (form.cleaned_data["numero_sesion"], form.cleaned_data.get("numero_sesion_adicional")), context.session,
        **({"fase": form.cleaned_data["fase"]} if context.kind == "terapias_postquirurgicas" else {}))


def submit(request, payload, patient_id, kind, session_id):
    initial = _context(request, patient_id, kind, session_id, write=True)
    scope = _scope(initial)

    def authorize():
        context = _context(request, patient_id, kind, session_id, write=True, lock=True)
        if _scope(context) != scope:
            raise APIError("revision_conflict", "La cita o el programa cambió. Volvé a abrir el control.", 409)
        return context

    def save(context, fields):
        if context.session.bloqueada:
            raise APIError("control_locked", "La sesión finalizada está bloqueada.", 409)
        data = write_forms.read_values(context.form, fields)
        for name, field in context.session_form.fields.items():
            if isinstance(field, forms.TimeField) and name not in fields:
                data[name] = getattr(context.session, name)
        for name, value in context.fixed.items():
            data[name] = str(value)
        finalize = data.get("accion") == "finalizar"
        if data.get("accion") not in {"borrador", "finalizar"}:
            raise APIError("invalid_request", "La acción del control no es válida.")
        config = _config(kind)
        program_form = config["form_programa"](data=data, instance=context.program)
        session_form = config["form_sesion"](data=data, instance=context.session, finalizar=finalize)
        valid_program, valid_session = program_form.is_valid(), session_form.is_valid()
        if valid_program and valid_session and _duplicate(context, session_form):
            session_form.add_error("numero_sesion_adicional", "Una de las sesiones seleccionadas ya está registrada en este programa.")
            valid_session = False
        error = None if valid_program and valid_session else _errors(context, program_form, session_form)
        outcome, save_form = ("finalized" if finalize else "draft"), session_form
        if error is not None:
            if not (finalize and valid_program):
                raise error
            draft = config["form_sesion"](data=data, instance=context.session, finalizar=False)
            if not draft.is_valid() or _duplicate(context, draft):
                raise error
            outcome, save_form = "draft_saved", draft
        with audit_scope(user=request.user, reason="Control ligado a cita desde aplicación clínica nativa"):
            _, saved = _guardar_control_cita_formularios(program_form, save_form, context.source,
                context.appointment, request.user, "finalizada" if outcome == "finalized" else "borrador",
                postquirurgica=kind == "terapias_postquirurgicas")
        result = {"id": saved.pk, "outcome": outcome}
        if error is not None:
            result.update({"field_errors": error.field_errors, "non_field_errors": error.non_field_errors})
        return result

    return mutations.execute(request, "linked_control_edit", initial.session.pk, payload,
        authorize=authorize, revision=_revision, save=save, scope=scope)
