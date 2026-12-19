"""Company-scoped native suppliers, original purchase registration and receipts.

No invoice, payment, cancellation, fiscal editor or accounting API is exposed.
Purchase application (when originally authorized) uses the exact existing save.
"""

from copy import copy
from dataclasses import dataclass

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection
from django.db.models import Q
from django.forms import inlineformset_factory, modelform_factory
from django.http import Http404, QueryDict
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.html import strip_tags

from core.access import interfaz_clinica_activa, permiso_facturacion_accion, permiso_facturacion_desde_ruta
from core.audit_context import audit_scope
from core.clinical_permissions import permiso_facturacion_clinico_granular, rol_acciones_v3, rol_clinico_granular
from core.models import Empresa
from core.read_only_permissions import rol_solo_lectura
from facturacion.forms import ProveedorForm
from facturacion.mobile_purchases import (
    altas_rapidas_compra_app, compras_disponibles_app, crear_compra_disponible_app,
    cuentas_compra_app, puede_aplicar_compra_app, validar_compra_app,
    validar_relaciones_compras_app,
)
from facturacion.mobile_receipts import _validar_recibos_app, recibos_disponibles_app, validar_recibo_app
from facturacion.mobile_suppliers import _validar_proveedores_app, proveedores_disponibles_app, validar_proveedor_app
from facturacion.models import CompraInventario, LineaCompraInventario, Producto, Proveedor, ReciboPago, TipoImpuesto
from facturacion import views as original

from . import mutations, queries, workspace_contract, write_forms
from .auth import ALLOWED_COMPANIES
from .errors import APIError


TITLES = {"suppliers": "Proveedores", "purchases": "Compras", "receipts": "Recibos"}
HEADERS = ("proveedor", "proveedor_nombre", "referencia_documento", "fecha_documento",
           "condicion_pago", "metodo_pago", "cuenta_financiera_pago", "dias_credito",
           "fecha_vencimiento", "observacion", "estado")
LINES = ("producto", "cantidad", "costo_unitario", "descuento_porcentaje", "comentario", "impuesto")
_READ = {"suppliers": "suppliers_read", "purchases": "purchases_read", "receipts": "receipts_read"}


def _base(request):
    user, company = getattr(request, "user", None), getattr(request, "empresa_erp", None)
    return bool(user and getattr(user, "is_authenticated", False) and getattr(user, "is_active", False)
        and not getattr(user, "retirado_control", False) and company and company.slug in ALLOWED_COMPANIES
        and company.activa and interfaz_clinica_activa(company) and user.puede_acceder_empresa(company)
        and (user.is_superuser or company.licencia_operativa) and company.tiene_modulo_activo("facturacion"))


def _route(request, path, method="POST"):
    user, company = request.user, request.empresa_erp
    if user.is_superuser or user.es_administrador_empresa:
        return True
    role, v3 = rol_clinico_granular(user, company), rol_acciones_v3(user, company)
    action = (permiso_facturacion_clinico_granular(path, method, v3=True) if v3 else
              permiso_facturacion_clinico_granular(path, method, v3=False) if role and role.usa_permisos_clinicos_v2
              else permiso_facturacion_accion(path))
    permission = action or permiso_facturacion_desde_ruta(path)
    return bool(permission and user.tiene_permiso_erp(permission, company))


def permissions(request):
    flags = {key: False for key in (*_READ.values(), "supplier_create", "supplier_edit", "purchase_create")}
    if _base(request):
        company = request.empresa_erp
        supplier = proveedores_disponibles_app(request, company)
        flags.update(suppliers_read=supplier["ver"] and _route(request, "proveedores/", "GET"),
            purchases_read=compras_disponibles_app(request, company) and _route(request, "inventario/compras/", "GET"),
            receipts_read=recibos_disponibles_app(request, company) and _route(request, "recibos/", "GET"))
        if getattr(settings, "CLINICA_NATIVE_WRITES_ENABLED", False):
            writable = not rol_solo_lectura(request.user, company, "inventario")
            flags.update(supplier_create=writable and supplier["crear"] and _route(request, "proveedores/crear/"),
                supplier_edit=writable and supplier["editar"] and _route(request, "proveedores/1/editar/"),
                purchase_create=crear_compra_disponible_app(request, company) and _route(request, "inventario/compras/crear/"))
    for feature in TITLES:
        flags[f"workspace_operations_{feature}"] = bool(flags[_READ[feature]] or
            (feature == "suppliers" and (flags["supplier_create"] or flags["supplier_edit"])) or
            (feature == "purchases" and flags["purchase_create"]))
    return flags


