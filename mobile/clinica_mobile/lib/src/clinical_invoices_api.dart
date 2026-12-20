part of 'clinical_api.dart';

ClinicalInvoiceProduct _invoiceProduct(Map<String, dynamic> row) {
  final details = _object(row['details']);
  final kind = _string(details, 'tipo_item');
  if (!{'producto', 'servicio'}.contains(kind)) {
    throw const ClinicalFailure('invalid_response');
  }
  return ClinicalInvoiceProduct(
    _id(row),
    _string(row, 'label'),
    _clinicalText(details['codigo']),
    kind,
    _productDecimal(details['precio']),
    _productDecimal(details['impuesto']),
  );
}

ClinicalInvoiceSummary _invoiceSummary(
  Map<String, dynamic> row, {
  String? id,
  bool? document,
  bool? share,
}) {
  final currency = _string(row, 'currency'),
      state = _string(row, 'state'),
      date = _string(row, 'date');
  if (!{'HNL', 'USD'}.contains(currency) ||
      !{'borrador', 'emitida', 'anulada'}.contains(state)) {
    throw const ClinicalFailure('invalid_response');
  }
  _day(date);
  final number = _clinicalText(row['number']),
      last = _string(row, 'number_last4');
  final digits = number.replaceAll(RegExp('[^0-9]'), '');
  final expected = digits.isEmpty
      ? 'S/N'
      : digits.substring(digits.length > 4 ? digits.length - 4 : 0);
  if (last != expected) throw const ClinicalFailure('invalid_response');
  return ClinicalInvoiceSummary(
    id: id ?? _id(row),
    number: number,
    shortNumber: last,
    client: _string(row, 'client_name'),
    total: _productDecimal(row['total']),
    currency: currency,
    date: date,
    state: state,
    stateLabel: _string(row, 'state_label'),
    canDocument: document ?? _boolean(row, 'can_document'),
    canShare: share ?? false,
  );
}

void _invoiceFeature(String feature) {
  if (!{'invoices', 'invoice_products'}.contains(feature)) {
    throw const ClinicalFailure('invalid_request');
  }
}

List<ClinicalInvoiceAction> _invoiceActions(
  dynamic raw, {
  required bool payment,
}) {
  if (raw is! List || raw.length > 8) {
    throw const ClinicalFailure('invalid_response');
  }
  const invoiceActions = {
        'edit',
        'date',
        'fiscal',
        'void',
        'delete_draft',
        'delete_historical',
        'payment_create',
        'send',
      },
      paymentActions = {'payment_edit', 'payment_void'};
  final seen = <String>{};
  final actions = raw
      .map((value) {
        final row = _object(value),
            action = _string(row, 'action'),
            label = _string(row, 'label');
        if (row.length != 2 ||
            label.length > 120 ||
            !(payment ? paymentActions : invoiceActions).contains(action) ||
            !seen.add(action)) {
          throw const ClinicalFailure('invalid_response');
        }
        return ClinicalInvoiceAction(action, label);
      })
      .toList(growable: false);
  if (seen.containsAll({'delete_draft', 'delete_historical'})) {
    throw const ClinicalFailure('invalid_response');
  }
  return List.unmodifiable(actions);
}

ClinicalInvoicePayment _invoicePayment(dynamic raw) {
  final row = _object(raw);
  return ClinicalInvoicePayment(
    id: _id(row),
    sections: _clinicalReadSections(row['sections']),
    actions: _invoiceActions(row['actions'], payment: true),
    canDocument: _boolean(row, 'can_document'),
  );
}

ClinicalInvoiceDelivery? _invoiceDelivery(dynamic raw) {
  if (raw == null) return null;
  final row = _object(raw),
      status = _string(row, 'status'),
      label = _string(row, 'label');
  if (!{'ready', 'unavailable', 'sent', 'failed', 'unknown'}.contains(status) ||
      label.length > 500) {
    throw const ClinicalFailure('invalid_response');
  }
  return ClinicalInvoiceDelivery(status, label);
}

