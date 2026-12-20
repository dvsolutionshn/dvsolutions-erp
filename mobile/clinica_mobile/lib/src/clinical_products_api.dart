part of 'clinical_api.dart';

void _stockScope(ClinicalStockScope scope) {
  if (!clinicalStockOperations.contains(scope.operation)) {
    throw const ClinicalFailure('invalid_request');
  }
  if (scope.productId != null) _validateId(scope.productId!);
}

void _productMode(String mode) {
  if (!clinicalProductModes.contains(mode)) {
    throw const ClinicalFailure('invalid_request');
  }
}

String _productDecimal(dynamic value) {
  if (value is! String ||
      value.length > 80 ||
      !RegExp(r'^-?[0-9]+(?:\.[0-9]+)?$').hasMatch(value)) {
    throw const ClinicalFailure('invalid_response');
  }
  return value;
}

String? _productDate(dynamic value) {
  if (value == null) return null;
  if (value is! String) throw const ClinicalFailure('invalid_response');
  _day(value);
  return value;
}

String _inventoryLocalStamp(String value) {
  // Movement audits include the clinic offset. Keep their civil components for
  // display, rather than converting them to the phone's time zone.
  final offset = RegExp(r'(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])$');
  final local = value.replaceFirst(offset, '');
  _wallTime(local);
  if (local != value && DateTime.tryParse(value) == null) {
    throw const ClinicalFailure('invalid_response');
  }
  return local;
}

ClinicalProduct _productItem(Map<String, dynamic> data, String mode) {
  final id = _id(data),
      name = _string(data, 'name'),
      code = _clinicalText(data['code']);
  final unit = _string(data, 'unit_label'),
      open = _boolean(data, 'can_open_detail');
  if (mode == 'catalog') {
    // Catalog permission is not permission to receive stock or cost data.
    if ([
      'total',
      'minimum',
      'stock_state',
      'low',
      'empty',
      'expiring',
      'expired',
      'cost',
      'costo',
    ].any(data.containsKey)) {
      throw const ClinicalFailure('invalid_response');
    }
    return ClinicalProduct(
      id: id,
      mode: mode,
      name: name,
      code: code,
      unitLabel: unit,
      canOpenDetail: open,
      price: _productDecimal(data['price']),
      kindLabel: _string(data, 'kind_label'),
      active: _boolean(data, 'active'),
    );
  }
  if (['price', 'cost', 'costo'].any(data.containsKey)) {
    throw const ClinicalFailure('invalid_response');
  }
  final state = _string(data, 'stock_state'),
      low = _boolean(data, 'low'),
      empty = _boolean(data, 'empty');
  if (!{'empty', 'low', 'normal'}.contains(state) ||
      low != (state == 'low') ||
      empty != (state == 'empty')) {
    throw const ClinicalFailure('invalid_response');
  }
  return ClinicalProduct(
    id: id,
    mode: mode,
    name: name,
    code: code,
    unitLabel: unit,
    canOpenDetail: open,
    total: _productDecimal(data['total']),
    minimum: _productDecimal(data['minimum']),
    stockState: state,
    low: low,
    empty: empty,
    expiring: _boolean(data, 'expiring'),
    expired: _boolean(data, 'expired'),
    nextExpiry: _productDate(data['next_expiry']),
  );
}

extension ClinicalProductsApi on ClinicalApiClient {
  Future<ClinicalProductPage> products({
    required String mode,
    String query = '',
    String filter = 'all',
    int page = 1,
    int pageSize = 25,
  }) async {
    _productMode(mode);
    if (!clinicalStockFilters.contains(filter) ||
        (mode == 'catalog' && filter != 'all')) {
      throw const ClinicalFailure('invalid_request');
    }
    final scope = _active();
    final json = await _request(
      'GET',
      'products/',
      headers: _headers(scope),
      expectedCompany: scope.company.slug,
      query: {..._query(query, page, pageSize), 'mode': mode, 'filter': filter},
    );
    final data = _object(json['data']);
    if (data['mode'] != mode) throw const ClinicalFailure('invalid_response');
    final parsed = _documentPage(
      json,
      page,
      pageSize,
      (item) => _productItem(_object(item), mode),
    );
    if (parsed.items.map((item) => item.id).toSet().length !=
        parsed.items.length) {
      throw const ClinicalFailure('invalid_response');
    }
    return ClinicalProductPage(
      mode: mode,
      items: parsed.items,
      page: parsed.page,
      total: parsed.total,
      nextPage: parsed.nextPage,
    );
  }

  Future<ClinicalProductDetail> product(
    String id, {
    required String mode,
  }) async {
    _validateId(id);
    _productMode(mode);
    final scope = _active();
    final json = await _request(
      'GET',
      'products/$id/',
      headers: _headers(scope),
      expectedCompany: scope.company.slug,
      query: {'mode': mode},
    );
    final data = _object(json['data']);
    if (data['mode'] != mode) throw const ClinicalFailure('invalid_response');
    final product = _productItem(_object(data['product']), mode);
    if (product.id != id) throw const ClinicalFailure('invalid_response');
    return ClinicalProductDetail(
      product,
      _clinicalReadSections(data['sections']),
      photos: _photoDescriptor(
        data['photos'],
        family: 'operations',
        feature: 'product_photos',
        recordId: id,
      ),
    );
  }

