// Local synthetic render QA. No live sockets, invoice writes or native files.
import 'dart:io';
import 'dart:ui' as ui;

import 'package:clinica_mobile/src/clinical_files.dart';
import 'package:clinica_mobile/src/models.dart';
import 'package:clinica_mobile/src/screens/clinical_invoices_screen.dart';
import 'package:clinica_mobile/src/theme.dart';
import 'package:flutter/material.dart';
import 'package:flutter/rendering.dart';
import 'package:flutter/services.dart';
import 'package:flutter_localizations/flutter_localizations.dart';
import 'package:flutter_test/flutter_test.dart';

import '../test/native_invoices_contract_test.dart' as qa;
import '../test/native_invoices_widgets_test.dart' show populateInvoice;
import '../test/native_workflow_widgets_test.dart' show revealForm;

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  final output = Platform.environment['CLINICA_QA_DIR'],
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
  for (final width in [320.0, 390.0]) {
    testWidgets('native invoice synthetic render ${width.toInt()}', (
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
        throw StateError('Renderer may not open or share native files');
      });
      addTearDown(
        () => messenger.setMockMethodCallHandler(ClinicalFiles.channel, null),
      );
      const boundary = Key('native-invoice-render');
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
          final image = await render.toImage(pixelRatio: 1);
          final bytes = await image.toByteData(format: ui.ImageByteFormat.png);
          await Directory(output).create(recursive: true);
          await File('$output/$company-${width.toInt()}-$scene.png')
              .writeAsBytes(bytes!.buffer.asUint8List());
          image.dispose();
        });
        expect(tester.takeException(), isNull);
      }

      for (final company in clinicCompanies) {
        final transport = qa.InvoiceTransport(company.slug),
            session = (await tester.runAsync(
              () => qa.invoiceSession(transport),
            ))!;
        await pump(
          ClinicalQuickInvoiceScreen(
            session: session,
            onBack: () {},
            onInvoices: () {},
          ),
        );
        await capture(company.slug, 'quick-initial');
        await populateInvoice(tester);
        await revealForm(
          tester,
          find.byKey(const ValueKey('invoice-quantity-7')),
        );
        await tester.ensureVisible(find.text('Servicios y productos'));
        FocusManager.instance.primaryFocus?.unfocus();
        await tester.pumpAndSettle();
        await capture(company.slug, 'quick-populated');
        await pump(ClinicalInvoicesScreen(session: session, onBack: () {}));
        await capture(company.slug, 'list');
        await pump(ClinicalInvoiceDetailScreen(session: session, id: '11'));
        await capture(company.slug, 'detail');
        expect(
          transport.requests.where(
            (r) => r.method == 'POST' && !r.uri.path.contains('/auth/'),
          ),
          isEmpty,
        );
        await tester.pumpWidget(const SizedBox.shrink());
        session.dispose();
        await tester.pump();
      }
    });
  }
}
