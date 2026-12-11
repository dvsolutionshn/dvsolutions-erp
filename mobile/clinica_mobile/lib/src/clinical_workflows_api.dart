part of 'clinical_api.dart';

extension ClinicalWorkflowsApi on ClinicalApiClient {
  Future<ClinicalControlPage> controlPrograms(
    String patientId,
    String kind, {
    int page = 1,
    int pageSize = 25,
  }) async {
    final requested = ClinicalControlScope(patientId: patientId, kind: kind);
    _validateControlScope(requested);
    final scope = _active();
    final json = await _request(
      'GET',
      'patients/$patientId/controls/$kind/',
      headers: _headers(scope),
      expectedCompany: scope.company.slug,
      query: _query('', page, pageSize),
    );
    final data = _object(json['data']),
        patient = _controlPatient(data, patientId, kind);
    final adapted = {
      ...json,
      'data': {...data, 'items': data['programs']},
    };
    final rows = _documentPage(
      adapted,
      page,
      pageSize,
      (item) => _controlProgram(item, kind),
    );
    return ClinicalControlPage(
      patientId: patientId,
      patientName: _string(patient, 'name'),
      kind: kind,
      label: _string(data, 'label'),
      canRegister: _boolean(data, 'can_register'),
      programs: rows.items,
      page: rows.page,
      total: rows.total,
      nextPage: rows.nextPage,
    );
  }

  Future<ClinicalControlBoard> controlBoard(
    ClinicalControlScope requested, {
    int page = 1,
    int pageSize = 25,
  }) async {
    _validateControlScope(requested);
    if (requested.programId == null) {
      throw const ClinicalFailure('invalid_request');
    }
    final scope = _active(),
        json = await _request(
          'GET',
          'patients/${requested.patientId}/controls/${requested.kind}/programs/${requested.programId}/',
          headers: _headers(scope),
          expectedCompany: scope.company.slug,
          query: {
            ..._query('', page, pageSize),
            if (requested.phase != null) 'phase': '${requested.phase}',
          },
        );
    final data = _object(json['data']),
        patient = _controlPatient(data, requested.patientId, requested.kind),
        program = _controlProgram(_object(data['program']), requested.kind),
        phase = _controlInteger(data['phase'], nullable: true);
    if (program.id != requested.programId ||
        (requested.phase != null && phase != requested.phase)) {
      throw const ClinicalFailure('invalid_response');
    }
    final slots = data['slots'],
        sessions = data['sessions'],
        phases = data['phases'];
    if (slots is! List ||
        slots.length > pageSize ||
        sessions is! List ||
        sessions.length > pageSize ||
        phases is! List ||
        phases.length > 2) {
      throw const ClinicalFailure('invalid_response');
    }
    final numbers = <int>{};
    final parsedSlots = List<ClinicalControlSlot>.unmodifiable(
      slots.map((raw) {
        final row = _object(raw),
            number = _controlInteger(row['number'])!,
            id = row['session_id'] == null
                ? null
                : _relationId(row['session_id']),
            locked = _boolean(row, 'locked'),
            linked = _boolean(row, 'appointment_linked'),
            edit = _boolean(row, 'can_edit');
        if (!numbers.add(number) || edit && (locked || linked)) {
          throw const ClinicalFailure('invalid_response');
        }
        return ClinicalControlSlot(
          number: number,
          sessionId: id,
          locked: locked,
          appointmentLinked: linked,
          canEdit: edit,
        );
      }),
    );
    final adapted = {
      ...json,
      'data': {...data, 'items': slots},
    };
    final meta = _documentPage(adapted, page, pageSize, (row) => row);
    return ClinicalControlBoard(
      patientId: requested.patientId,
      patientName: _string(patient, 'name'),
      kind: requested.kind,
      program: program,
      phase: phase,
      phases: Map.unmodifiable({
        for (final raw in phases)
          _controlInteger(_object(raw)['number'])!: _string(
            _object(raw),
            'label',
          ),
      }),
      canRegister: _boolean(data, 'can_register'),
      canAddSlot: _boolean(data, 'can_add_slot'),
      sections: _clinicalReadSections(data['sections']),
      slots: parsedSlots,
      sessions: List.unmodifiable(
        sessions.map((row) => _controlSession(_object(row), requested)),
      ),
      page: meta.page,
      total: meta.total,
      nextPage: meta.nextPage,
    );
  }

