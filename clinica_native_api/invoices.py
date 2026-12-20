"""Selected-company invoicing over the original POS save; GET never initializes."""
from copy import copy
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import re
import unicodedata
from django import forms
from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, IntegrityError, transaction
from django.db.models import Q
from django.http import Http404, QueryDict
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.html import strip_tags
from clinica.models import Paciente
from contabilidad.models import CuentaFinanciera
from core.access import puede_imprimir_facturas
from core.audit_context import audit_scope
from core.models import ConfiguracionAvanzadaEmpresa, Empresa, RegistroAuditoria
from core.read_only_permissions import rol_solo_lectura
from facturacion import views as original
from facturacion.mobile_payments import cuentas_cobro_app, validar_factura_cobro_app, _validar_cuenta_tercero
from facturacion.mobile_presentation import preparar_historial_factura_mobile
from facturacion.models import (BodegaInventario, CAI, Cliente, ConfiguracionFacturacionEmpresa,
    Factura, PagoFactura, Producto, TipoImpuesto)
from . import mutations, operations, product_writes, queries, workspace_contract, write_forms
from .errors import APIError

TITLES = {"invoices": "Facturas", "invoice_products": "Nuevo producto o servicio"}
_HEADERS = ("fecha", "metodo", "cuenta_financiera", "referencia")
_LINES = ("producto_id", "cantidad", "precio_unitario", "comentario")
_DECIMAL = re.compile(r"(?:0|[1-9][0-9]{0,9})(?:\.[0-9]{1,2})?\Z")


def permissions(request):
    flags = {key: False for key in ("invoices_read", "invoice_create", "invoice_product_create", "invoice_print",
        "workspace_operations_invoices", "workspace_operations_invoice_products")}
    if not operations._base(request):
        return flags
    company, user = request.empresa_erp, request.user
    flags["invoices_read"] = bool(user.tiene_permiso_erp("puede_ver_facturas", company)
        and operations._route(request, "facturas/", "GET"))
    flags["invoice_print"] = bool(puede_imprimir_facturas(user, company) and operations._route(request, "1/pdf/", "GET"))
    if getattr(settings, "CLINICA_NATIVE_WRITES_ENABLED", False) and not rol_solo_lectura(user, company, "facturacion"):
        flags["invoice_create"] = bool(company.tiene_modulo_activo("punto_venta") and operations._route(request, "pos/", "POST"))
        flags["invoice_product_create"] = bool(company.tiene_modulo_activo("punto_venta")
            and not rol_solo_lectura(user, company, "inventario") and operations._route(request, "pos/productos/crear-rapido/", "POST"))
    flags["workspace_operations_invoices"] = flags["invoices_read"] or flags["invoice_create"]
    flags["workspace_operations_invoice_products"] = flags["invoice_product_create"]
    return flags


def catalog(request):
    flags = permissions(request)
    return [{"family": "operations", "feature": feature, "title": title,
        "kind": "collection" if feature == "invoices" else "form",
        "can_read": feature == "invoices" and flags["invoices_read"],
        "can_create": flags["invoice_create" if feature == "invoices" else "invoice_product_create"],
        "can_configure": False} for feature, title in TITLES.items() if flags[f"workspace_operations_{feature}"]]


def _check(request, feature, action="read", record_id=None, patient_id=None):
    if feature not in TITLES or patient_id is not None:
        raise Http404
    if action == "read" and feature == "invoices":
        permission = "invoices_read"
    elif action == "create" and record_id is None:
        permission = "invoice_create" if feature == "invoices" else "invoice_product_create"
    else:
        raise PermissionDenied("Esta acción no está disponible.")
    if not permissions(request)[permission]:
        raise PermissionDenied("No tiene permiso para esta acción en la empresa activa.")
    return request.empresa_erp


def _products(company):
    return Producto.objects.filter(empresa=company, activo=True, eliminado=False).select_related("impuesto_predeterminado").order_by("nombre", "pk")


def _taxes():
    return TipoImpuesto.objects.filter(activo=True).order_by("nombre", "pk")


def _warehouses(company):
    return BodegaInventario.objects.filter(empresa=company, activa=True).order_by("tipo", "nombre", "pk")


