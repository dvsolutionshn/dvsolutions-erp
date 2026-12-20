"""Native invoice commands over the original forms, parsers and atomic saves.

No HTML POST forwarding, configuration initialization, new fiscal rules or grants.
Completed receipts still reauthorize the actor, company and immutable action.
"""
from copy import copy
from dataclasses import dataclass
from decimal import InvalidOperation

from django import forms
from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction
from django.db.models import Q
from django.db.models.deletion import ProtectedError
from django.http import Http404, QueryDict
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.html import strip_tags

from core.audit_context import audit_scope
from core.models import ConfiguracionAvanzadaEmpresa
from core.read_only_permissions import rol_solo_lectura
from facturacion import views as original
from facturacion.anulacion_pagos import anular_pago_factura, puede_anular_pago
from facturacion.forms import CorreccionNumeroFacturaForm
from facturacion.mobile_payments import cobros_disponibles_app, _validar_cuenta_tercero
from facturacion.mobile_receipts import recibos_disponibles_app
from facturacion.models import CAI, Cliente, ConfiguracionFacturacionEmpresa, Factura, PagoFactura, Proveedor, ReciboPago

from . import invoice_action_contract, invoices, mutations, operations, product_writes, queries, write_forms
from .errors import APIError


TITLES = {"edit": "Editar factura", "date": "Corregir fecha", "fiscal": "Corrección fiscal histórica",
    "void": "Anular factura", "delete_draft": "Eliminar factura", "delete_historical": "Eliminar factura",
    "payment_create": "Registrar cobro", "payment_edit": "Corregir cobro", "payment_void": "Anular pago"}
_PERMISSIONS = {"edit": "puede_editar_facturas", "date": "puede_cambiar_fecha_factura",
    "fiscal": "puede_editar_facturas", "void": "puede_anular_facturas",
    "delete_draft": "puede_eliminar_borradores", "delete_historical": "puede_eliminar_facturas",
    "payment_create": "puede_registrar_pagos_clientes", "payment_edit": "puede_registrar_pagos_clientes"}
_PATHS = {"edit": "1/editar/", "date": "1/cambiar-fecha/", "fiscal": "1/corregir-numero/",
    "void": "1/anular/", "delete_draft": "1/eliminar-borrador/", "delete_historical": "1/eliminar/",
    "payment_create": "1/pago/", "payment_edit": "1/pago/1/editar/", "payment_void": "1/pago/1/anular/"}
_PAYMENT_BOUND = {"payment_edit", "payment_void"}
_LINE_FIELDS = ("producto", "cantidad", "precio_unitario", "descuento_porcentaje", "comentario", "impuesto")
_MODES = ("efectivo", "tarjeta", "transferencia")


def _configuration(company):
    config = ConfiguracionFacturacionEmpresa.objects.filter(empresa=company).first()
    advanced = ConfiguracionAvanzadaEmpresa.objects.filter(empresa=company).first()
    if (config is None or config.precios_incluyen_impuesto != (company.slug in original.EMPRESAS_PRECIO_FINAL_CON_IMPUESTO)
            or advanced is None):
        raise APIError("form_unavailable", "La configuración de facturación no está disponible.", 503)
    return advanced


def permissions(request):
    flags = {f"invoice_action_{action}": False for action in TITLES}
    if not (operations._base(request) and getattr(settings, "CLINICA_NATIVE_WRITES_ENABLED", False)
            and not rol_solo_lectura(request.user, request.empresa_erp, "facturacion")):
        return flags
    company, user = request.empresa_erp, request.user
    try:
        advanced = _configuration(company)
    except APIError:
        return flags
    for action in TITLES:
        allowed = puede_anular_pago(user, company) if action == "payment_void" else user.tiene_permiso_erp(_PERMISSIONS[action], company)
        if action in {"payment_create", "payment_edit"}:
            allowed = allowed and cobros_disponibles_app(request, company)
        if action == "fiscal":
            allowed = allowed and advanced.permite_gestion_fiscal_historica
        flags[f"invoice_action_{action}"] = bool(allowed and operations._route(request, _PATHS[action], "POST"))
    return flags


