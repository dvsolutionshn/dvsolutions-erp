import 'dart:async';
import 'dart:convert';

import 'package:clinica_mobile/src/clinical_api.dart';
import 'package:clinica_mobile/src/clinical_state.dart';
import 'package:clinica_mobile/src/models.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';

final testNow = DateTime.utc(2026, 12, 10, 12);
Map<String, dynamic> testCompany([String slug = 'hospital_mia']) => {
  'slug': slug,
  'name': clinicCompanies.firstWhere((item) => item.slug == slug).name,
  'initial': clinicCompanies.firstWhere((item) => item.slug == slug).initial,
};
Map<String, dynamic> testLogin([String slug = 'hospital_mia']) => {
  'ok': true,
  'token': 'cln_0123456789abcdef0123456789abcdef',
  'expires_at': '2026-12-10T14:00:00Z',
  'company': testCompany(slug),
  'user': {'id': 1, 'display_name': 'Usuario ficticio'},
  'companies': [testCompany(slug)],
};
Map<String, dynamic> testBootstrap([String slug = 'hospital_mia']) => {
  'ok': true,
  'company': testCompany(slug),
  'user': {'id': 1, 'display_name': 'Usuario ficticio'},
  'companies': [
    for (final company in clinicCompanies) testCompany(company.slug),
  ],
  'capabilities': {
    'patients_list': true,
    'patient_detail': true,
    'agenda_read': true,
  },
};
Map<String, dynamic> testPatients({
  String slug = 'hospital_mia',
  String name = 'Paciente sintético',
  int page = 1,
  bool more = false,
  bool detail = true,
}) => {
  'ok': true,
  'company': testCompany(slug),
  'data': {
    'items': [
      {'id': page, 'name': name, 'can_view_detail': detail},
    ],
  },
  'meta': {
    'page': page,
    'page_size': 25,
    'total': more ? 30 : 1,
    'has_more': more,
    'next_page': more ? page + 1 : null,
    'projection': 'authorized',
  },
};
Map<String, dynamic> testAgenda({
  String slug = 'hospital_mia',
  String day = '2026-12-10',
}) => {
  'ok': true,
  'company': testCompany(slug),
  'data': {
    'items': [
      {
        'id': 1,
        'patient_name': 'Paciente sintético',
        'starts_at': '${day}T09:00:00',
        'ends_at': '${day}T10:00:00',
        'status': 'Confirmada',
        'virtual': true,
      },
    ],
  },
  'meta': {
    'page': 1,
    'page_size': 25,
    'total': 1,
    'has_more': false,
    'next_page': null,
    'timezone': 'America/Tegucigalpa',
    'selected_date': day,
    'source_company_slug': 'hospital_mia',
  },
};
ClinicalResponse jsonResponse(
  Map<String, dynamic> data, [
  int status = 200,
  Map<String, String> extra = const {},
]) => ClinicalResponse(status, {
  'content-type': 'application/json; charset=utf-8',
  ...extra,
}, utf8.encode(jsonEncode(data)));

class FakeClinicalTransport implements ClinicalTransport {
  FakeClinicalTransport(this.handler);
  final FutureOr<ClinicalResponse> Function(ClinicalRequest) handler;
  final requests = <ClinicalRequest>[];
  @override
  Future<ClinicalResponse> send(ClinicalRequest request) async {
    requests.add(request);
    expect(request.uri.scheme, 'https');
    expect(request.uri.origin, 'https://clinic.example.test');
    expect(
      request.headers.keys.map((key) => key.toLowerCase()),
      isNot(contains('cookie')),
    );
    expect(
      request.headers.keys.map((key) => key.toLowerCase()),
      isNot(contains('origin')),
    );
    return handler(request);
  }
}

class MemoryDeviceVault implements DeviceCredentialVault {
  final records = <String, String>{};
  final writes = <String>[];
  String key(Uri origin, String username, String company) =>
      '${origin.origin}|${username.trim().toLowerCase()}|$company';
  @override
  Future<String?> read(Uri origin, String username, String company) async =>
      records[key(origin, username, company)];
  @override
  Future<void> write(
    Uri origin,
    String username,
    String company,
    String value,
  ) async {
    records[key(origin, username, company)] = value;
    writes.add(value);
  }
}

