import 'dart:async';

import 'package:flutter/foundation.dart';

import 'clinical_api.dart';
import 'models.dart';
import 'clinical_form_models.dart';

/// Non-PHI reminder only. No payload, patient identifier or credential.
class ClinicalSaveWarning {
  const ClinicalSaveWarning(this.intent, this.companySlug, this.resource);
  final int intent;
  final String companySlug;
  final ClinicalFormResource resource;
}

enum ClinicalSessionPhase { signedOut, signingIn, bootstrapping, ready }

/// Credentials and clinical records are never placed in preferences or routes.
class ClinicalSessionController extends ChangeNotifier {
  ClinicalSessionController(this.api) {
    final now = api.now();
    selectedDate = DateTime(now.year, now.month, now.day);
  }
  final ClinicalApiClient api;
  // Calendar preference only, retained while PHI is discarded on suspension.
  late DateTime selectedDate;
  ClinicSection selectedSection = ClinicSection.home;
  ClinicalSessionPhase phase = ClinicalSessionPhase.signedOut;
  ClinicalBootstrap? bootstrap;
  ClinicalFailure? failure;
  String selectedCompany = 'hospital_mia';
  int generation = 0;
  int sourceGeneration = 0;
  ClinicalFailure? sourceFailure;
  ClinicalSaveWarning? saveWarning;
  ClinicalSaveWarning? _pendingSave;
  int _nextSaveIntent = 0;

  int beginNativeSave(ClinicalFormResource resource, {int? intent}) {
    final key = intent ?? ++_nextSaveIntent;
    _pendingSave = ClinicalSaveWarning(key, api.company!.slug, resource);
    return key;
  }

  void finishNativeSave(int intent, {required bool confirmed}) {
    final pending = _pendingSave;
    if (pending == null || pending.intent != intent) return;
    _pendingSave = null;
    if (!confirmed) {
      saveWarning = pending;
    } else if (saveWarning?.intent == intent) {
      saveWarning = null;
    }
    if (!_disposed) notifyListeners();
  }

  void acknowledgeSaveWarning() {
    saveWarning = null;
    if (!_disposed) notifyListeners();
  }

  void _interruptNativeSave() {
    if (_pendingSave != null) {
      saveWarning = _pendingSave;
      _pendingSave = null;
    }
  }

  bool _disposed = false;
  Timer? _expiry;
  bool suspended = false;
  bool get ready =>
      phase == ClinicalSessionPhase.ready && bootstrap != null && !suspended;
  bool get busy =>
      phase == ClinicalSessionPhase.signingIn ||
      phase == ClinicalSessionPhase.bootstrapping;

  Future<void> login({
    required String username,
    required String password,
    String deviceCode = '',
    String deviceName = 'App clínica nativa',
  }) async {
    if (busy) return;
    final attempt = ++generation;
    api.clearSession();
    suspended = false;
    _expiry?.cancel();
    bootstrap = null;
    failure = null;
    sourceFailure = null;
    phase = ClinicalSessionPhase.signingIn;
    notifyListeners();
    try {
      final grant = await api.login(
        company: selectedCompany,
        username: username,
        password: password,
        deviceCode: deviceCode,
        deviceName: deviceName,
        isCurrent: () => !_disposed && generation == attempt,
      );
      if (_disposed || generation != attempt) {
        unawaited(api.revokeGrant(grant));
        return;
      }
      api.activate(grant);
      phase = ClinicalSessionPhase.bootstrapping;
      notifyListeners();
      final response = await api.bootstrap();
      if (_disposed || generation != attempt) return;
      bootstrap = response;
      phase = ClinicalSessionPhase.ready;
      final remaining = grant.expiresAt.difference(api.now().toUtc());
      if (remaining <= Duration.zero) {
        invalidate(const ClinicalFailure('session_expired', status: 401));
        return;
      }
      _expiry = Timer(
        remaining,
        () => invalidate(const ClinicalFailure('session_expired', status: 401)),
      );
      notifyListeners();
    } catch (error) {
      if (_disposed || generation != attempt) return;
      invalidate(
        error is ClinicalFailure
            ? error
            : const ClinicalFailure('network_unavailable'),
      );
    }
  }

  void invalidate(ClinicalFailure? error) {
    _interruptNativeSave();
    generation++;
    _expiry?.cancel();
    bootstrap = null;
    suspended = false;
    failure = error;
    phase = ClinicalSessionPhase.signedOut;
    unawaited(api.logout());
    if (!_disposed) notifyListeners();
  }

  void logout() => invalidate(null);

  void invalidateSource(ClinicalFailure failure) {
    if (_pendingSave?.resource == ClinicalFormResource.appointment) {
      _interruptNativeSave();
    }
    sourceGeneration++;
    sourceFailure = failure;
    api.clearSourceContext();
    if (!_disposed) notifyListeners();
  }

  void suspend() {
    _interruptNativeSave();
    if (busy) {
      invalidate(const ClinicalFailure('cancelled'));
      return;
    }
    if (phase != ClinicalSessionPhase.ready) return;
    suspended = true;
    generation++;
    notifyListeners();
  }

