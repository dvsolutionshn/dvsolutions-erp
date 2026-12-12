// Native render-only QA: inert synthetic URL, clipboard fake, no real socket.
import 'dart:io';
import 'dart:ui' as ui;

import 'package:clinica_mobile/src/models.dart';
import 'package:clinica_mobile/src/screens/clinical_registration_screen.dart';
import 'package:clinica_mobile/src/screens/patients_screen.dart';
import 'package:clinica_mobile/src/theme.dart';
import 'package:clinica_mobile/src/widgets.dart';
import 'package:flutter/material.dart';
import 'package:flutter/rendering.dart';
import 'package:flutter/services.dart';
import 'package:flutter_localizations/flutter_localizations.dart';
import 'package:flutter_test/flutter_test.dart';

import '../test/native_registration_contract_test.dart' as qa;

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  final output = Platform.environment['CLINICA_QA_DIR'],
      sdk = Platform.environment['FLUTTER_ROOT'];
  if (output == null || sdk == null) throw StateError('Set QA output and SDK');
  final corpus = qa.readRegistrationCorpus();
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
    testWidgets('Registro nativo ${width.toInt()}', (tester) async {
      tester.view.physicalSize = Size(width, 844);
      tester.view.devicePixelRatio = 1;
      addTearDown(tester.view.resetPhysicalSize);
      addTearDown(tester.view.resetDevicePixelRatio);
      const boundary = Key('registration-native-qa');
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

      Future<void> reveal(Finder target) async {
        await tester.scrollUntilVisible(
          target,
          210,
          scrollable: find
              .byWidgetPredicate(
                (widget) =>
                    widget is Scrollable &&
                    widget.axisDirection == AxisDirection.down &&
                    widget.restorationId != 'editable',
              )
              .last,
        );
        await tester.pumpAndSettle();
      }

      for (final company in clinicCompanies) {
        final vector = corpus[company.slug] as Map<String, dynamic>;
        final transport = qa.RegistrationCorpusTransport(
          company.slug,
          vector,
          allowWrites: true,
        );
        final session = await qa.registrationCorpusSession(
          company.slug,
          transport,
        );
        Future<void> capture(String name) async {
          expect(
            tester.takeException(),
            isNull,
            reason: '${company.slug}/$name',
          );
          expect(find.textContaining('A' * 43), findsNothing);
          final render = tester.renderObject<RenderRepaintBoundary>(
            find.byKey(boundary),
          );
          await tester.runAsync(() async {
            final image = await render.toImage(pixelRatio: 2);
            final bytes = await image.toByteData(
              format: ui.ImageByteFormat.png,
            );
            final file = File(
              '$output/${width.toInt()}-${company.slug}-$name-synthetic.png',
            );
            await file.parent.create(recursive: true);
            await file.writeAsBytes(bytes!.buffer.asUint8List());
            image.dispose();
          });
        }

        final patients = await session.api.patients();
        await pump(
          PatientsScreen(
            snapshot: ClinicSnapshot(
              company: session.bootstrap!.company,
              date: DateTime(2030, 1, 4),
              isPreview: false,
              patients: patients.items,
              patientTotal: patients.total,
            ),
            onBack: () {},
            onGenerateRegistrationLink: () {},
            readStatus: ClinicReadStatus(
              page: patients.page,
              total: patients.total,
            ),
          ),
        );
        await reveal(find.byKey(const Key('generate-registration-link')));
        await capture('patients-entry');
        final clipboard = qa.RegistrationMemoryClipboard();
        await pump(
          ClinicalRegistrationScreen(session: session, clipboard: clipboard),
        );
        await reveal(find.byKey(const Key('registration-result')));
        expect(clipboard.attempts, 1);
        await capture('copied');
        await reveal(find.byKey(const Key('registration-another')));
        await tester.tap(find.byKey(const Key('registration-another')));
        await tester.pumpAndSettle();
        await capture('another-confirmation');
        await tester.tap(find.text('Cancelar'));
        await tester.pumpAndSettle();
        final replayClipboard = qa.RegistrationMemoryClipboard();
        await pump(
          ClinicalRegistrationScreen(
            session: session,
            clipboard: replayClipboard,
          ),
        );
        await reveal(find.byKey(const Key('registration-result')));
        expect(replayClipboard.attempts, 0);
        await capture('replay');
        await pump(
          RegistrationOnlyPatients(
            session: session,
            onBack: () {},
            onGenerate: () {},
          ),
        );
        await capture('generate-only-entry');
        final failedTransport = qa.RegistrationCorpusTransport(
          company.slug,
          vector,
          allowWrites: true,
          responseOverride: (request) {
            if (request.method == 'POST' &&
                request.uri.path.endsWith('/registration-link/')) {
              throw StateError('Synthetic disconnected response');
            }
            return null;
          },
        );
        final failedSession = await qa.registrationCorpusSession(
          company.slug,
          failedTransport,
        );
        final failedClipboard = qa.RegistrationMemoryClipboard();
        await pump(
          ClinicalRegistrationScreen(
            session: failedSession,
            clipboard: failedClipboard,
          ),
        );
        await reveal(find.byKey(const Key('registration-unknown')));
        await capture('unknown-result');
        expect(failedClipboard.attempts, 0);
        expect(
          transport.requests.where(
            (request) =>
                request.method == 'POST' &&
                request.uri.path.endsWith('/registration-link/'),
          ),
          hasLength(2),
        );
        expect(
          failedTransport.requests.where(
            (request) =>
                request.method == 'POST' &&
                request.uri.path.endsWith('/registration-link/'),
          ),
          hasLength(1),
        );
        await tester.pumpWidget(const SizedBox.shrink());
        failedSession.dispose();
        session.dispose();
        await tester.pump();
      }
    });
  }
}