def _accounts(company):
    return cuentas_cobro_app(company)


def _product_option(row, default_tax=None):
    tax = row.impuesto_predeterminado or default_tax
    return {"id": row.pk, "label": strip_tags(row.nombre), "details": {
        "codigo": row.codigo or "", "tipo_item": row.tipo_item, "precio": str(row.precio),
        "impuesto": str(tax.porcentaje if tax else Decimal("0.00")), "impuesto_id": tax.pk if tax else None}}


def _invoice(company, record_id):
    row = get_object_or_404(Factura.objects.filter(empresa=company).select_related("cliente", "vendedor"),
        pk=queries._positive_integer(record_id, maximum=2**63 - 1))
    # Imported references must not expose another company's fiscal metadata
    # through historical fallback properties, PDF rendering or external send.
    if row.cai_id and not CAI.objects.filter(empresa=company, pk=row.cai_id).exists():
        raise PermissionDenied("El CAI de la factura no corresponde a la empresa activa.")
    validar_factura_cobro_app(company, row)
    foreign = row.lineas.exclude(producto__isnull=True).exclude(producto__empresa=company)
    if foreign.exists():
        origin = getattr(row, "gasto_adicional_origen", None)
        if not origin or origin.empresa_id != company.pk or origin.factura_id != row.pk:
            raise PermissionDenied("Las líneas no corresponden a la empresa de la factura.")
        from clinica.catalogo_gastos_adicionales import productos_gastos_adicionales
        allowed = productos_gastos_adicionales(company, solo_disponibles=False).filter(
            pk__in=origin.lineas.values("producto_id")).values("pk")
        if foreign.exclude(producto_id__in=allowed).exists():
            raise PermissionDenied("Las líneas compartidas no corresponden al documento original.")
    return row


def _summary(row):
    digits = "".join(ch for ch in row.numero_factura or "" if ch.isdigit())[-4:]
    return {"number": row.numero_factura or "", "number_last4": digits or "S/N", "client_name": row.cliente.nombre,
        "total": str(row.total), "currency": row.moneda, "date": row.fecha_emision.isoformat(),
        "state": row.estado, "state_label": row.get_estado_display()}


def _normalize(value):
    return "".join(ch for ch in unicodedata.normalize("NFD", value or "") if not unicodedata.combining(ch)).casefold().strip()


def listing(request, feature="invoices", *, q="", page=1, page_size=25, patient_id=None):
    company = _check(request, feature, patient_id=patient_id)
    q, page, page_size = queries._parameters(q, page, page_size)
    rows = Factura.objects.filter(empresa=company).select_related("cliente").order_by("-fecha_emision", "-pk")
    # Fail closed before filtering imported inconsistent relations; never reveal
    # a foreign client's name through search or repair the invoice implicitly.
    for pk in rows.values_list("pk", flat=True).iterator(chunk_size=200):
        _invoice(company, pk)
    terms = _normalize(q).split()
    if terms:
        ids = [pk for pk, name in rows.values_list("pk", "cliente__nombre").iterator(chunk_size=200)
            if all(term in _normalize(name) for term in terms)]
        rows = rows.filter(pk__in=ids)
    total, start = rows.count(), (page - 1) * page_size
    selected = list(rows[start:start + page_size + 1])
    flags, items = permissions(request), []
    for row in selected[:page_size]:
        _invoice(company, row.pk)
        items.append({"id": row.pk, "title": row.numero_factura or "Sin número · Borrador", "subtitle": row.cliente.nombre,
            **_summary(row), "can_edit": False, "can_open_detail": True, "can_document": flags["invoice_print"]})
    more = len(selected) > page_size
    return {"data": {"title": TITLES[feature], "items": items, "can_create": flags["invoice_create"]},
        "meta": {"page": page, "page_size": page_size, "total": total, "has_more": more,
                 "next_page": page + 1 if more else None}}


