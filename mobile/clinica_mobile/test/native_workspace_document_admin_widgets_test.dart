import 'dart:convert';

import 'package:clinica_mobile/src/clinical_files.dart';
import 'package:clinica_mobile/src/screens/clinical_form_screen.dart';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';

import 'native_document_widgets_test.dart' show documentSize;
import 'native_workspace_document_admin_test.dart' as admin;
import 'native_workspace_extras_contract_test.dart' as extras;
import 'native_workspace_extras_widgets_test.dart' show pumpExtraForm;
import 'native_workspace_widgets_test.dart' show revealWorkspace;

Future<void> revealDocumentAdmin(WidgetTester tester, Finder target) async {
  final outer = find
      .descendant(
        of: find.byType(ClinicalFormScreen),
        matching: find.byType(Scrollable),
      )
      .first;
  for (var attempt = 0; attempt < 80; attempt++) {
    final scroll = tester.state<ScrollableState>(outer);
    if (target.evaluate().isNotEmpty) {
      await tester.ensureVisible(target);
      await tester.pumpAndSettle();
      expect(target.hitTestable(), findsOneWidget);
      return;
    }
    scroll.position.jumpTo(
      (scroll.position.pixels + 200).clamp(0, scroll.position.maxScrollExtent),
    );
    await tester.pumpAndSettle();
  }
  expect(
    target,
    findsOneWidget,
    reason: tester
        .widgetList<Text>(find.byType(Text))
        .map((text) => text.data)
        .join(' | '),
  );
}

void main() {
  final corpus = admin.readDocumentAdminCorpus();
  for (final company in corpus.keys) {
    testWidgets(
      'Plantillas y manuales $company a320 texto2 no usan paciente ni asociaciones ajenas',
      (tester) async {
        await documentSize(tester, scale: 2);
        final vector = extras.copyExtras(corpus[company]);
        final transport = admin.DocumentAdminTransport(company, vector);
        final session = (await tester.runAsync(
          () => extras.extrasSession(company, transport),
        ))!;
        addTearDown(session.dispose);
        await pumpExtraForm(
          tester,
          session,
          admin.documentAdminScope(vector, 'recipe_templates_edit'),
        );
        await revealDocumentAdmin(
          tester,
          find.byKey(const Key('add-native-medication')),
        );
        expect(find.text('Aplicar plantilla'), findsNothing);
        expect(find.text('Adjuntar manual'), findsNothing);
        await tester.tap(find.byKey(const Key('add-native-medication')));
        await tester.pumpAndSettle();
        if (vector['forms']['recipe_templates_edit']['data']['recipe']['catalogue_enabled'] ==
            true) {
          await tester.tap(find.text('Buscar en el catálogo'));
          await tester.pumpAndSettle();
          final option =
              vector['options']['recipe_template_products']['data']['items']
                  .first;
          await tester.ensureVisible(find.text(option['label']).last);
          await tester.tap(find.text(option['label']).last);
          await tester.pumpAndSettle();
          final request = transport.requests.lastWhere(
            (r) => r.uri.path.endsWith('/options/'),
          );
          expect(
            request.uri.path,
            contains('/workspace/administration/recipe_templates/'),
          );
          expect(request.uri.queryParameters['field'], 'producto');
          expect(request.uri.queryParameters['action'], 'edit');
          expect(
            request.uri.queryParameters['record_id'],
            '${vector['forms']['recipe_templates_edit']['data']['scope']['record_id']}',
          );
        } else {
          expect(find.text('Buscar en el catálogo'), findsNothing);
        }
        await tester.scrollUntilVisible(
          find.text('Agregar a la plantilla'),
          200,
          scrollable: find
              .descendant(
                of: find.byType(ListView).last,
                matching: find.byType(Scrollable),
              )
              .first,
          maxScrolls: 80,
        );
        await tester.pumpAndSettle();
        expect(find.text('Agregar a la receta'), findsNothing);
        expect(find.text('Agregar a la plantilla'), findsOneWidget);
        await tester.tap(find.text('Cancelar').last);
        await tester.pumpAndSettle();
        expect(extras.extrasWrites(transport), isEmpty);
        session.suspend();
        await tester.pumpAndSettle();
        expect(find.byKey(const Key('add-native-medication')), findsNothing);
        expect(
          transport.requests.where((r) => r.uri.path.contains('/patients/')),
          isEmpty,
        );
        expect(tester.takeException(), isNull);
      },
    );
  }

  testWidgets(
    'Manual PDF usa selector nativo20MiB y no reemplaza ni envía hasta guardar',
    (tester) async {
      await documentSize(tester, width: 320, scale: 2);
      final calls = <MethodCall>[];
      final messenger =
          TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger;
      messenger.setMockMethodCallHandler(ClinicalFiles.channel, (call) async {
        calls.add(call);
        if (call.method == 'pick') {
          return {
            'name': 'manual-qa.pdf',
            'mime': 'application/pdf',
            'bytes': Uint8List.fromList(utf8.encode('%PDF-synthetic')),
          };
        }
        return null;
      });
      addTearDown(
        () => messenger.setMockMethodCallHandler(ClinicalFiles.channel, null),
      );
      final vector = extras.copyExtras(corpus['medical_spa']);
      final transport = admin.DocumentAdminTransport('medical_spa', vector);
      final session = (await tester.runAsync(
        () => extras.extrasSession('medical_spa', transport),
      ))!;
      addTearDown(session.dispose);
      await pumpExtraForm(
        tester,
        session,
        admin.documentAdminScope(vector, 'manuals_edit'),
      );
      await revealWorkspace(tester, find.text('Seleccionar archivo'));
      expect(find.textContaining('máximo 20 MiB'), findsOneWidget);
      await tester.tap(find.text('Seleccionar archivo'));
      await tester.pumpAndSettle();
      final pick = calls.singleWhere((call) => call.method == 'pick');
      expect(pick.arguments['maxBytes'], 20 * 1024 * 1024);
      expect(pick.arguments['extensions'], ['pdf']);
      expect(find.text('manual-qa.pdf'), findsOneWidget);
      expect(extras.extrasWrites(transport), isEmpty);
      await revealWorkspace(tester, find.text('Quitar selección'));
      await tester.tap(find.text('Quitar selección'));
      await tester.pumpAndSettle();
      expect(find.text('manual-qa.pdf'), findsNothing);
      await revealWorkspace(
        tester,
        find.byKey(const Key('native-form-submit')),
      );
      expect(
        find.textContaining('se conserva el PDF existente'),
        findsOneWidget,
      );
      expect(extras.extrasWrites(transport), isEmpty);
      expect(tester.takeException(), isNull);
    },
  );
}