def _scope(invoice_id, action, payment_id):
    return invoice_action_contract.scope(invoice_id, action, payment_id, allow_send=False)


def _eligible(row, action, advanced, payment=None):
    if action == "edit":
        return row.estado != "anulada" and not row.tiene_notas_credito_activas
    if action == "fiscal":
        return advanced.permite_gestion_fiscal_historica and row.estado == "emitida"
    if action == "delete_draft":
        return row.estado == "borrador" and not row.numero_factura
    if action == "delete_historical":
        return bool((row.estado == "borrador" and not row.numero_factura) or (
            advanced.permite_gestion_fiscal_historica and not row.tiene_pagos_registrados
            and not row.recibos_pago.exists() and not row.tiene_notas_credito_activas
            and not row.correcciones_numero.exists()))
    if action == "payment_create":
        return row.estado != "anulada" and row.saldo_pendiente > 0
    if action in _PAYMENT_BOUND:
        return row.estado != "anulada" and payment is not None and not payment.anulado
    return row.estado != "anulada"


def _validate_relations(company, row):
    if row.empresa_id != company.pk or (row.cai_id and not CAI.objects.filter(empresa=company, pk=row.cai_id).exists()):
        raise PermissionDenied("El CAI de la factura no corresponde a la empresa activa.")


def detail_metadata(request, row):
    _validate_relations(request.empresa_erp, row)
    flags = permissions(request)
    advanced = _configuration(request.empresa_erp) if any(flags.values()) else None
    actions = [{"action": action, "label": TITLES[action]} for action in TITLES
        if action not in _PAYMENT_BOUND and flags[f"invoice_action_{action}"] and _eligible(row, action, advanced)]
    # The old app prefers its draft route when both delete permissions exist.
    if any(item["action"] == "delete_draft" for item in actions):
        actions = [item for item in actions if item["action"] != "delete_historical"]
    can_use = bool(invoices.permissions(request)["invoices_read"] and cobros_disponibles_app(request, request.empresa_erp))
    payments = []
    if can_use:
        invoices._invoice(request.empresa_erp, row.pk)
        for payment in row.pagos_facturacion.filter(anulado=False).select_related("cuenta_financiera", "cajero").order_by("fecha", "pk"):
            can_receipt = bool(recibos_disponibles_app(request, request.empresa_erp)
                and operations._route(request, "recibos/1/pdf/", "GET")
                and ReciboPago.objects.filter(empresa=request.empresa_erp, factura=row, pago=payment).exists())
            payments.append({"id": payment.pk, "sections": [operations._section("Pago", [
                ("Fecha", payment.fecha), ("Método", payment.get_metodo_display()), ("Monto recibido", payment.monto),
                ("Retenciones", payment.total_retenciones), ("Total aplicado", payment.total_aplicado),
                ("Cuenta", payment.cuenta_financiera.nombre if payment.cuenta_financiera_id else ""),
                ("Referencia", payment.referencia), ("Cajero", (payment.cajero.get_full_name() or payment.cajero.username) if payment.cajero_id else "")])],
                "actions": [{"action": action, "label": TITLES[action]} for action in ("payment_edit", "payment_void")
                    if flags[f"invoice_action_{action}"] and _eligible(row, action, advanced, payment)], "can_document": can_receipt})
    return {"actions": actions, "payments": payments, "can_use_payments": can_use,
        "can_edit": any(item["action"] == "edit" for item in actions)}


@dataclass
class _Context:
    company: object
    advanced: object
    invoice: object
    action: str
    payment: object = None
    form: object = None
    edit: object = None


