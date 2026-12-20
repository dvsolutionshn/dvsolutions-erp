part of 'clinical_api.dart';

extension ClinicalDocumentsApi on ClinicalApiClient {
  Future<ClinicalDocumentCreationCatalog> documentCreationCatalog(
    String patientId,
  ) async {
    _validateId(patientId);
    final scope = _active();
    final json = await _request(
      'GET',
      'patients/$patientId/documents/catalog/',
      headers: _headers(scope),
      expectedCompany: scope.company.slug,
    );
    final data = _object(json['data']), patient = _object(data['patient']);
    if (_id(patient) != patientId) {
      throw const ClinicalFailure('invalid_response');
    }
    return ClinicalDocumentCreationCatalog(
      patientId: patientId,
      patientName: _string(patient, 'name'),
      canCreate: _boolean(data, 'can_create'),
      kinds: _documentKinds(data['kinds']),
      categories: _documentCategories(data['categories']),
    );
  }

  Future<ClinicalDocumentListing> manuals({
    int page = 1,
    int pageSize = 25,
  }) async {
    final scope = _active();
    final json = await _request(
      'GET',
      'manuals/',
      headers: _headers(scope),
      expectedCompany: scope.company.slug,
      query: _query('', page, pageSize),
    );
    final parsed = _documentPage(json, page, pageSize, _manualSummary);
    return ClinicalDocumentListing(
      patientId: '',
      patientName: 'Manuales PDF',
      items: parsed.items,
      page: parsed.page,
      total: parsed.total,
      nextPage: parsed.nextPage,
      canCreate: false,
    );
  }

  Future<ClinicalDocumentDetail> manual(String id) async {
    _validateId(id);
    final scope = _active();
    final json = await _request(
      'GET',
      'manuals/$id/',
      headers: _headers(scope),
      expectedCompany: scope.company.slug,
    );
    final data = _object(json['data']);
    final summary = _manualSummary(data);
    if (summary.id != id) throw const ClinicalFailure('invalid_response');
    return ClinicalDocumentDetail(
      summary: summary,
      sections: [
        ClinicalReadSection('Manual PDF', [
          ClinicalReadValue('Descripción', _clinicalText(data['description'])),
        ]),
      ],
    );
  }

  Future<ClinicalDownloadedFile> manualFile(String id) async {
    _validateId(id);
    return _protectedFile(
      'manuals/$id/file/',
      name: 'manual-$id.pdf',
      allowedTypes: const {'application/pdf'},
    );
  }

  Future<ClinicalDocumentListing> recipes(
    String patientId, {
    int page = 1,
    int pageSize = 25,
  }) async {
    _validateId(patientId);
    final scope = _active();
    final json = await _request(
      'GET',
      'patients/$patientId/recipes/',
      headers: _headers(scope),
      expectedCompany: scope.company.slug,
      query: _query('', page, pageSize),
    );
    final data = _object(json['data']);
    final patient = _object(data['patient']);
    if (_id(patient) != patientId) {
      throw const ClinicalFailure('invalid_response');
    }
    final parsed = _documentPage(
      json,
      page,
      pageSize,
      (raw) => _recipeSummary(_object(raw), patientId),
    );
    return ClinicalDocumentListing(
      patientId: patientId,
      patientName: _string(patient, 'name'),
      items: parsed.items,
      page: parsed.page,
      total: parsed.total,
      nextPage: parsed.nextPage,
      canCreate: _capability(data, 'can_create'),
    );
  }

