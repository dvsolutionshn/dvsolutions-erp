import 'dart:convert';

import 'package:clinica_mobile/src/clinical_state.dart';
import 'package:clinica_mobile/src/clinical_form_models.dart';
import 'package:clinica_mobile/src/connected_app.dart';
import 'package:clinica_mobile/src/models.dart';
import 'package:clinica_mobile/src/widgets.dart';
import 'package:clinica_mobile/src/screens/clinical_controls_screen.dart';
import 'package:clinica_mobile/src/screens/clinical_record_screen.dart';
import 'package:clinica_mobile/src/screens/clinical_form_screen.dart';
import 'package:clinica_mobile/src/screens/clinical_workflows_screen.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'native_document_widgets_test.dart' show documentTestApp, documentSize;
import 'native_workflow_contract_test.dart' as qa;

Map<String, dynamic> workflowVector(String company) =>
    jsonDecode(jsonEncode(qa.readWorkflowCorpus()[company]))
        as Map<String, dynamic>;

Future<void> revealForm(WidgetTester tester, Finder target) async {
  await tester.scrollUntilVisible(
    target,
    230,
    scrollable: find
        .byWidgetPredicate(
          (widget) =>
              widget is Scrollable &&
              widget.axisDirection == AxisDirection.down &&
              widget.restorationId != 'editable',
        )
        .last,
  );
  await tester.pumpAndSettle();
}

Future<ClinicalSessionController> pumpWorkflowSession(
  WidgetTester tester,
  qa.WorkflowCorpusTransport transport,
  String company,
) async {
  final session = (await tester.runAsync(
    () => qa.workflowCorpusSession(company, transport),
  ))!;
  addTearDown(session.dispose);
  return session;
}

Future<void> pumpWorkflowRoute(WidgetTester tester, Widget screen) async {
  await tester.pumpWidget(const SizedBox.shrink());
  await tester.pump();
  await tester.pumpWidget(documentTestApp(Scaffold(body: screen)));
  await tester.pumpAndSettle();
}