def catalog(request):
    flags = permissions(request)
    return [{"family": "operations", "feature": feature, "title": title, "kind": "collection",
        "can_read": flags[_READ[feature]], "can_create": flags.get("supplier_create" if feature == "suppliers" else "purchase_create" if feature == "purchases" else "", False),
        "can_configure": False} for feature, title in TITLES.items() if flags[f"workspace_operations_{feature}"]]


def _check(request, feature, action="read", patient_id=None):
    if feature not in TITLES or patient_id is not None:
        raise Http404
    key = _READ[feature] if action == "read" else {("suppliers", "create"): "supplier_create",
        ("suppliers", "edit"): "supplier_edit", ("purchases", "create"): "purchase_create"}.get((feature, action))
    if key is None or not permissions(request).get(key):
        raise PermissionDenied("No tiene permiso para esta acción de la empresa activa.")
    return request.empresa_erp


def _scope(feature, action, record_id=None):
    return workspace_contract.scope("operations", feature, action, record_id)


def _id(value):
    return queries._positive_integer(value, maximum=2**63 - 1)


def _records(company, feature):
    if feature == "suppliers":
        rows = Proveedor.objects.filter(empresa=company, cliente_contable__isnull=True)
        _validar_proveedores_app(rows, company)
    elif feature == "purchases":
        rows = CompraInventario.objects.filter(empresa=company)
        validar_relaciones_compras_app(company, rows)
    else:
        rows = ReciboPago.objects.filter(empresa=company)
        _validar_recibos_app(rows, company)
    return rows


def listing(request, feature, *, q="", page=1, page_size=25, patient_id=None):
    company = _check(request, feature, patient_id=patient_id)
    q, page, page_size = queries._parameters(q, page, page_size)
    rows = _records(company, feature)
    if feature == "suppliers":
        if q:
            rows = rows.filter(Q(nombre__icontains=q) | Q(rtn__icontains=q) | Q(contacto__icontains=q))
        rows = rows.order_by("nombre", "pk")
    elif feature == "purchases":
        if q:
            rows = rows.filter(Q(numero_compra__icontains=q) | Q(proveedor_nombre__icontains=q) | Q(referencia_documento__icontains=q))
        rows = rows.order_by("-fecha_documento", "-pk")
    else:
        if q:
            rows = rows.filter(Q(numero_recibo__icontains=q) | Q(cliente__nombre__icontains=q) | Q(referencia__icontains=q) | Q(concepto__icontains=q))
        rows = rows.select_related("cliente", "pago").order_by("-fecha_creacion", "-pk")
    total, start = rows.count(), (page - 1) * page_size
    page_rows = list(rows[start:start + page_size + 1])
    flags = permissions(request)
    def item(row):
        title = row.nombre if feature == "suppliers" else row.numero_compra if feature == "purchases" else row.numero_recibo
        subtitle = (row.rtn or "") if feature == "suppliers" else row.proveedor_nombre if feature == "purchases" else row.cliente.nombre
        return {"id": row.pk, "title": title or str(row.pk), "subtitle": subtitle,
                "can_edit": feature == "suppliers" and flags["supplier_edit"], "can_open_detail": True}
    more = len(page_rows) > page_size
    return {"data": {"title": TITLES[feature], "items": [item(row) for row in page_rows[:page_size]],
            "can_create": flags.get("supplier_create" if feature == "suppliers" else "purchase_create" if feature == "purchases" else "", False)},
        "meta": {"page": page, "page_size": page_size, "total": total, "has_more": more, "next_page": page + 1 if more else None}}


def _section(title, pairs):
    return {"title": title, "fields": [{"label": label, "value": "" if value is None else str(value)} for label, value in pairs]}


def _line_sections(rows):
    """Keep every line while respecting the shared native read DTO bounds."""
    sections, fields = [], []
    for index, (title, values) in enumerate(rows, 1):
        for label, value in values:
            if len(fields) == 300:
                sections.append(_section(f"Productos ({len(sections) + 1})", fields))
                fields = []
            fields.append((f"{index}. {title} · {label}", value))
        if len(sections) >= 39:
            raise APIError("document_unavailable", "El documento supera la capacidad de lectura nativa. No se omitió ninguna línea.", 503)
    if fields:
        sections.append(_section(f"Productos ({len(sections) + 1})", fields))
    return sections


