import 'dart:convert';

import 'package:clinica_mobile/src/app.dart';
import 'package:clinica_mobile/src/clinical_api.dart';
import 'package:clinica_mobile/src/clinical_form_models.dart';
import 'package:clinica_mobile/src/clinical_state.dart';
import 'package:clinica_mobile/src/models.dart';
import 'package:clinica_mobile/src/screens/clinical_form_screen.dart';
import 'package:clinica_mobile/src/theme.dart';
import 'package:flutter/material.dart';
import 'package:flutter_localizations/flutter_localizations.dart';
import 'package:flutter_test/flutter_test.dart';

import 'native_api_client_test.dart' as fixtures;
import 'native_forms_test.dart' as forms;

Future<ClinicalSessionController> pumpForm(
  WidgetTester tester,
  fixtures.FakeClinicalTransport transport, {
  String company = 'hospital_mia',
  ClinicalFormResource resource = ClinicalFormResource.patient,
  String? id,
  double width = 390,
  double scale = 1,
}) async {
  tester.view.physicalSize = Size(width, 900);
  tester.view.devicePixelRatio = 1;
  tester.platformDispatcher.textScaleFactorTestValue = scale;
  addTearDown(tester.view.resetPhysicalSize);
  addTearDown(tester.view.resetDevicePixelRatio);
  addTearDown(tester.platformDispatcher.clearTextScaleFactorTestValue);
  final session = await tester.runAsync(
    () => forms.nativeSession(transport, company: company),
  );
  addTearDown(session!.dispose);
  await tester.pumpWidget(
    MaterialApp(
      theme: buildClinicTheme(),
      locale: const Locale('es'),
      supportedLocales: const [Locale('es')],
      localizationsDelegates: GlobalMaterialLocalizations.delegates,
      home: Builder(
        builder: (context) => Scaffold(
          body: Center(
            child: FilledButton(
              onPressed: () => showClinicalForm(
                context,
                session: session,
                resource: resource,
                id: id,
              ),
              child: const Text('Abrir formulario'),
            ),
          ),
        ),
      ),
    ),
  );
  await tester.tap(find.text('Abrir formulario'));
  await tester.pumpAndSettle();
  return session;
}

Future<void> revealForm(WidgetTester tester, Finder target) async {
  await tester.scrollUntilVisible(
    target,
    230,
    scrollable: find
        .byWidgetPredicate(
          (widget) =>
              widget is Scrollable &&
              widget.axisDirection == AxisDirection.down,
        )
        .last,
  );
  await tester.pumpAndSettle();
}

