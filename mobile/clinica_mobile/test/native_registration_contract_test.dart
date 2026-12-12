// Actual synthetic HTTP envelopes. URLs contain an inert token, never a secret.
import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:clinica_mobile/src/clinical_api.dart';
import 'package:clinica_mobile/src/clinical_form_models.dart';
import 'package:clinica_mobile/src/clinical_registration_state.dart';
import 'package:clinica_mobile/src/clinical_state.dart';
import 'package:clinica_mobile/src/models.dart';
import 'package:flutter_test/flutter_test.dart';

import 'native_workflow_contract_test.dart' as workflows;

Map<String, dynamic> readRegistrationCorpus() => jsonDecode(
  utf8.decode(
    gzip.decode(
      base64Decode(
        File(
          'test/fixtures/backend_synthetic_registration_contract.json.gz.b64',
        ).readAsStringSync().trim(),
      ),
    ),
  ),
) as Map<String, dynamic>;

class RegistrationCorpusTransport extends workflows.WorkflowCorpusTransport {
  RegistrationCorpusTransport(
    super.company,
    super.vector, {
    super.allowWrites = false,
    super.responseOverride,
  });
  int generatedResponses = 0;

  @override
  Future<ClinicalResponse> send(ClinicalRequest request) async {
    if (!request.uri.path.contains('/patients/registration-link/')) {
      return super.send(request);
    }
    requests.add(request);
    if (request.method == 'POST' && !allowWrites) {
      throw StateError('Registration renderer never performs clinical writes');
    }
    final custom = await responseOverride?.call(request);
    if (custom != null) return custom;
    if (request.method == 'GET' && request.uri.path.endsWith('/form/')) {
      return response(vector['form']);
    }
    if (request.method == 'POST' &&
        request.uri.path.endsWith('/registration-link/')) {
      return response(
        vector[generatedResponses++ == 0 ? 'generated' : 'replay'],
      );
    }
    throw StateError('Unexpected synthetic registration route');
  }
}

Future<ClinicalSessionController> registrationCorpusSession(
  String company,
  RegistrationCorpusTransport transport,
) => workflows.workflowCorpusSession(company, transport);

class RegistrationMemoryClipboard implements RegistrationClipboard {
  final values = <String>[];
  int attempts = 0;
  bool fail = false;
  @override
  Future<void> copy(String value) async {
    attempts++;
    if (fail) throw StateError('Synthetic clipboard unavailable');
    values.add(value);
  }
}

Map<String, dynamic> _copy(dynamic value) =>
    jsonDecode(jsonEncode(value)) as Map<String, dynamic>;
Iterable<ClinicalRequest> _writes(RegistrationCorpusTransport transport) =>
    transport.requests.where(
      (request) =>
          request.method == 'POST' &&
          request.uri.path.endsWith('/registration-link/'),
    );
Iterable<ClinicalRequest> _forms(RegistrationCorpusTransport transport) =>
    transport.requests.where(
      (request) => request.uri.path.endsWith('/registration-link/form/'),
    );

bool _generation(ClinicalRequest request) =>
    request.method == 'POST' &&
    request.uri.path.endsWith('/registration-link/');

