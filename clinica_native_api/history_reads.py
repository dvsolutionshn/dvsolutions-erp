"""Bounded clinical-record presentation over the existing mobile read rules.

The hub is also available to a create-only role, but this never grants it a
note, a count or a general questionnaire. There are no shared-company clinical
mirrors: each record belongs to the selected company and patient. No HTML,
ModelForm constructor, latest-answer replacement, file URL or raw JSON leaves
this adapter. Per-request memoization reuses, not replaces, ERP permissions.
"""

from copy import copy
from datetime import date, datetime

from django.core.exceptions import PermissionDenied
from django.db.models import Count, F
from django.http import QueryDict
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.html import strip_tags

from clinica.forms import (
    EXAMEN_FISICO_CAMPOS, FORMULARIOS_ESTRUCTURADOS, FUNCIONES_ORGANICAS_SISTEMAS,
    TricopigmentacionForm,
)
from clinica.mobile_clinical_read_scope import validar_historias_lectura_app
from clinica.mobile_patients import notas_historia_app, permiso_pacientes_app
from clinica.models import HistoriaClinicaEspecialidad, Paciente, PreconsultaClinica
from clinica.preconsulta_control import puede_ver_respuestas_preconsulta
from clinica.specialty_followup import puede_ver_respuestas
from clinica.views import _puede_historia_tipo, _textos_seguimiento_visibles
from core.access import interfaz_clinica_activa
from core.clinical_permissions import (
    LECTURAS_EXPEDIENTE_LIMITADO, datos_paciente_limitados, historial_paciente_limitado,
    pacientes_solo_tarjetas, puede_abrir_expediente_limitado, rol_clinico_v2,
)

from .auth import ALLOWED_COMPANIES
from .queries import _parameters, _positive_integer


NAMESPACE = "specialty"
NOTE_TYPES = dict(HistoriaClinicaEspecialidad.TIPO_CHOICES)


def _memoized_request(request):
    key = (id(getattr(request, "user", None)), getattr(getattr(request, "empresa_erp", None), "pk", None))
    stored = getattr(request, "_native_history_read_context", None)
    if stored and stored[0] == key:
        return stored[1]
    context = copy(request)
    context.user = copy(request.user)
    context.empresa_erp = copy(request.empresa_erp) if getattr(request, "empresa_erp", None) else None
    role_cache, permission_cache, membership_cache, module_cache = {}, {}, {}, {}
    # Capture bound canonical methods before installing wrappers on the copy.
    # Permission evaluation then uses the copy's cached rol_para_empresa,
    # without monkeypatching or retaining authorization on the real request.
    original_role = getattr(context.user, "rol_para_empresa", None)
    original_permission = getattr(context.user, "tiene_permiso_erp", None)
    original_membership = getattr(context.user, "puede_acceder_empresa", None)

    def role(company=None):
        scope = getattr(company, "pk", company)
        if scope not in role_cache:
            role_cache[scope] = original_role(company)
        return role_cache[scope]

    def permission(name, company=None):
        scope = (name, getattr(company, "pk", company))
        if scope not in permission_cache:
            permission_cache[scope] = original_permission(name, company)
        return permission_cache[scope]

    def membership(company):
        scope = getattr(company, "pk", company)
        if scope not in membership_cache:
            membership_cache[scope] = original_membership(company)
        return membership_cache[scope]

    if context.user is not None:
        context.user.rol_para_empresa = role
        context.user.tiene_permiso_erp = permission
        context.user.puede_acceder_empresa = membership
    if context.empresa_erp:
        def module(code):
            if code not in module_cache:
                module_cache[code] = request.empresa_erp.tiene_modulo_activo(code)
            return module_cache[code]
        context.empresa_erp.tiene_modulo_activo = module
    context.GET = QueryDict("app=1")
    context._native_history_scope = None
    request._native_history_read_context = (key, context)
    return context


