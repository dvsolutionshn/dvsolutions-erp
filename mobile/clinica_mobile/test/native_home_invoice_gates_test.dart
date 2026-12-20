import 'package:clinica_mobile/src/models.dart';
import 'package:clinica_mobile/src/screens/home_screen.dart';
import 'package:clinica_mobile/src/theme.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  for (final company in clinicCompanies) {
    for (final allowed in const [
      (false, false),
      (true, false),
      (false, true),
      (true, true),
    ]) {
      testWidgets('Inicio conserva tarjetas y permisos independientes '
          '${company.slug} $allowed', (tester) async {
        tester.view.physicalSize = const Size(320, 844);
        tester.view.devicePixelRatio = 1;
        addTearDown(tester.view.resetPhysicalSize);
        addTearDown(tester.view.resetDevicePixelRatio);
        ClinicSection? opened;
        await tester.pumpWidget(
          MaterialApp(
            theme: buildClinicTheme(),
            builder: (context, child) => MediaQuery(
              data: MediaQuery.of(context)
                  .copyWith(textScaler: const TextScaler.linear(2)),
              child: child!,
            ),
            home: Scaffold(
              body: HomeScreen(
                snapshot: ClinicSnapshot(
                  company: company,
                  date: DateTime(2026, 12, 20),
                  isPreview: false,
                ),
                showQuickInvoice: allowed.$1,
                showInvoices: allowed.$2,
                onOpen: (section) => opened = section,
                onCompanyTap: () {},
              ),
            ),
          ),
        );
        final quick = find.byKey(const ValueKey('home-action-quickInvoice'));
        final invoices = find.byKey(const ValueKey('home-action-invoices'));
        expect(quick, allowed.$1 ? findsOneWidget : findsNothing);
        expect(invoices, allowed.$2 ? findsOneWidget : findsNothing);
        expect(
          find.byKey(const ValueKey('home-action-patients')),
          findsOneWidget,
        );
        expect(
          find.byKey(const ValueKey('home-action-agenda')),
          findsOneWidget,
        );
        expect(
          find.byKey(const ValueKey('home-action-inventory')),
          findsOneWidget,
        );
        expect(
          find.byKey(const ValueKey('home-action-functions')),
          findsOneWidget,
        );
        expect(tester.takeException(), isNull);
        if (allowed.$1 || allowed.$2) {
          final target = allowed.$1 ? quick : invoices;
          await tester.ensureVisible(target);
          await tester.tap(target);
          expect(
            opened,
            allowed.$1 ? ClinicSection.quickInvoice : ClinicSection.invoices,
          );
        }
        expect(tester.takeException(), isNull);
        await tester.pumpWidget(const SizedBox.shrink());
      });
    }
  }
}