  Future<ClinicalDocumentDetail> recipe(String patientId, String id) async {
    _validateId(patientId);
    _validateId(id);
    final scope = _active();
    final json = await _request(
      'GET',
      'patients/$patientId/recipes/$id/',
      headers: _headers(scope),
      expectedCompany: scope.company.slug,
    );
    final data = _object(json['data']);
    final summary = _recipeSummary(data, patientId);
    if (summary.id != id) throw const ClinicalFailure('invalid_response');
    final medications = _recipeLines(data['medications']);
    final manuals = data['manuals'] ?? const [];
    if (manuals is! List || manuals.length > 100) {
      throw const ClinicalFailure('invalid_response');
    }
    return ClinicalDocumentDetail(
      summary: summary,
      sections: [
        ClinicalReadSection('Datos de la receta', [
          ClinicalReadValue('Fecha', _string(data, 'date')),
          ClinicalReadValue('Diagnóstico', _clinicalText(data['diagnosis'])),
          ClinicalReadValue(
            'Indicaciones',
            _clinicalText(data['instructions']),
          ),
          ClinicalReadValue(
            'Observaciones',
            _clinicalText(data['observations']),
          ),
          if (data['professional'] != null)
            ClinicalReadValue(
              'Profesional',
              _clinicalText(data['professional']),
            ),
        ]),
        for (var i = 0; i < medications.length; i++)
          ClinicalReadSection('Medicamento ${i + 1}', [
            ClinicalReadValue(
              'Medicamento',
              medications[i].name.isEmpty
                  ? medications[i].manual
                  : medications[i].name,
            ),
            ClinicalReadValue('Cantidad', medications[i].quantity),
            ClinicalReadValue('Indicaciones', medications[i].instructions),
            ClinicalReadValue('Observaciones', medications[i].notes),
          ]),
        if (manuals.isNotEmpty)
          ClinicalReadSection('Manuales', [
            for (final manual in manuals)
              ClinicalReadValue('Manual', _string(_object(manual), 'label')),
          ]),
      ],
    );
  }

  Future<ClinicalRecipeTemplate> recipeTemplate(
    String patientId,
    String id,
  ) async {
    _validateId(patientId);
    _validateId(id);
    final scope = _active();
    final json = await _request(
      'GET',
      'patients/$patientId/recipes/templates/$id/',
      headers: _headers(scope),
      expectedCompany: scope.company.slug,
    );
    final data = _object(json['data']);
    if (_id(data) != id) throw const ClinicalFailure('invalid_response');
    return ClinicalRecipeTemplate(
      id: id,
      title: _string(data, 'label'),
      medications: _recipeLines(data['medications']),
      manualIds: const [],
      diagnosis: _clinicalText(data['diagnostico']),
      instructions: _clinicalText(data['indicaciones_generales']),
      notes: _clinicalText(data['observaciones']),
    );
  }

  Future<ClinicalPage<ClinicalRelationOption>> recipeOptions(
    String patientId,
    String field, {
    String query = '',
    int page = 1,
    int pageSize = 25,
  }) async {
    _validateId(patientId);
    if (!{'producto', 'plantilla', 'manual'}.contains(field)) {
      throw const ClinicalFailure('invalid_request');
    }
    final scope = _active();
    final json = await _request(
      'GET',
      'patients/$patientId/recipes/options/',
      headers: _headers(scope),
      expectedCompany: scope.company.slug,
      query: {..._query(query, page, pageSize), 'field': field},
    );
    return _documentPage(json, page, pageSize, (raw) {
      final value = _object(raw);
      return ClinicalRelationOption(_id(value), _string(value, 'label'));
    });
  }

  Future<ClinicalDocumentListing> documents(
    String patientId, {
    String kind = '',
    String category = '',
    int page = 1,
    int pageSize = 25,
  }) async {
    _validateId(patientId);
    _validateDocumentScope(kind, category, allowEmpty: true);
    final scope = _active();
    final json = await _request(
      'GET',
      'patients/$patientId/documents/',
      headers: _headers(scope),
      expectedCompany: scope.company.slug,
      query: {
        ..._query('', page, pageSize),
        if (kind.isNotEmpty) 'kind': kind,
        if (category.isNotEmpty) 'category': category,
      },
    );
    final data = _object(json['data']), patient = _object(data['patient']);
    if (_id(patient) != patientId) {
      throw const ClinicalFailure('invalid_response');
    }
    final parsed = _documentPage(
      json,
      page,
      pageSize,
      (raw) => _documentSummary(_object(raw), patientId),
    );
    return ClinicalDocumentListing(
      patientId: patientId,
      patientName: _string(patient, 'name'),
      items: parsed.items,
      page: parsed.page,
      total: parsed.total,
      nextPage: parsed.nextPage,
      canCreate: _capability(data, 'can_create'),
      kinds: _documentKinds(data['kinds']),
      categories: _documentCategories(data['categories']),
    );
  }

