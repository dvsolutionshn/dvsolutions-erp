// Native UI exercised only with sanitized, synthetic Django responses.
import 'dart:convert';

import 'package:clinica_mobile/src/clinical_api.dart';
import 'package:clinica_mobile/src/clinical_form_models.dart';
import 'package:clinica_mobile/src/clinical_state.dart';
import 'package:clinica_mobile/src/models.dart';
import 'package:clinica_mobile/src/screens/clinical_form_screen.dart';
import 'package:clinica_mobile/src/screens/clinical_products_screen.dart';
import 'package:clinica_mobile/src/screens/clinical_product_history_screen.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'native_products_contract_test.dart' as qa;
import 'native_document_widgets_test.dart' show documentSize;
import 'native_workflow_widgets_test.dart' show revealForm, pumpWorkflowRoute;

Map<String, dynamic> productVector(String company) =>
    jsonDecode(jsonEncode(qa.readProductsCorpus()[company]))
        as Map<String, dynamic>;

Future<ClinicalSessionController> productSession(
  WidgetTester tester,
  qa.ProductsCorpusTransport transport,
  String company,
) async {
  final session = (await tester.runAsync(
    () => qa.productsCorpusSession(company, transport),
  ))!;
  addTearDown(session.dispose);
  return session;
}

void productOnlyCaps(Map<String, dynamic> vector, Iterable<String> allowed) {
  final caps = vector['bootstrap']['capabilities'] as Map;
  for (final key in caps.keys.toList()) {
    caps[key] = allowed.contains(key);
  }
  for (final key in allowed) {
    caps[key] = true;
  }
}

Iterable<ClinicalRequest> productRequests(
  qa.ProductsCorpusTransport transport,
) => transport.requests.where(
  (request) =>
      request.uri.path.contains('/products/') ||
      request.uri.path.contains('/inventory/'),
);