extension ClinicalInvoicesApi on ClinicalApiClient {
  Future<ClinicalInvoiceForm> invoiceForm() async {
    final active = _active();
    final json = await _request(
      'GET',
      'workspace/operations/invoices/form/',
      headers: _headers(active),
      expectedCompany: active.company.slug,
      query: _workspaceQuery(clinicalInvoiceScope),
    );
    final data = _object(json['data']), raw = _object(data['invoice']);
    final base = _clinicalForm(
      data,
      ClinicalFormResource.workspace,
      null,
      workspaceScope: clinicalInvoiceScope,
    );
    if (raw['max_lines'] != 100 ||
        raw['client_lookup'] != true ||
        raw['lines'] is! List ||
        (raw['lines'] as List).isNotEmpty) {
      throw const ClinicalFailure('invalid_response');
    }
    final names = base.fields.map((f) => f.name).toSet();
    if (names.length != 5 ||
        !names.containsAll({
          'client_ref',
          'fecha',
          'metodo',
          'cuenta_financiera',
          'referencia',
        })) {
      throw const ClinicalFailure('invalid_response');
    }
    // Reuse the bounded standard field parser for the line schema as well.
    final lineData = Map<String, dynamic>.from(data)
      ..['sections'] = [
        {'title': 'Productos y servicios', 'fields': raw['line_fields']},
      ];
    final lineForm = _clinicalForm(
      lineData,
      ClinicalFormResource.workspace,
      null,
      workspaceScope: clinicalInvoiceScope,
    );
    final fields = lineForm.fields.toList(growable: false);
    if (fields.length != 4 ||
        !fields.map((f) => f.name).toSet().containsAll({
          'producto_id',
          'cantidad',
          'precio_unitario',
          'comentario',
        })) {
      throw const ClinicalFailure('invalid_response');
    }
    return ClinicalInvoiceForm(
      base,
      maxLines: 100,
      pricesIncludeTax: _boolean(raw, 'prices_include_tax'),
      canCreateProduct: _boolean(raw, 'can_create_product'),
      lineFields: fields,
    );
  }

  Future<ClinicalFormDefinition> invoiceProductForm() async {
    final active = _active();
    final json = await _request(
      'GET',
      'workspace/operations/invoice_products/form/',
      headers: _headers(active),
      expectedCompany: active.company.slug,
      query: _workspaceQuery(clinicalInvoiceProductScope),
    );
    return _clinicalForm(
      _object(json['data']),
      ClinicalFormResource.workspace,
      null,
      workspaceScope: clinicalInvoiceProductScope,
    );
  }

  Future<ClinicalPage<ClinicalInvoiceClient>> invoiceClients(
    String query, {
    int page = 1,
  }) async {
    final json = await _invoiceOptions('client_ref', query, page: page);
    final result = _page(json, (row) {
      final kind = _string(row, 'kind'), details = _object(row['details']);
      if (!{'client', 'patient'}.contains(kind)) {
        throw const ClinicalFailure('invalid_response');
      }
      return ClinicalInvoiceClient(
        _id(row),
        kind,
        _string(row, 'label'),
        _clinicalText(details['rtn']),
        _clinicalText(details['telefono']),
      );
    });
    if (result.page != page ||
        result.pageSize != 25 ||
        result.items.map((v) => '${v.kind}:${v.id}').toSet().length !=
            result.items.length) {
      throw const ClinicalFailure('invalid_response');
    }
    return result;
  }

  Future<ClinicalPage<ClinicalInvoiceProduct>> invoiceProducts(
    String query, {
    int page = 1,
  }) async {
    final json = await _invoiceOptions('producto_id', query, page: page);
    final result = _page(json, _invoiceProduct);
    if (result.page != page ||
        result.pageSize != 25 ||
        result.items.map((v) => v.id).toSet().length != result.items.length) {
      throw const ClinicalFailure('invalid_response');
    }
    return result;
  }

