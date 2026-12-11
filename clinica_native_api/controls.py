"""Original direct camera/postoperative controls; no appointment reassignment.

Programs and sessions are saved together by the shared original helper. Linked
appointments retain their separate CRM editing policy: this adapter never
detaches, finalizes or autosaves them. No GET creates a program or session.
"""

from copy import copy
from dataclasses import dataclass
from datetime import date, datetime, time

from django import forms
from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist, PermissionDenied, ValidationError
from django.db.models import Q
from django.forms.utils import ErrorDict
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.utils import timezone

from clinica.mobile_controls import CONTROLES_APP, _campos_registro, _secciones
from clinica.mobile_patients import permiso_pacientes_app
from clinica.models import Paciente
from clinica.views import (
    _agregar_cupo_terapia_postquirurgica, _conflicto_control_especial,
    _guardar_control_especial_formularios,
)
from core.access import interfaz_clinica_activa
from core.audit_context import audit_scope
from core.clinical_permissions import LECTURAS_EXPEDIENTE_LIMITADO, pacientes_solo_tarjetas
from core.read_only_permissions import rol_solo_lectura
from crm.mobile_appointment_controls import controles_cita_disponibles_app, _validar_cita
from crm.models import CitaCliente
from crm.views import _es_cita_camara_hiperbarica, _es_cita_terapia_postquirurgica

from . import mutations, queries, write_forms
from .auth import ALLOWED_COMPANIES
from .errors import APIError
from .history_reads import _memoized_request


KINDS = tuple(CONTROLES_APP)


def _base(request):
    user, company = getattr(request, "user", None), getattr(request, "empresa_erp", None)
    return bool(user and getattr(user, "is_authenticated", False) and getattr(user, "is_active", False)
                and not getattr(user, "retirado_control", False) and company and company.slug in ALLOWED_COMPANIES
                and company.activa and interfaz_clinica_activa(company) and user.puede_acceder_empresa(company)
                and (user.is_superuser or company.licencia_operativa) and company.tiene_modulo_activo("clinica_medica")
                and not pacientes_solo_tarjetas(user, company))


def _kind(kind):
    if not isinstance(kind, str) or kind not in CONTROLES_APP:
        raise Http404("El control clínico no está disponible.")
    return CONTROLES_APP[kind]


def _access(request, kind):
    config = _kind(kind)
    if not _base(request):
        return False, False
    company = request.empresa_erp
    # Both original read paths: area consultation and the direct board (which
    # historically accepts the area's writing permission).
    read = bool(permiso_pacientes_app(request, company, LECTURAS_EXPEDIENTE_LIMITADO[kind], "puede_expediente_clinico")
                or permiso_pacientes_app(request, company, config[1], "puede_expediente_clinico"))
    write = bool(getattr(settings, "CLINICA_NATIVE_WRITES_ENABLED", False)
                 and not rol_solo_lectura(request.user, company, "clinica")
                 and permiso_pacientes_app(request, company, config[1], "puede_pacientes"))
    return read, write


def permissions(request):
    context = _memoized_request(request)
    allowed = {kind: _access(context, kind) for kind in KINDS}
    return {"controls_read": any(row[0] for row in allowed.values()),
            "control_write": any(row[1] for row in allowed.values()),
            **{f"controls_read_{kind}": row[0] for kind, row in allowed.items()},
            **{f"control_write_{kind}": row[1] for kind, row in allowed.items()}}


def can_open(request):
    return any(permissions(request).values())


def _patient(request, patient_id, kind, *, write=False, lock=False):
    context = request if write else _memoized_request(request)
    allowed = _access(context, kind)
    if not allowed[1 if write else 0]:
        raise PermissionDenied("No tiene permiso para esta acción del control clínico.")
    queryset = Paciente.objects.only("id", "empresa_id", "nombre")
    if lock:
        queryset = queryset.select_for_update()
    patient = get_object_or_404(queryset, pk=queries._positive_integer(patient_id, maximum=2**63 - 1), empresa=context.empresa_erp)
    return context, patient


def _id(value):
    return None if value is None else queries._positive_integer(value, maximum=2**63 - 1)


def _phase(kind, value):
    if kind == "camara_hiperbarica":
        if value not in (None, ""):
            raise ValueError("La cámara hiperbárica no tiene fases.")
        return None
    value = 1 if value is None or value == "" else queries._positive_integer(value, maximum=2)
    return value


