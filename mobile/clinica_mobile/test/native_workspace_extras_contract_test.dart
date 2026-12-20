// Sanitized Django HTTP corpus; every transport here is in-memory only.
import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:clinica_mobile/src/clinical_api.dart';
import 'package:clinica_mobile/src/clinical_form_models.dart';
import 'package:clinica_mobile/src/clinical_form_state.dart';
import 'package:clinica_mobile/src/clinical_registration_state.dart';
import 'package:clinica_mobile/src/clinical_state.dart';
import 'package:flutter_test/flutter_test.dart';

import 'native_api_client_test.dart' as fixtures;
import 'native_workspace_clinical_contract_test.dart' as clinical;

Map<String, dynamic> readExtrasCorpus() => jsonDecode(
  utf8.decode(
    gzip.decode(
      base64Decode(
        File('test/fixtures/backend_synthetic_extras_contract.json.gz.b64')
            .readAsStringSync()
            .trim(),
      ),
    ),
  ),
) as Map<String, dynamic>;
Map<String, dynamic> copyExtras(dynamic value) =>
    jsonDecode(jsonEncode(value)) as Map<String, dynamic>;

class ExtrasTransport extends clinical.WorkspaceClinicalTransport {
  ExtrasTransport(
    super.company,
    super.vector, {
    super.allowWrites,
    super.responseOverride,
  });
}

Future<ClinicalSessionController> extrasSession(
  String company,
  ExtrasTransport transport,
) async {
  final session = ClinicalSessionController(
    ClinicalApiClient(
      config: ClinicalApiConfig.parse('https://clinic.example', enabled: true),
      transport: transport,
      vault: fixtures.MemoryDeviceVault(),
      now: () => fixtures.testNow,
    ),
  )..selectedCompany = company;
  await session.login(username: 'qa', password: 'synthetic');
  return session;
}

ClinicalWorkspaceScope extrasScope(
  Map<String, dynamic> vector,
  String feature,
) => clinical.clinicalCorpusScope(vector, '${feature}_create');

class ExtrasClipboard implements RegistrationClipboard {
  final values = <String>[];
  bool fail = false;
  Completer<void>? pending;
  @override
  Future<void> copy(String value) async {
    if (fail) throw StateError('Synthetic clipboard failure');
    values.add(value);
    await pending?.future;
  }
}

List<ClinicalRequest> extrasWrites(ExtrasTransport transport) => transport
    .requests
    .where((r) => r.method == 'POST' && r.uri.path.contains('/workspace/'))
    .toList();

