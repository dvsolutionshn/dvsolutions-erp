import 'package:flutter/foundation.dart';

import 'clinical_api.dart';
import 'clinical_form_models.dart';
import 'clinical_state.dart';
import 'models.dart';
import 'clinical_files.dart';

/// A single in-memory form intent. No drafts or mutation payloads are persisted.
class ClinicalFormController extends ChangeNotifier {
  ClinicalFormController(
    this.session,
    this.resource, {
    this.id,
    this.noteScope,
    this.patientId,
    this.documentKind,
    this.documentCategory,
    this.controlScope,
    this.linkedScope,
    this.appointmentScope,
    this.stockScope,
  }) {
    _scope = session.generation;
    _sourceScope = session.sourceGeneration;
    session.addListener(_onSession);
  }
  final ClinicalSessionController session;
  final ClinicalFormResource resource;
  final String? id;
  final ClinicalNoteScope? noteScope;
  final String? patientId;
  final String? documentKind;
  final String? documentCategory;
  final ClinicalControlScope? controlScope;
  final ClinicalLinkedControlScope? linkedScope;
  final ClinicalAppointmentActionScope? appointmentScope;
  final ClinicalStockScope? stockScope;
  late final int _scope;
  late final int _sourceScope;
  int _request = 0;
  bool _disposed = false;
  ClinicalFormDefinition? definition;
  final values = <String, Object?>{};
  final uploads = <String, ClinicalPickedFile>{};
  Map<String, List<String>> fieldErrors = const {};
  List<String> nonFieldErrors = const [];
  ClinicalFailure? failure;
  bool loading = false;
  bool saving = false;
  bool ambiguous = false;
  bool needsReload = false;
  bool dirty = false;
  String? savedId;
  ClinicalLinkedControlSave? linkedSave;
  Map<String, Object?>? _frozen;
  final _changedNames = <String>{};
  int? _saveIntent;

  bool get current =>
      !_disposed &&
      session.ready &&
      session.generation == _scope &&
      (!{
            ClinicalFormResource.appointment,
            ClinicalFormResource.appointmentAction,
            ClinicalFormResource.linkedControlSession,
          }.contains(resource) ||
          session.sourceGeneration == _sourceScope);
  bool get editable =>
      current &&
      definition != null &&
      !loading &&
      !saving &&
      !ambiguous &&
      !needsReload &&
      linkedSave == null &&
      savedId == null;
  bool get permitted {
    final caps = session.bootstrap?.capabilities;
    if (caps == null) return false;
    return switch (resource) {
      ClinicalFormResource.patient =>
        id == null ? caps.patientCreate : caps.patientEdit,
      ClinicalFormResource.registrationLink => false,
      ClinicalFormResource.product =>
        id == null
            ? caps.allows('product_create')
            : caps.allows('product_edit'),
      ClinicalFormResource.stockOperation =>
        stockScope != null &&
            id == stockScope!.productId &&
            caps.allows(
              'stock_${stockScope!.operation == 'lot' ? 'lot_create' : stockScope!.operation}',
            ),
      ClinicalFormResource.appointment =>
        id == null ? caps.agendaCreate : caps.agendaEdit,
      ClinicalFormResource.appointmentAction =>
        appointmentScope != null &&
            id == appointmentScope!.appointmentId &&
            (appointmentScope!.action == 'marks'
                ? caps.allows('agenda_mark_paid') ||
                      caps.allows('agenda_mark_courtesy')
                : caps.allows('agenda_${appointmentScope!.action}')),
      ClinicalFormResource.note =>
        noteScope != null &&
            (id == null
                ? caps.clinicalNoteCreate &&
                      (noteScope!.type != 'terapias' ||
                          caps.allows('therapy_note_create'))
                : caps.clinicalRecordRead &&
                      (noteScope!.type != 'terapias' ||
                          caps.allows('therapies_read'))),
      ClinicalFormResource.recipe => patientId != null && caps.recipeCreate,
      ClinicalFormResource.document => patientId != null && caps.documentCreate,
      ClinicalFormResource.treatment =>
        patientId != null && caps.allows('treatment_create'),
      ClinicalFormResource.plan =>
        patientId != null && caps.allows('plan_create'),
      ClinicalFormResource.controlSession =>
        controlScope != null &&
            caps.allows('control_write_${controlScope!.kind}'),
      ClinicalFormResource.controlCapacity =>
        controlScope != null &&
            caps.allows('control_write_${controlScope!.kind}'),
      ClinicalFormResource.linkedControlSession =>
        linkedScope != null &&
            id == linkedScope!.sessionId &&
            caps.allows('linked_control_write_${linkedScope!.kind}'),
    };
  }