  Future<ClinicalDocumentDetail> document(
    String patientId,
    String kind,
    String id,
  ) async {
    _validateId(patientId);
    _validateId(id);
    _validateDocumentScope(kind, '');
    final scope = _active();
    final json = await _request(
      'GET',
      'patients/$patientId/documents/$kind/$id/',
      headers: _headers(scope),
      expectedCompany: scope.company.slug,
    );
    final data = _object(json['data']);
    final summary = _documentSummary(data, patientId);
    if (summary.id != id || summary.kind != kind) {
      throw const ClinicalFailure('invalid_response');
    }
    return ClinicalDocumentDetail(
      summary: summary,
      sections: [
        ClinicalReadSection('Documento clínico', [
          ClinicalReadValue('Descripción', _clinicalText(data['description'])),
          ClinicalReadValue('Estado', _clinicalText(data['status_label'])),
          ..._clinicalReadValues(data['metadata'] ?? const []),
        ]),
      ],
    );
  }

  Future<ClinicalDownloadedFile> recipePdf(String patientId, String id) async {
    _validateId(patientId);
    _validateId(id);
    return _protectedFile(
      'patients/$patientId/recipes/$id/pdf/',
      name: 'receta-$id.pdf',
      allowedTypes: const {'application/pdf'},
    );
  }

  Future<ClinicalDownloadedFile> documentFile(
    String patientId,
    String kind,
    String id,
    ClinicalFileDescriptor descriptor,
  ) async {
    _validateId(patientId);
    _validateId(id);
    _validateDocumentScope(kind, '');
    if (!{'archivo', 'imagen', 'video'}.contains(descriptor.part)) {
      throw const ClinicalFailure('invalid_request');
    }
    if (descriptor.tooLarge || (descriptor.size ?? 0) > 32 * 1024 * 1024) {
      throw const ClinicalFailure('file_too_large');
    }
    return _protectedFile(
      'patients/$patientId/documents/$kind/$id/file/',
      query: {'part': descriptor.part},
      name: descriptor.name,
      allowedTypes: {descriptor.mime},
    );
  }

  Future<ClinicalDownloadedFile> _protectedFile(
    String path, {
    required String name,
    required Set<String> allowedTypes,
    Map<String, String> query = const {},
  }) async {
    final scope = _active();
    final response = await transport.send(
      ClinicalRequest(
        'GET',
        config.endpoint(path, query),
        {'Accept': allowedTypes.join(', '), ..._headers(scope)},
        null,
        maximumResponseBytes: 32 * 1024 * 1024,
        timeout: const Duration(seconds: 30),
      ),
    );
    try {
      if (response.status < 200 || response.status >= 300) {
        _decodeJson(response, expectedCompany: scope.company.slug);
        throw const ClinicalFailure('invalid_response');
      }
      // This client never requests Range. A partial body is not a full file.
      if (response.status != 200) {
        throw const ClinicalFailure('invalid_response');
      }
      final type = (response.headers['content-type'] ?? '')
          .split(';')
          .first
          .trim()
          .toLowerCase();
      if (_session != scope ||
          response.headers['x-clinica-company'] != scope.company.slug ||
          !allowedTypes.contains(type) ||
          response.bytes.isEmpty ||
          response.bytes.length > 32 * 1024 * 1024) {
        throw const ClinicalFailure('invalid_response');
      }
      if (type == 'application/pdf' &&
          !ascii
              .decode(response.bytes.take(5).toList(), allowInvalid: true)
              .startsWith('%PDF-')) {
        throw const ClinicalFailure('invalid_response');
      }
      return ClinicalDownloadedFile(
        name: name,
        mime: type,
        bytes: Uint8List.fromList(response.bytes),
      );
    } finally {
      try {
        response.bytes.fillRange(0, response.bytes.length, 0);
      } on UnsupportedError {
        /* Injected immutable test transports own their data. */
      }
    }
  }
}

String _clinicalText(Object? value) {
  if (value == null) return '';
  if (value is! String || value.length > HttpClinicalTransport.maximumBytes) {
    throw const ClinicalFailure('invalid_response');
  }
  return value;
}

List<ClinicalDocumentKind> _documentKinds(Object? value) {
  if (value is! List || value.length > 4) {
    throw const ClinicalFailure('invalid_response');
  }
  final keys = <String>{};
  return List.unmodifiable(
    value.map((raw) {
      final item = _object(raw), key = _string(item, 'key');
      _validateDocumentScope(key, '');
      if (!keys.add(key)) throw const ClinicalFailure('invalid_response');
      return ClinicalDocumentKind(
        key,
        _string(item, 'label'),
        _capability(item, 'can_create'),
      );
    }),
  );
}

