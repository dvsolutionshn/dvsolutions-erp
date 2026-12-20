part of 'clinical_api.dart';

void _validateDeliveryScope(ClinicalDeliveryScope scope) {
  if (!clinicalDeliveryKinds.contains(scope.kind) ||
      !clinicalDeliveryChannels.contains(scope.channel) ||
      (scope.channel == 'whatsapp_manual' && scope.kind != 'manuals') ||
      (scope.kind == 'preconsultation' && scope.channel != 'whatsapp')) {
    throw const ClinicalFailure('invalid_request');
  }
  _validateId(scope.patientId);
  if (int.tryParse(scope.patientId) == null) {
    throw const ClinicalFailure('invalid_request');
  }
  if (scope.kind == 'manuals') {
    if (scope.recordId != null ||
        scope.manualIds.isEmpty ||
        scope.manualIds.length > 80) {
      throw const ClinicalFailure('invalid_request');
    }
    int? previous;
    for (final value in scope.manualIds) {
      _validateId(value);
      final id = int.tryParse(value);
      if (id == null || previous != null && id <= previous) {
        throw const ClinicalFailure('invalid_request');
      }
      previous = id;
    }
  } else {
    if (scope.recordId == null || scope.manualIds.isNotEmpty) {
      throw const ClinicalFailure('invalid_request');
    }
    _validateId(scope.recordId!);
    if (int.tryParse(scope.recordId!) == null) {
      throw const ClinicalFailure('invalid_request');
    }
  }
}

Map<String, String> _deliveryQuery(ClinicalDeliveryScope scope) => {
  'patient_id': scope.patientId,
  if (scope.recordId != null) 'record_id': scope.recordId!,
  if (scope.manualIds.isNotEmpty) 'manual_ids': scope.manualIds.join(','),
};

ClinicalDeliveryScope _deliveryScope(dynamic raw) {
  final row = _object(raw);
  const keys = {'kind', 'patient_id', 'record_id', 'manual_ids', 'channel'};
  if (row.length != keys.length ||
      !row.keys.every(keys.contains) ||
      row['manual_ids'] is! List) {
    throw const ClinicalFailure('invalid_response');
  }
  final value = ClinicalDeliveryScope(
    kind: _string(row, 'kind'),
    patientId: _relationId(row['patient_id']),
    recordId: row['record_id'] == null ? null : _relationId(row['record_id']),
    manualIds: List.unmodifiable((row['manual_ids'] as List).map(_relationId)),
    channel: _string(row, 'channel'),
  );
  try {
    _validateDeliveryScope(value);
  } on ClinicalFailure {
    throw const ClinicalFailure('invalid_response');
  }
  return value;
}

bool _sameDeliveryScope(ClinicalDeliveryScope a, ClinicalDeliveryScope b) =>
    a.kind == b.kind &&
    a.patientId == b.patientId &&
    a.recordId == b.recordId &&
    a.channel == b.channel &&
    listEquals(a.manualIds, b.manualIds);