def _context(request, invoice_id, action, payment_id=None, *, lock=False, replay=False):
    scope = _scope(invoice_id, action, payment_id)
    if not permissions(request)[f"invoice_action_{action}"]:
        raise PermissionDenied("No tiene permiso para esta acción en la empresa activa.")
    company = request.empresa_erp
    advanced = _configuration(company)
    if lock and not connection.in_atomic_block:
        raise RuntimeError("Invoice command requires transaction")
    # Receipt replay authorizes the immutable route/config, not the mutated or
    # deleted row. mutations.execute invokes this only after matching its hash.
    # The original historical route also removes unnumbered drafts when its
    # historical switch is off. A completed receipt therefore checks current
    # canonical configuration, not the old row's now-unavailable eligibility.
    if replay:
        return _Context(company, advanced, None, action)
    row = invoices._invoice(company, scope["invoice_id"])
    _validate_relations(company, row)
    if lock and action in {"edit", "date"}:
        row = get_object_or_404(Factura.objects.select_for_update(), pk=row.pk, empresa=company)
    payment = get_object_or_404(PagoFactura, pk=scope["payment_id"], factura=row) if payment_id is not None else None
    if not _eligible(row, action, advanced, payment):
        raise PermissionDenied("La factura o el pago no permite esta acción en su estado actual.")
    context = _Context(company, advanced, row, action, payment)
    if action == "edit":
        context.edit = original._procesar_edicion_factura(request, company, row, config_avanzada=advanced)
        context.form = context.edit["form"]
    else:
        context.form = _form(context)
    return context


def _form(context):
    row, action, payment = context.invoice, context.action, context.payment
    if action == "fiscal":
        return CorreccionNumeroFacturaForm(initial={"numero_factura": row.numero_factura})
    form = forms.Form()
    if action == "date":
        form.fields["fecha_emision"] = forms.DateField(label="Fecha de factura", initial=row.fecha_emision)
        form.fields["motivo_auditoria"] = forms.CharField(label="Motivo de la modificación", min_length=8,
            max_length=500, widget=forms.Textarea)
    elif action in {"void", "delete_draft", "delete_historical", "payment_void"}:
        if action == "payment_void":
            form.fields["fecha_anulacion"] = forms.DateField(label="Fecha de anulación", initial=timezone.localdate())
        form.fields["motivo"] = forms.CharField(label="Motivo", min_length=8 if action.startswith("delete_") else 5,
            max_length=500, widget=forms.Textarea)
        if action.startswith("delete_"):
            form.fields["confirmacion"] = forms.CharField(label="Escribí ELIMINAR para confirmar", max_length=8)
        elif action == "void":
            form.fields["confirmacion"] = forms.BooleanField(label="Confirmo que deseo anular esta factura")
    else:
        accounts = invoices._accounts(context.company)
        default = original._form_data_pago_por_defecto(accounts)
        initial = {"fecha": timezone.localdate(), "metodo": "efectivo", "payment_mode": "mixto" if original._empresa_usa_pago_mixto_predeterminado(context.company) else "simple",
            "retencion_isr": "0.00", "retencion_isv": "0.00", "porcentaje_comision": "0.00", **default}
        if payment:
            initial.update({name: getattr(payment, name) for name in ("fecha", "monto", "metodo", "referencia", "retencion_isr",
                "retencion_isv", "porcentaje_comision", "separar_isv")})
            initial.update(cuenta_financiera=payment.cuenta_financiera_id, cuenta_financiera_impuesto=payment.cuenta_financiera_impuesto_id,
                proveedor_comision=payment.proveedor_comision_id)
            if payment.metodo in _MODES:
                initial.update({f"monto_{payment.metodo}": payment.monto, f"cuenta_{payment.metodo}": payment.cuenta_financiera_id,
                    f"referencia_{payment.metodo}": payment.referencia})
        form.initial.update(initial)
        form.fields.update(payment_mode=forms.ChoiceField(label="Tipo de cobro", choices=(("simple", "Simple"), ("mixto", "Mixto"))),
            fecha=forms.DateField(label="Fecha del pago"),
            monto=forms.DecimalField(label="Monto recibido (simple)", required=False, max_digits=12, decimal_places=2),
            metodo=forms.ChoiceField(label="Método (simple)", choices=PagoFactura.METODOS, required=False),
            cuenta_financiera=forms.ModelChoiceField(label="Caja o banco (simple)", queryset=accounts, required=False),
            referencia=forms.CharField(label="Referencia (simple)", max_length=100, required=False))
        for mode, label in (("efectivo", "Efectivo"), ("tarjeta", "Tarjeta"), ("transferencia", "Transferencia")):
            form.fields[f"monto_{mode}"] = forms.DecimalField(label=f"Monto {label} (mixto)", required=False, max_digits=12, decimal_places=2)
            form.fields[f"cuenta_{mode}"] = forms.ModelChoiceField(label=f"Cuenta {label} (mixto)", queryset=accounts, required=False)
            form.fields[f"referencia_{mode}"] = forms.CharField(label=f"Referencia {label} (mixto)", max_length=100, required=False)
        form.fields.update(retencion_isr=forms.DecimalField(label="Retención ISR", required=False, max_digits=12, decimal_places=2),
            retencion_isv=forms.DecimalField(label="Retención ISV", required=False, max_digits=12, decimal_places=2),
            separar_isv=forms.BooleanField(label="Separar ISV", required=False),
            cuenta_financiera_impuesto=forms.ModelChoiceField(label="Cuenta del ISV", queryset=accounts, required=False),
            proveedor_comision=forms.ModelChoiceField(label="Proveedor de comisión", required=False,
                queryset=Proveedor.objects.filter(empresa=context.company, activo=True, cliente_contable__isnull=True).order_by("nombre", "pk")),
            porcentaje_comision=forms.DecimalField(label="Porcentaje de comisión", required=False, max_digits=5, decimal_places=2))
    return form


