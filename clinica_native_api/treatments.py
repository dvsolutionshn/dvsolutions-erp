"""Native treatment records and append-only plans over their existing forms.

Treatment records are not the appointment treatment catalogue. Specialty plans
remain read-only projections from reunir_planes_lectura; creating a manual plan
never modifies a specialty history or generates an appointment/reminder.
"""

from dataclasses import dataclass

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db import connection
from django.db.models import Q
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.utils import timezone

from clinica.forms import PlanTratamientoPacienteForm, TratamientoPacienteForm
from clinica.mobile_plans import _validar_historial_planes, planes_disponibles_app
from clinica.mobile_treatments import _secciones_formulario, _validar_integridad_tratamientos, tratamientos_disponibles_app
from clinica.models import Paciente, PlanTratamientoPaciente, TratamientoPaciente
from clinica.specialty_plans import reunir_planes_lectura
from clinica.views import _guardar_plan_tratamiento_formulario, _guardar_tratamiento_formulario
from core.access import interfaz_clinica_activa
from core.audit_context import audit_scope
from core.clinical_permissions import EMPRESAS_CLINICAS_CON_ROLES, datos_paciente_limitados, pacientes_solo_tarjetas, rol_clinico_v3
from core.read_only_permissions import rol_solo_lectura
from facturacion.models import Cliente

from . import mutations, queries, write_forms
from .errors import APIError


_TREATMENT_FIELDS = {"servicio", "nombre", "fecha_inicio", "fecha_fin_estimada", "estado", "objetivo", "plan_clinico", "monto_estimado"}
_NAMESPACES = {"manual", "specialty"}


def _base(request):
    user, company = getattr(request, "user", None), getattr(request, "empresa_erp", None)
    return bool(user and getattr(user, "is_authenticated", False) and getattr(user, "is_active", False)
                and not getattr(user, "retirado_control", False)
                and company and company.slug in EMPRESAS_CLINICAS_CON_ROLES and company.activa
                and interfaz_clinica_activa(company) and company.tiene_modulo_activo("clinica_medica")
                and user.puede_acceder_empresa(company) and (user.is_superuser or company.licencia_operativa)
                and not pacientes_solo_tarjetas(user, company))


def permissions(request):
    if not _base(request):
        return {"treatments_read": False, "treatment_create": False, "plans_read": False, "plan_create": False}
    company, user = request.empresa_erp, request.user
    treatments, plans = tratamientos_disponibles_app(request, company), planes_disponibles_app(request, company)
    writable = bool(getattr(settings, "CLINICA_NATIVE_WRITES_ENABLED", False) and not rol_solo_lectura(user, company, "clinica"))
    # The current mobile helper and v3 route middleware are both restrictions.
    # Do not turn the older edit action into a new native create permission.
    create_action = not rol_clinico_v3(user, company) or user.tiene_permiso_erp("puede_crear_planes_tratamiento", company)
    return {"treatments_read": bool(treatments["ver"]), "treatment_create": bool(writable and treatments["crear"] and create_action),
            "plans_read": bool(plans["ver"]), "plan_create": bool(writable and plans["crear"] and create_action)}


def can_open(request):
    return any(permissions(request).values())


def _require(request, capability):
    if not permissions(request)[capability]:
        if capability.endswith("_create") and not getattr(settings, "CLINICA_NATIVE_WRITES_ENABLED", False):
            raise APIError("native_writes_disabled", "El registro nativo todavía no está habilitado.", 503)
        raise PermissionDenied("No tiene permiso para esta acción de tratamientos o planes.")


def _patient(request, patient_id, capability, *, lock=False, active=False):
    _require(request, capability)
    patient_id = queries._positive_integer(patient_id, maximum=2**63 - 1)
    queryset = Paciente.objects.filter(empresa=request.empresa_erp)
    if active:
        queryset = queryset.filter(activo=True)
    if lock:
        if not connection.in_atomic_block:
            raise RuntimeError("Clinical writes require an atomic boundary")
        queryset = queryset.select_for_update()
    patient = get_object_or_404(queryset, pk=patient_id)
    if patient.cliente_id and not Cliente.objects.filter(pk=patient.cliente_id, empresa=request.empresa_erp).exists():
        raise Http404("El paciente contiene una relación incompatible con esta empresa.")
    return patient


def _patient_data(patient):
    return {"id": patient.pk, "name": patient.nombre}


def _projection(request):
    return "limited" if datos_paciente_limitados(request.user, request.empresa_erp) else "general"


