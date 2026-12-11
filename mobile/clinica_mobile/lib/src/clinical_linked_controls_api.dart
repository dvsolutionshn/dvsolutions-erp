part of 'clinical_api.dart';

void _validateLinkedScope(ClinicalLinkedControlScope scope) {
  for (final id in [
    scope.patientId,
    scope.programId,
    scope.sessionId,
    scope.appointmentId,
  ]) {
    _validateId(id);
    if (BigInt.parse(id) > BigInt.parse('9223372036854775807')) {
      throw const ClinicalFailure('invalid_request');
    }
  }
  if (!clinicalControlKinds.contains(scope.kind) ||
      scope.sourceCompanySlug != 'hospital_mia') {
    throw const ClinicalFailure('invalid_request');
  }
}

ClinicalLinkedControlScope _linkedScope(Map<String, dynamic> value) {
  const keys = {
    'patient_id',
    'kind',
    'program_id',
    'session_id',
    'appointment_id',
    'source_company_slug',
  };
  if (value.keys.toSet().difference(keys).isNotEmpty ||
      !keys.every(value.containsKey)) {
    throw const ClinicalFailure('invalid_response');
  }
  final scope = ClinicalLinkedControlScope(
    patientId: _relationId(value['patient_id']),
    kind: _string(value, 'kind'),
    programId: _relationId(value['program_id']),
    sessionId: _relationId(value['session_id']),
    appointmentId: _relationId(value['appointment_id']),
    sourceCompanySlug: _string(value, 'source_company_slug'),
  );
  try {
    _validateLinkedScope(scope);
  } on ClinicalFailure {
    throw const ClinicalFailure('invalid_response');
  }
  return scope;
}

void _matchLinkedScope(
  Map<String, dynamic> value,
  ClinicalLinkedControlScope requested,
) {
  final parsed = _linkedScope(value);
  if (parsed.patientId != requested.patientId ||
      parsed.kind != requested.kind ||
      parsed.programId != requested.programId ||
      parsed.sessionId != requested.sessionId ||
      parsed.appointmentId != requested.appointmentId ||
      parsed.sourceCompanySlug != requested.sourceCompanySlug) {
    throw const ClinicalFailure('invalid_response');
  }
}

ClinicalLinkedControlDescriptor _linkedDescriptor(
  dynamic raw, {
  String? patientId,
  String? sessionId,
  String? programId,
  String? appointmentId,
  String? kind,
}) {
  final data = _object(raw), scope = _linkedScope(_object(data['scope']));
  final source = _company(data['source_company']);
  final canEdit = _boolean(data, 'can_edit'),
      locked = _capability(data, 'locked');
  if (source.slug != scope.sourceCompanySlug ||
      (locked && canEdit) ||
      (patientId != null && scope.patientId != patientId) ||
      (sessionId != null && scope.sessionId != sessionId) ||
      (programId != null && scope.programId != programId) ||
      (appointmentId != null && scope.appointmentId != appointmentId) ||
      (kind != null && scope.kind != kind)) {
    throw const ClinicalFailure('invalid_response');
  }
  return ClinicalLinkedControlDescriptor(
    scope: scope,
    canEdit: canEdit,
    sourceName: source.name,
    sourceInitial: source.initial,
  );
}

List<ClinicalLinkedControlDescriptor> _appointmentLinkedControls(
  Map<String, dynamic> data,
) {
  final values = data['linked_controls'] ?? const [];
  if (values is! List || values.length > 2) {
    throw const ClinicalFailure('invalid_response');
  }
  final descriptors = values
      .map((raw) => _linkedDescriptor(raw, appointmentId: _id(data)))
      .toList(growable: false);
  if (descriptors.map((item) => item.scope.kind).toSet().length !=
      descriptors.length) {
    throw const ClinicalFailure('invalid_response');
  }
  return List.unmodifiable(descriptors);
}

extension ClinicalLinkedControlApi on ClinicalApiClient {
  Future<ClinicalLinkedControlSave> saveLinkedControlForm(
    ClinicalFormDefinition form,
    Map<String, Object?> fields,
  ) async {
    if (form.resource != ClinicalFormResource.linkedControlSession ||
        form.linkedScope == null) {
      throw const ClinicalFailure('invalid_request');
    }
    final scope = _active();
    final permitted = form.fields
        .where((field) => !field.readOnly)
        .map((field) => field.name)
        .toSet();
    if (fields.keys.any((key) => !permitted.contains(key))) {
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
    final json = await _request(
      'POST',
      _formResourcePath(
        form.resource,
        id: form.id,
        linkedScope: form.linkedScope,
      ),
      headers: _headers(scope),
      expectedCompany: scope.company.slug,
      body: body,
    );
    final data = _object(json['data']), id = _id(data);
    final outcome = _string(data, 'outcome'),
        finalized = _boolean(data, 'finalized');
    final reload = _capability(data, 'errors_need_reload');
    if (id != form.id ||
        data['saved'] != true ||
        !{'draft', 'finalized', 'draft_saved'}.contains(outcome) ||
        finalized != (outcome == 'finalized') ||
        (reload && outcome != 'draft_saved')) {
      throw const ClinicalFailure('invalid_response');
    }
    final rawErrors = _object(data['field_errors'] ?? <String, dynamic>{});
    if (rawErrors.length > 160) throw const ClinicalFailure('invalid_response');
    final errors = <String, List<String>>{};
    for (final entry in rawErrors.entries) {
      if (!RegExp(r'^[a-z][a-z0-9_]{0,79}$').hasMatch(entry.key)) {
        throw const ClinicalFailure('invalid_response');
      }
      errors[entry.key] = _formMessages(entry.value);
    }
    final nonFields = _formMessages(data['non_field_errors'] ?? const []);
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
    );
  }
}
