"""Bounded native projections of the existing mobile catalogue and inventory.

No initializers, forms, cost fields or writes run here. Stock searches preserve
the mobile JavaScript NFD substring rule using a chunked scalar iterator; deploy
with server-side cursors rather than a transaction-pooling cursor incompatibility.
Historical union/deduplication follows facturacion.views.kardex_inventario;
only the requested page is materialized, not the historical ledger.
"""

from datetime import date, timedelta
from decimal import Decimal
import unicodedata

from django.core.exceptions import PermissionDenied
from django.db.models import Count, DecimalField, Exists, F, IntegerField, OuterRef, Q, Subquery, Sum, Value
from django.db.models.functions import Coalesce
from django.shortcuts import get_object_or_404
from django.utils import timezone

from core.access import permiso_facturacion_accion, permiso_facturacion_desde_ruta
from core.clinical_permissions import permiso_facturacion_clinico_granular, rol_acciones_v3, rol_clinico_granular
from facturacion.kardex import anotar_usuarios_kardex
from facturacion.mobile_kardex import TIPOS_LOTE_KARDEX, kardex_disponible_app, validar_relaciones_kardex_app
from facturacion.mobile_products import productos_disponibles_app, validar_relaciones_productos_app
from facturacion.mobile_stock_operations import validar_relaciones_stock_app
from facturacion.models import (
    EMPRESAS_PRECIO_FINAL_CON_IMPUESTO, ExistenciaLoteBodega,
    InventarioProducto, LoteInventario, MovimientoInventario, MovimientoLoteBodega,
    Producto,
)
from .queries import _parameters, _positive_integer


# Exact record classification of the original Kardex summary (not unit totals).
_ENTRIES = ('entrada', 'entrada_compra', 'ajuste_entrada', 'devolucion_nota_credito', 'reversion_factura', 'traslado_entrada')
_EXITS = ('salida_factura', 'ajuste_salida', 'reversion_nota_credito', 'regalia', 'traslado_salida')
_ZERO = Decimal('0.00')


def permissions(request):
    user, company = getattr(request, 'user', None), getattr(request, 'empresa_erp', None)
    denied = {'products_read': False, 'inventory_read': False, 'inventory_history_read': False}
    if not (user and getattr(user, 'is_authenticated', False) and getattr(user, 'is_active', False)
            and not getattr(user, 'retirado_control', False) and company):
        return denied
    catalog = productos_disponibles_app(request, company)
    stock = kardex_disponible_app(request, company)
    history = stock
    if history and not (user.is_superuser or user.es_administrador_empresa):
        role = rol_clinico_granular(user, company)
        v3 = bool(rol_acciones_v3(user, company))
        action = (permiso_facturacion_clinico_granular('inventario/kardex', 'GET', v3=v3)
                  if v3 or (role and role.usa_permisos_clinicos_v2)
                  else permiso_facturacion_accion('inventario/kardex'))
        permission = action or permiso_facturacion_desde_ruta('inventario/kardex')
        history = bool(permission and user.tiene_permiso_erp(permission, company))
    return {'products_read': bool(catalog), 'inventory_read': bool(stock), 'inventory_history_read': bool(history)}


def _require(request, capability):
    if not permissions(request)[capability] or request.method not in {'GET', 'HEAD'}:
        raise PermissionDenied('No tiene permiso para consultar estos datos en la empresa activa.')
    return request.empresa_erp


def _mode(mode):
    if not isinstance(mode, str) or mode not in {'catalog', 'stock'}:
        raise ValueError('El modo de consulta no es válido.')
    return mode