void main() {
  testWidgets(
    'Filtro de estados usa choices del servidor y envía state sin hardcode',
    (tester) async {
      await documentSize(tester, width: 390);
      final vector = workflowVector('hospital_mia'),
          data = vector['treatment_list']['data'] as Map;
      final fields = (vector['treatment_form']['data']['sections'] as List)
          .expand((section) => (section['fields'] as List));
      data['states'] ??= fields.firstWhere(
        (field) => field['name'] == 'estado',
      )['choices'];
      final transport = qa.WorkflowCorpusTransport('hospital_mia', vector),
          session = await pumpWorkflowSession(
            tester,
            transport,
            'hospital_mia',
          );
      await pumpWorkflowRoute(
        tester,
        ClinicalTreatmentsScreen(session: session),
      );
      final dropdown = find.byKey(const ValueKey('native-treatment-state-'));
      await revealForm(tester, dropdown);
      await tester.tap(dropdown);
      await tester.pumpAndSettle();
      final option = data['states'][1] as Map;
      await tester.tap(find.text(option['label'] as String).last);
      await tester.pumpAndSettle();
      final requests = transport.requests.where(
        (r) => r.uri.path.endsWith('/treatments/') && r.method == 'GET',
      );
      expect(requests.last.uri.queryParameters['state'], option['value']);
      session.logout();
      await tester.pumpAndSettle();
    },
  );
  for (final company in clinicCompanies) {
    testWidgets(
      'Tratamientos/planes/terapias ${company.slug} a320 texto2 conservan tarjetas y lectura autorizada',
      (tester) async {
        await documentSize(tester, scale: 2);
        final vector = workflowVector(company.slug),
            transport = qa.WorkflowCorpusTransport(company.slug, vector),
            session = await pumpWorkflowSession(
              tester,
              transport,
              company.slug,
            );
        final patientId =
            '${vector['treatment_form']['data']['scope']['patient_id']}';
        await pumpWorkflowRoute(
          tester,
          ClinicalTreatmentsScreen(session: session, patientId: patientId),
        );
        final treatment = vector['treatment_detail']['data'] as Map;
        final card = find.byKey(
          ValueKey('workflow-treatment-${treatment['id']}'),
        );
        await revealForm(tester, card);
        expect(find.text(treatment['starts_on'] as String), findsNothing);
        expect(
          find.text(clinicShortDate(DateTime.parse(treatment['starts_on']))),
          findsWidgets,
        );
        await tester.tap(card);
        await tester.pumpAndSettle();
        expect(find.text(treatment['name'] as String), findsWidgets);
        expect(tester.takeException(), isNull);
        await pumpWorkflowRoute(
          tester,
          ClinicalTreatmentsScreen(
            session: session,
            patientId: patientId,
            plans: true,
          ),
        );
        final manual = vector['plan_detail_manual']['data'] as Map;
        final plan = find.byKey(ValueKey('workflow-manual-${manual['id']}'));
        await revealForm(tester, plan);
        await tester.tap(plan);
        await tester.pumpAndSettle();
        await revealForm(tester, find.text(manual['text'] as String).last);
        final registered = DateTime.parse(manual['created_at']);
        expect(find.text(manual['created_at'] as String), findsNothing);
        expect(
          find.text(
            '${clinicShortDate(registered)} · ${clinicTime(registered, wallClock: true)}',
          ),
          findsWidgets,
        );
        expect(tester.takeException(), isNull);
        await pumpWorkflowRoute(
          tester,
          ClinicalRecordScreen(
            session: session,
            patientId: patientId,
            initialArea: 'terapias',
          ),
        );
        await tester.pumpAndSettle();
        expect(find.byKey(const Key('open-general-record')), findsNothing);
        expect(
          transport.requests.any(
            (r) => r.uri.path.endsWith('/record/general/'),
          ),
          false,
        );
        final histories = transport.requests.where(
          (r) => r.uri.path.endsWith('/notes/'),
        );
        expect(
          histories,
          everyElement(
            predicate(
              (dynamic r) => r.uri.queryParameters['type'] == 'terapias',
            ),
          ),
        );
        expect(tester.takeException(), isNull);
        session.logout();
        await tester.pumpAndSettle();
      },
    );
  }
  testWidgets(
    'Crear tratamiento sin directorio usa selector original autorizado y servicio sin salir',
    (tester) async {
      await documentSize(tester, width: 390);
      final vector = workflowVector('hospital_mia'),
          caps = vector['bootstrap']['capabilities'] as Map;
      caps['patients_list'] = false;
      caps['treatments_read'] = false;
      caps['treatment_create'] = true;
      final transport = qa.WorkflowCorpusTransport('hospital_mia', vector),
          session = await pumpWorkflowSession(
            tester,
            transport,
            'hospital_mia',
          );
      await pumpWorkflowRoute(
        tester,
        ClinicalTreatmentsScreen(session: session),
      );
      await tester.tap(find.byKey(const Key('create-native-workflow')));
      await tester.pumpAndSettle();
      final option =
          vector['treatment_options']['paciente']['data']['items'][0] as Map;
      await tester.tap(find.text(option['label'] as String));
      await tester.pumpAndSettle();
      expect(
        find.byKey(const Key('native-form-patient-context')),
        findsOneWidget,
      );
      await revealForm(tester, find.text('Buscar servicio'));
      await tester.tap(find.text('Buscar servicio'));
      await tester.pumpAndSettle();
      final service =
          vector['treatment_options']['servicio']['data']['items'][0] as Map;
      await tester.tap(find.text(service['label'] as String));
      await tester.pumpAndSettle();
      expect(
        transport.requests.any((r) => r.uri.path.endsWith('/patients/')),
        false,
      );
      expect(
        transport.requests.any(
          (r) => r.uri.path.endsWith('/treatments/') && r.method == 'GET',
        ),
        false,
      );
      expect(
        transport.requests.where(
          (r) => r.method == 'POST' && !r.uri.path.endsWith('/login/'),
        ),
        isEmpty,
      );
      session.logout();
      await tester.pumpAndSettle();
    },
  );
  testWidgets(
    'Registrar terapia crea nota original sin leer otras áreas ni notas pasadas con rol sólo registro',
    (tester) async {
      await documentSize(tester, width: 390);
      final vector = workflowVector('hospital_mia'),
          caps = vector['bootstrap']['capabilities'] as Map;
      caps['therapies_read'] = false;
      caps['therapy_note_create'] = true;
      final transport = qa.WorkflowCorpusTransport('hospital_mia', vector),
          session = await pumpWorkflowSession(
            tester,
            transport,
            'hospital_mia',
          );
      final patientId =
          '${vector['therapy_form']['data']['scope']['patient_id']}';
      await pumpWorkflowRoute(
        tester,
        ClinicalRecordScreen(
          session: session,
          patientId: patientId,
          initialArea: 'terapias',
          createInitially: true,
        ),
      );
      expect(
        find.byKey(const Key('native-form-patient-context')),
        findsOneWidget,
      );
      expect(
        transport.requests.any((r) => r.uri.path.endsWith('/notes/')),
        false,
      );
      expect(
        transport.requests.any((r) => r.uri.path.endsWith('/record/general/')),
        false,
      );
      expect(
        transport.requests
            .where((r) => r.uri.path.contains('/notes/specialty/'))
            .every((r) => r.uri.path.contains('/notes/specialty/terapias/')),
        true,
      );
      session.logout();
      await tester.pumpAndSettle();
    },
  );
  testWidgets(
    'False caps no cargan tratamientos/controles ni ofrecen guardar',
    (tester) async {
      await documentSize(tester, width: 390);
      final vector = workflowVector('hospital_mia'),
          caps = vector['bootstrap']['capabilities'] as Map;
      for (final key in caps.keys.toList()) {
        if (key.toString().startsWith('control') ||
            key.toString().startsWith('treatment')) {
          caps[key] = false;
        }
      }
      final transport = qa.WorkflowCorpusTransport('hospital_mia', vector),
          session = await pumpWorkflowSession(
            tester,
            transport,
            'hospital_mia',
          );
      await pumpWorkflowRoute(
        tester,
        ClinicalTreatmentsScreen(session: session),
      );
      expect(find.byKey(const Key('create-native-workflow')), findsNothing);
      await pumpWorkflowRoute(
        tester,
        ClinicalControlsScreen(
          session: session,
          patientId: '1',
          kind: 'camara_hiperbarica',
        ),
      );
      expect(find.byKey(const Key('register-native-control')), findsNothing);
      expect(
        transport.requests.any(
          (r) =>
              r.uri.path.contains('/controls/') ||
              r.uri.path.contains('/treatments/'),
        ),
        false,
      );
      session.logout();
      await tester.pumpAndSettle();
    },
  );
  for (final company in clinicCompanies) {
    testWidgets('Controles ${company.slug} fase2 y sólo lectura a320 texto2', (
      tester,
    ) async {
      await documentSize(tester, scale: 2);
      final vector = jsonDecode(
            jsonEncode(qa.readControlCorpus()[company.slug]),
          ) as Map<String, dynamic>,
          caps = vector['bootstrap']['capabilities'] as Map;
      caps['control_write_terapias_postquirurgicas'] = false;
      final transport = qa.ControlCorpusTransport(company.slug, vector),
          session = (await tester.runAsync(
            () => qa.controlCorpusSession(company.slug, transport),
          ))!;
      addTearDown(session.dispose);
      final data = vector['control_list_post']['data'] as Map,
          patient = '${data['patient']['id']}',
          program = '${data['programs'][0]['id']}';
      await pumpWorkflowRoute(
        tester,
        ClinicalControlsScreen(
          session: session,
          patientId: patient,
          kind: 'terapias_postquirurgicas',
        ),
      );
      expect(find.byKey(const Key('register-native-control')), findsNothing);
      final programCard = find.byKey(
        ValueKey('native-control-program-$program'),
      );
      await revealForm(tester, programCard);
      await tester.tap(programCard);
      await tester.pumpAndSettle();
      await revealForm(
        tester,
        find.byKey(const ValueKey('native-control-phase-2')),
      );
      await tester.tap(find.byKey(const ValueKey('native-control-phase-2')));
      await tester.pumpAndSettle();
      expect(
        transport.requests
            .where((r) => r.uri.path.endsWith('/programs/$program/'))
            .last
            .uri
            .queryParameters['phase'],
        '2',
      );
      expect(find.byKey(const Key('native-control-add-slot')), findsNothing);
      expect(tester.takeException(), isNull);
      session.logout();
      await tester.pumpAndSettle();
    });
  }
  testWidgets(
    'Control sólo registro no lee programas y finalizar pide confirmación sin POST automático',
    (tester) async {
      await documentSize(tester, width: 390);
      final vector = jsonDecode(
            jsonEncode(qa.readControlCorpus()['hospital_mia']),
          ) as Map<String, dynamic>,
          caps = vector['bootstrap']['capabilities'] as Map;
      caps['controls_read_camara_hiperbarica'] = false;
      final transport = qa.ControlCorpusTransport('hospital_mia', vector),
          session = (await tester.runAsync(
            () => qa.controlCorpusSession('hospital_mia', transport),
          ))!;
      addTearDown(session.dispose);
      final form = vector['form_camera_create']['data'] as Map,
          patient = '${form['scope']['patient_id']}';
      await pumpWorkflowRoute(
        tester,
        ClinicalControlsScreen(
          session: session,
          patientId: patient,
          kind: 'camara_hiperbarica',
        ),
      );
      await tester.tap(find.byKey(const Key('register-native-control')));
      await tester.pumpAndSettle();
      expect(
        find.byKey(const Key('native-form-patient-context')),
        findsOneWidget,
      );
      expect(
        transport.requests.any(
          (r) => RegExp(r'/controls/camara_hiperbarica/$').hasMatch(r.uri.path),
        ),
        false,
      );
      final edit = vector['form_camera_edit']['data'] as Map,
          scope = edit['scope'] as Map;
      await pumpWorkflowRoute(
        tester,
        ClinicalFormScreen(
          session: session,
          resource: ClinicalFormResource.controlSession,
          id: '${edit['resource_id']}',
          controlScope: ClinicalControlScope(
            patientId: patient,
            kind: 'camara_hiperbarica',
            programId: '${scope['program_id']}',
            sessionId: '${scope['session_id']}',
            number: scope['number'] as int?,
          ),
        ),
      );
      await revealForm(
        tester,
        find.byKey(const ValueKey('native-field-accion')),
      );
      await tester.tap(find.byKey(const ValueKey('native-field-accion')));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Finalizar y bloquear').last);
      await tester.pumpAndSettle();
      await revealForm(tester, find.byKey(const Key('native-form-submit')));
      await tester.tap(find.byKey(const Key('native-form-submit')));
      await tester.pumpAndSettle();
      expect(find.text('Finalizar control'), findsOneWidget);
      expect(
        transport.requests.where(
          (r) => r.method == 'POST' && !r.uri.path.endsWith('/login/'),
        ),
        isEmpty,
      );
      await tester.tap(find.text('Seguir editando'));
      await tester.pumpAndSettle();
      session.logout();
      await tester.pumpAndSettle();
    },
  );
  testWidgets(
    'Por área no ofrece Cámara al usuario de Post y conserva bloqueos/ligados',
    (tester) async {
      await documentSize(tester, width: 390);
      final vector = workflowVector('hospital_mia'),
          caps = vector['bootstrap']['capabilities'] as Map;
      caps['controls_read_camara_hiperbarica'] = false;
      caps['control_write_camara_hiperbarica'] = false;
      final transport = qa.WorkflowCorpusTransport('hospital_mia', vector),
          session = await pumpWorkflowSession(
            tester,
            transport,
            'hospital_mia',
          );
      session.selectedSection = ClinicSection.patients;
      await tester.pumpWidget(
        documentTestApp(ClinicalConnectedEntry(session: session)),
      );
      await tester.pumpAndSettle();
      final id = '${vector['patients']['data']['items'][0]['id']}';
      await revealForm(
        tester,
        find.byKey(ValueKey('patient-clinical-actions-$id')),
      );
      await tester.tap(find.byKey(ValueKey('patient-clinical-actions-$id')));
      await tester.pumpAndSettle();
      expect(find.text('Cámara hiperbárica'), findsNothing);
      expect(find.text('Seguimiento postquirúrgico'), findsOneWidget);
      session.logout();
      await tester.pumpAndSettle();
    },
  );
}
