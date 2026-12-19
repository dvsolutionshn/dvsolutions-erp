"""Native internal clinical expense documents; never an invoice or payment API."""
import json
from dataclasses import dataclass
from decimal import Decimal

from django import forms
from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection
from django.db.models import Q
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.html import strip_tags

from core.access import gastos_adicionales_habilitados, interfaz_clinica_activa
from core.audit_context import audit_scope
from core.clinical_permissions import pacientes_solo_tarjetas
from core.models import Empresa
from core.read_only_permissions import rol_solo_lectura
from clinica.catalogo_gastos_adicionales import productos_gastos_adicionales
from clinica.forms_gastos_adicionales import GastoAdicionalForm, validar_lineas_gasto
from clinica.models import GastoAdicional, LineaGastoAdicional, Paciente, ProfesionalSalud
from clinica import views_gastos_adicionales as original
from facturacion.models import ConfiguracionFacturacionEmpresa, Factura, TipoImpuesto
from facturacion.views import EMPRESAS_PRECIO_FINAL_CON_IMPUESTO

from . import mutations, queries, workspace_contract, write_forms
from .auth import ALLOWED_COMPANIES
from .errors import APIError
from .operations import _line_sections, _section
from .product_writes import _digest


_HEADERS = ("paciente", "fecha", "tipo_cirugia", "observacion")
_LINE_NAMES = ("producto_id", "cantidad", "precio_unitario")


def permissions(request):
    user, company = getattr(request, "user", None), getattr(request, "empresa_erp", None)
    base = bool(user and getattr(user, "is_authenticated", False) and getattr(user, "is_active", False)
        and not getattr(user, "retirado_control", False) and company and company.slug in ALLOWED_COMPANIES
        and company.activa and interfaz_clinica_activa(company) and user.puede_acceder_empresa(company)
        and (user.is_superuser or company.licencia_operativa) and gastos_adicionales_habilitados(company)
        and not pacientes_solo_tarjetas(user, company))
    allowed = lambda name: bool(base and user.tiene_permiso_erp(name, company))
    writable = bool(base and not rol_solo_lectura(user, company, "clinica"))
    flags = {"clinical_expenses_read": allowed("puede_ver_gastos_adicionales"),
        "clinical_expense_create": bool(writable and getattr(settings, "CLINICA_NATIVE_WRITES_ENABLED", False) and allowed("puede_crear_gastos_adicionales")),
        "clinical_expense_edit": bool(writable and getattr(settings, "CLINICA_NATIVE_WRITES_ENABLED", False) and allowed("puede_editar_gastos_adicionales")),
        "clinical_expense_share": bool(writable and allowed("puede_enviar_gastos_adicionales"))}
    flags["workspace_clinical_expenses"] = any(flags.values())
    return flags


def catalog(request):
    flags = permissions(request)
    return [{"family": "clinical", "feature": "expenses", "title": "Gastos adicionales", "kind": "collection",
        "can_read": flags["clinical_expenses_read"], "can_create": flags["clinical_expense_create"], "can_configure": False}] if flags["workspace_clinical_expenses"] else []


def _check(request, feature, action="read"):
    if feature != "expenses":
        raise Http404
    key = {"read": "clinical_expenses_read", "create": "clinical_expense_create", "edit": "clinical_expense_edit", "share": "clinical_expense_share"}.get(action)
    if not key or not permissions(request).get(key):
        raise PermissionDenied("No tiene permiso para esta acción documental clínica.")
    return request.empresa_erp


def _patient(company, pk):
    if pk is None:
        return None
    return get_object_or_404(Paciente, pk=queries._positive_integer(pk, maximum=2**63 - 1), empresa=company)


def _records(company):
    rows = GastoAdicional.objects.filter(empresa=company)
    own_patients = Paciente.objects.filter(empresa=company).values("pk")
    own_professionals = ProfesionalSalud.objects.filter(empresa=company).values("pk")
    own_invoices = Factura.objects.filter(empresa=company).values("pk")
    line_rows = LineaGastoAdicional.objects.filter(gasto_id__in=rows.values("pk"))
    catalogue = productos_gastos_adicionales(company, solo_disponibles=False).values("pk")
    if (rows.exclude(paciente_id__in=own_patients).exists()
            or rows.filter(profesional_id__isnull=False).exclude(profesional_id__in=own_professionals).exists()
            or rows.filter(factura_id__isnull=False).exclude(factura_id__in=own_invoices).exists()
            or line_rows.exclude(producto_id__in=catalogue).exists()
            or line_rows.filter(producto__impuesto_predeterminado_id__isnull=False).exclude(producto__impuesto_predeterminado_id__in=TipoImpuesto.objects.values("pk")).exists()):
        raise PermissionDenied("El documento contiene relaciones incompatibles con su empresa.")
    return rows