List<ClinicalFormChoice> _documentCategories(Object? value) {
  if (value is! List || value.length > 6) {
    throw const ClinicalFailure('invalid_response');
  }
  final keys = <String>{};
  return List.unmodifiable(
    value.map((raw) {
      final item = _object(raw), key = _string(item, 'key');
      if (!clinicalDocumentCategories.contains(key) || !keys.add(key)) {
        throw const ClinicalFailure('invalid_response');
      }
      return ClinicalFormChoice(key, _string(item, 'label'));
    }),
  );
}

ClinicalPage<T> _documentPage<T>(
  Map<String, dynamic> json,
  int page,
  int pageSize,
  T Function(Map<String, dynamic>) decode,
) {
  final value = _page(json, decode);
  if (value.page != page || value.pageSize != pageSize) {
    throw const ClinicalFailure('invalid_response');
  }
  return value;
}

ClinicalRecipeForm _recipeForm(Object? value) {
  final data = _object(value), manuals = data['manual_ids'];
  if (manuals is! List || manuals.length > 100) {
    throw const ClinicalFailure('invalid_response');
  }
  return ClinicalRecipeForm(
    catalogueEnabled: _boolean(data, 'catalogue_enabled'),
    medications: _recipeLines(data['medications']),
    manualIds: List.unmodifiable(manuals.map(_relationId)),
  );
}

List<ClinicalUploadDefinition> _documentUploads(
  Object? value, {
  Set<String> allowedNames = const {'archivo', 'imagen', 'video'},
}) {
  if (value is! List || value.isEmpty || value.length > 3) {
    throw const ClinicalFailure('invalid_response');
  }
  final names = <String>{};
  return List.unmodifiable(
    value.map((raw) {
      final data = _object(raw),
          name = _string(data, 'name'),
          extensions = data['allowed_extensions'],
          types = data['content_types'],
          maximum = data['max_bytes'];
      if (!allowedNames.contains(name) ||
          !names.add(name) ||
          maximum is! int ||
          maximum < 1 ||
          maximum > 30 * 1024 * 1024 ||
          extensions is! List ||
          extensions.isEmpty ||
          extensions.length > 20 ||
          types is! List ||
          types.length > 20 ||
          extensions.any(
            (item) =>
                item is! String ||
                !RegExp(r'^\.?[a-z0-9]{1,10}$').hasMatch(item),
          ) ||
          types.any(
            (item) =>
                item is! String ||
                !RegExp(r'^[a-z0-9.+-]+/[a-z0-9.+-]+$').hasMatch(item),
          )) {
        throw const ClinicalFailure('invalid_response');
      }
      return ClinicalUploadDefinition(
        field: name,
        label: _string(data, 'label'),
        required: _boolean(data, 'required'),
        maximumBytes: maximum,
        extensions: List.unmodifiable(
          extensions.cast<String>().map(
            (item) => item.startsWith('.') ? item.substring(1) : item,
          ),
        ),
        contentTypes: List.unmodifiable(types.cast<String>()),
      );
    }),
  );
}

(String, Uint8List) _documentMultipart(
  ClinicalFormDefinition form,
  Map<String, Object?> fields,
  Map<String, ClinicalPickedFile> files,
) {
  final offered = {for (final upload in form.uploads) upload.field: upload};
  if (files.keys.any((name) => !offered.containsKey(name))) {
    throw const ClinicalFailure('invalid_request');
  }
  final boundary = 'clinica-native-${form.submissionKey}';
  final bytes = BytesBuilder(copy: false);
  for (final entry in {
    'fields': jsonEncode(fields),
    'revision': form.revision,
    'submission_key': form.submissionKey,
  }.entries) {
    bytes.add(
      utf8.encode(
        '--$boundary\r\nContent-Disposition: form-data; name="${entry.key}"\r\n\r\n${entry.value}\r\n',
      ),
    );
  }
  var total = 0;
  for (final entry in files.entries) {
    final upload = offered[entry.key]!, file = entry.value;
    final extension = file.name.split('.').last.toLowerCase();
    total += file.bytes.length;
    if (file.name.isEmpty ||
        file.name.length > 255 ||
        file.name.contains(RegExp(r'[/\\\x00-\x1f\x7f"]')) ||
        !upload.extensions.contains(extension) ||
        !upload.contentTypes.contains(file.mime) ||
        file.bytes.isEmpty ||
        file.bytes.length > upload.maximumBytes ||
        total > 30 * 1024 * 1024) {
      throw const ClinicalFailure('upload_too_large', status: 413);
    }
    bytes.add(
      utf8.encode(
        '--$boundary\r\nContent-Disposition: form-data; name="${entry.key}"; filename="${file.name}"\r\nContent-Type: ${file.mime}\r\n\r\n',
      ),
    );
    bytes.add(file.bytes);
    bytes.add(const [13, 10]);
  }
  bytes.add(utf8.encode('--$boundary--\r\n'));
  final result = bytes.takeBytes();
  if (result.length > 32 * 1024 * 1024) {
    result.fillRange(0, result.length, 0);
    throw const ClinicalFailure('upload_too_large', status: 413);
  }
  return (boundary, result);
}

