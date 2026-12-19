// Sanitized real Django HTTP wire. No socket or clinical write in renderers.
import 'dart:convert';
import 'dart:io';

import 'package:clinica_mobile/src/clinical_api.dart';
import 'package:clinica_mobile/src/clinical_form_models.dart';
import 'package:clinica_mobile/src/clinical_form_state.dart';
import 'package:clinica_mobile/src/clinical_state.dart';
import 'package:clinica_mobile/src/clinical_workspace_models.dart';
import 'package:flutter_test/flutter_test.dart';

import 'native_workflow_contract_test.dart' as workflows;

Map<String, dynamic> readWorkspaceOperationsCorpus() => jsonDecode(
  utf8.decode(
    gzip.decode(
      base64Decode(
        File('test/fixtures/backend_synthetic_operations_contract.json.gz.b64')
            .readAsStringSync()
            .trim(),
      ),
    ),
  ),
) as Map<String, dynamic>;

class WorkspaceOperationsTransport extends workflows.WorkflowCorpusTransport {
  WorkspaceOperationsTransport(
    super.company,
    super.vector, {
    super.allowWrites = false,
    super.responseOverride,
  });
  int auxiliarySaves = 0;

  @override
  Future<ClinicalResponse> send(ClinicalRequest request) async {
    final path = request.uri.path;
    if (path.contains('/products/') &&
        vector.containsKey('product_create_form')) {
      requests.add(request);
      if (request.method == 'POST' && !allowWrites) {
        throw StateError('Workspace renderer never creates a product');
      }
      final custom = await responseOverride?.call(request);
      if (custom != null) return custom;
      if (path.endsWith('/form/')) {
        return response(vector['product_create_form']);
      }
      if (path.endsWith('/form/options/')) {
        return response(
          vector['product_options'][request.uri.queryParameters['field']],
        );
      }
      if (request.method == 'POST') {
        auxiliarySaves++;
        return response(vector['product_created']);
      }
      throw StateError('Unexpected synthetic auxiliary product route');
    }
    if (!path.contains('/workspace/')) return super.send(request);
    requests.add(request);
    if (request.method == 'POST' && !allowWrites) {
      throw StateError('Workspace renderer never writes documents');
    }
    final custom = await responseOverride?.call(request);
    if (custom != null) return custom;
    if (path.endsWith('/workspace/')) return response(vector['catalog']);
    if (path.contains('/workspace/clinical/expenses/')) {
      if (path.endsWith('/form/')) {
        return response(
          vector[request.uri.queryParameters['action'] == 'edit'
              ? 'expense_edit_form'
              : 'expense_form'],
        );
      }
      if (path.endsWith('/options/')) {
        return response(
          vector['expense_options'][request.uri.queryParameters['field']],
        );
      }
      if (request.method == 'POST') {
        return response(
          vector[request.uri.queryParameters['action'] == 'edit'
              ? 'expense_edited'
              : 'expense_created'],
        );
      }
      if (RegExp(r'/[0-9]+/$').hasMatch(path)) {
        return response(vector['expense_detail']);
      }
      return response(vector['expenses']);
    }
    final match = RegExp(
      r'/workspace/operations/(suppliers|purchases|receipts)/',
    ).firstMatch(path);
    if (match == null) throw StateError('Unexpected synthetic workspace route');
    final feature = match.group(1)!;
    if (path.endsWith('/form/')) {
      if (feature == 'purchases') {
        final key = auxiliarySaves >= 2
            ? 'purchase_form_after_product'
            : auxiliarySaves == 1
            ? 'purchase_form_after_supplier'
            : 'purchase_form';
        return response(vector[key] ?? vector['purchase_form']);
      }
      return response(
        vector[request.uri.queryParameters['action'] == 'edit'
            ? 'supplier_edit_form'
            : 'supplier_create_form'],
      );
    }
    if (path.endsWith('/options/')) {
      return response(
        vector['purchase_options'][request.uri.queryParameters['field']],
      );
    }
    if (request.method == 'POST') {
      if (feature == 'suppliers' &&
          request.uri.queryParameters['action'] == 'create') {
        auxiliarySaves++;
      }
      return response(
        vector[feature == 'purchases'
            ? 'purchase_created'
            : request.uri.queryParameters['action'] == 'edit'
            ? 'supplier_edited'
            : 'supplier_created'],
      );
    }
    if (RegExp(r'/[0-9]+/$').hasMatch(path)) {
      return response(
        vector[feature == 'suppliers'
            ? 'supplier_detail'
            : feature == 'purchases'
            ? 'purchase_detail'
            : 'receipt_detail'],
      );
    }
    if (path.endsWith('/$feature/')) return response(vector[feature]);
    throw StateError('Unexpected synthetic workspace route');
  }
}