def _treatments(request):
    _require(request, "treatments_read")
    queryset = TratamientoPaciente.objects.filter(empresa=request.empresa_erp)
    # Preserve the original fail-closed check before any q/state/page filter.
    _validar_integridad_tratamientos(queryset, request.empresa_erp)
    return queryset


def _treatment_summary(item):
    return {"id": item.pk, "patient_id": item.paciente_id, "patient": _patient_data(item.paciente), "name": item.nombre,
            "state": item.estado, "state_label": item.get_estado_display(), "starts_on": item.fecha_inicio.isoformat(),
            "estimated_end_on": item.fecha_fin_estimada.isoformat() if item.fecha_fin_estimada else None,
            "estimated_amount": str(item.monto_estimado), "service": {"id": item.servicio_id, "name": item.servicio.nombre} if item.servicio_id else None,
            "professional": {"id": item.profesional_id, "name": item.profesional.nombre} if item.profesional_id else None,
            "can_view_detail": True}


def list_treatments(request, q="", state="", page=1, page_size=25, patient_id=None):
    queryset = _treatments(request)
    q, page, page_size = queries._parameters(q, page, page_size)
    if not isinstance(state, str) or state not in {"", *dict(TratamientoPaciente.ESTADO_CHOICES)}:
        raise ValueError("El estado del tratamiento no es válido.")
    patient = None
    if patient_id is not None:
        patient = _patient(request, patient_id, "treatments_read")
        queryset = queryset.filter(paciente=patient)
    if q:
        queryset = queryset.filter(Q(nombre__icontains=q) | Q(paciente__nombre__icontains=q) | Q(servicio__nombre__icontains=q))
    if state:
        queryset = queryset.filter(estado=state)
    result = queries._page(queryset.select_related("paciente", "servicio", "profesional").order_by("-fecha_inicio", "-pk"),
                           page, page_size, _projection(request), _treatment_summary)
    result["data"]["states"] = [{"value": value, "label": label} for value, label in TratamientoPaciente.ESTADO_CHOICES]
    result["data"]["states"] = [{"value": value, "label": str(label)} for value, label in TratamientoPaciente.ESTADO_CHOICES]
    if patient is not None:
        result["data"]["patient"] = _patient_data(patient)
    return result


def treatment_detail(request, treatment_id):
    treatment_id = queries._positive_integer(treatment_id, maximum=2**63 - 1)
    item = get_object_or_404(_treatments(request).select_related("paciente", "servicio", "profesional"), pk=treatment_id)
    value = _treatment_summary(item)
    value.update(objective=item.objetivo or "", clinical_plan=item.plan_clinico or "")
    return {"data": value}


@dataclass
class _Context:
    patient: Paciente
    form: object
    namespace: str


def _form(request, patient, namespace, data=None):
    if namespace == "plan":
        return PlanTratamientoPacienteForm(data)
    form = TratamientoPacienteForm(data, empresa=request.empresa_erp, usuario=request.user, initial={"paciente": patient.pk})
    form.fields["paciente"].queryset = form.fields["paciente"].queryset.filter(pk=patient.pk)
    form.fields["paciente"].disabled = True
    return form


def _context(request, patient_id, namespace, *, lock=False):
    if namespace not in {"treatment", "plan"}:
        raise Http404("El formulario no está disponible.")
    patient = _patient(request, patient_id, "treatment_create" if namespace == "treatment" else "plan_create", lock=lock, active=namespace == "treatment")
    return _Context(patient, _form(request, patient, namespace), namespace)


def _scope(patient_id, namespace):
    return {"patient_id": patient_id, "namespace": namespace}


def _revision(request, context):
    return mutations.fingerprint({"scope": _scope(context.patient.pk, context.namespace), "company": request.empresa_erp.pk,
                                  "user": request.user.pk, "patient_updated": context.patient.fecha_actualizacion,
                                  "client": context.patient.cliente_id})


def prepare(request, patient_id, namespace="treatment"):
    context = _context(request, patient_id, namespace)
    revision = _revision(request, context)
    key = mutations.issue(request, f"{namespace}_create", context.patient.pk, revision, scope=_scope(context.patient.pk, namespace))
    sections = [("Agregar plan clínico", ["texto"])] if namespace == "plan" else [
        (section["titulo"], [field.name for field in section["campos"] if field.name != "paciente"])
        for section in _secciones_formulario(context.form)
    ]
    schema = write_forms.form_schema(context.form, sections, resource_id=None, revision=revision, submission_key=key)
    schema.update(scope=_scope(context.patient.pk, namespace), patient=_patient_data(context.patient))
    return schema