  Future<ClinicalControlSession> controlSession(
    ClinicalControlScope requested,
  ) async {
    _validateControlScope(requested);
    if (requested.sessionId == null) {
      throw const ClinicalFailure('invalid_request');
    }
    final scope = _active(),
        json = await _request(
          'GET',
          'patients/${requested.patientId}/controls/${requested.kind}/sessions/${requested.sessionId}/',
          headers: _headers(scope),
          expectedCompany: scope.company.slug,
        );
    final data = _object(json['data']),
        value = _controlSession(data, requested);
    if (value.id != requested.sessionId) {
      throw const ClinicalFailure('invalid_response');
    }
    return value;
  }

  Future<ClinicalWorkflowPage> treatments({
    String? patientId,
    String query = '',
    String state = '',
    int page = 1,
    int pageSize = 25,
  }) async {
    if (patientId != null) _validateId(patientId);
    final scope = _active();
    final json = await _request(
      'GET',
      patientId == null ? 'treatments/' : 'patients/$patientId/treatments/',
      headers: _headers(scope),
      expectedCompany: scope.company.slug,
      query: {
        ..._query(query, page, pageSize),
        if (state.isNotEmpty) 'state': state,
      },
    );
    final data = _object(json['data']),
        patient = data['patient'] == null ? null : _object(data['patient']);
    if (patientId != null && (patient == null || _id(patient) != patientId)) {
      throw const ClinicalFailure('invalid_response');
    }
    final parsed = _documentPage(
      json,
      page,
      pageSize,
      (raw) => _treatmentItem(raw, patientId: patientId),
    );
    return ClinicalWorkflowPage(
      items: parsed.items,
      page: parsed.page,
      total: parsed.total,
      nextPage: parsed.nextPage,
      patientId: patientId,
      patientName: patient == null ? null : _string(patient, 'name'),
      states: _workflowStates(data['states'] ?? const []),
    );
  }

  Future<ClinicalWorkflowDetail> treatment(
    String id, {
    String? patientId,
  }) async {
    _validateId(id);
    if (patientId != null) _validateId(patientId);
    final scope = _active();
    final json = await _request(
      'GET',
      'treatments/$id/',
      headers: _headers(scope),
      expectedCompany: scope.company.slug,
    );
    final data = _object(json['data']),
        item = _treatmentItem(data, patientId: patientId);
    if (item.id != id) throw const ClinicalFailure('invalid_response');
    return ClinicalWorkflowDetail(
      item: item,
      sections: [
        ClinicalReadSection('Tratamiento', [
          ClinicalReadValue('Paciente', item.patientName ?? ''),
          ClinicalReadValue('Estado', _clinicalText(data['state_label'])),
          ClinicalReadValue('Inicio', _clinicalText(data['starts_on'])),
          ClinicalReadValue(
            'Finalización estimada',
            _clinicalText(data['estimated_end_on']),
          ),
          ClinicalReadValue('Objetivo', _clinicalText(data['objective'])),
          ClinicalReadValue(
            'Plan clínico',
            _clinicalText(data['clinical_plan']),
          ),
          ClinicalReadValue(
            'Monto estimado',
            _clinicalText(data['estimated_amount']),
          ),
          if (data['service'] != null)
            ClinicalReadValue(
              'Servicio',
              _string(_object(data['service']), 'name'),
            ),
          if (data['professional'] != null)
            ClinicalReadValue(
              'Profesional',
              _string(_object(data['professional']), 'name'),
            ),
        ]),
      ],
    );
  }

  Future<ClinicalWorkflowPage> plans(
    String patientId, {
    int page = 1,
    int pageSize = 25,
  }) async {
    _validateId(patientId);
    final scope = _active();
    final json = await _request(
      'GET',
      'patients/$patientId/plans/',
      headers: _headers(scope),
      expectedCompany: scope.company.slug,
      query: _query('', page, pageSize),
    );
    final data = _object(json['data']),
        patient = data['patient'] == null ? null : _object(data['patient']);
    if (patient != null && _id(patient) != patientId) {
      throw const ClinicalFailure('invalid_response');
    }
    final parsed = _documentPage(
      json,
      page,
      pageSize,
      (raw) => _planItem(raw, patientId),
    );
    return ClinicalWorkflowPage(
      items: parsed.items,
      page: parsed.page,
      total: parsed.total,
      nextPage: parsed.nextPage,
      patientId: patientId,
      patientName: patient == null ? null : _string(patient, 'name'),
    );
  }

