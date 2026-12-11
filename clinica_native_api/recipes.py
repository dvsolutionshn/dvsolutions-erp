"""Native recipe presentation over the original form, parser, save and PDF.

No historical recipe editor, medication/dose inference, inventory mutation,
manual upload, mail/WhatsApp send or public document URL is exposed here.
The shared Medical Spa prescribing catalogue is the original form's explicit
source rule, not a new cross-company permission.
"""

from dataclasses import dataclass

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db import connection
from django.db.models import Exists, OuterRef, Q
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404

from clinica.forms import RecetaMedicaForm, productos_disponibles_receta
from clinica.mobile_patients import permiso_pacientes_app
from clinica.models import (
    ManualReceta, Paciente, PlantillaReceta, PlantillaRecetaDetalle,
    ProfesionalSalud, RecetaMedica, RecetaMedicaDetalle,
)
from clinica.views import (
    _extraer_lineas_receta, _generar_receta_pdf_bytes,
    _guardar_receta_formulario, _puede_consultar_manual_receta,
)
from core.access import interfaz_clinica_activa
from core.clinical_permissions import EMPRESAS_CLINICAS_CON_ROLES, datos_paciente_limitados, pacientes_solo_tarjetas
from core.read_only_permissions import rol_solo_lectura
from facturacion.models import Cliente

from . import mutations, queries, write_forms
from .errors import APIError


MAX_MEDICATIONS = 80
_HEADERS = ("fecha", "diagnostico", "indicaciones", "observaciones")
_SECTIONS = [("Receta médica", _HEADERS)]
_LINE_FIELDS = {"producto_id", "medicamento_manual", "cantidad", "indicaciones", "observaciones"}


def _base(request):
    user, company = getattr(request, "user", None), getattr(request, "empresa_erp", None)
    return bool(
        user and getattr(user, "is_authenticated", False) and getattr(user, "is_active", False)
        and not getattr(user, "retirado_control", False)
        and company and company.slug in EMPRESAS_CLINICAS_CON_ROLES and company.activa
        and interfaz_clinica_activa(company) and company.tiene_modulo_activo("clinica_medica")
        and user.puede_acceder_empresa(company) and (user.is_superuser or company.licencia_operativa)
        and not pacientes_solo_tarjetas(user, company)
    )


def permissions(request):
    base = _base(request)
    company = getattr(request, "empresa_erp", None)
    allowed = lambda name: bool(base and permiso_pacientes_app(request, company, name, "puede_expediente_clinico"))
    writable = bool(base and not rol_solo_lectura(request.user, company, "clinica"))
    return {
        "recipes_read": allowed("puede_ver_recetas"),
        "recipe_create": bool(writable and getattr(settings, "CLINICA_NATIVE_WRITES_ENABLED", False) and allowed("puede_crear_recetas")),
        "recipe_pdf": bool(writable and allowed("puede_enviar_recetas")),
    }


def can_open(request):
    caps = permissions(request)
    return caps["recipes_read"] or caps["recipe_create"]


def _patient(request, patient_id, capability, *, lock=False):
    if not permissions(request)[capability]:
        if capability == "recipe_create" and not getattr(settings, "CLINICA_NATIVE_WRITES_ENABLED", False):
            raise APIError("native_writes_disabled", "El registro nativo todavía no está habilitado.", 503)
        raise PermissionDenied("No tiene permiso para esta acción de recetas.")
    patient_id = queries._positive_integer(patient_id, maximum=2**63 - 1)
    patients = Paciente.objects.filter(empresa=request.empresa_erp)
    if lock:
        if not connection.in_atomic_block:
            raise RuntimeError("Recipe writes require an atomic boundary")
        patients = patients.select_for_update()
    patient = get_object_or_404(patients, pk=patient_id)
    if patient.cliente_id and not Cliente.objects.filter(pk=patient.cliente_id, empresa=request.empresa_erp).exists():
        raise Http404("El paciente contiene una relación incompatible con esta empresa.")
    return patient