def _catalog(company):
    base = Producto.objects.filter(empresa=company, eliminado=False)
    validar_relaciones_productos_app(company, base)
    # Explicit projection deliberately excludes every cost and inventory field.
    return base.select_related('impuesto_predeterminado', 'perfil_farmaceutico__categoria').only(
        'id', 'nombre', 'codigo', 'tipo_item', 'unidad_medida', 'activo', 'controla_inventario',
        'precio', 'descripcion', 'impuesto_predeterminado_id', 'impuesto_predeterminado__nombre',
        'perfil_farmaceutico__id', 'perfil_farmaceutico__producto_id', 'perfil_farmaceutico__categoria_id',
        'perfil_farmaceutico__categoria__nombre', 'perfil_farmaceutico__principio_activo',
        'perfil_farmaceutico__producto_controlado', 'perfil_farmaceutico__requiere_refrigeracion',
    ).order_by('nombre', 'id')


def _catalog_item(product):
    profile = getattr(product, 'perfil_farmaceutico', None)
    return {
        'id': product.pk, 'name': product.nombre, 'code': product.codigo or '',
        'kind': product.tipo_item, 'kind_label': product.get_tipo_item_display(),
        'unit': product.unidad_medida, 'unit_label': product.get_unidad_medida_display(),
        'active': product.activo, 'inventory_controlled': product.controla_inventario,
        'price': str(product.precio), 'description': product.descripcion or '',
        'category': profile.categoria.nombre if profile and profile.categoria_id else '',
        'active_ingredient': profile.principio_activo or '' if profile else '',
        'controlled': bool(profile and profile.producto_controlado),
        'refrigerated': bool(profile and profile.requiere_refrigeracion),
        'tax_label': product.impuesto_predeterminado.nombre if product.impuesto_predeterminado_id else '',
        'can_open_detail': True,
    }


def _stock_scope(company):
    # Reuse the original quarantine before any filter, total or JOIN projection.
    # It checks all company/inbound stock FKs but never initializes inventory.
    validar_relaciones_stock_app(company)
    return Producto.objects.filter(empresa=company, activo=True, eliminado=False,
                                   controla_inventario=True, tipo_item='producto')


def _stock_query(company):
    base = _stock_scope(company)
    inventory = InventarioProducto.objects.filter(empresa=company, producto_id=OuterRef('pk'))
    # Group across all active warehouses BEFORE deciding whether a lot has stock.
    # A positive row cancelled by another negative row must not trigger an alert.
    available = ExistenciaLoteBodega.objects.filter(
        empresa=company, lote__empresa=company, lote__producto_id=OuterRef('pk'),
        lote__activo=True, bodega__empresa=company, bodega__activa=True,
    ).order_by().values('lote_id', 'lote__fecha_vencimiento').annotate(lot_total=Sum('cantidad')).filter(lot_total__gt=0)
    today = timezone.localdate()
    decimal = DecimalField(max_digits=12, decimal_places=2)
    return base.annotate(
        native_total=Coalesce(Subquery(inventory.values('existencias')[:1]), Value(_ZERO), output_field=decimal),
        native_minimum=Coalesce(Subquery(inventory.values('stock_minimo')[:1]), Value(_ZERO), output_field=decimal),
        native_expired=Exists(available.filter(lote__fecha_vencimiento__lt=today)),
        native_expiring=Exists(available.filter(lote__fecha_vencimiento__gte=today, lote__fecha_vencimiento__lte=today + timedelta(days=60))),
        native_next=Subquery(available.filter(lote__fecha_vencimiento__isnull=False).order_by('lote__fecha_vencimiento', 'lote_id').values('lote__fecha_vencimiento')[:1]),
    ).only('id', 'nombre', 'codigo', 'unidad_medida').order_by('nombre', 'id')


def _stock_item(product):
    total, minimum = product.native_total, product.native_minimum
    empty = total <= 0
    low = bool(not empty and minimum > 0 and total <= minimum)
    expiry = product.native_next
    return {'id': product.pk, 'name': product.nombre, 'code': product.codigo or '',
            'unit': product.unidad_medida, 'unit_label': product.get_unidad_medida_display(),
            'total': str(total), 'minimum': str(minimum),
            'stock_state': 'empty' if empty else 'low' if low else 'normal',
            'empty': empty, 'low': low, 'expired': product.native_expired, 'expiring': product.native_expiring,
            'next_expiry': expiry.isoformat() if expiry else None,
            'days_to_expiry': (expiry - timezone.localdate()).days if expiry else None,
            'can_open_detail': True}


