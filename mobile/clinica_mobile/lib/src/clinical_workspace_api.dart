part of 'clinical_api.dart';

void _validateWorkspaceFeature(String family, String feature) {
  if (clinicalWorkspaceFeatures[family]?.contains(feature) != true) {
    throw const ClinicalFailure('invalid_request');
  }
}

void _validateWorkspaceScope(ClinicalWorkspaceScope scope) {
  _validateWorkspaceFeature(scope.family, scope.feature);
  if (!{'create', 'edit', 'configure'}.contains(scope.action)) {
    throw const ClinicalFailure('invalid_request');
  }
  if (scope.recordId != null) _validateId(scope.recordId!);
  if (scope.patientId != null) _validateId(scope.patientId!);
  if (scope.family == 'operations' &&
      {'invoices', 'invoice_products'}.contains(scope.feature) &&
      (scope.action != 'create' ||
          scope.recordId != null ||
          scope.patientId != null)) {
    throw const ClinicalFailure('invalid_request');
  }
  if (scope.photo &&
      (scope.feature == 'patient_photos'
          ? scope.action != 'configure' ||
                scope.recordId != null ||
                scope.patientId == null
          : scope.action !=
                    (scope.feature == 'product_photos'
                        ? 'edit'
                        : 'configure') ||
                scope.recordId == null ||
                scope.patientId != null)) {
    throw const ClinicalFailure('invalid_request');
  }
  if ((scope.createsSeries || scope.createsPreconsultation) &&
      (scope.action != 'create' ||
          scope.recordId != null ||
          (scope.createsSeries
              ? scope.patientId != null
              : scope.patientId == null))) {
    throw const ClinicalFailure('invalid_request');
  }
  if ((scope.recipeTemplate || scope.manual) &&
      (scope.patientId != null ||
          !{'create', 'edit'}.contains(scope.action) ||
          (scope.action == 'create') != (scope.recordId == null))) {
    throw const ClinicalFailure('invalid_request');
  }
}

ClinicalRecipeForm _workspaceRecipe(Map<String, dynamic> data) {
  final raw = _object(data['recipe']);
  final recipe = _recipeForm(raw);
  if (raw['max_medications'] != 80 ||
      recipe.medications.length > 80 ||
      recipe.manualIds.isNotEmpty) {
    throw const ClinicalFailure('invalid_response');
  }
  return ClinicalRecipeForm(
    catalogueEnabled: recipe.catalogueEnabled,
    medications: recipe.medications,
    manualIds: const [],
    maxMedications: 80,
  );
}

List<ClinicalUploadDefinition> _workspaceManualUploads(
  Map<String, dynamic> data,
  ClinicalWorkspaceScope scope,
) {
  final uploads = _documentUploads(data['uploads']);
  if (data['multipart_max_bytes'] != 32 * 1024 * 1024 || uploads.length != 1) {
    throw const ClinicalFailure('invalid_response');
  }
  final upload = uploads.single;
  if (upload.field != 'archivo' ||
      upload.maximumBytes != 20 * 1024 * 1024 ||
      upload.required != (scope.action == 'create') ||
      upload.extensions.length != 1 ||
      upload.extensions.single != 'pdf' ||
      upload.contentTypes.length != 2 ||
      upload.contentTypes.toSet().length != 2 ||
      !upload.contentTypes.toSet().containsAll({
        'application/pdf',
        'application/x-pdf',
      })) {
    throw const ClinicalFailure('invalid_response');
  }
  return uploads;
}

