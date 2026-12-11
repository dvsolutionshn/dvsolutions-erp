// Native UI rendering only. Real Django-shaped synthetic corpus; no HTTP.
import 'dart:io';
import 'dart:ui' as ui;

import 'package:clinica_mobile/src/clinical_api.dart';
import 'package:clinica_mobile/src/clinical_form_models.dart';
import 'package:clinica_mobile/src/clinical_state.dart';
import 'package:clinica_mobile/src/models.dart';
import 'package:clinica_mobile/src/screens/clinical_form_screen.dart';
import 'package:clinica_mobile/src/screens/clinical_record_screen.dart';
import 'package:clinica_mobile/src/theme.dart';
import 'package:flutter/material.dart';
import 'package:flutter/rendering.dart';
import 'package:flutter/services.dart';
import 'package:flutter_localizations/flutter_localizations.dart';
import 'package:flutter_test/flutter_test.dart';

import '../test/native_history_wire_contract_test.dart' as corpus;

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  final output = Platform.environment['CLINICA_QA_DIR'],
      sdk = Platform.environment['FLUTTER_ROOT'];
  if (output == null || sdk == null) {
    throw StateError('Set CLINICA_QA_DIR and FLUTTER_ROOT.');
  }
  final vectors = corpus.readHistoryCorpus();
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
          File('$fonts/materialicons-regular.otf')
              .readAsBytes()
              .then(ByteData.sublistView),
        ))
        .load();
  });
  for (final width in [320.0, 390.0]) {
    testWidgets('Synthetic record/note native rendering ${width.toInt()}px', (
      tester,
    ) async {
      tester.view.physicalSize = Size(width, 844);
      tester.view.devicePixelRatio = 1;
      addTearDown(tester.view.resetPhysicalSize);
      addTearDown(tester.view.resetDevicePixelRatio);
      const boundary = Key('history-qa-root');
      Future<void> reveal(Finder target, {bool backwards = false}) async {
        await tester.scrollUntilVisible(
          target,
          backwards ? -240 : 240,
          scrollable: find
              .byWidgetPredicate(
                (widget) =>
                    widget is Scrollable &&
                    widget.axisDirection == AxisDirection.down,
              )
              .last,
        );
        await tester.pumpAndSettle();
      }

      for (final company in clinicCompanies) {
        final vector = vectors[company.slug] as Map<String, dynamic>,
            transport = corpus.HistoryCorpusTransport(
              vectors[company.slug] as Map<String, dynamic>,
              allowWrites: false,
            );
        final expiry = DateTime.parse(vector['login']['expires_at'] as String);
        final api = ClinicalApiClient(
          config: ClinicalApiConfig.parse(
            'https://history-qa.example',
            enabled: true,
          ),
          transport: transport,
          vault: corpus.HistoryCorpusVault(),
          now: () => expiry.subtract(const Duration(hours: 8)),
        );
        final session = ClinicalSessionController(api)
          ..selectedCompany = company.slug;
        await session.login(username: 'synthetic', password: 'synthetic');
        final patientId = '${vector['record']['data']['patient']['id']}';
        Future<void> pump(Widget screen) async {
          await tester.pumpWidget(
            RepaintBoundary(
              key: boundary,
              child: MaterialApp(
                debugShowCheckedModeBanner: false,
                theme: buildClinicTheme(),
                locale: const Locale('es'),
                supportedLocales: const [Locale('es')],
                localizationsDelegates: GlobalMaterialLocalizations.delegates,
                home: screen,
              ),
            ),
          );
          await tester.pumpAndSettle();
        }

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

        await pump(
          ClinicalRecordScreen(session: session, patientId: patientId),
        );
        await capture('record');
        await reveal(find.byKey(const Key('open-general-record')));
        await tester.tap(find.byKey(const Key('open-general-record')));
        await tester.pumpAndSettle();
        await capture('general');
        await tester.tap(find.byTooltip('Cerrar historia general'));
        await tester.pumpAndSettle();
        final capillary = vector['capillary_detail']['data'] as Map;
        await reveal(
          find.byKey(ValueKey('clinical-note-capilar-${capillary['id']}')),
        );
        await tester.tap(
          find.byKey(ValueKey('clinical-note-capilar-${capillary['id']}')),
        );
        await tester.pumpAndSettle();
        await capture('note-capillary');
        await tester.tap(find.byTooltip('Cerrar nota'));
        await tester.pumpAndSettle();
        final locked = vector['locked_detail']['data'] as Map;
        transport.locked = true;
        await reveal(
          find.byKey(ValueKey('clinical-note-enfermeria-${locked['id']}')),
        );
        await tester.tap(
          find.byKey(ValueKey('clinical-note-enfermeria-${locked['id']}')),
        );
        await tester.pumpAndSettle();
        await capture('note-locked');
        await tester.tap(find.byTooltip('Cerrar nota'));
        await tester.pumpAndSettle();
        transport.locked = false;
        for (final variant in [
          'nurse_create',
          'nurse_edit',
          'capillary_create',
          'capillary_edit',
          'capillary_next',
        ]) {
          transport.selectedSchema = variant;
          final schema = vector[variant]['data'] as Map,
              scope = ClinicalNoteScope(
                patientId: patientId,
                type: schema['scope']['note_type'] as String,
              );
          final id = schema['resource_id']?.toString();
          await pump(
            ClinicalFormScreen(
              key: ValueKey('${company.slug}-$variant'),
              session: session,
              resource: ClinicalFormResource.note,
              id: id,
              noteScope: scope,
            ),
          );
          await capture('form-$variant');
          if (variant == 'capillary_next') {
            await reveal(
              find.byKey(const ValueKey('native-field-editar_respuestas_base')),
            );
            await capture('form-baseline-guard');
          }
          if (variant == 'nurse_create') {
            await reveal(
              find.byKey(const ValueKey('native-field-observaciones')),
            );
            await tester.enterText(
              find.byKey(const ValueKey('native-field-observaciones')),
              'Texto ficticio de nota para captura, no se envía.',
            );
            final confirmation = schema['submit_confirmation'] as Map,
                field =
                    (schema['sections'] as List)
                            .expand(
                              (section) => (section as Map)['fields'] as List,
                            )
                            .firstWhere(
                              (field) => field['name'] == confirmation['field'],
                            )
                        as Map;
            final label =
                field['choices'].firstWhere(
                      (choice) => choice['value'] == confirmation['value'],
                    )['label']
                    as String;
            await reveal(
              find.byKey(ValueKey('native-field-${confirmation['field']}')),
            );
            await tester.tap(
              find.byKey(ValueKey('native-field-${confirmation['field']}')),
            );
            await tester.pumpAndSettle();
            await tester.tap(find.text(label).last);
            await tester.pumpAndSettle();
            await reveal(find.byKey(const Key('native-form-submit')));
            await tester.tap(find.byKey(const Key('native-form-submit')));
            await tester.pumpAndSettle();
            expect(find.text(confirmation['title'] as String), findsOneWidget);
            await capture('finalize-confirmation');
            await tester.tap(find.text('Seguir editando'));
            await tester.pumpAndSettle();
          }
        }
        expect(
          transport.requests.any(
            (r) => r.method == 'POST' && !r.uri.path.endsWith('/auth/login/'),
          ),
          isFalse,
        );
        await tester.pumpWidget(const SizedBox.shrink());
        await tester.pumpAndSettle();
        session.dispose();
      }
    });
  }
}