def _revision(request, context):
    row, company, digest = context.invoice, context.company, product_writes._digest
    state = {"company": company.pk, "actor": request.user.pk, "action": context.action,
        "payment_id": context.payment.pk if context.payment else None,
        "record": digest(Factura.objects.filter(empresa=company, pk=row.pk)),
        "lines": digest(row.lineas.all()), "payments": digest(row.pagos_facturacion.all()),
        "receipts": digest(row.recibos_pago.all()), "notes": digest(row.notas_credito.all()),
        "corrections": digest(row.correcciones_numero.all()), "flags": permissions(request),
        "configuration": digest(ConfiguracionFacturacionEmpresa.objects.filter(empresa=company)),
        "advanced": digest(ConfiguracionAvanzadaEmpresa.objects.filter(empresa=company))}
    for name, field in context.form.fields.items():
        if isinstance(field, forms.ModelChoiceField):
            state[name] = digest(field.queryset)
    if context.edit:
        state.update(products=digest(context.edit["productos_qs"]), taxes=digest(context.edit["impuestos_qs"]))
    return mutations.fingerprint(state)


def prepare(request, invoice_id, action, payment_id=None):
    context = _context(request, invoice_id, action, payment_id)
    scope = _scope(invoice_id, action, payment_id)
    revision = _revision(request, context)
    key = mutations.issue(request, "invoice_action", scope["invoice_id"], revision, scope=scope)
    sections = ([("Cliente y fecha", ("cliente", "fecha_emision", "fecha_vencimiento")),
        ("Datos generales y fiscales", ("vendedor", "tipo_cambio", "moneda", "estado", "numero_factura_sufijo",
            "orden_compra_exenta", "registro_exonerado", "registro_sag")),
        ("Revisar cambios", ("motivo_auditoria",))] if action == "edit" else [(TITLES[action], tuple(context.form.fields))])
    result = write_forms.form_schema(context.form, sections,
        resource_id=scope["invoice_id"], revision=revision, submission_key=key, exact_decimal_types=True)
    result.update(scope=scope, title=TITLES[action], submit_confirmation={"always": True, "value": None,
        "title": TITLES[action], "message": "Confirmá los datos. Se aplicará el proceso original de facturación y quedará en su bitácora.",
        "confirm_label": "Confirmar"})
    if action in {"payment_create", "payment_edit"}:
        for section in result["sections"]:
            for field in section["fields"]:
                name = field["name"]
                if name in {"monto", "metodo", "cuenta_financiera", "referencia"}:
                    field["enabled_if"] = {"field": "payment_mode", "value": "simple"}
                elif any(name == f"{prefix}_{mode}" for prefix in ("monto", "cuenta", "referencia") for mode in _MODES):
                    field["enabled_if"] = {"field": "payment_mode", "value": "mixto"}
    if context.edit:
        line_form = context.edit["formset"].empty_form
        line_form.fields["producto"].queryset = context.edit["productos_qs"]
        line_form.fields["impuesto"].queryset = context.edit["impuestos_qs"]
        schema = write_forms.form_schema(line_form, [("Productos y servicios", _LINE_FIELDS)],
            resource_id=None, revision=revision, submission_key=key, exact_decimal_types=True)
        fields = [{"name": "id", "label": "Línea original", "type": "text", "required": False,
            "read_only": True, "value": ""}, *schema["sections"][0]["fields"]]
        lines = [{"id": str(line.pk), **{name: write_forms._scalar(getattr(line, name))
            for name in _LINE_FIELDS if name not in {"producto", "impuesto"}},
            "producto": {"id": line.producto_id, "label": strip_tags(str(line.producto))} if line.producto_id else None,
            "impuesto": {"id": line.impuesto_id, "label": strip_tags(str(line.impuesto))}}
            for line in context.invoice.lineas.select_related("producto", "impuesto").order_by("pk")]
        result["purchase"] = {"title": "Productos y servicios", "lines": lines, "line_fields": fields, "max_lines": 100,
            "can_create_supplier": False, "can_create_product": False}
    return result


