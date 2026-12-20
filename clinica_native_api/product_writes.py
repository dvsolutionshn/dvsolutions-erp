"""Native product forms over the original save, profile and stock distribution.

No catalog/configuration/warehouse is initialized by GET or hidden inside POST.
The original product action permissions include its editable stock fields; they
do not grant catalog or inventory-history reading. Files remain unchanged.
"""

from dataclasses import dataclass
from decimal import Decimal
from hashlib import sha256

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection
from django.db.models import Min, Sum
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.utils.html import strip_tags

from core.audit_context import audit_scope
from core.models import ConfiguracionAvanzadaEmpresa, Empresa
from core.read_only_permissions import rol_solo_lectura
from facturacion.forms import ProductoForm
from facturacion.mobile_product_management import (
    _secciones_producto, gestion_productos_disponible_app,
    validar_relaciones_gestion_producto_app,
)
from facturacion.models import (
    BodegaInventario, ExistenciaLoteBodega, InventarioProducto, LoteInventario,
    PerfilFarmaceuticoProducto, Producto,
)
from facturacion.views import _guardar_producto_formulario

from . import mutations, queries, write_forms
from .errors import APIError


_LOOKUPS = frozenset({"impuesto_predeterminado", "categoria_farmaceutica"})
_MAX_QUANTITY = Decimal("9999999999.99")


def permissions(request):
    user, company = getattr(request, "user", None), getattr(request, "empresa_erp", None)
    denied = {"product_create": False, "product_edit": False}
    if not (getattr(settings, "CLINICA_NATIVE_WRITES_ENABLED", False) and user
            and getattr(user, "is_authenticated", False) and getattr(user, "is_active", False)
            and not getattr(user, "retirado_control", False) and company):
        return denied
    flags = gestion_productos_disponible_app(request, company)
    if rol_solo_lectura(user, company, "inventario"):
        return denied
    return {"product_create": flags["crear"], "product_edit": flags["editar"]}


def _finite_quantity(value):
    return value is None or (value.is_finite() and 0 <= value <= _MAX_QUANTITY)


def validate_product_state(company, product):
    """Original relation guard before forms/aggregates; imported invalid stock fails closed."""
    validar_relaciones_gestion_producto_app(company, product)
    stocks = ExistenciaLoteBodega.objects.filter(lote__producto_id=product.pk)
    numbers = stocks.aggregate(total=Sum("cantidad"), smallest=Min("cantidad"))
    inventory = InventarioProducto.objects.filter(producto_id=product.pk).only("existencias").first()
    if (not all(_finite_quantity(value) for value in numbers.values())
            or inventory is not None and not _finite_quantity(inventory.existencias)):
        raise APIError("product_stock_unavailable", "El producto contiene existencias no compatibles. Revisá sus registros antes de editar.", 409)


@dataclass
class _Context:
    company: Empresa
    product: Producto | None
    form: ProductoForm
    previous_cost: Decimal | None


def _context(request, product_id=None, *, lock=False):
    if not getattr(settings, "CLINICA_NATIVE_WRITES_ENABLED", False):
        raise APIError("native_writes_disabled", "El registro nativo todavía no está habilitado.", 503)
    if not permissions(request)["product_edit" if product_id is not None else "product_create"]:
        raise PermissionDenied("No tiene permiso para guardar productos en esta empresa.")
    company = request.empresa_erp
    if lock:
        if not connection.in_atomic_block:
            raise RuntimeError("Product save requires an atomic boundary")
        company = Empresa.objects.select_for_update().get(pk=company.pk)
    product = None
    if product_id is not None:
        pk = queries._positive_integer(product_id, maximum=2**63 - 1)
        records = Producto.objects.filter(empresa=company, eliminado=False)
        if lock:
            records = records.select_for_update()
        product = get_object_or_404(records, pk=pk)
        validate_product_state(company, product)
    form = ProductoForm(empresa=company, instance=product, initialize_configuration=False)
    # The generic file transport is intentionally not part of this block. The
    # original ModelForm retains the existing photo when no upload is supplied.
    visible = [field for field in form.fields.values() if not field.widget.is_hidden]
    if len(visible) > 150:
        raise APIError("product_form_unavailable", "Este formulario tiene demasiados campos para la edición nativa. No se omitió ninguna bodega.", 503)
    return _Context(company, product, form, product.costo_real_inventario if product else None)


