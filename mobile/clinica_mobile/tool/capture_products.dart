// Render-only native QA; sanitized Django fixtures, no sockets or writes.
import 'dart:convert';
import 'dart:io';
import 'dart:ui' as ui;

import 'package:clinica_mobile/src/clinical_form_models.dart';
import 'package:clinica_mobile/src/models.dart';
import 'package:clinica_mobile/src/screens/clinical_products_screen.dart';
import 'package:clinica_mobile/src/screens/clinical_product_history_screen.dart';
import 'package:clinica_mobile/src/screens/clinical_form_screen.dart';
import 'package:clinica_mobile/src/theme.dart';
import 'package:flutter/material.dart';
import 'package:flutter/rendering.dart';
import 'package:flutter/services.dart';
import 'package:flutter_localizations/flutter_localizations.dart';
import 'package:flutter_test/flutter_test.dart';

import '../test/native_products_contract_test.dart' as qa;

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  final output = Platform.environment['CLINICA_QA_DIR'],
      sdk = Platform.environment['FLUTTER_ROOT'];
  if (output == null || sdk == null) throw StateError('Set QA output and SDK');
  final corpus = qa.readProductsCorpus();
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
    testWidgets('Productos inventario nativo ${width.toInt()}', (tester) async {
      tester.view.physicalSize = Size(width, 844);
      tester.view.devicePixelRatio = 1;
      addTearDown(tester.view.resetPhysicalSize);
      addTearDown(tester.view.resetDevicePixelRatio);
      const boundary = Key('products-native-qa');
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
        final vector = jsonDecode(
              jsonEncode(corpus[company.slug]),
            ) as Map<String, dynamic>,
            transport = qa.ProductsCorpusTransport(company.slug, vector),
            session = (await tester.runAsync(
              () => qa.productsCorpusSession(company.slug, transport),
            ))!;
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
                bytes = await image.toByteData(format: ui.ImageByteFormat.png),
                file = File(
                  '$output/${width.toInt()}-${company.slug}-$name-synthetic.png',
                );
            await file.parent.create(recursive: true);
            await file.writeAsBytes(bytes!.buffer.asUint8List());
            image.dispose();
          });
        }

        final id = '${vector['product_edit_form']['data']['resource_id']}';
        for (final mode in ['catalog', 'stock']) {
          await pump(
            ClinicalProductsScreen(
              session: session,
              onBack: () {},
              initialMode: mode,
            ),
          );
          await capture('products-$mode-top');
          await reveal(find.byKey(ValueKey('native-product-$id')));
          await capture('products-$mode-results');
          await tester.tap(find.byKey(ValueKey('native-product-$id')));
          await tester.pumpAndSettle();
          await capture('product-$mode-detail');
          if (mode == 'stock') {
            await reveal(find.byKey(const Key('product-warehouses')));
            await tester.tap(find.byKey(const Key('product-warehouses')));
            await tester.pumpAndSettle();
            await capture('product-warehouses');
            await tester.tap(find.byTooltip('Cerrar bodegas'));
            await tester.pumpAndSettle();
            await reveal(find.byKey(const Key('product-lots')));
            await tester.tap(find.byKey(const Key('product-lots')));
            await tester.pumpAndSettle();
            await capture('product-lots-fefo');
          }
        }
        await pump(ClinicalProductHistoryScreen(session: session));
        await capture('inventory-history-filters');
        final movement = vector['history_global']['data']['items'].first;
        await reveal(
          find.byKey(
            ValueKey(
              'inventory-movement-${movement['origin']}-${movement['id']}',
            ),
          ),
        );
        await capture('inventory-history-movement');
        for (final edit in [false, true]) {
          await pump(
            ClinicalFormScreen(
              session: session,
              resource: ClinicalFormResource.product,
              id: edit ? id : null,
            ),
          );
          await capture(edit ? 'product-edit' : 'product-create');
          await reveal(find.byKey(const ValueKey('native-field-precio')));
          await capture(edit ? 'product-edit-price' : 'product-create-price');
        }
        for (final op in ['lot', 'transfer', 'adjust']) {
          final raw = vector['stock_forms'][op]['data']['scope'];
          await pump(
            ClinicalFormScreen(
              session: session,
              resource: ClinicalFormResource.stockOperation,
              id: raw['product_id'] == null ? null : '${raw['product_id']}',
              stockScope: ClinicalStockScope(
                operation: op,
                productId: raw['product_id'] == null
                    ? null
                    : '${raw['product_id']}',
              ),
            ),
          );
          await capture('stock-$op');
          await reveal(find.byKey(const ValueKey('native-field-cantidad')));
          await capture('stock-$op-quantity');
        }
        expect(
          transport.requests.where(
            (r) =>
                r.method == 'POST' &&
                (r.uri.path.contains('/products/') ||
                    r.uri.path.contains('/inventory/')),
          ),
          isEmpty,
        );
        await tester.pumpWidget(const SizedBox.shrink());
        session.dispose();
      }
    });
  }
}
