// Rendering of actual Django-shaped synthetic responses only. No clinical POST.
import 'dart:io';
import 'dart:ui' as ui;

import 'package:clinica_mobile/src/clinical_form_models.dart';
import 'package:clinica_mobile/src/models.dart';
import 'package:clinica_mobile/src/screens/clinical_documents_screen.dart';
import 'package:clinica_mobile/src/screens/clinical_form_screen.dart';
import 'package:clinica_mobile/src/theme.dart';
import 'package:flutter/material.dart';
import 'package:flutter/rendering.dart';
import 'package:flutter/services.dart';
import 'package:flutter_localizations/flutter_localizations.dart';
import 'package:flutter_test/flutter_test.dart';

import '../test/native_document_wire_contract_test.dart' as corpus;

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  final output = Platform.environment['CLINICA_QA_DIR'],
      sdk = Platform.environment['FLUTTER_ROOT'];
  if (output == null || sdk == null) {
    throw StateError('Set CLINICA_QA_DIR and FLUTTER_ROOT');
  }
  final vectors = corpus.readDocumentCorpus();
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
    testWidgets(
      'Recetas/documentos reales sintéticos render ${width.toInt()}',
      (tester) async {
        tester.view.physicalSize = Size(width, 844);
        tester.view.devicePixelRatio = 1;
        addTearDown(tester.view.resetPhysicalSize);
        addTearDown(tester.view.resetDevicePixelRatio);
        const boundary = Key('document-qa-root');
        Future<void> reveal(Finder target) async {
          await tester.scrollUntilVisible(
            target,
            220,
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
              transport = corpus.DocumentCorpusTransport(
                company.slug,
                vectors[company.slug] as Map<String, dynamic>,
              );
          final session = await corpus.documentCorpusSession(
            company.slug,
            transport,
          );
          expect(session.ready, true);
          final patientId =
              '${vector['recipe_create']['data']['scope']['patient_id']}';
          Future<void> pump(Widget screen) async {
          // Each capture route gets the same fresh State as an actual modal.
          // Never reuse a previous patient's/form's State by widget type.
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
              final image = await render.toImage(pixelRatio: 2),
                  bytes = await image.toByteData(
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
            ClinicalDocumentsScreen(
              session: session,
              patientId: patientId,
              section: ClinicalDocumentsSection.recipes,
            ),
          );
          await capture('recipes');
          final recipeTitle =
              vector['recipe_list']['data']['items'][0]['diagnosis'] as String;
          await reveal(
            find.text(recipeTitle.isEmpty ? 'Receta médica' : recipeTitle),
          );
          await tester.tap(
            find.text(recipeTitle.isEmpty ? 'Receta médica' : recipeTitle),
          );
          await tester.pumpAndSettle();
          await capture('recipe-detail');
        await tester.tap(find.byTooltip('Cerrar').last);
        await tester.pumpAndSettle();
          await pump(
            ClinicalFormScreen(
              session: session,
              resource: ClinicalFormResource.recipe,
              patientId: patientId,
            ),
          );
          await capture('recipe-create');
          await reveal(find.byKey(const Key('add-native-medication')));
          await capture('recipe-medications');
          await tester.tap(find.byKey(const Key('add-native-medication')));
          await tester.pumpAndSettle();
          await capture('recipe-medication-editor');
          await tester.tap(find.text('Cancelar'));
          await tester.pumpAndSettle();
          await reveal(find.text('Aplicar plantilla'));
          await tester.tap(find.text('Aplicar plantilla'));
          await tester.pumpAndSettle();
          final templateLabel =
              vector['recipe_options']['plantilla']['data']['items'][0]['label']
                  as String;
          await tester.tap(find.text(templateLabel));
          await tester.pumpAndSettle();
          await capture('recipe-template-confirmation');
          await tester.tap(find.text('Cancelar'));
          await tester.pumpAndSettle();
          await pump(
            ClinicalDocumentsScreen(
              session: session,
              patientId: patientId,
              section: ClinicalDocumentsSection.documents,
            ),
          );
          await capture('documents');
          final docTitle =
              vector['document_list']['data']['items'][0]['title'] as String;
          await reveal(find.text(docTitle));
          await tester.tap(find.text(docTitle));
          await tester.pumpAndSettle();
          await capture('document-detail');
        await tester.tap(find.byTooltip('Cerrar').last);
        await tester.pumpAndSettle();
          for (final kind in [
            'examen',
            'evolucion',
            'consentimiento',
            'documento',
          ]) {
            final categories = kind == 'documento'
                ? [
                    'laboratorio',
                    'radiologico',
                    'documento',
                    'remision',
                    'detalle_remision',
                    'incapacidad',
                  ]
                : [''];
            for (final category in categories) {
              await pump(
                ClinicalFormScreen(
                  session: session,
                  resource: ClinicalFormResource.document,
                  patientId: patientId,
                  documentKind: kind,
                  documentCategory: category,
                ),
              );
              await capture(
                'document-form-$kind${category.isEmpty ? '' : '-$category'}',
              );
              if (kind != 'documento') {
                await reveal(find.text('Archivos del documento'));
                await capture('document-upload-$kind');
              }
            }
          }
          await pump(
            ClinicalDocumentsScreen(
              session: session,
              patientId: '',
              section: ClinicalDocumentsSection.manuals,
            ),
          );
          await capture('manuals');
          final manualTitle =
              vector['manual_list']['data']['items'][0]['title'] as String;
          await reveal(find.text(manualTitle));
          await tester.tap(find.text(manualTitle));
          await tester.pumpAndSettle();
          await capture('manual-detail');
          expect(
            transport.requests.where(
              (request) =>
                  request.method == 'POST' &&
                  !request.uri.path.endsWith('/auth/login/'),
            ),
            isEmpty,
          );
          await tester.pumpWidget(const SizedBox.shrink());
          session.dispose();
          await tester.pump();
        }
      },
    );
  }
}
