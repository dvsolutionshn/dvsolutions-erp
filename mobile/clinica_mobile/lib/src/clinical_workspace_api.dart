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
