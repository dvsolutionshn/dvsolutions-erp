import 'dart:async';
import 'dart:convert';

import 'package:clinica_mobile/src/clinical_api.dart';
import 'package:clinica_mobile/src/clinical_state.dart';
import 'package:clinica_mobile/src/models.dart';
import 'package:clinica_mobile/src/screens/clinical_login_screen.dart';
import 'package:clinica_mobile/src/theme.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

final _now = DateTime.utc(2026, 12, 10, 12);

Map<String, Object> _company(String slug) {
  final company = clinicCompanies.firstWhere((item) => item.slug == slug);
  return {'slug': slug, 'name': company.name, 'initial': company.initial};
}

ClinicalResponse _response(Map<String, Object> body, [int status = 200]) =>
    ClinicalResponse(status, const {
      'content-type': 'application/json',
    }, utf8.encode(jsonEncode(body)));

class _MockTransport implements ClinicalTransport {
  final requests = <ClinicalRequest>[];
  FutureOr<ClinicalResponse> Function(ClinicalRequest)? handler;
  String selected = 'hospital_mia';

  @override
  Future<ClinicalResponse> send(ClinicalRequest request) async {
    requests.add(request);
    if (handler != null) return handler!(request);
    if (request.uri.path.endsWith('auth/login/')) {
      selected = (jsonDecode(request.body!) as Map)['company_slug'] as String;
      return _response({
        'ok': true,
        'token': 'cln_0123456789abcdef0123456789abcdef',
        'expires_at': _now.add(const Duration(hours: 2)).toIso8601String(),
        'company': _company(selected),
        'user': {'id': 1, 'display_name': 'Usuario sintético'},
        'companies': [_company(selected)],
      });
    }
    if (request.uri.path.endsWith('bootstrap/')) {
      return _response({
        'ok': true,
        'company': _company(selected),
        'user': {'id': 1, 'display_name': 'Usuario sintético'},
        'companies': [_company(selected)],
        'capabilities': {
          'patients_list': false,
          'patient_detail': false,
          'agenda_read': false,
        },
      });
    }
    return _response({'ok': true});
  }
}

class _FakeVault implements DeviceCredentialVault {
  int writes = 0;
  @override
  Future<String?> read(Uri origin, String username, String company) async =>
      null;
  @override
  Future<void> write(
    Uri origin,
    String username,
    String company,
    String value,
  ) async {
    writes++;
  }
}

class _Fixture {
  _Fixture() {
    session = ClinicalSessionController(
      ClinicalApiClient(
        config: ClinicalApiConfig.parse(
          'https://clinic.example.test',
          enabled: true,
        ),
        transport: transport,
        vault: vault,
        now: () => _now,
      ),
    );
  }
  final transport = _MockTransport();
  final vault = _FakeVault();
  late final ClinicalSessionController session;
}

Future<void> _mount(
  WidgetTester tester,
  _Fixture fixture, {
  VoidCallback? preview,
  double scale = 1,
}) => tester.pumpWidget(
  MaterialApp(
    theme: buildClinicTheme(),
    builder: (context, child) => MediaQuery(
      data: MediaQuery.of(context)
          .copyWith(textScaler: TextScaler.linear(scale)),
      child: child!,
    ),
    home: ClinicalLoginScreen(session: fixture.session, onPreview: preview),
  ),
);

Future<void> _enter(WidgetTester tester, String key, String value) async {
  final field = find.byKey(Key(key));
  await tester.ensureVisible(field);
  await tester.pumpAndSettle();
  await tester.enterText(field, value);
}

Future<void> _submit(WidgetTester tester) async {
  await tester.ensureVisible(find.byKey(const Key('login-submit')));
  await tester.pumpAndSettle();
  await tester.tap(find.byKey(const Key('login-submit')));
  await tester.pump();
}