  Future<ClinicalWorkflowDetail> plan(
    String patientId,
    String namespace,
    String id,
  ) async {
    _validateId(patientId);
    _validateId(id);
    if (!{'manual', 'specialty'}.contains(namespace)) {
      throw const ClinicalFailure('invalid_request');
    }
    final scope = _active();
    final json = await _request(
      'GET',
      'patients/$patientId/plans/$namespace/$id/',
      headers: _headers(scope),
      expectedCompany: scope.company.slug,
    );
    final data = _object(json['data']),
        item = _planItem(data, patientId),
        patient = _object(data['patient']);
    if (item.id != id ||
        item.namespace != namespace ||
        _id(patient) != patientId) {
      throw const ClinicalFailure('invalid_response');
    }
    return ClinicalWorkflowDetail(
      item: item,
      sections: [
        ClinicalReadSection('Plan de tratamiento', [
          ClinicalReadValue('Paciente', _string(patient, 'name')),
          ClinicalReadValue('Plan', _clinicalText(data['text'])),
          ClinicalReadValue('Registrado', _clinicalText(data['created_at'])),
          ClinicalReadValue('Autor', _clinicalText(data['author'])),
          ClinicalReadValue('Responsable', _clinicalText(data['responsible'])),
          if (data['specialty'] != null)
            ClinicalReadValue('Especialidad', _clinicalText(data['specialty'])),
          if (data['status'] != null)
            ClinicalReadValue('Estado', _clinicalText(data['status'])),
        ]),
      ],
    );
  }
}

Map<String, dynamic> _controlPatient(
  Map<String, dynamic> data,
  String patientId,
  String kind,
) {
  final patient = _object(data['patient']);
  if (_id(patient) != patientId || data['kind'] != kind) {
    throw const ClinicalFailure('invalid_response');
  }
  return patient;
}

ClinicalControlProgram _controlProgram(Map<String, dynamic> row, String kind) {
  if (row['kind'] != kind) throw const ClinicalFailure('invalid_response');
  return ClinicalControlProgram(
    id: _id(row),
    kind: kind,
    label: _string(row, 'label'),
    active: _boolean(row, 'active'),
    enabledSessions: _controlInteger(row['enabled_sessions'])!,
  );
}

ClinicalControlSession _controlSession(
  Map<String, dynamic> row,
  ClinicalControlScope requested,
) {
  final program = _relationId(row['program_id']),
      phase = _controlInteger(row['phase'], nullable: true),
      locked = _boolean(row, 'locked'),
      linked = _boolean(row, 'appointment_linked'),
      edit = _boolean(row, 'can_edit');
  if (_relationId(row['patient_id']) != requested.patientId ||
      row['kind'] != requested.kind ||
      (requested.programId != null && program != requested.programId) ||
      (requested.phase != null && phase != requested.phase) ||
      edit && (locked || linked)) {
    throw const ClinicalFailure('invalid_response');
  }
  final stamp = _string(row, 'occurred_at');
  _wallTime(stamp);
  final descriptor = row['linked_control'] == null
      ? null
      : _linkedDescriptor(
          row['linked_control'],
          patientId: requested.patientId,
          sessionId: _id(row),
          programId: program,
          kind: requested.kind,
        );
  if (descriptor != null && (!linked || (locked && descriptor.canEdit))) {
    throw const ClinicalFailure('invalid_response');
  }
  return ClinicalControlSession(
    id: _id(row),
    programId: program,
    kind: requested.kind,
    phase: phase,
    number: _controlInteger(row['number'])!,
    additionalNumber: _controlInteger(row['additional_number'], nullable: true),
    status: _string(row, 'status'),
    statusLabel: _string(row, 'status_label'),
    locked: locked,
    appointmentLinked: linked,
    canEdit: edit,
    occurredAt: stamp,
    sections: row['sections'] == null
        ? const []
        : _clinicalReadSections(row['sections']),
    linkedNotice: _clinicalText(row['linked_notice']),
    linkedControl: descriptor,
  );
}

int? _controlInteger(Object? value, {bool nullable = false}) {
  if (value == null && nullable) return null;
  if (value is! int || value < 1 || value > 1000000) {
    throw const ClinicalFailure('invalid_response');
  }
  return value;
}

