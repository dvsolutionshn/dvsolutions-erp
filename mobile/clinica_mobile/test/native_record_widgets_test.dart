import 'dart:convert';

import 'package:clinica_mobile/src/app.dart';
import 'package:clinica_mobile/src/clinical_form_models.dart';
import 'package:clinica_mobile/src/clinical_state.dart';
import 'package:clinica_mobile/src/models.dart';
import 'package:clinica_mobile/src/screens/clinical_form_screen.dart';
import 'package:clinica_mobile/src/screens/clinical_record_screen.dart';
import 'package:clinica_mobile/src/theme.dart';
import 'package:flutter/material.dart';
import 'package:flutter_localizations/flutter_localizations.dart';
import 'package:flutter_test/flutter_test.dart';

import 'native_api_client_test.dart' as fixtures;
import 'native_records_test.dart' as records;

Future<ClinicalSessionController> pumpRecord(
  WidgetTester tester,
  fixtures.FakeClinicalTransport transport, {
  String company = 'hospital_mia',
  double width = 390,
  double scale = 1,
  bool connected = false,
}) async {
  tester.view.physicalSize = Size(width, 900);
  tester.view.devicePixelRatio = 1;
  tester.platformDispatcher.textScaleFactorTestValue = scale;
  addTearDown(tester.view.resetPhysicalSize);
  addTearDown(tester.view.resetDevicePixelRatio);
  addTearDown(tester.platformDispatcher.clearTextScaleFactorTestValue);
  final session = await tester.runAsync(
    () => records.recordSession(transport, company: company),
  );
  addTearDown(session!.dispose);
  await tester.pumpWidget(
    connected
        ? ClinicNativeApp(config: session.api.config, session: session)
        : MaterialApp(
            theme: buildClinicTheme(),
            locale: const Locale('es'),
            supportedLocales: const [Locale('es')],
            localizationsDelegates: GlobalMaterialLocalizations.delegates,
            home: ClinicalRecordScreen(session: session, patientId: '1'),
          ),
  );
  await tester.pumpAndSettle();
  return session;
}

