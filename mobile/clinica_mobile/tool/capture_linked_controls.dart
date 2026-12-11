// Native rendering against inert synthetic HTTP corpus; no socket is opened.
import 'dart:io';
import 'dart:ui' as ui;

import 'package:clinica_mobile/src/clinical_form_models.dart';
import 'package:clinica_mobile/src/models.dart';
import 'package:clinica_mobile/src/screens/agenda_screen.dart';
import 'package:clinica_mobile/src/screens/clinical_form_screen.dart';
import 'package:clinica_mobile/src/theme.dart';
import 'package:flutter/material.dart';
import 'package:flutter/rendering.dart';
import 'package:flutter/services.dart';
import 'package:flutter_localizations/flutter_localizations.dart';
import 'package:flutter_test/flutter_test.dart';

import '../test/native_linked_control_contract_test.dart' as qa;
import '../test/native_linked_control_widgets_test.dart' show linkedWidgetScope;

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  final output = Platform.environment['CLINICA_QA_DIR'];
  final sdk = Platform.environment['FLUTTER_ROOT'];
  if (output == null || sdk == null) throw StateError('Set QA output and SDK');
  final corpus = qa.readLinkedControlCorpus();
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
    testWidgets('Controles con cita nativos ${width.toInt()}', (tester) async {
      tester.view.physicalSize = Size(width, 844);
      tester.view.devicePixelRatio = 1;
      addTearDown(tester.view.resetPhysicalSize);
      addTearDown(tester.view.resetDevicePixelRatio);
      const boundary = Key('linked-native-qa');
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

      Future<void> reveal(Finder target, {bool backwards = false}) async {
        await tester.scrollUntilVisible(
          target,
          backwards ? -230 : 230,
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
        for (final short in ['camera', 'post']) {
          late qa.LinkedControlCorpusTransport transport;
          transport = qa.LinkedControlCorpusTransport(
            company.slug,
            vector,
            allowWrites: true,
            responseOverride: (request) =>
                request.method == 'POST' &&
                    request.uri.path.endsWith('/linked/')
                ? transport.response(vector['draft_saved_result_$short'])
                : null,
          );
          final session = await qa.linkedControlCorpusSession(
            company.slug,
            transport,
          );
          final form = vector['form_$short']['data'] as Map;
          final scope = linkedWidgetScope(form);
          Future<void> capture(String name) async {
            expect(
              tester.takeException(),
              isNull,
              reason: '${company.slug}/$short/$name',
            );
            final render = tester.renderObject<RenderRepaintBoundary>(
              find.byKey(boundary),
            );
            await tester.runAsync(() async {
              final image = await render.toImage(pixelRatio: 2);
              final bytes = await image.toByteData(
                format: ui.ImageByteFormat.png,
              );
              final file = File(
                '$output/${width.toInt()}-${company.slug}-$short-$name-synthetic.png',
              );
              await file.parent.create(recursive: true);
              await file.writeAsBytes(bytes!.buffer.asUint8List());
              image.dispose();
            });
          }

          final appointment = await session.api.appointmentDetail(
            '${vector['appointment_$short']['data']['id']}',
          );
          await pump(
            ClinicAppointmentDetails(
              appointment: appointment,
              isPreview: false,
              editableLinkedKinds: {scope.kind},
              onEditLinkedControl: (_) {},
            ),
          );
          await reveal(
            find.byKey(
              ValueKey('edit-native-appointment-control-${scope.kind}'),
            ),
          );
          await capture('agenda-entry');
          await pump(
            ClinicalFormScreen(
              session: session,
              resource: ClinicalFormResource.linkedControlSession,
              id: scope.sessionId,
              linkedScope: scope,
              sourceCompanyName: appointment.linkedControls.single.sourceName,
            ),
          );
          await capture('form');
          await reveal(find.byKey(const ValueKey('native-field-accion')));
          await tester.tap(find.byKey(const ValueKey('native-field-accion')));
          await tester.pumpAndSettle();
          final fields = (form['sections'] as List).expand(
            (section) => section['fields'] as List,
          );
          final action =
              fields.firstWhere((field) => field['name'] == 'accion') as Map;
          final label =
              (action['choices'] as List).firstWhere(
                    (choice) => choice['value'] == 'finalizar',
                  )['label']
                  as String;
          await tester.tap(find.text(label).last);
          await tester.pumpAndSettle();
          await reveal(find.byKey(const Key('native-form-submit')));
          await tester.tap(find.byKey(const Key('native-form-submit')));
          await tester.pumpAndSettle();
          await capture('confirmation');
          expect(
            transport.requests.where(
              (r) => r.uri.path.endsWith('/linked/') && r.method == 'POST',
            ),
            isEmpty,
          );
          await tester.tap(
            find.widgetWithText(
              FilledButton,
              form['submit_confirmation']['confirm_label'],
            ),
          );
          await tester.pumpAndSettle();
          await reveal(
            find.byKey(const Key('native-linked-draft-saved')),
            backwards: true,
          );
          await capture('draft-saved');
          expect(
            transport.requests.where(
              (r) => r.uri.path.endsWith('/linked/') && r.method == 'POST',
            ),
            hasLength(1),
          );
          await tester.pumpWidget(const SizedBox.shrink());
          session.dispose();
          await tester.pump();
        }
      }
    });
  }
}
