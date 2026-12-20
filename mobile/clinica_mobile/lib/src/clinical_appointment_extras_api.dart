part of 'clinical_api.dart';

const _appointmentKinds = {
  'terapias',
  'camara_hiperbarica',
  'tratamientos',
  'spa',
};

ClinicalAppointmentDetailItem _appointmentDetailItem(dynamic value) {
  final row = _object(value);
  const keys = {
    'tipo',
    'clave',
    'opcion_id',
    'opcion_nombre',
    'fase',
    'sesion',
    'hora',
    'periodo',
  };
  if (row.keys.any((key) => !keys.contains(key)) ||
      row.length > 8 ||
      !{
        'terapias',
        'camara',
        'camara_hiperbarica',
        'tratamientos',
        'spa',
      }.contains(row['tipo']) ||
      _string(row, 'clave').length > 120) {
    throw const ClinicalFailure('invalid_response');
  }
  for (final entry in row.entries) {
    if (entry.value is! String && entry.value is! int && entry.value != null ||
        '${entry.value ?? ''}'.length > 1000 ||
        entry.value is String &&
            (entry.value as String).contains(
              RegExp(r'[\x00-\x08\x0b\x0c\x0e-\x1f]'),
            )) {
      throw const ClinicalFailure('invalid_response');
    }
  }
  return ClinicalAppointmentDetailItem(Map<String, Object?>.from(row));
}

ClinicalAppointmentForm? _nativeAppointmentForm(
  Map<String, dynamic> data,
  ClinicalFormResource resource,
  String? id, {
  ClinicalWorkspaceScope? workspaceScope,
}) {
  final raw = data['appointment'];
  if (raw == null) return null;
  if (resource != ClinicalFormResource.appointment &&
      !(resource == ClinicalFormResource.workspace &&
          workspaceScope?.createsSeries == true)) {
    throw const ClinicalFailure('invalid_response');
  }
  final row = _object(raw),
      max = row['max_details'],
      services = row['services'],
      initial = row['initial_details'];
  if (max is! int ||
      max < 1 ||
      max > 32 ||
      services is! List ||
      services.length > 1000 ||
      initial is! List ||
      initial.length > max) {
    throw const ClinicalFailure('invalid_response');
  }
  final mapped = <String, String>{};
  for (final rawService in services) {
    final service = _object(rawService),
        sid = _id(service),
        kind = _string(service, 'kind');
    if (!{..._appointmentKinds, 'none'}.contains(kind) ||
        mapped.containsKey(sid)) {
      throw const ClinicalFailure('invalid_response');
    }
    mapped[sid] = kind;
  }
  List<ClinicalFormChoice> choices(dynamic raw, int maximum) {
    if (raw is! List || raw.length > maximum) {
      throw const ClinicalFailure('invalid_response');
    }
    final result = raw
        .map((v) {
          final item = _object(v);
          return ClinicalFormChoice(
            _string(item, 'value'),
            _string(item, 'label'),
          );
        })
        .toList(growable: false);
    if (result.map((c) => c.value).toSet().length != result.length) {
      throw const ClinicalFailure('invalid_response');
    }
    return List.unmodifiable(result);
  }

  final items = initial.map(_appointmentDetailItem).toList(growable: false);
  if (items.map((v) => v.key).toSet().length != items.length) {
    throw const ClinicalFailure('invalid_response');
  }
  return ClinicalAppointmentForm(
    detailsEnabled: _boolean(row, 'details_enabled'),
    maxDetails: max,
    initialDetails: List.unmodifiable(items),
    services: Map.unmodifiable(mapped),
    hours: choices(row['hours'], 288),
    periods: choices(row['periods'], 12),
    canCreatePatient: _boolean(row, 'can_create_patient'),
    canCreateTreatment: _boolean(row, 'can_create_treatment'),
  );
}

ClinicalAppointmentChoice _appointmentChoice(dynamic raw) {
  final row = _object(raw),
      key = _string(row, 'key'),
      kind = _string(row, 'kind'),
      item = _appointmentDetailItem(row['values']);
  if (!_appointmentKinds.contains(kind) ||
      key != item.key ||
      key.length > 120 ||
      _string(row, 'label').length > 500) {
    throw const ClinicalFailure('invalid_response');
  }
  return ClinicalAppointmentChoice(
    key: key,
    kind: kind,
    label: _string(row, 'label'),
    values: item,
    completed: _boolean(row, 'completed'),
  );
}

