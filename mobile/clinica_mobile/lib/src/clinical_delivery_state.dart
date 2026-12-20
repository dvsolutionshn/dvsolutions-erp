import 'package:flutter/foundation.dart';

import 'clinical_api.dart';
import 'clinical_delivery_models.dart';
import 'clinical_form_models.dart';
import 'clinical_registration_state.dart'
    show RegistrationClipboard, SystemRegistrationClipboard;
import 'clinical_state.dart';

/// One explicit delivery intent. A POST is never repeated by this controller.
class ClinicalDeliveryController extends ChangeNotifier {
  ClinicalDeliveryController(
    this.session,
    this.scope, {
    this._transientInput,
    this.clipboard = const SystemRegistrationClipboard(),
  }) {
    _generation = session.generation;
    session.addListener(_onSession);
  }
  final ClinicalSessionController session;
  final ClinicalDeliveryScope scope;
  final RegistrationClipboard clipboard;
  late final int _generation;
  final ClinicalDeliveryTransientInput? _transientInput;
  int _request = 0;
  int? _intent;
  bool _disposed = false, _attempted = false;
  bool loading = false, sending = false, copying = false, copied = false;
  bool ambiguous = false, blocked = false;
  bool needsPreview = false;
  final recipientValues = <String, String>{};
  ClinicalDeliveryDefinition? definition;
  ClinicalDeliveryReceipt? result;
  ClinicalFailure? failure;

  bool get current =>
      !_disposed && session.ready && session.generation == _generation;
  bool get busy => loading || sending || copying;
  bool get attempted => _attempted;
  bool get canSend =>
      current &&
      !busy &&
      !blocked &&
      !_attempted &&
      !ambiguous &&
      !needsPreview &&
      definition != null &&
      result == null &&
      (scope.kind != 'preconsultation' ||
          _transientInput?.preconsultationUrl != null) &&
      session.saveWarning == null;
  bool get canCopy =>
      current &&
      !busy &&
      result?.status == 'prepared' &&
      result?.preparedText != null;

  void _clear() {
    definition = null;
    result = null;
    failure = null;
    _transientInput?.clear();
    recipientValues.clear();
    loading = sending = copying = copied = false;
  }

  void _onSession() {
    if (!current) {
      _request++;
      _clear();
      if (!_disposed) notifyListeners();
    }
  }

  Future<void> load() async {
    if (!current || busy || _attempted || blocked || result != null) return;
    if (session.saveWarning != null) {
      failure = const ClinicalFailure('save_verification_required');
      blocked = true;
      notifyListeners();
      return;
    }
    final ticket = ++_request;
    loading = true;
    failure = null;
    definition = null;
    notifyListeners();
    try {
      final value = await session.api.deliveryForm(scope);
      if (!current || ticket != _request) return;
      definition = value;
      recipientValues
        ..clear()
        ..addEntries(
          value.recipientFields.map(
            (field) => MapEntry(field.name, field.value),
          ),
        );
      needsPreview = value.requiresPreview;
      loading = false;
      notifyListeners();
    } catch (error) {
      if (current && ticket == _request) _error(error, afterPost: false);
    }
  }

  void changeRecipient(String name, String value) {
    if (!current ||
        busy ||
        _attempted ||
        blocked ||
        definition == null ||
        !definition!.recipientFields.any((field) => field.name == name)) {
      return;
    }
    recipientValues[name] = value;
    needsPreview = true;
    failure = null;
    notifyListeners();
  }

  Future<void> previewRecipient() async {
    if (!current ||
        busy ||
        _attempted ||
        blocked ||
        !needsPreview ||
        definition == null ||
        session.saveWarning != null) {
      return;
    }
    final ticket = ++_request;
    loading = true;
    failure = null;
    notifyListeners();
    try {
      final value = await session.api.previewClinicalDelivery(
        scope,
        Map.unmodifiable(recipientValues),
      );
      if (!current || ticket != _request) return;
      definition = value;
      needsPreview = false;
      loading = false;
      notifyListeners();
    } catch (error) {
      if (current && ticket == _request) _error(error, afterPost: false);
    }
  }

