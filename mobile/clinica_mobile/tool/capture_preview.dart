// Explicit offline rendering tool, not an integration/device certification.
// Run with CLINICA_QA_DIR and FLUTTER_ROOT set, using `flutter test`.
import 'dart:io';
import 'dart:ui' as ui;

import 'package:clinica_mobile/src/app.dart';
import 'package:clinica_mobile/src/models.dart';
import 'package:flutter/material.dart';
import 'package:flutter/rendering.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  final output = Platform.environment['CLINICA_QA_DIR'];
  final sdk = Platform.environment['FLUTTER_ROOT'];
  if (output == null || sdk == null) {
    throw StateError(
      'Set CLINICA_QA_DIR and FLUTTER_ROOT for offline captures.',
    );
  }
  setUpAll(() async {
    final fonts = '$sdk/bin/cache/artifacts/material_fonts';
    await (FontLoader('Roboto')
          ..addFont(
            File('$fonts/roboto-regular.ttf')
                .readAsBytes()
                .then((bytes) => ByteData.sublistView(bytes)),
          )
          ..addFont(
            File('$fonts/roboto-bold.ttf')
                .readAsBytes()
                .then((bytes) => ByteData.sublistView(bytes)),
          ))
        .load();
    await (FontLoader('MaterialIcons')..addFont(
          File('$fonts/materialicons-regular.otf')
              .readAsBytes()
              .then((bytes) => ByteData.sublistView(bytes)),
        ))
        .load();
    // Flutter widget tests use Ahem for styles with no explicit family.
    // Substitute a readable SDK font for captures only, not the app theme.
    await (FontLoader('Ahem')..addFont(
          File('$fonts/roboto-regular.ttf')
              .readAsBytes()
              .then((bytes) => ByteData.sublistView(bytes)),
        ))
        .load();
  });

  for (final width in [320.0, 390.0]) {
    testWidgets('Offline native captures ${width.toInt()}px', (tester) async {
      tester.view.physicalSize = Size(width, 844);
      tester.view.devicePixelRatio = 1;
      addTearDown(tester.view.resetPhysicalSize);
      addTearDown(tester.view.resetDevicePixelRatio);
      const boundaryKey = Key('capture-root');
      await tester.pumpWidget(
        const RepaintBoundary(
          key: boundaryKey,
          child: ClinicNativeApp(previewEnabled: true),
        ),
      );
      await tester.pumpAndSettle();

      Future<void> capture(String name) async {
        expect(tester.takeException(), isNull, reason: name);
        final boundary = tester.renderObject<RenderRepaintBoundary>(
          find.byKey(boundaryKey),
        );
        await tester.runAsync(() async {
          final image = await boundary.toImage(pixelRatio: 2);
          final data = await image.toByteData(format: ui.ImageByteFormat.png);
          final destination = File('$output/${width.toInt()}-$name.png');
          await destination.parent.create(recursive: true);
          await destination.writeAsBytes(data!.buffer.asUint8List());
          image.dispose();
        });
      }

      Future<void> goHome() async {
        await tester.tap(find.byKey(const ValueKey('nav-home')));
        await tester.pumpAndSettle();
        final scroll = find.byKey(const PageStorageKey('clinic-home-scroll'));
        final state = tester.state<ScrollableState>(
          find.descendant(of: scroll, matching: find.byType(Scrollable)),
        );
        state.position.jumpTo(0);
        await tester.pumpAndSettle();
      }

      for (final company in clinicCompanies) {
        await goHome();
        final selector = find.byKey(const ValueKey('home-company-selector'));
        await tester.ensureVisible(selector);
        await tester.tap(selector);
        await tester.pumpAndSettle();
        final option = find.widgetWithText(ListTile, company.name);
        await tester.ensureVisible(option);
        await tester.tap(option);
        await tester.pumpAndSettle();
        await goHome();
        await capture('${company.slug}-inicio');
        await tester.tap(find.byKey(const ValueKey('nav-patients')));
        await tester.pumpAndSettle();
        await capture('${company.slug}-pacientes');
        await tester.tap(find.byKey(const ValueKey('nav-agenda')));
        await tester.pumpAndSettle();
        await capture('${company.slug}-agenda');
        await goHome();
        final functions = find.byKey(const ValueKey('home-action-functions'));
        await tester.ensureVisible(functions);
        await tester.tap(functions);
        await tester.pump();
        await tester.pumpAndSettle();
        await capture('${company.slug}-funciones');
      }
    });
  }
}