void main() {
  testWidgets(
    'Login is explicit and preserves password exactly without saving',
    (tester) async {
      final fixture = _Fixture();
      addTearDown(fixture.session.dispose);
      await _mount(tester, fixture);
      expect(fixture.transport.requests, isEmpty);
      expect(find.byKey(const Key('login-preview')), findsNothing);
      expect(
        tester
            .widget<AutofillGroup>(find.byType(AutofillGroup))
            .onDisposeAction,
        AutofillContextAction.cancel,
      );
      await _enter(tester, 'login-username', '  usuario.sintetico  ');
      await _enter(tester, 'login-password', '  Clave sintética!  ');
      final password = tester
          .widget<TextFormField>(find.byKey(const Key('login-password')))
          .controller!;
      await _submit(tester);
      await tester.pumpAndSettle();
      final payload = jsonDecode(fixture.transport.requests.first.body!) as Map;
      expect(payload['company_slug'], 'hospital_mia');
      expect(payload['username'], 'usuario.sintetico');
      expect(payload['password'], '  Clave sintética!  ');
      expect(payload.containsKey('device_code'), isFalse);
      expect(password.text, isEmpty);
      expect(fixture.vault.writes, 0);
      expect(fixture.session.ready, isTrue);
      expect(fixture.transport.requests.length, 2);
      expect(tester.takeException(), isNull);
      fixture.session.logout();
      await tester.pumpAndSettle();
    },
  );

  testWidgets(
    'Busy login clears secrets immediately and disables all controls',
    (tester) async {
      final fixture = _Fixture();
      addTearDown(fixture.session.dispose);
      final pending = Completer<ClinicalResponse>();
      fixture.transport.handler = (_) => pending.future;
      await _mount(tester, fixture);
      await _enter(tester, 'login-username', 'usuario.sintetico');
      await _enter(tester, 'login-password', 'Clave sintética!');
      await tester.ensureVisible(
        find.byKey(const Key('login-device-expansion')),
      );
      await tester.pumpAndSettle();
      await tester.tap(find.byKey(const Key('login-device-expansion')));
      await tester.pumpAndSettle();
      await _enter(tester, 'login-device-code', 'CODIGO-SINTETICO');
      final password = tester
          .widget<TextFormField>(find.byKey(const Key('login-password')))
          .controller!;
      final code = tester
          .widget<TextFormField>(find.byKey(const Key('login-device-code')))
          .controller!;
      await _submit(tester);
      expect(password.text, isEmpty);
      expect(code.text, isEmpty);
      expect(
        tester
            .widget<FilledButton>(find.byKey(const Key('login-submit')))
            .onPressed,
        isNull,
      );
      expect(
        tester
            .widget<DropdownButtonFormField<String>>(
              find.byType(DropdownButtonFormField<String>),
            )
            .onChanged,
        isNull,
      );
      expect(
        tester
            .widget<TextFormField>(find.byKey(const Key('login-username')))
            .enabled,
        isFalse,
      );
      expect(find.byKey(const Key('login-progress')), findsOneWidget);
      expect(
        tester
            .widget<TextFormField>(find.byKey(const Key('login-device-code')))
            .enabled,
        isFalse,
      );
      expect(
        tester
            .widget<TextFormField>(find.byKey(const Key('login-device-name')))
            .enabled,
        isFalse,
      );
      expect(fixture.transport.requests.length, 1);
      pending.complete(
        _response({
          'ok': false,
          'code': 'invalid_credentials',
          'error': 'DO NOT DISPLAY RAW SERVICE TEXT',
        }, 401),
      );
      await tester.pumpAndSettle();
      expect(
        find.text('No se pudo iniciar sesión con esos datos.'),
        findsOneWidget,
      );
      expect(find.text('DO NOT DISPLAY RAW SERVICE TEXT'), findsNothing);
      expect(password.text, isEmpty);
      expect(code.text, isEmpty);
      expect(tester.takeException(), isNull);
    },
  );

  testWidgets(
    'Preselected company is respected and changing it clears secrets only',
    (tester) async {
      final fixture = _Fixture();
      addTearDown(fixture.session.dispose);
      fixture.session.selectedCompany = 'medical_spa';
      await _mount(tester, fixture);
      expect(find.text('Medical Spa'), findsOneWidget);
      await _enter(tester, 'login-username', 'usuario.sintetico');
      await _enter(tester, 'login-password', 'Clave sintética!');
      final password = tester
          .widget<TextFormField>(find.byKey(const Key('login-password')))
          .controller!;
      await tester.ensureVisible(
        find.byKey(const Key('login-device-expansion')),
      );
      await tester.pumpAndSettle();
      await tester.tap(find.byKey(const Key('login-device-expansion')));
      await tester.pumpAndSettle();
      await _enter(tester, 'login-device-code', 'CODIGO-SINTETICO');
      final code = tester
          .widget<TextFormField>(find.byKey(const Key('login-device-code')))
          .controller!;
      await tester.ensureVisible(find.byType(DropdownButtonFormField<String>));
      await tester.pumpAndSettle();
      await tester.tap(find.byType(DropdownButtonFormField<String>));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Servicios Médicos').last);
      await tester.pumpAndSettle();
      expect(fixture.session.selectedCompany, 'serviciosmedicos');
      expect(password.text, isEmpty);
      expect(code.text, isEmpty);
      expect(
        tester
            .widget<TextFormField>(find.byKey(const Key('login-username')))
            .controller!
            .text,
        'usuario.sintetico',
      );
      expect(fixture.transport.requests, isEmpty);
    },
  );

  testWidgets(
    'Explicit enrollment sends pre-issued code and device name only on submit',
    (tester) async {
      final fixture = _Fixture();
      addTearDown(fixture.session.dispose);
      await _mount(tester, fixture);
      await _enter(tester, 'login-username', 'usuario.sintetico');
      await _enter(tester, 'login-password', 'Clave sintética!');
      await tester.ensureVisible(
        find.byKey(const Key('login-device-expansion')),
      );
      await tester.pumpAndSettle();
      await tester.tap(find.byKey(const Key('login-device-expansion')));
      await tester.pumpAndSettle();
      await _enter(tester, 'login-device-code', ' CODIGO-SINTETICO ');
      await _enter(tester, 'login-device-name', 'Teléfono sintético');
      expect(fixture.transport.requests, isEmpty);
      await _submit(tester);
      await tester.pumpAndSettle();
      final payload = jsonDecode(fixture.transport.requests.first.body!) as Map;
      expect(payload['device_code'], 'CODIGO-SINTETICO');
      expect(payload['device_name'], 'Teléfono sintético');
      expect(fixture.vault.writes, 0);
      fixture.session.logout();
      await tester.pumpAndSettle();
    },
  );

  testWidgets(
    'Preview requires an explicit optional action and never starts a request',
    (tester) async {
      final fixture = _Fixture();
      addTearDown(fixture.session.dispose);
      var preview = 0;
      await _mount(tester, fixture, preview: () => preview++);
      await tester.ensureVisible(find.byKey(const Key('login-preview')));
      await tester.pumpAndSettle();
      await tester.tap(find.byKey(const Key('login-preview')));
      expect(preview, 1);
      expect(fixture.transport.requests, isEmpty);
    },
  );

  testWidgets(
    'Login remains scrollable at 320px and text scale 2 with enrollment',
    (tester) async {
      final fixture = _Fixture();
      addTearDown(fixture.session.dispose);
      tester.view.physicalSize = const Size(320, 720);
      tester.view.devicePixelRatio = 1;
      addTearDown(tester.view.resetPhysicalSize);
      addTearDown(tester.view.resetDevicePixelRatio);
      await _mount(tester, fixture, scale: 2, preview: () {});
      expect(tester.takeException(), isNull);
      await tester.ensureVisible(find.byType(DropdownButtonFormField<String>));
      await tester.pumpAndSettle();
      await tester.tap(find.byType(DropdownButtonFormField<String>));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Servicios Médicos').last);
      await tester.pumpAndSettle();
      expect(tester.takeException(), isNull);
      await tester.ensureVisible(
        find.byKey(const Key('login-device-expansion')),
      );
      await tester.pumpAndSettle();
      await tester.tap(find.byKey(const Key('login-device-expansion')));
      await tester.pumpAndSettle();
      await tester.ensureVisible(find.byKey(const Key('login-submit')));
      await tester.pumpAndSettle();
      final size = tester.getSize(find.byKey(const Key('login-submit')));
      expect(size.height, greaterThanOrEqualTo(48));
      expect(size.width, lessThanOrEqualTo(320));
      expect(tester.takeException(), isNull);
      expect(fixture.transport.requests, isEmpty);
    },
  );
}
