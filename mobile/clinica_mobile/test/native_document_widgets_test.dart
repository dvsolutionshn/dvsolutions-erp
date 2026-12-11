import 'dart:async';
import 'dart:convert';

import 'package:clinica_mobile/src/clinical_files.dart';
import 'package:clinica_mobile/src/clinical_form_models.dart';
import 'package:clinica_mobile/src/clinical_state.dart';
import 'package:clinica_mobile/src/connected_app.dart';
import 'package:clinica_mobile/src/models.dart';
import 'package:clinica_mobile/src/screens/clinical_documents_screen.dart';
import 'package:clinica_mobile/src/screens/clinical_form_screen.dart';
import 'package:clinica_mobile/src/theme.dart';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_localizations/flutter_localizations.dart';
import 'package:flutter_test/flutter_test.dart';

import 'native_api_client_test.dart' as fixtures;
import 'native_documents_test.dart' as docs;
import 'native_form_widgets_test.dart' show revealForm;
import 'native_document_wire_contract_test.dart' as corpus;

Widget documentTestApp(Widget home) => MaterialApp(
  theme: buildClinicTheme(),
  locale: const Locale('es'),
  supportedLocales: const [Locale('es')],
  localizationsDelegates: GlobalMaterialLocalizations.delegates,
  home: home,
);
Future<void> documentSize(
  WidgetTester tester, {
  double width = 320,
  double scale = 1,
}) async {
  tester.view.physicalSize = Size(width, 900);
  tester.view.devicePixelRatio = 1;
  tester.platformDispatcher.textScaleFactorTestValue = scale;
  addTearDown(tester.view.resetPhysicalSize);
  addTearDown(tester.view.resetDevicePixelRatio);
  addTearDown(tester.platformDispatcher.clearTextScaleFactorTestValue);
}

Future<ClinicalSessionController> pumpRecipeForm(
  WidgetTester tester,
  fixtures.FakeClinicalTransport transport,
) async {
  final session = (await tester.runAsync(
    () => docs.documentSession(transport),
  ))!;
  addTearDown(session.dispose);
  await tester.pumpWidget(
    documentTestApp(
      Builder(
        builder: (context) => Scaffold(
          body: FilledButton(
            onPressed: () => showClinicalForm(
              context,
              session: session,
              resource: ClinicalFormResource.recipe,
              patientId: '1',
            ),
            child: const Text('Abrir receta'),
          ),
        ),
      ),
    ),
  );
  await tester.tap(find.text('Abrir receta'));
  await tester.pumpAndSettle();
  return session;
}