def _scope(request):
    context = _memoized_request(request)
    if context._native_history_scope is not None:
        return context, context._native_history_scope
    user, company = context.user, context.empresa_erp
    base = bool(
        user and getattr(user, "is_authenticated", False) and user.is_active
        and not user.retirado_control and company and company.activa
        and company.slug in ALLOWED_COMPANIES and interfaz_clinica_activa(company)
        and user.puede_acceder_empresa(company)
        and (user.is_superuser or company.licencia_operativa)
        and company.tiene_modulo_activo("clinica_medica")
        # The browser middleware bars every record route for card-only roles,
        # even when a contradictory area permission is still configured.
        and not pacientes_solo_tarjetas(user, company)
    )
    limited = bool(base and historial_paciente_limitado(user, company))
    root_read = bool(base and not limited and permiso_pacientes_app(context, company, "puede_ver_historia_clinica", "puede_expediente_clinico"))
    readable = []
    for kind in NOTE_TYPES:
        if limited:
            allowed = bool(
                kind in {"enfermeria", "terapias"}
                and puede_abrir_expediente_limitado(user, company)
                and user.tiene_permiso_erp(LECTURAS_EXPEDIENTE_LIMITADO[kind], company)
            )
        else:
            allowed = bool(root_read and _puede_historia_tipo(user, company, kind))
        if allowed:
            readable.append(kind)
    from .history_writes import can_create
    creatable = [kind for kind in NOTE_TYPES if base and can_create(context, kind)]
    result = {
        "base": base, "limited": limited, "readable": readable, "creatable": creatable,
        "general": bool(base and puede_ver_respuestas_preconsulta(user, company)),
        "general_data": bool(base and not datos_paciente_limitados(user, company)),
    }
    context._native_history_scope = result
    return context, result


def can_open(request):
    """Hub access only; a create permission does not imply a history read."""
    _, scope = _scope(request)
    return bool(scope["readable"] or scope["creatable"] or scope["general"])


def capabilities(request):
    _, scope = _scope(request)
    return {"clinical_record_read": can_open(request), "clinical_note_create": bool(scope["creatable"])}


def therapy_capabilities(request):
    _, scope = _scope(request)
    return {"therapies_read": "terapias" in scope["readable"],
            "therapy_note_create": "terapias" in scope["creatable"]}


def _patient(request, patient_id):
    context, scope = _scope(request)
    if not (scope["readable"] or scope["creatable"] or scope["general"]):
        raise PermissionDenied("No tiene permiso para abrir este expediente.")
    pk = _positive_integer(patient_id, maximum=2**63 - 1)
    patient = get_object_or_404(Paciente.objects.only("id", "empresa_id", "nombre", "expediente_codigo"), pk=pk, empresa=context.empresa_erp)
    validar_historias_lectura_app(context, context.empresa_erp, patient)
    return context, scope, patient


def _patient_data(patient, scope):
    result = {"id": patient.pk, "name": patient.nombre}
    if scope["general_data"]:
        result["record_code"] = patient.expediente_codigo
    return result


def hub(request, patient_id):
    context, scope, patient = _patient(request, patient_id)
    visible = set(scope["readable"])
    # Only authorized types participate in the aggregate. Create-only roles
    # never cause a count over clinical notes or infer other areas' existence.
    totals = dict(HistoriaClinicaEspecialidad.objects.filter(empresa=context.empresa_erp, paciente=patient, tipo__in=visible)
                  .values("tipo").annotate(total=Count("pk")).values_list("tipo", "total")) if visible else {}
    types = []
    for kind, title in NOTE_TYPES.items():
        if kind not in visible and kind not in scope["creatable"]:
            continue
        item = {"namespace": NAMESPACE, "type": kind, "label": title,
                "can_read": kind in visible, "can_create": kind in scope["creatable"]}
        if kind in visible:
            item["total"] = totals.get(kind, 0)
        types.append(item)
    sections = [{"key": NAMESPACE, "title": "Notas clínicas"}]
    if scope["general"]:
        sections.insert(0, {"key": "general", "title": "Historia clínica general · consulta"})
    return {"patient": _patient_data(patient, scope), "projection": "limited" if scope["limited"] else "full",
            "sections": sections, "note_types": types, "can_read_general": scope["general"]}


def _kind(scope, kind):
    if kind is not None and (not isinstance(kind, str) or kind not in NOTE_TYPES):
        raise ValueError("El área clínica no es válida.")
    if kind is not None and kind not in scope["readable"]:
        raise PermissionDenied("No tiene permiso para consultar esta área clínica.")
    if not scope["readable"]:
        raise PermissionDenied("No tiene permiso para consultar notas clínicas.")


def _query(context, patient, kinds):
    return HistoriaClinicaEspecialidad.objects.filter(empresa=context.empresa_erp, paciente=patient, tipo__in=kinds)


def _person(user):
    return (user.get_full_name().strip() or user.username) if user else None


def _when(value):
    return timezone.localtime(value, timezone.get_default_timezone()).replace(tzinfo=None).isoformat(timespec="seconds") if value else None


