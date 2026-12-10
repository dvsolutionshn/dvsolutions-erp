import 'dart:convert';
import 'dart:io';

import 'package:clinica_mobile/src/models.dart';
import 'package:clinica_mobile/src/navigation_reference.dart';
import 'package:clinica_mobile/src/preview_navigation.dart';
import 'package:clinica_mobile/src/screens/functions_screen.dart';
import 'package:clinica_mobile/src/theme.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

Map<String, dynamic> inventory() =>
    jsonDecode(File('docs/parity_inventory.json').readAsStringSync())
        as Map<String, dynamic>;

void main() {
  test(
    'Inventario y navegación son referencias, no permisos ni módulos live',
    () {
      final document = inventory();
      final families = document['screen_families'] as List<dynamic>;
      final counts = document['counts'] as Map<String, dynamic>;
      expect(families, hasLength(counts['screen_families'] as int));
      expect(
        families.every((family) => family['state'] == 'pending_native'),
        isTrue,
      );
      final reference = NavigationReference.fromJson(document);
      expect(
        previewNavigation.groups
            .map(
              (group) => [
                group.id,
                group.title,
                group.entries.map((entry) => [entry.id, entry.title]).toList(),
              ],
            )
            .toList(),
        reference.groups
            .map(
              (group) => [
                group.id,
                group.title,
                group.entries.map((entry) => [entry.id, entry.title]).toList(),
              ],
            )
            .toList(),
      );
      expect(reference.groups.map((group) => group.title), [
        'Clínica',
        'Operación',
        'Administración',
      ]);
      expect(reference.groups.map((group) => group.entries.length), [
        17,
        10,
        6,
      ]);
      final keys = reference.groups
          .expand((group) => group.entries)
          .map((e) => e.id);
      expect(keys.toSet(), hasLength(33));
      for (final hidden
          in document['navigation_duplicates_hidden_only'] as List) {
        expect(keys, isNot(contains(hidden)));
      }
      for (final hidden in [
        'contabilidad',
        'cxc',
        'cxp',
        'notas_credito',
        'onix',
      ]) {
        expect(keys, isNot(contains(hidden)));
      }
      final subflows = families.fold<int>(
        0,
        (sum, family) => sum + (family['subflows'] as List).length,
      );
      expect(subflows, counts['subflows']);
    },
  );

  test('Un catálogo que se presenta como autorización o live se rechaza', () {
    final unauthorized = inventory();
    unauthorized['navigation_reference']['authorization'] = 'granted';
    expect(
      () => NavigationReference.fromJson(unauthorized),
      throwsFormatException,
    );
    final live = inventory();
    live['navigation_reference']['entries'][0]['state'] = 'live';
    expect(() => NavigationReference.fromJson(live), throwsFormatException);
  });

  for (final scale in [1.0, 2.0]) {
    testWidgets('Menú nativo de referencia 320px texto $scale', (tester) async {
      tester.view.physicalSize = const Size(320, 844);
      tester.view.devicePixelRatio = 1;
      tester.platformDispatcher.textScaleFactorTestValue = scale;
      addTearDown(tester.view.resetPhysicalSize);
      addTearDown(tester.view.resetDevicePixelRatio);
      addTearDown(tester.platformDispatcher.clearTextScaleFactorTestValue);
      await tester.pumpWidget(
        MaterialApp(
          theme: buildClinicTheme(),
          home: Scaffold(
            body: FunctionsScreen(company: clinicCompanies.last, onBack: () {}),
          ),
        ),
      );
      await tester.pump();
      await tester.pumpAndSettle();
      final group = find.byKey(const ValueKey('function-group-operation'));
      await tester.scrollUntilVisible(group, 180);
      await tester.pumpAndSettle();
      await tester.ensureVisible(group);
      await tester.pumpAndSettle();
      await tester.tap(group);
      await tester.pumpAndSettle();
      expect(
        find.textContaining('no representa permisos concedidos'),
        findsOneWidget,
      );
      final purchase = find.byKey(const ValueKey('function-compras'));
      await tester.scrollUntilVisible(purchase, 250);
      await tester.pumpAndSettle();
      await tester.ensureVisible(purchase);
      await tester.pumpAndSettle();
      expect(find.text('Compras'), findsOneWidget);
      await tester.tap(purchase);
      await tester.pumpAndSettle();
      expect(
        find.textContaining('Adaptación nativa pendiente'),
        findsOneWidget,
      );
      expect(find.byType(TextField), findsNothing);
      expect(tester.takeException(), isNull);
    });
  }
}
