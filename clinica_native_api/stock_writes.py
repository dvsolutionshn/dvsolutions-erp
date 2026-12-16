"""Native stock presentation over original lot, adjustment and transfer saves.

No setup on reads, no invoice/financial endpoint and no substitute stock engine.
The four clinics use FEFO, so ordinary untracked entries remain unavailable.
"""

from dataclasses import dataclass
from decimal import Decimal

from django import forms
from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection
from django.http import QueryDict
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.html import strip_tags

from core.access import interfaz_clinica_activa, permiso_facturacion_accion, permiso_facturacion_desde_ruta
from core.audit_context import audit_scope
from core.clinical_permissions import permiso_facturacion_clinico_granular, rol_acciones_v3, rol_clinico_granular
from core.models import ConfiguracionAvanzadaEmpresa, Empresa
from core.read_only_permissions import rol_solo_lectura
from facturacion.forms import AjusteInventarioForm, RegistrarLoteInventarioForm
from facturacion.mobile_stock_operations import validar_relaciones_stock_app
from facturacion.mobile_transfers import transferencia_disponible_app, validar_cantidad_transferencia_app
from facturacion.models import BodegaInventario, ExistenciaLoteBodega, InventarioProducto, LoteInventario, Producto
from facturacion.views import (
    _crear_lote_con_movimiento_inicial, _empresa_usa_control_lotes_fefo,
    _guardar_ajuste_inventario, _guardar_traslado_rapido_inventario,
)

from . import mutations, product_writes, queries, write_forms
from .auth import ALLOWED_COMPANIES
from .errors import APIError


OPERATIONS = {"lot": "Registrar lote nuevo", "entry": "Entrada de inventario",
              "adjust": "Ajustar inventario", "transfer": "Transferencia rápida"}
_CAPS = {"lot": "stock_lot_create", "entry": "stock_entry", "adjust": "stock_adjust", "transfer": "stock_transfer"}
_PATHS = {"lot": "inventario/farmaceutico/lotes/crear/", "entry": "inventario/entrada/",
          "adjust": "inventario/ajuste/", "transfer": "inventario/farmaceutico/traslado-rapido/"}


def _route_allowed(user, company, operation):
    if user.is_superuser or user.es_administrador_empresa:
        return True
    path = _PATHS[operation]
    role, v3 = rol_clinico_granular(user, company), rol_acciones_v3(user, company)
    action = (permiso_facturacion_clinico_granular(path, "POST", v3=True) if v3 else
              permiso_facturacion_clinico_granular(path, "POST", v3=False) if role and role.usa_permisos_clinicos_v2
              else permiso_facturacion_accion(path))
    if v3 and not action:
        return False
    if action == "puede_transferir_inventario" and not v3 and not role:
        action = "puede_inventario"
    permission = action or permiso_facturacion_desde_ruta(path)
    return bool(permission and user.tiene_permiso_erp(permission, company))


def permissions(request):
    user, company = getattr(request, "user", None), getattr(request, "empresa_erp", None)
    denied = {cap: False for cap in _CAPS.values()}
    if not (getattr(settings, "CLINICA_NATIVE_WRITES_ENABLED", False) and user
            and getattr(user, "is_authenticated", False) and getattr(user, "is_active", False)
            and not getattr(user, "retirado_control", False) and company
            and company.slug in ALLOWED_COMPANIES and company.activa and interfaz_clinica_activa(company)
            and user.puede_acceder_empresa(company) and (user.is_superuser or company.licencia_operativa)
            and company.tiene_modulo_activo("facturacion") and not rol_solo_lectura(user, company, "inventario")):
        return denied
    return {cap: bool(_route_allowed(user, company, operation)
                      and (operation != "transfer" or transferencia_disponible_app(request, company))
                      and (operation != "entry" or not _empresa_usa_control_lotes_fefo(company)))
            for operation, cap in _CAPS.items()}


class _LotStockChoice(forms.ModelChoiceField):
    def label_from_instance(self, row):
        return f"{row.lote.producto.nombre} · {row.lote.numero_lote} · {row.bodega.nombre} · {row.cantidad}"