  Future<ClinicalPage<ClinicalInvoiceAccount>> invoiceAccounts({
    int page = 1,
  }) async {
    final json = await _invoiceOptions('cuenta_financiera', '', page: page);
    final result = _page(json, (row) {
      final details = _object(row['details']), kind = _string(details, 'tipo');
      return ClinicalInvoiceAccount(_id(row), _string(row, 'label'), kind);
    });
    if (result.page != page ||
        result.pageSize != 25 ||
        result.items.map((v) => v.id).toSet().length != result.items.length) {
      throw const ClinicalFailure('invalid_response');
    }
    return result;
  }

  Future<Map<String, dynamic>> _invoiceOptions(
    String field,
    String query, {
    required int page,
  }) async {
    final active = _active();
    return _request(
      'GET',
      'workspace/operations/invoices/options/',
      headers: _headers(active),
      expectedCompany: active.company.slug,
      query: {
        ..._query(query, page, 25),
        ..._workspaceQuery(clinicalInvoiceScope),
        'field': field,
      },
    );
  }

  Future<String> saveInvoice(
    ClinicalInvoiceForm form,
    Map<String, Object?> fields,
  ) async {
    final raw = fields['lines'];
    if (fields.length != 6 ||
        !fields.keys.toSet().containsAll({
          'client_ref',
          'fecha',
          'metodo',
          'cuenta_financiera',
          'referencia',
          'lines',
        }) ||
        raw is! List ||
        raw.isEmpty ||
        raw.length > form.maxLines) {
      throw const ClinicalFailure('invalid_request');
    }
    final client = _object(fields['client_ref']);
    if (client.length != 2 || !{'client', 'patient'}.contains(client['kind'])) {
      throw const ClinicalFailure('invalid_request');
    }
    _validateId('${client['id']}');
    _day('${fields['fecha']}');
    for (final value in raw) {
      final line = _object(value);
      if (line.length != 4 ||
          !line.keys.toSet().containsAll({
            'producto_id',
            'cantidad',
            'precio_unitario',
            'comentario',
          }) ||
          line['cantidad'] is! String ||
          line['precio_unitario'] is! String ||
          line['comentario'] is! String ||
          (line['comentario'] as String).length > 1000) {
        throw const ClinicalFailure('invalid_request');
      }
      _validateId('${line['producto_id']}');
    }
    final data = await _submitInvoiceForm(form.form, fields, 'invoices');
    if (data['saved'] != true) throw const ClinicalFailure('invalid_response');
    return _id(data);
  }

  Future<ClinicalInvoiceProduct> saveInvoiceProduct(
    ClinicalFormDefinition form,
    Map<String, Object?> fields,
  ) async {
    final allowed = form.fields
        .where((f) => !f.readOnly)
        .map((f) => f.name)
        .toSet();
    if (fields.keys.any((key) => !allowed.contains(key))) {
      throw const ClinicalFailure('invalid_request');
    }
    final data = await _submitInvoiceForm(form, fields, 'invoice_products');
    final product = _invoiceProduct(_object(data['product']));
    if (data['saved'] != true || product.id != _id(data)) {
      throw const ClinicalFailure('invalid_response');
    }
    return product;
  }

  Future<Map<String, dynamic>> _submitInvoiceForm(
    ClinicalFormDefinition form,
    Map<String, Object?> fields,
    String feature,
  ) async {
    _invoiceFeature(feature);
    final expected = feature == 'invoices'
        ? clinicalInvoiceScope
        : clinicalInvoiceProductScope;
    if (form.resource != ClinicalFormResource.workspace ||
        form.id != null ||
        jsonEncode(form.workspaceScope?.toJson()) !=
            jsonEncode(expected.toJson())) {
      throw const ClinicalFailure('invalid_request');
    }
    final body = {
      'fields': fields,
      'revision': form.revision,
      'submission_key': form.submissionKey,
    };
    if (utf8.encode(jsonEncode(body)).length > 64 * 1024) {
      throw const ClinicalFailure('invalid_request');
    }
    final active = _active();
    final json = await _request(
      'POST',
      'workspace/operations/$feature/',
      headers: _headers(active),
      expectedCompany: active.company.slug,
      query: _workspaceQuery(expected),
      body: body,
    );
    return _object(json['data']);
  }

