// Actual sanitized Django wire. Renderer transports cannot write or open sockets.
import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:clinica_mobile/src/clinical_api.dart';
import 'package:clinica_mobile/src/clinical_form_models.dart';
import 'package:clinica_mobile/src/clinical_form_state.dart';
import 'package:clinica_mobile/src/clinical_state.dart';
import 'package:clinica_mobile/src/models.dart';
import 'package:flutter_test/flutter_test.dart';

import 'native_workflow_contract_test.dart' as workflows;

Map<String, dynamic> readProductsCorpus() => jsonDecode(
  utf8.decode(
    gzip.decode(
      base64Decode(
        File('test/fixtures/backend_synthetic_inventory_contract.json.gz.b64')
            .readAsStringSync()
            .trim(),
      ),
    ),
  ),
) as Map<String, dynamic>;

class ProductsCorpusTransport extends workflows.WorkflowCorpusTransport {
  ProductsCorpusTransport(
    super.company,
    super.vector, {
    super.allowWrites = false,
    super.responseOverride,
  });

  @override
  Future<ClinicalResponse> send(ClinicalRequest request) async {
    final path = request.uri.path;
    if (!path.contains('/products/') && !path.contains('/inventory/')) {
      return super.send(request);
    }
    requests.add(request);
    if (request.method == 'POST' && !allowWrites) {
      throw StateError('Products renderer never performs inventory writes');
    }
    final custom = await responseOverride?.call(request);
    if (custom != null) return custom;
    final operation = RegExp(r'/inventory/operations/([a-z]+)/')
        .firstMatch(path)
        ?.group(1);
    if (operation != null) {
      if (path.endsWith('/form/')) {
        return response(vector['stock_forms'][operation]);
      }
      if (path.endsWith('/options/')) {
        return response(
          vector['stock_options'][operation][request
              .uri
              .queryParameters['field']],
        );
      }
      if (request.method == 'POST') {
        return response(vector['stock_saved'][operation]);
      }
    }
    if (path.endsWith('/products/form/options/')) {
      return response(
        vector['product_options'][request.uri.queryParameters['field']],
      );
    }
    if (path.endsWith('/products/form/')) {
      return response(vector['product_create_form']);
    }
    if (RegExp(r'/products/[0-9]+/form/$').hasMatch(path)) {
      return response(vector['product_edit_form']);
    }
    if (path.endsWith('/stock/')) return response(vector['stock_rows']);
    if (path.endsWith('/warehouses/')) {
      return response(vector['warehouse_rows']);
    }
    if (path.endsWith('/history/')) {
      return response(
        vector[path.contains('/products/')
            ? 'history_product'
            : 'history_global'],
      );
    }
    if (request.method == 'POST') {
      return response(
        vector[path.endsWith('/products/')
            ? 'product_created'
            : 'product_edited'],
      );
    }
    final mode = request.uri.queryParameters['mode'] ?? 'catalog';
    if (path.endsWith('/products/')) return response(vector['products_$mode']);
    if (RegExp(r'/products/[0-9]+/$').hasMatch(path)) {
      return response(vector['product_${mode}_detail']);
    }
    throw StateError('Unexpected synthetic products route');
  }
}

Future<ClinicalSessionController> productsCorpusSession(
  String company,
  ProductsCorpusTransport transport,
) => workflows.workflowCorpusSession(company, transport);

Map<String, dynamic> _copy(dynamic value) =>
    jsonDecode(jsonEncode(value)) as Map<String, dynamic>;
ClinicalStockScope _scope(Map<String, dynamic> vector, String operation) {
  final raw = vector['stock_forms'][operation]['data']['scope'];
  return ClinicalStockScope(
    operation: raw['operation'],
    productId: raw['product_id'] == null ? null : '${raw['product_id']}',
  );
}

Iterable<ClinicalRequest> _writes(ProductsCorpusTransport transport) =>
    transport.requests.where(
      (request) =>
          request.method == 'POST' &&
          (request.uri.path.contains('/products/') ||
              request.uri.path.contains('/inventory/')),
    );

