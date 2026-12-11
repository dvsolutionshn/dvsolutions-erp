import 'dart:convert';

import 'package:clinica_mobile/src/clinical_api.dart';
import 'package:clinica_mobile/src/clinical_form_models.dart';
import 'package:clinica_mobile/src/connected_app.dart';
import 'package:clinica_mobile/src/models.dart';
import 'package:clinica_mobile/src/screens/agenda_screen.dart';
import 'package:clinica_mobile/src/screens/clinical_form_screen.dart';
import 'package:clinica_mobile/src/widgets.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'native_agenda_contract_test.dart' as qa;
import 'native_document_widgets_test.dart' show documentSize, documentTestApp;
import 'native_workflow_widgets_test.dart' show revealForm, pumpWorkflowRoute;

Map<String, dynamic> agendaWidgetVector(String slug) =>
    jsonDecode(jsonEncode(qa.readAgendaCorpus()[slug])) as Map<String, dynamic>;

ClinicalAppointmentActionScope agendaWidgetScope(Map form) {
  final scope = form['scope'] as Map;
  return ClinicalAppointmentActionScope(
    appointmentId: '${scope['appointment_id']}',
    action: scope['action'] as String,
    sourceCompanySlug: scope['source_company_slug'] as String,
  );
}

Widget realAgendaWidget({
  required ClinicCompany company,
  required String date,
  required ClinicalPage<AppointmentSummary> page,
  required String view,
  ValueChanged<DateTime>? onDateChanged,
  ValueChanged<ClinicalCalendarSelection>? onCalendarChanged,
}) => AgendaScreen(
  snapshot: ClinicSnapshot(
    company: company,
    date: DateTime.parse(date),
    isPreview: false,
    appointments: page.items,
    appointmentTotal: page.total,
  ),
  onBack: () {},
  onDateChanged: onDateChanged ?? (_) {},
  initialView: view,
  calendar: page.calendar,
  readStatus: ClinicReadStatus(page: page.page, total: page.total),
  onCalendarChanged: onCalendarChanged,
);