void main() {
  testWidgets(
    'Subir sin leer usa catálogo de creación sin consultar historial',
    (tester) async {
      await documentSize(tester, width: 390);
      final transport = docs.documentTransport(
        override: (request) {
          if (request.uri.path.endsWith('/bootstrap/')) {
            final data = docs.documentBootstrap();
            data['capabilities']['clinical_documents_read'] = false;
            return fixtures.jsonResponse(data);
          }
          return null;
        },
      );
      final session = (await tester.runAsync(
        () => docs.documentSession(transport),
      ))!;
      addTearDown(session.dispose);
      await tester.pumpWidget(
        documentTestApp(
          Scaffold(
            body: ClinicalDocumentsScreen(
              session: session,
              patientId: '1',
              section: ClinicalDocumentsSection.documents,
            ),
          ),
        ),
      );
      await tester.pumpAndSettle();
      await tester.tap(
        find.byKey(const Key('create-native-clinical-document')),
      );
      await tester.pumpAndSettle();
      await tester.tap(find.text('Exámenes'));
      await tester.pumpAndSettle();
      expect(find.byKey(const ValueKey('native-field-titulo')), findsOneWidget);
      expect(
        transport.requests.any((r) => r.uri.path.endsWith('/documents/')),
        false,
      );
      expect(
        transport.requests
            .where((r) => r.uri.path.endsWith('/documents/catalog/'))
            .length,
        1,
      );
      session.logout();
      await tester.pumpAndSettle();
    },
  );
  testWidgets(
    'Lector de manuales sin pacientes tiene entrada propia y no permite compartir',
    (tester) async {
      await documentSize(tester, width: 390);
      final vector = jsonDecode(
        jsonEncode(corpus.readDocumentCorpus()['hospital_mia']),
      ) as Map<String, dynamic>;
      final caps = vector['bootstrap']['capabilities'] as Map;
      for (final key in caps.keys.toList()) {
        caps[key] = key == 'clinical_manuals_read';
      }
      for (final file in vector['manual_detail']['data']['files']) {
        file['can_share'] = false;
      }
      final transport = corpus.DocumentCorpusTransport('hospital_mia', vector),
          session = (await tester.runAsync(
            () => corpus.documentCorpusSession('hospital_mia', transport),
          ))!;
      session.selectedSection = ClinicSection.functions;
      addTearDown(session.dispose);
      await tester.pumpWidget(
        documentTestApp(ClinicalConnectedEntry(session: session)),
      );
      await tester.pumpAndSettle();
      await tester.tap(find.byKey(const ValueKey('function-group-clinical')));
      await tester.pumpAndSettle();
      await revealForm(tester, find.byKey(const ValueKey('function-manuales')));
      await tester.tap(find.byKey(const ValueKey('function-manuales')));
      await tester.pumpAndSettle();
      final title =
          vector['manual_list']['data']['items'][0]['title'] as String;
      await revealForm(tester, find.text(title));
      await tester.tap(find.text(title));
      await tester.pumpAndSettle();
      await revealForm(tester, find.text('Ver archivo'));
      expect(find.text('Compartir'), findsNothing);
      expect(
        transport.requests.any((r) => r.uri.path.endsWith('/patients/')),
        false,
      );
      expect(tester.takeException(), isNull);
      session.logout();
      await tester.pumpAndSettle();
    },
  );
  for (final company in clinicCompanies) {
    testWidgets(
      'Recetas/documentos visibles sin ficha general ${company.slug} a320 texto2',
      (tester) async {
        await documentSize(tester, scale: 2);
        final transport = docs.documentTransport(company: company.slug),
            session = (await tester.runAsync(
              () => docs.documentSession(transport, company: company.slug),
            ))!;
        addTearDown(session.dispose);
        await tester.pumpWidget(
          documentTestApp(ClinicalConnectedEntry(session: session)),
        );
        await tester.pumpAndSettle();
        await tester.tap(find.byKey(const ValueKey('nav-patients')));
        await tester.pumpAndSettle();
        await revealForm(
          tester,
          find.byKey(const ValueKey('patient-clinical-actions-1')),
        );
        await tester.tap(
          find.byKey(const ValueKey('patient-clinical-actions-1')),
        );
        await tester.pumpAndSettle();
        expect(find.text('Recetas'), findsOneWidget);
        expect(find.text('Exámenes y documentos'), findsOneWidget);
        expect(find.text('Expediente clínico'), findsNothing);
        await tester.tap(find.text('Recetas'));
        await tester.pumpAndSettle();
        await revealForm(tester, find.text('Receta sintética'));
        expect(find.text('Receta sintética'), findsOneWidget);
        expect(tester.takeException(), isNull);
        expect(
          transport.requests.any(
            (r) => RegExp(r'/patients/1/$').hasMatch(r.uri.path),
          ),
          false,
        );
        session.logout();
        await tester.pumpAndSettle();
      },
    );
  }
  testWidgets(
    'Plantilla se aplica explícitamente sin perder líneas ni textos',
    (tester) async {
      await documentSize(tester, width: 390);
      final transport = docs.documentTransport();
      final session = await pumpRecipeForm(tester, transport);
      final diagnosis = find.byKey(const ValueKey('native-field-diagnostico'));
      await revealForm(tester, diagnosis);
      await tester.enterText(diagnosis, 'Diagnóstico ya escrito');
      final add = find.byKey(const Key('add-native-medication'));
      await revealForm(tester, add);
      await tester.tap(add);
      await tester.pumpAndSettle();
      await tester.enterText(
        find.widgetWithText(TextFormField, 'Medicamento manual'),
        'Primera línea',
      );
      await tester.enterText(
        find.widgetWithText(TextFormField, 'Cantidad'),
        '3',
      );
      tester.testTextInput.hide();
      await tester.pumpAndSettle();
      await revealForm(tester, find.text('Agregar a la receta'));
      await tester.tap(find.text('Agregar a la receta'));
      await tester.pumpAndSettle();
      await revealForm(tester, find.text('Aplicar plantilla'));
      await tester.tap(find.text('Aplicar plantilla'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Opción sintética'));
      await tester.pumpAndSettle();
      expect(find.text('Añadir a la receta'), findsOneWidget);
      expect(
        transport.requests.where(
          (r) => r.method == 'POST' && !r.uri.path.endsWith('/login/'),
        ),
        isEmpty,
      );
      await tester.tap(find.text('Añadir a la receta'));
      await tester.pumpAndSettle();
      final submit = find.byKey(const Key('native-form-submit'));
      await revealForm(tester, submit);
      await tester.tap(submit);
      await tester.pumpAndSettle();
      final request = transport.requests.lastWhere(
        (r) => r.method == 'POST' && r.uri.path.endsWith('/recipes/'),
      );
      final fields = jsonDecode(request.body!)['fields'];
      expect(fields['medications'].length, 2);
      expect(fields['medications'][0]['medicamento_manual'], 'Primera línea');
      expect(
        fields['medications'][1]['medicamento_manual'],
        'Línea de plantilla',
      );
      expect(
        fields['diagnostico'],
        'Diagnóstico ya escrito\nDiagnóstico de plantilla',
      );
      session.logout();
      await tester.pumpAndSettle();
    },
  );
  testWidgets(
    'PDF/compartir requieren toque, usan puente SO y nunca envían automáticamente',
    (tester) async {
      await documentSize(tester, width: 390);
      final methods = <String>[];
      TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
          .setMockMethodCallHandler(ClinicalFiles.channel, (call) async {
            methods.add(call.method);
            return null;
          });
      addTearDown(
        () => TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
            .setMockMethodCallHandler(ClinicalFiles.channel, null),
      );
      final transport = docs.documentTransport(),
          session = (await tester.runAsync(
            () => docs.documentSession(transport),
          ))!;
      addTearDown(session.dispose);
      await tester.pumpWidget(
        documentTestApp(
          Scaffold(
            body: ClinicalDocumentsScreen(
              session: session,
              patientId: '1',
              section: ClinicalDocumentsSection.recipes,
            ),
          ),
        ),
      );
      await tester.pumpAndSettle();
      await tester.tap(find.text('Receta sintética'));
      await tester.pumpAndSettle();
      expect(methods, isEmpty);
      await revealForm(tester, find.text('Compartir'));
      await tester.tap(find.text('Compartir'));
      await tester.pumpAndSettle();
      expect(methods.where((m) => m == 'share').length, 1);
      expect(
        transport.requests.where(
          (r) => r.method == 'POST' && !r.uri.path.endsWith('/login/'),
        ),
        isEmpty,
      );
      expect(tester.takeException(), isNull);
      session.logout();
      await tester.pumpAndSettle();
    },
  );
  testWidgets(
    'Picker conserva campos con lease y revalidación, Home normal borra borrador',
    (tester) async {
      await documentSize(tester, width: 390);
      final picked = Completer<Object?>();
      TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
          .setMockMethodCallHandler(
            ClinicalFiles.channel,
            (call) async => call.method == 'pick' ? picked.future : null,
          );
      addTearDown(
        () => TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
            .setMockMethodCallHandler(ClinicalFiles.channel, null),
      );
      final transport = docs.documentTransport(),
          session = (await tester.runAsync(
            () => docs.documentSession(transport),
          ))!;
      addTearDown(session.dispose);
      await tester.pumpWidget(
        documentTestApp(ClinicalConnectedEntry(session: session)),
      );
      await tester.pumpAndSettle();
      await tester.tap(find.byKey(const ValueKey('nav-patients')));
      await tester.pumpAndSettle();
      await tester.tap(
        find.byKey(const ValueKey('patient-clinical-actions-1')),
      );
      await tester.pumpAndSettle();
      await tester.tap(find.text('Exámenes y documentos'));
      await tester.pumpAndSettle();
      await revealForm(
        tester,
        find.byKey(const Key('create-native-clinical-document')),
      );
      await tester.tap(
        find.byKey(const Key('create-native-clinical-document')),
      );
      await tester.pumpAndSettle();
      await tester.tap(find.text('Exámenes').last);
      await tester.pumpAndSettle();
      final title = find.byKey(const ValueKey('native-field-titulo'));
      await revealForm(tester, title);
      await tester.enterText(title, 'Título antes del selector');
      tester.testTextInput.hide();
      await tester.pumpAndSettle();
      await revealForm(tester, find.text('Seleccionar archivo'));
      await tester.tap(find.text('Seleccionar archivo'));
      await tester.pump();
      expect(session.nativeFileInteractionActive, true);
      tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.inactive);
      await tester.pump();
      expect(session.nativeFileCovered, true);
      expect(session.suspended, false);
      expect(
        find.byKey(const Key('native-file-privacy-cover')),
        findsOneWidget,
      );
      tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.resumed);
      picked.complete({
        'name': 'qa.pdf',
        'mime': 'application/pdf',
        'bytes': Uint8List.fromList(utf8.encode('%PDF-synthetic')),
      });
      await tester.pumpAndSettle();
      expect(session.nativeFileCovered, false);
      await revealForm(tester, title);
      expect(find.text('Título antes del selector'), findsOneWidget);
      expect(transport.requests.where((r) => r.binaryBody != null), isEmpty);
      tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.inactive);
      tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.hidden);
      tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.paused);
      await tester.pump();
      expect(session.suspended, true);
      await tester.pumpAndSettle();
      expect(find.text('Título antes del selector'), findsNothing);
      session.logout();
      await tester.pumpAndSettle();
      tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.hidden);
      tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.inactive);
      tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.resumed);
    },
  );
}