def options(request, invoice_id, action, field, *, payment_id=None, q="", page=1, page_size=25):
    context = _context(request, invoice_id, action, payment_id)
    source = context.form.fields.get(field)
    if context.edit and field in {"producto", "impuesto"}:
        source = context.edit["formset"].empty_form.fields[field]
        source.queryset = context.edit["productos_qs" if field == "producto" else "impuestos_qs"]
    if not isinstance(source, forms.ModelChoiceField):
        raise APIError("invalid_request", "El catálogo de la factura no está disponible.")
    q, page, page_size = queries._parameters(q, page, page_size)
    rows = source.queryset.order_by("pk")
    if q:
        names = {item.name for item in rows.model._meta.fields}
        if action == "edit" and field == "producto":
            rows = rows.filter(Q(nombre__icontains=q) | Q(codigo__icontains=q))
        else:
            rows = rows.filter(**{f"{'nombre' if 'nombre' in names else 'username'}__icontains": q})
    total, start = rows.count(), (page - 1) * page_size
    chosen = list(rows[start:start + page_size + 1])
    more = len(chosen) > page_size
    items = []
    for item in chosen[:page_size]:
        option = {"id": item.pk, "label": strip_tags(str(source.label_from_instance(item)))}
        if action == "edit" and field == "producto":
            tax = item.impuesto_predeterminado
            option["details"] = {"precio": str(item.precio), "impuesto": {"id": tax.pk, "label": strip_tags(str(tax))} if tax else None}
        items.append(option)
    return {"data": {"items": items},
        "meta": {"page": page, "page_size": page_size, "total": total, "has_more": more, "next_page": page + 1 if more else None}}


def _errors(form, message):
    if not form.is_bound:
        form = forms.Form(data={})
    form.add_error(None, message)
    write_forms.validation_error(form)