void main() {
  for (final company in clinicCompanies) {
    testWidgets('Productos e inventario ${company.slug} a320 texto2', (
      tester,
    ) async {
      await documentSize(tester, scale: 2);
      final vector = productVector(company.slug),
          transport = qa.ProductsCorpusTransport(company.slug, vector),
          session = await productSession(tester, transport, company.slug);
      await pumpWorkflowRoute(
        tester,
        ClinicalProductsScreen(
          session: session,
          onBack: () {},
          initialMode: 'catalog',
        ),
      );
      expect(find.textContaining('Existencia total:'), findsNothing);
      expect(
        productRequests(transport).last.uri.queryParameters['mode'],
        'catalog',
      );
      await revealForm(
        tester,
        find.byKey(const ValueKey('products-mode-stock')),
      );
      await tester.pumpAndSettle();
      await tester.tap(find.byKey(const ValueKey('products-mode-stock')));
      await tester.pumpAndSettle();
      await revealForm(
        tester,
        find.byKey(const ValueKey('native-stock-filter-expiring')),
      );
      await tester.tap(
        find.byKey(const ValueKey('native-stock-filter-expiring')),
      );
      await tester.pumpAndSettle();
      expect(
        productRequests(transport).last.uri.queryParameters['filter'],
        'expiring',
      );
      expect(
        productRequests(transport).where((r) => r.method == 'POST'),
        isEmpty,
      );
      expect(tester.takeException(), isNull);
    });
  }

  testWidgets(
    'Catálogo sólo no carga ni muestra existencias o acciones de stock',
    (tester) async {
      await documentSize(tester, width: 390);
      final vector = productVector('medical_spa');
      productOnlyCaps(vector, ['products_read']);
      final transport = qa.ProductsCorpusTransport('medical_spa', vector),
          session = await productSession(tester, transport, 'medical_spa');
      await pumpWorkflowRoute(
        tester,
        ClinicalProductsScreen(session: session, onBack: () {}),
      );
      await revealForm(tester, find.byKey(const Key('native-product-search')));
      expect(find.byKey(const ValueKey('products-mode-stock')), findsNothing);
      expect(find.byKey(const ValueKey('products-stock-lot')), findsNothing);
      expect(
        productRequests(transport)
            .every((r) => r.uri.queryParameters['mode'] == 'catalog'),
        true,
      );
      expect(find.textContaining('Existencia total:'), findsNothing);
      expect(tester.takeException(), isNull);
    },
  );

  testWidgets(
    'Sólo stock no consulta catálogo ni precio y filtra con datos del servidor',
    (tester) async {
      await documentSize(tester, width: 390);
      final vector = productVector('luque_aestetic');
      productOnlyCaps(vector, ['inventory_read']);
      final transport = qa.ProductsCorpusTransport('luque_aestetic', vector),
          session = await productSession(tester, transport, 'luque_aestetic');
      await pumpWorkflowRoute(
        tester,
        ClinicalProductsScreen(session: session, onBack: () {}),
      );
      await revealForm(
        tester,
        find.byKey(const ValueKey('native-stock-filter-low')),
      );
      await tester.tap(find.byKey(const ValueKey('native-stock-filter-low')));
      await tester.pumpAndSettle();
      expect(
        productRequests(transport)
            .every((r) => r.uri.queryParameters['mode'] == 'stock'),
        true,
      );
      expect(
        productRequests(transport).last.uri.queryParameters['filter'],
        'low',
      );
      expect(find.textContaining('Precio:'), findsNothing);
      expect(tester.takeException(), isNull);
    },
  );

  testWidgets(
    'Crear sin directorio muestra formulario sin consultar catálogo o stock',
    (tester) async {
      await documentSize(tester, width: 390);
      final vector = productVector('hospital_mia');
      productOnlyCaps(vector, ['product_create']);
      final transport = qa.ProductsCorpusTransport('hospital_mia', vector),
          session = await productSession(tester, transport, 'hospital_mia');
      await pumpWorkflowRoute(
        tester,
        ClinicalProductsScreen(session: session, onBack: () {}),
      );
      expect(productRequests(transport), isEmpty);
      expect(find.byKey(const Key('native-product-search')), findsNothing);
      await revealForm(tester, find.byKey(const Key('create-native-product')));
      await tester.tap(find.byKey(const Key('create-native-product')));
      await tester.pumpAndSettle();
      expect(
        productRequests(transport).single.uri.path,
        endsWith('/products/form/'),
      );
      expect(find.byKey(const ValueKey('native-field-nombre')), findsOneWidget);
      expect(find.byKey(const ValueKey('native-field-foto')), findsNothing);
      expect(tester.takeException(), isNull);
    },
  );

  testWidgets('Historial global independiente no solicita productos ni stock', (
    tester,
  ) async {
    await documentSize(tester, scale: 2);
    final vector = productVector('serviciosmedicos');
    productOnlyCaps(vector, ['inventory_history_read']);
    final transport = qa.ProductsCorpusTransport('serviciosmedicos', vector),
        session = await productSession(tester, transport, 'serviciosmedicos');
    await pumpWorkflowRoute(
      tester,
      ClinicalProductHistoryScreen(session: session),
    );
    await revealForm(tester, find.byKey(const Key('inventory-history-type')));
    expect(
      productRequests(transport).single.uri.path,
      endsWith('/inventory/history/'),
    );
    expect(
      find.textContaining('Los conteos representan movimientos'),
      findsOneWidget,
    );
    expect(tester.takeException(), isNull);
  });

  testWidgets(
    'Buscar descarta resultados previos y aplica debounce sin escribir',
    (tester) async {
      await documentSize(tester, width: 390);
      final vector = productVector('hospital_mia');
      productOnlyCaps(vector, ['products_read']);
      final transport = qa.ProductsCorpusTransport('hospital_mia', vector),
          session = await productSession(tester, transport, 'hospital_mia');
      await pumpWorkflowRoute(
        tester,
        ClinicalProductsScreen(session: session, onBack: () {}),
      );
      final search = find.byKey(const Key('native-product-search'));
      await revealForm(tester, search);
      final before = productRequests(transport).length;
      await tester.enterText(search, 'gas');
      await tester.pump(const Duration(milliseconds: 100));
      await tester.enterText(search, 'gasa');
      await tester.pump(const Duration(milliseconds: 200));
      expect(productRequests(transport).length, before);
      await tester.pump(const Duration(milliseconds: 150));
      await tester.pumpAndSettle();
      expect(productRequests(transport).length, before + 1);
      expect(productRequests(transport).last.uri.queryParameters['q'], 'gasa');
      session.suspend();
      await tester.pumpAndSettle();
      expect(find.byKey(const Key('native-product-search')), findsNothing);
      expect(tester.takeException(), isNull);
    },
  );

  testWidgets('Ajuste solicita confirmación y no publica al cancelarla', (
    tester,
  ) async {
    await documentSize(tester, width: 390);
    final vector = productVector('hospital_mia'),
        form = vector['stock_forms']['adjust']['data'] as Map;
    // Fill the original required defaults for UI-only confirmation; no POST is allowed.
    for (final section in form['sections'] as List) {
      for (final field in section['fields'] as List) {
        if (field['name'] == 'cantidad') field['value'] = '1.25';
        if (field['name'] == 'tipo_ajuste') {
          field['value'] = (field['choices'] as List).first['value'];
        }
        if (field['name'] == 'motivo') field['value'] = 'Revisión sintética';
        if (field['required'] == true &&
            field['type'] == 'relation' &&
            field['value'] == null) {
          final options =
              vector['stock_options']['adjust'][field['name']]['data']['items']
                  as List;
          field['value'] = options.first;
        }
      }
    }
    final transport = qa.ProductsCorpusTransport('hospital_mia', vector),
        session = await productSession(tester, transport, 'hospital_mia');
    final scope = ClinicalStockScope(
      operation: 'adjust',
      productId: '${form['scope']['product_id']}',
    );
    await pumpWorkflowRoute(
      tester,
      ClinicalFormScreen(
        session: session,
        resource: ClinicalFormResource.stockOperation,
        id: scope.productId,
        stockScope: scope,
      ),
    );
    final submit = find.byKey(const Key('native-form-submit'));
    await revealForm(tester, submit);
    await tester.tap(submit);
    await tester.pumpAndSettle();
    expect(
      find.text(form['submit_confirmation']['confirm_label']),
      findsOneWidget,
    );
    expect(find.textContaining('Cantidad: 1.25'), findsOneWidget);
    expect(
      productRequests(transport).where((r) => r.method == 'POST'),
      isEmpty,
    );
    await tester.tap(find.text('Seguir editando'));
    await tester.pumpAndSettle();
    expect(
      productRequests(transport).where((r) => r.method == 'POST'),
      isEmpty,
    );
    expect(tester.takeException(), isNull);
  });

  testWidgets(
    'Formulario enfocado elimina valores al suspender sin error de controlador',
    (tester) async {
      await documentSize(tester, width: 390);
      final vector = productVector('hospital_mia'),
          transport = qa.ProductsCorpusTransport('hospital_mia', vector),
          session = await productSession(tester, transport, 'hospital_mia');
      await pumpWorkflowRoute(
        tester,
        ClinicalFormScreen(
          session: session,
          resource: ClinicalFormResource.product,
        ),
      );
      final name = find.byKey(const ValueKey('native-field-nombre'));
      await revealForm(tester, name);
      await tester.enterText(name, 'Borrador privado sintético');
      session.suspend();
      await tester.pumpAndSettle();
      expect(find.text('Borrador privado sintético'), findsNothing);
      expect(tester.takeException(), isNull);
    },
  );
}