def detail(request, feature, record_id, *, patient_id=None):
    company = _check(request, feature, patient_id=patient_id)
    row = _invoice(company, record_id)
    lines = list(row.lineas.select_related("producto", "impuesto").order_by("pk"))
    fiscal = original._resumen_detallado(row.subtotal, row.resumen_fiscal())
    sections = [operations._section("Factura", [("Número", row.numero_factura or "Sin número · Borrador"),
        ("Estado", row.get_estado_display()), ("Estado del pago", row.get_estado_pago_display()),
        ("Fecha", row.fecha_emision), ("Vencimiento", row.fecha_vencimiento), ("Moneda", row.moneda)]),
        operations._section("Cliente", [("Nombre", row.cliente.nombre), ("RTN", row.cliente.rtn),
        ("Teléfono", row.cliente.telefono), ("Atendido por", (row.vendedor.get_full_name() or row.vendedor.username) if row.vendedor else "")])]
    sections += operations._line_sections((line.descripcion_visual, [("Cantidad", line.cantidad),
        ("Precio unitario", line.precio_unitario), ("Descuento %", line.descuento_porcentaje),
        ("Impuesto", line.impuesto.nombre), ("Total", line.total_linea), ("Nota", line.comentario)]) for line in lines)
    sections.append(operations._section("Resumen fiscal", [("Subtotal", fiscal["subtotal_bruto"]),
        ("Descuento", fiscal["descuento_total"]), ("Antes de impuesto", fiscal["subtotal_antes_impuesto"]),
        ("Impuesto", row.impuesto), ("Total", row.total), ("Pagado", row.total_pagado), ("Pendiente", row.saldo_pendiente)]))
    if row.orden_compra_exenta or row.registro_exonerado or row.registro_sag:
        sections.append(operations._section("Datos fiscales adicionales", [("Orden exenta", row.orden_compra_exenta),
            ("Registro exonerado", row.registro_exonerado), ("Registro SAG", row.registro_sag)]))
    audit = RegistroAuditoria.objects.filter(empresa=company, app_label="facturacion", modelo="factura", objeto_id=str(row.pk))
    history = RegistroAuditoria.objects.filter(empresa=company).filter(
        Q(app_label="facturacion", modelo="factura", objeto_id=str(row.pk))
        | Q(app_label="facturacion", identificador_solicitud__in=audit.exclude(identificador_solicitud__isnull=True)
            .values("identificador_solicitud"))).select_related("usuario").distinct()[:30]
    for event in preparar_historial_factura_mobile(history):
        pairs = [("Fecha", event["fecha"]), ("Usuario", event["usuario"]), ("Motivo", event.get("motivo", ""))]
        pairs += [(change["campo"], f"Anterior: {change['anterior']} · Nuevo: {change['nuevo']}")
            for change in event.get("cambios", [])]
        sections.append(operations._section(event["accion"], pairs))
    document = permissions(request)["invoice_print"]
    result = {"id": row.pk, "title": row.numero_factura or "Sin número · Borrador", "sections": sections,
        "can_edit": False, "can_document": document, "can_share": document,
        "invoice": {**_summary(row), "can_ticket": document, "lines": [{"id": line.pk,
            "description": line.descripcion_visual, "quantity": str(line.cantidad), "unit_price": str(line.precio_unitario),
            "discount_percent": str(line.descuento_porcentaje), "discount_amount": str(line.descuento_monto),
            "tax_name": line.impuesto.nombre, "tax_amount": str(line.impuesto_monto),
            "total": str(line.total_linea), "comment": line.comentario or ""} for line in lines]}}
    from . import invoice_actions, invoice_delivery
    result.update(invoice_actions.detail_metadata(request, row))
    result["delivery"] = invoice_delivery.status(request, row.pk)
    if invoice_delivery.available(request, row.pk):
        result["actions"].append({"action": "send", "label": "Enviar por WhatsApp"})
    return result


def _invoice_form(company):
    form = forms.Form(initial={"fecha": timezone.localdate(), "metodo": "efectivo", "referencia": ""})
    form.fields["fecha"] = forms.DateField(label="Fecha de factura", input_formats=["%Y-%m-%d"])
    form.fields["metodo"] = forms.ChoiceField(label="Método de pago", choices=PagoFactura.METODOS)
    form.fields["cuenta_financiera"] = forms.ModelChoiceField(label="Caja o banco", queryset=_accounts(company))
    form.fields["referencia"] = forms.CharField(label="Referencia", required=False, max_length=100)
    default = original._cuenta_financiera_por_defecto(form.fields["cuenta_financiera"].queryset, "efectivo")
    if default:
        form.initial["cuenta_financiera"] = default.pk
    return form