def _meta(total, page, size):
    more = page * size < total
    return {'total': total, 'page': page, 'page_size': size, 'has_more': more, 'next_page': page + 1 if more else None}


def _normalized(value):
    return ''.join(c for c in unicodedata.normalize('NFD', value) if not '\u0300' <= c <= '\u036f').lower().strip()


def listing(request, *, mode='catalog', q='', stock_filter='all', page=1, page_size=25):
    mode = _mode(mode)
    company = _require(request, 'products_read' if mode == 'catalog' else 'inventory_read')
    q, page, page_size = _parameters(q, page, page_size)
    if stock_filter not in {'all', 'low', 'empty', 'expiring'} or (mode == 'catalog' and stock_filter != 'all'):
        raise ValueError('El filtro de existencias no es válido para esta consulta.')
    if mode == 'catalog':
        queryset = _catalog(company)
        if q:
            queryset = queryset.filter(Q(nombre__icontains=q) | Q(codigo__icontains=q) | Q(descripcion__icontains=q)
                                       | Q(perfil_farmaceutico__principio_activo__icontains=q)
                                       | Q(perfil_farmaceutico__laboratorio__icontains=q)
                                       | Q(perfil_farmaceutico__registro_sanitario__icontains=q))
        total = queryset.count()
        records = list(queryset[(page - 1) * page_size:page * page_size])
        items = [_catalog_item(record) for record in records]
    else:
        queryset = _stock_query(company)
        if stock_filter == 'empty':
            queryset = queryset.filter(native_total__lte=0)
        elif stock_filter == 'low':
            queryset = queryset.filter(native_total__gt=0, native_minimum__gt=0, native_total__lte=F('native_minimum'))
        elif stock_filter == 'expiring':
            queryset = queryset.filter(native_expiring=True)
        if q:
            needle, total, records = _normalized(q), 0, []
            start = (page - 1) * page_size
            for record in queryset.iterator(chunk_size=200):
                if needle in _normalized(f'{record.nombre} {record.codigo or ""}'):
                    if start <= total < start + page_size:
                        records.append(record)
                    total += 1
        else:
            total = queryset.count()
            records = list(queryset[(page - 1) * page_size:page * page_size])
        items = [_stock_item(record) for record in records]
    return {'data': {'mode': mode, 'items': items}, 'meta': {**_meta(total, page, page_size), 'mode': mode,
            'query': q, 'filter': stock_filter, 'price_includes_tax': company.slug in EMPRESAS_PRECIO_FINAL_CON_IMPUESTO if mode == 'catalog' else None}}


def detail(request, product_id, *, mode='catalog'):
    mode = _mode(mode)
    company = _require(request, 'products_read' if mode == 'catalog' else 'inventory_read')
    pk = _positive_integer(product_id, maximum=2**63 - 1)
    product = get_object_or_404(_catalog(company) if mode == 'catalog' else _stock_query(company), pk=pk)
    item = _catalog_item(product) if mode == 'catalog' else _stock_item(product)
    fields = [('Código', item['code']), ('Unidad', item['unit_label'])]
    if mode == 'catalog':
        fields += [('Tipo', item['kind_label']), ('Precio', item['price']), ('Descripción', item['description']),
                   ('Categoría', item['category']), ('Principio activo', item['active_ingredient']), ('Impuesto', item['tax_label'])]
    else:
        fields += [('Existencia', item['total']), ('Stock mínimo', item['minimum'])]
    return {'data': {'mode': mode, 'product': item, 'sections': [{'title': 'Producto' if mode == 'catalog' else 'Existencias',
             'fields': [{'label': label, 'value': value} for label, value in fields]}]}, 'meta': {'mode': mode}}


