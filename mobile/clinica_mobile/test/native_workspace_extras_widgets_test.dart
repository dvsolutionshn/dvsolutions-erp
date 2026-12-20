import 'package:clinica_mobile/src/clinical_form_models.dart';
import 'package:clinica_mobile/src/clinical_state.dart';
import 'package:clinica_mobile/src/models.dart';
import 'package:clinica_mobile/src/screens/agenda_screen.dart';
import 'package:clinica_mobile/src/screens/clinical_form_screen.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'native_document_widgets_test.dart' show documentTestApp, documentSize;
import 'native_workspace_extras_contract_test.dart' as extras;
import 'native_workspace_clinical_contract_test.dart' as clinical;
import 'native_workspace_widgets_test.dart' show revealWorkspace;

Future<void> pumpExtraForm(
  WidgetTester tester,
  ClinicalSessionController session,
  ClinicalWorkspaceScope scope, {
  extras.ExtrasClipboard? clipboard,
}) async {
  await tester.pumpWidget(
    documentTestApp(
      Builder(
        builder: (context) => Scaffold(
          body: FilledButton(
            onPressed: () => showModalBottomSheet<String>(
              context: context,
              isScrollControlled: true,
              isDismissible: false,
              enableDrag: false,
              useSafeArea: true,
              builder: (_) => ClinicalFormScreen(
                session: session,
                resource: ClinicalFormResource.workspace,
                id: scope.recordId,
                workspaceScope: scope,
                clipboard: clipboard ?? extras.ExtrasClipboard(),
              ),
            ),
            child: const Text('Abrir formulario sintético'),
          ),
        ),
      ),
    ),
  );
  await tester.tap(find.text('Abrir formulario sintético'));
  await tester.pumpAndSettle();
}

Future<void> submitExtra(WidgetTester tester, String confirmation) async {
  await revealWorkspace(tester, find.byKey(const Key('native-form-submit')));
  await tester.tap(find.byKey(const Key('native-form-submit')));
  await tester.pumpAndSettle();
  await tester.tap(find.text(confirmation).last);
  await tester.pumpAndSettle();
}