void main() {
  testWidgets(
    'Respuesta inválida tras guardar deja aviso sinPHI al volver a login y hasta reconocimiento',
    (tester) async {
      final transport = forms.nativeTransport(
        override: (request) =>
            request.method == 'POST' && request.uri.path.endsWith('/patients/')
            ? fixtures.jsonResponse({
                'ok': true,
                'company': fixtures.testCompany(),
                'data': {'saved': true},
              })
            : null,
      );
      final session = await tester.runAsync(
        () => forms.nativeSession(transport),
      );
      addTearDown(session!.dispose);
      await tester.pumpWidget(
        ClinicNativeApp(config: session.api.config, session: session),
      );
      await tester.pumpAndSettle();
      await tester.tap(find.byKey(const ValueKey('nav-patients')));
      await tester.pumpAndSettle();
      await tester.scrollUntilVisible(
        find.text('Crear paciente'),
        240,
        scrollable: find
            .byWidgetPredicate(
              (widget) =>
                  widget is Scrollable &&
                  widget.axisDirection == AxisDirection.down,
            )
            .first,
      );
      await tester.tap(find.text('Crear paciente'));
      await tester.pumpAndSettle();
      await revealForm(
        tester,
        find.byKey(const ValueKey('native-field-primer_nombre')),
      );
      await tester.enterText(
        find.byKey(const ValueKey('native-field-primer_nombre')),
        'Dato temporal',
      );
      await revealForm(tester, find.byKey(const Key('native-form-submit')));
      await tester.tap(find.byKey(const Key('native-form-submit')));
      await tester.pumpAndSettle();
      expect(find.byKey(const Key('login-password')), findsOneWidget);
      expect(find.byKey(const Key('native-save-unconfirmed')), findsOneWidget);
      expect(find.text('Dato temporal'), findsNothing);
      await tester.runAsync(
        () => session.login(username: 'synthetic', password: 'synthetic'),
      );
      await tester.pumpAndSettle();
      await tester.tap(find.byKey(const ValueKey('nav-patients')));
      await tester.pumpAndSettle();
      await tester.scrollUntilVisible(
        find.text('Crear paciente'),
        240,
        scrollable: find
            .byWidgetPredicate(
              (widget) =>
                  widget is Scrollable &&
                  widget.axisDirection == AxisDirection.down,
            )
            .last,
      );
      await tester.tap(find.text('Crear paciente'));
      await tester.pumpAndSettle();
      expect(find.text('Primero revisá el guardado anterior'), findsOneWidget);
      expect(find.byType(ClinicalFormScreen), findsNothing);
      await tester.tap(find.text('Entendido'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Ya revisé'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Sí, ya revisé'));
      await tester.pumpAndSettle();
      expect(session.saveWarning, isNull);
      expect(find.byKey(const Key('native-save-unconfirmed')), findsNothing);
      expect(
        transport.requests
            .where(
              (r) => r.method == 'POST' && r.uri.path.endsWith('/patients/'),
            )
            .length,
        1,
      );
      expect(tester.takeException(), isNull);
    },
  );
  testWidgets(
    'Cerrar guardado ambiguo exige confirmación fuerte y nunca repite POST',
    (tester) async {
      final transport = forms.nativeTransport(
        override: (request) {
          if (request.method == 'POST' &&
              request.uri.path.endsWith('/patients/')) {
            throw const ClinicalFailure('network_unavailable');
          }
          return null;
        },
      );
      await pumpForm(tester, transport);
      await revealForm(
        tester,
        find.byKey(const ValueKey('native-field-primer_nombre')),
      );
      await tester.enterText(
        find.byKey(const ValueKey('native-field-primer_nombre')),
        'Nombre temporal',
      );
      await revealForm(tester, find.byKey(const Key('native-form-submit')));
      await tester.tap(find.byKey(const Key('native-form-submit')));
      await tester.pumpAndSettle();
      await tester.tap(find.byKey(const Key('native-form-close')));
      await tester.pumpAndSettle();
      expect(find.text('Guardado sin confirmar'), findsOneWidget);
      expect(find.textContaining('podría haber guardado'), findsOneWidget);
      await tester.tap(find.text('Seguir verificando'));
      await tester.pumpAndSettle();
      expect(find.byType(ClinicalFormScreen), findsOneWidget);
      await tester.tap(find.byKey(const Key('native-form-close')));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Cerrar y consultar'));
      await tester.pumpAndSettle();
      expect(find.byType(ClinicalFormScreen), findsNothing);
      expect(
        transport.requests
            .where(
              (request) =>
                  request.method == 'POST' &&
                  request.uri.path.endsWith('/patients/'),
            )
            .length,
        1,
      );
      expect(tester.takeException(), isNull);
    },
  );
  testWidgets(
    'Rol con edición administrativa sin permiso de ficha edita desde su fila',
    (tester) async {
      final transport = forms.nativeTransport(
        override: (request) {
          if (request.uri.path.endsWith('/bootstrap/')) {
            final bootstrap = forms.nativeBootstrap();
            bootstrap['capabilities']['patient_detail'] = false;
            return fixtures.jsonResponse(bootstrap);
          }
          if (request.uri.path.endsWith('/patients/') &&
              request.method == 'GET') {
            final page = fixtures.testPatients(detail: false);
            page['data']['items'][0]['can_edit'] = true;
            return fixtures.jsonResponse(page);
          }
          return null;
        },
      );
      final session = await tester.runAsync(
        () => forms.nativeSession(transport),
      );
      addTearDown(session!.dispose);
      await tester.pumpWidget(
        ClinicNativeApp(config: session.api.config, session: session),
      );
      await tester.pumpAndSettle();
      await tester.tap(find.byKey(const ValueKey('nav-patients')));
      await tester.pumpAndSettle();
      await tester.scrollUntilVisible(
        find.byKey(const ValueKey('edit-patient-row-1')),
        230,
        scrollable: find
            .byWidgetPredicate(
              (widget) =>
                  widget is Scrollable &&
                  widget.axisDirection == AxisDirection.down,
            )
            .first,
      );
      await tester.tap(find.byKey(const ValueKey('edit-patient-row-1')));
      await tester.pumpAndSettle();
      expect(find.byType(ClinicalFormScreen), findsOneWidget);
      expect(find.text('Editar paciente'), findsWidgets);
      expect(
        transport.requests.any(
          (request) => request.uri.path.endsWith('/patients/1/'),
        ),
        isFalse,
      );
      expect(
        transport.requests.any(
          (request) => request.uri.path.endsWith('/patients/1/form/'),
        ),
        isTrue,
      );
      expect(find.text('Historia clínica'), findsNothing);
      expect(tester.takeException(), isNull);
    },
  );
  for (final company in clinicCompanies) {
    testWidgets(
      'Crear paciente nativo ${company.slug} a320px conserva estilo y sólo envía valores editables',
      (tester) async {
        final transport = forms.nativeTransport(company: company.slug);
        await pumpForm(tester, transport, company: company.slug, width: 320);
        expect(find.text(company.name), findsOneWidget);
        expect(find.text('Datos generales'), findsOneWidget);
        await revealForm(
          tester,
          find.byKey(const ValueKey('native-field-primer_nombre')),
        );
        await tester.enterText(
          find.byKey(const ValueKey('native-field-primer_nombre')),
          'Nombre de prueba',
        );
        await revealForm(tester, find.byKey(const Key('native-form-submit')));
        await tester.tap(find.byKey(const Key('native-form-submit')));
        await tester.pumpAndSettle();
        expect(find.text('Abrir formulario'), findsOneWidget);
        expect(find.byType(ClinicalFormScreen), findsNothing);
        final writes = transport.requests
            .where(
              (r) => r.method == 'POST' && r.uri.path.endsWith('/patients/'),
            )
            .toList();
        expect(writes.length, 1);
        final fields = jsonDecode(writes.single.body!)['fields'] as Map;
        expect(fields['primer_nombre'], 'Nombre de prueba');
        expect(fields.containsKey('expediente_codigo'), isFalse);
        expect(fields.containsKey('foto_perfil'), isFalse);
        expect(tester.takeException(), isNull);
      },
    );
  }

  testWidgets('Error422 no pierde campos y se presenta como texto, sin HTML', (
    tester,
  ) async {
    final transport = forms.nativeTransport(
      override: (request) =>
          request.method == 'POST' && request.uri.path.endsWith('/patients/')
          ? fixtures.jsonResponse({
              'ok': false,
              'code': 'validation_error',
              'field_errors': {
                'primer_nombre': ['Revisá este nombre.'],
              },
              'non_field_errors': ['No se guardó ningún cambio.'],
            }, 422)
          : null,
    );
    await pumpForm(tester, transport);
    await revealForm(
      tester,
      find.byKey(const ValueKey('native-field-primer_nombre')),
    );
    await tester.enterText(
      find.byKey(const ValueKey('native-field-primer_nombre')),
      'Nombre preservado',
    );
    await revealForm(tester, find.byKey(const Key('native-form-submit')));
    await tester.tap(find.byKey(const Key('native-form-submit')));
    await tester.pumpAndSettle();
    await revealForm(
      tester,
      find.byKey(const ValueKey('native-field-primer_nombre')),
    );
    expect(
      tester
          .widget<TextFormField>(
            find.byKey(const ValueKey('native-field-primer_nombre')),
          )
          .controller!
          .text,
      'Nombre preservado',
    );
    expect(find.text('Revisá este nombre.'), findsOneWidget);
    expect(tester.takeException(), isNull);
  });

  testWidgets(
    'Cita usa lookup nativo sin salir, conserva duración y virtual+pagada independientes',
    (tester) async {
      final transport = forms.nativeTransport();
      await pumpForm(
        tester,
        transport,
        resource: ClinicalFormResource.appointment,
        width: 320,
        scale: 1.6,
      );
      await revealForm(tester, find.text('Buscar paciente'));
      await tester.tap(find.text('Buscar paciente'));
      await tester.pumpAndSettle();
      await tester.enterText(
        find.byKey(const Key('native-relation-search')),
        'nombre',
      );
      await tester.pump(const Duration(milliseconds: 301));
      await tester.pumpAndSettle();
      expect(transport.requests.last.uri.queryParameters['q'], 'nombre');
      await tester.tap(find.text('Paciente sintético'));
      await tester.pumpAndSettle();
      await revealForm(
        tester,
        find.byKey(const ValueKey('native-field-duracion_minutos')),
      );
      expect(
        tester
            .widget<TextFormField>(
              find.byKey(const ValueKey('native-field-duracion_minutos')),
            )
            .controller!
            .text,
        '60',
      );
      await revealForm(tester, find.byKey(const Key('native-form-submit')));
      await tester.tap(find.byKey(const Key('native-form-submit')));
      await tester.pumpAndSettle();
      final body = jsonDecode(transport.requests.last.body!) as Map;
      expect(body['fields']['virtual'], isTrue);
      expect(body['fields']['pagada'], isTrue);
      expect(body['fields']['cortesia'], isFalse);
      expect(body['fields']['duracion_minutos'], '60');
      expect(body['fields']['paciente'], '1');
      expect(tester.takeException(), isNull);
    },
  );

  testWidgets(
    'Picker fecha/hora nativo conserva hora de clínica sin Z ni offset',
    (tester) async {
      final transport = forms.nativeTransport();
      await pumpForm(
        tester,
        transport,
        resource: ClinicalFormResource.appointment,
        id: '5',
      );
      await revealForm(
        tester,
        find.byKey(const ValueKey('native-field-fecha_hora')),
      );
      await tester.tap(find.byKey(const ValueKey('native-field-fecha_hora')));
      await tester.pumpAndSettle();
      expect(find.byType(DatePickerDialog), findsOneWidget);
      await tester.tap(find.text('Seleccionar'));
      await tester.pumpAndSettle();
      expect(find.byType(TimePickerDialog), findsOneWidget);
      await tester.tap(find.text('Seleccionar'));
      await tester.pumpAndSettle();
      expect(
        tester
            .widget<TextFormField>(
              find.byKey(const ValueKey('native-field-fecha_hora')),
            )
            .controller!
            .text,
        '2026-12-10T09:00',
      );
      await revealForm(tester, find.byKey(const Key('native-form-submit')));
      await tester.tap(find.byKey(const Key('native-form-submit')));
      await tester.pumpAndSettle();
      final body = jsonDecode(transport.requests.last.body!) as Map;
      expect(body['fields']['fecha_hora'], '2026-12-10T09:00');
      expect(tester.takeException(), isNull);
    },
  );

  testWidgets(
    'Suspensión descarta formulario y controles aunque haya teclado o lookup abierto',
    (tester) async {
      final transport = forms.nativeTransport();
      final session = await pumpForm(tester, transport);
      await revealForm(
        tester,
        find.byKey(const ValueKey('native-field-primer_nombre')),
      );
      await tester.enterText(
        find.byKey(const ValueKey('native-field-primer_nombre')),
        'Dato privado temporal',
      );
      session.suspend();
      tester.testTextInput.updateEditingValue(
        const TextEditingValue(
          text: 'Evento tardío de teclado',
          selection: TextSelection.collapsed(offset: 0),
          composing: TextRange(start: 0, end: 6),
        ),
      );
      await tester.pumpAndSettle();
      expect(find.text('Dato privado temporal'), findsNothing);
      expect(find.byType(TextFormField), findsNothing);
      expect(
        find.textContaining('Los datos sin guardar se quitaron'),
        findsOneWidget,
      );
      expect(
        transport.requests.where(
          (r) => r.method == 'POST' && r.uri.path.endsWith('/patients/'),
        ),
        isEmpty,
      );
      expect(tester.takeException(), isNull);
    },
  );

  testWidgets(
    'Acciones reales sólo aparecen con capability y can_edit del servidor',
    (tester) async {
      final transport = forms.nativeTransport();
      final session = await tester.runAsync(
        () => forms.nativeSession(transport),
      );
      addTearDown(session!.dispose);
      await tester.pumpWidget(
        ClinicNativeApp(config: session.api.config, session: session),
      );
      await tester.pumpAndSettle();
      await tester.tap(find.byKey(const ValueKey('nav-patients')));
      await tester.pumpAndSettle();
      await tester.scrollUntilVisible(
        find.text('Paciente sintético'),
        230,
        scrollable: find.byType(Scrollable).first,
      );
      await tester.tap(find.text('Paciente sintético'));
      await tester.pumpAndSettle();
      await revealForm(tester, find.byKey(const Key('edit-native-patient')));
      await tester.tap(find.byKey(const Key('edit-native-patient')));
      await tester.pumpAndSettle();
      expect(find.text('Editar paciente'), findsWidgets);
      expect(find.text('Nombre anterior'), findsOneWidget);
      session.logout();
      await tester.pumpAndSettle();
      expect(find.byType(ClinicalFormScreen), findsNothing);
      expect(find.text('Nombre anterior'), findsNothing);
      expect(find.byKey(const Key('login-password')), findsOneWidget);
      expect(tester.takeException(), isNull);
    },
  );
}