  void _discard() {
    for (final file in uploads.values) {
      file.bytes.fillRange(0, file.bytes.length, 0);
    }
    uploads.clear();
    definition = null;
    failure = null;
    savedId = null;
    linkedSave = null;
    values.clear();
    _changedNames.clear();
    _frozen = null;
    fieldErrors = const {};
    nonFieldErrors = const [];
    dirty = false;
  }

  void _onSession() {
    if (!current) {
      _request++;
      _discard();
      saving = false;
      loading = false;
      if (!_disposed) notifyListeners();
    }
  }

  Future<void> load() async {
    if (!current || saving || ambiguous) return;
    final request = ++_request;
    _saveIntent = null;
    _discard();
    failure = null;
    ambiguous = false;
    needsReload = false;
    savedId = null;
    if (!permitted) {
      failure = const ClinicalFailure('writes_disabled');
      notifyListeners();
      return;
    }
    loading = true;
    notifyListeners();
    try {
      final form = await session.api.formDefinition(
        resource,
        id: id,
        noteScope: noteScope,
        patientId: patientId,
        documentKind: documentKind,
        documentCategory: documentCategory,
        controlScope: controlScope,
        linkedScope: linkedScope,
        appointmentScope: appointmentScope,
        stockScope: stockScope,
        date: resource == ClinicalFormResource.appointment && id == null
            ? clinicDate(session.selectedDate)
            : null,
      );
      if (!current || request != _request) return;
      definition = form;
      for (final field in form.fields) {
        if (!field.readOnly) values[field.name] = field.value;
      }
      if (form.recipe != null) {
        values['medications'] = form.recipe!.medications;
        values['manuales'] = form.recipe!.manualIds;
      }
      loading = false;
      notifyListeners();
    } catch (error) {
      if (current && request == _request) _error(error);
    }
  }

  void change(String name, Object? value) {
    if (!editable || !values.containsKey(name) || !fieldEnabled(name)) return;
    values[name] = value;
    _changedNames.add(name);
    fieldErrors = {...fieldErrors}..remove(name);
    dirty = true;
    notifyListeners();
  }

  void attachUpload(String name, ClinicalPickedFile? file) {
    if (!editable || !definition!.uploads.any((item) => item.field == name)) {
      file?.bytes.fillRange(0, file.bytes.length, 0);
      return;
    }
    final old = uploads.remove(name);
    old?.bytes.fillRange(0, old.bytes.length, 0);
    if (file != null) uploads[name] = file;
    fieldErrors = {...fieldErrors}..remove(name);
    dirty = true;
    notifyListeners();
  }

  bool fieldEnabled(String name) {
    if (definition?.recipe != null &&
        {'medications', 'manuales'}.contains(name)) {
      return true;
    }
    final matches = definition?.fields.where((field) => field.name == name);
    if (matches == null || matches.isEmpty) return false;
    final field = matches.first, guard = matches.first.enabledIf;
    return !field.readOnly &&
        (guard == null || values[guard.field] == guard.value);
  }

  bool get requiresSubmitConfirmation {
    final confirmation = definition?.submitConfirmation;
    return confirmation != null &&
        (confirmation.always ||
            values[confirmation.field] == confirmation.value);
  }

  Map<String, Object?> _payload() => Map.unmodifiable(
    Map<String, Object?>.fromEntries(
      values.entries.where(
        (entry) =>
            fieldEnabled(entry.key) &&
            (id == null ||
                resource == ClinicalFormResource.stockOperation ||
                _changedNames.contains(entry.key)),
      ),
    ).map(
      (key, value) => MapEntry(
        key,
        value is ClinicalRelationOption
            ? value.id
            : value is List<ClinicalMedicationLine>
            ? List.unmodifiable(
                value.map((line) => Map.unmodifiable(line.toJson())),
              )
            : key == 'manuales' && value is List<String>
            ? List.unmodifiable(value.map(int.parse))
            : value is List<String>
            ? List<String>.unmodifiable(value)
            : value ?? '',
      ),
    ),
  );

