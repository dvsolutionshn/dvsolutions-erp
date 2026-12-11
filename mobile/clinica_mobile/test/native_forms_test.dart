import 'dart:async';
import 'dart:convert';

import 'package:clinica_mobile/src/clinical_api.dart';
import 'package:clinica_mobile/src/clinical_form_models.dart';
import 'package:clinica_mobile/src/clinical_form_state.dart';
import 'package:clinica_mobile/src/clinical_state.dart';
import 'package:clinica_mobile/src/models.dart';
import 'package:flutter_test/flutter_test.dart';

import 'native_api_client_test.dart' as fixtures;

Map<String, dynamic> nativeSchema(
  ClinicalFormResource resource, {
  String company = 'hospital_mia',
  String? id,
}) => {
  'ok': true,
  'company': fixtures.testCompany(company),
  'data': {
    'schema_version': 1,
    'resource_id': id == null ? null : int.parse(id),
    'revision': 'a' * 64,
    'submission_key': 'b' * 32,
    'sections': [
      {
        'title': resource == ClinicalFormResource.patient
            ? 'Datos generales'
            : 'Atención',
        'fields': resource == ClinicalFormResource.patient
            ? [
                {
                  'name': 'primer_nombre',
                  'label': 'Primer nombre',
                  'type': 'text',
                  'required': true,
                  'read_only': false,
                  'value': id == null ? '' : 'Nombre anterior',
                  'max_length': 100,
                },
                {
                  'name': 'fecha_nacimiento',
                  'label': 'Fecha de nacimiento',
                  'type': 'date',
                  'required': false,
                  'value': '',
                },
                {
                  'name': 'activo',
                  'label': 'Paciente activo',
                  'type': 'boolean',
                  'required': false,
                  'value': true,
                },
                {
                  'name': 'expediente_codigo',
                  'label': 'Expediente',
                  'type': 'text',
                  'required': false,
                  'read_only': true,
                  'value': 'AUTOMÁTICO',
                },
              ]
            : [
                {
                  'name': 'paciente',
                  'label': 'Paciente',
                  'type': 'relation',
                  'required': true,
                  'value': id == null
                      ? null
                      : {'id': 1, 'label': 'Paciente sintético'},
                  'lookup': {'field': 'paciente'},
                },
                {
                  'name': 'fecha_hora',
                  'label': 'Inicio',
                  'type': 'datetime',
                  'required': true,
                  'value': '2026-12-10T09:00:00',
                },
                {
                  'name': 'duracion_minutos',
                  'label': 'Duración en minutos',
                  'type': 'integer',
                  'required': true,
                  'value': '60',
                },
                {
                  'name': 'virtual',
                  'label': 'Cita virtual',
                  'type': 'boolean',
                  'required': false,
                  'value': true,
                },
                {
                  'name': 'pagada',
                  'label': 'Pagada',
                  'type': 'boolean',
                  'required': false,
                  'value': true,
                },
                {
                  'name': 'cortesia',
                  'label': 'Cortesía',
                  'type': 'boolean',
                  'required': false,
                  'value': false,
                },
              ],
      },
    ],
  },
};

Map<String, dynamic> nativeBootstrap([String company = 'hospital_mia']) =>
    fixtures.testBootstrap(company)
      ..['capabilities'] = {
        'patients_list': true,
        'patient_detail': true,
        'agenda_read': true,
        'patient_create': true,
        'patient_edit': true,
        'agenda_create': true,
        'agenda_edit': true,
      };