def detail(request, feature, record_id, *, patient_id=None):
    company = _check(request, feature, patient_id=patient_id)
    row = get_object_or_404(_records(company, feature), pk=_id(record_id))
    if feature == "suppliers":
        title, edit = row.nombre, permissions(request)["supplier_edit"]
        sections = [_section("Proveedor", [(field.label, getattr(row, name)) for name, field in ProveedorForm().fields.items()])]
    elif feature == "purchases":
        title, edit = row.numero_compra or str(row.pk), False
        sections = [_section("Documento", [("Proveedor", row.proveedor_nombre), ("Fecha", row.fecha_documento),
            ("Referencia", row.referencia_documento), ("Estado", row.get_estado_display()), ("Total", row.total_documento), ("Observación", row.observacion)])]
        sections += _line_sections((line.producto.nombre, [("Cantidad", line.cantidad), ("Costo unitario", line.costo_unitario),
            ("Descuento %", line.descuento_porcentaje), ("Impuesto", line.impuesto.nombre if line.impuesto else "Exento"),
            ("Total", line.total_linea), ("Comentario", line.comentario)]) for line in row.lineas.select_related("producto", "impuesto"))
    else:
        title, edit = row.numero_recibo or str(row.pk), False
        sections = [_section("Recibo documental", [("Cliente", row.cliente.nombre), ("Fecha", row.fecha), ("Monto", row.monto),
            ("Método", row.get_metodo_display()), ("Referencia", row.referencia), ("Concepto", row.concepto),
            ("Estado", "Pago anulado" if row.pago.anulado else "Vigente")])]
    return {"id": row.pk, "title": title, "sections": sections, "can_edit": edit,
        "can_document": feature != "suppliers", "can_share": feature != "suppliers"}


@dataclass
class _Context:
    company: Empresa
    record: object
    form: object
    formset: object = None


def _purchase_forms(request, company, data=None):
    form_class = modelform_factory(CompraInventario, fields=HEADERS)
    states = [choice for choice in CompraInventario.ESTADOS if choice[0] != "anulada" and
              (choice[0] == "borrador" or puede_aplicar_compra_app(request, company))]
    suppliers = Proveedor.objects.filter(empresa=company, cliente_contable__isnull=True, activo=True).order_by("nombre")
    accounts = cuentas_compra_app(company)
    # Model DateField(default=timezone.now) holds a datetime before its first
    # save. Native date widgets need the same local day, never a timestamp.
    form = form_class(data, instance=CompraInventario(empresa=company), initial={"estado": "borrador", "fecha_documento": timezone.localdate()})
    original._configurar_compra_form(form, company, states, suppliers, accounts)
    default = original._cuenta_financiera_por_defecto(accounts, "efectivo")
    if default:
        form.fields["cuenta_financiera_pago"].initial = default.pk
    formset_class = inlineformset_factory(CompraInventario, LineaCompraInventario, fields=LINES,
        extra=1, can_delete=True, max_num=100, validate_max=True)
    formset = formset_class(data, instance=form.instance, prefix="lineas_compra")
    original._configurar_lineas_compra_formset(formset,
        Producto.objects.filter(empresa=company, activo=True, controla_inventario=True).order_by("nombre"),
        TipoImpuesto.objects.filter(activo=True).order_by("nombre"))
    return form, formset


def _context(request, feature, action, record_id=None, patient_id=None, *, lock=False):
    company = _check(request, feature, action, patient_id)
    if action == "create" and record_id is not None or action == "edit" and record_id is None:
        raise ValueError("Identificador incompatible con esta acción.")
    if lock:
        if not connection.in_atomic_block:
            raise RuntimeError("Operation requires transaction")
        company = Empresa.objects.select_for_update().get(pk=company.pk)
    record = None
    if feature == "suppliers":
        if record_id is not None:
            rows = Proveedor.objects.filter(empresa=company, cliente_contable__isnull=True)
            if lock:
                rows = rows.select_for_update()
            record = get_object_or_404(rows, pk=_id(record_id))
            validar_proveedor_app(company, record)
        return _Context(company, record, ProveedorForm(instance=record or Proveedor(empresa=company)))
    form, formset = _purchase_forms(request, company)
    return _Context(company, None, form, formset)


