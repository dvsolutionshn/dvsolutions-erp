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
from django.http import Http404, QueryDict
from django.shortcuts import get_object_or_404
from django.utils import timezone

from clinica.mobile_controls import _secciones
from clinica.mobile_patients import permiso_pacientes_app
from clinica.models import Paciente
from core.access import interfaz_clinica_activa
from core.audit_context import audit_scope
from core.clinical_permissions import pacientes_solo_tarjetas
from core.models import Empresa, RegistroAuditoria
from core.read_only_permissions import rol_solo_lectura
from crm.mobile_appointment_controls import (
    CONTROLES_CITA_APP, controles_cita_disponibles_app, _validar_cita,
    _validar_programa, _citas_dia_validadas,
)
from crm.models import CitaCliente
from crm.views import (
    _agenda_solo_consulta, _agenda_ver_detalles_clinicos,
    _cita_pertenece_agenda_espejo, _conflicto_numero_sesion,
    _empresa_origen_agenda_mobile, _es_cita_camara_hiperbarica,
    _es_cita_terapia_postquirurgica, _guardar_control_cita_formularios,
    _contexto_control_camara_hyperbarica, _contexto_terapias_postquirurgicas,
)

from . import controls, mutations, product_writes, queries, write_forms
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
            **{f"linked_control_read_{kind}": value[0] for kind, value in access.items()},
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
        # PostgreSQL NO KEY UPDATE allows FK KEY SHARE from the original
        # Patient-first direct saver, avoiding an Empresa -> Patient / Patient
        # -> Empresa cycle. SQLite tests verify intent, not PG interleavings.
        source = Empresa.objects.select_for_update(no_key=True).get(pk=source.pk)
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
    if context.program is None:
        return None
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

    return mutations.execute(request, "linked_control_edit", initial.session.pk, payload,
        authorize=authorize, revision=_revision, save=lambda context, fields: _save_context(request, context, fields), scope=scope)


def _save_context(request, context, fields):
    if context.session and context.session.bloqueada:
        raise APIError("control_locked", "La sesión finalizada está bloqueada.", 409)
    data = write_forms.read_values(context.form, fields)
    for name, field in context.session_form.fields.items():
        if isinstance(field, forms.TimeField) and name not in fields and context.session:
            data[name] = getattr(context.session, name)
    for name, value in context.fixed.items():
        data[name] = str(value)
    finalize = data.get("accion") == "finalizar"
    if data.get("accion") not in {"borrador", "finalizar"}:
        raise APIError("invalid_request", "La acción del control no es válida.")
    config = _config(context.kind)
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
            postquirurgica=context.kind == "terapias_postquirurgicas")
        if context.session is None:
            # Native first registration requires this technical audit in the
            # same mutation transaction, independent of best-effort signals.
            RegistroAuditoria.objects.create(empresa=context.source, usuario=request.user, accion="crear",
                modulo="Clinica", app_label="crm", modelo=config["modelo_sesion"]._meta.model_name,
                objeto_id=str(saved.pk), objeto_representacion="Primer control con cita",
                motivo="Primer control con cita desde aplicación clínica nativa",
                cambios={"native_linked_control_create": {"anterior": None, "nuevo": {
                    "appointment_id": context.appointment.pk, "patient_id": context.patient.pk,
                    "program_id": saved.programa_id, "session_id": saved.pk,
                    "kind": context.kind, "outcome": outcome}}})
    result = {"id": saved.pk, "outcome": outcome}
    if error is not None:
        result.update({"field_errors": error.field_errors, "non_field_errors": error.non_field_errors})
    return result


