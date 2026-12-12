import 'package:flutter/foundation.dart';
import 'package:flutter/services.dart';

import 'clinical_api.dart';
import 'clinical_form_models.dart';
import 'clinical_registration_models.dart';
import 'clinical_state.dart';

abstract interface class RegistrationClipboard {
  Future<void> copy(String value);
}

class SystemRegistrationClipboard implements RegistrationClipboard {
  const SystemRegistrationClipboard();
  @override
  Future<void> copy(String value) =>
      Clipboard.setData(ClipboardData(text: value));
}

/// A single explicit generation intent. No URL, nonce or token is persisted.
class ClinicalRegistrationController extends ChangeNotifier {
  ClinicalRegistrationController(
    this.session, {
    this.clipboard = const SystemRegistrationClipboard(),
  }) {
    _generation = session.generation;
    session.addListener(_onSession);
  }
  final ClinicalSessionController session;
  final RegistrationClipboard clipboard;
  late final int _generation;
  int _request = 0;
  int? _intent;
  bool _disposed = false;
  ClinicalFormDefinition? definition;
  ClinicalRegistrationLink? result;
  ClinicalFailure? failure;
  bool loading = false, saving = false, copying = false, copied = false;
  bool ambiguous = false, needsReload = false;
  bool get permitted =>
      session.bootstrap?.capabilities.allows('patient_registration_link') ==
      true;
  bool get current =>
      !_disposed &&
      session.ready &&
      session.generation == _generation &&
      permitted;
  bool get busy => loading || saving || copying;
  bool get canCopy =>
      current &&
      !busy &&
      result?.tokenAvailable == true &&
      result?.url != null &&
      result!.expiresAt.isAfter(session.api.now().toUtc());

  void _clear() {
    definition = null;
    result = null;
    failure = null;
    copied = false;
    loading = saving = copying = false;
  }

  void _onSession() {
    if (!current) {
      _request++;
      _clear();
      ambiguous = false;
      if (!_disposed) notifyListeners();
    }
  }

  Future<void> generateAndCopy() async {
    if (!current || busy || ambiguous || result != null || needsReload) return;
    if (session.saveWarning?.resource ==
            ClinicalFormResource.registrationLink &&
        _intent == null) {
      failure = const ClinicalFailure('save_verification_required');
      notifyListeners();
      return;
    }
    final ticket = ++_request;
    definition = null;
    failure = null;
    loading = true;
    notifyListeners();
    try {
      final form = await session.api.formDefinition(
        ClinicalFormResource.registrationLink,
      );
      if (!current || ticket != _request) return;
      definition = form;
      loading = false;
      await _submit();
    } catch (error) {
      if (current && ticket == _request) _error(error);
    }
  }

  Future<void> verifySameIntent() async {
    if (!current ||
        busy ||
        !ambiguous ||
        needsReload ||
        definition == null ||
        result != null) {
      return;
    }
    await _submit();
  }

  Future<void> _submit() async {
    if (!current || busy || definition == null || result != null) return;
    final ticket = ++_request, form = definition!;
    _intent = session.beginNativeSave(
      ClinicalFormResource.registrationLink,
      intent: _intent,
    );
    saving = true;
    failure = null;
    notifyListeners();
    try {
      final created = await session.api.createRegistrationLink(form);
      if (!current || ticket != _request) return;
      session.finishNativeSave(_intent!, confirmed: true);
      if (!current || ticket != _request) return;
      result = created;
      definition = null;
      saving = false;
      ambiguous = false;
      needsReload = false;
      notifyListeners();
      if (created.tokenAvailable) await copy();
    } catch (error) {
      if (current && ticket == _request) _error(error);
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
      await clipboard.copy(value.url!);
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

  Future<void> generateAnother({bool confirmed = false}) async {
    if (!confirmed || !current || busy || (result == null && !needsReload)) {
      return;
    }
    _request++;
    _clear();
    if (session.saveWarning?.resource ==
            ClinicalFormResource.registrationLink &&
        session.saveWarning?.intent == _intent) {
      session.acknowledgeSaveWarning();
    }
    _intent = null;
    ambiguous = false;
    needsReload = false;
    await generateAndCopy();
  }

  void _error(Object error) {
    final safe = error is ClinicalFailure
        ? error
        : const ClinicalFailure('network_unavailable');
    final unknown =
        saving &&
        (safe.code == 'network_unavailable' ||
            safe.code == 'invalid_response' ||
            (ambiguous && {401, 403, 409}.contains(safe.status)) ||
            (safe.status >= 500 &&
                !{
                  'native_writes_disabled',
                  'writes_disabled',
                  'mutation_disabled',
                }.contains(safe.code)));
    if (saving && _intent != null) {
      session.finishNativeSave(_intent!, confirmed: !unknown);
    }
    loading = saving = false;
    failure = safe;
    ambiguous = unknown;
    needsReload =
        safe.status == 409 ||
        {
          'native_writes_disabled',
          'writes_disabled',
          'mutation_disabled',
        }.contains(safe.code);
    if (safe.endsSession) {
      session.invalidate(safe);
      return;
    }
    if (!_disposed) notifyListeners();
  }

  @override
  void dispose() {
    _disposed = true;
    _request++;
    session.removeListener(_onSession);
    _clear();
    super.dispose();
  }
}