def stock(request, product_id, *, page=1, page_size=25):
    company = _require(request, 'inventory_read')
    _, page, page_size = _parameters('', page, page_size)
    product = get_object_or_404(_stock_query(company), pk=_positive_integer(product_id, maximum=2**63 - 1))
    rows = ExistenciaLoteBodega.objects.filter(empresa=company, lote__empresa=company, lote__producto=product,
        lote__activo=True, bodega__empresa=company, bodega__activa=True).select_related('lote', 'bodega').order_by(
        F('lote__fecha_vencimiento').asc(nulls_last=True), 'lote__numero_lote', 'lote_id', 'bodega__nombre', 'id')
    total = rows.count()
    items = [{'id': row.pk, 'lot_id': row.lote_id, 'lot_number': row.lote.numero_lote,
              'expires_on': row.lote.fecha_vencimiento.isoformat() if row.lote.fecha_vencimiento else None,
              'expired': row.lote.vencido, 'expiring': row.lote.por_vencer, 'days_to_expiry': row.lote.dias_para_vencer,
              'warehouse_id': row.bodega_id, 'warehouse_name': row.bodega.nombre, 'quantity': str(row.cantidad)}
             for row in rows[(page - 1) * page_size:page * page_size]]
    return {'data': {'product': _stock_item(product), 'items': items}, 'meta': _meta(total, page, page_size)}


def warehouses(request, product_id, *, page=1, page_size=25):
    """Original product-specific warehouse totals, independent of lot paging.

This is not warehouse administration. The inventory reader already sees these
amounts in the original product panel; no catalogue/warehouse-admin grant is
inferred. Zero/negative recorded totals are reported, never repaired or coerced.
"""
    company = _require(request, 'inventory_read')
    _, page, page_size = _parameters('', page, page_size)
    product = get_object_or_404(_stock_query(company), pk=_positive_integer(product_id, maximum=2**63 - 1))
    groups = ExistenciaLoteBodega.objects.filter(
        empresa=company, lote__empresa=company, lote__producto=product, lote__activo=True,
        bodega__empresa=company, bodega__activa=True,
    ).order_by().values('bodega_id', 'bodega__nombre').annotate(native_quantity=Sum('cantidad')).order_by('bodega__nombre', 'bodega_id')
    total = groups.count()
    rows = groups[(page - 1) * page_size:page * page_size]
    return {'data': {'product': _stock_item(product), 'items': [
        {'id': row['bodega_id'], 'name': row['bodega__nombre'], 'quantity': str(row['native_quantity'])} for row in rows
    ]}, 'meta': _meta(total, page, page_size)}


def _date_filter(value):
    if value is None or value == '':
        return None
    if not isinstance(value, str):
        raise ValueError('La fecha del filtro no es válida.')
    parsed = date.fromisoformat(value)
    if parsed.isoformat() != value:
        raise ValueError('La fecha del filtro no es válida.')
    return parsed