  Future<ClinicalPage<ClinicalInvoiceSummary>> invoices({
    String query = '',
    int page = 1,
  }) async {
    final active = _active();
    final json = await _request(
      'GET',
      'workspace/operations/invoices/',
      headers: _headers(active),
      expectedCompany: active.company.slug,
      query: _query(query, page, 25),
    );
    final result = _page(json, (row) => _invoiceSummary(row));
    if (result.page != page ||
        result.pageSize != 25 ||
        result.items.map((v) => v.id).toSet().length != result.items.length) {
      throw const ClinicalFailure('invalid_response');
    }
    return result;
  }

  Future<ClinicalInvoiceDetail> invoice(String id) async {
    _validateId(id);
    final active = _active();
    final json = await _request(
      'GET',
      'workspace/operations/invoices/$id/',
      headers: _headers(active),
      expectedCompany: active.company.slug,
    );
    final data = _object(json['data']), raw = _object(data['invoice']);
    final actions = _invoiceActions(data['actions'] ?? [], payment: false),
        paymentRows = data['payments'] ?? [],
        canUsePayments = data.containsKey('can_use_payments')
            ? _boolean(data, 'can_use_payments')
            : false;
    if (_id(data) != id ||
        (_boolean(data, 'can_share') && !_boolean(data, 'can_document')) ||
        _boolean(data, 'can_edit') != actions.any((a) => a.action == 'edit') ||
        paymentRows is! List ||
        paymentRows.length > 500) {
      throw const ClinicalFailure('invalid_response');
    }
    final payments = paymentRows.map(_invoicePayment).toList(growable: false),
        delivery = _invoiceDelivery(data['delivery']);
    if (payments.map((p) => p.id).toSet().length != payments.length ||
        (!canUsePayments &&
            (payments.isNotEmpty ||
                actions.any((a) => a.action == 'payment_create'))) ||
        (delivery != null &&
            delivery.status != 'ready' &&
            actions.any((a) => a.action == 'send'))) {
      throw const ClinicalFailure('invalid_response');
    }
    return ClinicalInvoiceDetail(
      _invoiceSummary(
        raw,
        id: id,
        document: _boolean(data, 'can_document'),
        share: _boolean(data, 'can_share'),
      ),
      _clinicalReadSections(data['sections']),
      canTicket: _boolean(raw, 'can_ticket'),
      actions: actions,
      payments: List.unmodifiable(payments),
      canUsePayments: canUsePayments,
      delivery: delivery,
    );
  }

  Future<ClinicalDownloadedFile> invoiceDocument(
    String id, {
    String kind = 'pdf',
  }) {
    _validateId(id);
    if (!{'pdf', 'ticket'}.contains(kind)) {
      throw const ClinicalFailure('invalid_request');
    }
    return _protectedFile(
      'workspace/operations/invoices/$id/document/',
      query: {'kind': kind},
      name: 'factura-$id.pdf',
      allowedTypes: const {'application/pdf'},
    );
  }

  Future<ClinicalDownloadedFile> invoicePaymentReceipt(
    String invoiceId,
    String paymentId,
  ) {
    _validateId(invoiceId);
    _validateId(paymentId);
    return _protectedFile(
      'invoices/$invoiceId/payments/$paymentId/receipt/',
      name: 'recibo-$paymentId.pdf',
      allowedTypes: const {'application/pdf'},
    );
  }
}
