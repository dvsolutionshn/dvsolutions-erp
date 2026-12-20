// Local render QA: sanitized HTTP fixtures and in-memory transports only.
// Opening/scrolling forms never submits a workspace write or selects a file.
import 'dart:io';
import 'dart:ui' as ui;

import 'package:clinica_mobile/src/clinical_form_models.dart';
import 'package:clinica_mobile/src/clinical_state.dart';
import 'package:clinica_mobile/src/models.dart';
import 'package:clinica_mobile/src/screens/clinical_form_screen.dart';
import 'package:clinica_mobile/src/theme.dart';
import 'package:flutter/material.dart';
import 'package:flutter/rendering.dart';
import 'package:flutter/services.dart';
import 'package:flutter_localizations/flutter_localizations.dart';
import 'package:flutter_test/flutter_test.dart';

import '../test/native_workspace_document_admin_test.dart' as admin;
import '../test/native_workspace_extras_contract_test.dart' as extras;
import '../test/native_workspace_widgets_test.dart' show revealWorkspace;

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  final output = Platform.environment['CLINICA_QA_DIR'],
      sdk = Platform.environment['FLUTTER_ROOT'];
  if (output == null || sdk == null) throw StateError('Set QA output and SDK');
  final extrasCorpus = extras.readExtrasCorpus(),
      administrationCorpus = admin.readDocumentAdminCorpus();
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
    testWidgets('Extras nativos ${width.toInt()}', (tester) async {
      tester.view.physicalSize = Size(width, 844);
      tester.view.devicePixelRatio = 1;
      addTearDown(tester.view.resetPhysicalSize);
      addTearDown(tester.view.resetDevicePixelRatio);
      const boundary = Key('workspace-extras-native-qa');
      var captures = 0;

      Future<void> pump(
        ClinicalSessionController session,
        ClinicalWorkspaceScope scope,
      ) async {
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
              home: Scaffold(
                body: ClinicalFormScreen(
                  session: session,
                  resource: ClinicalFormResource.workspace,
                  id: scope.recordId,
                  workspaceScope: scope,
                ),
              ),
            ),
          ),
        );
        await tester.pumpAndSettle();
      }

      for (final company in clinicCompanies) {
        Future<void> capture(String name) async {
          expect(
            tester.takeException(),
            isNull,
            reason: '${company.slug}/$name/${width.toInt()}',
          );
          expect(find.byKey(const Key('native-form-close')), findsOneWidget);
          final render = tester.renderObject<RenderRepaintBoundary>(
            find.byKey(boundary),
          );
          await tester.runAsync(() async {
            final image = await render.toImage(pixelRatio: 2),
                bytes = await image.toByteData(format: ui.ImageByteFormat.png),
                file = File(
                  '$output/${width.toInt()}-${company.slug}-$name-synthetic.png',
                );
            await file.parent.create(recursive: true);
            await file.writeAsBytes(bytes!.buffer.asUint8List());
            image.dispose();
          });
          captures++;
        }

        Future<void> renderPair(
          ClinicalSessionController session,
          ClinicalWorkspaceScope scope,
          String name,
        ) async {
          await pump(session, scope);
          await capture('$name-top');
          await revealWorkspace(
            tester,
            find.byKey(const Key('native-form-submit')),
          );
          await capture('$name-bottom');
        }

        final extrasVector = extrasCorpus[company.slug] as Map<String, dynamic>,
            extrasTransport = extras.ExtrasTransport(
              company.slug,
              extrasVector,
            ),
            extrasSession = (await tester.runAsync(
              () => extras.extrasSession(company.slug, extrasTransport),
            ))!;
        // Fixture authentication is setup only. All subsequent form traffic
        // must remain GET, with transport writes disabled by default.
        extrasTransport.requests.clear();
        for (final feature in ['preconsultations', 'series']) {
          await renderPair(
            extrasSession,
            extras.extrasScope(extrasVector, feature),
            feature,
          );
        }
        expect(
          extrasTransport.requests.every((r) => r.method == 'GET'),
          isTrue,
        );
        await tester.pumpWidget(const SizedBox.shrink());
        extrasSession.dispose();

        final adminVector =
                administrationCorpus[company.slug] as Map<String, dynamic>,
            adminTransport = admin.DocumentAdminTransport(
              company.slug,
              adminVector,
            ),
            adminSession = (await tester.runAsync(
              () => extras.extrasSession(company.slug, adminTransport),
            ))!;
        adminTransport.requests.clear();
        for (final feature in ['recipe_templates', 'manuals']) {
          await renderPair(
            adminSession,
            admin.documentAdminScope(adminVector, '${feature}_edit'),
            feature,
          );
        }
        expect(adminTransport.requests.every((r) => r.method == 'GET'), isTrue);
        expect(adminTransport.multipartSnapshots, isEmpty);
        await tester.pumpWidget(const SizedBox.shrink());
        adminSession.dispose();
      }
      expect(captures, 32);
    }, timeout: const Timeout(Duration(minutes: 5)));
  }
}