  void changeCompany(ClinicCompany company) {
    if (!ready ||
        !bootstrap!.companies.any((item) => item.slug == company.slug)) {
      return;
    }
    selectedCompany = company.slug;
    // Never retarget a bearer token or retain/replay a password.
    invalidate(null);
  }

  Future<void> refreshAuthorization() async {
    if (phase != ClinicalSessionPhase.ready || !api.hasSession) return;
    final attempt = generation;
    try {
      final response = await api.bootstrap();
      if (!_disposed && generation == attempt) {
        generation++;
        bootstrap = response;
        suspended = false;
        notifyListeners();
      }
    } catch (error) {
      if (!_disposed && generation == attempt) {
        invalidate(
          error is ClinicalFailure
              ? error
              : const ClinicalFailure('network_unavailable'),
        );
      }
    }
  }

  @override
  void dispose() {
    _interruptNativeSave();
    _disposed = true;
    generation++;
    _expiry?.cancel();
    api.clearSession();
    bootstrap = null;
    super.dispose();
  }
}

typedef ClinicalPageLoader<T> = Future<ClinicalPage<T>> Function(
  String query,
  String date,
  String period,
  int page,
);

/// One bounded page in memory. Stale responses cannot repaint a new scope.
class ClinicalReadController<T> extends ChangeNotifier {
  ClinicalReadController(
    this.session,
    this.loader, {
    this.sourceScoped = false,
  }) {
    _scope = session.generation;
    _sourceScope = session.sourceGeneration;
    session.addListener(_onSession);
  }
  final ClinicalSessionController session;
  final ClinicalPageLoader<T> loader;
  final bool sourceScoped;
  ClinicalPage<T>? data;
  ClinicalFailure? failure;
  bool loading = false;
  String query = '';
  String date = clinicDate(DateTime.now());
  String period = 'all';
  int _request = 0;
  late int _scope;
  late int _sourceScope;
  bool _disposed = false;
  Timer? _debounce;

  void _onSession() {
    final scopeChanged = session.generation != _scope;
    if (scopeChanged ||
        !session.ready ||
        (sourceScoped && session.sourceGeneration != _sourceScope)) {
      _scope = session.generation;
      _sourceScope = session.sourceGeneration;
      _request++;
      _debounce?.cancel();
      data = null;
      if (!session.ready || scopeChanged) {
        query = '';
        period = 'all';
      }
      failure = sourceScoped ? session.sourceFailure : null;
      loading = false;
      if (!_disposed) notifyListeners();
    }
  }

  void search(String value) {
    query = value;
    _schedule(1, debounce: true);
  }

  void selectDate(DateTime value) {
    date = clinicDate(value);
    _schedule(1);
  }

  void selectPeriod(String value) {
    period = value;
    _schedule(1);
  }

  void refresh() => _schedule(1);
  void clear() {
    _request++;
    _debounce?.cancel();
    data = null;
    failure = null;
    loading = false;
    if (!_disposed) notifyListeners();
  }

  void nextPage() {
    if (!loading && data?.nextPage != null) _schedule(data!.nextPage!);
  }

  void previousPage() {
    if (!loading && data != null && data!.page > 1) _schedule(data!.page - 1);
  }

  void _schedule(int page, {bool debounce = false}) {
    _debounce?.cancel();
    final ticket = ++_request,
        scope = session.generation,
        sourceScope = session.sourceGeneration;
    data = null;
    failure = null;
    loading = session.ready;
    notifyListeners();
    if (!session.ready) return;
    final q = query, day = date, selectedPeriod = period;
    Future<void> execute() async {
      if (_disposed ||
          ticket != _request ||
          scope != session.generation ||
          !session.ready ||
          (sourceScoped && sourceScope != session.sourceGeneration)) {
        return;
      }
      try {
        final result = await loader(q, day, selectedPeriod, page);
        if (_disposed ||
            ticket != _request ||
            scope != session.generation ||
            !session.ready ||
            (sourceScoped && sourceScope != session.sourceGeneration)) {
          return;
        }
        data = result;
        loading = false;
        notifyListeners();
      } catch (error) {
        if (_disposed ||
            ticket != _request ||
            scope != session.generation ||
            (sourceScoped && sourceScope != session.sourceGeneration)) {
          return;
        }
        final safe = error is ClinicalFailure
            ? error
            : const ClinicalFailure('network_unavailable');
        data = null;
        failure = safe;
        loading = false;
        if (safe.endsSession) {
          session.invalidate(safe);
          return;
        }
        if (safe.code.startsWith('source_')) {
          session.invalidateSource(safe);
          if (!sourceScoped && !_disposed) notifyListeners();
          return;
        }
        notifyListeners();
      }
    }

    if (debounce) {
      _debounce = Timer(const Duration(milliseconds: 300), execute);
    } else {
      unawaited(execute());
    }
  }

  @override
  void dispose() {
    _disposed = true;
    _request++;
    _debounce?.cancel();
    session.removeListener(_onSession);
    data = null;
    query = '';
    super.dispose();
  }
}