def _integrity(company, patient, kind):
    _, _, Program, Session, *_ = _kind(kind)
    programs = Program.objects.filter(paciente_id=patient.pk)
    sessions = Session.objects.filter(paciente_id=patient.pk)
    own = programs.filter(empresa_id=company.pk).values("pk")
    appointments = CitaCliente.objects.filter(empresa_id=company.pk, paciente_id=patient.pk).values("pk")
    if (programs.exclude(empresa_id=company.pk).exists() or sessions.exclude(empresa_id=company.pk, programa_id__in=own).exists()
            or sessions.filter(cita_id__isnull=False).exclude(cita_id__in=appointments).exists()
            or Session.objects.filter(programa_id__in=own).exclude(empresa_id=company.pk, paciente_id=patient.pk).exists()):
        raise PermissionDenied("El control contiene una relación ajena o no disponible en este expediente.")


def _programs(company, patient, kind):
    return _kind(kind)[2].objects.filter(empresa=company, paciente=patient).order_by("-activo", "-fecha_creacion", "-pk")


def _text(value):
    if value is None:
        return ""
    if isinstance(value, datetime):
        return timezone.localtime(value).replace(tzinfo=None).isoformat(timespec="seconds")
    if isinstance(value, (date, time)):
        return value.isoformat()
    if isinstance(value, (str, int, float, bool)):
        return str(value)
    if isinstance(value, (list, tuple)) and all(isinstance(item, (str, int, float, bool)) for item in value):
        return " · ".join(str(item) for item in value)
    raise PermissionDenied("El control contiene una respuesta con estructura incompatible.")


def _session_shape(session, kind):
    if session is None:
        return
    for name in _kind(kind)[5].Meta.fields:
        field = session._meta.get_field(name)
        if field.get_internal_type() == "JSONField":
            value = getattr(session, name)
            if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
                raise PermissionDenied("El control contiene una selección con estructura incompatible.")


def _program_summary(program, kind):
    return {"id": program.pk, "kind": kind, "label": program.cirugia or CONTROLES_APP[kind][0],
            "active": program.activo, "enabled_sessions": max(30, program.sesiones_habilitadas) if kind == "terapias_postquirurgicas" else 22,
            "created_at": _text(program.fecha_creacion), "updated_at": _text(program.fecha_actualizacion)}


def _linked_readable(context, patient, kind, session):
    if not session.cita_id:
        return True
    allowed = {item["codigo"] for item in controles_cita_disponibles_app(context, context.empresa_erp)}
    if kind not in allowed:
        return False
    try:
        appointment = CitaCliente.objects.select_related("paciente", "servicio_clinico", "producto", "profesional_salud").get(
            pk=session.cita_id, empresa=context.empresa_erp, paciente=patient)
        if any(getattr(appointment, name + "_id") and getattr(appointment, name) is None
               for name in ("paciente", "servicio_clinico", "producto", "profesional_salud")):
            raise PermissionDenied("La atención vinculada contiene una relación no disponible.")
        _validar_cita(context.empresa_erp, appointment)
        classifier = _es_cita_camara_hiperbarica if kind == "camara_hiperbarica" else _es_cita_terapia_postquirurgica
        return bool(classifier(appointment))
    except ObjectDoesNotExist:
        raise PermissionDenied("La atención vinculada contiene una relación no disponible.")


def _session_summary(context, kind, session):
    return {"id": session.pk, "patient_id": session.paciente_id, "program_id": session.programa_id, "kind": kind,
            "phase": getattr(session, "fase", None), "number": session.numero_sesion,
            "additional_number": session.numero_sesion_adicional, "status": session.estado,
            "status_label": session.get_estado_display(), "locked": session.bloqueada,
            "appointment_linked": bool(session.cita_id),
            "can_edit": bool(_access(context, kind)[1] and not session.bloqueada and not session.cita_id),
            "occurred_at": _text(session.fecha_sesion)}


def listing(request, patient_id, kind, page=1, page_size=25):
    context, patient = _patient(request, patient_id, kind)
    _integrity(context.empresa_erp, patient, kind)
    _, page, page_size = queries._parameters("", page, page_size)
    queryset = _programs(context.empresa_erp, patient, kind)
    total, start = queryset.count(), (page - 1) * page_size
    programs = list(queryset[start:start + page_size + 1])
    write = _access(context, kind)[1]
    return {"data": {"patient": {"id": patient.pk, "name": patient.nombre}, "kind": kind, "label": _kind(kind)[0],
                     "can_register": write, "programs": [_program_summary(row, kind) for row in programs[:page_size]],
                     "linked_write_supported": False},
            "meta": {"page": page, "page_size": page_size, "total": total, "has_more": len(programs) > page_size,
                     "next_page": page + 1 if len(programs) > page_size else None}}