List<ClinicalMedicationLine> _recipeLines(Object? value) {
  if (value is! List || value.length > 100) {
    throw const ClinicalFailure('invalid_response');
  }
  return List.unmodifiable(
    value.map((raw) {
      final item = _object(raw);
      return ClinicalMedicationLine(
        productId: item['producto_id'] == null
            ? null
            : _relationId(item['producto_id']),
        name: _clinicalText(item['nombre']),
        manual: _clinicalText(item['medicamento_manual']),
        quantity: _clinicalText(item['cantidad']),
        instructions: _clinicalText(item['indicaciones']),
        notes: _clinicalText(item['observaciones']),
      );
    }),
  );
}

ClinicalDocumentSummary _recipeSummary(
  Map<String, dynamic> data,
  String patientId,
) {
  if (_relationId(data['patient_id']) != patientId) {
    throw const ClinicalFailure('invalid_response');
  }
  final date = _string(data, 'date');
  _day(date);
  return ClinicalDocumentSummary(
    id: _id(data),
    patientId: patientId,
    title: _clinicalText(data['diagnosis']).isEmpty
        ? 'Receta médica'
        : _clinicalText(data['diagnosis']),
    date: date,
    kind: 'recipe',
    canViewFile: _capability(data, 'can_pdf'),
    canShareFile: _capability(data, 'can_share'),
  );
}

void _validateDocumentScope(
  String kind,
  String category, {
  bool allowEmpty = false,
}) {
  if ((!clinicalDocumentKinds.contains(kind) &&
          !(allowEmpty && kind.isEmpty)) ||
      (category.isNotEmpty && !clinicalDocumentCategories.contains(category))) {
    throw const ClinicalFailure('invalid_request');
  }
}

ClinicalDocumentSummary _documentSummary(
  Map<String, dynamic> data,
  String patientId,
) {
  if (_relationId(data['patient_id']) != patientId) {
    throw const ClinicalFailure('invalid_response');
  }
  final kind = _string(data, 'kind'),
      category = _clinicalText(data['category']);
  _validateDocumentScope(kind, category);
  final files = data['files'] ?? const [];
  if (files is! List || files.length > 8) {
    throw const ClinicalFailure('invalid_response');
  }
  return ClinicalDocumentSummary(
    id: _id(data),
    patientId: patientId,
    title: _string(data, 'title'),
    date: _clinicalText(data['occurred_at']),
    kind: kind,
    category: category,
    files: List.unmodifiable(
      files.map((raw) {
        final file = _object(raw), size = file['size'];
        if (size != null && (size is! int || size < 0)) {
          throw const ClinicalFailure('invalid_response');
        }
        final part = _string(file, 'part');
        if (!{'archivo', 'imagen', 'video'}.contains(part)) {
          throw const ClinicalFailure('invalid_response');
        }
        return ClinicalFileDescriptor(
          name:
              'documento-${_id(data)}-$part${_clinicalText(file['extension'])}',
          mime: _string(file, 'mime_type'),
          size: size as int?,
          part: part,
          canView: _capability(file, 'can_view'),
          canShare: _capability(file, 'can_share'),
          available: _capability(file, 'available'),
          tooLarge: _capability(file, 'too_large'),
        );
      }),
    ),
  );
}

ClinicalDocumentSummary _manualSummary(Map<String, dynamic> data) {
  final adapted = <String, dynamic>{
    ...data,
    'patient_id': 1,
    'kind': 'documento',
    'category': 'documento',
    'occurred_at': data['created_at'],
  };
  final parsed = _documentSummary(adapted, '1');
  return ClinicalDocumentSummary(
    id: parsed.id,
    patientId: '',
    kind: 'manual',
    title: parsed.title,
    date: parsed.date,
    files: parsed.files,
  );
}