def _safe_recipes(company, patient):
    """Reject imported foreign/orphan links before loading their labels or PDF.

    Check through tables directly: inner-joined related managers would silently
    omit an orphan imported M2M relation. Product scope is exactly the current
    prescribing queryset, including its deliberate shared-catalogue exception.
    """
    products = productos_disponibles_receta(company).values("pk")
    professional_ids = ProfesionalSalud.objects.filter(empresa=company).values("pk")
    own_manuals = ManualReceta.objects.filter(empresa=company).values("pk")
    invalid_products = RecetaMedica.productos.through.objects.filter(recetamedica_id=OuterRef("pk")).exclude(producto_id__in=products)
    invalid_manuals = RecetaMedica.manuales.through.objects.filter(recetamedica_id=OuterRef("pk")).exclude(manualreceta_id__in=own_manuals)
    invalid_details = RecetaMedicaDetalle.objects.filter(receta_id=OuterRef("pk"), producto_id__isnull=False).exclude(producto_id__in=products)
    return (
        RecetaMedica.objects.filter(empresa=company, paciente=patient)
        .filter(Q(profesional_id__isnull=True) | Q(profesional_id__in=professional_ids))
        .alias(_invalid_product=Exists(invalid_products), _invalid_manual=Exists(invalid_manuals), _invalid_detail=Exists(invalid_details))
        .filter(_invalid_product=False, _invalid_manual=False, _invalid_detail=False)
    )


def _summary(recipe, can_pdf):
    return {"id": recipe.pk, "patient_id": recipe.paciente_id, "date": recipe.fecha.isoformat(),
            "diagnosis": recipe.diagnostico or "", "can_pdf": can_pdf, "can_share": can_pdf}


def list_recipes(request, patient_id, q="", page=1, page_size=25):
    patient = _patient(request, patient_id, "recipes_read")
    q, page, page_size = queries._parameters(q, page, page_size)
    queryset = _safe_recipes(request.empresa_erp, patient).order_by("-fecha", "-fecha_creacion", "-pk")
    if q:
        queryset = queryset.filter(Q(diagnostico__icontains=q) | Q(indicaciones__icontains=q))
    can_pdf = permissions(request)["recipe_pdf"]
    result = queries._page(queryset, page, page_size, "limited" if datos_paciente_limitados(request.user, request.empresa_erp) else "general",
                           lambda item: _summary(item, can_pdf))
    result["data"]["patient"] = {"id": patient.pk, "name": patient.nombre}
    return result


def _recipe(request, patient_id, recipe_id, capability):
    patient = _patient(request, patient_id, capability)
    recipe_id = queries._positive_integer(recipe_id, maximum=2**63 - 1)
    recipe = get_object_or_404(
        _safe_recipes(request.empresa_erp, patient).select_related("profesional", "paciente", "creada_por")
        .prefetch_related("productos", "detalles_medicamentos__producto", "manuales"), pk=recipe_id,
    )
    return patient, recipe


def _line(detail):
    return {"producto_id": detail.producto_id, "medicamento_manual": detail.medicamento_manual,
            "cantidad": detail.cantidad, "indicaciones": detail.indicaciones,
            "observaciones": detail.observaciones, "nombre": detail.nombre_medicamento}


def detail(request, patient_id, recipe_id):
    patient, recipe = _recipe(request, patient_id, recipe_id, "recipes_read")
    result = _summary(recipe, permissions(request)["recipe_pdf"])
    lines = [_line(item) for item in recipe.detalles_medicamentos.all()]
    if not lines:
        lines = [{"producto_id": item.pk, "medicamento_manual": "", "cantidad": "", "indicaciones": "", "observaciones": "", "nombre": item.nombre}
                 for item in recipe.productos.all()]
    result.update({"patient": {"id": patient.pk, "name": patient.nombre}, "instructions": recipe.indicaciones or "",
                   "observations": recipe.observaciones or "", "medications": lines,
                   "manuals": [{"id": item.pk, "label": item.titulo} for item in recipe.manuales.all()]
                   if _puede_consultar_manual_receta(request.user, request.empresa_erp) else []})
    if recipe.profesional_id:
        result["professional"] = recipe.profesional.nombre
    return {"data": result}