def can_edit(request, product_id):
    try:
        _context(request, product_id)
        return True
    except (PermissionDenied, Http404, ValueError, APIError):
        return False


def _digest(queryset, fields=()):
    """Exact bounded-memory revision, including every row across iterator chunks."""
    digest = sha256()
    for row in queryset.order_by("pk").values(*fields).iterator(chunk_size=200):
        # Each row is keyed before aggregation; no unsalted stock/cost digest
        # or model values are placed in the durable native receipt.
        digest.update(mutations.fingerprint(row).encode("ascii"))
    return digest.hexdigest()


def _revision(request, context):
    company, product = context.company, context.product
    state = {"config": _digest(ConfiguracionAvanzadaEmpresa.objects.filter(empresa=company)),
             "warehouses": _digest(BodegaInventario.objects.filter(empresa=company))}
    if product is not None:
        state.update({"product": {field.attname: getattr(product, field.attname) for field in product._meta.concrete_fields},
            "profile": _digest(PerfilFarmaceuticoProducto.objects.filter(producto=product)),
            "inventory": _digest(InventarioProducto.objects.filter(producto=product)),
            "lots": _digest(LoteInventario.objects.filter(producto=product)),
            "stocks": _digest(ExistenciaLoteBodega.objects.filter(lote__producto=product))})
    return mutations.fingerprint({"company": company.pk, "actor": request.user.pk,
                                  "id": product.pk if product else None, "state": state})


def _sections(form):
    return [(section["titulo"], [field.name for field in section["campos"]])
            for section in _secciones_producto(form)]


def prepare(request, product_id=None):
    context = _context(request, product_id)
    revision = _revision(request, context)
    key = mutations.issue(request, "product_edit" if context.product else "product_create",
        context.product.pk if context.product else None, revision)
    schema = write_forms.form_schema(context.form, _sections(context.form),
        resource_id=context.product.pk if context.product else None,
        revision=revision, submission_key=key, exact_decimal_types=True)
    schema["scope"] = {"product_id": context.product.pk if context.product else None}
    return schema


def options(request, field, q="", page=1, page_size=25, product_id=None):
    context = _context(request, product_id)
    if field not in _LOOKUPS or field not in context.form.fields:
        raise ValueError("El catálogo de producto no es válido.")
    q, page, page_size = queries._parameters(q, page, page_size)
    # Original form owns global active tax and own active pharmaceutical
    # category scopes; the adapter must not replace these with company guesses.
    queryset = context.form.fields[field].queryset.order_by("nombre", "pk")
    for term in q.split():
        queryset = queryset.filter(nombre__icontains=term)
    total, start = queryset.count(), (page - 1) * page_size
    rows = list(queryset[start:start + page_size + 1])
    more = len(rows) > page_size
    return {"data": {"items": [{"id": row.pk, "label": strip_tags(str(context.form.fields[field].label_from_instance(row)))} for row in rows[:page_size]]},
        "meta": {"page": page, "page_size": page_size, "total": total, "has_more": more,
                 "next_page": page + 1 if more else None}}


def submit(request, payload, product_id=None):
    pk = queries._positive_integer(product_id, maximum=2**63 - 1) if product_id is not None else None

    def save(context, fields):
        data = write_forms.read_values(context.form, fields)
        form = ProductoForm(data, instance=context.product, empresa=context.company, initialize_configuration=False)
        if not form.is_valid():
            write_forms.validation_error(form)
        try:
            with audit_scope(user=request.user, reason="Producto desde aplicación clínica nativa"):
                product = _guardar_producto_formulario(form, context.company, request.user,
                    crear=context.product is None, costo_anterior=context.previous_cost)
        except ValidationError as error:
            if hasattr(error, "message_dict"):
                for field, messages in error.message_dict.items():
                    for message in messages:
                        form.add_error(field if field in form.fields else None, message)
            else:
                form.add_error(None, error)
            write_forms.validation_error(form)
        return product.pk

    return mutations.execute(request, "product_edit" if pk is not None else "product_create", pk, payload,
        authorize=lambda: _context(request, pk, lock=True),
        revision=lambda context: _revision(request, context), save=save)
