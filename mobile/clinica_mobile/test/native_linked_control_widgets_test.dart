import 'dart:convert';

import 'package:clinica_mobile/src/clinical_api.dart';
import 'package:clinica_mobile/src/clinical_form_models.dart';
import 'package:clinica_mobile/src/connected_app.dart';
import 'package:clinica_mobile/src/models.dart';
import 'package:clinica_mobile/src/screens/agenda_screen.dart';
import 'package:clinica_mobile/src/screens/clinical_controls_screen.dart';
import 'package:clinica_mobile/src/screens/clinical_form_screen.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'native_document_widgets_test.dart' show documentSize, documentTestApp;
import 'native_workflow_widgets_test.dart' show revealForm, pumpWorkflowRoute;
import 'native_linked_control_contract_test.dart' as qa;
import 'native_workflow_contract_test.dart' as own;

ClinicalLinkedControlScope linkedWidgetScope(Map data) {
  final scope = data['scope'] as Map;
  return ClinicalLinkedControlScope(
    patientId: '${scope['patient_id']}',
    kind: scope['kind'] as String,
    programId: '${scope['program_id']}',
    sessionId: '${scope['session_id']}',
    appointmentId: '${scope['appointment_id']}',
    sourceCompanySlug: scope['source_company_slug'] as String,
  );
}

Map<String, dynamic> linkedWidgetVector(String slug) =>
    jsonDecode(jsonEncode(qa.readLinkedControlCorpus()[slug]))
        as Map<String, dynamic>;

