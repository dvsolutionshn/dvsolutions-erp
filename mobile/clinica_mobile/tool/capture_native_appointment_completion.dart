// Offline fabricated UI QA; only in-memory fixture requests, never providers.
import 'dart:io';
import 'dart:ui' as ui;

import 'package:clinica_mobile/src/clinical_form_models.dart';
import 'package:clinica_mobile/src/models.dart';
import 'package:clinica_mobile/src/screens/clinical_form_screen.dart';
import 'package:clinica_mobile/src/screens/clinical_appointment_control_screen.dart';
import 'package:clinica_mobile/src/theme.dart';
import 'package:flutter/material.dart';
import 'package:flutter/rendering.dart';
import 'package:flutter/services.dart';
import 'package:flutter_localizations/flutter_localizations.dart';
import 'package:flutter_test/flutter_test.dart';

import '../test/native_appointment_completion_test.dart' as qa;
import '../test/native_workflow_widgets_test.dart' show revealForm;

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  final output = Platform.environment['CLINICA_APPOINTMENT_QA_DIR'],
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
    testWidgets('appointment completion offline render ${width.toInt()}', (
      tester,
    ) async {
      tester.view.physicalSize = Size(width, 900);
      tester.view.devicePixelRatio = 1;
      addTearDown(tester.view.resetPhysicalSize);
      addTearDown(tester.view.resetDevicePixelRatio);
      const boundary = Key('appointment-completion-render');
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
          'appointment',
          'quick-patient',
          'linked-create',
          'locked-detail',
          'day-list',
          'draft-fallback',
          'unknown-create',
          if (company.slug == 'hospital_mia') 'service-picker',
        ]) {
          final transport = qa.AppointmentCompletionTransport(company.slug)
                ..locked = scene == 'locked-detail'
                ..areaOnly = scene == 'day-list'
                ..unknown = scene == 'unknown-create',
              session = (await tester.runAsync(
                () => qa.completionSession(transport),
              ))!;
          const scope = ClinicalLinkedControlCreateScope(
            patientId: '5',
            kind: 'camara_hiperbarica',
            appointmentId: '11',
            sourceCompanySlug: 'hospital_mia',
          );
          if (scene == 'day-list') {
            await pump(
              Builder(
                builder: (context) => TextButton(
                  onPressed: () => showAppointmentControls(
                    context,
                    session: session,
                    kind: 'camara_hiperbarica',
                  ),
                  child: const Text('Abrir citas'),
                ),
              ),
            );
            await tester.tap(find.text('Abrir citas'));
            await tester.pumpAndSettle();
          } else if (scene == 'locked-detail') {
            await pump(
              ClinicalAppointmentControlScreen(
                session: session,
                action: const ClinicalAppointmentControlAction(
                  scope: scope,
                  label: 'Cámara desde citas',
                  sourceName: 'Hospital Mía',
                  sourceInitial: 'H',
                  canCreate: false,
                  canRead: true,
                  locked: true,
                ),
              ),
            );
          } else if ([
            'linked-create',
            'draft-fallback',
            'unknown-create',
          ].contains(scene)) {
            await pump(
              ClinicalFormScreen(
                session: session,
                resource: ClinicalFormResource.linkedControlCreate,
                id: '11',
                linkedCreateScope: scope,
                sourceCompanyName: 'Hospital Mía',
              ),
            );
            if (scene == 'linked-create') {
              await revealForm(
                tester,
                find.byKey(const Key('native-form-submit')),
              );
            } else {
              await revealForm(
                tester,
                find.byKey(const Key('native-form-submit')),
              );
              await tester.tap(find.byKey(const Key('native-form-submit')));
              await tester.pumpAndSettle();
              await revealForm(
                tester,
                find.text(
                  scene == 'draft-fallback'
                      ? 'Borrador guardado; la sesión no se finalizó.'
                      : 'El resultado quedó sin confirmar. No se reenviará ni se habilitará otro intento automáticamente. Cerrá y consultá el registro antes de continuar.',
                ),
              );
            }
          } else {
            await pump(
              ClinicalFormScreen(
                session: session,
                resource: ClinicalFormResource.appointment,
              ),
            );
            if (scene == 'quick-patient') {
              await revealForm(
                tester,
                find.byKey(const Key('appointment-quick-patient')),
              );
              await tester.tap(
                find.byKey(const Key('appointment-quick-patient')),
              );
              await tester.pumpAndSettle();
              await revealForm(
                tester,
                find.byKey(const ValueKey('native-field-nombre')),
              );
            } else if (scene == 'service-picker') {
              await revealForm(
                tester,
                find.byKey(const Key('appointment-select-services')),
              );
              await tester.tap(
                find.byKey(const Key('appointment-select-services')),
              );
              await tester.pumpAndSettle();
            } else {
              await revealForm(
                tester,
                find.byKey(const ValueKey('native-field-paciente')),
              );
            }
          }
          await capture(company.slug, scene);
          await tester.pumpWidget(const SizedBox.shrink());
          session.dispose();
          await tester.pump();
        }
      }
    });
  }
}