void main() {
  final corpus = extras.readExtrasCorpus();
  for (final company in corpus.keys) {
    testWidgets(
      'Preconsulta $company a320 texto2 copia sólo con gesto y se limpia al suspender',
      (tester) async {
        await documentSize(tester, scale: 2);
        final vector = extras.copyExtras(corpus[company]);
        final transport = extras.ExtrasTransport(
          company,
          vector,
          allowWrites: true,
        );
        final session = (await tester.runAsync(
          () => extras.extrasSession(company, transport),
        ))!;
        addTearDown(session.dispose);
        final clipboard = extras.ExtrasClipboard();
        await pumpExtraForm(
          tester,
          session,
          extras.extrasScope(vector, 'preconsultations'),
          clipboard: clipboard,
        );
        expect(extras.extrasWrites(transport), isEmpty);
        await submitExtra(tester, 'Generar enlace');
        expect(extras.extrasWrites(transport), hasLength(1));
        expect(
          find.byKey(const Key('workspace-created-result')),
          findsOneWidget,
        );
        expect(find.byKey(const Key('native-form-submit')), findsNothing);
        expect(clipboard.values, isEmpty);
        expect(find.textContaining('TTTTTTTTTT'), findsNothing);
        await revealWorkspace(
          tester,
          find.byKey(const Key('workspace-preconsultation-copy')),
        );
        await tester.tap(
          find.byKey(const Key('workspace-preconsultation-copy')),
        );
        await tester.pumpAndSettle();
        expect(clipboard.values, hasLength(1));
        expect(find.text('Enlace copiado'), findsOneWidget);
        session.suspend();
        await tester.pumpAndSettle();
        expect(find.byKey(const Key('workspace-created-result')), findsNothing);
        expect(
          find.byKey(const Key('workspace-preconsultation-copy')),
          findsNothing,
        );
        expect(extras.extrasWrites(transport), hasLength(1));
        expect(tester.takeException(), isNull);
      },
    );
  }

  testWidgets(
    'Serie confirmada muestra cantidad y espera reconocimiento sin repetir POST',
    (tester) async {
      await documentSize(tester, scale: 2);
      final vector = extras.copyExtras(corpus['medical_spa']);
      // Deterministic selected lookup defaults, with the real schema/result intact.
      for (final section
          in vector['forms']['series_create']['data']['sections']) {
        for (final field in section['fields']) {
          if (field['type'] == 'relation') {
            field['value'] = {'id': 1, 'label': 'Selección sintética'};
          }
        }
      }
      final transport = extras.ExtrasTransport(
        'medical_spa',
        vector,
        allowWrites: true,
      );
      final session = (await tester.runAsync(
        () => extras.extrasSession('medical_spa', transport),
      ))!;
      addTearDown(session.dispose);
      await pumpExtraForm(
        tester,
        session,
        extras.extrasScope(vector, 'series'),
      );
      expect(extras.extrasWrites(transport), isEmpty);
      await submitExtra(tester, 'Confirmar serie');
      expect(find.text('Serie creada: 3 citas'), findsOneWidget);
      expect(find.byKey(const Key('native-form-submit')), findsNothing);
      expect(extras.extrasWrites(transport), hasLength(1));
      await revealWorkspace(
        tester,
        find.byKey(const Key('workspace-created-ack')),
      );
      await tester.tap(find.byKey(const Key('workspace-created-ack')));
      await tester.pumpAndSettle();
      expect(find.byKey(const Key('workspace-created-result')), findsNothing);
      expect(extras.extrasWrites(transport), hasLength(1));
      expect(tester.takeException(), isNull);
    },
  );

  testWidgets(
    'Configurar sin record ID dice Guardar cambios y nunca Crear gestión',
    (tester) async {
      await documentSize(tester);
      final vector = extras.copyExtras(
        clinical.readWorkspaceClinicalCorpus()['hospital_mia'],
      );
      final transport = clinical.WorkspaceClinicalTransport(
        'hospital_mia',
        vector,
      );
      final session = (await tester.runAsync(
        () => clinical.workspaceClinicalSession('hospital_mia', transport),
      ))!;
      addTearDown(session.dispose);
      await pumpExtraForm(
        tester,
        session,
        clinical.clinicalCorpusScope(vector, 'antecedents_configure'),
      );
      await revealWorkspace(
        tester,
        find.byKey(const Key('native-form-submit')),
      );
      expect(find.text('Guardar cambios'), findsOneWidget);
      expect(find.text('Crear gestión autorizada'), findsNothing);
      expect(
        transport.requests.where(
          (r) => r.method == 'POST' && r.uri.path.contains('/workspace/'),
        ),
        isEmpty,
      );
    },
  );

  testWidgets('Botón serie es aditivo y no cambia fecha, vista ni Nueva cita', (
    tester,
  ) async {
    await documentSize(tester, width: 390);
    final dates = <DateTime>[], views = <String>[];
    var series = 0, appointments = 0;
    final date = DateTime(2030, 4, 8);
    await tester.pumpWidget(
      documentTestApp(
        Scaffold(
          body: AgendaScreen(
            snapshot: ClinicSnapshot(
              company: clinicCompanies.first,
              date: date,
              isPreview: false,
            ),
            onDateChanged: dates.add,
            onBack: () {},
            initialView: 'week',
            onViewChanged: views.add,
            onSeries: () => series++,
            onCreateAppointment: () => appointments++,
          ),
        ),
      ),
    );
    await tester.pumpAndSettle();
    await tester.tap(find.text('Agendar serie de citas'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Nueva cita'));
    await tester.pumpAndSettle();
    expect(series, 1);
    expect(appointments, 1);
    expect(dates, isEmpty);
    expect(views, isEmpty);
    expect(find.text('Semana'), findsOneWidget);
    expect(tester.takeException(), isNull);
  });
}
