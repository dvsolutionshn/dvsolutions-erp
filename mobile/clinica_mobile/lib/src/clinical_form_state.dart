import 'package:flutter/foundation.dart';

import 'dart:convert';

import 'clinical_api.dart';
import 'clinical_form_models.dart';
import 'clinical_state.dart';
import 'models.dart';
import 'clinical_files.dart';
import 'clinical_registration_state.dart'
    show RegistrationClipboard, SystemRegistrationClipboard;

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
    this.linkedCreateScope,
    this.appointmentAuxiliaryScope,
    this.appointmentScope,
    this.stockScope,
    this.workspaceScope,
    this.invoiceActionScope,
    this.clipboard = const SystemRegistrationClipboard(),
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
  final ClinicalLinkedControlCreateScope? linkedCreateScope;
  final ClinicalAppointmentAuxiliaryScope? appointmentAuxiliaryScope;
  final ClinicalAppointmentActionScope? appointmentScope;
  final ClinicalStockScope? stockScope;
  final ClinicalWorkspaceScope? workspaceScope;
  final ClinicalInvoiceActionScope? invoiceActionScope;
  final RegistrationClipboard clipboard;
  ClinicalRelationOption? savedSelection;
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
  ClinicalSavedResult? reviewResult;
  ClinicalSavedResult? workspaceResult;
  bool copying = false, copied = false;
  ClinicalAdministrativeReviewNotice? _reviewNotice;
  Map<String, Object?>? _frozen;
  final _changedNames = <String>{};
  int? _saveIntent;

  bool get current =>
      !_disposed &&
      session.ready &&
      session.generation == _scope &&
      (!({
                ClinicalFormResource.appointment,
                ClinicalFormResource.appointmentAction,
                ClinicalFormResource.linkedControlSession,
                ClinicalFormResource.linkedControlCreate,
                ClinicalFormResource.appointmentAuxiliary,
              }.contains(resource) ||
              workspaceScope?.sourceScoped == true) ||
          session.sourceGeneration == _sourceScope);
  bool get editable =>
      current &&
      definition != null &&
      !loading &&
      !saving &&
      !ambiguous &&
      !needsReload &&
      linkedSave == null &&
      workspaceResult == null &&
      savedId == null;

  bool get canCopyPreconsultation {
    final link = workspaceResult?.preconsultation;
    return current &&
        !copying &&
        link?.tokenAvailable == true &&
        link?.url != null &&
        link!.expiresAt.isAfter(session.api.now().toUtc());
  }

  Future<bool> copyPreconsultation() async {
    if (!canCopyPreconsultation) return false;
    final result = workspaceResult!, request = _request;
    copying = true;
    copied = false;
    failure = null;
    notifyListeners();
    try {
      await clipboard.copy(result.preconsultation!.url!);
      if (!current ||
          request != _request ||
          !identical(result, workspaceResult)) {
        return false;
      }
      copied = true;
      return true;
    } catch (_) {
      if (current &&
          request == _request &&
          identical(result, workspaceResult)) {
        failure = const ClinicalFailure('clipboard_unavailable');
      }
      return false;
    } finally {
      if (current &&
          request == _request &&
          identical(result, workspaceResult)) {
        copying = false;
        notifyListeners();
      }
    }
  }

  void acknowledgeWorkspaceResult() {
    final result = workspaceResult;
    if (!current || result == null || saving || copying) return;
    workspaceResult = null;
    savedId = result.id;
    copied = false;
    failure = null;
    notifyListeners();
  }

  bool get newPurchase =>
      resource == ClinicalFormResource.workspace &&
      id == null &&
      workspaceScope?.family == 'operations' &&
      workspaceScope?.feature == 'purchases' &&
      workspaceScope?.action == 'create';

  void auxiliaryUnconfirmed() {
    if (!current || !(newPurchase || appointmentDraft) || saving) return;
    needsReload = true;
    failure = const ClinicalFailure('workspace_auxiliary_unconfirmed');
    notifyListeners();
  }

  bool get appointmentDraft =>
      resource == ClinicalFormResource.appointment ||
      (resource == ClinicalFormResource.workspace &&
          workspaceScope?.createsSeries == true);

  String _rebaseShape(ClinicalFormDefinition form) {
    Map<String, Object?> field(ClinicalFormField value) => {
      'name': value.name,
      'label': value.label,
      'type': value.type,
      'required': value.required,
      'read_only': value.readOnly,
      'max_length': value.maxLength,
      'help': value.helpText,
      'lookup': value.lookupField,
      'choices': [
        for (final choice in value.choices) [choice.value, choice.label],
      ],
      'enabled_if': value.enabledIf == null
          ? null
          : [value.enabledIf!.field, value.enabledIf!.value],
    };
    final confirmation = form.submitConfirmation, purchase = form.purchase;
    return jsonEncode({
      'scope': form.workspaceScope?.toJson(),
      'id': form.id,
      'source': form.sourceName,
      'source_slug': form.sourceCompanySlug,
      'appointment': form.appointment == null
          ? null
          : {
              'enabled': form.appointment!.detailsEnabled,
              'max': form.appointment!.maxDetails,
              'services': form.appointment!.services,
              'hours': [
                for (final value in form.appointment!.hours)
                  [value.value, value.label],
              ],
              'periods': [
                for (final value in form.appointment!.periods)
                  [value.value, value.label],
              ],
              'patient': form.appointment!.canCreatePatient,
              'treatment': form.appointment!.canCreateTreatment,
            },
      'sections': [
        for (final section in form.sections)
          {
            'title': section.title,
            'fields': [for (final value in section.fields) field(value)],
          },
      ],
      'confirmation': confirmation == null
          ? null
          : [
              confirmation.field,
              confirmation.value,
              confirmation.always,
              confirmation.title,
              confirmation.message,
              confirmation.confirmLabel,
            ],
      'lines': purchase == null
          ? null
          : {
              'max': purchase.maxLines,
              'title': purchase.title,
              'supplier': purchase.canCreateSupplier,
              'product': purchase.canCreateProduct,
              'fields': [for (final value in purchase.lineFields) field(value)],
            },
    });
  }

  /// A successful auxiliary insert changes the original purchase revision.
  /// Renew only this NEW purchase intent, preserving the complete RAM draft.
  Future<bool> rebaseNewPurchaseAfterAuxiliary() async {
    if (!newPurchase ||
        !editable ||
        session.saveWarning != null ||
        _frozen != null) {
      if (newPurchase && current) auxiliaryUnconfirmed();
      return false;
    }
    final prior = definition!, request = ++_request;
    loading = true;
    failure = null;
    notifyListeners();
    try {
      final fresh = await session.api.formDefinition(
        resource,
        id: id,
        workspaceScope: workspaceScope,
      );
      if (!current || request != _request) return false;
      if (_rebaseShape(prior) != _rebaseShape(fresh)) {
        loading = false;
        needsReload = true;
        failure = const ClinicalFailure('workspace_rebase_conflict');
        notifyListeners();
        return false;
      }
      definition = fresh;
      loading = false;
      _saveIntent = null;
      // values (including stable line UIDs), validation feedback and dirtiness
      // are deliberately not replaced with fresh defaults.
      notifyListeners();
      return true;
    } catch (error) {
      if (!current || request != _request) return false;
      if (error is ClinicalFailure && error.endsSession) {
        session.invalidate(error);
        return false;
      }
      loading = false;
      needsReload = true;
      failure = const ClinicalFailure('workspace_rebase_required');
      notifyListeners();
      return false;
    }
  }

  /// Confirmed inline appointment inserts never replace or submit the parent.
  Future<bool> rebaseAppointmentAfterAuxiliary() async {
    if (!appointmentDraft ||
        !editable ||
        session.saveWarning != null ||
        _frozen != null) {
      if (appointmentDraft && current) auxiliaryUnconfirmed();
      return false;
    }
    final prior = definition!, request = ++_request;
    loading = true;
    failure = null;
    notifyListeners();
    try {
      final fresh = await session.api.formDefinition(
        resource,
        id: id,
        workspaceScope: workspaceScope,
        date: resource == ClinicalFormResource.appointment && id == null
            ? '${values['fecha_cita'] ?? clinicDate(session.selectedDate)}'
            : null,
      );
      if (!current || request != _request) return false;
      if (_rebaseShape(prior) != _rebaseShape(fresh)) {
        needsReload = true;
        failure = const ClinicalFailure('workspace_rebase_conflict');
        return false;
      }
      definition = fresh;
      _saveIntent = null;
      return true;
    } catch (error) {
      if (!current || request != _request) return false;
      if (error is ClinicalFailure && error.endsSession) {
        session.invalidate(error);
        return false;
      }
      needsReload = true;
      failure = const ClinicalFailure('workspace_rebase_required');
      return false;
    } finally {
      if (current && request == _request) {
        loading = false;
        notifyListeners();
      }
    }
  }

  bool get permitted {
    final caps = session.bootstrap?.capabilities;
    if (caps == null) return false;
    return switch (resource) {
      ClinicalFormResource.patient =>
        id == null ? caps.patientCreate : caps.patientEdit,
      ClinicalFormResource.registrationLink ||
      ClinicalFormResource.clinicalDelivery => false,
      ClinicalFormResource.invoiceAction =>
        invoiceActionScope != null &&
            id == invoiceActionScope!.invoiceId &&
            caps.allows(
              invoiceActionScope!.sending
                  ? 'invoice_send'
                  : 'invoice_action_${invoiceActionScope!.action}',
            ),
      ClinicalFormResource.workspace =>
        workspaceScope != null &&
            id == workspaceScope!.recordId &&
            caps.allows(
              'workspace_${workspaceScope!.family}_${workspaceScope!.feature}',
            ),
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
      ClinicalFormResource.appointmentAuxiliary =>
        appointmentAuxiliaryScope != null &&
            caps.allows('agenda_quick_${appointmentAuxiliaryScope!.kind}') &&
            (appointmentAuxiliaryScope!.appointmentId == null
                ? caps.agendaCreate
                : caps.agendaEdit),
      ClinicalFormResource.linkedControlCreate =>
        linkedCreateScope != null &&
            id == linkedCreateScope!.appointmentId &&
            caps.allows('linked_control_write_${linkedCreateScope!.kind}'),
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
    savedSelection = null;
    linkedSave = null;
    reviewResult = null;
    workspaceResult = null;
    copying = copied = false;
    _reviewNotice = null;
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
    if (!current || saving || ambiguous || workspaceResult != null) return;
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
        linkedCreateScope: linkedCreateScope,
        appointmentAuxiliaryScope: appointmentAuxiliaryScope,
        appointmentScope: appointmentScope,
        stockScope: stockScope,
        workspaceScope: workspaceScope,
        invoiceActionScope: invoiceActionScope,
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
        if (workspaceScope?.recipeTemplate != true) {
          values['manuales'] = form.recipe!.manualIds;
        }
      }
      if (form.purchase != null) values['lines'] = form.purchase!.lines;
      if (form.appointment?.detailsEnabled == true) {
        values['appointment_details'] = form.appointment!.initialDetails;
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
    if (name == 'appointment_details' &&
        definition?.appointment?.detailsEnabled == true) {
      return true;
    }
    if (name == 'lines' && definition?.purchase != null) return true;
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
                resource == ClinicalFormResource.invoiceAction ||
                workspaceScope?.recipeTemplate == true ||
                resource == ClinicalFormResource.stockOperation ||
                _changedNames.contains(entry.key)),
      ),
    ).map(
      (key, value) => MapEntry(
        key,
        value is ClinicalRelationOption
            ? value.id
            : value is List<ClinicalAppointmentDetailItem>
            ? List.unmodifiable(
                value.map((item) => Map.unmodifiable(item.toJson())),
              )
            : value is List<ClinicalPurchaseLine>
            ? List.unmodifiable(
                value.map((line) => Map.unmodifiable(line.toJson())),
              )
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
    if ({
          ClinicalFormResource.invoiceAction,
          ClinicalFormResource.appointmentAuxiliary,
          ClinicalFormResource.linkedControlCreate,
        }.contains(resource) &&
        (ambiguous || session.saveWarning != null)) {
      return;
    }
    if (!ambiguous && requiresSubmitConfirmation && !confirmationAccepted) {
      return;
    }
    if (!current ||
        saving ||
        loading ||
        needsReload ||
        definition == null ||
        workspaceResult != null ||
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
    _saveIntent = session.beginNativeSave(
      resource,
      intent: _saveIntent,
      sourceScoped:
          workspaceScope?.sourceScoped == true ||
          {
            ClinicalFormResource.appointmentAuxiliary,
            ClinicalFormResource.linkedControlCreate,
          }.contains(resource),
    );
    saving = true;
    failure = null;
    fieldErrors = const {};
    nonFieldErrors = const [];
    notifyListeners();
    try {
      final linkedResult = resource == ClinicalFormResource.linkedControlSession
          ? await session.api.saveLinkedControlForm(form, _frozen!)
          : resource == ClinicalFormResource.linkedControlCreate
          ? await session.api.createLinkedControlForm(form, _frozen!)
          : null;
      final genericResult = linkedResult == null
          ? await session.api.saveFormResult(form, _frozen!, files: uploads)
          : null;
      final result = linkedResult?.id ?? genericResult!.id;
      if (!current || request != _request) return;
      final deliveryUnknown = genericResult?.invoiceDeliveryStatus == 'unknown';
      session.finishNativeSave(_saveIntent!, confirmed: !deliveryUnknown);
      if (!current || request != _request) return;
      if (linkedResult?.draftSaved == true) {
        linkedSave = ClinicalLinkedControlSave(
          id: linkedResult!.id,
          outcome: linkedResult.outcome,
          finalized: linkedResult.finalized,
          errorsNeedReload: linkedResult.errorsNeedReload,
          linkedControl: linkedResult.linkedControl,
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
      if (genericResult?.requiresAcknowledgment == true) {
        workspaceResult = genericResult;
        saving = false;
        ambiguous = deliveryUnknown;
        notifyListeners();
        return;
      }
      if (genericResult?.requiresReview == true) {
        reviewResult = genericResult;
        saving = false;
        ambiguous = false;
        _reviewNotice = session.markAdministrativeReview();
        notifyListeners();
        return;
      }
      savedId = result;
      savedSelection = genericResult?.selected;
      saving = false;
      ambiguous = false;
      notifyListeners();
    } catch (error) {
      if (current && request == _request) _error(error);
    }
  }

  void acknowledgeReviewResult() {
    final result = reviewResult;
    if (!current || result == null || saving) return;
    final notice = _reviewNotice;
    if (notice != null) session.acknowledgeAdministrativeReview(notice);
    reviewResult = null;
    _reviewNotice = null;
    savedId = result.id;
    savedSelection = result.selected;
    notifyListeners();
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
      if (definition?.purchase != null) names.add('lines');
      if (definition?.appointment?.detailsEnabled == true) {
        names.add('appointment_details');
      }
      final offeredErrors = safe.fieldErrors.map(
        (key, value) => MapEntry(
          key == 'detalles_agenda' && definition?.appointment != null
              ? 'appointment_details'
              : key,
          value,
        ),
      );
      fieldErrors = Map.unmodifiable(
        Map<String, List<String>>.fromEntries(
          offeredErrors.entries.where((entry) => names.contains(entry.key)),
        ),
      );
      nonFieldErrors = [
        ...safe.nonFieldErrors,
        if (offeredErrors.keys.any((name) => !names.contains(name))) 'No se pudo validar un dato no editable. Volvé a cargar el formulario o revisalo en el sistema.',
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