def _loaded_note(context, patient, note):
    # Recheck eager-loaded ownership as well as the whole-patient validator:
    # an imported relation may change between its EXISTS check and this SELECT.
    if note.empresa_id != context.empresa_erp.pk or note.paciente_id != patient.pk:
        raise PermissionDenied("La nota no pertenece a este expediente.")
    if note.profesional_id and (note.profesional is None or note.profesional.empresa_id != context.empresa_erp.pk):
        raise PermissionDenied("El profesional no corresponde a este expediente.")


def _summary(context, patient, note):
    from .history_writes import can_edit
    _loaded_note(context, patient, note)
    result = {"id": note.pk, "patient_id": patient.pk, "namespace": NAMESPACE,
              "type": note.tipo, "title": note.get_tipo_display(), "occurred_at": _when(note.fecha_atencion),
              "status": note.estado, "status_label": note.get_estado_display(), "locked": note.bloqueada,
              "can_edit": bool(can_edit(context, patient, note)),
              "created_at": _when(note.fecha_creacion), "updated_at": _when(note.fecha_actualizacion)}
    if note.creado_por_id:
        result["author"] = _person(note.creado_por)
    if note.profesional_id:
        result["professional"] = note.profesional.nombre
    return result


def notes(request, patient_id, kind=None, q="", page=1, page_size=25):
    context, scope, patient = _patient(request, patient_id)
    _kind(scope, kind)
    q, page, page_size = _parameters(q, page, page_size)
    kinds = [kind] if kind else scope["readable"]
    # Search is restricted to public area names, never bodies/diagnoses which
    # could be hidden by a section permission. Empty q means all allowed areas.
    if q:
        kinds = [code for code in kinds if q.casefold() in NOTE_TYPES[code].casefold()]
    queryset = _query(context, patient, kinds).select_related("profesional", "creado_por", "actualizado_por").order_by("-fecha_atencion", "-pk")
    total = queryset.count()
    start = (page - 1) * page_size
    rows = list(queryset[start:start + page_size + 1])
    more = len(rows) > page_size
    return {"data": {"items": [_summary(context, patient, row) for row in rows[:page_size]]},
            "meta": {"page": page, "page_size": page_size, "total": total, "has_more": more,
                     "next_page": page + 1 if more else None, "timezone": str(timezone.get_default_timezone()), "namespace": NAMESPACE}}


def _text(value):
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "Sí" if value else "No"
    if isinstance(value, (int, float, date, datetime)):
        return str(value)
    if isinstance(value, (list, tuple)) and all(isinstance(item, (str, int, float, bool)) for item in value):
        return ", ".join(_text(item) for item in value)
    raise PermissionDenied("Una respuesta clínica tiene una estructura no compatible.")


def _fields(note, context, scope):
    note = copy(note)
    user, company = context.user, context.empresa_erp
    _textos_seguimiento_visibles([note], user, company)
    if scope["limited"] and note.tipo == "enfermeria":
        return [{"label": "Nota de enfermería", "value": note.observaciones or note.plan_tratamiento}] if note.observaciones or note.plan_tratamiento else []
    fields = [{"label": strip_tags(item["label"]), "value": _text(item["value"])} for item in notas_historia_app([note])[0]["campos"]]
    if scope["limited"] and note.tipo == "terapias":
        visible_plan = bool(user.tiene_permiso_erp("puede_ver_planes_tratamiento", company)
                            and isinstance(note.datos_especialidad, dict) and note.datos_especialidad.get("_plan_compartido") is True)
        fields = [item for item in fields if item["label"] != "Enfermedad actual" and (item["label"] != "Plan de tratamiento" or visible_plan)]
    return fields