  Future<ClinicalProductStockPage> productStock(
    String id, {
    int page = 1,
    int pageSize = 25,
  }) async {
    _validateId(id);
    final scope = _active();
    final json = await _request(
      'GET',
      'products/$id/stock/',
      headers: _headers(scope),
      expectedCompany: scope.company.slug,
      query: _query('', page, pageSize)..remove('q'),
    );
    final data = _object(json['data']),
        product = _productItem(_object(data['product']), 'stock');
    if (product.id != id) throw const ClinicalFailure('invalid_response');
    final parsed = _documentPage(json, page, pageSize, (value) {
      final row = _object(value);
      return ClinicalProductLot(
        id: _id(row),
        lotId: _relationId(row['lot_id']),
        number: _string(row, 'lot_number'),
        warehouseId: _relationId(row['warehouse_id']),
        warehouse: _string(row, 'warehouse_name'),
        quantity: _productDecimal(row['quantity']),
        expiry: _productDate(row['expires_on']),
        expired: _boolean(row, 'expired'),
        expiring: _boolean(row, 'expiring'),
      );
    });
    if (parsed.items.map((row) => row.id).toSet().length !=
        parsed.items.length) {
      throw const ClinicalFailure('invalid_response');
    }
    return ClinicalProductStockPage(
      product: product,
      items: parsed.items,
      page: parsed.page,
      total: parsed.total,
      nextPage: parsed.nextPage,
    );
  }

  Future<ClinicalInventoryHistory> productHistory({
    String? productId,
    String type = '',
    String dateFrom = '',
    String dateTo = '',
    int page = 1,
    int pageSize = 25,
  }) async {
    if (productId != null) _validateId(productId);
    if (type.length > 60 || !RegExp(r'^[a-zA-Z0-9_-]*$').hasMatch(type)) {
      throw const ClinicalFailure('invalid_request');
    }
    if (dateFrom.isNotEmpty) _day(dateFrom);
    if (dateTo.isNotEmpty) _day(dateTo);
    if (dateFrom.isNotEmpty &&
        dateTo.isNotEmpty &&
        dateFrom.compareTo(dateTo) > 0) {
      throw const ClinicalFailure('invalid_request');
    }
    final scope = _active();
    final json = await _request(
      'GET',
      productId == null ? 'inventory/history/' : 'products/$productId/history/',
      headers: _headers(scope),
      expectedCompany: scope.company.slug,
      query: {
        ..._query('', page, pageSize)..remove('q'),
        'type': type,
        'date_from': dateFrom,
        'date_to': dateTo,
      },
    );
    final data = _object(json['data']);
    if (productId != null && _id(_object(data['product'])) != productId) {
      throw const ClinicalFailure('invalid_response');
    }
    final parsed = _documentPage(json, page, pageSize, (raw) {
      final row = _object(raw),
          pid = _relationId(row['product_id']),
          origin = _string(row, 'origin'),
          stamp = _inventoryLocalStamp(_string(row, 'occurred_at'));
      if ((productId != null && pid != productId) ||
          !{'general', 'lote'}.contains(origin)) {
        throw const ClinicalFailure('invalid_response');
      }
      return ClinicalInventoryMovement(
        id: _id(row),
        origin: origin,
        productId: pid,
        productName: _string(row, 'product_name'),
        occurredAt: stamp,
        typeLabel: _string(row, 'type_label'),
        warehouse: _clinicalText(row['warehouse_name']),
        actor: _clinicalText(row['actor']),
        quantity: _productDecimal(row['quantity']),
        before: _productDecimal(row['before']),
        after: _productDecimal(row['after']),
        lotNumber: row['lot_number'] == null
            ? null
            : _clinicalText(row['lot_number']),
        expiry: _productDate(row['expires_on']),
        reference: _clinicalText(row['reference']),
        observation: _clinicalText(row['observation']),
      );
    });
    if (parsed.items.map((row) => '${row.origin}:${row.id}').toSet().length !=
        parsed.items.length) {
      throw const ClinicalFailure('invalid_response');
    }
    final summary = _object(data['summary']), types = data['types'];
    if (types is! List || types.length > 50) {
      throw const ClinicalFailure('invalid_response');
    }
    final choices = types
        .map((row) {
          final value = _object(row);
          return ClinicalFormChoice(
            _string(value, 'value'),
            _string(value, 'label'),
          );
        })
        .toList(growable: false);
    for (final key in ['total', 'entries', 'exits']) {
      if (summary[key] is! int || summary[key] < 0) {
        throw const ClinicalFailure('invalid_response');
      }
    }
    return ClinicalInventoryHistory(
      items: parsed.items,
      types: choices,
      page: parsed.page,
      total: parsed.total,
      nextPage: parsed.nextPage,
      entries: summary['entries'],
      exits: summary['exits'],
    );
  }

  Future<ClinicalWarehouseStockPage> productWarehouses(
    String id, {
    int page = 1,
    int pageSize = 25,
  }) async {
    _validateId(id);
    final scope = _active();
    final json = await _request(
      'GET',
      'products/$id/warehouses/',
      headers: _headers(scope),
      expectedCompany: scope.company.slug,
      query: _query('', page, pageSize)..remove('q'),
    );
    final data = _object(json['data']),
        product = _productItem(_object(data['product']), 'stock');
    if (product.id != id) throw const ClinicalFailure('invalid_response');
    final parsed = _documentPage(json, page, pageSize, (value) {
      final row = _object(value);
      return ClinicalWarehouseStock(
        _id(row),
        _string(row, 'name'),
        _productDecimal(row['quantity']),
      );
    });
    if (parsed.items.map((row) => row.id).toSet().length !=
        parsed.items.length) {
      throw const ClinicalFailure('invalid_response');
    }
    return ClinicalWarehouseStockPage(
      product: product,
      items: parsed.items,
      page: parsed.page,
      total: parsed.total,
      nextPage: parsed.nextPage,
    );
  }
}