def listing(request, feature="expenses", *, q="", page=1, page_size=25, patient_id=None):
    company = _check(request, feature)
    patient = _patient(company, patient_id)
    q, page, page_size = queries._parameters(q, page, page_size)
    rows = _records(company)
    if patient:
        rows = rows.filter(paciente=patient)
    if q:
        rows = rows.filter(Q(numero__icontains=q) | Q(paciente__nombre__icontains=q) | Q(paciente__identidad__icontains=q))
    rows = rows.select_related("paciente").order_by("-fecha", "-pk")
    total, start = rows.count(), (page - 1) * page_size
    items = list(rows[start:start + page_size + 1])
    flags = permissions(request)
    more = len(items) > page_size
    return {"data": {"title": "Gastos adicionales", "items": [{"id": row.pk, "title": row.numero,
        "subtitle": row.paciente.nombre, "can_edit": flags["clinical_expense_edit"] and row.editable,
        "can_open_detail": True} for row in items[:page_size]], "can_create": flags["clinical_expense_create"]},
        "meta": {"page": page, "page_size": page_size, "total": total, "has_more": more, "next_page": page + 1 if more else None}}


def _record(company, record_id, patient=None, lock=False):
    rows = _records(company)
    if patient:
        rows = rows.filter(paciente=patient)
    if lock:
        rows = rows.select_for_update()
    return get_object_or_404(rows, pk=queries._positive_integer(record_id, maximum=2**63 - 1))


def detail(request, feature, record_id, *, patient_id=None):
    company = _check(request, feature)
    row = _record(company, record_id, _patient(company, patient_id))
    sections = [_section("Documento interno no fiscal", [("Paciente", row.paciente.nombre), ("Fecha", row.fecha),
        ("Profesional", row.profesional_nombre), ("Cirugía", row.tipo_cirugia_label), ("Observación", row.observacion),
        ("Total", row.total), ("Estado", row.get_estado_display())])]
    sections += _line_sections((line.descripcion, [("Cantidad", line.cantidad), ("Precio unitario", line.precio_unitario),
        ("Subtotal", line.subtotal)]) for line in row.lineas.all())
    flags = permissions(request)
    return {"id": row.pk, "title": row.numero, "sections": sections,
        "can_edit": flags["clinical_expense_edit"] and row.editable,
        "can_document": True, "can_share": flags["clinical_expense_share"]}


def _form(company, record, patient, data=None):
    initial = {"fecha": timezone.localdate()}
    if record:
        initial.update({"paciente": record.paciente_id, "fecha": record.fecha,
                        "tipo_cirugia": record.tipo_cirugia, "observacion": record.observacion})
    if patient:
        initial["paciente"] = patient.pk
    form = GastoAdicionalForm(data, empresa=company, gasto=record, initial=initial)
    # Transport-only visibility: preserve every original queryset/validator and
    # the fixed Luis professional. Patient-bound entry cannot retarget anyone.
    form.fields["paciente"].widget = forms.Select()
    if patient:
        form.fields["paciente"].disabled = True
    return form


@dataclass
class _Context:
    company: Empresa
    record: object
    patient: object
    form: object


def _context(request, feature, action, record_id=None, patient_id=None, *, lock=False):
    company = _check(request, feature, action)
    workspace_contract.scope("clinical", "expenses", action, record_id, patient_id)
    if lock:
        if not connection.in_atomic_block:
            raise RuntimeError("Expense write requires transaction")
        company = Empresa.objects.select_for_update().get(pk=company.pk)
    if action == "create":
        configuration = ConfiguracionFacturacionEmpresa.objects.filter(empresa=company).first()
        # The original model calls _precios_incluyen_impuesto on creation. It
        # may initialize/normalize invoice configuration. Native documents do
        # not silently perform that unrelated setup: require its reviewed state.
        if configuration is None or configuration.precios_incluyen_impuesto != (company.slug in EMPRESAS_PRECIO_FINAL_CON_IMPUESTO):
            raise APIError("clinical_document_unavailable", "La configuración existente del documento requiere revisión administrativa. No se cambió ningún dato.", 503)
    patient = _patient(company, patient_id)
    record = _record(company, record_id, patient, lock) if record_id is not None else None
    if record and not record.editable:
        raise APIError("document_locked", "Este documento tiene factura asociada y conserva su historial original.", 409)
    return _Context(company, record, patient, _form(company, record, patient))


def _revision(request, context):
    row, company = context.record, context.company
    return mutations.fingerprint({"company": company.pk, "actor": request.user.pk, "patient": context.patient.pk if context.patient else None,
        "record": _digest(GastoAdicional.objects.filter(pk=row.pk)) if row else None,
        "lines": _digest(LineaGastoAdicional.objects.filter(gasto=row)) if row else None,
        "products": _digest(productos_gastos_adicionales(company, gasto=row)),
        "configuration": _digest(ConfiguracionFacturacionEmpresa.objects.filter(empresa=company)),
        "taxes": _digest(TipoImpuesto.objects.all()), "professionals": _digest(context.form.fields["profesional"].queryset)})


def _line_form(company, row):
    class LineForm(forms.Form):
        producto_id = forms.ModelChoiceField(label="Producto", queryset=productos_gastos_adicionales(company, gasto=row))
        cantidad = forms.DecimalField(label="Cantidad", max_digits=10, decimal_places=2, min_value=Decimal("0.01"))
        precio_unitario = forms.DecimalField(label="Precio unitario", max_digits=12, decimal_places=2, min_value=Decimal("0"))
    return LineForm()


