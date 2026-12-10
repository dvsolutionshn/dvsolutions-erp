import 'dart:async';

import 'package:clinica_mobile/src/app.dart';
import 'package:clinica_mobile/src/clinical_api.dart';
import 'package:clinica_mobile/src/clinical_state.dart';
import 'package:clinica_mobile/src/models.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'native_api_client_test.dart' as fixtures;

Future<void> pumpConnected(
  WidgetTester tester,
  ClinicalSessionController session, {
  double width = 390,
  double textScale = 1,
}) async {
  tester.view.physicalSize = Size(width, 900);
  tester.view.devicePixelRatio = 1;
  tester.platformDispatcher.textScaleFactorTestValue = textScale;
  addTearDown(tester.view.resetPhysicalSize);
  addTearDown(tester.view.resetDevicePixelRatio);
  addTearDown(tester.platformDispatcher.clearTextScaleFactorTestValue);
  await tester.pumpWidget(
    ClinicNativeApp(config: session.api.config, session: session),
  );
  await tester.runAsync(
    () => session.login(
      username: 'synthetic-user',
      password: 'synthetic-password',
    ),
  );
  await tester.pumpAndSettle();
}

fixtures.FakeClinicalTransport clinicalTransport({
  String company = 'hospital_mia',
  FutureOr<ClinicalResponse?> Function(ClinicalRequest)? override,
  bool detail = true,
  bool capabilities = true,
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
    final value = fixtures.testBootstrap(company);
    value['capabilities'] = {
      'patients_list': capabilities,
      'patient_detail': detail && capabilities,
      'agenda_read': capabilities,
    };
    return fixtures.jsonResponse(value);
  }
  if (path.endsWith('/patients/1/')) {
    return fixtures.jsonResponse({
      'ok': true,
      'company': fixtures.testCompany(company),
      'data': {'id': 1, 'name': 'Ficha sintética', 'phone': '555-0100'},
    });
  }
  if (path.endsWith('/patients/')) {
    return fixtures.jsonResponse(
      fixtures.testPatients(slug: company, detail: detail),
    );
  }
  if (path.endsWith('/agenda/1/')) {
    return fixtures.jsonResponse({
      'ok': true,
      'company': fixtures.testCompany(company),
      'data': (fixtures.testAgenda(slug: company)['data'] as Map)['items'][0],
    });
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

Future<void> reveal(WidgetTester tester, Finder finder) async {
  await tester.scrollUntilVisible(
    finder,
    250,
    scrollable: find.byType(Scrollable).first,
  );
  await tester.pumpAndSettle();
}

void main() {
  testWidgets(
    'Entrada por defecto sigue sin crear transporte ni recolectar credenciales',
    (tester) async {
      final transport = clinicalTransport();
      final session = ClinicalSessionController(fixtures.testClient(transport));
      addTearDown(session.dispose);
      await tester.pumpWidget(
        ClinicNativeApp(
          session: session,
          config: const ClinicalApiConfig.disabled(),
        ),
      );
      expect(find.byKey(const Key('login-password')), findsNothing);
      expect(transport.requests, isEmpty);
      expect(find.text('Ver vista previa con datos ficticios'), findsOneWidget);
      await tester.tap(find.text('Ver vista previa con datos ficticios'));
      await tester.pumpAndSettle();
      expect(find.byKey(const Key('preview-banner')), findsOneWidget);
      expect(transport.requests, isEmpty);
    },
  );

  for (final company in clinicCompanies) {
    testWidgets(
      'Consulta nativa ${company.slug}: pacientes/agenda sin datos ficticios ni campos omitidos',
      (tester) async {
        final transport = clinicalTransport(company: company.slug);
        final session = ClinicalSessionController(
          fixtures.testClient(transport),
        )..selectedCompany = company.slug;
        addTearDown(session.dispose);
        await pumpConnected(tester, session, width: 320);
        expect(find.byKey(const Key('preview-banner')), findsNothing);
        expect(find.text(company.name), findsWidgets);
        await tester.tap(find.byKey(const ValueKey('nav-patients')));
        await tester.pumpAndSettle();
        await reveal(tester, find.text('Paciente sintético'));
        await tester.tap(find.text('Paciente sintético'));
        await tester.pumpAndSettle();
        expect(find.text('Ficha sintética'), findsOneWidget);
        expect(find.text('555-0100'), findsOneWidget);
        expect(find.text('Expediente'), findsNothing);
        expect(find.text('Dirección'), findsNothing);
        session.logout();
        await tester.pumpAndSettle();
        expect(find.text('Ficha sintética'), findsNothing);
        expect(find.text('555-0100'), findsNothing);
        expect(find.byKey(const Key('login-password')), findsOneWidget);
        expect(tester.takeException(), isNull);
      },
    );
  }

  testWidgets(
    'Fecha de cita con un tap y pausa/reanudación conserva día, nunca vuelve a hoy',
    (tester) async {
      final transport = clinicalTransport();
      final session = ClinicalSessionController(fixtures.testClient(transport));
      addTearDown(session.dispose);
      await pumpConnected(tester, session);
      await tester.tap(find.byKey(const ValueKey('nav-agenda')));
      await tester.pumpAndSettle();
      final chip = find.byKey(const ValueKey('agenda-day-2026-12-11'));
      await reveal(tester, chip);
      await tester.tap(chip);
      await tester.pumpAndSettle();
      expect(clinicDate(session.selectedDate), '2026-12-11');
      expect(transport.requests.last.uri.queryParameters['date'], '2026-12-11');
      tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.inactive);
      await tester.pump();
      expect(find.text('Paciente sintético'), findsNothing);
      expect(find.text('Verificando acceso…'), findsOneWidget);
      final before = transport.requests.length;
      tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.resumed);
      await tester.pumpAndSettle();
      final resumed = transport.requests.skip(before).toList();
      expect(resumed.first.uri.path.endsWith('/bootstrap/'), isTrue);
      expect(
        resumed
            .where((r) => r.uri.path.endsWith('/agenda/'))
            .single
            .uri
            .queryParameters['date'],
        '2026-12-11',
      );
      await tester.tap(find.byKey(const ValueKey('nav-agenda')));
      await tester.pumpAndSettle();
      expect(clinicDate(session.selectedDate), '2026-12-11');
      await reveal(tester, find.byKey(const ValueKey('agenda-day-2026-12-11')));
      expect(tester.takeException(), isNull);
    },
  );

  testWidgets('Permiso de sólo lista no expone ficha ni acciones omitidas', (
    tester,
  ) async {
    final transport = clinicalTransport(detail: false);
    final session = ClinicalSessionController(fixtures.testClient(transport));
    addTearDown(session.dispose);
    await pumpConnected(tester, session);
    await tester.tap(find.byKey(const ValueKey('nav-patients')));
    await tester.pumpAndSettle();
    await reveal(tester, find.text('Paciente sintético'));
    await tester.tap(find.text('Paciente sintético'));
    await tester.pumpAndSettle();
    expect(
      transport.requests.any((r) => r.uri.path.endsWith('/patients/1/')),
      isFalse,
    );
    await tester.tap(find.byKey(const ValueKey('nav-agenda')));
    await tester.pumpAndSettle();
    await reveal(tester, find.byKey(const ValueKey('agenda-appointment-1')));
    expect(find.text('VIRTUAL'), findsOneWidget);
    expect(find.text('PAGADA'), findsNothing);
    expect(find.text('CORTESÍA'), findsNothing);
    await tester.tap(find.byTooltip('Ver detalle de la cita'));
    await tester.pumpAndSettle();
    expect(find.text('PAGO'), findsNothing);
    expect(find.text('PROFESIONAL'), findsNothing);
    expect(find.text('TIPO DE CONSULTA'), findsNothing);
  });

  testWidgets(
    '403 de sesión en detalle elimina rutas, cachés y datos de pantalla',
    (tester) async {
      final transport = clinicalTransport(
        override: (request) => request.uri.path.endsWith('/patients/1/')
            ? fixtures.jsonResponse({
                'ok': false,
                'code': 'device_authorization_required',
                'error': 'safe',
              }, 403)
            : null,
      );
      final session = ClinicalSessionController(fixtures.testClient(transport));
      addTearDown(session.dispose);
      await pumpConnected(tester, session);
      await tester.tap(find.byKey(const ValueKey('nav-patients')));
      await tester.pumpAndSettle();
      await reveal(tester, find.text('Paciente sintético'));
      await tester.tap(find.text('Paciente sintético'));
      await tester.pumpAndSettle();
      expect(session.api.hasSession, isFalse);
      expect(find.byKey(const Key('login-password')), findsOneWidget);
      expect(find.text('Paciente sintético'), findsNothing);
      expect(find.byType(BottomSheet), findsNothing);
      expect(
        find.textContaining('dispositivo necesita autorización'),
        findsOneWidget,
      );
    },
  );

  testWidgets(
    '403 sólo de Hospital limpia Agenda pero conserva pacientes de la empresa',
    (tester) async {
      final transport = clinicalTransport(
        company: 'serviciosmedicos',
        override: (request) => request.uri.path.endsWith('/agenda/')
            ? fixtures.jsonResponse({
                'ok': false,
                'code': 'source_device_authorization_required',
                'error': 'safe',
              }, 403)
            : null,
      );
      final session = ClinicalSessionController(fixtures.testClient(transport))
        ..selectedCompany = 'serviciosmedicos';
      addTearDown(session.dispose);
      await pumpConnected(tester, session);
      expect(session.ready, isTrue);
      await tester.tap(find.byKey(const ValueKey('nav-agenda')));
      await tester.pumpAndSettle();
      await reveal(tester, find.textContaining('Hospital Mía necesita'));
      expect(find.byKey(const ValueKey('agenda-appointment-1')), findsNothing);
      await tester.tap(find.byKey(const ValueKey('nav-patients')));
      await tester.pumpAndSettle();
      await reveal(tester, find.text('Paciente sintético'));
      expect(session.ready, isTrue);
      expect(session.api.hasSession, isTrue);
    },
  );

  testWidgets(
    'Error de red no reemplaza por datos de demostración y permite reintento explícito',
    (tester) async {
      var fail = true;
      final transport = clinicalTransport(
        override: (request) {
          if (fail && request.uri.path.endsWith('/patients/')) {
            throw const ClinicalFailure('network_unavailable');
          }
          return null;
        },
      );
      final session = ClinicalSessionController(fixtures.testClient(transport));
      addTearDown(session.dispose);
      await pumpConnected(tester, session);
      await tester.tap(find.byKey(const ValueKey('nav-patients')));
      await tester.pumpAndSettle();
      expect(find.text('Paciente sintético'), findsNothing);
      expect(find.byKey(const Key('preview-banner')), findsNothing);
      await reveal(tester, find.text('Volver a intentar'));
      fail = false;
      await tester.tap(find.text('Volver a intentar'));
      await tester.pumpAndSettle();
      await reveal(tester, find.text('Paciente sintético'));
      expect(tester.takeException(), isNull);
    },
  );

  testWidgets(
    'Cero capacidades oculta accesos y no consulta endpoints clínicos',
    (tester) async {
      final transport = clinicalTransport(capabilities: false);
      final session = ClinicalSessionController(fixtures.testClient(transport));
      addTearDown(session.dispose);
      await pumpConnected(tester, session);
      expect(find.byKey(const ValueKey('nav-patients')), findsNothing);
      expect(find.byKey(const ValueKey('nav-agenda')), findsNothing);
      expect(
        transport.requests.any(
          (r) =>
              r.uri.path.endsWith('/patients/') ||
              r.uri.path.endsWith('/agenda/'),
        ),
        isFalse,
      );
    },
  );

  testWidgets(
    'Carga, búsqueda en servidor y paginación mantienen sólo la página vigente',
    (tester) async {
      final first = Completer<ClinicalResponse>();
      var initial = true;
      final transport = clinicalTransport(
        override: (request) {
          if (!request.uri.path.endsWith('/patients/')) return null;
          if (initial) {
            initial = false;
            return first.future;
          }
          final page = int.parse(request.uri.queryParameters['page']!);
          final query = request.uri.queryParameters['q']!;
          final result = fixtures.testPatients(
            page: page,
            more: page == 1,
            name: query.isEmpty ? 'Página sintética $page' : 'Resultado $query',
          );
          (result['meta'] as Map)['total'] = 30;
          return fixtures.jsonResponse(result);
        },
      );
      final session = ClinicalSessionController(fixtures.testClient(transport));
      addTearDown(session.dispose);
      await tester.pumpWidget(
        ClinicNativeApp(config: session.api.config, session: session),
      );
      await tester.runAsync(
        () => session.login(username: 'synthetic', password: 'secret'),
      );
      await tester.pump();
      await tester.tap(find.byKey(const ValueKey('nav-patients')));
      await tester.pump(const Duration(milliseconds: 300));
      expect(find.text('Consultando datos…'), findsOneWidget);
      expect(find.textContaining('No encontramos pacientes'), findsNothing);
      first.complete(
        fixtures.jsonResponse(
          fixtures.testPatients(more: true, name: 'Página sintética 1'),
        ),
      );
      await tester.pumpAndSettle();
      await reveal(tester, find.text('Ver siguientes'));
      await tester.tap(find.text('Ver siguientes'));
      await tester.pumpAndSettle();
      await reveal(tester, find.text('Página sintética 2'));
      expect(find.text('Página sintética 1'), findsNothing);
      await reveal(tester, find.byKey(const Key('patient-search')));
      await tester.enterText(
        find.byKey(const Key('patient-search')),
        'consulta',
      );
      await tester.pump(const Duration(milliseconds: 301));
      await tester.pumpAndSettle();
      await reveal(tester, find.text('Resultado consulta'));
      expect(transport.requests.last.uri.queryParameters['page'], '1');
      expect(transport.requests.last.uri.queryParameters['q'], 'consulta');
      expect(find.text('Página sintética 2'), findsNothing);
      expect(tester.takeException(), isNull);
    },
  );

  testWidgets(
    'Agenda real busca anteriores sin refiltrar por el día y muestra virtual+pagada a 320px texto grande',
    (tester) async {
      final transport = clinicalTransport(
        override: (request) {
          if (!request.uri.path.endsWith('/agenda/')) return null;
          final payload = fixtures.testAgenda(
            day: request.uri.queryParameters['date']!,
          );
          final item = (payload['data'] as Map)['items'][0] as Map;
          item['paid'] = true;
          item['courtesy'] = false;
          item['service'] = 'Consulta';
          item['professional'] = 'Profesional autorizado';
          if (request.uri.queryParameters['q']!.isNotEmpty) {
            item['patient_name'] = 'Cita anterior sintética';
            item['starts_at'] = '2026-11-05T09:00:00';
            item['ends_at'] = '2026-11-05T10:00:00';
          }
          return fixtures.jsonResponse(payload);
        },
      );
      final session = ClinicalSessionController(fixtures.testClient(transport));
      addTearDown(session.dispose);
      await pumpConnected(tester, session, width: 320, textScale: 1.7);
      await tester.tap(find.byKey(const ValueKey('nav-agenda')));
      await tester.pumpAndSettle();
      await reveal(tester, find.byKey(const Key('agenda-patient-search')));
      await tester.enterText(
        find.byKey(const Key('agenda-patient-search')),
        'anterior',
      );
      await tester.pump(const Duration(milliseconds: 301));
      await tester.pumpAndSettle();
      await reveal(tester, find.text('Cita anterior sintética'));
      expect(find.text('VIRTUAL'), findsOneWidget);
      expect(find.text('PAGADA'), findsOneWidget);
      expect(find.text('05/11/2026'), findsOneWidget);
      expect(transport.requests.last.uri.queryParameters['q'], 'anterior');
      expect(tester.takeException(), isNull);
    },
  );

  testWidgets(
    'Detalle de Agenda en memoria desaparece cuando cambia autorización del origen',
    (tester) async {
      final transport = clinicalTransport(company: 'serviciosmedicos');
      final session = ClinicalSessionController(fixtures.testClient(transport))
        ..selectedCompany = 'serviciosmedicos';
      addTearDown(session.dispose);
      await pumpConnected(tester, session);
      await tester.tap(find.byKey(const ValueKey('nav-agenda')));
      await tester.pumpAndSettle();
      await reveal(tester, find.byKey(const ValueKey('agenda-appointment-1')));
      await tester.tap(find.byTooltip('Ver detalle de la cita'));
      await tester.pumpAndSettle();
      expect(find.text('Detalle de la cita'), findsOneWidget);
      session.invalidateSource(
        const ClinicalFailure('source_access_denied', status: 403),
      );
      await tester.pumpAndSettle();
      expect(find.text('Detalle de la cita'), findsNothing);
      expect(find.text('Paciente sintético'), findsNothing);
      expect(find.textContaining('Hospital Mía necesita'), findsWidgets);
      expect(session.ready, isTrue);
      await tester.tap(find.text('Cerrar'));
      await tester.pumpAndSettle();
      await tester.tap(find.byKey(const ValueKey('nav-patients')));
      await tester.pumpAndSettle();
      await reveal(tester, find.text('Paciente sintético'));
      expect(session.api.hasSession, isTrue);
      expect(tester.takeException(), isNull);
    },
  );
}