ClinicalApiClient testClient(
  FakeClinicalTransport transport, {
  MemoryDeviceVault? vault,
  DateTime Function()? now,
}) => ClinicalApiClient(
  config: ClinicalApiConfig.parse('https://clinic.example.test', enabled: true),
  transport: transport,
  vault: vault ?? MemoryDeviceVault(),
  now: now ?? () => testNow,
);
Future<void> authenticate(
  ClinicalApiClient api, {
  String company = 'hospital_mia',
}) async {
  final grant = await api.login(
    company: company,
    username: 'synthetic-user',
    password: ' synthetic password ',
    isCurrent: () => true,
  );
  api.activate(grant);
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  test('Vault real normaliza sólo identificador, sin compartir origen/cuenta/empresa', () async {
    FlutterSecureStorage.setMockInitialValues({});
    final vault = SecureDeviceCredentialVault();
    final origin = Uri.parse('https://clinic.example.test');
    await vault.write(
      origin,
      ' Luis ',
      'hospital_mia',
      'ddddddddddddddddddddddddddddddddddddddddddd',
    );
    expect(
      await vault.read(origin, 'luis', 'hospital_mia'),
      'ddddddddddddddddddddddddddddddddddddddddddd',
    );
    expect(await vault.read(origin, 'LUIS', 'hospital_mia'), isNotNull);
    expect(await vault.read(origin, 'luis', 'medical_spa'), isNull);
    expect(await vault.read(origin, 'otra-persona', 'hospital_mia'), isNull);
    expect(
      await vault.read(
        Uri.parse('https://another.example.test'),
        'luis',
        'hospital_mia',
      ),
      isNull,
    );
  });
  test('Configuración cerrada por defecto y origen HTTPS exacto', () {
    expect(const ClinicalApiConfig.disabled().enabled, isFalse);
    for (final origin in [
      '',
      'http://clinic.example.test',
      'https://user@clinic.example.test',
      'https://clinic.example.test/path',
      'https://clinic.example.test?secret=x',
      'https://clinic.example.test#x',
    ]) {
      expect(ClinicalApiConfig.parse(origin, enabled: true).enabled, isFalse);
    }
    final config = ClinicalApiConfig.parse(
      'https://clinic.example.test',
      enabled: true,
    );
    expect(
      config.endpoint('patients/', {'q': 'Ejemplo'}).origin,
      'https://clinic.example.test',
    );
    expect(
      () => config.endpoint('//foreign.test'),
      throwsA(isA<ClinicalFailure>()),
    );
    expect(() => config.endpoint('../auth/'), throwsA(isA<ClinicalFailure>()));
    expect(
      ClinicalApiConfig.parse(
        'https://clinic.example.test',
        enabled: false,
      ).enabled,
      isFalse,
    );
  });

  test(
    'Login preserva contraseña y no persiste token, contraseña ni PHI',
    () async {
      final vault = MemoryDeviceVault();
      final transport = FakeClinicalTransport(
        (request) => jsonResponse({
          ...testLogin(),
          'device_credential': 'ddddddddddddddddddddddddddddddddddddddddddd',
        }),
      );
      final api = testClient(transport, vault: vault);
      final grant = await api.login(
        company: 'hospital_mia',
        username: 'synthetic-user',
        password: ' @Exacta con espacios@ ',
        deviceCode: 'synthetic-code',
        isCurrent: () => true,
      );
      final body = jsonDecode(transport.requests.single.body!) as Map;
      expect(body['password'], ' @Exacta con espacios@ ');
      expect(body['company_slug'], 'hospital_mia');
      expect(body['device_code'], 'synthetic-code');
      expect(vault.writes, ['ddddddddddddddddddddddddddddddddddddddddddd']);
      expect(vault.writes.join(), isNot(contains('cln_')));
      expect(api.hasSession, isFalse);
      api.activate(grant);
      expect(api.hasSession, isTrue);
      api.clearSession();
      expect(api.hasSession, isFalse);
    },
  );

  test('Credenciales de dispositivo separadas por origen/cuenta/empresa y fuente Hospital', () async {
    final vault = MemoryDeviceVault();
    final origin = Uri.parse('https://clinic.example.test');
    await vault.write(
      origin,
      'synthetic-user',
      'hospital_mia',
      'hhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhh',
    );
    await vault.write(
      origin,
      'synthetic-user',
      'serviciosmedicos',
      'sssssssssssssssssssssssssssssssssssssssssss',
    );
    final transport = FakeClinicalTransport((request) {
      if (request.uri.path.endsWith('/auth/login/')) {
        return jsonResponse(testLogin('serviciosmedicos'));
      }
      return jsonResponse(testBootstrap('serviciosmedicos'));
    });
    final api = testClient(transport, vault: vault);
    await authenticate(api, company: 'serviciosmedicos');
    final body = jsonDecode(transport.requests.first.body!) as Map;
    expect(
      body['device_credential'],
      'sssssssssssssssssssssssssssssssssssssssssss',
    );
    expect(
      body['source_device_credential'],
      'hhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhh',
    );
    await api.bootstrap();
    expect(
      transport.requests.last.headers['X-Clinica-Device'],
      'sssssssssssssssssssssssssssssssssssssssssss',
    );
    expect(
      transport.requests.last.headers['X-Clinica-Source-Device'],
      'hhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhhh',
    );
    expect(await vault.read(origin, 'another-user', 'hospital_mia'), isNull);
    expect(
      await vault.read(
        Uri.parse('https://another.example.test'),
        'synthetic-user',
        'hospital_mia',
      ),
      isNull,
    );
  });

  test('No sigue redirecciones ni envía una segunda solicitud', () async {
    var calls = 0;
    final transport = HttpClinicalTransport(
      clientFactory: () => MockClient((request) async {
        calls++;
        expect(request.followRedirects, isFalse);
        return http.Response(
          '',
          302,
          headers: {
            'location': 'https://foreign.example.test',
            'content-type': 'application/json',
          },
        );
      }),
    );
    final api = ClinicalApiClient(
      config: ClinicalApiConfig.parse(
        'https://clinic.example.test',
        enabled: true,
      ),
      transport: transport,
      vault: MemoryDeviceVault(),
      now: () => testNow,
    );
    await expectLater(
      api.login(
        company: 'hospital_mia',
        username: 'synthetic-user',
        password: 'synthetic',
        isCurrent: () => true,
      ),
      throwsA(isA<ClinicalFailure>()),
    );
    expect(calls, 1);
  });

  test('Rechaza respuesta de otra empresa antes de activar sesión', () async {
    final transport = FakeClinicalTransport(
      (_) => jsonResponse(testLogin('medical_spa')),
    );
    final api = testClient(transport);
    await expectLater(authenticate(api), throwsA(isA<ClinicalFailure>()));
    expect(api.hasSession, isFalse);
  });

  test(
    'HTML, JSON inválido, respuesta excesiva y token ajeno fallan cerrados',
    () async {
      for (final response in [
        ClinicalResponse(200, {
          'content-type': 'text/html',
        }, utf8.encode('<html>not clinical data</html>')),
        ClinicalResponse(200, {
          'content-type': 'application/json',
        }, utf8.encode('{bad')),
        ClinicalResponse(200, {
          'content-type': 'application/json',
        }, List.filled(HttpClinicalTransport.maximumBytes + 1, 32)),
        jsonResponse({...testLogin(), 'token': 'onx_not_a_clinical_token'}),
      ]) {
        final api = testClient(FakeClinicalTransport((_) => response));
        await expectLater(authenticate(api), throwsA(isA<ClinicalFailure>()));
        expect(api.hasSession, isFalse);
      }
    },
  );

  test(
    'Campos de paciente omitidos no se convierten en datos inventados',
    () async {
      final transport = FakeClinicalTransport(
        (request) => jsonResponse(
          request.uri.path.endsWith('/auth/login/')
              ? testLogin()
              : testPatients(detail: false),
        ),
      );
      final api = testClient(transport);
      await authenticate(api);
      final result = await api.patients(query: 'Nombre de ejemplo');
      expect(result.items.single.code, isNull);
      expect(result.items.single.canViewDetail, isFalse);
      expect(result.total, 1);
      expect(
        transport.requests.last.uri.queryParameters['q'],
        'Nombre de ejemplo',
      );
      await expectLater(
        api.patients(pageSize: 51),
        throwsA(isA<ClinicalFailure>()),
      );
    },
  );

  test(
    'Agenda conserva hora clínica y omite pago/profesional no autorizados',
    () async {
      final transport = FakeClinicalTransport(
        (request) => jsonResponse(
          request.uri.path.endsWith('/auth/login/')
              ? testLogin()
              : testAgenda(),
        ),
      );
      final api = testClient(transport);
      await authenticate(api);
      final result = await api.agenda(
        date: '2026-12-10',
        query: 'Ejemplo',
        period: 'past',
      );
      final item = result.items.single;
      expect(item.wallClock, isTrue);
      expect(item.displayStart.hour, 9);
      expect(item.displayStart.day, 10);
      expect(item.paid, isNull);
      expect(item.courtesy, isNull);
      expect(item.professional, isNull);
      expect(item.service, isNull);
      expect(item.professionalColor, isNull);
      expect(transport.requests.last.uri.queryParameters['date'], '2026-12-10');
      expect(transport.requests.last.uri.queryParameters['period'], 'past');
    },
  );

  test(
    'Fecha distinta, detalleID diferente y datos de otra empresa se rechazan',
    () async {
      for (final failure in [
        testAgenda(day: '2026-12-09'),
        {...testAgenda(), 'company': testCompany('medical_spa')},
      ]) {
        final api = testClient(
          FakeClinicalTransport(
            (request) => jsonResponse(
              request.uri.path.endsWith('/auth/login/') ? testLogin() : failure,
            ),
          ),
        );
        await authenticate(api);
        await expectLater(
          api.agenda(date: '2026-12-10'),
          throwsA(isA<ClinicalFailure>()),
        );
      }
      final api = testClient(
        FakeClinicalTransport(
          (request) => jsonResponse(
            request.uri.path.endsWith('/auth/login/')
                ? testLogin()
                : {
                    'ok': true,
                    'company': testCompany(),
                    'data': {'id': 2, 'name': 'Paciente sintético'},
                  },
          ),
        ),
      );
      await authenticate(api);
      await expectLater(
        api.patientDetail('1'),
        throwsA(isA<ClinicalFailure>()),
      );
      await expectLater(
        api.patientDetail('../2'),
        throwsA(isA<ClinicalFailure>()),
      );
    },
  );

  test(
    '429 devuelve un aviso seguro y nunca repite automáticamente login',
    () async {
      final transport = FakeClinicalTransport(
        (_) => jsonResponse(
          {
            'ok': false,
            'code': 'rate_limited',
            'error': 'synthetic private marker',
          },
          429,
          {'retry-after': '60'},
        ),
      );
      final api = testClient(transport);
      try {
        await authenticate(api);
        fail('Expected denial');
      } on ClinicalFailure catch (error) {
        expect(error.retryAfterSeconds, 60);
        expect(error.message, isNot(contains('synthetic private marker')));
        expect(error.toString(), isNot(contains('synthetic')));
      }
      expect(transport.requests, hasLength(1));
    },
  );

  test(
    'Logout y 403/503 política vacían sesión y páginas en memoria',
    () async {
      for (final status in [403, 503]) {
        var deny = false;
        final transport = FakeClinicalTransport((request) {
          if (request.uri.path.endsWith('/auth/login/')) {
            return jsonResponse(testLogin());
          }
          if (request.uri.path.endsWith('/bootstrap/')) {
            return jsonResponse(testBootstrap());
          }
          if (request.uri.path.endsWith('/auth/logout/')) {
            return jsonResponse({'ok': true});
          }
          return deny
              ? jsonResponse({
                  'ok': false,
                  'code': status == 403
                      ? 'device_authorization_required'
                      : 'security_policy_unavailable',
                  'error': 'safe',
                }, status)
              : jsonResponse(testPatients());
        });
        final session = ClinicalSessionController(testClient(transport));
        addTearDown(session.dispose);
        final pages = ClinicalReadController<PatientSummary>(
          session,
          (q, date, period, page) => session.api.patients(query: q, page: page),
        );
        addTearDown(pages.dispose);
        await session.login(username: 'synthetic-user', password: 'synthetic');
        pages.refresh();
        await Future<void>.delayed(Duration.zero);
        expect(pages.data?.items.single.name, 'Paciente sintético');
        deny = true;
        pages.refresh();
        await Future<void>.delayed(Duration.zero);
        expect(session.ready, isFalse);
        expect(session.bootstrap, isNull);
        expect(session.api.hasSession, isFalse);
        expect(pages.data, isNull);
        expect(
          session.failure?.code,
          status == 403
              ? 'device_authorization_required'
              : 'security_policy_unavailable',
        );
      }
    },
  );

  test('GET tardío después de logout no vuelve a mostrar datos', () async {
    final pending = Completer<ClinicalResponse>();
    final transport = FakeClinicalTransport((request) {
      if (request.uri.path.endsWith('/auth/login/')) {
        return jsonResponse(testLogin());
      }
      if (request.uri.path.endsWith('/bootstrap/')) {
        return jsonResponse(testBootstrap());
      }
      if (request.uri.path.endsWith('/auth/logout/')) {
        return jsonResponse({'ok': true});
      }
      return pending.future;
    });
    final session = ClinicalSessionController(testClient(transport));
    addTearDown(session.dispose);
    final pages = ClinicalReadController<PatientSummary>(
      session,
      (q, date, period, page) => session.api.patients(query: q, page: page),
    );
    addTearDown(pages.dispose);
    await session.login(username: 'synthetic-user', password: 'synthetic');
    pages.refresh();
    session.logout();
    pending.complete(jsonResponse(testPatients()));
    await Future<void>.delayed(Duration.zero);
    expect(pages.data, isNull);
    expect(session.bootstrap, isNull);
    expect(session.ready, isFalse);
  });

  test('Tokens y credenciales deben usar el formato real, sin aceptar alias ajenos', () async {
    for (final token in [
      'cln_short',
      'cln_0123456789ABCDEF0123456789ABCDEF',
      'onix_0123456789abcdef0123456789abcdef',
    ]) {
      final transport = FakeClinicalTransport(
        (_) => jsonResponse({...testLogin(), 'token': token}),
      );
      await expectLater(
        testClient(transport).login(
          company: 'hospital_mia',
          username: 'synthetic',
          password: 'secret',
          isCurrent: () => true,
        ),
        throwsA(isA<ClinicalFailure>()),
      );
    }
    final transport = FakeClinicalTransport(
      (_) => jsonResponse({
        ...testLogin(),
        'device_credential': 'not-a-valid-credential',
      }),
    );
    await expectLater(
      testClient(transport).login(
        company: 'hospital_mia',
        username: 'synthetic',
        password: 'secret',
        isCurrent: () => true,
      ),
      throwsA(isA<ClinicalFailure>()),
    );
  });

  test(
    'Paginación y filas de fecha deben corresponder exactamente a la consulta',
    () async {
      for (final variant in ['page', 'page_size', 'next_page', 'wrong_row']) {
        final transport = FakeClinicalTransport((request) {
          if (request.uri.path.endsWith('/auth/login/')) {
            return jsonResponse(testLogin());
          }
          if (variant == 'wrong_row') {
            final payload = testAgenda();
            ((payload['data'] as Map)['items'] as List)[0]['starts_at'] =
                '2026-12-09T09:00:00';
            ((payload['data'] as Map)['items'] as List)[0]['ends_at'] =
                '2026-12-09T10:00:00';
            return jsonResponse(payload);
          }
          final payload = testPatients(more: variant == 'next_page');
          (payload['meta'] as Map)[variant] = variant == 'page'
              ? 2
              : variant == 'page_size'
              ? 50
              : 4;
          return jsonResponse(payload);
        });
        final api = testClient(transport);
        await authenticate(api);
        await expectLater(
          variant == 'wrong_row'
              ? api.agenda(date: '2026-12-10')
              : api.patients(),
          throwsA(isA<ClinicalFailure>()),
        );
        if (variant == 'wrong_row') {
          final allDates = await api.agenda(
            date: '2026-12-10',
            query: 'Paciente',
          );
          expect(clinicDate(allDates.items.single.displayStart), '2026-12-09');
        }
      }
    },
  );

  test(
    'Denegación de origen limpia sólo Agenda; 503 de política cierra todo',
    () async {
      var denied = false;
      final transport = FakeClinicalTransport((request) {
        if (request.uri.path.endsWith('/auth/login/')) {
          return jsonResponse(testLogin('serviciosmedicos'));
        }
        if (request.uri.path.endsWith('/bootstrap/')) {
          return jsonResponse(testBootstrap('serviciosmedicos'));
        }
        if (request.uri.path.endsWith('/auth/logout/')) {
          return jsonResponse({'ok': true});
        }
        if (request.uri.path.endsWith('/patients/')) {
          return jsonResponse(testPatients(slug: 'serviciosmedicos'));
        }
        if (denied) {
          return jsonResponse({
            'ok': false,
            'code': 'source_device_authorization_required',
            'error': 'safe',
          }, 403);
        }
        return jsonResponse(testAgenda(slug: 'serviciosmedicos'));
      });
      final session = ClinicalSessionController(testClient(transport))
        ..selectedCompany = 'serviciosmedicos';
      final patients = ClinicalReadController<PatientSummary>(
        session,
        (q, d, p, page) => session.api.patients(),
      );
      final agenda = ClinicalReadController<AppointmentSummary>(
        session,
        (q, d, p, page) => session.api.agenda(date: '2026-12-10'),
        sourceScoped: true,
      );
      addTearDown(session.dispose);
      addTearDown(patients.dispose);
      addTearDown(agenda.dispose);
      await session.login(username: 'synthetic', password: 'secret');
      patients.refresh();
      agenda.refresh();
      await Future<void>.delayed(Duration.zero);
      expect(agenda.data, isNotNull);
      expect(patients.data, isNotNull);
      denied = true;
      agenda.refresh();
      await Future<void>.delayed(Duration.zero);
      expect(session.ready, isTrue);
      expect(session.api.hasSession, isTrue);
      expect(agenda.data, isNull);
      expect(patients.data, isNotNull);
      expect(agenda.failure?.code, 'source_device_authorization_required');
      session.invalidate(
        const ClinicalFailure('device_policy_unavailable', status: 503),
      );
      expect(session.api.hasSession, isFalse);
      expect(patients.data, isNull);
    },
  );

  test(
    'Última búsqueda gana y una denegación vieja no cierra la sesión nueva',
    () async {
      final old = Completer<ClinicalResponse>();
      final oldStarted = Completer<void>(), latestReady = Completer<void>();
      final transport = FakeClinicalTransport((request) {
        if (request.uri.path.endsWith('/auth/login/')) {
          return jsonResponse(testLogin());
        }
        if (request.uri.path.endsWith('/bootstrap/')) {
          return jsonResponse(testBootstrap());
        }
        if (request.uri.path.endsWith('/auth/logout/')) {
          return jsonResponse({'ok': true});
        }
        if (request.uri.queryParameters['q'] == 'old') {
          if (!oldStarted.isCompleted) oldStarted.complete();
          return old.future;
        }
        return jsonResponse(testPatients(name: 'Resultado vigente'));
      });
      final session = ClinicalSessionController(testClient(transport));
      final pages = ClinicalReadController<PatientSummary>(
        session,
        (q, d, p, page) => session.api.patients(query: q),
      );
      pages.addListener(() {
        if (!latestReady.isCompleted &&
            pages.data?.items.firstOrNull?.name == 'Resultado vigente') {
          latestReady.complete();
        }
      });
      addTearDown(session.dispose);
      addTearDown(pages.dispose);
      await session.login(username: 'synthetic', password: 'secret');
      pages.search('old');
      await oldStarted.future.timeout(const Duration(seconds: 5));
      pages.search('new');
      await latestReady.future.timeout(const Duration(seconds: 5));
      expect(pages.data?.items.single.name, 'Resultado vigente');
      session.logout();
      await session.login(username: 'synthetic', password: 'secret');
      old.complete(
        jsonResponse({
          'ok': false,
          'code': 'authentication_required',
          'error': 'safe',
        }, 401),
      );
      await Future<void>.delayed(Duration.zero);
      expect(session.ready, isTrue);
      expect(pages.data, isNull);
    },
  );

  test('Vencimiento detectado antes de un GET vacía la sesión', () async {
    var clock = testNow;
    final transport = FakeClinicalTransport(
      (request) => jsonResponse(
        request.uri.path.endsWith('/auth/login/')
            ? testLogin()
            : testBootstrap(),
      ),
    );
    final session = ClinicalSessionController(
      testClient(transport, now: () => clock),
    );
    addTearDown(session.dispose);
    await session.login(username: 'synthetic-user', password: 'synthetic');
    clock = testNow.add(const Duration(hours: 3));
    await session.refreshAuthorization();
    expect(session.ready, isFalse);
    expect(session.api.hasSession, isFalse);
  });
}