class _TransferForm(forms.Form):
    """Presentation fields; canonical quick-transfer capacity validator is reused."""
    bodega_origen = forms.ModelChoiceField(label="Bodega de origen", queryset=BodegaInventario.objects.none())
    bodega_destino = forms.ModelChoiceField(label="Bodega de destino", queryset=BodegaInventario.objects.none())
    existencia = _LotStockChoice(label="Lote de origen", queryset=ExistenciaLoteBodega.objects.none())
    cantidad = forms.DecimalField(label="Cantidad", min_value=Decimal("0.01"), max_digits=12, decimal_places=2)
    observacion = forms.CharField(label="Observación", required=False, widget=forms.Textarea)

    def __init__(self, *args, company, product_id=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.company = company
        warehouses = BodegaInventario.objects.filter(empresa=company, activa=True).order_by("tipo", "nombre", "pk")
        for name in ("bodega_origen", "bodega_destino"):
            self.fields[name].queryset = warehouses
        stocks = ExistenciaLoteBodega.objects.filter(empresa=company, bodega__activa=True,
            cantidad__gt=0, lote__activo=True, lote__producto__activo=True,
            lote__producto__eliminado=False, lote__producto__controla_inventario=True,
            lote__producto__tipo_item="producto").select_related("bodega", "lote", "lote__producto")
        if product_id is not None:
            stocks = stocks.filter(lote__producto_id=product_id)
        self.fields["existencia"].queryset = stocks.order_by("lote__producto__nombre", "lote__fecha_vencimiento", "pk")

    def clean(self):
        cleaned = super().clean()
        origin, destination = cleaned.get("bodega_origen"), cleaned.get("bodega_destino")
        if origin and destination and origin.pk == destination.pk:
            self.add_error("bodega_destino", "La bodega destino debe ser diferente a la bodega origen.")
        if self.errors:
            return cleaned
        request = type("StockValidationRequest", (), {})()
        request.POST = QueryDict("", mutable=True)
        request.POST.update({"existencia": str(cleaned["existencia"].pk), "cantidad": str(cleaned["cantidad"])})
        context = {"empresa": self.company, "ruta": {"origen": origin, "destino": destination}}
        error = validar_cantidad_transferencia_app(request, context)
        if error:
            for name, message in context.get("mobile_transfer_errors", {}).items():
                self.add_error(name if name in self.fields else None, message)
        return cleaned


@dataclass
class _Context:
    company: Empresa
    operation: str
    product_id: int | None
    form: forms.Form


def _context(request, operation, product_id=None, *, lock=False):
    if operation not in OPERATIONS:
        raise ValueError("La operación de inventario no es válida.")
    if not permissions(request)[_CAPS[operation]]:
        raise PermissionDenied("No tiene permiso para esta operación de inventario.")
    company = request.empresa_erp
    if lock:
        if not connection.in_atomic_block:
            raise RuntimeError("Stock operation requires an atomic boundary")
        company = Empresa.objects.select_for_update().get(pk=company.pk)
    validar_relaciones_stock_app(company)
    pk = queries._positive_integer(product_id, maximum=2**63 - 1) if product_id is not None else None
    if pk is not None:
        records = Producto.objects.filter(empresa=company, activo=True, eliminado=False, controla_inventario=True)
        if lock:
            records = records.select_for_update()
        product_writes.validate_product_state(company, get_object_or_404(records, pk=pk))
    configuration = ConfiguracionAvanzadaEmpresa.objects.filter(empresa=company).first()
    if operation == "lot":
        if not BodegaInventario.objects.filter(empresa=company, activa=True).exists():
            raise APIError("stock_configuration_unavailable", "No hay una bodega activa. Revisá las bodegas existentes con un administrador autorizado.", 503)
        form = RegistrarLoteInventarioForm(empresa=company)
    elif operation == "transfer":
        if not configuration or not configuration.usa_bodegas_internas or BodegaInventario.objects.filter(empresa=company, activa=True).count() < 2:
            raise APIError("stock_configuration_unavailable", "Se necesitan traslados internos habilitados y dos bodegas activas de esta empresa.", 503)
        form = _TransferForm(company=company, product_id=pk)
    elif operation == "adjust":
        if not configuration:
            raise APIError("stock_configuration_unavailable", "Revisá la configuración de inventario existente antes de realizar un ajuste.", 503)
        if configuration.ventas_solo_desde_vitrina:
            _check_existing_sale_warehouses(company)
        form = AjusteInventarioForm(empresa=company)
        if _empresa_usa_control_lotes_fefo(company):
            form.fields["tipo_ajuste"].choices = [("ajuste_salida", "Ajuste Negativo")]
    else:
        # All allowed clinics have canonical FEFO. Never offer an untracked
        # entry or bypass their lot/expiry requirement through a JSON endpoint.
        raise APIError("stock_configuration_unavailable", "Registrá la entrada mediante un lote nuevo y su vencimiento.", 503)
    if "producto" in form.fields:
        form.fields["producto"].queryset = form.fields["producto"].queryset.filter(eliminado=False)
        if pk is not None:
            form.fields["producto"].queryset = form.fields["producto"].queryset.filter(pk=pk)
            form.initial["producto"] = pk
    return _Context(company, operation, pk, form)


def _check_existing_sale_warehouses(company):
    """Ensure the canonical FEFO helper will not initialize/rename warehouses."""
    pairs = (("Bodega Principal", "principal"), ("Bodega Clinica", "provisional")) if company.slug == "luque_aestetic" else (
        (("Bodega General", "principal"), ("Bodega Hospital", "provisional"), ("Vitrina", "vitrina"))
        if company.slug in {"hospital_mia", "medical_spa"} else
        (("Bodega principal", "principal"), ("Bodega provisional", "provisional"), ("Vitrina", "vitrina")))
    ids = []
    for name, kind in pairs:
        warehouse = (BodegaInventario.objects.filter(empresa=company, nombre__iexact=name).first()
                     or BodegaInventario.objects.filter(empresa=company, tipo=kind).order_by("pk").first())
        if not warehouse or not warehouse.activa or warehouse.nombre != name or warehouse.tipo != kind:
            raise APIError("stock_configuration_unavailable", "Las bodegas de venta requieren revisión de su configuración original.", 503)
        ids.append(warehouse.pk)
    if company.slug == "luque_aestetic":
        for warehouse in BodegaInventario.objects.filter(empresa=company, activa=True).exclude(pk__in=ids):
            if not ExistenciaLoteBodega.objects.filter(empresa=company, bodega=warehouse, cantidad__gt=0).exists():
                raise APIError("stock_configuration_unavailable", "Las bodegas adicionales requieren revisión antes del ajuste.", 503)


def _identity(context):
    return {"operation": context.operation, "product_id": context.product_id}


def _revision(request, context):
    company, pk = context.company, context.product_id
    products = Producto.objects.filter(empresa=company)
    lots = LoteInventario.objects.filter(empresa=company)
    stocks = ExistenciaLoteBodega.objects.filter(empresa=company)
    inventory = InventarioProducto.objects.filter(empresa=company)
    if pk is not None:
        products, lots = products.filter(pk=pk), lots.filter(producto_id=pk)
        stocks, inventory = stocks.filter(lote__producto_id=pk), inventory.filter(producto_id=pk)
    return mutations.fingerprint({"company": company.pk, "actor": request.user.pk, "scope": _identity(context),
        "products": product_writes._digest(products), "lots": product_writes._digest(lots),
        "stocks": product_writes._digest(stocks), "inventory": product_writes._digest(inventory),
        "warehouses": product_writes._digest(BodegaInventario.objects.filter(empresa=company)),
        "configuration": product_writes._digest(ConfiguracionAvanzadaEmpresa.objects.filter(empresa=company))})


def prepare(request, operation, product_id=None):
    context = _context(request, operation, product_id)
    revision, scope = _revision(request, context), _identity(context)
    key = mutations.issue(request, "stock_operation", context.product_id, revision, scope=scope)
    schema = write_forms.form_schema(context.form, [(OPERATIONS[operation], list(context.form.fields))],
        resource_id=context.product_id, revision=revision, submission_key=key, exact_decimal_types=True)
    schema["scope"] = scope
    schema["submit_confirmation"] = {"always": True, "title": OPERATIONS[operation],
        "message": f"Se registrará el movimiento en {context.company.nombre} con las validaciones actuales. Revisá cantidad, lote y bodega antes de confirmar.",
        "confirm_label": "Confirmar movimiento"}
    return schema


def options(request, operation, field, q="", page=1, page_size=25, product_id=None):
    context = _context(request, operation, product_id)
    selected = context.form.fields.get(field)
    if not isinstance(selected, forms.ModelChoiceField):
        raise ValueError("El selector no está disponible.")
    q, page, page_size = queries._parameters(q, page, page_size)
    queryset = selected.queryset
    if field == "existencia":
        from django.db.models import Q
        for term in q.split():
            queryset = queryset.filter(Q(lote__producto__nombre__icontains=term) | Q(lote__numero_lote__icontains=term) | Q(bodega__nombre__icontains=term))
    else:
        for term in q.split():
            queryset = queryset.filter(nombre__icontains=term)
    total, start = queryset.count(), (page - 1) * page_size
    rows = list(queryset[start:start + page_size + 1])
    more = len(rows) > page_size
    return {"data": {"items": [{"id": row.pk, "label": strip_tags(str(selected.label_from_instance(row)))} for row in rows[:page_size]]},
        "meta": {"page": page, "page_size": page_size, "total": total, "has_more": more, "next_page": page + 1 if more else None}}


def submit(request, operation, payload, product_id=None):
    initial = _context(request, operation, product_id)

    def save(context, fields):
        data = write_forms.read_values(context.form, fields)
        if operation == "lot":
            form = RegistrarLoteInventarioForm(data, empresa=context.company)
        elif operation == "transfer":
            form = _TransferForm(data, company=context.company, product_id=context.product_id)
        else:
            form = AjusteInventarioForm(data, empresa=context.company)
            form.fields["tipo_ajuste"].choices = context.form.fields["tipo_ajuste"].choices
        if "producto" in form.fields:
            form.fields["producto"].queryset = context.form.fields["producto"].queryset
        if not form.is_valid():
            write_forms.validation_error(form)
        clean = form.cleaned_data
        product = clean.get("producto") or clean["existencia"].lote.producto
        product = get_object_or_404(Producto.objects.select_for_update(), pk=product.pk, empresa=context.company, activo=True, eliminado=False, controla_inventario=True)
        product_writes.validate_product_state(context.company, product)
        try:
            with audit_scope(user=request.user, reason="Inventario desde aplicación clínica nativa"):
                if operation == "lot":
                    result = _crear_lote_con_movimiento_inicial(empresa=context.company, datos=clean, usuario=request.user)
                elif operation == "transfer":
                    existence = get_object_or_404(ExistenciaLoteBodega.objects.select_for_update(), pk=clean["existencia"].pk, empresa=context.company)
                    if existence.bodega_id != clean["bodega_origen"].pk or existence.cantidad < clean["cantidad"]:
                        raise ValidationError("La cantidad o bodega de origen cambió. Revisá las existencias actuales.")
                    result = _guardar_traslado_rapido_inventario(empresa=context.company, existencia=existence,
                        destino=clean["bodega_destino"], cantidad=clean["cantidad"],
                        referencia=f"Rapido {clean['bodega_origen'].nombre} -> {clean['bodega_destino'].nombre}",
                        observacion=clean["observacion"].strip() or "Traslado rapido de inventario farmaceutico.", usuario=request.user)
                else:
                    current_stock = InventarioProducto.objects.select_for_update().filter(empresa=context.company, producto=product).first()
                    if current_stock is None or current_stock.existencias < clean["cantidad"]:
                        raise ValidationError({"cantidad": "La cantidad supera el saldo general del producto. Revisá el inventario antes del ajuste."})
                    result = _guardar_ajuste_inventario(empresa=context.company, producto=product,
                        tipo_ajuste=clean["tipo_ajuste"], cantidad=clean["cantidad"], stock_minimo=clean["stock_minimo"],
                        referencia=f"Ajuste manual {timezone.now().strftime('%Y-%m-%d')}",
                        observacion=clean["observacion"] or "Ajuste manual de inventario.", usuario=request.user)
        except ValidationError as error:
            if hasattr(error, "message_dict"):
                for field, messages in error.message_dict.items():
                    for message in messages:
                        form.add_error(field if field in form.fields else None, message)
            else:
                form.add_error(None, error)
            write_forms.validation_error(form)
        return result.pk

    return mutations.execute(request, "stock_operation", initial.product_id, payload,
        authorize=lambda: _context(request, operation, initial.product_id, lock=True),
        revision=lambda context: _revision(request, context), save=save, scope=_identity(initial))