ClinicalLinkedControlCreateScope _linkedCreateScope(Map<String, dynamic> row) {
  const keys = {
    'patient_id',
    'kind',
    'program_id',
    'session_id',
    'appointment_id',
    'source_company_slug',
  };
  if (row.length != keys.length ||
      row.keys.any((key) => !keys.contains(key)) ||
      row['program_id'] != null ||
      row['session_id'] != null ||
      !clinicalControlKinds.contains(row['kind']) ||
      row['source_company_slug'] != 'hospital_mia') {
    throw const ClinicalFailure('invalid_response');
  }
  final scope = ClinicalLinkedControlCreateScope(
    patientId: _relationId(row['patient_id']),
    kind: _string(row, 'kind'),
    appointmentId: _relationId(row['appointment_id']),
    sourceCompanySlug: 'hospital_mia',
  );
  try {
    _validateLinkedCreateScope(scope);
  } on ClinicalFailure {
    throw const ClinicalFailure('invalid_response');
  }
  return scope;
}

List<ClinicalAppointmentControlAction> _appointmentControlActions(
  Map<String, dynamic> data,
) {
  final raw = data['control_actions'] ?? [];
  if (raw is! List || raw.length > 2) {
    throw const ClinicalFailure('invalid_response');
  }
  final result = raw
      .map((v) {
        final row = _object(v),
            scope = _linkedCreateScope(_object(row['scope'])),
            source = _company(row['source_company']),
            kind = _string(row, 'kind'),
            create = _boolean(row, 'can_create'),
            read = _boolean(row, 'can_read'),
            locked = _boolean(row, 'locked');
        if (scope.appointmentId != _id(data) ||
            _relationId(row['appointment_id']) != scope.appointmentId ||
            scope.kind != kind ||
            source.slug != scope.sourceCompanySlug ||
            (locked && create) ||
            (!read && !create)) {
          throw const ClinicalFailure('invalid_response');
        }
        return ClinicalAppointmentControlAction(
          scope: scope,
          label: _string(row, 'label'),
          sourceName: source.name,
          sourceInitial: source.initial,
          canCreate: create,
          canRead: read,
          locked: locked,
        );
      })
      .toList(growable: false);
  if (result.map((v) => v.scope.kind).toSet().length != result.length) {
    throw const ClinicalFailure('invalid_response');
  }
  return List.unmodifiable(result);
}

extension ClinicalAppointmentExtrasApi on ClinicalApiClient {
  Future<ClinicalPage<ClinicalAppointmentControlListItem>> appointmentControls(
    String kind, {
    required String date,
    String query = '',
    int page = 1,
  }) async {
    if (!clinicalControlKinds.contains(kind)) {
      throw const ClinicalFailure('invalid_request');
    }
    _day(date);
    final active = _active(),
        json = await _request(
          'GET',
          'agenda/controls/$kind/',
          headers: _headers(active),
          expectedCompany: active.company.slug,
          query: {..._query(query, page, 25), 'date': date},
        );
    final data = _object(json['data']),
        source = _company(data['source_company']);
    if (data['kind'] != kind ||
        data['date'] != date ||
        source.slug != 'hospital_mia') {
      throw const ClinicalFailure('invalid_response');
    }
    final result = _page(json, (row) {
      final id = _relationId(row['appointment_id']),
          patient = _relationId(row['patient_id']),
          time = _string(row, 'time');
      final action = _appointmentControlActions({
        'id': int.parse(id),
        'control_actions': [row['control_action']],
      }).single;
      _wallTime(time);
      if (action.scope.kind != kind ||
          action.scope.patientId != patient ||
          !time.startsWith('${date}T')) {
        throw const ClinicalFailure('invalid_response');
      }
      return ClinicalAppointmentControlListItem(
        appointmentId: id,
        patientId: patient,
        patientName: _string(row, 'patient_name'),
        time: time,
        action: action,
      );
    });
    if (result.page != page ||
        result.pageSize != 25 ||
        result.items.map((v) => v.appointmentId).toSet().length !=
            result.items.length) {
      throw const ClinicalFailure('invalid_response');
    }
    return result;
  }

