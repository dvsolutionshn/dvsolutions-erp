// Render-only QA from real synthetic Django envelopes. No actual network/POST.
import 'dart:io';
import 'dart:ui' as ui;

import 'package:clinica_mobile/src/clinical_form_models.dart';
import 'package:clinica_mobile/src/models.dart';
import 'package:clinica_mobile/src/screens/clinical_form_screen.dart';
import 'package:clinica_mobile/src/theme.dart';
import 'package:flutter/material.dart';
import 'package:flutter/rendering.dart';
import 'package:flutter/services.dart';
import 'package:flutter_localizations/flutter_localizations.dart';
import 'package:flutter_test/flutter_test.dart';

import '../test/native_agenda_contract_test.dart' as qa;
import '../test/native_agenda_widgets_test.dart'
    show agendaWidgetScope, realAgendaWidget;

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  final output = Platform.environment['CLINICA_QA_DIR'],
      sdk = Platform.environment['FLUTTER_ROOT'];
  if (output == null || sdk == null) throw StateError('Set QA output and SDK');
  final corpus = qa.readAgendaCorpus();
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
    testWidgets('Agenda nativa real ${width.toInt()}', (tester) async {
      tester.view.physicalSize = Size(width, 844);
      tester.view.devicePixelRatio = 1;
      addTearDown(tester.view.resetPhysicalSize);
      addTearDown(tester.view.resetDevicePixelRatio);
      const boundary = Key('agenda-native-qa');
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
          220,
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
        final transport = qa.AgendaCorpusTransport(company.slug, vector);
        final session = await qa.agendaCorpusSession(company.slug, transport);
        final date =
            vector['calendar_month']['meta']['selected_date'] as String;
        Future<void> capture(String name) async {
          expect(
            tester.takeException(),
            isNull,
            reason: '${company.slug}/$name',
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
              '$output/${width.toInt()}-${company.slug}-$name-synthetic.png',
            );
            await file.parent.create(recursive: true);
            await file.writeAsBytes(bytes!.buffer.asUint8List());
            image.dispose();
          });
        }

        for (final view in clinicAgendaViews) {
          final page = await session.api.agenda(date: date, view: view);
          await pump(
            realAgendaWidget(
              company: session.bootstrap!.company,
              date: date,
              page: page,
              view: view,
            ),
          );
          if (view == 'month') {
            await reveal(
              find.byKey(
                ValueKey(
                  'agenda-month-${clinicDate(page.calendar!.days.first.date)}',
                ),
              ),
            );
          } else if (view == 'year') {
            await reveal(
              find.byKey(
                ValueKey(
                  'agenda-year-${page.calendar!.months.first.month.month}',
                ),
              ),
            );
          } else if (view != 'day') {
            await reveal(find.byKey(const Key('agenda-previous-range')));
          } else if (page.items.isNotEmpty) {
            await reveal(
              find.byKey(ValueKey('agenda-appointment-${page.items.first.id}')),
            );
          }
          await capture('calendar-$view');
        }
        for (final action in clinicalAppointmentActions) {
          final raw = vector['action_form_$action']['data'] as Map;
          final scope = agendaWidgetScope(raw);
          await pump(
            ClinicalFormScreen(
              session: session,
              resource: ClinicalFormResource.appointmentAction,
              id: scope.appointmentId,
              appointmentScope: scope,
              sourceCompanyName: clinicCompanies
                  .firstWhere((item) => item.slug == scope.sourceCompanySlug)
                  .name,
            ),
          );
          await capture('action-$action');
          if (action == 'cancel') {
            await reveal(find.byKey(const Key('native-form-submit')));
            await tester.tap(find.byKey(const Key('native-form-submit')));
            await tester.pumpAndSettle();
            await capture('action-cancel-confirmation');
            await tester.tap(find.text('Seguir editando'));
            await tester.pumpAndSettle();
          }
        }
        expect(
          transport.requests.where(
            (request) =>
                request.method == 'POST' &&
                !request.uri.path.contains('/auth/'),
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