Future<void> revealLinked(
  WidgetTester tester,
  Finder target, {
  bool backwards = false,
}) async {
  await tester.scrollUntilVisible(
    target,
    backwards ? -230 : 230,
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

void main() {
  testWidgets(
    'Aviso de guardado ligado abre Agenda aunque no exista directorio de pacientes',
    (tester) async {
      await documentSize(tester, width: 390);
      final vector = linkedWidgetVector('serviciosmedicos');
      vector['bootstrap']['capabilities']['patients_list'] = false;
      vector['bootstrap']['capabilities']['agenda_read'] = true;
      late qa.LinkedControlCorpusTransport transport;
      transport = qa.LinkedControlCorpusTransport(
        'serviciosmedicos',
        vector,
        responseOverride: (request) {
          if (request.uri.path.endsWith('/agenda/')) {
            return transport.response({
              'ok': true,
              'company': vector['bootstrap']['company'],
              'data': {'items': []},
              'meta': {
                'page': 1,
                'page_size': 25,
                'total': 0,
                'has_more': false,
                'next_page': null,
                'projection': 'agenda',
                'timezone': 'America/Tegucigalpa',
                'selected_date': request.uri.queryParameters['date'],
                'source_company_slug': 'hospital_mia',
              },
            });
          }
          return null;
        },
      );
      final session = (await tester.runAsync(
        () => qa.linkedControlCorpusSession('serviciosmedicos', transport),
      ))!;
      addTearDown(session.dispose);
      final intent = session.beginNativeSave(
        ClinicalFormResource.linkedControlSession,
      );
      session.finishNativeSave(intent, confirmed: false);
      await tester.pumpWidget(
        documentTestApp(ClinicalReadShell(session: session)),
      );
      await tester.pumpAndSettle();
      final review = find.text('Ver Citas y controles clínicos');
      expect(review, findsOneWidget);
      await tester.tap(review);
      await tester.pumpAndSettle();
      expect(session.selectedSection, ClinicSection.agenda);
      expect(
        transport.requests.any(
          (request) => request.uri.path.endsWith('/patients/'),
        ),
        false,
      );
      expect(tester.takeException(), isNull);
      await tester.pumpWidget(const SizedBox.shrink());
      session.logout();
      await tester.pumpAndSettle();
    },
  );
  testWidgets(
    'Control ligado sin permiso de agenda no ofrece ni consulta Agenda ante guardado incierto',
    (tester) async {
      await documentSize(tester, width: 390);
      final vector = linkedWidgetVector('hospital_mia');
      vector['bootstrap']['capabilities']['patients_list'] = false;
      vector['bootstrap']['capabilities']['agenda_read'] = false;
      final transport = qa.LinkedControlCorpusTransport('hospital_mia', vector);
      final session = (await tester.runAsync(
        () => qa.linkedControlCorpusSession('hospital_mia', transport),
      ))!;
      addTearDown(session.dispose);
      final intent = session.beginNativeSave(
        ClinicalFormResource.linkedControlSession,
      );
      session.finishNativeSave(intent, confirmed: false);
      await tester.pumpWidget(
        documentTestApp(ClinicalReadShell(session: session)),
      );
      await tester.pumpAndSettle();
      expect(find.text('Ver Citas y controles clínicos'), findsNothing);
      expect(session.saveWarning, isNotNull);
      expect(session.ready, true);
      expect(
        transport.requests.any(
          (request) =>
              request.uri.path.contains('/agenda/') ||
              request.uri.path.endsWith('/patients/'),
        ),
        false,
      );
      expect(tester.takeException(), isNull);
      await tester.pumpWidget(const SizedBox.shrink());
      session.logout();
    },
  );
  testWidgets(
    'Detalle propio de clínica satélite permanece al revocar origen Hospital',
    (tester) async {
      await documentSize(tester, width: 390);
      final vector =
          own.readControlCorpus()['medical_spa'] as Map<String, dynamic>;
      final transport = own.ControlCorpusTransport('medical_spa', vector);
      final session = (await tester.runAsync(
        () => own.controlCorpusSession('medical_spa', transport),
      ))!;
      addTearDown(session.dispose);
      final data = vector['control_list_post']['data'] as Map;
      await pumpWorkflowRoute(
        tester,
        ClinicalControlsScreen(
          session: session,
          patientId: '${data['patient']['id']}',
          kind: 'terapias_postquirurgicas',
        ),
      );
      final program = find.byKey(
        ValueKey('native-control-program-${data['programs'][0]['id']}'),
      );
      await revealForm(tester, program);
      await tester.tap(program);
      await tester.pumpAndSettle();
      final slot = find.byKey(const ValueKey('native-control-slot-1'));
      await revealForm(tester, slot);
      await tester.tap(slot);
      await tester.pumpAndSettle();
      final edit = find.byKey(const Key('edit-native-control-session'));
      await revealForm(tester, edit);
      expect(edit, findsOneWidget);
      session.invalidateSource(
        const ClinicalFailure('source_access_denied', status: 403),
      );
      await tester.pumpAndSettle();
      expect(session.ready, true);
      expect(edit, findsOneWidget);
      expect(
        find.text(
          'El acceso cambió. Los datos del control se quitaron de la memoria.',
        ),
        findsNothing,
      );
      session.logout();
      await tester.pumpAndSettle();
    },
  );
  for (final company in clinicCompanies) {
    testWidgets(
      'Sesión ligada ${company.slug}: fuente y borrador conservado a320 texto2',
      (tester) async {
        await documentSize(tester, scale: 2);
        final vector = linkedWidgetVector(company.slug);
        var reloadDraft = false;
        late qa.LinkedControlCorpusTransport transport;
        transport = qa.LinkedControlCorpusTransport(
          company.slug,
          vector,
          allowWrites: true,
          responseOverride: (request) {
            if (request.uri.path.endsWith('/linked/form/') && reloadDraft) {
              return transport.response(
                vector['form_camera_after_draft_saved'],
              );
            }
            if (request.uri.path.endsWith('/linked/') &&
                request.method == 'POST') {
              return transport.response(vector['draft_saved_result_camera']);
            }
            return null;
          },
        );
        final session = (await tester.runAsync(
          () => qa.linkedControlCorpusSession(company.slug, transport),
        ))!;
        addTearDown(session.dispose);
        final form = vector['form_camera']['data'] as Map;
        final scope = linkedWidgetScope(form);
        await pumpWorkflowRoute(
          tester,
          ClinicalFormScreen(
            session: session,
            resource: ClinicalFormResource.linkedControlSession,
            id: scope.sessionId,
            linkedScope: scope,
            sourceCompanyName: 'Hospital Mía',
          ),
        );
        expect(
          find.byKey(const Key('native-linked-control-source')),
          findsOneWidget,
        );
        final fields = (form['sections'] as List).expand(
          (section) => section['fields'] as List,
        );
        final textField = fields.firstWhere(
          (field) => field['type'] == 'textarea' && field['read_only'] != true,
        );
        final key = ValueKey('native-field-${textField['name']}');
        await revealForm(tester, find.byKey(key));
        const draftText =
            'Texto local sintético que se conserva al guardar borrador.';
        await tester.enterText(find.byKey(key), draftText);
        await revealForm(
          tester,
          find.byKey(const ValueKey('native-field-accion')),
        );
        await tester.tap(find.byKey(const ValueKey('native-field-accion')));
        await tester.pumpAndSettle();
        final action =
            fields.firstWhere((field) => field['name'] == 'accion') as Map;
        final finalLabel =
            (action['choices'] as List).firstWhere(
                  (item) => item['value'] == 'finalizar',
                )['label']
                as String;
        await tester.tap(find.text(finalLabel).last);
        await tester.pumpAndSettle();
        await revealForm(tester, find.byKey(const Key('native-form-submit')));
        await tester.tap(find.byKey(const Key('native-form-submit')));
        await tester.pumpAndSettle();
        expect(find.byType(AlertDialog), findsOneWidget);
        expect(
          transport.requests.where(
            (r) => r.method == 'POST' && r.uri.path.endsWith('/linked/'),
          ),
          isEmpty,
        );
        final confirm = form['submit_confirmation']['confirm_label'] as String;
        await tester.tap(find.widgetWithText(FilledButton, confirm));
        await tester.pumpAndSettle();
        await revealLinked(
          tester,
          find.byKey(const Key('native-linked-draft-saved')),
          backwards: true,
        );
        expect(
          find.byKey(const Key('native-linked-draft-saved')),
          findsOneWidget,
        );
        expect(find.byKey(const Key('native-form-submit')), findsNothing);
        await revealLinked(tester, find.byKey(key));
        expect(find.text(draftText), findsOneWidget);
        final control = tester.widget<TextFormField>(find.byKey(key));
        expect(control.enabled, false);
        expect(
          transport.requests.where(
            (r) => r.method == 'POST' && r.uri.path.endsWith('/linked/'),
          ),
          hasLength(1),
        );
        reloadDraft = true;
        await revealLinked(
          tester,
          find.byKey(const Key('native-linked-draft-correct')),
          backwards: true,
        );
        await tester.tap(find.byKey(const Key('native-linked-draft-correct')));
        await tester.pumpAndSettle();
        expect(
          find.byKey(const Key('native-linked-draft-saved')),
          findsNothing,
        );
        expect(
          transport.requests.where(
            (r) => r.method == 'POST' && r.uri.path.endsWith('/linked/'),
          ),
          hasLength(1),
        );
        expect(tester.takeException(), isNull);
        session.suspend();
        await tester.pumpAndSettle();
        expect(find.text(draftText), findsNothing);
        expect(find.byKey(const Key('native-form-submit')), findsNothing);
      },
    );
  }

  testWidgets(
    'Agenda ofrece sólo el control ligado autorizado, sin editar cita ni navegador',
    (tester) async {
      await documentSize(tester, width: 390);
      final vector = linkedWidgetVector('serviciosmedicos');
      final transport = qa.LinkedControlCorpusTransport(
        'serviciosmedicos',
        vector,
      );
      final session = (await tester.runAsync(
        () => qa.linkedControlCorpusSession('serviciosmedicos', transport),
      ))!;
      addTearDown(session.dispose);
      final raw = vector['appointment_camera']['data'] as Map;
      final appointment = await session.api.appointmentDetail('${raw['id']}');
      expect(appointment.linkedControls, hasLength(1));
      var taps = 0;
      final descriptor = appointment.linkedControls.single;
      await tester.pumpWidget(
        documentTestApp(
          Scaffold(
            body: ClinicAppointmentDetails(
              appointment: appointment,
              isPreview: false,
              editableLinkedKinds: {descriptor.scope.kind},
              onEditLinkedControl: (_) => taps++,
            ),
          ),
        ),
      );
      await tester.pumpAndSettle();
      final button = find.byKey(
        ValueKey('edit-native-appointment-control-${descriptor.scope.kind}'),
      );
      await revealForm(tester, button);
      await tester.tap(button);
      expect(taps, 1);
      expect(find.byKey(const Key('edit-native-appointment')), findsNothing);
      expect(canEditClinicalLinkedControl(session, descriptor), true);
      expect(tester.takeException(), isNull);
      session.logout();
    },
  );

  testWidgets(
    'Revocar origen quita campos ligados sin cerrar la empresa seleccionada',
    (tester) async {
      await documentSize(tester);
      final vector = linkedWidgetVector('medical_spa');
      final transport = qa.LinkedControlCorpusTransport('medical_spa', vector);
      final session = (await tester.runAsync(
        () => qa.linkedControlCorpusSession('medical_spa', transport),
      ))!;
      addTearDown(session.dispose);
      final scope = linkedWidgetScope(vector['form_post']['data']);
      await pumpWorkflowRoute(
        tester,
        ClinicalFormScreen(
          session: session,
          resource: ClinicalFormResource.linkedControlSession,
          id: scope.sessionId,
          linkedScope: scope,
        ),
      );
      expect(
        find.byKey(const Key('native-form-patient-context')),
        findsOneWidget,
      );
      session.invalidateSource(
        const ClinicalFailure('source_access_denied', status: 403),
      );
      await tester.pumpAndSettle();
      expect(session.ready, true);
      expect(
        find.byKey(const Key('native-form-patient-context')),
        findsNothing,
      );
      expect(find.byKey(const Key('native-form-submit')), findsNothing);
      expect(tester.takeException(), isNull);
      session.logout();
    },
  );
}
