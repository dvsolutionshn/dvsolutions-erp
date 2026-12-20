// Offline fabricated Django-envelope render QA. No sockets or provider calls.
import 'dart:io';
import 'dart:ui' as ui;

import 'package:clinica_mobile/src/clinical_form_models.dart';
import 'package:clinica_mobile/src/clinical_files.dart';
import 'package:clinica_mobile/src/models.dart';
import 'package:clinica_mobile/src/screens/clinical_form_screen.dart';
import 'package:clinica_mobile/src/screens/clinical_invoices_screen.dart';
import 'package:clinica_mobile/src/theme.dart';
import 'package:flutter/material.dart';
import 'package:flutter/rendering.dart';
import 'package:flutter/services.dart';
import 'package:flutter_localizations/flutter_localizations.dart';
import 'package:flutter_test/flutter_test.dart';

import '../test/native_api_client_test.dart' as base;
import '../test/native_invoice_actions_test.dart' as synthetic;
import '../test/native_invoice_actions_wire_test.dart' as wire;
import '../test/native_invoices_contract_test.dart' as qa;
import '../test/native_workflow_widgets_test.dart' show revealForm;

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  final output = Platform.environment['CLINICA_ACTIONS_QA_DIR'],
      sdk = Platform.environment['FLUTTER_ROOT'];
  if (output == null || sdk == null) throw StateError('Set QA output and SDK');
  setUpAll(() async {
    final fonts = '$sdk/bin/cache/artifacts/material_fonts';
    await (FontLoader('Roboto')
          ..addFont(
            File('$fonts/roboto-regular.ttf')
                .readAsBytes()
                .then(ByteData.sublistView),
          )
          ..addFont(
            File('$fonts/roboto-bold.ttf')
                .readAsBytes()
                .then(ByteData.sublistView),
          ))
        .load();
    await (FontLoader('MaterialIcons')..addFont(
          File('$fonts/MaterialIcons-Regular.otf')
              .readAsBytes()
              .then(ByteData.sublistView),
        ))
        .load();
  });
  final corpus = wire.readInvoiceActionsCorpus();
  for (final width in [320.0, 390.0]) {
    testWidgets('invoice actions offline render ${width.toInt()}', (
      tester,
    ) async {
      tester.view.physicalSize = Size(width, 900);
      tester.view.devicePixelRatio = 1;
      addTearDown(tester.view.resetPhysicalSize);
      addTearDown(tester.view.resetDevicePixelRatio);
      final messenger =
          TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger;
      messenger.setMockMethodCallHandler(ClinicalFiles.channel, (call) async {
        if (call.method == 'clear') return null;
        throw StateError('No native file opening/sharing in renderer');
      });
      addTearDown(
        () => messenger.setMockMethodCallHandler(ClinicalFiles.channel, null),
      );
      const boundary = Key('invoice-actions-render');
      Future<void> pump(Widget screen) async {
        await tester.pumpWidget(const SizedBox.shrink());
        await tester.pump();
        await tester.pumpWidget(
          RepaintBoundary(
            key: boundary,
            child: MaterialApp(
              debugShowCheckedModeBanner: false,
              theme: buildClinicTheme(),
              locale: const Locale('es'),
              supportedLocales: const [Locale('es')],
              localizationsDelegates: GlobalMaterialLocalizations.delegates,
              builder: (context, child) => MediaQuery(
                data: MediaQuery.of(
                  context,
                ).copyWith(textScaler: TextScaler.linear(width == 320 ? 2 : 1)),
                child: child!,
              ),
              home: Scaffold(body: screen),
            ),
          ),
        );
        await tester.pumpAndSettle();
      }

      Future<void> capture(String company, String scene) async {
        final render = tester.renderObject<RenderRepaintBoundary>(
          find.byKey(boundary),
        );
        await tester.runAsync(() async {
          final image = await render.toImage(pixelRatio: 1),
              bytes = await image.toByteData(format: ui.ImageByteFormat.png);
          await Directory(output).create(recursive: true);
          await File('$output/$company-${width.toInt()}-$scene.png')
              .writeAsBytes(bytes!.buffer.asUint8List());
          image.dispose();
        });
        expect(tester.takeException(), isNull);
      }

      for (final company in clinicCompanies) {
        final vector = corpus[company.slug] as Map<String, dynamic>;
        for (final action in wire.actionWireKeys.keys) {
          final transport = wire.InvoiceActionsWireTransport(
                company.slug,
                vector,
                allowWrites: false,
              ),
              session = (await tester.runAsync(
                () => qa.invoiceSession(transport),
              ))!,
              scope = wire.wireScope(vector, action);
          await pump(
            ClinicalFormScreen(
              session: session,
              resource: ClinicalFormResource.invoiceAction,
              id: scope.invoiceId,
              invoiceActionScope: scope,
            ),
          );
          final form = vector[wire.actionWireKeys[action]!.first]['data'],
              fields = (form['sections'] as List)
                  .expand((s) => s['fields'] as List)
                  .toList(),
              focusName = action.startsWith('delete_')
                  ? 'confirmacion'
                  : action == 'send'
                  ? 'confirm'
                  : action.startsWith('payment_') && action != 'payment_void'
                  ? 'payment_mode'
                  : fields.firstWhere((f) => f['read_only'] != true)['name'];
          await revealForm(
            tester,
            find.byKey(ValueKey('native-field-$focusName')),
          );
          await capture(company.slug, action);
          await tester.pumpWidget(const SizedBox.shrink());
          session.dispose();
          await tester.pump();
        }
        for (final scene in ['more-actions', 'ledger']) {
          final transport = wire.InvoiceActionsWireTransport(
                company.slug,
                vector,
                detailKey: scene == 'ledger'
                    ? 'detail_after_payment'
                    : 'detail_before',
                allowWrites: false,
              ),
              session = (await tester.runAsync(
                () => qa.invoiceSession(transport),
              ))!,
              id =
                  '${vector[scene == 'ledger' ? 'detail_after_payment' : 'detail_before']['data']['id']}';
          await pump(ClinicalInvoiceDetailScreen(session: session, id: id));
          if (scene == 'more-actions') {
            await revealForm(
              tester,
              find.byKey(const Key('invoice-more-actions')),
            );
            await tester.tap(find.byKey(const Key('invoice-more-actions')));
          } else {
            final ledger = find.textContaining('Cobros registrados ·');
            await tester.scrollUntilVisible(
              ledger,
              500,
              maxScrolls: 200,
              scrollable: find.byType(Scrollable).last,
            );
            await tester.pumpAndSettle();
            await tester.tap(ledger);
          }
          await tester.pumpAndSettle();
          await capture(company.slug, scene);
          await tester.pumpWidget(const SizedBox.shrink());
          session.dispose();
          await tester.pump();
        }
        for (final status in ['sent', 'unknown']) {
          // Receipt-only simulated POST against an in-memory transport. Never HTTP.
          final transport = synthetic.actionTransport(
                company.slug,
                postResponse: base.jsonResponse({
                  'ok': true,
                  'company': base.testCompany(company.slug),
                  'data': {
                    'id': 11,
                    'status': status,
                    'sent': status == 'sent',
                    'retry_allowed': false,
                  },
                }),
              ),
              session = (await tester.runAsync(
                () => qa.invoiceSession(transport),
              ))!;
          await pump(
            ClinicalFormScreen(
              session: session,
              resource: ClinicalFormResource.invoiceAction,
              id: '11',
              invoiceActionScope: const ClinicalInvoiceActionScope(
                invoiceId: '11',
                action: 'send',
              ),
            ),
          );
          await revealForm(
            tester,
            find.byKey(const ValueKey('native-field-confirm')),
          );
          await tester.tap(find.byType(SwitchListTile));
          await tester.pumpAndSettle();
          await revealForm(tester, find.byKey(const Key('native-form-submit')));
          await tester.tap(find.byKey(const Key('native-form-submit')));
          await tester.pumpAndSettle();
          await tester.tap(find.text('Confirmar acción').last);
          await tester.pumpAndSettle();
          await revealForm(
            tester,
            find.byKey(const Key('invoice-delivery-result')),
          );
          await capture(company.slug, 'send-$status');
          await tester.pumpWidget(const SizedBox.shrink());
          session.dispose();
          await tester.pump();
        }
      }
    });
  }
}