ClinicalSavedResult? _workspaceCreatedResult(
  ClinicalFormDefinition form,
  Map<String, dynamic> data,
  Uri origin,
) {
  final scope = form.workspaceScope;
  final series =
      form.resource == ClinicalFormResource.workspace &&
      scope?.createsSeries == true;
  final preconsultation =
      form.resource == ClinicalFormResource.workspace &&
      scope?.createsPreconsultation == true;
  if (!series && !preconsultation) {
    if (data.keys.any(
      {
        'created_ids',
        'count',
        'generated',
        'token_available',
        'url',
        'expires_at',
      }.contains,
    )) {
      throw const ClinicalFailure('invalid_response');
    }
    return null;
  }
  _validateWorkspaceScope(scope!);
  final keys = series
      ? {'id', 'saved', 'outcome', 'created_ids', 'count'}
      : {'id', 'saved', 'generated', 'token_available', 'url', 'expires_at'};
  if (data.length != keys.length || !data.keys.every(keys.contains)) {
    throw const ClinicalFailure('invalid_response');
  }
  final id = _id(data);
  if (series) {
    final raw = data['created_ids'];
    if (data['outcome'] != 'series_created' ||
        raw is! List ||
        raw.length < 2 ||
        raw.length > 30 ||
        raw.any((value) => value is! int || value < 1) ||
        data['count'] is! int ||
        data['count'] != raw.length) {
      throw const ClinicalFailure('invalid_response');
    }
    final ids = raw.map(_relationId).toList(growable: false);
    if (ids.toSet().length != ids.length || ids.first != id) {
      throw const ClinicalFailure('invalid_response');
    }
    return ClinicalSavedResult(
      id,
      outcome: 'series_created',
      series: ClinicalSeriesCreated(List.unmodifiable(ids)),
    );
  }
  final available = _boolean(data, 'token_available');
  final expiry = DateTime.tryParse(_string(data, 'expires_at'));
  final url = data['url'];
  if (data['generated'] != true ||
      expiry == null ||
      !expiry.isUtc ||
      (available ? url is! String : url != null)) {
    throw const ClinicalFailure('invalid_response');
  }
  if (available) {
    final value = url as String, uri = Uri.tryParse(url);
    if (value.length > 3000 ||
        value.contains(RegExp(r'[\s%\\]')) ||
        uri == null ||
        uri.scheme != 'https' ||
        !uri.hasAuthority ||
        uri.host.isEmpty ||
        uri.origin != origin.origin ||
        uri.userInfo.isNotEmpty ||
        uri.hasQuery ||
        uri.hasFragment ||
        !RegExp(r'^/formularios/clinica/[A-Za-z0-9_-]{43}/$')
            .hasMatch(uri.path)) {
      throw const ClinicalFailure('invalid_response');
    }
  }
  return ClinicalSavedResult(
    id,
    preconsultation: ClinicalPreconsultationLink(
      id: id,
      tokenAvailable: available,
      url: available ? url as String : null,
      expiresAt: expiry,
    ),
  );
}

Map<String, String> _workspaceQuery(ClinicalWorkspaceScope scope) => {
  'action': scope.action,
  'record_id': ?scope.recordId,
  'patient_id': ?scope.patientId,
};
List<ClinicalWorkspaceModule> _workspaceModules(dynamic raw) {
  if (raw is! List || raw.length > 80) {
    throw const ClinicalFailure('invalid_response');
  }
  final output = <ClinicalWorkspaceModule>[];
  final seen = <String>{};
  for (final value in raw) {
    final row = _object(value),
        family = _string(row, 'family'),
        feature = _string(row, 'feature'),
        kind = _string(row, 'kind');
    if (!{'collection', 'singleton', 'patient'}.contains(kind) ||
        !seen.add('$family/$feature')) {
      throw const ClinicalFailure('invalid_response');
    }
    // A newer server module does not become an arbitrary client route.
    if (clinicalWorkspaceFeatures[family]?.contains(feature) != true) continue;
    output.add(
      ClinicalWorkspaceModule(
        family: family,
        feature: feature,
        title: _string(row, 'title'),
        kind: kind,
        canRead: _boolean(row, 'can_read'),
        canCreate: _boolean(row, 'can_create'),
        canConfigure: _boolean(row, 'can_configure'),
        createLabel: _optionalString(row, 'create_label') ?? 'Crear',
        configureLabel: _optionalString(row, 'configure_label') ?? 'Configurar',
        sourceName: row['source_company'] == null
            ? null
            : _company(row['source_company']).name,
      ),
    );
  }
  return List.unmodifiable(output);
}