  Future<ClinicalLinkedControlSave> createLinkedControlForm(
    ClinicalFormDefinition form,
    Map<String, Object?> fields,
  ) async {
    final scope = form.linkedCreateScope;
    if (form.resource != ClinicalFormResource.linkedControlCreate ||
        scope == null ||
        form.id != scope.appointmentId) {
      throw const ClinicalFailure('invalid_request');
    }
    final allowed = form.fields
        .where((f) => !f.readOnly)
        .map((f) => f.name)
        .toSet();
    if (fields.keys.any((key) => !allowed.contains(key))) {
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
    final active = _active(),
        json = await _request(
          'POST',
          'agenda/${scope.appointmentId}/controls/${scope.kind}/',
          headers: _headers(active),
          expectedCompany: active.company.slug,
          body: body,
        );
    final data = _object(json['data']),
        id = _id(data),
        outcome = _string(data, 'outcome'),
        finalized = _boolean(data, 'finalized'),
        reload = _capability(data, 'errors_need_reload');
    if (data['saved'] != true ||
        !{'draft', 'finalized', 'draft_saved'}.contains(outcome) ||
        finalized != (outcome == 'finalized') ||
        (reload && outcome != 'draft_saved')) {
      throw const ClinicalFailure('invalid_response');
    }
    final linked = data['linked_control'] == null
        ? null
        : _linkedDescriptor(
            data['linked_control'],
            patientId: scope.patientId,
            sessionId: id,
            appointmentId: scope.appointmentId,
            kind: scope.kind,
          );
    final raw = _object(data['field_errors'] ?? <String, dynamic>{}),
        errors = <String, List<String>>{};
    if (raw.length > 160) throw const ClinicalFailure('invalid_response');
    for (final entry in raw.entries) {
      if (!RegExp(r'^[a-z][a-z0-9_]{0,79}$').hasMatch(entry.key)) {
        throw const ClinicalFailure('invalid_response');
      }
      errors[entry.key] = _formMessages(entry.value);
    }
    final nonFields = _formMessages(data['non_field_errors'] ?? []);
    if (outcome != 'draft_saved' &&
        (errors.isNotEmpty || nonFields.isNotEmpty)) {
      throw const ClinicalFailure('invalid_response');
    }
    return ClinicalLinkedControlSave(
      id: id,
      outcome: outcome,
      finalized: finalized,
      errorsNeedReload: reload,
      fieldErrors: Map.unmodifiable(errors),
      nonFieldErrors: nonFields,
      linkedControl: linked,
    );
  }

  Future<ClinicalAppointmentProgress> appointmentProgress(
    String patientId, {
    String? appointmentId,
  }) async {
    _validateId(patientId);
    if (appointmentId != null) _validateId(appointmentId);
    final active = _active(),
        json = await _request(
          'GET',
          'agenda/progress/',
          headers: _headers(active),
          expectedCompany: active.company.slug,
          query: {'patient_id': patientId, 'appointment_id': ?appointmentId},
        );
    final data = _object(json['data']),
        raw = data['choices'],
        capacity = data['therapy_capacity'];
    if (_relationId(data['patient_id']) != patientId ||
        raw is! List ||
        raw.length > 1100 ||
        capacity is! int ||
        capacity < 0 ||
        capacity > 10000) {
      throw const ClinicalFailure('invalid_response');
    }
    final items = raw.map(_appointmentChoice).toList(growable: false);
    if (items.map((v) => v.key).toSet().length != items.length) {
      throw const ClinicalFailure('invalid_response');
    }
    return ClinicalAppointmentProgress(
      patientId,
      List.unmodifiable(items),
      capacity,
    );
  }

  Future<ClinicalPage<ClinicalAppointmentChoice>> appointmentTreatmentChoices(
    String query, {
    String? appointmentId,
    int page = 1,
  }) async {
    if (appointmentId != null) _validateId(appointmentId);
    final active = _active(),
        json = await _request(
          'GET',
          'agenda/form/options/',
          headers: _headers(active),
          expectedCompany: active.company.slug,
          query: {
            ..._query(query, page, 25),
            'field': 'tratamiento_agenda',
            'resource_id': ?appointmentId,
          },
        );
    final result = _page(json, (row) {
      _id(row);
      return _appointmentChoice({
        ..._object(row['details']),
        'label': _string(row, 'label'),
      });
    });
    if (result.page != page ||
        result.pageSize != 25 ||
        result.items.map((v) => v.key).toSet().length != result.items.length) {
      throw const ClinicalFailure('invalid_response');
    }
    return result;
  }

  Future<ClinicalAppointmentControlDetail> appointmentControlDetail(
    ClinicalLinkedControlCreateScope scope,
  ) async {
    _validateLinkedCreateScope(scope);
    if (!clinicalControlKinds.contains(scope.kind) ||
        scope.sourceCompanySlug != 'hospital_mia') {
      throw const ClinicalFailure('invalid_request');
    }
    final active = _active(),
        json = await _request(
          'GET',
          'agenda/${scope.appointmentId}/controls/${scope.kind}/',
          headers: _headers(active),
          expectedCompany: active.company.slug,
        );
    final data = _object(json['data']),
        source = _company(data['source_company']),
        create = _boolean(data, 'can_create'),
        locked = _boolean(data, 'locked'),
        linked = data['linked_control'] == null
            ? null
            : _linkedDescriptor(
                data['linked_control'],
                patientId: scope.patientId,
                appointmentId: scope.appointmentId,
                kind: scope.kind,
              );
    if (_id(data) != scope.appointmentId ||
        _relationId(data['patient_id']) != scope.patientId ||
        data['kind'] != scope.kind ||
        source.slug != scope.sourceCompanySlug ||
        (locked && create) ||
        (linked != null && create)) {
      throw const ClinicalFailure('invalid_response');
    }
    return ClinicalAppointmentControlDetail(
      id: scope.appointmentId,
      kind: scope.kind,
      patientId: scope.patientId,
      sourceName: source.name,
      sourceInitial: source.initial,
      sections: _clinicalReadSections(data['sections']),
      canCreate: create,
      locked: locked,
      linkedControl: linked,
    );
  }
}