def _product_form(company):
    form = forms.Form(initial={"tipo_item": "producto", "controla_inventario": False})
    form.fields.update(nombre=forms.CharField(label="Nombre", max_length=255),
        codigo=forms.CharField(label="Código / barra", required=False, max_length=100),
        tipo_item=forms.ChoiceField(label="Tipo", choices=(("producto", "Producto"), ("servicio", "Servicio"))),
        precio=forms.DecimalField(label="Precio final", min_value=0, max_digits=12, decimal_places=2),
        impuesto_id=forms.ModelChoiceField(label="Impuesto", queryset=_taxes()),
        controla_inventario=forms.BooleanField(label="Controlar inventario y registrar existencia inicial", required=False),
        lote_inicial=forms.CharField(label="Lote inicial", required=False, max_length=100),
        vencimiento_lote=forms.DateField(label="Vencimiento", required=False, input_formats=["%Y-%m-%d"]),
        descripcion=forms.CharField(label="Descripción", required=False, max_length=16000, widget=forms.Textarea))
    for warehouse in _warehouses(company):
        form.fields[f"warehouse_{warehouse.pk}"] = forms.DecimalField(label=f"Existencia inicial · {warehouse.nombre}",
            required=False, min_value=0, max_digits=12, decimal_places=2)
    return form


@dataclass
class _Context:
    company: Empresa
    form: forms.Form
    feature: str


def _context(request, feature, action, record_id=None, patient_id=None, *, lock=False):
    company = _check(request, feature, action, record_id, patient_id)
    if feature == "invoices":
        config = ConfiguracionFacturacionEmpresa.objects.filter(empresa=company).first()
        if (config is None or config.precios_incluyen_impuesto != (company.slug in original.EMPRESAS_PRECIO_FINAL_CON_IMPUESTO)
                or not ConfiguracionAvanzadaEmpresa.objects.filter(empresa=company).exists()):
            raise APIError("form_unavailable", "La configuración de facturación no está disponible.", 503)
    if lock and not connection.in_atomic_block:
        raise RuntimeError("Invoice requires transaction")
    # Do not invert the original POS CAI -> accounting company lock order.
    return _Context(company, _invoice_form(company) if feature == "invoices" else _product_form(company), feature)


def _revision(request, context):
    digest, company = product_writes._digest, context.company
    state = {"company": company.pk, "actor": request.user.pk, "feature": context.feature,
        "products": digest(_products(company)), "taxes": digest(_taxes()), "warehouses": digest(_warehouses(company)),
        "flags": permissions(request)}
    if context.feature == "invoices":
        state.update(accounts=digest(_accounts(company)), clients=digest(Cliente.objects.filter(empresa=company)),
            patients=digest(Paciente.objects.filter(empresa=company)),
            config=digest(ConfiguracionFacturacionEmpresa.objects.filter(empresa=company)),
            advanced=digest(ConfiguracionAvanzadaEmpresa.objects.filter(empresa=company)))
    return mutations.fingerprint(state)