def _structured(note, context):
    data = note.datos_especialidad if isinstance(note.datos_especialidad, dict) else {}
    fields = []
    if puede_ver_respuestas(context.user, context.empresa_erp, note.tipo):
        for name, label, options, _multiple in FORMULARIOS_ESTRUCTURADOS.get(note.tipo, []):
            raw = data.get(name)
            values = raw if isinstance(raw, (list, tuple)) else [raw] if raw not in (None, "") else []
            # Validate structure before dictionary lookup; never stringify JSON.
            _text(values)
            labels = dict(options)
            value = ", ".join(_text(labels.get(item, item)) for item in values)
            extra = _text(data.get(f"{name}_otros"))
            if extra:
                value = f"{value}. {extra}" if value else extra
            if value:
                fields.append({"label": strip_tags(str(label)), "value": value})
    if note.tipo == "evaluacion_integral":
        general = _text(data.get("funciones_generales"))
        if general:
            fields.append({"label": "Funciones orgánicas generales", "value": general})
        functions = data.get("funciones_organicas") or {}
        if not isinstance(functions, dict):
            raise PermissionDenied("Las funciones orgánicas no tienen una estructura compatible.")
        for code, label in FUNCIONES_ORGANICAS_SISTEMAS:
            response = functions.get(code) or {}
            if not isinstance(response, dict):
                raise PermissionDenied("Una función orgánica no tiene una estructura compatible.")
            value = " · ".join(item for item in (_text(response.get("estado")), _text(response.get("detalle"))) if item)
            if value:
                fields.append({"label": f"Función orgánica · {label}", "value": value})
        if not rol_clinico_v2(context.user, context.empresa_erp) or context.user.tiene_permiso_erp("puede_ver_examen_fisico", context.empresa_erp):
            exam = data.get("examen_fisico") or {}
            if not isinstance(exam, dict):
                raise PermissionDenied("El examen físico no tiene una estructura compatible.")
            for code, label in EXAMEN_FISICO_CAMPOS:
                value = _text(exam.get(code))
                if value:
                    fields.append({"label": f"Examen físico · {label}", "value": value})
    elif note.tipo == "tricopigmentacion":
        for name in TricopigmentacionForm.CAMPOS_DATOS:
            value = _text(data.get(name))
            if value:
                field = TricopigmentacionForm.base_fields[name]
                fields.append({"label": strip_tags(str(field.label or name)), "value": value})
    return fields


def detail(request, patient_id, kind, note_id):
    context, scope, patient = _patient(request, patient_id)
    _kind(scope, kind)
    pk = _positive_integer(note_id, maximum=2**63 - 1)
    note = get_object_or_404(_query(context, patient, [kind]).select_related("profesional", "creado_por", "actualizado_por"), pk=pk)
    _loaded_note(context, patient, note)
    fields = _fields(note, context, scope)
    structured = _structured(note, context) if not scope["limited"] else []
    sections = [{"title": "Nota clínica", "fields": fields}] if fields else []
    if structured:
        sections.append({"title": "Respuestas registradas en esta atención", "fields": structured})
    result = _summary(context, patient, note)
    result["sections"] = sections
    result["audit"] = [{"label": label, "value": value} for label, value in (
        ("Creado por", _person(note.creado_por)), ("Última actualización por", _person(note.actualizado_por)),
    ) if value]
    return result


def general(request, patient_id):
    context, scope, patient = _patient(request, patient_id)
    if not scope["general"]:
        raise PermissionDenied("No tiene permiso para consultar la historia clínica general.")
    from clinica.mobile_preconsultas import _secciones_seguras
    from clinica.preconsulta_respuestas import registro_inicial_sin_historia
    from clinica.views import _secciones_preconsulta_usuario
    record = PreconsultaClinica.objects.filter(empresa=context.empresa_erp, paciente=patient, tipo="general", estado="completada").select_related("cita").order_by(F("fecha_completada").desc(nulls_last=True), "-fecha_creacion", "-pk").first()
    result = {"patient_id": patient.pk, "available": bool(record), "pending_completion": True, "sections": []}
    if record is None:
        return result
    if record.cita_id and (record.cita is None or record.cita.empresa_id != context.empresa_erp.pk or record.cita.paciente_id != patient.pk):
        raise PermissionDenied("La cita del formulario no corresponde a este expediente.")
    if not isinstance(record.datos_generales, dict) or not isinstance(record.datos_generales.get("formulario_general") or {}, dict):
        raise PermissionDenied("La historia general contiene una estructura no compatible.")
    pending = registro_inicial_sin_historia(record)
    result["pending_completion"] = pending
    result["completed_at"] = _when(record.fecha_completada)
    if pending:
        return result
    sections = _secciones_seguras(record, lambda reading: _secciones_preconsulta_usuario(reading, context.user, context.empresa_erp), incluir_datos_generales=scope["general_data"])
    result["sections"] = [{"title": strip_tags(section["titulo"]), "fields": [
        {"label": strip_tags(str(field["label"])), "value": _text(field.get("value"))}
        for field in section.get("campos", []) if field.get("value") not in (None, "", [])
    ]} for section in sections]
    return result