@dataclass
class _Context:
    patient: Paciente
    form: RecetaMedicaForm


def _context(request, patient_id, *, lock=False):
    patient = _patient(request, patient_id, "recipe_create", lock=lock)
    return _Context(patient, RecetaMedicaForm(empresa=request.empresa_erp, usuario=request.user))


def _scope(patient_id):
    return {"patient_id": patient_id, "namespace": "recipe"}


def _revision(request, context):
    return mutations.fingerprint({"company": request.empresa_erp.pk, "user": request.user.pk,
                                  "scope": _scope(context.patient.pk), "patient_updated": context.patient.fecha_actualizacion,
                                  "patient_client": context.patient.cliente_id})


def prepare(request, patient_id):
    context = _context(request, patient_id)
    revision = _revision(request, context)
    key = mutations.issue(request, "recipe_create", context.patient.pk, revision, scope=_scope(context.patient.pk))
    schema = write_forms.form_schema(context.form, _SECTIONS, resource_id=None, revision=revision, submission_key=key)
    schema.update({"scope": _scope(context.patient.pk), "patient": {"id": context.patient.pk, "name": context.patient.nombre},
                   "recipe": {"medications": [], "manual_ids": [], "catalogue_enabled": productos_disponibles_receta(request.empresa_erp).exists(),
                              "max_medications": MAX_MEDICATIONS}})
    return schema


def _bound_form(request, context, fields):
    if not isinstance(fields, dict) or set(fields) - {*_HEADERS, "medications", "manuales"}:
        raise APIError("invalid_request", "La receta contiene un campo no editable.")
    data = write_forms.read_values(context.form, {key: value for key, value in fields.items() if key in _HEADERS}, allowed_names=set(_HEADERS))
    medications, manuals = fields.get("medications", []), fields.get("manuales", [])
    if not isinstance(medications, list) or len(medications) > MAX_MEDICATIONS or not isinstance(manuals, list) or len(manuals) > 80:
        raise APIError("invalid_request", "Revisá los medicamentos y manuales seleccionados.")
    if any(isinstance(value, bool) or not isinstance(value, int) or not 0 < value <= 2**63 - 1 for value in manuals):
        raise APIError("invalid_request", "Revisá los manuales seleccionados.")
    data.setlist("manuales", [str(value) for value in manuals])
    # This ModelMultipleChoiceField is not a header transport field. The
    # original detail helper populates it from the validated medication rows;
    # an empty scalar (rather than an empty list) is an invalid model choice.
    data.setlist("productos", [])
    for name in ("medicamento_producto_id", "medicamento_manual", "medicamento_cantidad", "medicamento_indicaciones", "medicamento_observaciones"):
        data.setlist(name, [])
    for line in medications:
        if not isinstance(line, dict) or set(line) - _LINE_FIELDS:
            raise APIError("invalid_request", "Revisá las líneas de medicamentos.")
        product_id = line.get("producto_id")
        if product_id is not None and (isinstance(product_id, bool) or not isinstance(product_id, int) or not 0 < product_id <= 2**63 - 1):
            raise APIError("invalid_request", "Revisá el medicamento seleccionado.")
        for name, limit in (("medicamento_manual", 220), ("cantidad", 100), ("indicaciones", 16000), ("observaciones", 16000)):
            value = line.get(name, "")
            if not isinstance(value, str) or len(value) > limit or "\x00" in value:
                raise APIError("invalid_request", "Revisá el texto de los medicamentos.")
        data.appendlist("medicamento_producto_id", "" if product_id is None else str(product_id))
        for source, target in (("medicamento_manual", "medicamento_manual"), ("cantidad", "medicamento_cantidad"),
                               ("indicaciones", "medicamento_indicaciones"), ("observaciones", "medicamento_observaciones")):
            data.appendlist(target, line.get(source, ""))
    form = RecetaMedicaForm(data, empresa=request.empresa_erp, usuario=request.user)
    valid = form.is_valid()
    lines, errors = _extraer_lineas_receta(data, request.empresa_erp)
    if not lines and not (data.get("indicaciones") or "").strip():
        errors.append("Agregue al menos un medicamento o escriba las indicaciones generales.")
    for message in errors:
        form.add_error(None, message)
    if not valid or errors:
        write_forms.validation_error(form)
    return form, lines