def history(request, product_id=None, *, movement_type='', date_from='', date_to='', page=1, page_size=25):
    company = _require(request, 'inventory_history_read')
    _, page, page_size = _parameters('', page, page_size)
    pk = _positive_integer(product_id, maximum=2**63 - 1) if product_id is not None else None
    product = get_object_or_404(Producto.objects.only('id', 'nombre', 'codigo'), empresa=company, pk=pk) if pk else None
    validar_relaciones_kardex_app(company)
    types = dict(MovimientoInventario.TIPOS)
    types.update((key, label) for key, label in MovimientoLoteBodega.TIPOS if key in TIPOS_LOTE_KARDEX and key not in types)
    if not isinstance(movement_type, str) or movement_type not in {'', *types}:
        raise ValueError('El tipo de movimiento no es válido.')
    lower, upper = _date_filter(date_from), _date_filter(date_to)
    general = MovimientoInventario.objects.filter(empresa=company).order_by()
    lots = MovimientoLoteBodega.objects.filter(empresa=company, tipo__in=TIPOS_LOTE_KARDEX).order_by()
    if pk:
        general, lots = general.filter(producto_id=pk), lots.filter(lote__producto_id=pk)
    for field, value in [('tipo', movement_type), ('fecha__date__gte', lower), ('fecha__date__lte', upper)]:
        if value:
            general, lots = general.filter(**{field: value}), lots.filter(**{field: value})
    duplicate = general.filter(tipo='regalia', producto_id=OuterRef('lote__producto_id'),
                               bodega_id=OuterRef('bodega_id'), referencia=OuterRef('referencia'))
    lots = lots.alias(native_duplicate=Exists(duplicate)).exclude(
        Q(tipo='regalia') & Q(referencia__isnull=False) & ~Q(referencia='') & Q(native_duplicate=True))
    # Keep original stable tie order: general before lote for equal fecha and id.
    def indices(queryset, origin):
        return queryset.annotate(native_origin=Value(origin, output_field=IntegerField())).values('id', 'fecha', 'native_origin')
    merged = indices(general, 0).union(indices(lots, 1), all=True).order_by('-fecha', '-id', 'native_origin')
    total = merged.count()
    keys = list(merged[(page - 1) * page_size:page * page_size])
    records = {}
    # Only page-sized objects and non-financial related display data are fetched.
    movement_fields = ('id', 'empresa_id', 'bodega_id', 'bodega__nombre', 'usuario_id',
                       'usuario__first_name', 'usuario__last_name', 'usuario__username',
                       'tipo', 'cantidad', 'existencia_anterior', 'existencia_resultante',
                       'referencia', 'observacion', 'fecha', 'fecha_creacion')
    for origin, queryset in [
        (0, general.select_related('bodega', 'usuario', 'producto').only(
            *movement_fields, 'producto_id', 'producto__nombre')),
        (1, lots.select_related('bodega', 'usuario', 'lote__producto').only(
            *movement_fields, 'lote_id', 'lote__numero_lote', 'lote__fecha_vencimiento',
            'lote__producto_id', 'lote__producto__nombre')),
    ]:
        ids = [row['id'] for row in keys if row['native_origin'] == origin]
        for record in queryset.filter(pk__in=ids):
            records[(origin, record.pk)] = record
    ordered = [records[(row['native_origin'], row['id'])] for row in keys]
    anotar_usuarios_kardex(ordered, company)
    items = []
    for row, record in zip(keys, ordered):
        actor = record.usuario_kardex
        lot = record.lote if row['native_origin'] else None
        item_product = lot.producto if lot else record.producto
        items.append({'id': record.pk, 'origin': 'lote' if lot else 'general', 'occurred_at': timezone.localtime(record.fecha).isoformat(),
            'product_id': item_product.pk, 'product_name': item_product.nombre,
            'type': record.tipo, 'type_label': record.get_tipo_display(), 'warehouse_name': record.bodega.nombre if record.bodega_id else 'General',
            'actor': (actor.get_full_name() or actor.get_username()) if actor else 'Sin registro',
            'quantity': str(record.cantidad), 'before': str(record.existencia_anterior), 'after': str(record.existencia_resultante),
            'lot_number': lot.numero_lote if lot else None, 'expires_on': lot.fecha_vencimiento.isoformat() if lot and lot.fecha_vencimiento else None,
            'reference': record.referencia or '', 'observation': record.observacion or ''})
    def summary(queryset):
        return queryset.aggregate(entries=Count('pk', filter=Q(tipo__in=_ENTRIES)), exits=Count('pk', filter=Q(tipo__in=_EXITS)))
    general_summary, lot_summary = summary(general), summary(lots)
    return {'data': {'product': {'id': product.pk, 'name': product.nombre, 'code': product.codigo or ''} if product else None, 'items': items,
            'summary': {'total': total, 'entries': general_summary['entries'] + lot_summary['entries'],
                        'exits': general_summary['exits'] + lot_summary['exits']},
            'types': [{'value': key, 'label': label} for key, label in types.items()]},
            'meta': {**_meta(total, page, page_size), 'movement_type': movement_type, 'date_from': date_from or '', 'date_to': date_to or ''}}
