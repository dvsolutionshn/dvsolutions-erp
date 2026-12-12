import 'dart:async';
import 'dart:convert';

import 'package:clinica_mobile/src/clinical_api.dart';
import 'package:clinica_mobile/src/clinical_form_models.dart';
import 'package:clinica_mobile/src/clinical_save_warning.dart';
import 'package:clinica_mobile/src/connected_app.dart';
import 'package:clinica_mobile/src/models.dart';
import 'package:clinica_mobile/src/screens/clinical_registration_screen.dart';
import 'package:clinica_mobile/src/screens/patients_screen.dart';
import 'package:clinica_mobile/src/widgets.dart';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';

import 'native_registration_contract_test.dart' as qa;
import 'native_document_widgets_test.dart' show documentSize, documentTestApp;
import 'native_workflow_widgets_test.dart' show revealForm, pumpWorkflowRoute;

Iterable<ClinicalRequest> registrationWrites(
  qa.RegistrationCorpusTransport transport,
) => transport.requests.where(
  (request) =>
      request.method == 'POST' &&
      request.uri.path.endsWith('/registration-link/'),
);

void main() {
  final corpus = qa.readRegistrationCorpus();
  for (final company in clinicCompanies) {
    testWidgets(
      'Generar/copiar ${company.slug} a320 texto2 no muestra el token ni duplica el POST',
      (tester) async {
        await documentSize(tester, scale: 2);
        final vector = corpus[company.slug] as Map<String, dynamic>;
        final transport = qa.RegistrationCorpusTransport(
          company.slug,
          vector,
          allowWrites: true,
        );
        final session = (await tester.runAsync(
          () => qa.registrationCorpusSession(company.slug, transport),
        ))!;
        addTearDown(session.dispose);
        final clipboard = qa.RegistrationMemoryClipboard();
        await pumpWorkflowRoute(
          tester,
          ClinicalRegistrationScreen(session: session, clipboard: clipboard),
        );
        await revealForm(tester, find.byKey(const Key('registration-result')));
        expect(find.text('Enlace copiado'), findsOneWidget);
        expect(clipboard.attempts, 1);
        expect(clipboard.values, [vector['generated']['data']['url']]);
        final url = vector['generated']['data']['url'] as String;
        expect(find.text(url), findsNothing);
        expect(find.textContaining('A' * 43), findsNothing);
        expect(registrationWrites(transport), hasLength(1));
        final copy = find.byKey(const Key('registration-copy'));
        await revealForm(tester, copy);
        await tester.tap(copy);
        await tester.pumpAndSettle();
        expect(clipboard.attempts, 2);
        expect(registrationWrites(transport), hasLength(1));
        session.suspend();
        await tester.pumpAndSettle();
        expect(find.byKey(const Key('registration-result')), findsNothing);
        expect(find.byKey(const Key('registration-copy')), findsNothing);
        expect(tester.takeException(), isNull);
      },
    );
  }

  testWidgets(
    'Rol sólo generar navega a registro sin directorio ni GET de pacientes',
    (tester) async {
      await documentSize(tester, width: 390);
      final vector = jsonDecode(
        jsonEncode(corpus['serviciosmedicos']),
      ) as Map<String, dynamic>;
      final caps = vector['bootstrap']['capabilities'] as Map;
      caps['patients_list'] = false;
      caps['patient_detail'] = false;
      caps['agenda_read'] = false;
      caps['patient_registration_link'] = true;
      final transport = qa.RegistrationCorpusTransport(
        'serviciosmedicos',
        vector,
        allowWrites: true,
      );
      final session = (await tester.runAsync(
        () => qa.registrationCorpusSession('serviciosmedicos', transport),
      ))!;
      addTearDown(session.dispose);
      var copies = 0;
      tester.binding.defaultBinaryMessenger.setMockMethodCallHandler(
        SystemChannels.platform,
        (call) async {
          if (call.method == 'Clipboard.setData') copies++;
          return null;
        },
      );
      addTearDown(
        () => tester.binding.defaultBinaryMessenger.setMockMethodCallHandler(
          SystemChannels.platform,
          null,
        ),
      );
      await tester.pumpWidget(
        documentTestApp(ClinicalConnectedEntry(session: session)),
      );
      await tester.pumpAndSettle();
      expect(find.text('Pacientes recientes'), findsNothing);
      await tester.tap(find.byKey(const ValueKey('nav-patients')));
      await tester.pumpAndSettle();
      expect(find.byKey(const Key('patient-search')), findsNothing);
      expect(find.text('Registro de pacientes'), findsOneWidget);
      final button = find.byKey(const Key('generate-registration-link'));
      await revealForm(tester, button);
      await tester.tap(button);
      await tester.pumpAndSettle();
      await revealForm(tester, find.byKey(const Key('registration-result')));
      expect(find.text('Enlace copiado'), findsOneWidget);
      expect(copies, 1);
      expect(registrationWrites(transport), hasLength(1));
      expect(
        transport.requests.any(
          (request) =>
              request.method == 'GET' &&
              request.uri.path.endsWith('/patients/'),
        ),
        false,
      );
      expect(tester.takeException(), isNull);
      await tester.pumpWidget(const SizedBox.shrink());
      session.logout();
    },
  );

  testWidgets('Confirmar aviso viejo no borra un nuevo guardado desconocido', (
    tester,
  ) async {
    await documentSize(tester, width: 390);
    final transport = qa.RegistrationCorpusTransport(
      'hospital_mia',
      corpus['hospital_mia'],
    );
    final session = (await tester.runAsync(
      () => qa.registrationCorpusSession('hospital_mia', transport),
    ))!;
    addTearDown(session.dispose);
    final first = session.beginNativeSave(
      ClinicalFormResource.registrationLink,
    );
    session.finishNativeSave(first, confirmed: false);
    await tester.pumpWidget(
      documentTestApp(
        Scaffold(body: ClinicalSaveWarningBanner(session: session)),
      ),
    );
    await tester.pumpAndSettle();
    await tester.tap(find.text('Entiendo el estado'));
    await tester.pumpAndSettle();
    final second = session.beginNativeSave(ClinicalFormResource.patient);
    session.finishNativeSave(second, confirmed: false);
    final latest = session.saveWarning;
    await tester.tap(find.widgetWithText(FilledButton, 'Entendido'));
    await tester.pumpAndSettle();
    expect(identical(session.saveWarning, latest), true);
    expect(session.saveWarning!.resource, ClinicalFormResource.patient);
    await tester.pumpWidget(const SizedBox.shrink());
    session.logout();
  });

  testWidgets(
    'Pacientes oculta generación sin permiso y en selectores autorizados',
    (tester) async {
      await documentSize(tester, width: 390);
      final snapshot = ClinicSnapshot(
        company: clinicCompanies.first,
        date: DateTime(2030, 1, 4),
        isPreview: false,
      );
      var actions = 0;
      await pumpWorkflowRoute(
        tester,
        PatientsScreen(
          snapshot: snapshot,
          onBack: () {},
          readStatus: const ClinicReadStatus(page: 1, total: 0),
        ),
      );
      expect(find.byKey(const Key('generate-registration-link')), findsNothing);
      await pumpWorkflowRoute(
        tester,
        PatientsScreen(
          snapshot: snapshot,
          onBack: () {},
          onGenerateRegistrationLink: () => actions++,
          readStatus: const ClinicReadStatus(page: 1, total: 0),
        ),
      );
      final button = find.byKey(const Key('generate-registration-link'));
      await revealForm(tester, button);
      await tester.tap(button);
      expect(actions, 1);
      await pumpWorkflowRoute(
        tester,
        PatientsScreen(
          snapshot: snapshot,
          onBack: () {},
          onGenerateRegistrationLink: () => actions++,
          onChoosePatient: (_) {},
          canChoosePatient: (_) => true,
          readStatus: const ClinicReadStatus(page: 1, total: 0),
        ),
      );
      expect(find.byKey(const Key('generate-registration-link')), findsNothing);
      expect(tester.takeException(), isNull);
    },
  );

  testWidgets(
    'Replay confirma creación sin copiar ni generar otro hasta confirmación',
    (tester) async {
      await documentSize(tester, width: 390);
      final vector = corpus['medical_spa'] as Map<String, dynamic>;
      late qa.RegistrationCorpusTransport transport;
      transport = qa.RegistrationCorpusTransport(
        'medical_spa',
        vector,
        allowWrites: true,
        responseOverride: (request) =>
            request.method == 'POST' &&
                request.uri.path.endsWith('/registration-link/')
            ? transport.response(vector['replay'])
            : null,
      );
      final session = (await tester.runAsync(
        () => qa.registrationCorpusSession('medical_spa', transport),
      ))!;
      addTearDown(session.dispose);
      final clipboard = qa.RegistrationMemoryClipboard();
      await pumpWorkflowRoute(
        tester,
        ClinicalRegistrationScreen(session: session, clipboard: clipboard),
      );
      expect(find.text('Generación confirmada'), findsOneWidget);
      expect(find.byKey(const Key('registration-copy')), findsNothing);
      expect(clipboard.attempts, 0);
      expect(registrationWrites(transport), hasLength(1));
      await revealForm(tester, find.byKey(const Key('registration-another')));
      await tester.tap(find.byKey(const Key('registration-another')));
      await tester.pumpAndSettle();
      expect(find.byType(AlertDialog), findsOneWidget);
      expect(registrationWrites(transport), hasLength(1));
      await tester.tap(find.text('Cancelar'));
      await tester.pumpAndSettle();
      expect(registrationWrites(transport), hasLength(1));
      await tester.tap(find.byKey(const Key('registration-another')));
      await tester.pumpAndSettle();
      await tester.tap(find.widgetWithText(FilledButton, 'Generar otro'));
      await tester.pumpAndSettle();
      expect(registrationWrites(transport), hasLength(2));
      expect(clipboard.attempts, 0);
      session.suspend();
      await tester.pumpAndSettle();
      expect(tester.takeException(), isNull);
    },
  );

  testWidgets(
    'Fallo de copia conserva el enlace y permite copiar sin nueva generación',
    (tester) async {
      await documentSize(tester, width: 390);
      final vector = corpus['luque_aestetic'] as Map<String, dynamic>;
      final transport = qa.RegistrationCorpusTransport(
        'luque_aestetic',
        vector,
        allowWrites: true,
      );
      final session = (await tester.runAsync(
        () => qa.registrationCorpusSession('luque_aestetic', transport),
      ))!;
      addTearDown(session.dispose);
      final clipboard = qa.RegistrationMemoryClipboard()..fail = true;
      await pumpWorkflowRoute(
        tester,
        ClinicalRegistrationScreen(session: session, clipboard: clipboard),
      );
      expect(
        find.textContaining('No se pudo copiar el enlace.'),
        findsOneWidget,
      );
      expect(find.text('Enlace copiado'), findsNothing);
      clipboard.fail = false;
      await revealForm(tester, find.byKey(const Key('registration-copy')));
      await tester.tap(find.byKey(const Key('registration-copy')));
      await tester.pumpAndSettle();
      expect(find.text('Enlace copiado'), findsOneWidget);
      expect(clipboard.attempts, 2);
      expect(registrationWrites(transport), hasLength(1));
      session.suspend();
      await tester.pumpAndSettle();
      expect(tester.takeException(), isNull);
    },
  );

  testWidgets(
    'Estado desconocido sólo verifica el mismo intento por acción explícita',
    (tester) async {
      await documentSize(tester, width: 390);
      final vector = corpus['hospital_mia'] as Map<String, dynamic>;
      var count = 0;
      late qa.RegistrationCorpusTransport transport;
      transport = qa.RegistrationCorpusTransport(
        'hospital_mia',
        vector,
        allowWrites: true,
        responseOverride: (request) {
          if (request.method == 'POST' &&
              request.uri.path.endsWith('/registration-link/')) {
            if (count++ == 0) throw StateError('Synthetic offline response');
            return transport.response(vector['replay']);
          }
          return null;
        },
      );
      final session = (await tester.runAsync(
        () => qa.registrationCorpusSession('hospital_mia', transport),
      ))!;
      addTearDown(session.dispose);
      final clipboard = qa.RegistrationMemoryClipboard();
      await pumpWorkflowRoute(
        tester,
        ClinicalRegistrationScreen(session: session, clipboard: clipboard),
      );
      expect(find.byKey(const Key('registration-unknown')), findsOneWidget);
      expect(registrationWrites(transport), hasLength(1));
      final body = registrationWrites(transport).single.body;
      await revealForm(tester, find.byKey(const Key('registration-verify')));
      await tester.tap(find.byKey(const Key('registration-verify')));
      await tester.pumpAndSettle();
      expect(registrationWrites(transport), hasLength(2));
      expect(registrationWrites(transport).last.body, body);
      expect(find.text('Generación confirmada'), findsOneWidget);
      expect(clipboard.attempts, 0);
      session.suspend();
      await tester.pumpAndSettle();
    },
  );

  testWidgets(
    'Background durante POST descarta respuesta tardía y no copia URL',
    (tester) async {
      await documentSize(tester, width: 390);
      final vector = corpus['serviciosmedicos'] as Map<String, dynamic>;
      final pending = Completer<ClinicalResponse>();
      final transport = qa.RegistrationCorpusTransport(
        'serviciosmedicos',
        vector,
        allowWrites: true,
        responseOverride: (request) =>
            request.method == 'POST' &&
                request.uri.path.endsWith('/registration-link/')
            ? pending.future
            : null,
      );
      final session = (await tester.runAsync(
        () => qa.registrationCorpusSession('serviciosmedicos', transport),
      ))!;
      addTearDown(session.dispose);
      final clipboard = qa.RegistrationMemoryClipboard();
      await tester.pumpWidget(
        documentTestApp(
          Scaffold(
            body: ClinicalRegistrationScreen(
              session: session,
              clipboard: clipboard,
            ),
          ),
        ),
      );
      await tester.pump(const Duration(milliseconds: 20));
      expect(registrationWrites(transport), hasLength(1));
      session.suspend();
      await tester.pump();
      pending.complete(transport.response(vector['generated']));
      await tester.pumpAndSettle();
      expect(clipboard.attempts, 0);
      expect(
        session.saveWarning?.resource,
        ClinicalFormResource.registrationLink,
      );
      expect(find.byKey(const Key('registration-result')), findsNothing);
      expect(find.byKey(const Key('registration-copy')), findsNothing);
      expect(tester.takeException(), isNull);
    },
  );

  testWidgets(
    'Aviso de enlace sin confirmar no promete una URL recuperable ni dispara otro POST',
    (tester) async {
      await documentSize(tester, width: 390);
      final vector = corpus['hospital_mia'] as Map<String, dynamic>;
      final transport = qa.RegistrationCorpusTransport('hospital_mia', vector);
      final session = (await tester.runAsync(
        () => qa.registrationCorpusSession('hospital_mia', transport),
      ))!;
      addTearDown(session.dispose);
      final intent = session.beginNativeSave(
        ClinicalFormResource.registrationLink,
      );
      session.finishNativeSave(intent, confirmed: false);
      await tester.pumpWidget(
        documentTestApp(ClinicalConnectedEntry(session: session)),
      );
      await tester.pumpAndSettle();
      expect(
        find.textContaining('No puede recuperarse desde este aviso'),
        findsOneWidget,
      );
      expect(find.text('Ver Enlaces de registro'), findsNothing);
      await tester.tap(find.text('Entiendo el estado'));
      await tester.pumpAndSettle();
      expect(find.byType(AlertDialog), findsOneWidget);
      expect(registrationWrites(transport), isEmpty);
      await tester.tap(find.widgetWithText(FilledButton, 'Entendido'));
      await tester.pumpAndSettle();
      expect(session.saveWarning, isNull);
      expect(registrationWrites(transport), isEmpty);
      await tester.pumpWidget(const SizedBox.shrink());
      session.logout();
    },
  );
}