def _edit_data(context, fields):
    if not isinstance(fields, dict) or not isinstance(fields.get("lines"), list) or len(fields["lines"]) > 100:
        raise APIError("invalid_request", "Revisá los productos de la factura.")
    data = write_forms.read_values(context.form, {key: value for key, value in fields.items() if key != "lines"})
    originals = {str(line.pk): line for line in context.invoice.lineas.order_by("pk")}
    if len(originals) > 100:
        raise APIError("form_unavailable", "La factura requiere revisión desde su formulario original.", 503)
    existing_forms = {str(form.instance.pk): form for form in context.edit["formset"].forms}
    submitted, new = {}, []
    for line in fields["lines"]:
        if not isinstance(line, dict) or set(line) - {*_LINE_FIELDS, "id"}:
            raise APIError("invalid_request", "La línea contiene un campo no editable.")
        pk = line.get("id", "")
        if not isinstance(pk, str) or pk and pk not in originals or pk and pk in submitted:
            raise APIError("invalid_request", "La línea no pertenece a esta factura o está repetida.")
        source = existing_forms[pk] if pk else context.edit["formset"].empty_form
        source.fields["producto"].queryset = context.edit["productos_qs"]
        source.fields["impuesto"].queryset = context.edit["impuestos_qs"]
        normalized = write_forms.read_values(source, {key: value for key, value in line.items() if key != "id"}, allowed_names=_LINE_FIELDS)
        if pk:
            submitted[pk] = normalized
        else:
            new.append(normalized)
    # Initial forms stay first and retain their immutable identifiers. Missing
    # old rows are explicit DELETEs in the original Django inline formset.
    all_rows = []
    for pk, row in originals.items():
        normalized = submitted.get(pk)
        if normalized is None:
            normalized = write_forms.read_values(existing_forms[pk], {})
            normalized["DELETE"] = "on"
        normalized["id"] = pk
        # The original mobile picker clears this hidden fallback only when
        # changing product; it never accepts free hidden-text edits.
        changed_product = normalized.get("producto", "") != str(row.producto_id or "")
        normalized["descripcion_manual"] = "" if changed_product else row.descripcion_manual or ""
        all_rows.append(normalized)
    all_rows.extend(new)
    prefix = context.edit["formset"].prefix
    data[f"{prefix}-TOTAL_FORMS"] = str(len(all_rows))
    data[f"{prefix}-INITIAL_FORMS"] = str(len(originals))
    data[f"{prefix}-MIN_NUM_FORMS"], data[f"{prefix}-MAX_NUM_FORMS"] = "0", "1000"
    for index, row in enumerate(all_rows):
        for name, value in row.items():
            data[f"{prefix}-{index}-{name}"] = value
    return data


def _save(request, context, fields):
    row, action, form = context.invoice, context.action, context.form
    invoice_id = row.pk
    if action == "edit":
        data = _edit_data(context, fields)
        client = context.form.fields["cliente"].clean(data.get("cliente"))
        _validar_cuenta_tercero(Cliente.objects.filter(empresa=context.company, pk=client.pk), context.company)
        result = original._procesar_edicion_factura(request, context.company, row,
            data=data, config_avanzada=context.advanced)
        if not result["saved"]:
            form = result["form"]
            form.is_valid()
            for index, line in enumerate(result["formset"].forms):
                for name, errors in line.errors.items():
                    form.add_error(None, f"Línea {index + 1}: {name}: {'; '.join(errors)}")
            for error in result["formset"].non_form_errors():
                form.add_error(None, error)
            if result["error_guardado"]:
                form.add_error(None, result["error_guardado"])
            write_forms.validation_error(form)
        return invoice_id
    if action in {"payment_create", "payment_edit"}:
        mode = fields.get("payment_mode", form.initial.get("payment_mode"))
        if mode not in {"simple", "mixto"}:
            raise APIError("invalid_request", "Seleccioná el tipo de cobro.")
        inactive = ({f"{prefix}_{method}" for prefix in ("monto", "cuenta", "referencia") for method in _MODES}
            if mode == "simple" else {"monto", "metodo", "cuenta_financiera", "referencia"})
        if set(fields) & inactive:
            raise APIError("invalid_request", "El cobro contiene campos de otro modo de pago.")
        for name in inactive:
            form.fields.pop(name, None)
    data = write_forms.read_values(form, fields)
    form.data, form.is_bound = data, True
    if not form.is_valid():
        write_forms.validation_error(form)
    clean = form.cleaned_data
    if action.startswith("delete_"):
        if clean["confirmacion"] != "ELIMINAR":
            form.add_error("confirmacion", "Escribí ELIMINAR para confirmar.")
            write_forms.validation_error(form)
    if action == "date":
        original._guardar_cambio_fecha_factura(request, context.company, row, form, original._estado_auditoria_factura(row))
    elif action == "fiscal":
        result = original._guardar_correccion_numero_factura(request, context.company, row, form)
        if result is None:
            write_forms.validation_error(form)
    elif action == "void":
        original._guardar_anulacion_factura(request, context.company, row, clean["motivo"])
    elif action.startswith("delete_"):
        with audit_scope(user=request.user, reason=clean["motivo"]):
            if row.estado == "borrador" and not row.numero_factura:
                original._guardar_eliminacion_borrador_factura(row)
            else:
                original._guardar_eliminacion_historica_factura(request, context.company, row)
    elif action == "payment_void":
        # Existing service owns accounting-company -> invoice -> payment locks.
        anular_pago_factura(context.payment, usuario=request.user, motivo=clean["motivo"], fecha=clean["fecha_anulacion"])
    else:
        accounts = invoices._accounts(context.company)
        # Validation above rejects NaN/Inf and foreign/inactive selections before
        # invoking the original parser. Unselected mode fields never reach it.
        mode = clean["payment_mode"]
        data.pop("payment_mode", None)
        if mode == "simple":
            for method in _MODES:
                for prefix in ("monto", "cuenta", "referencia"):
                    data.pop(f"{prefix}_{method}", None)
        else:
            for name in ("monto", "metodo", "cuenta_financiera", "referencia"):
                data.pop(name, None)
        for name in ("separar_isv",):
            data[name] = "on" if clean[name] else ""
        supplier = clean.get("proveedor_comision")
        if supplier:
            _validar_cuenta_tercero(Proveedor.objects.filter(empresa=context.company, pk=supplier.pk), context.company)
        if action == "payment_create":
            result = original._procesar_registro_pago(request, context.company, row, accounts, data=data, modo_app=True)
        else:
            result = original._procesar_edicion_pago(request, context.company, row, context.payment, accounts, data=data, modo_app=True)
        if not result["saved"]:
            _errors(form, result["error"])
    return invoice_id