Future<void> revealRecord(WidgetTester tester, Finder finder) async {
  await tester.scrollUntilVisible(
    finder,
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
  for (final company in clinicCompanies) {
    testWidgets(
      'Expediente nativo ${company.slug} conserva tarjetas y separa historia general/notas',
      (tester) async {
        final transport = records.recordTransport(company: company.slug);
        await pumpRecord(tester, transport, company: company.slug, width: 320);
        expect(find.byKey(const Key('record-patient-name')), findsOneWidget);
        await revealRecord(
          tester,
          find.byKey(const Key('open-general-record')),
        );
        await tester.tap(find.byKey(const Key('open-general-record')));
        await tester.pumpAndSettle();
        expect(
          find.text('Historia anamnésica · sólo consulta'),
          findsOneWidget,
        );
        expect(
          find.text('Respuesta anamnésica ficticia, no es una nota.'),
          findsOneWidget,
        );
        expect(find.text('Guardar cambios'), findsNothing);
        await tester.tap(find.byTooltip('Cerrar historia general'));
        await tester.pumpAndSettle();
        await revealRecord(
          tester,
          find.byKey(const ValueKey('clinical-note-enfermeria-7')),
        );
        await tester.tap(
          find.byKey(const ValueKey('clinical-note-enfermeria-7')),
        );
        await tester.pumpAndSettle();
        expect(
          find.text('Contenido clínico ficticio autorizado.'),
          findsOneWidget,
        );
        expect(find.text('Historial del registro'), findsOneWidget);
        expect(find.textContaining('Eliminar'), findsNothing);
        expect(tester.takeException(), isNull);
      },
    );
  }
  testWidgets(
    'Usuario limitado accede a expediente sin consultar ficha general ni otras áreas',
    (tester) async {
      final transport = records.recordTransport(
        limited: true,
        general: false,
        create: false,
        override: (r) {
          if (r.uri.path.endsWith('/record/')) {
            final value = records.recordHub(
              limited: true,
              general: false,
              create: false,
            );
            value['data']['note_types'] = [value['data']['note_types'][0]];
            return fixtures.jsonResponse(value);
          }
          return null;
        },
      );
      await pumpRecord(tester, transport, connected: true);
      await tester.tap(find.byKey(const ValueKey('nav-patients')));
      await tester.pumpAndSettle();
      await revealRecord(
        tester,
        find.byKey(const ValueKey('open-patient-record-1')),
      );
      await tester.tap(find.byKey(const ValueKey('open-patient-record-1')));
      await tester.pumpAndSettle();
      expect(find.byKey(const Key('record-patient-name')), findsOneWidget);
      expect(find.text('QA-0001'), findsNothing);
      expect(find.text('Capilar'), findsNothing);
      expect(find.byKey(const Key('open-general-record')), findsNothing);
      expect(
        transport.requests.any(
          (r) =>
              r.uri.path.endsWith('/patients/1/') ||
              r.uri.path.endsWith('/record/general/'),
        ),
        isFalse,
      );
      expect(tester.takeException(), isNull);
    },
  );
  testWidgets(
    'Crear sin lectura no enumera notas ni solicita historia general',
    (tester) async {
      final transport = records.recordTransport(
        limited: true,
        read: false,
        general: false,
      );
      await pumpRecord(tester, transport, width: 320);
      expect(
        transport.requests.any((r) => r.uri.path.endsWith('/notes/')),
        isFalse,
      );
      await revealRecord(tester, find.byKey(const Key('create-clinical-note')));
      await tester.tap(find.byKey(const Key('create-clinical-note')));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Enfermería'));
      await tester.pumpAndSettle();
      expect(
        find.byKey(const Key('native-form-patient-context')),
        findsOneWidget,
      );
      await revealRecord(
        tester,
        find.byKey(const ValueKey('native-field-observaciones')),
      );
      await tester.enterText(
        find.byKey(const ValueKey('native-field-observaciones')),
        'Nueva nota ficticia',
      );
      await revealRecord(tester, find.byKey(const Key('native-form-submit')));
      await tester.tap(find.byKey(const Key('native-form-submit')));
      await tester.pumpAndSettle();
      expect(find.byType(ClinicalFormScreen), findsNothing);
      expect(
        transport.requests.any((r) => r.uri.path.endsWith('/notes/')),
        isFalse,
      );
      final writes = transport.requests
          .where((r) => r.method == 'POST' && r.uri.path.contains('/notes/'))
          .toList();
      expect(writes.length, 1);
      expect(
        jsonDecode(writes.single.body!)['fields']['observaciones'],
        'Nueva nota ficticia',
      );
      expect(tester.takeException(), isNull);
    },
  );
  testWidgets('Nota finalizada sólo lectura nunca muestra editar ni borrar', (
    tester,
  ) async {
    final transport = records.recordTransport(
      locked: true,
      create: false,
      general: false,
    );
    await pumpRecord(tester, transport);
    await revealRecord(
      tester,
      find.byKey(const ValueKey('clinical-note-enfermeria-7')),
    );
    await tester.tap(find.byKey(const ValueKey('clinical-note-enfermeria-7')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('edit-clinical-note')), findsNothing);
    expect(find.textContaining('Sólo puede consultarse'), findsOneWidget);
    expect(find.textContaining('Eliminar'), findsNothing);
    expect(tester.takeException(), isNull);
  });
  testWidgets(
    'Edición nativa de nota no escribe formulario anamnésico y refresca lista',
    (tester) async {
      final transport = records.recordTransport(create: false);
      await pumpRecord(tester, transport);
      await revealRecord(
        tester,
        find.byKey(const ValueKey('clinical-note-enfermeria-7')),
      );
      await tester.tap(
        find.byKey(const ValueKey('clinical-note-enfermeria-7')),
      );
      await tester.pumpAndSettle();
      await revealRecord(tester, find.byKey(const Key('edit-clinical-note')));
      await tester.tap(find.byKey(const Key('edit-clinical-note')));
      await tester.pumpAndSettle();
      await revealRecord(
        tester,
        find.byKey(const ValueKey('native-field-observaciones')),
      );
      await tester.enterText(
        find.byKey(const ValueKey('native-field-observaciones')),
        'Nota corregida',
      );
      await revealRecord(tester, find.byKey(const Key('native-form-submit')));
      await tester.tap(find.byKey(const Key('native-form-submit')));
      await tester.pumpAndSettle();
      final write = transport.requests.lastWhere(
        (r) => r.method == 'POST' && r.uri.path.contains('/notes/'),
      );
      expect(jsonDecode(write.body!)['fields'], {
        'observaciones': 'Nota corregida',
      });
      expect(
        transport.requests.any(
          (r) => r.method == 'POST' && r.uri.path.contains('/record/general/'),
        ),
        isFalse,
      );
      expect(tester.takeException(), isNull);
    },
  );
  testWidgets(
    'Paginación conserva área y texto grande320 sin cargar cuerpos de notas',
    (tester) async {
      final transport = records.recordTransport();
      await pumpRecord(tester, transport, width: 320, scale: 1.7);
      await revealRecord(tester, find.text('Capilar'));
      await tester.tap(find.text('Capilar'));
      await tester.pumpAndSettle();
      expect(transport.requests.last.uri.queryParameters['type'], 'capilar');
      await revealRecord(tester, find.text('Ver siguientes'));
      await tester.tap(find.text('Ver siguientes'));
      await tester.pumpAndSettle();
      expect(transport.requests.last.uri.queryParameters['page'], '2');
      expect(transport.requests.last.uri.queryParameters['type'], 'capilar');
      expect(find.text('Contenido clínico ficticio autorizado.'), findsNothing);
      expect(tester.takeException(), isNull);
    },
  );
  testWidgets(
    'Finalizar nota muestra confirmación real, cancelar conserva el texto sin POST',
    (tester) async {
      final transport = records.recordTransport();
      final session = await tester.runAsync(
        () => records.recordSession(transport),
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
              body: FilledButton(
                onPressed: () => showClinicalForm(
                  context,
                  session: session,
                  resource: ClinicalFormResource.note,
                  noteScope: const ClinicalNoteScope(
                    patientId: '1',
                    type: 'enfermeria',
                  ),
                ),
                child: const Text('Abrir'),
              ),
            ),
          ),
        ),
      );
      await tester.tap(find.text('Abrir'));
      await tester.pumpAndSettle();
      await revealRecord(
        tester,
        find.byKey(const ValueKey('native-field-observaciones')),
      );
      await tester.enterText(
        find.byKey(const ValueKey('native-field-observaciones')),
        'Texto de enfermería',
      );
      await revealRecord(
        tester,
        find.byKey(const ValueKey('native-field-estado')),
      );
      await tester.tap(find.byKey(const ValueKey('native-field-estado')));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Finalizada').last);
      await tester.pumpAndSettle();
      await revealRecord(tester, find.byKey(const Key('native-form-submit')));
      await tester.tap(find.byKey(const Key('native-form-submit')));
      await tester.pumpAndSettle();
      expect(find.text('La nota quedará bloqueada'), findsOneWidget);
      expect(
        transport.requests.any(
          (r) => r.method == 'POST' && r.uri.path.contains('/notes/'),
        ),
        isFalse,
      );
      await tester.tap(find.text('Seguir editando'));
      await tester.pumpAndSettle();
      await tester.tap(find.byKey(const Key('native-form-submit')));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Finalizar nota'));
      await tester.pumpAndSettle();
      final body = jsonDecode(transport.requests.last.body!) as Map;
      expect(body['fields']['estado'], 'finalizada');
      expect(body['fields']['observaciones'], 'Texto de enfermería');
      expect(tester.takeException(), isNull);
    },
  );
  testWidgets(
    'Al pasar a segundo plano se descartan expediente, nota y auditoría',
    (tester) async {
      final transport = records.recordTransport();
      final session = await pumpRecord(tester, transport);
      await revealRecord(
        tester,
        find.byKey(const ValueKey('clinical-note-enfermeria-7')),
      );
      await tester.tap(
        find.byKey(const ValueKey('clinical-note-enfermeria-7')),
      );
      await tester.pumpAndSettle();
      session.suspend();
      await tester.pumpAndSettle();
      expect(find.text('Contenido clínico ficticio autorizado.'), findsNothing);
      expect(find.text('Paciente ficticio de expediente'), findsNothing);
      expect(find.text('Profesional ficticio'), findsNothing);
      expect(tester.takeException(), isNull);
    },
  );
}