void main() {
  final corpus = readExtrasCorpus();
  for (final company in corpus.keys) {
    test(
      'extras actual wire is typed, scoped and read-only until submit $company',
      () async {
        final vector = copyExtras(corpus[company]);
        final transport = ExtrasTransport(company, vector, allowWrites: true);
        final session = await extrasSession(company, transport);
        addTearDown(session.dispose);
        final modules = await session.api.workspaceCatalog();
        for (final feature in ['series', 'preconsultations']) {
          final scope = extrasScope(vector, feature);
          final form = await session.api.formDefinition(
            ClinicalFormResource.workspace,
            workspaceScope: scope,
          );
          expect(form.workspaceScope!.toJson(), scope.toJson());
          expect(scope.sourceScoped, feature == 'series');
          final module = modules.singleWhere(
            (item) => item.key == 'clinical/$feature',
          );
          final page = await session.api.workspaceList(
            module,
            patientId: scope.patientId,
          );
          expect(page.total, vector['lists'][feature]['meta']['total']);
          expect(extrasWrites(transport), isEmpty);
        }
        final series = await session.api.saveFormResult(
          await session.api.formDefinition(
            ClinicalFormResource.workspace,
            workspaceScope: extrasScope(vector, 'series'),
          ),
          {},
        );
        expect(series.outcome, 'series_created');
        expect(series.series!.count, 3);
        expect(
          series.series!.createdIds,
          (vector['saved']['series']['data']['created_ids'] as List).map(
            (id) => '$id',
          ),
        );
        final form = await session.api.formDefinition(
          ClinicalFormResource.workspace,
          workspaceScope: extrasScope(vector, 'preconsultations'),
        );
        final link = await session.api.saveFormResult(form, {
          'tipo': 'general',
        });
        expect(link.preconsultation!.tokenAvailable, isTrue);
        expect(
          link.preconsultation!.url,
          startsWith('https://clinic.example/formularios/clinica/'),
        );
        vector['saved']['preconsultations'] =
            vector['replayed']['preconsultations'];
        final replay = await session.api.saveFormResult(form, {
          'tipo': 'general',
        });
        expect(replay.preconsultation!.tokenAvailable, isFalse);
        expect(replay.preconsultation!.url, isNull);
      },
    );
  }

  test(
    'series result is closed and cannot become a generic successful save',
    () async {
      final vector = copyExtras(corpus['hospital_mia']);
      final transport = ExtrasTransport(
        'hospital_mia',
        vector,
        allowWrites: true,
      );
      final session = await extrasSession('hospital_mia', transport);
      addTearDown(session.dispose);
      final form = await session.api.formDefinition(
        ClinicalFormResource.workspace,
        workspaceScope: extrasScope(vector, 'series'),
      );
      final valid = copyExtras(vector['saved']['series']['data']);
      for (final malformed in <Map<String, dynamic>>[
        {'id': valid['id'], 'saved': true},
        {...valid, 'outcome': 'saved'},
        {
          ...valid,
          'selected': {'id': valid['id'], 'label': 'Otro'},
        },
        {...valid, 'count': 2},
        {...valid, 'count': '3'},
        {
          ...valid,
          'created_ids': [valid['id']],
          'count': 1,
        },
        {...valid, 'created_ids': List.filled(31, valid['id']), 'count': 31},
        {
          ...valid,
          'created_ids': [valid['id'], valid['id'], valid['id']],
        },
        {
          ...valid,
          'created_ids': [0, 2, 3],
        },
        {
          ...valid,
          'created_ids': ['1', '2', '3'],
        },
        {...valid, 'id': 999999},
        {...valid, 'saved': false},
      ]) {
        vector['saved']['series']['data'] = malformed;
        await expectLater(
          session.api.saveFormResult(form, {}),
          throwsA(isA<ClinicalFailure>()),
        );
      }
    },
  );

  test(
    'preconsultation URL only accepts original same-origin one-response path',
    () async {
      final vector = copyExtras(corpus['hospital_mia']);
      final transport = ExtrasTransport(
        'hospital_mia',
        vector,
        allowWrites: true,
      );
      final session = await extrasSession('hospital_mia', transport);
      addTearDown(session.dispose);
      final form = await session.api.formDefinition(
        ClinicalFormResource.workspace,
        workspaceScope: extrasScope(vector, 'preconsultations'),
      );
      final valid = copyExtras(vector['saved']['preconsultations']['data']);
      final token = List.filled(43, 'T').join();
      for (final url in [
        'http://clinic.example/formularios/clinica/$token/',
        'https://foreign.example/formularios/clinica/$token/',
        'https://clinic.example/formularios/clinica/nuevo/$token/',
        'https://clinic.example/formularios/clinica/$token/?a=1',
        'https://clinic.example/formularios/clinica/$token/#x',
        'https://u@clinic.example/formularios/clinica/$token/',
        'https://clinic.example/formularios/clinica/%54$token/',
        'https://clinic.example/formularios/clinica/short/',
        null,
      ]) {
        vector['saved']['preconsultations']['data'] = {...valid, 'url': url};
        await expectLater(
          session.api.saveFormResult(form, {'tipo': 'general'}),
          throwsA(isA<ClinicalFailure>()),
        );
      }
      for (final malformed in [
        {...valid, 'token_available': false},
        {...valid, 'generated': false},
        {...valid, 'expires_at': '2026-12-20T00:00:00'},
        {...valid, 'expires_at': 'never'},
        {...valid, 'unexpected': 'secret'},
        {'id': valid['id'], 'saved': true},
      ]) {
        vector['saved']['preconsultations']['data'] = malformed;
        await expectLater(
          session.api.saveFormResult(form, {'tipo': 'general'}),
          throwsA(isA<ClinicalFailure>()),
        );
      }
    },
  );

  test('special extras scope rejects record, patient, edit and foreign form substitution', () async {
    final vector = copyExtras(corpus['hospital_mia']);
    final transport = ExtrasTransport('hospital_mia', vector);
    final session = await extrasSession('hospital_mia', transport);
    addTearDown(session.dispose);
    for (final scope in [
      const ClinicalWorkspaceScope(
        family: 'clinical',
        feature: 'series',
        action: 'edit',
      ),
      const ClinicalWorkspaceScope(
        family: 'clinical',
        feature: 'series',
        action: 'create',
        patientId: '1',
      ),
      const ClinicalWorkspaceScope(
        family: 'clinical',
        feature: 'series',
        action: 'create',
        recordId: '1',
      ),
      const ClinicalWorkspaceScope(
        family: 'clinical',
        feature: 'preconsultations',
        action: 'create',
      ),
    ]) {
      await expectLater(
        session.api.formDefinition(
          ClinicalFormResource.workspace,
          workspaceScope: scope,
        ),
        throwsA(isA<ClinicalFailure>()),
      );
    }
    expect(extrasWrites(transport), isEmpty);
    final scope = extrasScope(vector, 'preconsultations');
    vector['forms']['preconsultations_create']['data']['scope']['patient_id'] =
        999999;
    await expectLater(
      session.api.formDefinition(
        ClinicalFormResource.workspace,
        workspaceScope: scope,
      ),
      throwsA(isA<ClinicalFailure>()),
    );
  });

  test('result waits for acknowledgment; copy is explicit, retry-safe and RAM only', () async {
    final vector = copyExtras(corpus['medical_spa']);
    final transport = ExtrasTransport('medical_spa', vector, allowWrites: true);
    final session = await extrasSession('medical_spa', transport);
    addTearDown(session.dispose);
    final clipboard = ExtrasClipboard();
    final state = ClinicalFormController(
      session,
      ClinicalFormResource.workspace,
      workspaceScope: extrasScope(vector, 'preconsultations'),
      clipboard: clipboard,
    );
    addTearDown(state.dispose);
    await state.load();
    expect(extrasWrites(transport), isEmpty);
    state.change('tipo', 'general');
    await state.submit(confirmationAccepted: true);
    expect(state.savedId, isNull);
    expect(state.workspaceResult!.preconsultation!.url, isNotNull);
    expect(state.definition, isNull);
    expect(state.values, isEmpty);
    expect(state.editable, isFalse);
    expect(clipboard.values, isEmpty);
    await state.submit(confirmationAccepted: true);
    await state.load();
    expect(extrasWrites(transport).length, 1);
    clipboard.fail = true;
    expect(await state.copyPreconsultation(), isFalse);
    expect(state.workspaceResult, isNotNull);
    clipboard.fail = false;
    expect(await state.copyPreconsultation(), isTrue);
    expect(clipboard.values, hasLength(1));
    expect(state.copied, isTrue);
    state.acknowledgeWorkspaceResult();
    expect(state.workspaceResult, isNull);
    expect(state.savedId, isNotNull);
    expect(extrasWrites(transport).length, 1);
  });

  test('source loss clears only series; suspension clears preconsultation and late copy', () async {
    final vector = copyExtras(corpus['medical_spa']);
    final transport = ExtrasTransport('medical_spa', vector, allowWrites: true);
    final session = await extrasSession('medical_spa', transport);
    addTearDown(session.dispose);
    final clipboard = ExtrasClipboard();
    final series = ClinicalFormController(
      session,
      ClinicalFormResource.workspace,
      workspaceScope: extrasScope(vector, 'series'),
    );
    final preconsultation = ClinicalFormController(
      session,
      ClinicalFormResource.workspace,
      workspaceScope: extrasScope(vector, 'preconsultations'),
      clipboard: clipboard,
    );
    addTearDown(series.dispose);
    addTearDown(preconsultation.dispose);
    await series.load();
    await preconsultation.load();
    await series.submit(confirmationAccepted: true);
    await preconsultation.submit(confirmationAccepted: true);
    session.invalidateSource(
      const ClinicalFailure('source_device_revoked', status: 403),
    );
    expect(series.workspaceResult, isNull);
    expect(preconsultation.workspaceResult, isNotNull);
    clipboard.pending = Completer<void>();
    final copying = preconsultation.copyPreconsultation();
    session.suspend();
    expect(preconsultation.workspaceResult, isNull);
    clipboard.pending!.complete();
    expect(await copying, isFalse);
    expect(preconsultation.copied, isFalse);
    expect(extrasWrites(transport).length, 2);
  });

  test('unknown preconsultation save only replays frozen intent and cannot recover URL', () async {
    final vector = copyExtras(corpus['hospital_mia']);
    var first = true;
    late final ExtrasTransport transport;
    transport = ExtrasTransport(
      'hospital_mia',
      vector,
      allowWrites: true,
      responseOverride: (request) {
        if (request.method == 'POST' &&
            request.uri.path.contains('/workspace/')) {
          if (first) {
            first = false;
            throw StateError('Synthetic lost response');
          }
          return transport.response(vector['replayed']['preconsultations']);
        }
        return null;
      },
    );
    final session = await extrasSession('hospital_mia', transport);
    addTearDown(session.dispose);
    final state = ClinicalFormController(
      session,
      ClinicalFormResource.workspace,
      workspaceScope: extrasScope(vector, 'preconsultations'),
    );
    addTearDown(state.dispose);
    await state.load();
    state.change('tipo', 'general');
    await state.submit(confirmationAccepted: true);
    expect(state.ambiguous, isTrue);
    state.change('tipo', 'forged');
    expect(extrasWrites(transport).length, 1);
    await state.submit(confirmationAccepted: true);
    expect(extrasWrites(transport).map((r) => r.body).toSet(), hasLength(1));
    expect(state.workspaceResult!.preconsultation!.url, isNull);
    expect(state.canCopyPreconsultation, isFalse);
    expect(state.ambiguous, isFalse);
  });

  test('business conflict keeps session; unavailable series keeps conservative unknown outcome', () async {
    for (final scenario in [
      ('preconsultations', 'clinical_history_completed', 409, false),
      ('series', 'series_result_unavailable', 503, true),
    ]) {
      final vector = copyExtras(corpus['hospital_mia']);
      final transport = ExtrasTransport(
        'hospital_mia',
        vector,
        allowWrites: true,
        responseOverride: (request) {
          if (request.method == 'POST' &&
              request.uri.path.contains('/workspace/')) {
            return fixtures.jsonResponse({
              'ok': false,
              'code': scenario.$2,
            }, scenario.$3);
          }
          return null;
        },
      );
      final session = await extrasSession('hospital_mia', transport);
      final state = ClinicalFormController(
        session,
        ClinicalFormResource.workspace,
        workspaceScope: extrasScope(vector, scenario.$1),
      );
      await state.load();
      await state.submit(confirmationAccepted: true);
      expect(session.ready, isTrue);
      expect(state.failure!.code, scenario.$2);
      expect(state.ambiguous, scenario.$4);
      expect(state.workspaceResult, isNull);
      expect(extrasWrites(transport), hasLength(1));
      expect(session.saveWarning != null, scenario.$4);
      state.dispose();
      session.dispose();
    }
  });
}