def submit(request, invoice_id, action, payload, payment_id=None):
    scope = _scope(invoice_id, action, payment_id)
    def save(context, fields):
        try:
            with transaction.atomic(), audit_scope(user=request.user, reason="Acción de factura desde aplicación clínica nativa"):
                return _save(request, context, fields)
        except ProtectedError:
            _errors(context.form, "No se puede eliminar esta factura porque tiene registros relacionados protegidos.")
        except (ValidationError, ValueError, InvalidOperation) as error:
            message = "; ".join(error.messages) if isinstance(error, ValidationError) else str(error)
            _errors(context.form, message)
    return mutations.execute(request, "invoice_action", scope["invoice_id"], payload,
        authorize=lambda replay=False: _context(request, scope["invoice_id"], action, scope["payment_id"], lock=True, replay=replay),
        revision=lambda context: _revision(request, context), save=save, scope=scope)


def receipt(request, invoice_id, payment_id):
    if not (operations._base(request) and invoices.permissions(request)["invoices_read"]
            and cobros_disponibles_app(request, request.empresa_erp)
            and recibos_disponibles_app(request, request.empresa_erp)
            and operations._route(request, "recibos/1/pdf/", "GET")):
        raise PermissionDenied("No tiene permiso para consultar este recibo.")
    row = invoices._invoice(request.empresa_erp, invoice_id)
    payment = get_object_or_404(PagoFactura, pk=queries._positive_integer(payment_id, maximum=2**63 - 1), factura=row, anulado=False)
    document = get_object_or_404(ReciboPago, empresa=request.empresa_erp, factura=row, pago=payment)
    adapter = copy(request)
    adapter.method, adapter.GET, adapter.POST = "GET", QueryDict("app=1"), QueryDict("")
    adapter.path = "/native-invoice-receipt/"
    response = original.descargar_recibo_pdf(adapter, request.empresa_erp.slug, document.pk)
    response["Content-Disposition"] = f'attachment; filename="receipt-{payment.pk}.pdf"'
    return response