void main() {
  for (final company in clinicCompanies) {
    testWidgets(
      'Seis vistas reales ${company.slug} a320 texto2 y navegación de un toque',
      (tester) async {
        await documentSize(tester, scale: 2);
        final vector = agendaWidgetVector(company.slug);
        final transport = qa.AgendaCorpusTransport(company.slug, vector);
        final session = (await tester.runAsync(
          () => qa.agendaCorpusSession(company.slug, transport),
        ))!;
        addTearDown(session.dispose);
        final date =
            vector['calendar_month']['meta']['selected_date'] as String;
        for (final view in clinicAgendaViews) {
          final page = await session.api.agenda(date: date, view: view);
          ClinicalCalendarSelection? selected;
          var oldDateCallbacks = 0;
          await pumpWorkflowRoute(
            tester,
            realAgendaWidget(
              company: session.bootstrap!.company,
              date: date,
              page: page,
              view: view,
              onCalendarChanged: (value) => selected = value,
              onDateChanged: (_) => oldDateCallbacks++,
            ),
          );
          expect(find.byKey(ValueKey('agenda-preview-$view')), findsNothing);
          expect(find.byKey(const Key('native-form-submit')), findsNothing);
          if (view == 'month') {
            final day = page.calendar!.days.first.date;
            final target = find.byKey(
              ValueKey('agenda-month-${clinicDate(day)}'),
            );
            await revealForm(tester, target);
            await tester.tap(target);
            await tester.pumpAndSettle();
            expect(selected!.view, 'day');
            expect(clinicDate(selected!.date), clinicDate(day));
            expect(oldDateCallbacks, 0);
          } else if (view == 'year') {
            final month = page.calendar!.months.first.month;
            final target = find.byKey(ValueKey('agenda-year-${month.month}'));
            await revealForm(tester, target);
            await tester.tap(target);
            await tester.pumpAndSettle();
            expect(selected!.view, 'month');
            expect(clinicDate(selected!.date), clinicDate(month));
            expect(oldDateCallbacks, 0);
          }
          expect(
            tester.takeException(),
            isNull,
            reason: '$view/${company.slug}',
          );
        }
        expect(
          transport.requests.any(
            (request) =>
                request.method == 'POST' &&
                !request.uri.path.contains('/auth/'),
          ),
          false,
        );
        await tester.pumpWidget(const SizedBox.shrink());
        session.logout();
      },
    );

    testWidgets(
      'Acciones dedicadas ${company.slug} conservan formularios originales sin POST al abrir',
      (tester) async {
        await documentSize(tester, scale: 2);
        final vector = agendaWidgetVector(company.slug);
        final transport = qa.AgendaCorpusTransport(company.slug, vector);
        final session = (await tester.runAsync(
          () => qa.agendaCorpusSession(company.slug, transport),
        ))!;
        addTearDown(session.dispose);
        for (final action in clinicalAppointmentActions) {
          final scope = agendaWidgetScope(
            vector['action_form_$action']['data'],
          );
          await pumpWorkflowRoute(
            tester,
            ClinicalFormScreen(
              session: session,
              resource: ClinicalFormResource.appointmentAction,
              id: scope.appointmentId,
              appointmentScope: scope,
              sourceCompanyName: clinicCompanies
                  .firstWhere(
                    (company) => company.slug == scope.sourceCompanySlug,
                  )
                  .name,
            ),
          );
          expect(
            find.byKey(const Key('native-linked-control-source')),
            findsOneWidget,
          );
          await revealForm(tester, find.byKey(const Key('native-form-submit')));
          expect(tester.takeException(), isNull);
        }
        expect(
          transport.requests.any(
            (request) =>
                request.method == 'POST' &&
                !request.uri.path.contains('/auth/'),
          ),
          false,
        );
        session.suspend();
        await tester.pumpAndSettle();
        expect(find.byKey(const Key('native-form-submit')), findsNothing);
      },
    );
  }

  testWidgets(
    'Cancelar pide confirmación; cancelar el diálogo no guarda ni pierde el formulario',
    (tester) async {
      await documentSize(tester, width: 390);
      final vector = agendaWidgetVector('hospital_mia');
      final transport = qa.AgendaCorpusTransport('hospital_mia', vector);
      final session = (await tester.runAsync(
        () => qa.agendaCorpusSession('hospital_mia', transport),
      ))!;
      addTearDown(session.dispose);
      final raw = vector['action_form_cancel']['data'] as Map;
      final scope = agendaWidgetScope(raw);
      await pumpWorkflowRoute(
        tester,
        ClinicalFormScreen(
          session: session,
          resource: ClinicalFormResource.appointmentAction,
          id: scope.appointmentId,
          appointmentScope: scope,
        ),
      );
      await revealForm(tester, find.byKey(const Key('native-form-submit')));
      await tester.tap(find.byKey(const Key('native-form-submit')));
      await tester.pumpAndSettle();
      expect(find.byType(AlertDialog), findsOneWidget);
      expect(find.text(raw['submit_confirmation']['message']), findsOneWidget);
      await tester.tap(find.text('Seguir editando'));
      await tester.pumpAndSettle();
      expect(find.byKey(const Key('native-form-submit')), findsOneWidget);
      expect(
        transport.requests.any(
          (r) => r.method == 'POST' && r.uri.path.contains('/actions/'),
        ),
        false,
      );
      session.suspend();
      await tester.pumpAndSettle();
    },
  );

  testWidgets(
    'Revocar origen borra búsqueda sin GET automático y conserva mes/fecha elegidos',
    (tester) async {
      await documentSize(tester, width: 390);
      final vector = agendaWidgetVector('serviciosmedicos');
      final transport = qa.AgendaCorpusTransport('serviciosmedicos', vector);
      final session = (await tester.runAsync(
        () => qa.agendaCorpusSession('serviciosmedicos', transport),
      ))!;
      addTearDown(session.dispose);
      final date = DateTime.parse(
        vector['calendar_month']['meta']['selected_date'],
      );
      session.selectedDate = date;
      session.selectedAgendaView = 'month';
      session.selectedSection = ClinicSection.agenda;
      await tester.pumpWidget(
        documentTestApp(ClinicalConnectedEntry(session: session)),
      );
      await tester.pumpAndSettle();
      final search = find.byKey(const Key('agenda-patient-search'));
      await revealForm(tester, search);
      await tester.enterText(search, 'Paciente');
      await tester.pump(const Duration(milliseconds: 301));
      await tester.pumpAndSettle();
      final before = transport.requests.length;
      session.invalidateSource(
        const ClinicalFailure('source_access_denied', status: 403),
      );
      await tester.pumpAndSettle();
      expect(tester.widget<TextField>(search).controller!.text, isEmpty);
      expect(session.selectedAgendaView, 'month');
      expect(clinicDate(session.selectedDate), clinicDate(date));
      expect(transport.requests.length, before);
      expect(session.ready, true);
      expect(tester.takeException(), isNull);
      await tester.pumpWidget(const SizedBox.shrink());
      session.logout();
    },
  );

  testWidgets(
    'Pausa y reautorización conservan vista y fecha sin volver a Hoy',
    (tester) async {
      await documentSize(tester, width: 390);
      final vector = agendaWidgetVector('medical_spa');
      final transport = qa.AgendaCorpusTransport('medical_spa', vector);
      final session = (await tester.runAsync(
        () => qa.agendaCorpusSession('medical_spa', transport),
      ))!;
      addTearDown(session.dispose);
      final date = DateTime.parse(
        vector['calendar_month']['meta']['selected_date'],
      );
      session.selectedDate = date;
      session.selectedAgendaView = 'month';
      session.selectedSection = ClinicSection.agenda;
      await tester.pumpWidget(
        documentTestApp(ClinicalConnectedEntry(session: session)),
      );
      await tester.pumpAndSettle();
      tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.inactive);
      await tester.pump();
      tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.resumed);
      await tester.pumpAndSettle();
      expect(session.ready, true);
      expect(session.selectedAgendaView, 'month');
      expect(clinicDate(session.selectedDate), clinicDate(date));
      final query = transport.requests
          .lastWhere((request) => request.uri.path.endsWith('/agenda/'))
          .uri
          .queryParameters;
      expect(query['view'], 'month');
      expect(query['date'], clinicDate(date));
      expect(tester.takeException(), isNull);
      await tester.pumpWidget(const SizedBox.shrink());
      session.logout();
    },
  );
}