def prepare(request, feature, action, record_id=None, patient_id=None):
    context = _context(request, feature, action, record_id, patient_id)
    pk = context.record.pk if context.record else None
    scope = workspace_contract.scope("clinical", "expenses", action, pk, patient_id)
    revision = _revision(request, context)
    key = mutations.issue(request, "workspace_save", pk, revision, scope=scope)
    schema = write_forms.form_schema(context.form, [("Documento clínico", _HEADERS)], resource_id=pk, revision=revision, submission_key=key)
    schema["scope"] = scope
    line_schema = write_forms.form_schema(_line_form(context.company, context.record), [("Productos", list(_LINE_NAMES))],
        resource_id=pk, revision=revision, submission_key=key, exact_decimal_types=True)
    lines = [{"producto_id": {"id": line.producto_id, "label": line.descripcion or line.producto.nombre},
        "cantidad": str(line.cantidad), "precio_unitario": str(line.precio_unitario)}
        for line in context.record.lineas.select_related("producto")] if context.record else []
    if len(lines) > 100:
        raise APIError("form_unavailable", "El documento excede la capacidad de edición. No se omitió ninguna línea.", 503)
    schema["line_form"] = {"field": "lines", "title": "Productos del documento", "lines": lines,
        "line_fields": line_schema["sections"][0]["fields"], "max_lines": 100,
        "can_create_supplier": False, "can_create_product": False}
    return schema


def options(request, feature, action, field, *, record_id=None, patient_id=None, q="", page=1, page_size=25):
    context = _context(request, feature, action, record_id, patient_id)
    q, page, page_size = queries._parameters(q, page, page_size)
    if field == "paciente":
        source = context.form.fields[field]
        rows = source.queryset
        if context.patient:
            rows = rows.filter(pk=context.patient.pk)
        if q:
            rows = rows.filter(Q(nombre__icontains=q) | Q(identidad__icontains=q) | Q(expediente_codigo__icontains=q))
    elif field == "producto_id":
        source = _line_form(context.company, context.record).fields[field]
        rows = source.queryset
        if q:
            rows = rows.filter(Q(nombre__icontains=q) | Q(codigo__icontains=q) | Q(descripcion__icontains=q))
    else:
        raise ValueError("Catálogo documental no válido.")
    rows = rows.order_by("nombre", "pk")
    total, start = rows.count(), (page - 1) * page_size
    items = list(rows[start:start + page_size + 1])
    more = len(items) > page_size
    return {"data": {"items": [{"id": item.pk, "label": strip_tags(str(source.label_from_instance(item)))} for item in items[:page_size]]},
        "meta": {"page": page, "page_size": page_size, "total": total, "has_more": more, "next_page": page + 1 if more else None}}


def submit(request, feature, action, payload, record_id=None, patient_id=None):
    scope = workspace_contract.scope("clinical", "expenses", action, record_id, patient_id)
    def save(context, fields):
        if not isinstance(fields, dict):
            raise APIError("invalid_request", "Revisá el documento.")
        data = write_forms.read_values(context.form, {key: value for key, value in fields.items() if key != "lines"}, allowed_names=_HEADERS)
        if "lines" in fields:
            raw_lines = fields["lines"]
        elif context.record:
            raw_lines = [{"producto_id": str(line.producto_id), "cantidad": str(line.cantidad), "precio_unitario": str(line.precio_unitario)} for line in context.record.lineas.all()]
        else:
            raw_lines = []
        if (not isinstance(raw_lines, list) or len(raw_lines) > 100 or any(not isinstance(line, dict)
                or set(line) != set(_LINE_NAMES) or any(not isinstance(value, str) or len(value) > 500 for value in line.values()) for line in raw_lines)):
            raise APIError("invalid_request", "Revisá las líneas del documento.")
        form = _form(context.company, context.record, context.patient, data)
        valid = form.is_valid()
        try:
            lines = validar_lineas_gasto(json.dumps(raw_lines), context.company, gasto=context.record)
        except ValidationError as error:
            form.add_error(None, error)
            lines = None
        if not valid or not lines:
            write_forms.validation_error(form)
        try:
            with audit_scope(user=request.user, reason="Documento clínico de gastos adicionales desde aplicación nativa"):
                row = original._guardar_gasto_formulario(form, lines, context.company, request.user, context.record)
        except ValidationError as error:
            form.add_error(None, error)
            write_forms.validation_error(form)
        return row.pk
    return mutations.execute(request, "workspace_save", record_id, payload,
        authorize=lambda: _context(request, feature, action, record_id, patient_id, lock=True),
        revision=lambda context: _revision(request, context), save=save, scope=scope)


def document(request, feature, record_id, *, patient_id=None):
    company = _check(request, feature)
    row = _record(company, record_id, _patient(company, patient_id))
    response = HttpResponse(original.generar_pdf_bytes(company, row), content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="clinical-document-{row.pk}.pdf"'
    response["Cache-Control"] = "private, no-store"
    return response