fixtures.FakeClinicalTransport nativeTransport({
  String company = 'hospital_mia',
  FutureOr<ClinicalResponse?> Function(ClinicalRequest)? override,
}) => fixtures.FakeClinicalTransport((request) async {
  final custom = await override?.call(request);
  if (custom != null) return custom;
  final path = request.uri.path;
  if (path.endsWith('/auth/login/')) {
    return fixtures.jsonResponse(fixtures.testLogin(company));
  }
  if (path.endsWith('/auth/logout/')) {
    return fixtures.jsonResponse({'ok': true});
  }
  if (path.endsWith('/bootstrap/')) {
    return fixtures.jsonResponse(nativeBootstrap(company));
  }
  if (path.endsWith('/patients/1/') && request.method == 'GET') {
    return fixtures.jsonResponse({
      'ok': true,
      'company': fixtures.testCompany(company),
      'data': {'id': 1, 'name': 'Paciente sintético', 'can_edit': true},
    });
  }
  if (path.endsWith('/agenda/1/') && request.method == 'GET') {
    return fixtures.jsonResponse({
      'ok': true,
      'company': fixtures.testCompany(company),
      'data': {
        ...((fixtures.testAgenda(slug: company)['data'] as Map)['items'][0]
            as Map),
        'can_edit': true,
      },
    });
  }
  final resource = path.contains('/patients/')
      ? ClinicalFormResource.patient
      : ClinicalFormResource.appointment;
  final match = RegExp(r'/(patients|agenda)/(\d+)/').firstMatch(path),
      id = match?.group(2);
  if (path.endsWith('/form/options/')) {
    return fixtures.jsonResponse({
      'ok': true,
      'company': fixtures.testCompany(company),
      'data': {
        'items': [
          {'id': 1, 'label': 'Paciente sintético'},
        ],
      },
      'meta': {
        'page': int.parse(request.uri.queryParameters['page']!),
        'page_size': 25,
        'total': 1,
        'has_more': false,
        'next_page': null,
      },
    });
  }
  if (path.endsWith('/form/')) {
    return fixtures.jsonResponse(
      nativeSchema(resource, company: company, id: id),
    );
  }
  if (request.method == 'POST') {
    return fixtures.jsonResponse({
      'ok': true,
      'company': fixtures.testCompany(company),
      'data': {'id': id == null ? 17 : int.parse(id), 'saved': true},
    });
  }
  if (path.endsWith('/patients/')) {
    return fixtures.jsonResponse(fixtures.testPatients(slug: company));
  }
  if (path.endsWith('/agenda/')) {
    return fixtures.jsonResponse(
      fixtures.testAgenda(
        slug: company,
        day: request.uri.queryParameters['date']!,
      ),
    );
  }
  throw StateError('Unexpected synthetic endpoint');
});

Future<ClinicalSessionController> nativeSession(
  fixtures.FakeClinicalTransport transport, {
  String company = 'hospital_mia',
}) async {
  final session = ClinicalSessionController(fixtures.testClient(transport))
    ..selectedCompany = company;
  await session.login(username: 'synthetic', password: 'synthetic');
  return session;
}