void _transferValues(
  ClinicalFormController controller,
  Map<String, dynamic> vector,
) {
  final rows = vector['stock_rows']['data']['items'] as List;
  final row = rows.firstWhere((item) => double.parse(item['quantity']) > 0);
  final destinations =
      vector['stock_options']['transfer']['bodega_destino']['data']['items']
          as List;
  final destination = destinations.firstWhere(
    (item) => item['id'] != row['warehouse_id'],
  );
  controller.change('bodega_origen', '${row['warehouse_id']}');
  controller.change('bodega_destino', '${destination['id']}');
  controller.change('existencia', '${row['id']}');
  controller.change('cantidad', '0.50');
}

void main() {
  final corpus = readProductsCorpus();
  for (final company in clinicCompanies) {
    test(
      'wire catálogo stock historial y formularios ${company.slug}',
      () async {
        final vector = corpus[company.slug] as Map<String, dynamic>;
        final transport = ProductsCorpusTransport(company.slug, vector);
        final session = await productsCorpusSession(company.slug, transport);
        addTearDown(session.dispose);
        for (final mode in ['catalog', 'stock']) {
          final page = await session.api.products(mode: mode);
          expect(page.items, isNotEmpty);
          expect(page.mode, mode);
          final detail = await session.api.product(
            page.items.first.id,
            mode: mode,
          );
          expect(detail.product.id, page.items.first.id);
          expect(detail.sections, isNotEmpty);
          if (mode == 'catalog') {
            expect(page.items.first.price, isNotNull);
            expect(page.items.first.total, isNull);
          } else {
            expect(page.items.first.price, isNull);
            expect(page.items.first.total, isNotNull);
          }
        }
        final id = '${vector['product_edit_form']['data']['resource_id']}';
        expect((await session.api.productStock(id)).items, isNotEmpty);
        final warehouses = await session.api.productWarehouses(id);
        expect(warehouses.product.id, id);
        expect(warehouses.items, isNotEmpty);
        final history = await session.api.productHistory(productId: id);
        expect(history.items, isNotEmpty);
        final originalStamp =
            vector['history_product']['data']['items'][0]['occurred_at']
                as String;
        final displayedStamp = DateTime.parse(history.items.first.occurredAt);
        expect(displayedStamp.hour, int.parse(originalStamp.substring(11, 13)));
        expect(
          displayedStamp.minute,
          int.parse(originalStamp.substring(14, 16)),
        );
        expect((await session.api.productHistory()).items, isNotEmpty);
        for (final selected in [null, id]) {
          final form = await session.api.formDefinition(
            ClinicalFormResource.product,
            id: selected,
          );
          expect(form.id, selected);
          expect(
            form.fields.firstWhere((field) => field.name == 'precio').type,
            'decimal',
          );
          expect(form.fields.any((field) => field.name == 'foto'), false);
        }
        for (final operation in ['lot', 'adjust', 'transfer']) {
          final scope = _scope(vector, operation);
          final form = await session.api.formDefinition(
            ClinicalFormResource.stockOperation,
            id: scope.productId,
            stockScope: scope,
          );
          expect(form.stockScope!.operation, operation);
          expect(form.submitConfirmation!.always, true);
          expect(
            form.fields.firstWhere((field) => field.name == 'cantidad').type,
            'decimal',
          );
        }
        expect(_writes(transport), isEmpty);
      },
    );
  }

  test(
    'ámbitos o identificadores manipulados no llegan al transporte',
    () async {
      final vector = corpus['hospital_mia'] as Map<String, dynamic>;
      final transport = ProductsCorpusTransport('hospital_mia', vector);
      final session = await productsCorpusSession('hospital_mia', transport);
      addTearDown(session.dispose);
      final before = transport.requests.length;
      for (final id in ['../1', '0', '01', '1?company=medical_spa']) {
        await expectLater(
          session.api.product(id, mode: 'catalog'),
          throwsA(isA<ClinicalFailure>()),
        );
        await expectLater(
          session.api.formDefinition(
            ClinicalFormResource.stockOperation,
            id: id,
            stockScope: ClinicalStockScope(
              operation: 'transfer',
              productId: id,
            ),
          ),
          throwsA(isA<ClinicalFailure>()),
        );
      }
      await expectLater(
        session.api.products(mode: 'accounting'),
        throwsA(isA<ClinicalFailure>()),
      );
      await expectLater(
        session.api.products(mode: 'catalog', filter: 'low'),
        throwsA(isA<ClinicalFailure>()),
      );
      await expectLater(
        session.api.formDefinition(
          ClinicalFormResource.stockOperation,
          stockScope: const ClinicalStockScope(operation: 'delete'),
        ),
        throwsA(isA<ClinicalFailure>()),
      );
      expect(transport.requests.length, before);
    },
  );

  test(
    'formulario de producto exige resource y scope de la misma entidad',
    () async {
      for (final key in ['resource', 'scope', 'extra', 'company']) {
        final vector = _copy(corpus['hospital_mia']);
        final id = '${vector['product_edit_form']['data']['resource_id']}';
        if (key == 'resource') {
          vector['product_edit_form']['data']['resource_id'] = 999999;
        }
        if (key == 'scope') {
          vector['product_edit_form']['data']['scope']['product_id'] = 999999;
        }
        if (key == 'extra') {
          vector['product_edit_form']['data']['scope']['empresa'] = 1;
        }
        if (key == 'company') {
          vector['product_edit_form']['company']['slug'] = 'medical_spa';
        }
        final transport = ProductsCorpusTransport('hospital_mia', vector);
        final session = await productsCorpusSession('hospital_mia', transport);
        addTearDown(session.dispose);
        await expectLater(
          session.api.formDefinition(ClinicalFormResource.product, id: id),
          throwsA(isA<ClinicalFailure>()),
          reason: key,
        );
      }
    },
  );

  test(
    'operación exige dos claves exactas y confirmación del servidor',
    () async {
      for (final key in ['operation', 'product', 'extra', 'confirmation']) {
        final vector = _copy(corpus['hospital_mia']),
            scope = _scope(vector, 'transfer');
        final form = vector['stock_forms']['transfer']['data'];
        if (key == 'operation') form['scope']['operation'] = 'adjust';
        if (key == 'product') form['scope']['product_id'] = 999999;
        if (key == 'extra') form['scope']['empresa'] = 1;
        if (key == 'confirmation') form.remove('submit_confirmation');
        final transport = ProductsCorpusTransport('hospital_mia', vector);
        final session = await productsCorpusSession('hospital_mia', transport);
        addTearDown(session.dispose);
        await expectLater(
          session.api.formDefinition(
            ClinicalFormResource.stockOperation,
            id: scope.productId,
            stockScope: scope,
          ),
          throwsA(isA<ClinicalFailure>()),
          reason: key,
        );
        expect(_writes(transport), isEmpty);
      }
    },
  );

  test(
    'catálogo no se interpreta como existencias ni recibe campos de coste',
    () async {
      for (final key in ['total', 'cost', 'costo']) {
        final vector = _copy(corpus['hospital_mia']);
        vector['products_catalog']['data']['items'][0][key] = '9.00';
        final transport = ProductsCorpusTransport('hospital_mia', vector);
        final session = await productsCorpusSession('hospital_mia', transport);
        addTearDown(session.dispose);
        await expectLater(
          session.api.products(mode: 'catalog'),
          throwsA(isA<ClinicalFailure>()),
        );
      }
      final vector = _copy(corpus['hospital_mia']);
      vector['products_stock']['data']['items'][0]['price'] = '9.00';
      final transport = ProductsCorpusTransport('hospital_mia', vector);
      final session = await productsCorpusSession('hospital_mia', transport);
      addTearDown(session.dispose);
      await expectLater(
        session.api.products(mode: 'stock'),
        throwsA(isA<ClinicalFailure>()),
      );
    },
  );

  test('crear o editar no necesita ni obtiene permiso de leer catálogo o inventario', () async {
    for (final edit in [false, true]) {
      final vector = _copy(corpus['hospital_mia']);
      vector['bootstrap']['capabilities'].addAll({
        'products_read': false,
        'inventory_read': false,
        'inventory_history_read': false,
        'product_create': !edit,
        'product_edit': edit,
      });
      final transport = ProductsCorpusTransport('hospital_mia', vector);
      final session = await productsCorpusSession('hospital_mia', transport);
      addTearDown(session.dispose);
      final controller = ClinicalFormController(
        session,
        ClinicalFormResource.product,
        id: edit
            ? '${vector['product_edit_form']['data']['resource_id']}'
            : null,
      );
      addTearDown(controller.dispose);
      await controller.load();
      expect(controller.definition, isNotNull);
      expect(controller.failure, isNull);
      expect(
        transport.requests.where(
          (request) =>
              request.uri.path.endsWith('/products/') &&
              request.method == 'GET',
        ),
        isEmpty,
      );
    }
  });

  test('cada operación usa su capacidad independiente y nunca hereda la de editar producto', () async {
    for (final operation in ['lot', 'adjust', 'transfer', 'entry']) {
      final vector = _copy(corpus['hospital_mia']);
      vector['bootstrap']['capabilities'].addAll({
        'product_edit': true,
        'stock_${operation == 'lot' ? 'lot_create' : operation}': false,
      });
      final transport = ProductsCorpusTransport('hospital_mia', vector);
      final session = await productsCorpusSession('hospital_mia', transport);
      addTearDown(session.dispose);
      final scope = operation == 'entry'
          ? const ClinicalStockScope(operation: 'entry')
          : _scope(vector, operation);
      final controller = ClinicalFormController(
        session,
        ClinicalFormResource.stockOperation,
        id: scope.productId,
        stockScope: scope,
      );
      addTearDown(controller.dispose);
      final before = transport.requests.length;
      await controller.load();
      expect(controller.failure?.code, 'writes_disabled');
      expect(transport.requests.length, before);
    }
  });

  test('edición manda sólo el cambio y omitir existencias no las convierte en cero', () async {
    final vector = corpus['hospital_mia'] as Map<String, dynamic>;
    final transport = ProductsCorpusTransport(
      'hospital_mia',
      vector,
      allowWrites: true,
    );
    final session = await productsCorpusSession('hospital_mia', transport);
    addTearDown(session.dispose);
    final id = '${vector['product_edit_form']['data']['resource_id']}';
    final controller = ClinicalFormController(
      session,
      ClinicalFormResource.product,
      id: id,
    );
    addTearDown(controller.dispose);
    await controller.load();
    controller.change('nombre', 'Cambio ficticio sólo de nombre');
    await controller.submit();
    expect(controller.savedId, id);
    final fields =
        (jsonDecode(_writes(transport).single.body!) as Map)['fields'] as Map;
    expect(fields.keys, ['nombre']);
    expect(fields.keys.any((key) => '$key'.startsWith('stock_bodega_')), false);
  });

  test('transferencia requiere confirmación y deduplica doble toque con ID de movimiento', () async {
    final vector = _copy(corpus['hospital_mia']);
    vector['stock_saved']['transfer']['data']['id'] = 999999;
    final gate = Completer<ClinicalResponse>();
    final transport = ProductsCorpusTransport(
      'hospital_mia',
      vector,
      allowWrites: true,
      responseOverride: (request) =>
          request.method == 'POST' &&
              request.uri.path.contains('/inventory/operations/')
          ? gate.future
          : null,
    );
    final session = await productsCorpusSession('hospital_mia', transport);
    addTearDown(session.dispose);
    final scope = _scope(vector, 'transfer');
    final controller = ClinicalFormController(
      session,
      ClinicalFormResource.stockOperation,
      id: scope.productId,
      stockScope: scope,
    );
    addTearDown(controller.dispose);
    await controller.load();
    _transferValues(controller, vector);
    expect(controller.requiresSubmitConfirmation, true);
    await controller.submit();
    expect(_writes(transport), isEmpty);
    final save = controller.submit(confirmationAccepted: true);
    await controller.submit(confirmationAccepted: true);
    expect(_writes(transport), hasLength(1));
    expect(
      _writes(transport).single.uri.queryParameters['product_id'],
      scope.productId,
    );
    gate.complete(transport.response(vector['stock_saved']['transfer']));
    await save;
    expect(controller.savedId, '999999');
    expect(controller.values, isEmpty);
  });

  test(
    'claves no ofrecidas no modifican impuestos globales, promedio ni fotos',
    () async {
      final vector = corpus['hospital_mia'] as Map<String, dynamic>;
      final transport = ProductsCorpusTransport(
        'hospital_mia',
        vector,
        allowWrites: true,
      );
      final session = await productsCorpusSession('hospital_mia', transport);
      addTearDown(session.dispose);
      final id = '${vector['product_edit_form']['data']['resource_id']}';
      final form = await session.api.formDefinition(
        ClinicalFormResource.product,
        id: id,
      );
      for (final key in [
        'empresa',
        'costo_promedio',
        'foto',
        'foto-clear',
        'eliminado',
      ]) {
        await expectLater(
          session.api.saveForm(form, {key: '1'}),
          throwsA(isA<ClinicalFailure>()),
        );
      }
      expect(_writes(transport), isEmpty);
    },
  );

  test(
    'historial usa espacio general/lote separado y rechaza identidad duplicada',
    () async {
      final vector = _copy(corpus['hospital_mia']);
      final items = vector['history_product']['data']['items'] as List;
      items.add(_copy(items.first));
      final transport = ProductsCorpusTransport('hospital_mia', vector);
      final session = await productsCorpusSession('hospital_mia', transport);
      addTearDown(session.dispose);
      final id = '${vector['product_edit_form']['data']['resource_id']}';
      await expectLater(
        session.api.productHistory(productId: id),
        throwsA(isA<ClinicalFailure>()),
      );
      final before = transport.requests.length;
      await expectLater(
        session.api.productHistory(
          productId: id,
          dateFrom: '2030-02-01',
          dateTo: '2030-01-01',
        ),
        throwsA(isA<ClinicalFailure>()),
      );
      expect(transport.requests.length, before);
    },
  );

  test('suspensión durante movimiento limpia datos y no aplica una respuesta tardía', () async {
    final vector = corpus['hospital_mia'] as Map<String, dynamic>;
    final gate = Completer<ClinicalResponse>();
    final transport = ProductsCorpusTransport(
      'hospital_mia',
      vector,
      allowWrites: true,
      responseOverride: (request) =>
          request.method == 'POST' &&
              request.uri.path.contains('/inventory/operations/')
          ? gate.future
          : null,
    );
    final session = await productsCorpusSession('hospital_mia', transport);
    addTearDown(session.dispose);
    final scope = _scope(vector, 'adjust');
    final controller = ClinicalFormController(
      session,
      ClinicalFormResource.stockOperation,
      id: scope.productId,
      stockScope: scope,
    );
    addTearDown(controller.dispose);
    await controller.load();
    controller.change(
      'producto',
      '${vector['stock_rows']['data']['product']['id']}',
    );
    controller.change('tipo_ajuste', 'ajuste_salida');
    controller.change('cantidad', '0.50');
    final save = controller.submit(confirmationAccepted: true);
    session.suspend();
    gate.complete(transport.response(vector['stock_saved']['adjust']));
    await save;
    expect(controller.values, isEmpty);
    expect(controller.definition, isNull);
    expect(controller.savedId, isNull);
    expect(session.saveWarning?.resource, ClinicalFormResource.stockOperation);
    expect(_writes(transport), hasLength(1));
  });
}