def _appointment_context(request, appointment_id, kind, *, write=False, lock=False):
    """Original appointment control context; pure reads unless explicitly saved."""
    config = _config(kind)
    selected, source = _source(request)
    if not _access(request, source, kind)[1 if write else 0]:
        raise PermissionDenied("No tiene permiso para esta atención ligada a una cita.")
    appointment_id = queries._positive_integer(appointment_id, maximum=2**63 - 1)
    if lock:
        if not connection.in_atomic_block:
            raise RuntimeError("Linked control creation requires an atomic boundary")
        # Same FK-compatible lock mode as the existing linked editor above.
        source = Empresa.objects.select_for_update(no_key=True).get(pk=source.pk)
    appointment = get_object_or_404(queries._appointments(source), pk=appointment_id)
    _validar_cita(source, appointment)
    patient = get_object_or_404(Paciente, pk=appointment.paciente_id, empresa=source)
    if lock:
        patient = get_object_or_404(Paciente.objects.select_for_update(), pk=patient.pk, empresa=source)
        appointment = get_object_or_404(CitaCliente.objects.select_for_update(), pk=appointment_id, empresa=source)
        _validar_cita(source, appointment)
        if appointment.paciente_id != patient.pk:
            raise APIError("revision_conflict", "El paciente de la cita cambió. Volvé a abrir el control.", 409)
    if selected.pk != source.pk and not _cita_pertenece_agenda_espejo(appointment, selected):
        raise Http404("La atención no está disponible en esta agenda compartida.")
    classifier = _es_cita_camara_hiperbarica if kind == "camara_hiperbarica" else _es_cita_terapia_postquirurgica
    if not classifier(appointment):
        raise PermissionDenied("La cita no corresponde a este control clínico.")
    controls._integrity(source, patient, kind)
    session = config["modelo_sesion"].objects.filter(cita=appointment).first()
    if session:
        if session.empresa_id != source.pk or session.paciente_id != patient.pk:
            raise PermissionDenied("La sesión no pertenece a esta cita y paciente.")
        return _context(request, patient.pk, kind, session.pk, write=write, lock=lock)
    date = timezone.localtime(appointment.fecha_hora).date()
    # The original control pages validate their complete selected-day context
    # before rendering/saving; do not let an imported foreign relation leak.
    _citas_dia_validadas(source, date)
    adapter = copy(request)
    adapter.GET = QueryDict("")
    original_context = (_contexto_control_camara_hyperbarica if kind == "camara_hiperbarica"
        else _contexto_terapias_postquirurgicas)(source, adapter, date, cita_control_id=appointment.pk)
    program = original_context[config["programa"]]
    _validar_programa(source, patient, program, config["modelo_sesion"])
    if lock and program is not None:
        program = get_object_or_404(config["modelo_programa"].objects.select_for_update(),
            pk=program.pk, empresa=source, paciente=patient, activo=True)
    program_form = config["form_programa"](instance=program)
    session_form = original_context[f"{config['sesion']}_form"]
    fixed = {}
    if original_context.get("numero_sesion_desde_cita"):
        fixed["numero_sesion"] = original_context["numero_sesion_desde_cita"]
    if kind == "terapias_postquirurgicas" and appointment.fase_servicio in {1, 2}:
        fixed["fase"] = appointment.fase_servicio
    form = forms.Form()
    form.fields = {**program_form.fields, **session_form.fields,
        "accion": forms.ChoiceField(label="Guardar control", choices=(("borrador", "Guardar borrador"),
            ("finalizar", "Finalizar y bloquear")), initial="borrador")}
    form.initial = {**{name: program_form[name].value() for name in program_form.fields},
        **{name: session_form[name].value() for name in session_form.fields}, "accion": "borrador"}
    for name in fixed:
        form.fields[name].disabled = True
    return _Context(selected, source, kind, appointment, patient, program, None,
        program_form, session_form, form, fixed)


def _create_scope(context):
    # Original active-program choice belongs to the revision, not mutable
    # routing metadata. These nulls remain stable after a successful first save.
    return {"patient_id": context.patient.pk, "kind": context.kind, "program_id": None,
        "session_id": None, "appointment_id": context.appointment.pk, "source_company_slug": context.source.slug}


def _create_revision(context):
    def values(row):
        return None if row is None else {field.attname: getattr(row, field.attname) for field in row._meta.concrete_fields}
    return mutations.fingerprint({"selected": context.selected.pk, "scope": _create_scope(context),
        "appointment": values(context.appointment), "program": values(context.program),
        "session": values(context.session),
        "sessions": product_writes._digest(_config(context.kind)["modelo_sesion"].objects.filter(
            empresa=context.source, paciente=context.patient))})


def prepare_create(request, appointment_id, kind):
    context = _appointment_context(request, appointment_id, kind, write=True)
    if context.session is not None:
        raise APIError("linked_control_exists", "La cita ya tiene una sesión. Abrí su control existente.", 409)
    revision = _create_revision(context)
    key = mutations.issue(request, "linked_control_create", context.appointment.pk, revision, scope=_create_scope(context))
    sections = [(row["titulo"], [item["field"].name for item in row["campos"]])
        for form, is_program in ((context.program_form, True), (context.session_form, False))
        for row in _secciones(form, programa=is_program)]
    schema = write_forms.form_schema(context.form, [*sections, ("Acción", ["accion"])],
        resource_id=context.appointment.pk, revision=revision, submission_key=key)
    schema.update(scope=_create_scope(context), patient={"id": context.patient.pk, "name": context.patient.nombre},
        source_company=_source_shape(context), submit_confirmation={"field": "accion", "value": "finalizar",
            "title": "Finalizar control con cita", "message": "La sesión finalizada quedará bloqueada. Si faltan datos y el formulario original lo permite, se guardará un borrador sin finalizar.",
            "confirm_label": "Finalizar sesión"})
    return schema


def submit_create(request, appointment_id, kind, payload):
    initial = _appointment_context(request, appointment_id, kind, write=True)
    scope = _create_scope(initial)
    def authorize(replay=False):
        context = _appointment_context(request, appointment_id, kind, write=True, lock=True)
        if _create_scope(context) != scope:
            raise APIError("revision_conflict", "La cita o su paciente cambió. Volvé a abrir el control.", 409)
        if context.session is not None and not replay:
            raise APIError("linked_control_exists", "La cita ya tiene una sesión. Abrí su control existente.", 409)
        return context
    result = mutations.execute(request, "linked_control_create", initial.appointment.pk, payload,
        authorize=authorize, revision=_create_revision,
        save=lambda context, fields: _save_context(request, context, fields), scope=scope)
    linked = descriptor(request, initial.patient.pk, kind, result["id"])
    if linked is not None and linked["scope"]["appointment_id"] != initial.appointment.pk:
        linked = None
    return {**result, "linked_control": linked}