def _revision(request, context, feature):
    from .product_writes import _digest
    state = {"company": context.company.pk, "actor": request.user.pk, "feature": feature,
        "record": {field.attname: getattr(context.record, field.attname) for field in context.record._meta.concrete_fields} if context.record else None}
    if feature == "purchases":
        state.update(suppliers=_digest(context.form.fields["proveedor"].queryset),
            accounts=_digest(context.form.fields["cuenta_financiera_pago"].queryset),
            products=_digest(context.formset.forms[0].fields["producto"].queryset),
            taxes=_digest(context.formset.forms[0].fields["impuesto"].queryset),
            apply=puede_aplicar_compra_app(request, context.company))
    return mutations.fingerprint(state)


def prepare(request, feature, action, record_id=None, patient_id=None):
    context = _context(request, feature, action, record_id, patient_id)
    pk = context.record.pk if context.record else None
    scope = _scope(feature, action, pk)
    revision = _revision(request, context, feature)
    key = mutations.issue(request, "workspace_save", pk, revision, scope=scope)
    result = write_forms.form_schema(context.form, [(TITLES[feature], list(context.form.fields))],
        resource_id=pk, revision=revision, submission_key=key, exact_decimal_types=True)
    result["scope"] = scope
    if feature == "purchases":
        line_schema = write_forms.form_schema(context.formset.forms[0], [("Productos", list(LINES))],
            resource_id=None, revision=revision, submission_key=key, exact_decimal_types=True)
        quick = altas_rapidas_compra_app(request, context.company)
        result["purchase"] = {"lines": [], "line_fields": line_schema["sections"][0]["fields"], "max_lines": 100,
            "can_create_supplier": quick["proveedor"] and permissions(request)["supplier_create"],
            "can_create_product": quick["producto"]}
        if puede_aplicar_compra_app(request, context.company):
            result["submit_confirmation"] = {"field": "estado", "value": "aplicada",
                "title": "Aplicar compra", "message": "Se aplicará el inventario y, si es de contado, se conservará el pago automático del proceso existente. Confirmá los datos antes de continuar.",
                "confirm_label": "Confirmar aplicación"}
    return result


def options(request, feature, action, field, *, record_id=None, patient_id=None, q="", page=1, page_size=25):
    context = _context(request, feature, action, record_id, patient_id)
    if feature != "purchases" or field not in {"proveedor", "producto", "impuesto", "cuenta_financiera_pago"}:
        raise ValueError("Catálogo no disponible.")
    q, page, page_size = queries._parameters(q, page, page_size)
    source = context.form.fields[field] if field in context.form.fields else context.formset.forms[0].fields[field]
    rows = source.queryset.order_by("nombre", "pk")
    if q:
        rows = rows.filter(nombre__icontains=q)
    start, total = (page - 1) * page_size, rows.count()
    items = list(rows[start:start + page_size + 1])
    more = len(items) > page_size
    return {"data": {"items": [{"id": item.pk, "label": strip_tags(str(source.label_from_instance(item)))} for item in items[:page_size]]},
        "meta": {"page": page, "page_size": page_size, "total": total, "has_more": more, "next_page": page + 1 if more else None}}


def _purchase_data(context, fields):
    if not isinstance(fields, dict):
        raise APIError("invalid_request", "Revisá la compra.")
    lines = fields.get("lines")
    if not isinstance(lines, list) or not 1 <= len(lines) <= 100:
        raise APIError("invalid_request", "Agregá entre uno y cien productos.")
    data = write_forms.read_values(context.form, {key: value for key, value in fields.items() if key != "lines"})
    data["lineas_compra-TOTAL_FORMS"], data["lineas_compra-INITIAL_FORMS"] = str(len(lines)), "0"
    line_form = context.formset.forms[0]
    for index, line in enumerate(lines):
        if not isinstance(line, dict) or not line or set(line) - set(LINES):
            raise APIError("invalid_request", "Revisá los campos de los productos.")
        normalized = write_forms.read_values(line_form, line, allowed_names=LINES)
        for name in LINES:
            data[f"lineas_compra-{index}-{name}"] = normalized.get(name, "")
    original._normalizar_lineas_compra_post(data)
    return data