Future<ClinicalSessionController> workspaceOperationsSession(
  String company,
  WorkspaceOperationsTransport transport,
) => workflows.workflowCorpusSession(company, transport);

ClinicalWorkspaceModule operationModule(
  String feature, {
  bool canCreate = true,
  bool canRead = true,
}) => ClinicalWorkspaceModule(
  family: 'operations',
  feature: feature,
  title: feature,
  kind: 'collection',
  canRead: canRead,
  canCreate: canCreate,
  canConfigure: false,
);

void main() {
  final corpus = readWorkspaceOperationsCorpus();
  for (final company in corpus.keys) {
    test('real HTTP operational lists forms and receipts $company', () async {
      final vector = corpus[company] as Map<String, dynamic>;
      final transport = WorkspaceOperationsTransport(company, vector);
      final session = await workspaceOperationsSession(company, transport);
      addTearDown(session.dispose);
      final modules = await session.api.workspaceCatalog();
      for (final feature in ['suppliers', 'purchases', 'receipts']) {
        final module = modules.singleWhere(
          (item) => item.key == 'operations/$feature',
        );
        final page = await session.api.workspaceList(module);
        expect(page.items, isNotEmpty);
        final detail = await session.api.workspaceDetail(
          module,
          page.items.first.id,
        );
        expect(detail.sections, isNotEmpty);
        expect(detail.canDocument, feature != 'suppliers');
        expect(detail.canShare, feature != 'suppliers');
        expect(detail.actions.isNotEmpty, feature == 'suppliers');
      }
      final module = operationModule('purchases');
      final form = await session.api.formDefinition(
        ClinicalFormResource.workspace,
        workspaceScope: module.scope(),
      );
      expect(form.purchase!.maxLines, 100);
      expect(form.purchase!.lines, isEmpty);
      expect(
        form.purchase!.lineFields.map((field) => field.name),
        containsAll([
          'producto',
          'cantidad',
          'costo_unitario',
          'descuento_porcentaje',
          'comentario',
          'impuesto',
        ]),
      );
      expect(
        form.purchase!.lineFields
            .singleWhere((field) => field.name == 'cantidad')
            .type,
        'decimal',
      );
      final options = await session.api.formOptions(
        ClinicalFormResource.workspace,
        workspaceScope: module.scope(),
        field: 'producto',
      );
      expect(options.items, isNotEmpty);
      final expenses = modules.singleWhere(
        (item) => item.key == 'clinical/expenses',
      );
      final expensePage = await session.api.workspaceList(expenses);
      final expenseId = expensePage.items.single.id;
      final expense = await session.api.workspaceDetail(expenses, expenseId);
      expect(expense.canDocument, isTrue);
      final edit = await session.api.formDefinition(
        ClinicalFormResource.workspace,
        id: expenseId,
        workspaceScope: expenses.scope(action: 'edit', recordId: expenseId),
      );
      expect(edit.purchase!.lines.length, 1);
      expect(
        edit.purchase!.lines.single.values['producto_id'],
        isA<ClinicalRelationOption>(),
      );
      expect(edit.fields.any((field) => field.name == 'profesional'), isFalse);
      expect(_writes(transport), isEmpty);
    });
  }

  test(
    'supplier creation returns its own selection without directory read',
    () async {
      const company = 'hospital_mia';
      final vector = _copy(corpus[company]);
      final transport = WorkspaceOperationsTransport(
        company,
        vector,
        allowWrites: true,
      );
      final session = await workspaceOperationsSession(company, transport);
      addTearDown(session.dispose);
      final controller = ClinicalFormController(
        session,
        ClinicalFormResource.workspace,
        workspaceScope: operationModule('suppliers', canRead: false).scope(),
      );
      addTearDown(controller.dispose);
      await controller.load();
      controller.change('nombre', 'Proveedor ficticio');
      await controller.submit();
      expect(controller.savedId, '${vector['supplier_created']['data']['id']}');
      expect(controller.savedSelection!.id, controller.savedId);
      expect(
        transport.requests
            .where((request) => request.uri.path.endsWith('/suppliers/'))
            .single
            .method,
        'POST',
      );
    },
  );

  test(
    'purchase lines have stable ids exact payload and one POST on double tap',
    () async {
      const company = 'hospital_mia';
      final vector = _copy(corpus[company]);
      final transport = WorkspaceOperationsTransport(
        company,
        vector,
        allowWrites: true,
      );
      final session = await workspaceOperationsSession(company, transport);
      addTearDown(session.dispose);
      final controller = ClinicalFormController(
        session,
        ClinicalFormResource.workspace,
        workspaceScope: operationModule('purchases').scope(),
      );
      addTearDown(controller.dispose);
      await controller.load();
      final supplier =
          vector['purchase_options']['proveedor']['data']['items'].first;
      final product =
          vector['purchase_options']['producto']['data']['items'].first;
      controller.change(
        'proveedor',
        ClinicalRelationOption('${supplier['id']}', supplier['label']),
      );
      controller.change('condicion_pago', 'credito');
      controller.change('lines', [
        ClinicalPurchaseLine(7, {
          'producto': ClinicalRelationOption(
            '${product['id']}',
            product['label'],
          ),
          'cantidad': '2.50',
          'costo_unitario': '10.1234',
          'descuento_porcentaje': '5',
          'comentario': 'Línea ficticia',
          'impuesto': '',
        }),
      ]);
      await Future.wait([controller.submit(), controller.submit()]);
      expect(_writes(transport).length, 1);
      final body =
          jsonDecode(_writes(transport).single.body!) as Map<String, dynamic>;
      expect(body['fields']['lines'].single['producto'], '${product['id']}');
      expect(body['fields']['lines'].single['costo_unitario'], '10.1234');
      expect(body['fields']['lines'].single.containsKey('localId'), isFalse);
      expect(controller.savedId, '${vector['purchase_created']['data']['id']}');
    },
  );

  test(
    'workspace schema rejects forged family feature action ids and company',
    () async {
      for (final key in [
        'family',
        'feature',
        'action',
        'record_id',
        'patient_id',
        'company',
      ]) {
        const company = 'hospital_mia';
        final vector = _copy(corpus[company]);
        if (key == 'company') {
          vector['supplier_create_form']['company']['slug'] = 'medical_spa';
        } else {
          vector['supplier_create_form']['data']['scope'][key] = switch (key) {
            'family' => 'administration',
            'feature' => 'receipts',
            'action' => 'edit',
            _ => 3,
          };
        }
        final transport = WorkspaceOperationsTransport(company, vector);
        final session = await workspaceOperationsSession(company, transport);
        await expectLater(
          session.api.formDefinition(
            ClinicalFormResource.workspace,
            workspaceScope: operationModule('suppliers').scope(),
          ),
          throwsA(isA<ClinicalFailure>()),
        );
        expect(_writes(transport), isEmpty);
        session.dispose();
      }
    },
  );

  test('unoffered control fields cannot enter supplier payload', () async {
    const company = 'hospital_mia';
    final vector = _copy(corpus[company]);
    final transport = WorkspaceOperationsTransport(
      company,
      vector,
      allowWrites: true,
    );
    final session = await workspaceOperationsSession(company, transport);
    addTearDown(session.dispose);
    final controller = ClinicalFormController(
      session,
      ClinicalFormResource.workspace,
      workspaceScope: operationModule('suppliers').scope(),
    );
    addTearDown(controller.dispose);
    await controller.load();
    for (final key in [
      'empresa',
      'cuenta_contable',
      'deleted',
      'cliente_contable',
    ]) {
      controller.change(key, '999');
    }
    controller.change('nombre', 'Proveedor ficticio');
    await controller.submit();
    final body = jsonDecode(_writes(transport).single.body!);
    expect((body['fields'] as Map).keys, isNot(contains('empresa')));
    expect((body['fields'] as Map).keys, isNot(contains('cuenta_contable')));
  });

  test('missing workspace capability does not fetch a form', () async {
    const company = 'hospital_mia';
    final vector = _copy(corpus[company]);
    vector['bootstrap']['capabilities']['workspace_operations_suppliers'] =
        false;
    final transport = WorkspaceOperationsTransport(company, vector);
    final session = await workspaceOperationsSession(company, transport);
    addTearDown(session.dispose);
    final controller = ClinicalFormController(
      session,
      ClinicalFormResource.workspace,
      workspaceScope: operationModule('suppliers').scope(),
    );
    addTearDown(controller.dispose);
    await controller.load();
    expect(controller.failure?.code, 'writes_disabled');
    expect(
      transport.requests.where(
        (request) => request.uri.path.contains('/workspace/'),
      ),
      isEmpty,
    );
  });

  test('unknown workspace family does not become an arbitrary route', () async {
    const company = 'hospital_mia';
    final transport = WorkspaceOperationsTransport(
      company,
      _copy(corpus[company]),
    );
    final session = await workspaceOperationsSession(company, transport);
    addTearDown(session.dispose);
    const module = ClinicalWorkspaceModule(
      family: 'unreviewed',
      feature: 'suppliers',
      title: 'No',
      kind: 'collection',
      canRead: true,
      canCreate: true,
      canConfigure: false,
    );
    await expectLater(
      session.api.workspaceList(module),
      throwsA(isA<ClinicalFailure>()),
    );
    expect(
      transport.requests.where(
        (request) => request.uri.path.contains('/workspace/'),
      ),
      isEmpty,
    );
  });

  test('applied purchase requires explicit confirmation before POST', () async {
    const company = 'hospital_mia';
    final vector = _copy(corpus[company]);
    final transport = WorkspaceOperationsTransport(
      company,
      vector,
      allowWrites: true,
    );
    final session = await workspaceOperationsSession(company, transport);
    addTearDown(session.dispose);
    final controller = ClinicalFormController(
      session,
      ClinicalFormResource.workspace,
      workspaceScope: operationModule('purchases').scope(),
    );
    addTearDown(controller.dispose);
    await controller.load();
    controller.change('estado', 'aplicada');
    expect(controller.requiresSubmitConfirmation, isTrue);
    await controller.submit();
    expect(_writes(transport), isEmpty);
    await controller.submit(confirmationAccepted: true);
    expect(_writes(transport).length, 1);
  });

  test(
    'editing clinical expense preserves untouched initial line rows',
    () async {
      const company = 'hospital_mia';
      final vector = _copy(corpus[company]);
      final id = '${vector['expense_detail']['data']['id']}';
      final transport = WorkspaceOperationsTransport(
        company,
        vector,
        allowWrites: true,
      );
      final session = await workspaceOperationsSession(company, transport);
      addTearDown(session.dispose);
      final controller = ClinicalFormController(
        session,
        ClinicalFormResource.workspace,
        id: id,
        workspaceScope: ClinicalWorkspaceScope(
          family: 'clinical',
          feature: 'expenses',
          action: 'edit',
          recordId: id,
        ),
      );
      addTearDown(controller.dispose);
      await controller.load();
      expect((controller.values['lines'] as List).length, 1);
      controller.change('observacion', 'Sólo observación ficticia');
      await controller.submit();
      final body = jsonDecode(_writes(transport).single.body!);
      expect(body['fields'], {'observacion': 'Sólo observación ficticia'});
      expect(controller.savedId, id);
    },
  );

  test('selected auxiliary id must equal the saved id', () async {
    const company = 'hospital_mia';
    final vector = _copy(corpus[company]);
    vector['supplier_created']['data']['selected']['id'] = 99999;
    final transport = WorkspaceOperationsTransport(
      company,
      vector,
      allowWrites: true,
    );
    final session = await workspaceOperationsSession(company, transport);
    addTearDown(session.dispose);
    final form = await session.api.formDefinition(
      ClinicalFormResource.workspace,
      workspaceScope: operationModule('suppliers').scope(),
    );
    await expectLater(
      session.api.saveFormResult(form, {'nombre': 'Proveedor sintético'}),
      throwsA(isA<ClinicalFailure>()),
    );
  });

  test(
    'auxiliary rebase renews both intents while preserving every draft row',
    () async {
      const company = 'hospital_mia';
      final vector = _copy(corpus[company]);
      final transport = WorkspaceOperationsTransport(company, vector);
      final session = await workspaceOperationsSession(company, transport);
      addTearDown(session.dispose);
      final controller = ClinicalFormController(
        session,
        ClinicalFormResource.workspace,
        workspaceScope: operationModule('purchases').scope(),
      );
      addTearDown(controller.dispose);
      await controller.load();
      controller.change('observacion', 'Borrador RAM que permanece');
      final lines = [
        ClinicalPurchaseLine(91, {
          'producto': '1',
          'cantidad': '2.00',
          'costo_unitario': '5.00',
          'descuento_porcentaje': '0',
          'comentario': 'Fila RAM',
          'impuesto': '',
        }),
      ];
      controller.change('lines', lines);
      for (final marker in ['c', 'd']) {
        vector['purchase_form']['data']['submission_key'] = List.filled(
          32,
          marker,
        ).join();
        vector['purchase_form']['data']['revision'] = List.filled(
          64,
          marker,
        ).join();
        expect(await controller.rebaseNewPurchaseAfterAuxiliary(), isTrue);
        expect(
          controller.definition!.submissionKey,
          List.filled(32, marker).join(),
        );
        expect(controller.values['observacion'], 'Borrador RAM que permanece');
        expect(controller.values['lines'], same(lines));
        expect(lines.single.localId, 91);
        expect(controller.dirty, isTrue);
      }
      expect(_writes(transport), isEmpty);
    },
  );

  test(
    'auxiliary incompatible schema preserves draft readonly without a POST',
    () async {
      const company = 'hospital_mia';
      final vector = _copy(corpus[company]);
      final transport = WorkspaceOperationsTransport(company, vector);
      final session = await workspaceOperationsSession(company, transport);
      addTearDown(session.dispose);
      final controller = ClinicalFormController(
        session,
        ClinicalFormResource.workspace,
        workspaceScope: operationModule('purchases').scope(),
      );
      addTearDown(controller.dispose);
      await controller.load();
      controller.change('observacion', 'No perder este texto');
      final field =
          vector['purchase_form']['data']['sections'].first['fields'].first;
      field['required'] = !(field['required'] as bool);
      expect(await controller.rebaseNewPurchaseAfterAuxiliary(), isFalse);
      expect(controller.values['observacion'], 'No perder este texto');
      expect(controller.needsReload, isTrue);
      expect(controller.editable, isFalse);
      await controller.submit();
      expect(_writes(transport), isEmpty);
    },
  );
}

Map<String, dynamic> _copy(dynamic value) =>
    jsonDecode(jsonEncode(value)) as Map<String, dynamic>;
Iterable<ClinicalRequest> _writes(WorkspaceOperationsTransport transport) =>
    transport.requests.where(
      (request) =>
          request.method == 'POST' && request.uri.path.contains('/workspace/'),
    );