def prepare(request, feature, action, record_id=None, patient_id=None):
    context = _context(request, feature, action, record_id, patient_id)
    revision = _revision(request, context)
    scope = workspace_contract.scope("operations", feature, action)
    key = mutations.issue(request, "workspace_save", None, revision, scope=scope)
    schema = write_forms.form_schema(context.form, [(TITLES[feature], tuple(context.form.fields))],
        resource_id=None, revision=revision, submission_key=key, exact_decimal_types=True)
    schema.update(scope=scope, title="Facturación rápida" if feature == "invoices" else TITLES[feature])
    if feature == "invoices":
        schema["sections"][0]["fields"].insert(0, {"name": "client_ref", "label": "Paciente o cliente",
            "type": "relation", "required": True, "read_only": False, "value": None, "lookup": {"field": "client_ref"}})
        line = forms.Form()
        line.fields.update(producto_id=forms.ModelChoiceField(label="Producto o servicio", queryset=_products(context.company)),
            cantidad=forms.DecimalField(label="Cantidad", min_value=Decimal("0.01"), max_digits=12, decimal_places=2, initial="1.00"),
            precio_unitario=forms.DecimalField(label="Precio / monto", min_value=0, max_digits=12, decimal_places=2),
            comentario=forms.CharField(label="Nota", required=False, max_length=1000, widget=forms.Textarea))
        line_schema = write_forms.form_schema(line, [("Servicios y productos", _LINES)], resource_id=None,
            revision=revision, submission_key=key, exact_decimal_types=True)
        schema["invoice"] = {"lines": [], "max_lines": 100,
            "prices_include_tax": context.company.slug in original.EMPRESAS_PRECIO_FINAL_CON_IMPUESTO,
            "can_create_product": permissions(request)["invoice_product_create"], "client_lookup": True,
            "line_fields": line_schema["sections"][0]["fields"]}
        schema["submit_confirmation"] = {"always": True, "value": None, "title": "Revisar y generar factura", "message":
            "Se emitirá la factura, se registrará el cobro y se aplicará el inventario con el proceso POS existente. Confirmá los datos.",
            "confirm_label": "Generar factura"}
    return schema


def _client_options(company, q):
    if len(q.strip()) < 2:
        return []
    digits = original._solo_digitos(q)
    def matches(row, fields):
        values = [getattr(row, field) or "" for field in fields]
        exact = bool(digits and any(original._solo_digitos(value) == digits for value in values))
        found = exact or any(_normalize(q) in _normalize(str(value)) for value in values)
        return exact, found or bool(digits and any(digits in original._solo_digitos(value) for value in values))
    result = []
    clients = Cliente.objects.filter(empresa=company, activo=True).exclude(nombre__iexact="Consumidor Final").order_by("nombre", "pk")
    for row in clients.iterator(chunk_size=200):
        exact, found = matches(row, ("nombre", "rtn", "telefono", "telefono_whatsapp", "correo"))
        if found:
            result.append((0 if exact else 1, "client", row.pk))
    matched_clients = {pk for _, _, pk in result}
    for row in Paciente.objects.filter(empresa=company, activo=True).select_related("cliente").order_by("nombre", "pk").iterator(chunk_size=200):
        exact, found = matches(row, ("nombre", "primer_nombre", "segundo_nombre", "primer_apellido", "segundo_apellido",
            "identidad", "telefono", "whatsapp", "celular_2", "correo"))
        client = row.cliente if row.cliente_id in matched_clients else None
        current = {"nombre": row.nombre or "Paciente sin nombre", "rtn": row.identidad or "",
            "telefono": row.telefono or row.whatsapp or row.celular_2 or "",
            "telefono_whatsapp": row.whatsapp or row.telefono or "", "correo": row.correo or ""}
        if client and all((getattr(client, field) or "") == value for field, value in current.items()):
            continue
        if found:
            result.append((2 if exact else 3, "patient", row.pk))
    # Retain only technical references while ranking/counting; project personal
    # fields for the requested page, not every matching patient in the tenant.
    return [(kind, pk) for _, kind, pk in sorted(result, key=lambda pair: pair[0])]


