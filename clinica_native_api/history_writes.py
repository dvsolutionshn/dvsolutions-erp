"""Native specialty notes over the original form and shared clinical save.

Structured answers remain Choice/MultipleChoice fields, never a raw JSON editor.
No board, therapy session, upload, deletion, public link or browser workflow is
created here. Permissions remain the existing area/company rules.
"""

from dataclasses import dataclass

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection
from django.db.models import Q
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.utils import timezone

from clinica.forms import HistoriaClinicaEspecialidadForm
from clinica.mobile_histories import permiso_historia_app
from clinica.mobile_patients import permiso_pacientes_app
from clinica.models import HistoriaClinicaEspecialidad, Paciente, ProfesionalSalud
from clinica.views import _guardar_historia_formulario, _puede_historia_tipo
from core.access import interfaz_clinica_activa
from core.clinical_permissions import (
    EMPRESAS_CLINICAS_CON_ROLES, historial_paciente_limitado, pacientes_solo_tarjetas, rol_clinico_v2,
)
from core.read_only_permissions import rol_solo_lectura
from facturacion.models import Cliente

from . import mutations, queries, write_forms
from .errors import APIError


CREATE_TYPES = frozenset({
    "capilar", "cirugia_plastica", "medicina_estetica", "enfermeria", "terapias",
    "camara_hiperbarica", "terapias_postquirurgicas",
})
EDIT_TYPES = CREATE_TYPES | {"evaluacion_integral", "tricopigmentacion"}
_PRIVATE_FOLLOWUPS = frozenset({"camara_hiperbarica", "terapias_postquirurgicas"})


def _base_access(request):
    company = getattr(request, "empresa_erp", None)
    user = getattr(request, "user", None)
    return bool(
        getattr(settings, "CLINICA_NATIVE_WRITES_ENABLED", False)
        and company and company.slug in EMPRESAS_CLINICAS_CON_ROLES
        and company.activa and interfaz_clinica_activa(company)
        and company.tiene_modulo_activo("clinica_medica")
        and user and user.is_authenticated and user.is_active
        and not getattr(user, "retirado_control", False)
        and user.puede_acceder_empresa(company)
        and (user.is_superuser or company.licencia_operativa)
        and not pacientes_solo_tarjetas(user, company)
        and not rol_solo_lectura(user, company, "clinica")
    )


def can_create(request, kind):
    if not isinstance(kind, str) or kind not in CREATE_TYPES or not _base_access(request):
        return False
    company, user = request.empresa_erp, request.user
    if kind in _PRIVATE_FOLLOWUPS and historial_paciente_limitado(user, company):
        return False
    return bool(_puede_historia_tipo(user, company, kind, crear=True)
                and permiso_historia_app(request, company, kind))


def _can_edit(request, patient, note, *, allow_locked=False):
    if not _base_access(request):
        return False
    company, user = request.empresa_erp, request.user
    if (patient.empresa_id != company.pk or note.empresa_id != company.pk
            or note.paciente_id != patient.pk or note.tipo not in EDIT_TYPES
            or (note.bloqueada and not allow_locked)):
        return False
    limited = historial_paciente_limitado(user, company)
    if limited and (note.tipo in _PRIVATE_FOLLOWUPS or note.tipo == "terapias" and (
        note.historia_enfermedad_actual or isinstance(note.datos_especialidad, dict)
        and note.datos_especialidad.get("_plan_compartido")
    )):
        return False
    if limited and note.tipo == "enfermeria":
        return bool(all(user.tiene_permiso_erp(name, company) for name in (
            "puede_ver_enfermeria", "puede_escribir_enfermeria",
        )) and permiso_pacientes_app(request, company, "puede_escribir_enfermeria", "puede_expediente_clinico"))
    if limited and not rol_clinico_v2(user, company) and not user.tiene_permiso_erp("puede_editar_historia_clinica", company):
        return False
    return bool(_puede_historia_tipo(user, company, note.tipo, editar=True)
                and permiso_historia_app(request, company, note.tipo, editar=True))


def can_edit(request, patient, note):
    """Area/state predicate over already scoped/eager-loaded objects; no Form."""
    return _can_edit(request, patient, note)


def permissions(request):
    return {"clinical_note_create": any(can_create(request, kind) for kind in CREATE_TYPES)}


