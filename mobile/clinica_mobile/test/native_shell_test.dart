import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:clinica_mobile/src/app.dart';
import 'package:clinica_mobile/src/models.dart';
import 'package:clinica_mobile/src/screens/agenda_screen.dart';

void main() {
  testWidgets('Entrada segura no recoge claves ni simula sesión real', (
    tester,
  ) async {
    await tester.pumpWidget(const ClinicNativeApp());
    expect(find.text('App clínica nativa'), findsOneWidget);
    expect(find.byType(TextField), findsNothing);
    expect(find.byKey(const Key('preview-banner')), findsNothing);
    await tester.tap(find.text('Ver vista previa con datos ficticios'));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('preview-banner')), findsOneWidget);
    expect(tester.takeException(), isNull);
  });

  testWidgets('Navegación nativa de pacientes y búsqueda no abre ninguna web', (
    tester,
  ) async {
    await tester.pumpWidget(const ClinicNativeApp(previewEnabled: true));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const ValueKey('nav-patients')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('patient-search')), findsOneWidget);
    await tester.enterText(find.byKey(const Key('patient-search')), '0002');
    await tester.pumpAndSettle();
    expect(find.text('Paciente de ejemplo 02'), findsOneWidget);
    expect(find.text('Paciente de ejemplo 01'), findsNothing);
    expect(find.byKey(const Key('preview-banner')), findsOneWidget);
    expect(tester.takeException(), isNull);
  });

  testWidgets('Lo pendiente no finge emitir facturas', (tester) async {
    await tester.pumpWidget(const ClinicNativeApp(previewEnabled: true));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const ValueKey('nav-quickInvoice')));
    await tester.pumpAndSettle();
    expect(find.textContaining('Adaptación nativa pendiente'), findsOneWidget);
    expect(find.byType(TextField), findsNothing);
    expect(find.textContaining('emitida'), findsNothing);
    expect(tester.takeException(), isNull);
  });

  testWidgets(
    'Cambiar empresa en preview conserva el día elegido, no da acceso real',
    (tester) async {
      tester.view.physicalSize = const Size(390, 844);
      tester.view.devicePixelRatio = 1;
      addTearDown(tester.view.resetPhysicalSize);
      addTearDown(tester.view.resetDevicePixelRatio);
      await tester.pumpWidget(const ClinicNativeApp(previewEnabled: true));
      await tester.pumpAndSettle();
      await tester.tap(find.byKey(const ValueKey('nav-agenda')));
      await tester.pumpAndSettle();
      final date = tester
          .widget<AgendaScreen>(find.byType(AgendaScreen))
          .snapshot
          .date;
      final target = DateTime(
        date.year,
        date.month,
        date.day - date.weekday % 7 + 3,
      );
      final day = find.byKey(ValueKey('agenda-day-${clinicDate(target)}'));
      await tester.scrollUntilVisible(
        day,
        180,
        scrollable: find
            .descendant(
              of: find.byType(AgendaScreen),
              matching: find.byType(Scrollable),
            )
            .first,
      );
      await tester.pumpAndSettle();
      await tester.ensureVisible(day);
      await tester.tap(day);
      await tester.pumpAndSettle();
      for (final company in clinicCompanies) {
        await tester.tap(find.byKey(const ValueKey('nav-home')));
        await tester.pumpAndSettle();
        final selector = find.byKey(const ValueKey('home-company-selector'));
        await tester.ensureVisible(selector);
        await tester.tap(selector);
        await tester.pumpAndSettle();
        final choice = find.widgetWithText(ListTile, company.name);
        await tester.ensureVisible(choice);
        await tester.tap(choice);
        await tester.pumpAndSettle();
        await tester.tap(find.byKey(const ValueKey('nav-agenda')));
        await tester.pumpAndSettle();
        final snapshot = tester
            .widget<AgendaScreen>(find.byType(AgendaScreen))
            .snapshot;
        expect(snapshot.company.slug, company.slug);
        expect(clinicDate(snapshot.date), clinicDate(target));
        expect(find.byKey(const Key('preview-banner')), findsOneWidget);
        expect(tester.takeException(), isNull);
      }
    },
  );

  testWidgets(
    'Entrada sin conexión sigue accesible con pantalla baja y texto grande',
    (tester) async {
      tester.view.physicalSize = const Size(320, 400);
      tester.view.devicePixelRatio = 1;
      tester.platformDispatcher.textScaleFactorTestValue = 2;
      addTearDown(tester.view.resetPhysicalSize);
      addTearDown(tester.view.resetDevicePixelRatio);
      addTearDown(tester.platformDispatcher.clearTextScaleFactorTestValue);
      await tester.pumpWidget(const ClinicNativeApp());
      await tester.pumpAndSettle();
      final enter = find.text('Ver vista previa con datos ficticios');
      await tester.ensureVisible(enter);
      await tester.tap(enter);
      await tester.pumpAndSettle();
      expect(find.byKey(const Key('preview-banner')), findsOneWidget);
      expect(tester.takeException(), isNull);
    },
  );

  for (final width in [320.0, 390.0, 430.0]) {
    for (final scale in [1.0, 1.4]) {
      testWidgets('Pantallas básicas sin overflow ${width}x844 texto $scale', (
        tester,
      ) async {
        tester.view.physicalSize = Size(width, 844);
        tester.view.devicePixelRatio = 1;
        tester.platformDispatcher.textScaleFactorTestValue = scale;
        addTearDown(tester.view.resetPhysicalSize);
        addTearDown(tester.view.resetDevicePixelRatio);
        addTearDown(tester.platformDispatcher.clearTextScaleFactorTestValue);
        await tester.pumpWidget(const ClinicNativeApp(previewEnabled: true));
        await tester.pumpAndSettle();
        expect(
          tester.getSize(find.byType(AnimatedSwitcher)).height,
          greaterThan(200),
        );
        expect(
          MediaQuery.textScalerOf(
            tester.element(find.byType(ClinicPreviewShell)),
          ).scale(14),
          closeTo(14 * scale, .001),
        );
        expect(tester.takeException(), isNull);
        for (final section in ['patients', 'agenda', 'home', 'quickInvoice']) {
          await tester.tap(find.byKey(ValueKey('nav-$section')));
          await tester.pumpAndSettle();
          expect(tester.takeException(), isNull, reason: section);
        }
      });
    }
  }
}