def _source_shape(context):
    return {"slug": context.source.slug, "name": context.source.nombre, "initial": context.source.nombre[:1].upper()}


def _action(context, request):
    return {"kind": context.kind, "label": _config(context.kind)["nombre"], "appointment_id": context.appointment.pk,
        "source_company": _source_shape(context), "can_create": bool(context.session is None and
            _access(request, context.source, context.kind)[1]), "can_read": True,
        "locked": bool(context.session and context.session.bloqueada), "scope": _create_scope(context)}


def by_appointment_actions(request, appointment_id):
    result = []
    for kind in KINDS:
        try:
            context = _appointment_context(request, appointment_id, kind)
        except (PermissionDenied, Http404, ObjectDoesNotExist, ValueError):
            continue
        result.append(_action(context, request))
    return result


def detail(request, appointment_id, kind):
    context = _appointment_context(request, appointment_id, kind)
    config = _config(kind)
    sections = []
    if context.program:
        fields = [{"label": str(field.label or name), "value": controls._text(getattr(context.program, name))}
            for name, field in config["form_programa"].base_fields.items()
            if getattr(context.program, name) not in (None, "")]
        if fields:
            sections.append({"title": "Datos del programa", "fields": fields})
    if context.session:
        fields = [{"label": str(row["label"]), "value": controls._text(row["value"])}
            for row in controls._campos_registro(context.session, kind)]
        sections.append({"title": "Control registrado", "fields": fields})
    action = _action(context, request)
    return {"id": context.appointment.pk, "kind": kind, "patient_id": context.patient.pk,
        "source_company": _source_shape(context), "sections": sections, "can_create": action["can_create"],
        "locked": action["locked"], "linked_control": descriptor(request, context.patient.pk, kind, context.session.pk)
            if context.session else None}


def listing(request, kind, *, date=None, q="", page=1, page_size=25):
    """Original type/day discovery without general-calendar privileges.

    Stream only minimal appointment/contact labels off-page; never build an
    off-page clinical form, session body or complete medical patient record.
    """
    config = _config(kind)
    selected, source = _source(request)
    if not _access(request, source, kind)[0]:
        raise PermissionDenied("No tiene permiso para consultar estos controles clínicos.")
    date = queries._date(date)
    q, page, page_size = queries._parameters(q, page, page_size)
    classifier = _es_cita_camara_hiperbarica if kind == "camara_hiperbarica" else _es_cita_terapia_postquirurgica
    rows = CitaCliente.objects.filter(empresa=source, fecha_hora__date=date, paciente__isnull=False).select_related(
        "paciente", "servicio_clinico", "producto", "profesional_salud").only(
        "id", "empresa_id", "paciente_id", "paciente__empresa_id", "paciente__nombre",
        "servicio_clinico_id", "servicio_clinico__empresa_id", "servicio_clinico__nombre",
        "producto_id", "producto__empresa_id", "producto__nombre", "profesional_salud_id",
        "profesional_salud__empresa_id", "profesional_salud__nombre", "fecha_hora", "titulo",
        "sesion_servicio", "fase_servicio", "opcion_servicio", "responsable").order_by("fecha_hora", "pk")
    total, start, chosen = 0, (page - 1) * page_size, []
    for appointment in rows.iterator(chunk_size=200):
        _validar_cita(source, appointment)
        if not classifier(appointment) or selected.pk != source.pk and not _cita_pertenece_agenda_espejo(appointment, selected):
            continue
        if q and any(term.casefold() not in appointment.paciente.nombre.casefold() for term in q.split()):
            continue
        if start <= total < start + page_size:
            chosen.append(appointment)
        total += 1
    items = []
    for appointment in chosen:
        patient = appointment.paciente
        controls._integrity(source, patient, kind)
        session = config["modelo_sesion"].objects.filter(cita=appointment).select_related("programa").first()
        if session is not None and (session.empresa_id != source.pk or session.paciente_id != patient.pk):
            raise PermissionDenied("La sesión no corresponde a esta cita y paciente.")
        program = session.programa if session else None
        _validar_programa(source, patient, program, config["modelo_sesion"])
        context = _Context(selected, source, kind, appointment, patient, program, session, None, None, None, {})
        items.append({"appointment_id": appointment.pk, "patient_id": patient.pk, "patient_name": patient.nombre,
            "time": timezone.localtime(appointment.fecha_hora).replace(tzinfo=None).isoformat(),
            "control_action": _action(context, request)})
    return {"data": {"kind": kind, "label": config["nombre"],
        "source_company": {"slug": source.slug, "name": source.nombre, "initial": source.nombre[:1].upper()},
        "date": date.isoformat(), "items": items},
        "meta": {"page": page, "page_size": page_size, "total": total,
            "has_more": start + page_size < total, "next_page": page + 1 if start + page_size < total else None}}