@dataclass
class _Context:
    company: object
    patient: Paciente
    kind: str
    note: HistoriaClinicaEspecialidad | None
    form: HistoriaClinicaEspecialidadForm
    sections: list
    names: set


def _form(request, patient, kind, note=None, *, data=None):
    kwargs = {}
    if note is not None:
        kwargs.update(
            puede_editar_respuestas_base=_puede_historia_tipo(request.user, request.empresa_erp, kind, editar=True),
            puede_ver_respuestas_base=_puede_historia_tipo(request.user, request.empresa_erp, kind),
        )
    initial = {}
    if note is None:
        initial["fecha_atencion"] = timezone.localtime().strftime("%Y-%m-%dT%H:%M")
    elif kind == "enfermeria" and not note.observaciones and note.plan_tratamiento:
        initial["observaciones"] = note.plan_tratamiento
    instance = note or HistoriaClinicaEspecialidad(
        empresa=request.empresa_erp, paciente=patient, tipo=kind,
    )
    return HistoriaClinicaEspecialidadForm(
        data=data, empresa=request.empresa_erp, usuario=request.user,
        tipo=kind, paciente=patient, instance=instance, initial=initial, **kwargs,
    )


def _sections(form):
    baseline = set(form.nombres_respuestas_base)
    reusable = baseline | {"editar_respuestas_base", "version_respuestas_base"}
    # The original constructor hides answers the actor cannot read. Do not turn
    # that blank presentation into an invitation to edit another area's data.
    can_see = not form.respuestas_base_guardadas or form.puede_ver_respuestas_base
    sections = []
    if "fecha_atencion" in form.fields:
        sections.append(("Datos del registro", ["fecha_atencion"]))
    alopecia = [name for name in ("paciente_sexo_confirmado", "alopecia_grado") if name in form.fields]
    if alopecia:
        sections.append(("Clasificación capilar", alopecia))
    questions = [name for name in form.fields if name in baseline] if can_see else []
    if questions:
        names = []
        if form.respuestas_base_guardadas and form.puede_editar_respuestas_base:
            names.append("editar_respuestas_base")
        names.extend(questions)
        sections.append(("Respuestas guardadas" if form.respuestas_base_guardadas else "Datos de la especialidad", names))
        if form.respuestas_base_guardadas and not form.puede_editar_respuestas_base:
            for name in questions:
                form.fields[name].widget.attrs["readonly"] = "readonly"
    used = {name for _, names in sections for name in names}
    text = [name for name, field in form.fields.items()
            if name not in used | reusable | {"estado"} and not field.widget.is_hidden]
    if text:
        sections.append(("Historia y nota clínica", text))
    if "estado" in form.fields:
        sections.append(("Estado del registro", ["estado"]))
    return sections


def _context(request, patient_id, kind, note_id=None, *, lock=False, allow_locked_receipt=False):
    if not getattr(settings, "CLINICA_NATIVE_WRITES_ENABLED", False):
        raise APIError("native_writes_disabled", "El registro nativo todavía no está habilitado.", 503)
    if not isinstance(kind, str) or kind not in (EDIT_TYPES if note_id is not None else CREATE_TYPES):
        raise Http404("Este tipo de nota no está disponible.")
    if not _base_access(request):
        raise PermissionDenied("No tiene acceso a este formulario clínico.")
    if note_id is None and not can_create(request, kind):
        raise PermissionDenied("No tiene permiso para crear esta clase de nota.")
    patient_id = queries._positive_integer(patient_id, maximum=2**63 - 1)
    company = request.empresa_erp
    patients = Paciente.objects.filter(empresa=company)
    if lock:
        if not connection.in_atomic_block:
            raise RuntimeError("Clinical writes require an atomic boundary")
        patients = patients.select_for_update()
    patient = get_object_or_404(patients, pk=patient_id)
    # Saving capillary classification can update the patient's sex through the
    # original model signals. Reject an imported foreign/orphan client link
    # before constructing a form or invoking any such existing synchronization.
    if patient.cliente_id and not Cliente.objects.filter(pk=patient.cliente_id, empresa=company).exists():
        raise Http404("El paciente contiene una relación no compatible con esta empresa.")
    note = None
    if note_id is not None:
        note_id = queries._positive_integer(note_id, maximum=2**63 - 1)
        notes = HistoriaClinicaEspecialidad.objects.filter(empresa=company, paciente=patient, tipo=kind)
        professional_ids = ProfesionalSalud.objects.filter(empresa=company).values("pk")
        notes = notes.filter(Q(profesional_id__isnull=True) | Q(profesional_id__in=professional_ids))
        if lock:
            notes = notes.select_for_update()
        note = get_object_or_404(notes, pk=note_id)
        if not _can_edit(request, patient, note, allow_locked=allow_locked_receipt):
            raise PermissionDenied("No tiene permiso para editar esta nota o ya está bloqueada.")
    form = _form(request, patient, kind, note)
    sections = _sections(form)
    return _Context(company, patient, kind, note, form, sections, {name for _, names in sections for name in names})