void main() {
  final corpus = readRegistrationCorpus();
  for (final company in clinicCompanies) {
    test('wire de generación y recibo sin secreto ${company.slug}', () async {
      final vector = corpus[company.slug] as Map<String, dynamic>;
      final transport = RegistrationCorpusTransport(
        company.slug,
        vector,
        allowWrites: true,
      );
      final session = await registrationCorpusSession(company.slug, transport);
      addTearDown(session.dispose);
      expect(
        session.bootstrap!.capabilities.allows('patient_registration_link'),
        true,
      );
      final form = await session.api.formDefinition(
        ClinicalFormResource.registrationLink,
      );
      expect(form.id, isNull);
      expect(form.sections, isEmpty);
      final created = await session.api.createRegistrationLink(form);
      expect(created.tokenAvailable, true);
      expect(
        created.url,
        startsWith('https://clinic.example.test/formularios/clinica/nuevo/'),
      );
      expect(created.expiresAt, DateTime.utc(2026, 12, 17, 12));
      final replay = await session.api.createRegistrationLink(form);
      expect(replay.id, created.id);
      expect(replay.tokenAvailable, false);
      expect(replay.url, isNull);
      expect(_writes(transport), hasLength(2));
      expect(_writes(transport).first.body, _writes(transport).last.body);
      final body =
          jsonDecode(_writes(transport).first.body!) as Map<String, dynamic>;
      expect(body.keys.toSet(), {'fields', 'revision', 'submission_key'});
      expect(body['fields'], isEmpty);
      expect(
        transport.requests.any(
          (request) => request.uri.path.startsWith('/formularios/'),
        ),
        false,
      );
    });
  }

  test('URL sólo admite HTTPS del origen autenticado y ruta pública exacta', () async {
    final inert = 'A' * 43;
    for (final url in [
      'http://clinic.example.test/formularios/clinica/nuevo/$inert/',
      'https://outside.example.test/formularios/clinica/nuevo/$inert/',
      'https://user@clinic.example.test/formularios/clinica/nuevo/$inert/',
      'https://clinic.example.test/formularios/clinica/nuevo/$inert/?token=extra',
      'https://clinic.example.test/formularios/clinica/nuevo/$inert/#extra',
      'https://clinic.example.test/formularios/clinica/preconsulta/$inert/',
      'https://clinic.example.test/formularios/clinica/nuevo/short/',
      'https://clinic.example.test/formularios/clinica/nuevo/%41$inert/',
      'https://clinic.example.test/formularios/clinica/nuevo/$inert/\\bad',
    ]) {
      final vector = _copy(corpus['hospital_mia']);
      vector['generated']['data']['url'] = url;
      final transport = RegistrationCorpusTransport(
        'hospital_mia',
        vector,
        allowWrites: true,
      );
      final session = await registrationCorpusSession(
        'hospital_mia',
        transport,
      );
      addTearDown(session.dispose);
      final form = await session.api.formDefinition(
        ClinicalFormResource.registrationLink,
      );
      await expectLater(
        session.api.createRegistrationLink(form),
        throwsA(isA<ClinicalFailure>()),
      );
      expect(
        transport.requests.every(
          (request) => request.uri.host == 'clinic.example.test',
        ),
        true,
      );
    }
  });

  test(
    'respuesta exige empresa, generación, disponibilidad y fecha coherentes',
    () async {
      for (final key in [
        'company',
        'generated',
        'unavailable_url',
        'available_null',
        'expiry',
      ]) {
        final vector = _copy(corpus['hospital_mia']);
        final data = vector['generated']['data'];
        if (key == 'company') {
          vector['generated']['company']['slug'] = 'medical_spa';
        }
        if (key == 'generated') data['generated'] = false;
        if (key == 'unavailable_url') data['token_available'] = false;
        if (key == 'available_null') data['url'] = null;
        if (key == 'expiry') data['expires_at'] = 'not-a-date';
        final transport = RegistrationCorpusTransport(
          'hospital_mia',
          vector,
          allowWrites: true,
        );
        final session = await registrationCorpusSession(
          'hospital_mia',
          transport,
        );
        addTearDown(session.dispose);
        final form = await session.api.formDefinition(
          ClinicalFormResource.registrationLink,
        );
        await expectLater(
          session.api.createRegistrationLink(form),
          throwsA(isA<ClinicalFailure>()),
          reason: key,
        );
      }
    },
  );

  test(
    'esquema manipulado con campos no genera POST ni usa save genérico',
    () async {
      final vector = _copy(corpus['hospital_mia']);
      final transport = RegistrationCorpusTransport(
        'hospital_mia',
        vector,
        allowWrites: true,
      );
      final session = await registrationCorpusSession(
        'hospital_mia',
        transport,
      );
      addTearDown(session.dispose);
      final form = await session.api.formDefinition(
        ClinicalFormResource.registrationLink,
      );
      await expectLater(
        session.api.saveForm(form, const {}),
        throwsA(isA<ClinicalFailure>()),
      );
      final forged = ClinicalFormDefinition(
        resource: ClinicalFormResource.registrationLink,
        id: '1',
        revision: form.revision,
        submissionKey: form.submissionKey,
        sections: const [],
      );
      await expectLater(
        session.api.createRegistrationLink(forged),
        throwsA(isA<ClinicalFailure>()),
      );
      expect(_writes(transport), isEmpty);
    },
  );

  test('sin permiso de generar no consulta formulario ni copia', () async {
    final vector = _copy(corpus['hospital_mia']);
    vector['bootstrap']['capabilities']['patient_registration_link'] = false;
    vector['bootstrap']['capabilities']['patient_create'] = true;
    final transport = RegistrationCorpusTransport(
      'hospital_mia',
      vector,
      allowWrites: true,
    );
    final session = await registrationCorpusSession('hospital_mia', transport);
    addTearDown(session.dispose);
    final clipboard = RegistrationMemoryClipboard();
    final controller = ClinicalRegistrationController(
      session,
      clipboard: clipboard,
    );
    addTearDown(controller.dispose);
    final before = transport.requests.length;
    await controller.generateAndCopy();
    expect(transport.requests.length, before);
    expect(clipboard.attempts, 0);
  });

  test('generar y copiar explícitamente deduplica doble toque', () async {
    final vector = corpus['hospital_mia'] as Map<String, dynamic>;
    final gate = Completer<ClinicalResponse>();
    final transport = RegistrationCorpusTransport(
      'hospital_mia',
      vector,
      allowWrites: true,
      responseOverride: (request) => _generation(request) ? gate.future : null,
    );
    final session = await registrationCorpusSession('hospital_mia', transport);
    addTearDown(session.dispose);
    final clipboard = RegistrationMemoryClipboard();
    final controller = ClinicalRegistrationController(
      session,
      clipboard: clipboard,
    );
    addTearDown(controller.dispose);
    final generated = controller.generateAndCopy();
    for (var index = 0; index < 20 && _writes(transport).isEmpty; index++) {
      await Future<void>.delayed(Duration.zero);
    }
    await controller.generateAndCopy();
    expect(_forms(transport), hasLength(1));
    expect(_writes(transport), hasLength(1));
    gate.complete(transport.response(vector['generated']));
    await generated;
    expect(controller.copied, true);
    expect(clipboard.values, [vector['generated']['data']['url']]);
    await controller.generateAndCopy();
    expect(_writes(transport), hasLength(1));
    expect(
      transport.requests.any(
        (request) => request.uri.path.startsWith('/formularios/'),
      ),
      false,
    );
  });

  test(
    'respuesta perdida sólo verifica mismo intento y replay no reconstruye URL',
    () async {
      final vector = corpus['hospital_mia'] as Map<String, dynamic>;
      var attempts = 0;
      late RegistrationCorpusTransport transport;
      transport = RegistrationCorpusTransport(
        'hospital_mia',
        vector,
        allowWrites: true,
        responseOverride: (request) {
          if (!_generation(request)) return null;
          if (++attempts == 1) {
            throw const ClinicalFailure('network_unavailable');
          }
          return transport.response(vector['replay']);
        },
      );
      final session = await registrationCorpusSession(
        'hospital_mia',
        transport,
      );
      addTearDown(session.dispose);
      final clipboard = RegistrationMemoryClipboard();
      final controller = ClinicalRegistrationController(
        session,
        clipboard: clipboard,
      );
      addTearDown(controller.dispose);
      await controller.generateAndCopy();
      expect(controller.ambiguous, true);
      await controller.generateAndCopy();
      expect(_writes(transport), hasLength(1));
      await controller.verifySameIntent();
      expect(_writes(transport), hasLength(2));
      expect(_writes(transport).first.body, _writes(transport).last.body);
      expect(_forms(transport), hasLength(1));
      expect(controller.result!.tokenAvailable, false);
      expect(controller.result!.url, isNull);
      expect(controller.canCopy, false);
      expect(clipboard.attempts, 0);
      expect(session.saveWarning, isNull);
    },
  );

  test(
    'fallo de portapapeles sólo reintenta copia sin otra invitación',
    () async {
      final vector = corpus['hospital_mia'] as Map<String, dynamic>;
      final transport = RegistrationCorpusTransport(
        'hospital_mia',
        vector,
        allowWrites: true,
      );
      final session = await registrationCorpusSession(
        'hospital_mia',
        transport,
      );
      addTearDown(session.dispose);
      final clipboard = RegistrationMemoryClipboard()..fail = true;
      final controller = ClinicalRegistrationController(
        session,
        clipboard: clipboard,
      );
      addTearDown(controller.dispose);
      await controller.generateAndCopy();
      expect(controller.failure?.code, 'clipboard_unavailable');
      expect(controller.result!.tokenAvailable, true);
      clipboard.fail = false;
      expect(await controller.copy(), true);
      expect(clipboard.attempts, 2);
      expect(_writes(transport), hasLength(1));
      expect(_forms(transport), hasLength(1));
    },
  );

  test(
    'suspensión o logout durante respuesta no copia ni restaura secreto',
    () async {
      for (final logout in [false, true]) {
        final vector = corpus['hospital_mia'] as Map<String, dynamic>;
        final gate = Completer<ClinicalResponse>();
        final transport = RegistrationCorpusTransport(
          'hospital_mia',
          vector,
          allowWrites: true,
          responseOverride: (request) =>
              _generation(request) ? gate.future : null,
        );
        final session = await registrationCorpusSession(
          'hospital_mia',
          transport,
        );
        addTearDown(session.dispose);
        final clipboard = RegistrationMemoryClipboard();
        final controller = ClinicalRegistrationController(
          session,
          clipboard: clipboard,
        );
        addTearDown(controller.dispose);
        final save = controller.generateAndCopy();
        for (var index = 0; index < 20 && _writes(transport).isEmpty; index++) {
          await Future<void>.delayed(Duration.zero);
        }
        logout ? session.logout() : session.suspend();
        gate.complete(transport.response(vector['generated']));
        await save;
        expect(controller.definition, isNull);
        expect(controller.result, isNull);
        expect(controller.copied, false);
        expect(clipboard.attempts, 0);
        expect(
          session.saveWarning?.resource,
          ClinicalFormResource.registrationLink,
        );
      }
    },
  );

  test(
    'secreto confirmado se borra del estado al perder ámbito seleccionado',
    () async {
      final vector = corpus['hospital_mia'] as Map<String, dynamic>;
      final transport = RegistrationCorpusTransport(
        'hospital_mia',
        vector,
        allowWrites: true,
      );
      final session = await registrationCorpusSession(
        'hospital_mia',
        transport,
      );
      addTearDown(session.dispose);
      final clipboard = RegistrationMemoryClipboard();
      final controller = ClinicalRegistrationController(
        session,
        clipboard: clipboard,
      );
      addTearDown(controller.dispose);
      await controller.generateAndCopy();
      expect(controller.result!.url, isNotNull);
      session.logout();
      expect(controller.result, isNull);
      expect(controller.definition, isNull);
      expect(controller.failure, isNull);
      expect(controller.canCopy, false);
      // Clipboard is the user's explicit export; the app must not overwrite it.
      expect(clipboard.values, hasLength(1));
    },
  );

  test(
    'fallo sólo de Hospital no revoca el enlace propio de Servicios',
    () async {
      final vector = corpus['serviciosmedicos'] as Map<String, dynamic>;
      final transport = RegistrationCorpusTransport(
        'serviciosmedicos',
        vector,
        allowWrites: true,
      );
      final session = await registrationCorpusSession(
        'serviciosmedicos',
        transport,
      );
      addTearDown(session.dispose);
      final controller = ClinicalRegistrationController(
        session,
        clipboard: RegistrationMemoryClipboard(),
      );
      addTearDown(controller.dispose);
      await controller.generateAndCopy();
      final prior = controller.result;
      session.invalidateSource(
        const ClinicalFailure('source_device_revoked', status: 403),
      );
      expect(session.ready, true);
      expect(identical(controller.result, prior), true);
      expect(controller.canCopy, true);
    },
  );

  test(
    'no copia enlaces ya vencidos ni genera reemplazo automáticamente',
    () async {
      final vector = _copy(corpus['hospital_mia']);
      vector['generated']['data']['expires_at'] = '2026-12-09T12:00:00+00:00';
      final transport = RegistrationCorpusTransport(
        'hospital_mia',
        vector,
        allowWrites: true,
      );
      final session = await registrationCorpusSession(
        'hospital_mia',
        transport,
      );
      addTearDown(session.dispose);
      final clipboard = RegistrationMemoryClipboard();
      final controller = ClinicalRegistrationController(
        session,
        clipboard: clipboard,
      );
      addTearDown(controller.dispose);
      await controller.generateAndCopy();
      expect(controller.canCopy, false);
      expect(clipboard.attempts, 0);
      await controller.generateAndCopy();
      expect(_writes(transport), hasLength(1));
    },
  );

  test(
    'otro enlace exige confirmación expresa y un nuevo formulario',
    () async {
      final vector = corpus['hospital_mia'] as Map<String, dynamic>;
      final transport = RegistrationCorpusTransport(
        'hospital_mia',
        vector,
        allowWrites: true,
      );
      final session = await registrationCorpusSession(
        'hospital_mia',
        transport,
      );
      addTearDown(session.dispose);
      final controller = ClinicalRegistrationController(
        session,
        clipboard: RegistrationMemoryClipboard(),
      );
      addTearDown(controller.dispose);
      await controller.generateAndCopy();
      await controller.generateAnother();
      expect(_writes(transport), hasLength(1));
      await controller.generateAnother(confirmed: true);
      expect(_forms(transport), hasLength(2));
      expect(_writes(transport), hasLength(2));
    },
  );
}