  Future<void> submit({bool confirmationAccepted = false}) async {
    if (!ambiguous && requiresSubmitConfirmation && !confirmationAccepted) {
      return;
    }
    if (!current ||
        saving ||
        loading ||
        needsReload ||
        definition == null ||
        savedId != null) {
      return;
    }
    if (linkedSave != null) return;
    if (!permitted) {
      failure = const ClinicalFailure('writes_disabled');
      notifyListeners();
      return;
    }
    final form = definition!, request = ++_request;
    // A retry after an unknown network outcome uses this exact same intent/body.
    _frozen ??= _payload();
    _saveIntent = session.beginNativeSave(resource, intent: _saveIntent);
    saving = true;
    failure = null;
    fieldErrors = const {};
    nonFieldErrors = const [];
    notifyListeners();
    try {
      final linkedResult = resource == ClinicalFormResource.linkedControlSession
          ? await session.api.saveLinkedControlForm(form, _frozen!)
          : null;
      final result =
          linkedResult?.id ??
          await session.api.saveForm(form, _frozen!, files: uploads);
      if (!current || request != _request) return;
      session.finishNativeSave(_saveIntent!, confirmed: true);
      if (!current || request != _request) return;
      if (linkedResult?.draftSaved == true) {
        linkedSave = ClinicalLinkedControlSave(
          id: linkedResult!.id,
          outcome: linkedResult.outcome,
          finalized: linkedResult.finalized,
          errorsNeedReload: linkedResult.errorsNeedReload,
        );
        saving = false;
        ambiguous = false;
        dirty = false;
        _frozen = null;
        _saveIntent = null;
        final names = form.fields
            .where((field) => !field.readOnly)
            .map((field) => field.name)
            .toSet();
        fieldErrors = Map.unmodifiable(
          Map.fromEntries(
            linkedResult.fieldErrors.entries.where(
              (entry) => names.contains(entry.key),
            ),
          ),
        );
        nonFieldErrors = [
          ...linkedResult.nonFieldErrors,
          if (linkedResult.fieldErrors.keys.any((key) => !names.contains(key))) 'No se pudo validar un dato no editable. Volvé a cargar para corregir el borrador.',
        ];
        notifyListeners();
        return;
      }
      _discard();
      savedId = result;
      saving = false;
      ambiguous = false;
      notifyListeners();
    } catch (error) {
      if (current && request == _request) _error(error);
    }
  }

  void _error(Object error) {
    final safe = error is ClinicalFailure
        ? error
        : const ClinicalFailure('network_unavailable');
    final priorUnconfirmed = ambiguous;
    final outcomeUnknown =
        saving &&
        (safe.code == 'network_unavailable' ||
            safe.code == 'invalid_response' ||
            (priorUnconfirmed && {401, 403, 409}.contains(safe.status)) ||
            (safe.status >= 500 &&
                !{
                  'native_writes_disabled',
                  'writes_disabled',
                  'mutation_disabled',
                }.contains(safe.code)));
    if (saving && _saveIntent != null) {
      session.finishNativeSave(_saveIntent!, confirmed: !outcomeUnknown);
    }
    saving = false;
    loading = false;
    failure = safe;
    if (safe.endsSession) {
      session.invalidate(safe);
      return;
    }
    if (safe.code.startsWith('source_')) {
      session.invalidateSource(safe);
      return;
    }
    if (safe is ClinicalValidationFailure) {
      final names =
          definition?.fields
              .where((field) => !field.readOnly && field.type != 'unsupported')
              .map((field) => field.name)
              .toSet() ??
          <String>{};
      names.addAll(definition?.uploads.map((item) => item.field) ?? const []);
      if (definition?.recipe != null) names.addAll({'medications', 'manuales'});
      fieldErrors = Map.unmodifiable(
        Map<String, List<String>>.fromEntries(
          safe.fieldErrors.entries.where((entry) => names.contains(entry.key)),
        ),
      );
      nonFieldErrors = [
        ...safe.nonFieldErrors,
        if (safe.fieldErrors.keys.any((name) => !names.contains(name))) 'No se pudo validar un dato no editable. Volvé a cargar el formulario o revisalo en el sistema.',
      ];
      // Don't retain unknown/readonly field names or values from an error.
      failure = const ClinicalFailure('validation_error', status: 422);
      ambiguous = false;
      _frozen = null;
    } else if (definition != null && _frozen != null) {
      ambiguous = outcomeUnknown;
      needsReload =
          safe.status == 409 ||
          safe.code == 'form_expired' ||
          safe.code == 'form_grant_invalid' ||
          safe.code == 'stale_form' ||
          safe.code == 'native_writes_disabled' ||
          safe.code == 'writes_disabled' ||
          safe.code == 'mutation_disabled';
      if (!ambiguous) _frozen = null;
    }
    notifyListeners();
  }

  @override
  void dispose() {
    _disposed = true;
    _request++;
    session.removeListener(_onSession);
    _discard();
    super.dispose();
  }
}
