import 'package:clinica_mobile/src/models.dart';
import 'package:clinica_mobile/src/preview_repository.dart';
import 'package:clinica_mobile/src/screens/agenda_screen.dart';
import 'package:clinica_mobile/src/screens/home_screen.dart';
import 'package:clinica_mobile/src/theme.dart';
import 'package:clinica_mobile/src/widgets.dart';
import 'package:flutter/material.dart';
import 'package:flutter_localizations/flutter_localizations.dart';
import 'package:flutter_test/flutter_test.dart';

Future<void> _pumpScreen(
  WidgetTester tester,
  Widget screen, {
  double width = 390,
  double scale = 1,
}) async {
  tester.view.physicalSize = Size(width, 844);
  tester.view.devicePixelRatio = 1;
  addTearDown(tester.view.resetPhysicalSize);
  addTearDown(tester.view.resetDevicePixelRatio);
  await tester.pumpWidget(
    MaterialApp(
      theme: buildClinicTheme(),
      locale: const Locale('es'),
      supportedLocales: const [Locale('es')],
      localizationsDelegates: GlobalMaterialLocalizations.delegates,
      builder: (context, child) => MediaQuery(
        data: MediaQuery.of(context)
            .copyWith(textScaler: TextScaler.linear(scale)),
        child: child!,
      ),
      home: Scaffold(body: SafeArea(child: screen)),
    ),
  );
  await tester.pumpAndSettle();
}

Future<void> _revealAgenda(WidgetTester tester, Finder target) async {
  await tester.scrollUntilVisible(
    target,
    220,
    scrollable: find
        .descendant(
          of: find.byType(AgendaScreen),
          matching: find.byType(Scrollable),
        )
        .first,
    maxScrolls: 40,
  );
  await tester.pumpAndSettle();
}

class _AgendaHarness extends StatefulWidget {
  const _AgendaHarness({
    super.key,
    required this.company,
    required this.initialDate,
    required this.events,
  });

  final ClinicCompany company;
  final DateTime initialDate;
  final List<DateTime> events;

  @override
  State<_AgendaHarness> createState() => _AgendaHarnessState();
}

class _AgendaHarnessState extends State<_AgendaHarness> {
  late DateTime date = widget.initialDate;

  @override
  Widget build(BuildContext context) => AgendaScreen(
    snapshot: PreviewRepository().load(widget.company, date),
    onDateChanged: (value) {
      widget.events.add(value);
      setState(() => date = value);
    },
    onBack: () {},
  );
}

