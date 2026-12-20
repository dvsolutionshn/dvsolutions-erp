// Local render QA over sanitized HTTP metadata. No upload, preview or picker.
import 'dart:io';
import 'dart:ui' as ui;

import 'package:clinica_mobile/src/clinical_files.dart';
import 'package:clinica_mobile/src/clinical_form_models.dart';
import 'package:clinica_mobile/src/models.dart';
import 'package:clinica_mobile/src/screens/clinical_form_screen.dart';
import 'package:clinica_mobile/src/screens/clinical_photos_screen.dart';
import 'package:clinica_mobile/src/theme.dart';
import 'package:flutter/material.dart';
import 'package:flutter/rendering.dart';
import 'package:flutter/services.dart';
import 'package:flutter_localizations/flutter_localizations.dart';
import 'package:flutter_test/flutter_test.dart';

import '../test/native_photos_contract_test.dart' as photos;
import '../test/native_workspace_extras_contract_test.dart' as extras;
import '../test/native_workspace_widgets_test.dart' show revealWorkspace;

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  final output = Platform.environment['CLINICA_QA_DIR'],
      sdk = Platform.environment['FLUTTER_ROOT'];
  if (output == null || sdk == null) throw StateError('Set QA output and SDK');
  final corpus = photos.readPhotosCorpus();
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
    testWidgets('Fotos nativas ${width.toInt()}', (tester) async {
      tester.view.physicalSize = Size(width, 844);
      tester.view.devicePixelRatio = 1;
      addTearDown(tester.view.resetPhysicalSize);
      addTearDown(tester.view.resetDevicePixelRatio);
      const boundary = Key('native-photo-render-qa');
      final nativeCalls = <MethodCall>[];
      final messenger =
          TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger;
      messenger.setMockMethodCallHandler(ClinicalFiles.channel, (call) async {
        nativeCalls.add(call);
        // Session setup/disposal requests privacy cleanup. Keep that mocked;
        // only picker/open/export/share would access a native file operation.
        if (call.method == 'clear' &&
            call.arguments['preserveExports'] == false) {
          return null;
        }
        throw StateError('Render QA must not open a picker or native file');
      });
      addTearDown(
        () => messenger.setMockMethodCallHandler(ClinicalFiles.channel, null),
      );
      var captures = 0, contexts = 0;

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

      for (final company in clinicCompanies) {
        final vector = corpus[company.slug] as Map<String, dynamic>,
            transport = photos.PhotoTransport(company.slug, vector),
            session = (await tester.runAsync(
              () => extras.extrasSession(company.slug, transport),
            ))!;
        // Authentication is fixture-only setup. All rendered screen traffic
        // below must be metadata GET, never a write or protected binary read.
        transport.requests.clear();
        final features = [
          'product_photos',
          'patient_photos',
          if ({'hospital_mia', 'serviciosmedicos'}.contains(company.slug))
            'appointment_photos',
        ];
        expect((vector['forms'] as Map).keys, unorderedEquals(features));

        Future<void> capture(String name) async {
          expect(
            tester.takeException(),
            isNull,
            reason: '${company.slug}/$name/${width.toInt()}',
          );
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

        for (final feature in features) {
          final scope = photos.photoScope(vector, feature);
          await pump(
            ClinicalFormScreen(
              session: session,
              resource: ClinicalFormResource.workspace,
              id: scope.recordId,
              workspaceScope: scope,
            ),
          );
          expect(find.byKey(const Key('native-form-close')), findsOneWidget);
          await capture('$feature-form-top');
          await revealWorkspace(
            tester,
            find.byKey(const Key('native-form-submit')),
          );
          await capture('$feature-form-bottom');
          await pump(
            ClinicalPhotosScreen(
              session: session,
              descriptor: photos.photoDescriptor(vector, feature),
            ),
          );
          expect(find.byKey(const Key('native-photos-close')), findsOneWidget);
          expect(find.text('image/png'), findsWidgets);
          await capture('$feature-gallery');
          contexts++;
        }
        expect(
          transport.requests.every((request) => request.method == 'GET'),
          isTrue,
        );
        expect(
          transport.requests.where(
            (request) => request.uri.path.endsWith('/file/'),
          ),
          isEmpty,
        );
        expect(transport.multipartSnapshots, isEmpty);
        expect(transport.servedBytes, isEmpty);
        await tester.pumpWidget(const SizedBox.shrink());
        session.dispose();
      }
      expect(
        nativeCalls.every(
          (call) =>
              call.method == 'clear' &&
              call.arguments['preserveExports'] == false,
        ),
        isTrue,
      );
      expect(contexts, 10);
      expect(captures, 30);
    }, timeout: const Timeout(Duration(minutes: 5)));
  }
}