def submit(request, payload, patient_id):
    patient_id = queries._positive_integer(patient_id, maximum=2**63 - 1)

    def save(context, fields):
        form, lines = _bound_form(request, context, fields)
        return _guardar_receta_formulario(form, request.empresa_erp, context.patient, request.user, lines).pk

    return mutations.execute(request, "recipe_create", patient_id, payload,
                             authorize=lambda: _context(request, patient_id, lock=True),
                             revision=lambda context: _revision(request, context), save=save, scope=_scope(patient_id))


def _templates(company):
    invalid = PlantillaRecetaDetalle.objects.filter(plantilla_id=OuterRef("pk"), producto_id__isnull=False).exclude(
        producto_id__in=productos_disponibles_receta(company).values("pk"))
    return PlantillaReceta.objects.filter(empresa=company, activa=True).alias(_invalid=Exists(invalid)).filter(_invalid=False)


def options(request, patient_id, field, q="", page=1, page_size=25):
    context = _context(request, patient_id)
    q, page, page_size = queries._parameters(q, page, page_size)
    if field == "producto":
        queryset = productos_disponibles_receta(request.empresa_erp).order_by("nombre", "pk")
        if q:
            queryset = queryset.filter(Q(nombre__icontains=q) | Q(codigo__icontains=q))
        serialize = lambda item: {"id": item.pk, "label": item.nombre}
    elif field == "manual":
        queryset = context.form.fields["manuales"].queryset.order_by("titulo", "pk")
        if q:
            queryset = queryset.filter(titulo__icontains=q)
        serialize = lambda item: {"id": item.pk, "label": item.titulo}
    elif field == "plantilla":
        queryset = _templates(request.empresa_erp).order_by("nombre", "pk")
        if q:
            queryset = queryset.filter(nombre__icontains=q)
        serialize = lambda item: {"id": item.pk, "label": item.nombre}
    else:
        raise ValueError("Este catálogo no está disponible.")
    return queries._page(queryset, page, page_size, "recipe_options", serialize)


def template_detail(request, patient_id, template_id):
    _context(request, patient_id)
    template_id = queries._positive_integer(template_id, maximum=2**63 - 1)
    template = get_object_or_404(_templates(request.empresa_erp).prefetch_related("detalles__producto"), pk=template_id)
    return {"data": {"id": template.pk, "label": template.nombre, "diagnostico": template.diagnostico,
                     "indicaciones_generales": template.indicaciones_generales, "observaciones": template.observaciones,
                     "medications": [_line(item) for item in template.detalles.all()]}}


def pdf(request, patient_id, recipe_id):
    patient, recipe = _recipe(request, patient_id, recipe_id, "recipe_pdf")
    content = _generar_receta_pdf_bytes(request.empresa_erp, patient, recipe,
                                      ocultar_datos_paciente=datos_paciente_limitados(request.user, request.empresa_erp))
    response = HttpResponse(content, content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="recipe-{recipe.pk}.pdf"'
    response["Cache-Control"] = "no-store, private"
    response["X-Content-Type-Options"] = "nosniff"
    return response