def _scope(context):
    return {"patient_id": context.patient.pk, "namespace": "specialty", "note_type": context.kind}


def _revision(request, context):
    note = context.note
    values = None if note is None else {
        field.attname: getattr(note, field.attname) for field in note._meta.concrete_fields
    }
    base = context.form._base_respuestas_actual
    latest_plan = HistoriaClinicaEspecialidad.objects.filter(
        empresa=context.company, paciente=context.patient, tipo=context.kind,
        datos_especialidad___plan_compartido=True,
    ).order_by("-fecha_actualizacion", "-pk").values(
        "pk", "fecha_actualizacion", "plan_tratamiento", "datos_especialidad",
    ).first()
    return mutations.fingerprint({
        "scope": _scope(context), "company": context.company.pk, "user": request.user.pk,
        "note": note.pk if note else None, "values": values,
        "patient_sex": context.patient.sexo,
        "baseline": None if base is None else {"version": base.version, "data": base.datos, "metadata": base.metadata},
        "shared_plan": latest_plan,
    })


def prepare(request, patient_id, kind, note_id=None):
    context = _context(request, patient_id, kind, note_id)
    revision = _revision(request, context)
    action = "history_note_edit" if note_id is not None else "history_note_create"
    grant_resource = context.note.pk if context.note else context.patient.pk
    key = mutations.issue(request, action, grant_resource, revision, scope=_scope(context))
    schema = write_forms.form_schema(
        context.form, context.sections, resource_id=context.note.pk if context.note else None,
        revision=revision, submission_key=key,
    )
    schema["scope"] = _scope(context)
    schema["patient"] = {"id": context.patient.pk, "name": context.patient.nombre}
    if context.form.respuestas_base_guardadas and context.form.puede_editar_respuestas_base:
        for section in schema["sections"]:
            for field in section["fields"]:
                if field["name"] in context.form.nombres_respuestas_base and not field.get("read_only"):
                    field["enabled_if"] = {"field": "editar_respuestas_base", "value": True}
    if kind == "enfermeria":
        schema["submit_confirmation"] = {
            "field": "estado", "value": "finalizada", "title": "Finalizar nota de enfermería",
            "message": "La nota finalizada quedará bloqueada y no podrá editarse. Confirmá que la información está completa.",
            "confirm_label": "Finalizar nota",
        }
    return schema


def submit(request, payload, patient_id, kind, note_id=None):
    patient_id = queries._positive_integer(patient_id, maximum=2**63 - 1)
    if note_id is not None:
        note_id = queries._positive_integer(note_id, maximum=2**63 - 1)
    action = "history_note_edit" if note_id is not None else "history_note_create"
    scope = {"patient_id": patient_id, "namespace": "specialty", "note_type": kind}

    def save(context, fields):
        if context.note is not None and context.note.bloqueada:
            raise APIError("note_locked", "La nota finalizada no puede modificarse. Consultá el registro guardado.", 409)
        data = write_forms.read_values(context.form, fields, allowed_names=context.names)
        # __init__ authoritatively resolves baseline edit intent, hidden version
        # and field visibility. Mutating an unbound form would bypass that flow.
        form = _form(request, context.patient, kind, context.note, data=data)
        if not form.is_valid():
            write_forms.validation_error(form)
        try:
            saved = _guardar_historia_formulario(form, context.company, context.patient, kind, request.user)
        except ValidationError:
            form.add_error(None, "No se pudo guardar la nota. Revisá la versión y el estado actual del registro.")
            write_forms.validation_error(form)
        return saved.pk

    return mutations.execute(
        request, action, note_id if note_id is not None else patient_id, payload,
        authorize=lambda: _context(request, patient_id, kind, note_id, lock=True, allow_locked_receipt=True),
        revision=lambda context: _revision(request, context), save=save, scope=scope,
    )