def board(request, patient_id, kind, program_id, phase=None, page=1, page_size=25):
    context, patient = _patient(request, patient_id, kind)
    _integrity(context.empresa_erp, patient, kind)
    program = get_object_or_404(_programs(context.empresa_erp, patient, kind), pk=_id(program_id))
    phase = _phase(kind, phase)
    _, page, page_size = queries._parameters("", page, page_size)
    enabled = max(30, program.sesiones_habilitadas) if kind == "terapias_postquirurgicas" else 22
    start, end = (page - 1) * page_size + 1, min(page * page_size, enabled)
    rows = _kind(kind)[3].objects.filter(programa=program, empresa=context.empresa_erp, paciente=patient)
    if phase is not None:
        rows = rows.filter(fase=phase)
    rows = rows.filter(Q(numero_sesion__range=(start, end)) | Q(numero_sesion_adicional__range=(start, end)))
    sessions = list(rows.order_by("numero_sesion", "pk")[:page_size + 1]) if start <= end else []
    if len(sessions) > page_size:
        raise PermissionDenied("El programa contiene números de sesión no compatibles.")
    by_number = {}
    for session in sessions:
        for number in (session.numero_sesion, session.numero_sesion_adicional):
            if number and start <= number <= end:
                if number in by_number:
                    raise PermissionDenied("El programa contiene números de sesión no compatibles.")
                by_number[number] = session
    write = _access(context, kind)[1]
    fields = [{"label": str(field.label or name), "value": _text(getattr(program, name))}
              for name, field in _kind(kind)[4].base_fields.items() if getattr(program, name) not in (None, "")]
    return {"data": {"patient": {"id": patient.pk, "name": patient.nombre}, "kind": kind, "program": _program_summary(program, kind),
                     "phase": phase, "phases": [{"number": n, "label": label} for n, label in _kind(kind)[3].FASE_CHOICES] if phase else [],
                     "can_register": write, "can_add_slot": bool(write and phase), "linked_write_supported": False,
                     "sections": [{"title": "Datos del programa", "fields": fields}] if fields else [],
                     "slots": [{"number": number, "session_id": by_number[number].pk if number in by_number else None,
                                "locked": by_number[number].bloqueada if number in by_number else False,
                                "appointment_linked": bool(by_number[number].cita_id) if number in by_number else False,
                                "can_edit": bool(write and (number not in by_number or not by_number[number].bloqueada and not by_number[number].cita_id))}
                               for number in range(start, end + 1)],
                     "sessions": [_session_summary(context, kind, session) for session in sessions]},
            "meta": {"page": page, "page_size": page_size, "total": enabled, "has_more": end < enabled,
                     "next_page": page + 1 if end < enabled else None}}


def detail(request, patient_id, kind, session_id):
    context, patient = _patient(request, patient_id, kind)
    _integrity(context.empresa_erp, patient, kind)
    session = get_object_or_404(_kind(kind)[3], pk=_id(session_id), empresa=context.empresa_erp, paciente=patient)
    _session_shape(session, kind)
    result = _session_summary(context, kind, session)
    visible = _linked_readable(context, patient, kind, session)
    result["sections"] = [{"title": "Control registrado", "fields": [
        {"label": str(row["label"]), "value": _text(row["value"])} for row in _campos_registro(session, kind)
    ]}] if visible else []
    result["linked_notice"] = "La atención vinculada conserva su circuito de agenda; no se modifica desde este formulario." if session.cita_id else ""
    return result


@dataclass
class _Context:
    patient: object
    kind: str
    program: object
    session: object
    phase: int | None
    number: int | None
    program_form: object
    session_form: object
    form: object