def submit(request, payload, patient_id, namespace="treatment"):
    patient_id = queries._positive_integer(patient_id, maximum=2**63 - 1)
    if namespace not in {"treatment", "plan"}:
        raise Http404("El formulario no está disponible.")

    def save(context, fields):
        allowed = _TREATMENT_FIELDS if namespace == "treatment" else {"texto"}
        data = write_forms.read_values(context.form, fields, allowed_names=allowed)
        form = _form(request, context.patient, namespace, data)
        if not form.is_valid():
            write_forms.validation_error(form)
        with audit_scope(user=request.user, reason="Tratamiento/plan desde aplicación clínica nativa"):
            if namespace == "treatment":
                return _guardar_tratamiento_formulario(form, request.empresa_erp).pk
            return _guardar_plan_tratamiento_formulario(form, request.empresa_erp, context.patient, request.user).pk

    return mutations.execute(request, f"{namespace}_create", patient_id, payload,
                             authorize=lambda: _context(request, patient_id, namespace, lock=True),
                             revision=lambda context: _revision(request, context), save=save, scope=_scope(patient_id, namespace))


def options(request, field, q="", page=1, page_size=25, patient_id=None):
    _require(request, "treatment_create")
    q, page, page_size = queries._parameters(q, page, page_size)
    if field == "paciente" and patient_id is None:
        # The original creation form authorizes this choice, not a general
        # patient profile/read capability. Return only its name and identifier.
        queryset = TratamientoPacienteForm(empresa=request.empresa_erp, usuario=request.user).fields["paciente"].queryset
        if q:
            queryset = queryset.filter(nombre__icontains=q)
    elif field == "servicio" and patient_id is not None:
        context = _context(request, patient_id, "treatment")
        queryset = context.form.fields["servicio"].queryset
        if q:
            queryset = queryset.filter(nombre__icontains=q)
    else:
        raise ValueError("Este catálogo no está disponible.")
    return queries._page(queryset.order_by("nombre", "pk"), page, page_size, "treatment_options", lambda item: {"id": item.pk, "label": item.nombre})


def _plans(request, patient, q=""):
    plans = PlanTratamientoPaciente.objects.filter(paciente_id=patient.pk)
    _validar_historial_planes(plans, request.empresa_erp)
    if q:
        plans = plans.filter(Q(texto__icontains=q) | Q(profesional_nombre__icontains=q) | Q(autor_nombre__icontains=q))
    # Reuse the exact existing visibility and merge semantics. This helper is
    # O(the selected patient's plans), never the entire company's history;
    # only the requested page/preview is delivered to the client.
    return reunir_planes_lectura(plans.select_related("profesional", "creado_por"), request.empresa_erp, patient, request.user, q)


def _plan_summary(item):
    specialty = bool(getattr(item, "es_plan_especialidad", False))
    value = {"id": item.pk, "namespace": "specialty" if specialty else "manual", "patient_id": item.paciente_id,
             "preview": item.texto[:600], "created_at": timezone.localtime(item.fecha_creacion).replace(tzinfo=None).isoformat(),
             "author": item.autor_nombre or (item.creado_por.get_full_name().strip() or item.creado_por.username if item.creado_por_id else "Usuario no disponible"),
             "responsible": item.responsable_display, "can_view_detail": True}
    if specialty:
        value.update(specialty=item.especialidad, status=item.estado)
    return value


def list_plans(request, patient_id, q="", page=1, page_size=25):
    patient = _patient(request, patient_id, "plans_read")
    q, page, page_size = queries._parameters(q, page, page_size)
    plans = _plans(request, patient, q)
    start = (page - 1) * page_size
    items = plans[start:start + page_size + 1]
    more = len(items) > page_size
    return {"data": {"patient": _patient_data(patient), "items": [_plan_summary(item) for item in items[:page_size]]},
            "meta": {"page": page, "page_size": page_size, "has_more": more, "next_page": page + 1 if more else None,
                     "total": len(plans), "projection": "shared_plan", "timezone": str(timezone.get_default_timezone())}}


def plan_detail(request, patient_id, namespace, plan_id):
    if namespace not in _NAMESPACES:
        raise Http404("Este plan no está disponible.")
    plan_id = queries._positive_integer(plan_id, maximum=2**63 - 1)
    patient = _patient(request, patient_id, "plans_read")
    plan = next((item for item in _plans(request, patient) if item.pk == plan_id
                 and ("specialty" if getattr(item, "es_plan_especialidad", False) else "manual") == namespace), None)
    if plan is None:
        raise Http404("Este plan no está disponible.")
    data = _plan_summary(plan)
    data.update(text=plan.texto, patient=_patient_data(patient))
    return {"data": data}