String _deliveryText(dynamic raw, int maximum, {bool empty = false}) {
  if (raw is! String ||
      raw.length > maximum ||
      (!empty && raw.trim().isEmpty) ||
      raw.contains(RegExp(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]'))) {
    throw const ClinicalFailure('invalid_response');
  }
  return raw;
}

String _deliveryDocumentKey(dynamic raw) {
  final value = _deliveryText(raw, 100);
  if (!RegExp(
        r'^(?:recipe|manual|preconsultation|expense):[1-9][0-9]{0,18}(?::[a-z][a-z0-9_]{0,30})?$',
      ).hasMatch(value) ||
      int.tryParse(value.split(':')[1]) == null) {
    throw const ClinicalFailure('invalid_response');
  }
  return value;
}

ClinicalDeliveryDefinition _deliveryDefinition(
  Map<String, dynamic> data,
  ClinicalDeliveryScope expected, {
  required bool requiresPreview,
}) {
  const keys = {
    'schema_version',
    'title',
    'scope',
    'revision',
    'submission_key',
    'patient',
    'recipient',
    'documents',
    'recipient_fields',
    'warning',
    'submit_label',
    'submit_confirmation',
    'status',
    'retry_allowed',
    'transient_required_fields',
    'requires_preview',
  };
  if (data.length != keys.length ||
      !data.keys.every(keys.contains) ||
      data['schema_version'] != 1 ||
      data['status'] != 'ready' ||
      data['retry_allowed'] != false ||
      data['requires_preview'] != requiresPreview ||
      data['revision'] is! String ||
      !RegExp(r'^[a-f0-9]{64}$').hasMatch(data['revision'] as String) ||
      data['submission_key'] is! String ||
      !RegExp(r'^[a-f0-9]{32}$').hasMatch(data['submission_key'] as String)) {
    throw const ClinicalFailure('invalid_response');
  }
  final transientFields = data['transient_required_fields'];
  if (transientFields is! List ||
      !listEquals(
        transientFields,
        expected.kind == 'preconsultation' ? ['enlace_publico'] : [],
      )) {
    throw const ClinicalFailure('invalid_response');
  }
  final scope = _deliveryScope(data['scope']),
      patient = _object(data['patient']),
      recipient = _object(data['recipient']),
      confirmation = _object(data['submit_confirmation']),
      documents = data['documents'],
      fields = data['recipient_fields'];
  if (!_sameDeliveryScope(scope, expected) ||
      _id(patient) != scope.patientId ||
      documents is! List ||
      documents.isEmpty ||
      documents.length > 81 ||
      fields is! List ||
      fields.length > 1 ||
      recipient.keys.toSet().difference({'display', 'masked'}).isNotEmpty ||
      recipient.length != 2 ||
      confirmation.length != 3 ||
      !confirmation.keys.every(
        {'title', 'message', 'confirm_label'}.contains,
      )) {
    throw const ClinicalFailure('invalid_response');
  }
  final parsedDocuments = documents
      .map((raw) {
        final item = _object(raw);
        if (item.length != 2 || !item.keys.every({'key', 'label'}.contains)) {
          throw const ClinicalFailure('invalid_response');
        }
        return ClinicalDeliveryDocument(
          key: _deliveryDocumentKey(item['key']),
          label: _deliveryText(item['label'], 1000),
        );
      })
      .toList(growable: false);
  if (parsedDocuments.map((item) => item.key).toSet().length !=
          documents.length ||
      (scope.kind == 'manuals' && documents.length != scope.manualIds.length) ||
      ({'expense', 'preconsultation'}.contains(scope.kind) &&
          documents.length != 1)) {
    throw const ClinicalFailure('invalid_response');
  }
  final documentKeys = parsedDocuments.map((item) => item.key).toList();
  if (scope.kind == 'recipe'
      ? documentKeys.first != 'recipe:${scope.recordId}' ||
            documentKeys
                .skip(1)
                .any(
                  (key) => !RegExp(r'^manual:[1-9][0-9]{0,18}$').hasMatch(key),
                )
      : scope.kind == 'manuals'
      ? !setEquals(
          documentKeys.toSet(),
          scope.manualIds.map((id) => 'manual:$id').toSet(),
        )
      : documentKeys.single !=
            (scope.kind == 'expense'
                ? 'expense:${scope.recordId}:pdf'
                : 'preconsultation:${scope.recordId}')) {
    throw const ClinicalFailure('invalid_response');
  }
  final parsedFields = fields
      .map((raw) {
        final item = _object(raw),
            name = scope.channel == 'correo' ? 'email' : 'telefono',
            type = scope.channel == 'correo' ? 'email' : 'phone';
        if (scope.kind != 'expense' ||
            item.length != 5 ||
            !item.keys.every(
              {'name', 'label', 'type', 'value', 'required'}.contains,
            ) ||
            item['name'] != name ||
            item['type'] != type) {
          throw const ClinicalFailure('invalid_response');
        }
        return ClinicalDeliveryRecipientField(
          name: name,
          label: _deliveryText(item['label'], 120),
          type: type,
          value: _deliveryText(
            item['value'],
            type == 'email' ? 254 : 80,
            empty: true,
          ),
          required: _boolean(item, 'required'),
        );
      })
      .toList(growable: false);
  if (scope.kind == 'expense' && parsedFields.length != 1) {
    throw const ClinicalFailure('invalid_response');
  }
  return ClinicalDeliveryDefinition(
    scope: scope,
    title: _deliveryText(data['title'], 250),
    revision: data['revision'] as String,
    submissionKey: data['submission_key'] as String,
    patientName: _deliveryText(patient['name'], 300),
    recipient: _deliveryText(recipient['display'], 400, empty: true),
    recipientMasked: _boolean(recipient, 'masked'),
    documents: List.unmodifiable(parsedDocuments),
    recipientFields: List.unmodifiable(parsedFields),
    warning: _deliveryText(data['warning'], 3000, empty: true),
    requiresPreview: requiresPreview,
    submitLabel: _deliveryText(data['submit_label'], 120),
    confirmation: ClinicalDeliveryConfirmation(
      title: _deliveryText(confirmation['title'], 200),
      message: _deliveryText(confirmation['message'], 3000),
      confirmLabel: _deliveryText(confirmation['confirm_label'], 120),
    ),
  );
}

ClinicalDeliveryReceipt _deliveryReceipt(
  Map<String, dynamic> data,
  ClinicalDeliveryDefinition form,
) {
  const keys = {
    'scope',
    'status',
    'sent',
    'accepted_count',
    'retry_allowed',
    'items',
  };
  if (!data.keys.every({...keys, 'prepared_text'}.contains) ||
      !data.keys.toSet().containsAll(keys) ||
      data['retry_allowed'] != false ||
      !clinicalDeliveryStatuses.contains(data['status'])) {
    throw const ClinicalFailure('invalid_response');
  }
  final scope = _deliveryScope(data['scope']),
      raw = data['items'],
      status = _string(data, 'status'),
      accepted = data['accepted_count'];
  if (!_sameDeliveryScope(scope, form.scope) ||
      raw is! List ||
      raw.length != form.documents.length ||
      accepted is! int ||
      accepted < 0 ||
      accepted > raw.length ||
      _boolean(data, 'sent') != (status == 'sent')) {
    throw const ClinicalFailure('invalid_response');
  }
  final items = <ClinicalDeliveryItemResult>[];
  for (var i = 0; i < raw.length; i++) {
    final item = _object(raw[i]);
    if (item.length != 2 ||
        !item.keys.every({'key', 'status'}.contains) ||
        item['key'] != form.documents[i].key ||
        !clinicalDeliveryItemStatuses.contains(item['status'])) {
      throw const ClinicalFailure('invalid_response');
    }
    items.add(
      ClinicalDeliveryItemResult(
        key: form.documents[i].key,
        status: item['status'] as String,
      ),
    );
  }
  if (accepted != items.where((item) => item.status == 'sent').length ||
      (status == 'sent' && accepted != items.length) ||
      (status == 'partial' && (accepted < 1 || accepted == items.length)) ||
      (status == 'unknown' && accepted != 0) ||
      (status == 'prepared' &&
          (scope.channel != 'whatsapp_manual' ||
              items.any((item) => item.status != 'prepared'))) ||
      (status != 'prepared' &&
          items.any((item) => item.status == 'prepared')) ||
      (status != 'prepared' && data.containsKey('prepared_text'))) {
    throw const ClinicalFailure('invalid_response');
  }
  return ClinicalDeliveryReceipt(
    scope: scope,
    status: status,
    items: List.unmodifiable(items),
    acceptedCount: accepted,
    preparedText: data['prepared_text'] == null
        ? null
        : _deliveryText(data['prepared_text'], 100000),
  );
}

extension ClinicalDeliveryApi on ClinicalApiClient {
  Future<ClinicalDeliveryRecordContext> expenseDeliveryContext(
    String recordId,
  ) async {
    _validateId(recordId);
    final active = _active();
    final json = await _request(
      'GET',
      'delivery/expense/records/$recordId/context/',
      headers: _headers(active),
      expectedCompany: active.company.slug,
    );
    final data = _object(json['data']);
    if (data.length != 3 ||
        !data.keys.every({'kind', 'patient_id', 'record_id'}.contains) ||
        data['kind'] != 'expense' ||
        _relationId(data['record_id']) != recordId) {
      throw const ClinicalFailure('invalid_response');
    }
    return ClinicalDeliveryRecordContext(
      kind: 'expense',
      patientId: _relationId(data['patient_id']),
      recordId: recordId,
    );
  }

  Future<ClinicalDeliveryDefinition> deliveryForm(
    ClinicalDeliveryScope delivery,
  ) async {
    _validateDeliveryScope(delivery);
    final active = _active();
    final json = await _request(
      'GET',
      'delivery/${delivery.kind}/${delivery.channel}/form/',
      headers: _headers(active),
      expectedCompany: active.company.slug,
      query: _deliveryQuery(delivery),
    );
    return _deliveryDefinition(
      _object(json['data']),
      delivery,
      requiresPreview: delivery.kind == 'expense',
    );
  }

  Future<ClinicalDeliveryDefinition> previewClinicalDelivery(
    ClinicalDeliveryScope delivery,
    Map<String, String> values,
  ) async {
    _validateDeliveryScope(delivery);
    final name = delivery.channel == 'correo' ? 'email' : 'telefono';
    if (delivery.kind != 'expense' ||
        values.length != 1 ||
        !values.containsKey(name) ||
        values[name]!.length > (delivery.channel == 'correo' ? 254 : 80)) {
      throw const ClinicalFailure('invalid_request');
    }
    final active = _active();
    final json = await _request(
      'POST',
      'delivery/${delivery.kind}/${delivery.channel}/preview/',
      headers: _headers(active),
      expectedCompany: active.company.slug,
      query: _deliveryQuery(delivery),
      body: {'fields': values},
    );
    return _deliveryDefinition(
      _object(json['data']),
      delivery,
      requiresPreview: false,
    );
  }

  Future<ClinicalDeliveryReceipt> sendClinicalDelivery(
    ClinicalDeliveryDefinition form, {
    Map<String, String> recipientValues = const {},
    String? preconsultationUrl,
  }) async {
    _validateDeliveryScope(form.scope);
    if (!RegExp(r'^[a-f0-9]{64}$').hasMatch(form.revision) ||
        !RegExp(r'^[a-f0-9]{32}$').hasMatch(form.submissionKey) ||
        form.requiresPreview ||
        recipientValues.length != form.recipientFields.length ||
        form.recipientFields.any(
          (field) =>
              !recipientValues.containsKey(field.name) ||
              recipientValues[field.name]!.length >
                  (field.type == 'email' ? 254 : 80),
        )) {
      throw const ClinicalFailure('invalid_request');
    }
    final fields = <String, Object?>{'confirm': true, ...recipientValues};
    if (form.scope.kind == 'preconsultation') {
      final uri = Uri.tryParse(preconsultationUrl ?? '');
      if (preconsultationUrl == null ||
          preconsultationUrl.length > 2048 ||
          preconsultationUrl.contains(RegExp(r'[\s%\\]')) ||
          uri == null ||
          uri.scheme != 'https' ||
          uri.origin != config.origin?.origin ||
          uri.userInfo.isNotEmpty ||
          uri.hasQuery ||
          uri.hasFragment ||
          !RegExp(r'^/formularios/clinica/[A-Za-z0-9_-]{43}/$')
              .hasMatch(uri.path)) {
        throw const ClinicalFailure('invalid_request');
      }
      fields['enlace_publico'] = preconsultationUrl;
    } else if (preconsultationUrl != null) {
      throw const ClinicalFailure('invalid_request');
    }
    final active = _active(), delivery = form.scope;
    final json = await _request(
      'POST',
      'delivery/${delivery.kind}/${delivery.channel}/',
      headers: _headers(active),
      expectedCompany: active.company.slug,
      query: _deliveryQuery(delivery),
      body: {
        'fields': fields,
        'revision': form.revision,
        'submission_key': form.submissionKey,
      },
      timeout: const Duration(seconds: 90),
    );
    return _deliveryReceipt(_object(json['data']), form);
  }

  Future<ClinicalDeliveryReceipt> clinicalDeliveryStatus(
    ClinicalDeliveryDefinition display,
  ) async {
    _validateDeliveryScope(display.scope);
    final active = _active(), delivery = display.scope;
    final json = await _request(
      'GET',
      'delivery/${delivery.kind}/${delivery.channel}/status/',
      headers: _headers(active),
      expectedCompany: active.company.slug,
      query: _deliveryQuery(delivery),
    );
    final data = _object(json['data']);
    if (data.containsKey('prepared_text')) {
      throw const ClinicalFailure('invalid_response');
    }
    return _deliveryReceipt(data, display);
  }

  Future<ClinicalDeliveryChoices> deliveryChoices(
    String kind, {
    required String field,
    String? patientId,
    String query = '',
    int page = 1,
  }) async {
    if (!{'recipe', 'manuals'}.contains(kind) ||
        !{'patient', 'document'}.contains(field)) {
      throw const ClinicalFailure('invalid_request');
    }
    if (patientId != null) _validateId(patientId);
    final active = _active();
    final json = await _request(
      'GET',
      'delivery/$kind/options/',
      headers: _headers(active),
      expectedCompany: active.company.slug,
      query: {
        ..._query(query, page, 25),
        'field': field,
        'patient_id': ?patientId,
      },
    );
    final data = _object(json['data']);
    if (data['kind'] != kind || data['field'] != field) {
      throw const ClinicalFailure('invalid_response');
    }
    final parsed = _documentPage(json, page, 25, (raw) {
      final item = _object(raw);
      if (item.length != 2 || !item.keys.every({'id', 'label'}.contains)) {
        throw const ClinicalFailure('invalid_response');
      }
      return ClinicalDeliveryChoice(
        id: _id(item),
        label: _deliveryText(item['label'], 1000),
      );
    });
    if (parsed.items.map((item) => item.id).toSet().length !=
        parsed.items.length) {
      throw const ClinicalFailure('invalid_response');
    }
    return ClinicalDeliveryChoices(
      items: List.unmodifiable(parsed.items),
      page: parsed.page,
      total: parsed.total,
      nextPage: parsed.nextPage,
    );
  }

  Future<List<ClinicalDeliveryChannel>> clinicalDeliveryChannelsFor(
    String kind, {
    required String patientId,
    String? recordId,
    List<String> manualIds = const [],
  }) async {
    final delivery = ClinicalDeliveryScope(
      kind: kind,
      patientId: patientId,
      channel: 'whatsapp',
      recordId: recordId,
      manualIds: manualIds,
    );
    _validateDeliveryScope(delivery);
    final active = _active();
    final json = await _request(
      'GET',
      'delivery/$kind/channels/',
      headers: _headers(active),
      expectedCompany: active.company.slug,
      query: _deliveryQuery(delivery),
    );
    final data = _object(json['data']), raw = data['channels'];
    if (data.length != 1 || raw is! List || raw.length > 3) {
      throw const ClinicalFailure('invalid_response');
    }
    final channels = raw
        .map((value) {
          final row = _object(value), channel = _string(row, 'value');
          if (row.length != 2 || !row.keys.every({'value', 'label'}.contains)) {
            throw const ClinicalFailure('invalid_response');
          }
          try {
            _validateDeliveryScope(
              ClinicalDeliveryScope(
                kind: kind,
                patientId: patientId,
                recordId: recordId,
                manualIds: manualIds,
                channel: channel,
              ),
            );
          } on ClinicalFailure {
            throw const ClinicalFailure('invalid_response');
          }
          return ClinicalDeliveryChannel(
            channel,
            _deliveryText(row['label'], 120),
          );
        })
        .toList(growable: false);
    if (channels.map((item) => item.value).toSet().length != channels.length) {
      throw const ClinicalFailure('invalid_response');
    }
    return List.unmodifiable(channels);
  }

  Future<ClinicalManualDeliveryHistory> manualDeliveryHistory({
    String? patientId,
    int page = 1,
  }) async {
    if (patientId != null) _validateId(patientId);
    final active = _active();
    final json = await _request(
      'GET',
      'delivery/manuals/history/',
      headers: _headers(active),
      expectedCompany: active.company.slug,
      query: {..._query('', page, 25), 'patient_id': ?patientId},
    );
    final parsed = _documentPage(json, page, 25, (raw) {
      final row = _object(raw),
          documents = row['documents'],
          date = _deliveryText(row['date'], 60),
          channel = _string(row, 'channel'),
          state = _string(row, 'state');
      if (row.length != 5 ||
          !row.keys.every(
            {'id', 'date', 'channel', 'state', 'documents'}.contains,
          ) ||
          !clinicalDeliveryChannels.contains(channel) ||
          !{'preparado', 'enviado', 'parcial', 'fallido'}.contains(state) ||
          DateTime.tryParse(date) == null ||
          documents is! List ||
          documents.length > 80) {
        throw const ClinicalFailure('invalid_response');
      }
      final docs = documents
          .map((rawDocument) {
            final doc = _object(rawDocument),
                key = _deliveryDocumentKey(doc['key']);
            if (doc.length != 2 ||
                !doc.keys.every({'key', 'label'}.contains) ||
                !RegExp(r'^manual:[1-9][0-9]{0,18}$').hasMatch(key)) {
              throw const ClinicalFailure('invalid_response');
            }
            return ClinicalDeliveryDocument(
              key: key,
              label: _deliveryText(doc['label'], 1000),
            );
          })
          .toList(growable: false);
      if (docs.map((item) => item.key).toSet().length != docs.length) {
        throw const ClinicalFailure('invalid_response');
      }
      return ClinicalManualDeliveryHistoryItem(
        id: _id(row),
        date: date,
        channel: channel,
        state: state,
        documents: List.unmodifiable(docs),
      );
    });
    return ClinicalManualDeliveryHistory(
      items: List.unmodifiable(parsed.items),
      page: parsed.page,
      total: parsed.total,
      nextPage: parsed.nextPage,
    );
  }
}