  Future<void> send({required bool confirmationAccepted}) async {
    if (!confirmationAccepted || !canSend) return;
    final form = definition!, ticket = ++_request;
    _attempted = true;
    _intent = session.beginNativeSave(ClinicalFormResource.clinicalDelivery);
    sending = true;
    failure = null;
    notifyListeners();
    try {
      final value = await session.api.sendClinicalDelivery(
        form,
        recipientValues: Map.unmodifiable(recipientValues),
        preconsultationUrl: _transientInput?.preconsultationUrl,
      );
      if (!current || ticket != _request) return;
      session.finishNativeSave(_intent!, confirmed: !value.uncertain);
      if (!current || ticket != _request) return;
      result = value;
      // Keep only the bounded display projection for the explicit receipt.
      definition = _displayOnly(form);
      recipientValues.clear();
      _transientInput?.clear();
      sending = false;
      ambiguous = value.uncertain;
      blocked = true;
      notifyListeners();
    } catch (error) {
      if (current && ticket == _request) _error(error, afterPost: true);
    }
  }

  ClinicalDeliveryDefinition _displayOnly(ClinicalDeliveryDefinition form) =>
      ClinicalDeliveryDefinition(
        scope: form.scope,
        title: form.title,
        revision: '',
        submissionKey: '',
        patientName: form.patientName,
        recipient: form.recipient,
        recipientMasked: form.recipientMasked,
        documents: form.documents,
        submitLabel: form.submitLabel,
        confirmation: form.confirmation,
        warning: form.warning,
      );

  Future<void> refreshStatus() async {
    if (!current || busy || !_attempted || definition == null) return;
    final display = definition!, ticket = ++_request;
    loading = true;
    failure = null;
    notifyListeners();
    try {
      final value = await session.api.clinicalDeliveryStatus(display);
      if (!current || ticket != _request) return;
      // A read never verifies away an earlier unknown technical outcome.
      ambiguous = ambiguous || value.uncertain;
      result = value;
      loading = false;
      notifyListeners();
    } catch (error) {
      if (current && ticket == _request) _error(error, afterPost: false);
    }
  }

  Future<bool> copy() async {
    if (!canCopy) return false;
    final value = result!, ticket = _request;
    copying = true;
    copied = false;
    failure = null;
    notifyListeners();
    try {
      await clipboard.copy(value.preparedText!);
      if (!current || ticket != _request || !identical(value, result)) {
        return false;
      }
      copied = true;
      return true;
    } catch (_) {
      if (current && ticket == _request && identical(value, result)) {
        failure = const ClinicalFailure('clipboard_unavailable');
      }
      return false;
    } finally {
      if (current && ticket == _request && identical(value, result)) {
        copying = false;
        notifyListeners();
      }
    }
  }

  void _error(Object error, {required bool afterPost}) {
    final safe = error is ClinicalFailure
        ? error
        : const ClinicalFailure('network_unavailable');
    final uncertain =
        afterPost &&
        (safe.status == 0 ||
            safe.code == 'invalid_response' ||
            safe.code == 'delivery_unknown' ||
            safe.status >= 500 &&
                !{
                  'native_writes_disabled',
                  'writes_disabled',
                  'mutation_disabled',
                }.contains(safe.code));
    if (afterPost && _intent != null) {
      session.finishNativeSave(_intent!, confirmed: !uncertain);
    }
    if (afterPost) _transientInput?.clear();
    loading = sending = false;
    failure = safe;
    ambiguous = ambiguous || uncertain;
    blocked =
        blocked ||
        afterPost ||
        {
          'delivery_unknown',
          'delivery_sent',
          'delivery_capacity',
        }.contains(safe.code);
    if (afterPost && definition != null) {
      definition = _displayOnly(definition!);
      recipientValues.clear();
    }
    if (safe.endsSession) {
      session.invalidate(safe);
      return;
    }
    if (safe.code.startsWith('source_')) {
      session.invalidateSource(safe);
      return;
    }
    notifyListeners();
  }

  @override
  void dispose() {
    if (sending && _intent != null) {
      session.finishNativeSave(_intent!, confirmed: false);
    }
    _disposed = true;
    _request++;
    session.removeListener(_onSession);
    _clear();
    super.dispose();
  }
}