extension ClinicalWorkspaceApi on ClinicalApiClient {
  Future<List<ClinicalWorkspaceModule>> workspaceCatalog() async {
    final active = _active();
    final json = await _request(
      'GET',
      'workspace/',
      headers: _headers(active),
      expectedCompany: active.company.slug,
    );
    return _workspaceModules(_object(json['data'])['modules']);
  }

  Future<ClinicalWorkspacePage> workspaceList(
    ClinicalWorkspaceModule module, {
    String? patientId,
    String query = '',
    int page = 1,
    int pageSize = 25,
  }) async {
    _validateWorkspaceFeature(module.family, module.feature);
    if (patientId != null) _validateId(patientId);
    final active = _active();
    final json = await _request(
      'GET',
      'workspace/${module.family}/${module.feature}/',
      headers: _headers(active),
      expectedCompany: active.company.slug,
      query: {..._query(query, page, pageSize), 'patient_id': ?patientId},
    );
    final data = _object(json['data']);
    final parsed = _documentPage(json, page, pageSize, (value) {
      final row = _object(value);
      return ClinicalWorkspaceItem(
        id: _id(row),
        title: _string(row, 'title'),
        subtitle: _clinicalText(row['subtitle']),
        canEdit: _boolean(row, 'can_edit'),
        canOpenDetail: _boolean(row, 'can_open_detail'),
      );
    });
    if (parsed.items.map((item) => item.id).toSet().length !=
        parsed.items.length) {
      throw const ClinicalFailure('invalid_response');
    }
    return ClinicalWorkspacePage(
      title: _string(data, 'title'),
      items: parsed.items,
      canCreate: _boolean(data, 'can_create'),
      page: parsed.page,
      total: parsed.total,
      nextPage: parsed.nextPage,
      features: _workspaceModules(data['features'] ?? []),
    );
  }

  Future<ClinicalWorkspaceDetail> workspaceDetail(
    ClinicalWorkspaceModule module,
    String id, {
    String? patientId,
  }) async {
    _validateWorkspaceFeature(module.family, module.feature);
    _validateId(id);
    if (patientId != null) _validateId(patientId);
    final active = _active();
    final json = await _request(
      'GET',
      'workspace/${module.family}/${module.feature}/$id/',
      headers: _headers(active),
      expectedCompany: active.company.slug,
      query: {'patient_id': ?patientId},
    );
    final data = _object(json['data']);
    if (_id(data) != id) throw const ClinicalFailure('invalid_response');
    final raw = data['actions'] ?? [], actions = <ClinicalWorkspaceAction>[];
    if (raw is! List || raw.length > 2) {
      throw const ClinicalFailure('invalid_response');
    }
    for (final value in raw) {
      final item = _object(value), action = _string(item, 'action');
      if (!{'edit', 'configure'}.contains(action) ||
          actions.any((item) => item.action == action)) {
        throw const ClinicalFailure('invalid_response');
      }
      actions.add(ClinicalWorkspaceAction(action, _string(item, 'label')));
    }
    if (actions.isEmpty && _boolean(data, 'can_edit')) {
      actions.add(const ClinicalWorkspaceAction('edit', 'Editar'));
    }
    return ClinicalWorkspaceDetail(
      id: id,
      title: _string(data, 'title'),
      sections: _clinicalReadSections(data['sections']),
      actions: List.unmodifiable(actions),
      canDocument: _capability(data, 'can_document'),
      canShare: _capability(data, 'can_share'),
    );
  }

  Future<ClinicalDownloadedFile> workspaceDocument(
    ClinicalWorkspaceModule module,
    String id, {
    String? patientId,
  }) {
    _validateWorkspaceFeature(module.family, module.feature);
    _validateId(id);
    if (patientId != null) _validateId(patientId);
    return _protectedFile(
      'workspace/${module.family}/${module.feature}/$id/document/',
      query: {'patient_id': ?patientId},
      name: 'documento-$id.pdf',
      allowedTypes: const {'application/pdf'},
    );
  }
}