def options(request, feature, action, field, *, record_id=None, patient_id=None, q="", page=1, page_size=25):
    context = _context(request, feature, action, record_id, patient_id)
    q, page, page_size = queries._parameters(q, page, page_size)
    company = context.company
    if feature == "invoices" and field == "client_ref":
        references = _client_options(company, q)
        start, total = (page - 1) * page_size, len(references)
        page_refs = references[start:start + page_size]
        clients = Cliente.objects.filter(empresa=company, pk__in=[pk for kind, pk in page_refs if kind == "client"]).in_bulk()
        patients = Paciente.objects.filter(empresa=company, pk__in=[pk for kind, pk in page_refs if kind == "patient"]).in_bulk()
        selected = []
        for kind, pk in page_refs:
            row = (clients if kind == "client" else patients).get(pk)
            if row is None:
                raise APIError("revision_conflict", "El catálogo cambió. Volvé a buscar el paciente.", 409)
            selected.append({"id": pk, "kind": kind, "label": row.nombre,
                "details": {"rtn": (row.rtn if kind == "client" else row.identidad) or "",
                    "telefono": (row.telefono or row.telefono_whatsapp if kind == "client" else row.telefono or row.whatsapp or row.celular_2) or ""}})
    elif feature == "invoices" and field == "producto_id":
        rows = _products(company)
        if q:
            rows = rows.filter(Q(nombre__icontains=q) | Q(codigo__icontains=q))
        default = _taxes().first()
        start, total = (page - 1) * page_size, rows.count()
        selected = [_product_option(row, default) for row in rows[start:start + page_size]]
    elif field in context.form.fields and isinstance(context.form.fields[field], forms.ModelChoiceField):
        source = context.form.fields[field]
        rows = source.queryset
        if q:
            rows = rows.filter(nombre__icontains=q)
        start, total = (page - 1) * page_size, rows.count()
        selected = [{"id": row.pk, "label": strip_tags(str(source.label_from_instance(row))),
            "details": {"tipo": row.tipo} if isinstance(row, CuentaFinanciera) else {"porcentaje": str(row.porcentaje)}} for row in rows[start:start + page_size]]
    else:
        raise APIError("invalid_request", "Este catálogo no está disponible.")
    return {"data": {"items": selected}, "meta": {"page": page, "page_size": page_size,
        "total": total, "has_more": start + page_size < total, "next_page": page + 1 if start + page_size < total else None}}


def _scalar_id(value):
    if not isinstance(value, str) or len(value) > 19 or not value.isascii() or not value.isdecimal() or value.startswith("0"):
        raise APIError("invalid_request", "Revisá la selección del formulario.")
    return queries._positive_integer(value, maximum=2**63 - 1)


def _decimal(value, *, positive=False):
    if not isinstance(value, str) or not _DECIMAL.fullmatch(value) or positive and Decimal(value) <= 0:
        raise APIError("invalid_request", "Revisá la cantidad o el precio.")
    return value


def _save_invoice(request, context, fields):
    if set(fields) != {*_HEADERS, "client_ref", "lines"}:
        raise APIError("invalid_request", "Revisá los campos de la factura.")
    data = write_forms.read_values(context.form, {key: fields[key] for key in _HEADERS})
    form = _invoice_form(context.company)
    form.data, form.is_bound = data, True
    if not form.is_valid():
        write_forms.validation_error(form)
    ref, lines = fields["client_ref"], fields["lines"]
    if (not isinstance(ref, dict) or set(ref) != {"kind", "id"} or not isinstance(ref["kind"], str) or ref["kind"] not in {"client", "patient"}
            or not workspace_contract.positive_id(ref["id"])):
        raise APIError("invalid_request", "Seleccioná el paciente o cliente.")
    if not isinstance(lines, list) or not 1 <= len(lines) <= 100:
        raise APIError("invalid_request", "Agregá entre uno y cien productos.")
    items = []
    for line in lines:
        if not isinstance(line, dict) or set(line) != set(_LINES):
            raise APIError("invalid_request", "Revisá los campos del producto.")
        pk = _scalar_id(line["producto_id"])
        product = get_object_or_404(_products(context.company), pk=pk)
        product_writes.validate_product_state(context.company, product)
        if not isinstance(line["comentario"], str) or len(line["comentario"]) > 1000 or "\x00" in line["comentario"]:
            raise APIError("invalid_request", "La nota del producto no es válida.")
        items.append({"producto_id": pk, "cantidad": _decimal(line["cantidad"], positive=True),
            "precio_unitario": _decimal(line["precio_unitario"]), "comentario": line["comentario"]})
    if ref["kind"] == "patient":
        patient = get_object_or_404(Paciente.objects.select_for_update().filter(empresa=context.company, activo=True), pk=ref["id"])
        if patient.cliente_id and not Cliente.objects.filter(pk=patient.cliente_id, empresa=context.company).exists():
            raise PermissionDenied("El vínculo del paciente no corresponde a esta empresa.")
        if patient.cliente_id:
            _validar_cuenta_tercero(Cliente.objects.filter(pk=patient.cliente_id), context.company)
        client = original._cliente_desde_paciente_pos(patient)
    else:
        client = get_object_or_404(Cliente.objects.filter(empresa=context.company, activo=True), pk=ref["id"])
    _validar_cuenta_tercero(Cliente.objects.filter(pk=client.pk), context.company)
    payload = {"cliente_id": client.pk, "fecha": data["fecha"], "metodo": data["metodo"],
        "cuenta_financiera": data["cuenta_financiera"], "referencia": data["referencia"] or "Factura rápida app", "items": items}
    if payload["metodo"] == "efectivo":
        payload["monto_recibido"] = str(sum((Decimal(line["cantidad"]) * Decimal(line["precio_unitario"]) for line in items), Decimal("0")))
    invoice, _, _ = original._guardar_venta_pos(context.company, request.user, payload,
        productos_qs=_products(context.company), impuesto_default=_taxes().first(), cuentas_financieras=_accounts(context.company),
        modo_catalogo_rumi=False, cliente_obligatorio=original._pos_cliente_obligatorio(context.company),
        precios_incluyen_impuesto=context.company.slug in original.EMPRESAS_PRECIO_FINAL_CON_IMPUESTO)
    return invoice.pk


