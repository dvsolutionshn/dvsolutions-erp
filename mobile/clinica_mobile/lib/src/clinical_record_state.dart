import 'package:flutter/foundation.dart';

import 'clinical_api.dart';
import 'clinical_state.dart';

/// One private projection in memory, discarded on session/scope invalidation.
class ClinicalScopedRead<T> extends ChangeNotifier {
  ClinicalScopedRead(this.session, this.loader) {
    _scope = session.generation;
    session.addListener(_onSession);
  }
  final ClinicalSessionController session;
  final Future<T> Function() loader;
  late final int _scope;
  int _request = 0;
  bool _disposed = false;
  bool loading = false;
  T? data;
  ClinicalFailure? failure;
  bool get current =>
      !_disposed && session.ready && session.generation == _scope;
  void _onSession() {
    if (!current) {
      _request++;
      data = null;
      failure = null;
      loading = false;
      if (!_disposed) notifyListeners();
    }
  }

  Future<void> load() async {
    if (!current) return;
    final ticket = ++_request;
    data = null;
    failure = null;
    loading = true;
    notifyListeners();
    try {
      final value = await loader();
      if (!current || ticket != _request) return;
      data = value;
      loading = false;
      notifyListeners();
    } catch (error) {
      if (!current || ticket != _request) return;
      final safe = error is ClinicalFailure
          ? error
          : const ClinicalFailure('network_unavailable');
      if (safe.endsSession) {
        session.invalidate(safe);
        return;
      }
      loading = false;
      failure = safe;
      notifyListeners();
    }
  }

  @override
  void dispose() {
    _disposed = true;
    _request++;
    session.removeListener(_onSession);
    data = null;
    failure = null;
    super.dispose();
  }
}