void _validateControlScope(ClinicalControlScope scope) {
  _validateId(scope.patientId);
  if (!clinicalControlKinds.contains(scope.kind) ||
      scope.kind == 'camara_hiperbarica' && scope.phase != null ||
      scope.phase != null && !{1, 2}.contains(scope.phase) ||
      scope.number != null && scope.number! < 1) {
    throw const ClinicalFailure('invalid_request');
  }
  if (scope.programId != null) _validateId(scope.programId!);
  if (scope.sessionId != null) _validateId(scope.sessionId!);
}

Map<String, String> _controlQuery(
  ClinicalControlScope scope, {
  bool forForm = false,
}) => {
  'program_id': ?scope.programId,
  if (forForm) 'session_id': ?scope.sessionId,
  if (scope.phase != null) 'phase': '${scope.phase}',
  if (scope.number != null) 'number': '${scope.number}',
};
ClinicalControlScope _parseControlScope(
  Map<String, dynamic> raw, {
  required ClinicalControlScope requested,
  required bool capacity,
}) {
  _validateControlScope(requested);
  final patient = _relationId(raw['patient_id']),
      kind = _string(raw, 'kind'),
      program = raw['program_id'] == null
          ? null
          : _relationId(raw['program_id']),
      session = raw['session_id'] == null
          ? null
          : _relationId(raw['session_id']),
      phase = _controlInteger(raw['phase'], nullable: true),
      number = _controlInteger(raw['number'], nullable: true);
  if (patient != requested.patientId ||
      kind != requested.kind ||
      requested.programId != null && program != requested.programId ||
      !capacity && session != requested.sessionId ||
      !capacity && requested.phase != null && phase != requested.phase ||
      !capacity && requested.number != null && number != requested.number ||
      capacity &&
          (program == null ||
              raw.keys.any(
                (key) => !{'patient_id', 'kind', 'program_id'}.contains(key),
              ))) {
    throw const ClinicalFailure('invalid_response');
  }
  final resolved = ClinicalControlScope(
    patientId: patient,
    kind: kind,
    programId: program,
    sessionId: capacity ? null : session,
    phase: capacity ? null : phase,
    number: capacity ? null : number,
  );
  _validateControlScope(resolved);
  return resolved;
}

ClinicalWorkflowItem _treatmentItem(
  Map<String, dynamic> data, {
  String? patientId,
}) {
  final patient = _object(data['patient']),
      actualPatient = _relationId(data['patient_id']);
  if (_id(patient) != actualPatient ||
      (patientId != null && patientId != actualPatient)) {
    throw const ClinicalFailure('invalid_response');
  }
  final starts = _string(data, 'starts_on');
  _day(starts);
  if (data['estimated_end_on'] != null) _day(_string(data, 'estimated_end_on'));
  if (!_boolean(data, 'can_view_detail')) {
    throw const ClinicalFailure('invalid_response');
  }
  return ClinicalWorkflowItem(
    id: _id(data),
    patientId: actualPatient,
    namespace: 'treatment',
    title: _string(data, 'name'),
    patientName: _string(patient, 'name'),
    date: starts,
    status: _string(data, 'state_label'),
  );
}

List<ClinicalFormChoice> _workflowStates(Object? value) {
  if (value is! List || value.length > 50) {
    throw const ClinicalFailure('invalid_response');
  }
  final seen = <String>{};
  return List.unmodifiable(
    value.map((raw) {
      final row = _object(raw), key = _string(row, 'value');
      if (key.length > 80 || !seen.add(key)) {
        throw const ClinicalFailure('invalid_response');
      }
      return ClinicalFormChoice(key, _string(row, 'label'));
    }),
  );
}

ClinicalWorkflowItem _planItem(Map<String, dynamic> data, String patientId) {
  final namespace = _string(data, 'namespace');
  if (!{'manual', 'specialty'}.contains(namespace) ||
      _relationId(data['patient_id']) != patientId ||
      !_boolean(data, 'can_view_detail')) {
    throw const ClinicalFailure('invalid_response');
  }
  final stamp = _string(data, 'created_at');
  _wallTime(stamp);
  return ClinicalWorkflowItem(
    id: _id(data),
    patientId: patientId,
    namespace: namespace,
    title: namespace == 'manual'
        ? 'Plan de tratamiento'
        : 'Plan de especialidad',
    subtitle: _clinicalText(data['preview']),
    date: stamp,
    status: _clinicalText(data['status']),
  );
}