def _save_product(request, context, fields):
    data = write_forms.read_values(context.form, fields)
    form = _product_form(context.company)
    form.data, form.is_bound = data, True
    if not form.is_valid():
        write_forms.validation_error(form)
    clean = form.cleaned_data
    payload = {key: value for key, value in data.items() if not key.startswith("warehouse_")}
    payload["controla_inventario"] = clean["controla_inventario"] and clean["tipo_item"] != "servicio"
    payload["bodegas"] = {str(row.pk): data.get(f"warehouse_{row.pk}", "0") for row in _warehouses(context.company)}
    product, _ = original._guardar_producto_rapido_pos(context.company, request.user, payload)
    return product.pk


def submit(request, feature, action, payload, record_id=None, patient_id=None):
    scope = workspace_contract.scope("operations", feature, action, record_id, patient_id)
    def save(context, fields):
        try:
            with transaction.atomic(), audit_scope(user=request.user, reason="Facturación rápida desde aplicación clínica nativa"):
                return _save_invoice(request, context, fields) if feature == "invoices" else _save_product(request, context, fields)
        except (ValidationError, InvalidOperation, ValueError, IntegrityError) as error:
            message = "; ".join(error.messages) if isinstance(error, ValidationError) else "No se pudo registrar la factura o producto. Revisá los datos y la configuración fiscal."
            # The original exception leaves the complete mutation transaction.
            form = forms.Form(data={})
            form.add_error(None, message)
            write_forms.validation_error(form)
    result = mutations.execute(request, "workspace_save", record_id, payload,
        authorize=lambda: _context(request, feature, action, record_id, patient_id, lock=True),
        revision=lambda context: _revision(request, context), save=save, scope=scope)
    if feature == "invoice_products":
        product = get_object_or_404(_products(request.empresa_erp), pk=result["id"])
        result["product"] = _product_option(product, _taxes().first())
    return result


def document(request, feature, record_id, *, patient_id=None, kind="pdf"):
    if feature != "invoices" or patient_id is not None or not permissions(request)["invoice_print"]:
        raise PermissionDenied("No tiene permiso para imprimir o descargar facturas.")
    company = request.empresa_erp
    row = _invoice(company, record_id)
    if kind not in {"pdf", "ticket"}:
        raise APIError("invalid_request", "El documento no está disponible.")
    # Both the protected renderer and its nested context use get_or_create.
    if (not ConfiguracionFacturacionEmpresa.objects.filter(empresa=company).exists()
            or not ConfiguracionAvanzadaEmpresa.objects.filter(empresa=company).exists()):
        raise APIError("document_unavailable", "La configuración del documento no está disponible.", 503)
    adapter = copy(request)
    adapter.method, adapter.GET, adapter.POST = "GET", QueryDict("app=1"), QueryDict("")
    adapter.path = "/native-invoice-document/"
    renderer = original.vista_previa_factura_pdf if kind == "ticket" else original.descargar_factura_pdf
    response = renderer(adapter, company.slug, row.pk)
    response["Content-Disposition"] = f'attachment; filename="invoice-{row.pk}.pdf"'
    return response