void main() {
  test('Timeout seguido de recibo expirado409 no borra aviso de guardado previo sin confirmar', () async {
    var attempts = 0;
    final transport = nativeTransport(
      override: (request) {
        if (request.method != 'POST' ||
            !request.uri.path.endsWith('/patients/')) {
          return null;
        }
        if (++attempts == 1) throw const ClinicalFailure('network_unavailable');
        return fixtures.jsonResponse({
          'ok': false,
          'code': 'form_expired',
          'error': 'safe',
        }, 409);
      },
    );
    final session = await nativeSession(transport);
    addTearDown(session.dispose);
    final form = ClinicalFormController(session, ClinicalFormResource.patient);
    addTearDown(form.dispose);
    await form.load();
    form.change('primer_nombre', 'Nombre');
    await form.submit();
    expect(session.saveWarning, isNotNull);
    await form.submit();
    expect(session.saveWarning, isNotNull);
    expect(form.ambiguous, isTrue);
    expect(form.needsReload, isTrue);
    final count = transport.requests.length;
    await form.load();
    expect(transport.requests.length, count);
  });
  test('Errores heredados no editables usan aviso genérico y se descartan al suspender', () async {
    final transport = nativeTransport(
      override: (request) =>
          request.method == 'POST' && request.uri.path.endsWith('/patients/')
          ? fixtures.jsonResponse({
              'ok': false,
              'code': 'validation_error',
              'field_errors': {
                'expediente_codigo': ['Valor privado que no debe exponerse'],
                'campo_interno': ['Otro dato privado'],
              },
              'non_field_errors': [],
            }, 422)
          : null,
    );
    final session = await nativeSession(transport);
    addTearDown(session.dispose);
    final form = ClinicalFormController(session, ClinicalFormResource.patient);
    addTearDown(form.dispose);
    await form.load();
    form.change('primer_nombre', 'Dato de prueba');
    await form.submit();
    expect(form.fieldErrors, isEmpty);
    expect(form.nonFieldErrors.single, contains('dato no editable'));
    expect(form.failure, isNot(isA<ClinicalValidationFailure>()));
    expect(form.nonFieldErrors.join(), isNot(contains('privado')));
    session.suspend();
    expect(form.failure, isNull);
    expect(form.nonFieldErrors, isEmpty);
    expect(form.fieldErrors, isEmpty);
    expect(form.values, isEmpty);
    expect(form.definition, isNull);
  });

  test('Edición envía sólo cambios y conserva observación heredada de16001 caracteres', () async {
    final transport = nativeTransport(
      override: (request) {
        if (!request.uri.path.endsWith('/patients/5/form/')) return null;
        final payload = nativeSchema(ClinicalFormResource.patient, id: '5');
        payload['data']['sections'][0]['fields'].add({
          'name': 'observacion',
          'label': 'Observación',
          'type': 'textarea',
          'required': false,
          'value': 'x' * 16001,
        });
        return fixtures.jsonResponse(payload);
      },
    );
    final session = await nativeSession(transport);
    addTearDown(session.dispose);
    final form = ClinicalFormController(
      session,
      ClinicalFormResource.patient,
      id: '5',
    );
    addTearDown(form.dispose);
    await form.load();
    expect((form.values['observacion'] as String).length, 16001);
    form.change('primer_nombre', 'Cambio autorizado');
    await form.submit();
    final fields = jsonDecode(transport.requests.last.body!)['fields'] as Map;
    expect(fields, {'primer_nombre': 'Cambio autorizado'});
    expect(fields.containsKey('observacion'), isFalse);
  });

  test('Malformed tras POST cierra sesión pero conserva aviso noPHI hasta confirmación explícita', () async {
    final transport = nativeTransport(
      override: (request) =>
          request.method == 'POST' && request.uri.path.endsWith('/patients/')
          ? ClinicalResponse(502, const {
              'content-type': 'text/html',
            }, utf8.encode('<html>gateway</html>'))
          : null,
    );
    final session = await nativeSession(transport);
    addTearDown(session.dispose);
    final form = ClinicalFormController(session, ClinicalFormResource.patient);
    addTearDown(form.dispose);
    await form.load();
    form.change('primer_nombre', 'Nombre no persistido');
    await form.submit();
    expect(session.ready, isFalse);
    expect(session.saveWarning?.companySlug, 'hospital_mia');
    expect(session.saveWarning?.resource, ClinicalFormResource.patient);
    expect(form.definition, isNull);
    expect(form.values, isEmpty);
    expect(form.failure, isNull);
    await session.login(username: 'synthetic', password: 'synthetic');
    expect(session.saveWarning, isNotNull);
    session.acknowledgeSaveWarning();
    expect(session.saveWarning, isNull);
  });

  test('Feature503 deshabilitada no se confunde con política de seguridad ni resultado ambiguo', () async {
    final transport = nativeTransport(
      override: (request) =>
          request.method == 'POST' && request.uri.path.endsWith('/patients/')
          ? fixtures.jsonResponse({
              'ok': false,
              'code': 'native_writes_disabled',
              'error': 'safe',
            }, 503)
          : null,
    );
    final session = await nativeSession(transport);
    addTearDown(session.dispose);
    final form = ClinicalFormController(session, ClinicalFormResource.patient);
    addTearDown(form.dispose);
    await form.load();
    form.change('primer_nombre', 'Nombre');
    await form.submit();
    expect(session.ready, isTrue);
    expect(form.failure?.code, 'native_writes_disabled');
    expect(form.ambiguous, isFalse);
    expect(form.needsReload, isTrue);
    expect(session.saveWarning, isNull);
  });
  for (final company in clinicCompanies) {
    test(
      'Crear/editar pacientes y citas respeta contrato y ámbito ${company.slug}',
      () async {
        final transport = nativeTransport(company: company.slug);
        final session = await nativeSession(transport, company: company.slug);
        addTearDown(session.dispose);
        for (final resource in [ClinicalFormResource.patient, ClinicalFormResource.appointment]) {
          for (final id in <String?>[null, '5']) {
            final form = ClinicalFormController(session, resource, id: id);
            await form.load();
            expect(form.definition?.id, id);
            if (resource == ClinicalFormResource.patient) {
              form.change('primer_nombre', 'Nombre sintético');
            } else {
              form.change(
                'paciente',
                const ClinicalRelationOption('1', 'Paciente sintético'),
              );
            }
            await form.submit();
            expect(form.savedId, id ?? '17');
            expect(form.values, isEmpty);
            expect(form.definition, isNull);
            final request = transport.requests.last,
                body = jsonDecode(transport.requests.last.body!) as Map;
            expect(request.method, 'POST');
            expect(
              request.uri.path,
              '/api/clinica/mobile/v1/${resource.path}/${id == null ? '' : '$id/'}',
            );
            expect(body.keys.toSet(), {'fields', 'revision', 'submission_key'});
            expect(
              (body['fields'] as Map).containsKey('expediente_codigo'),
              isFalse,
            );
            expect((body['fields'] as Map).containsKey('foto_perfil'), isFalse);
            if (resource == ClinicalFormResource.appointment) {
              if (id == null) {
                expect(body['fields']['virtual'], isTrue);
                expect(body['fields']['pagada'], isTrue);
              } else {
                expect((body['fields'] as Map).containsKey('virtual'), isFalse);
                expect((body['fields'] as Map).containsKey('pagada'), isFalse);
              }
              expect(body['fields']['paciente'], '1');
            }
            form.dispose();
          }
        }
      },
    );
  }

  test('422 conserva entrada, muestra errores seguros por campo y permite corregir con el mismo grant', () async {
    var invalid = true;
    final transport = nativeTransport(
      override: (request) =>
          request.method == 'POST' &&
              request.uri.path.endsWith('/patients/') &&
              invalid
          ? fixtures.jsonResponse({
              'ok': false,
              'code': 'validation_error',
              'field_errors': {
                'primer_nombre': ['Revisá el nombre.'],
              },
              'non_field_errors': ['No se guardó ningún cambio.'],
            }, 422)
          : null,
    );
    final session = await nativeSession(transport);
    addTearDown(session.dispose);
    final form = ClinicalFormController(session, ClinicalFormResource.patient);
    addTearDown(form.dispose);
    await form.load();
    form.change('primer_nombre', 'Ingresado');
    await form.submit();
    expect(form.values['primer_nombre'], 'Ingresado');
    expect(form.fieldErrors['primer_nombre'], ['Revisá el nombre.']);
    expect(form.nonFieldErrors, ['No se guardó ningún cambio.']);
    expect(session.ready, isTrue);
    form.change('primer_nombre', 'Corregido');
    invalid = false;
    await form.submit();
    expect(form.savedId, '17');
    final submits = transport.requests
        .where((r) => r.method == 'POST' && r.uri.path.endsWith('/patients/'))
        .toList();
    expect(
      jsonDecode(submits[0].body!)['submission_key'],
      jsonDecode(submits[1].body!)['submission_key'],
    );
  });

  test('Doble toque sólo envía un POST; resultado ambiguo requiere reintento explícito idéntico', () async {
    final pending = Completer<ClinicalResponse>();
    var writes = 0;
    final transport = nativeTransport(
      override: (request) {
        if (request.method == 'POST' &&
            request.uri.path.endsWith('/patients/')) {
          writes++;
          return pending.future;
        }
        return null;
      },
    );
    final session = await nativeSession(transport);
    addTearDown(session.dispose);
    final form = ClinicalFormController(session, ClinicalFormResource.patient);
    addTearDown(form.dispose);
    await form.load();
    form.change('primer_nombre', 'Paciente nuevo');
    final first = form.submit();
    await form.submit();
    expect(writes, 1);
    pending.completeError(const ClinicalFailure('network_unavailable'));
    await first;
    expect(form.ambiguous, isTrue);
    form.change('primer_nombre', 'Cambio no permitido');
    expect(form.values['primer_nombre'], 'Paciente nuevo');
    expect(writes, 1);
    // A second explicit action reuses the body. Never retry automatically.
    await form.submit();
    expect(writes, 2);
    final requests = transport.requests
        .where((r) => r.uri.path.endsWith('/patients/') && r.method == 'POST')
        .toList();
    expect(requests[0].body, requests[1].body);
  });

  test(
    'Conflicto409 bloquea reenvío hasta recargar y no borra lo escrito',
    () async {
      final transport = nativeTransport(
        override: (request) =>
            request.method == 'POST' &&
                request.uri.path.endsWith('/patients/5/')
            ? fixtures.jsonResponse({
                'ok': false,
                'code': 'write_conflict',
                'error': 'safe',
              }, 409)
            : null,
      );
      final session = await nativeSession(transport);
      addTearDown(session.dispose);
      final form = ClinicalFormController(
        session,
        ClinicalFormResource.patient,
        id: '5',
      );
      addTearDown(form.dispose);
      await form.load();
      form.change('primer_nombre', 'Nombre escrito');
      await form.submit();
      expect(form.needsReload, isTrue);
      expect(form.values['primer_nombre'], 'Nombre escrito');
      final count = transport.requests.length;
      await form.submit();
      expect(transport.requests.length, count);
    },
  );

  test(
    'Pausa/403 y respuestas tardías no restauran formulario ni payload privado',
    () async {
      final pending = Completer<ClinicalResponse>();
      final transport = nativeTransport(
        override: (request) =>
            request.uri.path.endsWith('/patients/5/') &&
                request.method == 'POST'
            ? pending.future
            : null,
      );
      final session = await nativeSession(transport);
      addTearDown(session.dispose);
      final form = ClinicalFormController(
        session,
        ClinicalFormResource.patient,
        id: '5',
      );
      addTearDown(form.dispose);
      await form.load();
      form.change('primer_nombre', 'Dato no persistido');
      final save = form.submit();
      session.suspend();
      expect(form.definition, isNull);
      expect(session.saveWarning?.resource, ClinicalFormResource.patient);
      expect(form.values, isEmpty);
      pending.complete(
        fixtures.jsonResponse({
          'ok': true,
          'company': fixtures.testCompany(),
          'data': {'id': 5, 'saved': true},
        }),
      );
      await save;
      expect(form.savedId, isNull);
    },
  );

  test('Lookup paginado usa origen/empresa y resource_id; schema incorrecto se rechaza', () async {
    final transport = nativeTransport();
    final session = await nativeSession(transport);
    addTearDown(session.dispose);
    final result = await session.api.formOptions(
      ClinicalFormResource.appointment,
      resourceId: '5',
      field: 'paciente',
      query: 'nombre',
      page: 2,
    );
    expect(result.items.single.id, '1');
    expect(transport.requests.last.uri.queryParameters['resource_id'], '5');
    expect(transport.requests.last.uri.queryParameters['page'], '2');
    final bad = nativeTransport(
      override: (request) => request.uri.path.endsWith('/patients/5/form/')
          ? fixtures.jsonResponse(
              nativeSchema(ClinicalFormResource.patient, id: '6'),
            )
          : null,
    );
    final badSession = await nativeSession(bad);
    addTearDown(badSession.dispose);
    await expectLater(
      badSession.api.formDefinition(ClinicalFormResource.patient, id: '5'),
      throwsA(isA<ClinicalFailure>()),
    );
  });
}