def _context(request, patient_id, kind, program_id=None, session_id=None, phase=None, number=None, *, lock=False, resolve_default=True):
    _, patient = _patient(request, patient_id, kind, write=True, lock=lock)
    _integrity(request.empresa_erp, patient, kind)
    config = _kind(kind)
    program_id, session_id, phase, number = _id(program_id), _id(session_id), _phase(kind, phase), _id(number)
    programs = _programs(request.empresa_erp, patient, kind)
    if lock:
        programs = programs.select_for_update()
    program = get_object_or_404(programs, pk=program_id) if program_id else programs.first() if resolve_default else None
    sessions = config[3].objects.filter(empresa=request.empresa_erp, paciente=patient)
    if lock:
        sessions = sessions.select_for_update()
    session = get_object_or_404(sessions, pk=session_id) if session_id else None
    if session:
        if program_id and session.programa_id != program_id:
            raise PermissionDenied("La sesión no pertenece al programa seleccionado.")
        if program is None or program.pk != session.programa_id:
            program = get_object_or_404(programs, pk=session.programa_id)
        if resolve_default:
            phase = getattr(session, "fase", None)
            number = session.numero_sesion
    if session and session.cita_id:
        raise APIError("linked_control_read_only", "Esta atención conserva su circuito de agenda; su registro nativo desde citas es una etapa separada.", 409)
    _session_shape(session, kind)
    program_form = config[4](instance=program)
    initial = {"numero_sesion": number} if number else {}
    if phase is not None:
        initial["fase"] = phase
    session_form = config[5](instance=session, initial=initial, bloqueada=bool(session and session.bloqueada))
    form = forms.Form()
    form.fields = {**program_form.fields, **session_form.fields,
                   "accion": forms.ChoiceField(label="Guardar control", choices=(("borrador", "Guardar borrador"), ("finalizar", "Finalizar y bloquear")), initial="borrador")}
    form.initial = {**{name: program_form[name].value() for name in program_form.fields},
                    **{name: session_form[name].value() for name in session_form.fields}, "accion": "borrador"}
    return _Context(patient, kind, program, session, phase, number, program_form, session_form, form)


def _scope(context):
    return {"patient_id": context.patient.pk, "kind": context.kind, "program_id": getattr(context.program, "pk", None),
            "session_id": getattr(context.session, "pk", None), "phase": context.phase, "number": context.number}


def _revision(context):
    def values(record):
        return None if record is None else {field.name: field.value_from_object(record) for field in record._meta.concrete_fields}
    # A new-program intent must go stale if another client created one first.
    # Receipts are confirmed before this revision check, so exact replay still
    # works after its own program/session creation.
    latest = None if context.program else _kind(context.kind)[2].objects.filter(
        empresa_id=context.patient.empresa_id, paciente=context.patient).order_by("-activo", "-fecha_creacion", "-pk").values_list("pk", flat=True).first()
    return mutations.fingerprint({"scope": _scope(context), "program": values(context.program), "session": values(context.session), "latest_program": latest})


def prepare(request, patient_id, kind, program_id=None, session_id=None, phase=None, number=None):
    context = _context(request, patient_id, kind, program_id, session_id, phase, number)
    if context.session and context.session.bloqueada:
        raise APIError("control_locked", "La sesión finalizada está bloqueada.", 409)
    revision, scope = _revision(context), _scope(context)
    key = mutations.issue(request, "control_session_save", context.patient.pk, revision, scope=scope)
    sections = [(row["titulo"], [item["field"].name for item in row["campos"]])
                for form, is_program in ((context.program_form, True), (context.session_form, False))
                for row in _secciones(form, programa=is_program)]
    schema = write_forms.form_schema(context.form, [*sections, ("Acción", ["accion"])],
        resource_id=getattr(context.session, "pk", None), revision=revision, submission_key=key)
    # The original session widgets and input_formats use minute precision.
    for section in schema["sections"]:
        for field in section["fields"]:
            value = context.form[field["name"]].value()
            if field["type"] == "time" and isinstance(value, time):
                field["value"] = value.strftime("%H:%M")
    schema.update({"scope": scope, "patient": {"id": context.patient.pk, "name": context.patient.nombre},
                   "submit_confirmation": {"field": "accion", "value": "finalizar", "title": "Finalizar control",
                       "message": "La sesión finalizada quedará bloqueada. Confirmá que la información y firmas originales están completas.", "confirm_label": "Finalizar sesión"}})
    return schema