void main() {
  final baseDate = DateTime(2026, 12, 9);

  testWidgets(
    'Inicio conserva orden, estética y seis callbacks en cuatro empresas',
    (tester) async {
      const sections = [
        ClinicSection.patients,
        ClinicSection.quickInvoice,
        ClinicSection.invoices,
        ClinicSection.inventory,
        ClinicSection.agenda,
        ClinicSection.functions,
      ];
      for (final company in clinicCompanies) {
        final opened = <ClinicSection>[];
        var companyTaps = 0;
        await _pumpScreen(
          tester,
          HomeScreen(
            snapshot: PreviewRepository().load(company, baseDate),
            onOpen: opened.add,
            onCompanyTap: () => companyTaps++,
          ),
        );
        expect(find.text(company.name), findsNWidgets(2));
        expect(find.text('¿Qué desea hacer ahora?'), findsOneWidget);
        final offsets = [
          for (final section in sections)
            tester
                .getTopLeft(find.byKey(ValueKey('home-action-${section.name}')))
                .dy,
        ];
        expect(offsets, orderedEquals([...offsets]..sort()));
        final companyButton = find.byKey(
          const ValueKey('home-company-selector'),
        );
        await tester.ensureVisible(companyButton);
        await tester.tap(companyButton);
        expect(companyTaps, 1);
        for (final section in sections) {
          final card = find.byKey(ValueKey('home-action-${section.name}'));
          await tester.ensureVisible(card);
          await tester.tap(card);
          await tester.pumpAndSettle();
        }
        expect(opened, orderedEquals(sections));
        expect(tester.takeException(), isNull, reason: company.slug);
      }
    },
  );

  for (final company in clinicCompanies) {
    testWidgets(
      'Un solo tap mantiene día local y cruce de año en ${company.slug}',
      (tester) async {
        final events = <DateTime>[];
        await _pumpScreen(
          tester,
          _AgendaHarness(
            key: ValueKey(company.slug),
            company: company,
            initialDate: DateTime(2026, 12, 31),
            events: events,
          ),
          width: 320,
        );
        final target = find.byKey(const ValueKey('agenda-day-2027-01-01'));
        await _revealAgenda(tester, target);
        await tester.tap(target);
        await tester.pumpAndSettle();
        expect(events, hasLength(1));
        expect(events.single, DateTime(2027, 1, 1));
        expect(events.single.isUtc, isFalse);
        expect(events.single.hour, 0);
        expect(find.text('01/01/2027'), findsOneWidget);
        await tester.pump(const Duration(seconds: 1));
        expect(find.text('01/01/2027'), findsOneWidget);
        expect(events, hasLength(1));
        expect(tester.takeException(), isNull);
      },
    );
  }

  testWidgets(
    'Picker nativo confirma otro mes una vez y cancelar conserva fecha',
    (tester) async {
      final events = <DateTime>[];
      await _pumpScreen(
        tester,
        _AgendaHarness(
          company: clinicCompanies.first,
          initialDate: DateTime(2026, 12, 31),
          events: events,
        ),
      );
      final picker = find.byKey(const ValueKey('agenda-date-picker'));
      await _revealAgenda(tester, picker);
      await tester.tap(picker);
      await tester.pumpAndSettle();
      expect(find.byType(DatePickerDialog), findsOneWidget);
      final next = MaterialLocalizations.of(
        tester.element(find.byType(DatePickerDialog)),
      ).nextMonthTooltip;
      await tester.tap(find.byTooltip(next));
      await tester.pumpAndSettle();
      await tester.tap(
        find
            .descendant(
              of: find.byType(CalendarDatePicker),
              matching: find.text('15'),
            )
            .first,
      );
      await tester.pumpAndSettle();
      expect(
        events,
        isEmpty,
        reason: 'Cambiar el picker no envía ni confirma automáticamente.',
      );
      await tester.tap(find.text('Ver fecha'));
      await tester.pumpAndSettle();
      expect(events, [DateTime(2027, 1, 15)]);
      expect(find.text('15/01/2027'), findsOneWidget);
      await tester.tap(picker);
      await tester.pumpAndSettle();
      await tester.tap(
        find
            .descendant(
              of: find.byType(CalendarDatePicker),
              matching: find.text('17'),
            )
            .first,
      );
      await tester.tap(find.text('Cancelar'));
      await tester.pumpAndSettle();
      expect(events, hasLength(1));
      expect(find.text('15/01/2027'), findsOneWidget);
      expect(tester.takeException(), isNull);
    },
  );

  testWidgets(
    'Consulta y profesional mantienen color; virtual+pagada y detalle sólo lectura',
    (tester) async {
      final snapshot = PreviewRepository().load(
        clinicCompanies.first,
        baseDate,
      );
      await _pumpScreen(
        tester,
        AgendaScreen(snapshot: snapshot, onDateChanged: (_) {}, onBack: () {}),
      );
      final appointment = snapshot.appointments.first;
      final card = find.byKey(ValueKey('agenda-appointment-${appointment.id}'));
      await _revealAgenda(tester, card);
      expect(find.text('VIRTUAL'), findsOneWidget);
      expect(find.text('PAGADA'), findsOneWidget);
      expect(
        tester.widget<ClinicCard>(card).color,
        Color.lerp(Colors.white, Color(appointment.serviceColor!), .12),
      );
      final professionalChip = find.widgetWithText(
        ClinicStatusChip,
        appointment.professional!,
      );
      expect(
        tester.widget<ClinicStatusChip>(professionalChip).background,
        Color(appointment.professionalColor!),
      );
      await tester.tap(
        find.descendant(
          of: card,
          matching: find.byTooltip('Ver detalle de la cita'),
        ),
      );
      await tester.pumpAndSettle();
      expect(find.text('Vista previa · sólo lectura'), findsOneWidget);
      expect(find.text('INICIO'), findsOneWidget);
      expect(find.text('FINALIZACIÓN'), findsOneWidget);
      expect(
        find.text(
          '${clinicShortDate(appointment.startsAt)} · ${clinicTime(appointment.startsAt)}',
        ),
        findsOneWidget,
      );
      expect(
        find.text(
          '${clinicShortDate(appointment.endsAt)} · ${clinicTime(appointment.endsAt)}',
        ),
        findsOneWidget,
      );
      expect(
        find.descendant(
          of: find.byType(BottomSheet),
          matching: find.byType(TextField),
        ),
        findsNothing,
      );
      expect(find.text('Pagada'), findsOneWidget);
      expect(find.text('Virtual'), findsOneWidget);
      expect(
        find.textContaining('Ningún cambio se envía al sistema.'),
        findsOneWidget,
      );
      await tester.scrollUntilVisible(
        find.text('Cerrar'),
        160,
        scrollable: find
            .descendant(
              of: find.byType(BottomSheet),
              matching: find.byType(Scrollable),
            )
            .first,
      );
      await tester.tap(find.widgetWithText(FilledButton, 'Cerrar'));
      await tester.pumpAndSettle();
      expect(find.byType(BottomSheet), findsNothing);
      expect(tester.takeException(), isNull);
    },
  );

  testWidgets('Búsqueda local ignora acentos sin fingir historial remoto', (
    tester,
  ) async {
    final snapshot = ClinicSnapshot(
      company: clinicCompanies.first,
      date: baseDate,
      appointments: [
        AppointmentSummary(
          id: 'accent',
          patientName: 'María Pérez',
          startsAt: DateTime(2026, 12, 9, 9),
          endsAt: DateTime(2026, 12, 9, 10),
          service: 'Consulta de ejemplo',
          professional: 'Profesional de ejemplo',
        ),
        AppointmentSummary(
          id: 'other',
          patientName: 'Otra persona de ejemplo',
          startsAt: DateTime(2026, 12, 9, 10),
          endsAt: DateTime(2026, 12, 9, 11),
          service: 'Consulta de ejemplo',
          professional: 'Profesional de ejemplo',
        ),
      ],
    );
    await _pumpScreen(
      tester,
      AgendaScreen(snapshot: snapshot, onDateChanged: (_) {}, onBack: () {}),
    );
    expect(
      find.textContaining('el historial real no está conectado.'),
      findsOneWidget,
    );
    await tester.enterText(
      find.byKey(const ValueKey('agenda-patient-search')),
      'maria perez',
    );
    await tester.pumpAndSettle();
    final card = find.byKey(const ValueKey('agenda-appointment-accent'));
    await _revealAgenda(tester, card);
    expect(find.text('María Pérez'), findsOneWidget);
    expect(
      find.byKey(const ValueKey('agenda-appointment-other')),
      findsNothing,
    );
    expect(tester.takeException(), isNull);
  });

  testWidgets(
    'Los cinco calendarios en demostración no fingen consultar datos reales',
    (tester) async {
      final events = <DateTime>[];
      final snapshot = PreviewRepository().load(
        clinicCompanies.first,
        baseDate,
      );
      await _pumpScreen(
        tester,
        AgendaScreen(
          snapshot: snapshot,
          onDateChanged: events.add,
          onBack: () {},
        ),
      );
      const views = {
        'Semana': 'week',
        'Mes': 'month',
        'Agenda': 'agenda',
        'Próximas': 'upcoming',
        'Año': 'year',
      };
      for (final entry in views.entries) {
        final chip = find.widgetWithText(ChoiceChip, entry.key);
        await tester.ensureVisible(chip);
        await tester.tap(chip);
        await tester.pumpAndSettle();
        final preview = find.byKey(ValueKey('agenda-preview-${entry.value}'));
        await _revealAgenda(tester, preview);
        expect(preview, findsOneWidget);
        expect(
          find.textContaining('Esta demostración no consulta el calendario real.'),
          findsOneWidget,
        );
        expect(
          find.byKey(
            ValueKey('agenda-appointment-${snapshot.appointments.first.id}'),
          ),
          findsNothing,
        );
        expect(find.text(clinicShortDate(baseDate)), findsOneWidget);
        expect(events, isEmpty);
        await tester.tap(find.text('Ver el día seleccionado'));
        await tester.pumpAndSettle();
      }
      expect(tester.takeException(), isNull);
    },
  );

  testWidgets(
    'Anteriores y Futuras filtran únicamente los ejemplos disponibles',
    (tester) async {
      final today = DateUtils.dateOnly(DateTime.now());
      final snapshot = ClinicSnapshot(
        company: clinicCompanies.first,
        date: today,
        appointments: [
          AppointmentSummary(
            id: 'past',
            patientName: 'Ejemplo anterior',
            startsAt: DateTime(today.year, today.month, today.day - 1, 10),
            endsAt: DateTime(today.year, today.month, today.day - 1, 11),
            service: 'Consulta de ejemplo',
            professional: 'Profesional de ejemplo',
          ),
          AppointmentSummary(
            id: 'future',
            patientName: 'Ejemplo futuro',
            startsAt: DateTime(today.year, today.month, today.day + 1, 10),
            endsAt: DateTime(today.year, today.month, today.day + 1, 11),
            service: 'Consulta de ejemplo',
            professional: 'Profesional de ejemplo',
          ),
        ],
      );
      await _pumpScreen(
        tester,
        AgendaScreen(snapshot: snapshot, onDateChanged: (_) {}, onBack: () {}),
      );
      await tester.enterText(
        find.byKey(const ValueKey('agenda-patient-search')),
        'ejemplo',
      );
      await tester.pumpAndSettle();
      final period = find.byKey(const ValueKey('agenda-period-hospital_mia'));
      await tester.ensureVisible(period);
      await tester.tap(period);
      await tester.pumpAndSettle();
      await tester.tap(find.text('Anteriores').last);
      await tester.pumpAndSettle();
      await _revealAgenda(
        tester,
        find.byKey(const ValueKey('agenda-appointment-past')),
      );
      expect(
        find.byKey(const ValueKey('agenda-appointment-future')),
        findsNothing,
      );
      await tester.scrollUntilVisible(
        period,
        -220,
        scrollable: find
            .descendant(
              of: find.byType(AgendaScreen),
              matching: find.byType(Scrollable),
            )
            .first,
      );
      await tester.tap(period);
      await tester.pumpAndSettle();
      await tester.tap(find.text('Futuras').last);
      await tester.pumpAndSettle();
      await _revealAgenda(
        tester,
        find.byKey(const ValueKey('agenda-appointment-future')),
      );
      expect(
        find.byKey(const ValueKey('agenda-appointment-past')),
        findsNothing,
      );
      expect(tester.takeException(), isNull);
    },
  );

  for (final company in clinicCompanies) {
    testWidgets(
      'Home y Agenda ${company.slug}: 320px y texto real2.0 sin overflow',
      (tester) async {
        final snapshot = PreviewRepository().load(company, baseDate);
        await _pumpScreen(
          tester,
          HomeScreen(snapshot: snapshot, onOpen: (_) {}, onCompanyTap: () {}),
          width: 320,
          scale: 2,
        );
        expect(
          MediaQuery.textScalerOf(tester.element(find.byType(HomeScreen)))
              .scale(14),
          28,
        );
        final recent = find.text('PACIENTES RECIENTES');
        await tester.ensureVisible(recent);
        await tester.pumpAndSettle();
        expect(tester.takeException(), isNull, reason: 'Home ${company.slug}');
        await _pumpScreen(
          tester,
          AgendaScreen(
            snapshot: snapshot,
            onDateChanged: (_) {},
            onBack: () {},
          ),
          width: 320,
          scale: 2,
        );
        expect(
          MediaQuery.textScalerOf(tester.element(find.byType(AgendaScreen)))
              .scale(14),
          28,
        );
        final card = find.byKey(
          ValueKey('agenda-appointment-${snapshot.appointments.first.id}'),
        );
        await _revealAgenda(tester, card);
        expect(
          tester.takeException(),
          isNull,
          reason: 'Agenda ${company.slug}',
        );
        await tester.tap(
          find.descendant(
            of: card,
            matching: find.byTooltip('Ver detalle de la cita'),
          ),
        );
        await tester.pumpAndSettle();
        await tester.scrollUntilVisible(
          find.text('FINALIZACIÓN'),
          180,
          scrollable: find
              .descendant(
                of: find.byType(BottomSheet),
                matching: find.byType(Scrollable),
              )
              .first,
          maxScrolls: 25,
        );
        await tester.pumpAndSettle();
        expect(
          tester.takeException(),
          isNull,
          reason: 'Detalle ${company.slug}',
        );
      },
    );
  }
}