def submit(request, feature, action, payload, record_id=None, patient_id=None):
    pk = _id(record_id) if record_id is not None else None
    scope = _scope(feature, action, pk)
    def save(context, fields):
        if feature == "suppliers":
            form = ProveedorForm(write_forms.read_values(context.form, fields), instance=context.record or Proveedor(empresa=context.company))
            if not form.is_valid():
                write_forms.validation_error(form)
            with audit_scope(user=request.user, reason="Proveedor desde aplicación clínica nativa"):
                try:
                    return original._guardar_proveedor_formulario(form, context.company).pk
                except ValidationError as error:
                    form.add_error(None, error)
                    write_forms.validation_error(form)
        data = _purchase_data(context, fields)
        form, formset = _purchase_forms(request, context.company, data)
        header_ok, lines_ok = form.is_valid(), formset.is_valid()
        if header_ok:
            supplier = form.cleaned_data.get("proveedor")
            supplier_name = supplier.nombre if supplier else (form.cleaned_data.get("proveedor_nombre") or "").strip()
            if supplier:
                validar_proveedor_app(context.company, supplier)
            if not supplier_name:
                form.add_error("proveedor", "Seleccione o escriba el proveedor de la compra.")
            if form.cleaned_data["condicion_pago"] == "contado" and form.cleaned_data["estado"] == "aplicada" and not form.cleaned_data.get("cuenta_financiera_pago"):
                form.add_error("cuenta_financiera_pago", "Seleccione la cuenta financiera para cancelar esta compra de contado.")
        if not lines_ok:
            for index, line in enumerate(formset.forms):
                for name, errors in line.errors.items():
                    form.add_error(None, f"Producto {index + 1}: {line.fields[name].label if name in line.fields else 'línea'}: {'; '.join(errors)}")
            for error in formset.non_form_errors():
                form.add_error(None, error)
        if not header_ok or not lines_ok or form.errors:
            write_forms.validation_error(form)
        # Formsets treat entirely empty extra rows as valid; never create a
        # zero-line document or silently discard a malformed supplied row.
        valid_lines = [line for line in formset.forms if line.cleaned_data and not line.cleaned_data.get("DELETE")]
        if len(valid_lines) != len(fields["lines"]):
            form.add_error(None, "Todas las líneas deben incluir un producto válido.")
            write_forms.validation_error(form)
        for line in valid_lines:
            from .product_writes import validate_product_state
            validate_product_state(context.company, line.cleaned_data["producto"])
        with audit_scope(user=request.user, reason="Compra desde aplicación clínica nativa"):
            try:
                purchase, accounting_error, payment_error = original._guardar_compra_formulario(form, valid_lines, context.company, request.user, supplier_name)
            except ValidationError as error:
                form.add_error(None, error)
                write_forms.validation_error(form)
        if accounting_error or payment_error:
            return {"id": purchase.pk, "outcome": "saved_requires_review"}
        return purchase.pk
    result = mutations.execute(request, "workspace_save", pk, payload,
        authorize=lambda: _context(request, feature, action, pk, patient_id, lock=True),
        revision=lambda context: _revision(request, context, feature), save=save, scope=scope)
    if result.get("outcome") == "saved_requires_review":
        result["warnings"] = ["Documento guardado. Revisá la configuración administrativa del asiento automático original."]
    if feature == "suppliers":
        row = get_object_or_404(Proveedor, pk=result["id"], empresa=request.empresa_erp, cliente_contable__isnull=True)
        result["selected"] = {"id": row.pk, "label": row.nombre}
    return result


def document(request, feature, record_id, *, patient_id=None):
    company = _check(request, feature, patient_id=patient_id)
    pk = _id(record_id)
    if feature == "purchases":
        validar_compra_app(company, pk)
        renderer = original.descargar_compra_pdf
    elif feature == "receipts":
        validar_recibo_app(company, pk)
        renderer = original.descargar_recibo_pdf
    else:
        raise Http404
    # Invoke the unchanged protected renderer with its canonical app marker;
    # do not follow URLs, expose a session cookie or create payment documents.
    adapter = copy(request)
    adapter.method = "GET"
    adapter.GET, adapter.POST = QueryDict("app=1"), QueryDict("")
    adapter.path = "/native-document/"
    response = renderer(adapter, company.slug, pk)
    response["Content-Disposition"] = f'attachment; filename="{feature}-{pk}.pdf"'
    return response