def submit(request, payload, patient_id, kind, program_id=None, session_id=None, phase=None, number=None):
    initial = _context(request, patient_id, kind, program_id, session_id, phase, number, resolve_default=False)
    scope = _scope(initial)

    def authorize():
        return _context(request, patient_id, kind, scope["program_id"], scope["session_id"], scope["phase"], scope["number"], lock=True, resolve_default=False)

    def save(context, fields):
        if context.session and context.session.bloqueada:
            raise APIError("control_locked", "La sesión finalizada está bloqueada.", 409)
        data = write_forms.read_values(context.form, fields)
        # Preserve an omitted existing time object directly. Serializing it to
        # HH:MM:SS would not satisfy the original form's HH:MM input_formats.
        for name, field in context.session_form.fields.items():
            if isinstance(field, forms.TimeField) and name not in fields and context.session:
                data[name] = getattr(context.session, name)
        finalize = data.get("accion") == "finalizar"
        if data.get("accion") not in {"borrador", "finalizar"}:
            raise APIError("invalid_request", "La acción del control no es válida.")
        program_form = _kind(kind)[4](data=data, instance=context.program)
        session_form = _kind(kind)[5](data=data, instance=context.session, finalizar=finalize)
        valid_program, valid_session = program_form.is_valid(), session_form.is_valid()
        conflict = _conflicto_control_especial(_kind(kind)[3], context.program,
            (session_form.cleaned_data.get("numero_sesion"), session_form.cleaned_data.get("numero_sesion_adicional")),
            context.session, fase=session_form.cleaned_data.get("fase") if kind == "terapias_postquirurgicas" else None) if valid_session else None
        if conflict:
            session_form.add_error("numero_sesion_adicional", "Una de las sesiones seleccionadas ya está registrada en este programa.")
        if not valid_program or not valid_session or conflict:
            errors = forms.Form()
            errors.fields = context.form.fields
            errors.is_bound = True
            errors.cleaned_data = {}
            errors._errors = ErrorDict()
            for original in (program_form, session_form):
                for name, messages in original.errors.items():
                    for message in messages:
                        errors.add_error(None if name == "__all__" else name, message)
            write_forms.validation_error(errors)
        with audit_scope(user=request.user, reason="Control directo desde aplicación clínica nativa"):
            _, session = _guardar_control_especial_formularios(program_form, session_form, request.empresa_erp,
                context.patient, kind, request.user, finalizar=finalize)
        return session.pk

    return mutations.execute(request, "control_session_save", initial.patient.pk, payload,
        authorize=authorize, revision=_revision, save=save, scope=scope)


def _slot_context(request, patient_id, kind, program_id, *, lock=False):
    if kind != "terapias_postquirurgicas":
        raise Http404("Este programa no admite añadir cupos.")
    context = _context(request, patient_id, kind, program_id, lock=lock, resolve_default=False)
    if context.program is None:
        raise Http404("Seleccione un programa postquirúrgico existente.")
    return context


def prepare_slot(request, patient_id, kind, program_id):
    context = _slot_context(request, patient_id, kind, program_id)
    scope = {"patient_id": context.patient.pk, "kind": kind, "program_id": context.program.pk}
    revision = _revision(context)
    key = mutations.issue(request, "control_slot_add", context.patient.pk, revision, scope=scope)
    form = forms.Form()
    form.fields["confirmar"] = forms.BooleanField(label="Confirmo habilitar una sesión adicional", required=True, initial=False)
    schema = write_forms.form_schema(form, [("Habilitar cupo", ["confirmar"])], resource_id=context.program.pk,
                                    revision=revision, submission_key=key)
    schema.update({"scope": scope, "patient": {"id": context.patient.pk, "name": context.patient.nombre},
        "submit_confirmation": {"field": "confirmar", "value": True, "title": "Habilitar una sesión adicional",
            "message": "Se aumenta en uno el número de sesiones disponibles para este programa. No se crea ni se finaliza una atención.",
            "confirm_label": "Habilitar una sesión"}})
    return schema


def submit_slot(request, payload, patient_id, kind, program_id):
    initial = _slot_context(request, patient_id, kind, program_id)
    scope = {"patient_id": initial.patient.pk, "kind": kind, "program_id": initial.program.pk}

    def save(context, fields):
        if fields != {"confirmar": True}:
            raise APIError("invalid_request", "Confirme la habilitación de un único cupo.")
        with audit_scope(user=request.user, reason="Cupo postquirúrgico desde aplicación clínica nativa"):
            program = _agregar_cupo_terapia_postquirurgica(request.empresa_erp, context.patient, context.program.pk, request.user)
        return program.pk

    return mutations.execute(request, "control_slot_add", initial.patient.pk, payload,
        authorize=lambda: _slot_context(request, patient_id, kind, program_id, lock=True),
        revision=_revision, save=save, scope=scope)
