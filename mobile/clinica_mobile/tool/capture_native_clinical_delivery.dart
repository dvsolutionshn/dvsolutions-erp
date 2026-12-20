// Offline fabricated rendering; no sockets, providers or patient data.
import 'dart:io';
import 'dart:ui' as ui;

import 'package:clinica_mobile/src/clinical_form_models.dart';
import 'package:clinica_mobile/src/models.dart';
import 'package:clinica_mobile/src/screens/clinical_delivery_screen.dart';
import 'package:clinica_mobile/src/screens/clinical_delivery_composer_screen.dart';
import 'package:clinica_mobile/src/screens/clinical_delivery_history.dart';
import 'package:clinica_mobile/src/screens/clinical_form_screen.dart';
import 'package:clinica_mobile/src/theme.dart';
import 'package:flutter/material.dart';
import 'package:flutter/rendering.dart';
import 'package:flutter/services.dart';
import 'package:flutter_localizations/flutter_localizations.dart';
import 'package:flutter_test/flutter_test.dart';

import '../test/native_clinical_delivery_test.dart' as qa;
import '../test/native_workflow_widgets_test.dart' show revealForm;

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  final output = Platform.environment['CLINICA_DELIVERY_QA_DIR'],
      sdk = Platform.environment['FLUTTER_ROOT'];
  if (output == null || sdk == null) throw StateError('Set output and SDK');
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
    testWidgets('offline clinical delivery render ${width.toInt()}', (
      tester,
    ) async {
      tester.view.physicalSize = Size(width, 900);
      tester.view.devicePixelRatio = 1;
      addTearDown(tester.view.resetPhysicalSize);
      addTearDown(tester.view.resetDevicePixelRatio);
      const boundary = Key('clinical-delivery-render');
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
        for (final scene in [
          'recipe-preview',
          'expense-preview',
          'manual-picker',
          'prepared',
          'partial',
          'unknown',
          'preconsultation',
          'history',
        ]) {
          final transport = qa.ClinicalDeliveryTransport(company.slug)
                ..unknown = scene == 'unknown'
                ..status = scene == 'partial' ? 'partial' : 'sent'
                ..readonly = scene == 'history',
              session = (await tester.runAsync(
                () => qa.deliverySession(transport),
              ))!;
          if (scene == 'manual-picker') {
            await pump(
              ClinicalDeliveryComposerScreen(
                session: session,
                kind: 'manuals',
                patientId: '5',
              ),
            );
            await qa.tapDelivery(tester, const Key('delivery-choose-document'));
          } else if (scene == 'history') {
            await pump(
              ListView(
                padding: const EdgeInsets.all(18),
                children: [
                  Text(
                    company.name,
                    style: const TextStyle(
                      fontSize: 23,
                      fontWeight: FontWeight.w800,
                    ),
                  ),
                  ClinicalDeliveryHistoryPanel(session: session),
                ],
              ),
            );
            await qa.tapDelivery(tester, const Key('clinical-manual-history'));
          } else if (scene == 'preconsultation') {
            await pump(
              ClinicalFormScreen(
                session: session,
                resource: ClinicalFormResource.workspace,
                workspaceScope: const ClinicalWorkspaceScope(
                  family: 'clinical',
                  feature: 'preconsultations',
                  action: 'create',
                  patientId: '5',
                ),
              ),
            );
            await qa.tapDelivery(tester, const Key('native-form-submit'));
            await revealForm(
              tester,
              find.byKey(const Key('workspace-created-result')),
            );
          } else {
            final kind = ['prepared', 'partial'].contains(scene)
                    ? 'manuals'
                    : scene == 'expense-preview'
                    ? 'expense'
                    : 'recipe',
                channel = scene == 'prepared'
                    ? 'whatsapp_manual'
                    : scene == 'expense-preview'
                    ? 'correo'
                    : 'whatsapp';
            await pump(
              ClinicalDeliveryScreen(
                session: session,
                scope: qa.deliveryScope(kind, channel: channel),
              ),
            );
            if (scene == 'expense-preview') {
              await qa.tapDelivery(
                tester,
                const Key('clinical-delivery-preview'),
              );
              await tester.drag(
                find.byType(ListView).first,
                const Offset(0, 1600),
              );
              await tester.pumpAndSettle();
            } else if (['prepared', 'partial', 'unknown'].contains(scene)) {
              await qa.tapDelivery(tester, const Key('clinical-delivery-send'));
              await qa.tapDelivery(
                tester,
                const Key('clinical-delivery-confirm'),
              );
              final key = scene == 'unknown'
                  ? const Key('clinical-delivery-error')
                  : const Key('clinical-delivery-receipt');
              await revealForm(tester, find.byKey(key));
            }
          }
          await capture(company.slug, scene);
          await tester.pumpWidget(const SizedBox.shrink());
          await tester.pump();
          session.dispose();
        }
      }
    });
  }
}
