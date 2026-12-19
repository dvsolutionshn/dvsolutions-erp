// Native dialogs and lifecycle with sanitized Django wire; no real transport.
import 'dart:convert';

import 'package:clinica_mobile/src/clinical_api.dart';
import 'package:clinica_mobile/src/clinical_administrative_review.dart';
import 'package:clinica_mobile/src/clinical_form_models.dart';
import 'package:clinica_mobile/src/clinical_state.dart';
import 'package:clinica_mobile/src/models.dart';
import 'package:clinica_mobile/src/screens/clinical_form_screen.dart';
import 'package:clinica_mobile/src/screens/clinical_workspace_screen.dart';
import 'package:clinica_mobile/src/screens/agenda_screen.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'native_workspace_operations_contract_test.dart' as ops;
import 'native_workspace_admin_contract_test.dart' as admin;
import 'native_workspace_clinical_contract_test.dart' as clinical;
import 'native_document_widgets_test.dart' show documentSize, documentTestApp;
import 'native_workflow_widgets_test.dart' show pumpWorkflowRoute;

Map<String, dynamic> copyWorkspace(dynamic value) =>
    jsonDecode(jsonEncode(value)) as Map<String, dynamic>;
Future<void> revealWorkspace(
  WidgetTester tester,
  Finder target, {
  bool up = false,
}) async {
  FocusManager.instance.primaryFocus?.unfocus();
  await tester.pumpAndSettle();
  for (var attempt = 0; attempt < 80; attempt++) {
    var present = false;
    try {
      present = target.evaluate().isNotEmpty;
    } on StateError {
      present = false;
    }
    if (present && target.hitTestable().evaluate().isNotEmpty) return;
    var backwards = up;
    if (present) {
      final rect = tester.getRect(target.last);
      backwards = rect.center.dy < 0;
    }
    final scroll = find
        .byWidgetPredicate(
          (widget) =>
              widget is Scrollable &&
              widget.axisDirection == AxisDirection.down &&
              widget.restorationId != 'editable',
        )
        .last;
    await tester.drag(scroll, Offset(0, backwards ? 260 : -260));
    await tester.pumpAndSettle();
  }
  expect(
    target.hitTestable(),
    findsWidgets,
    reason: 'The action must be visibly tappable, not merely built.',
  );
}

Future<ClinicalSessionController> opsSession(
  WidgetTester tester,
  ops.WorkspaceOperationsTransport transport,
  String slug,
) async {
  final session = (await tester.runAsync(
    () => ops.workspaceOperationsSession(slug, transport),
  ))!;
  addTearDown(session.dispose);
  return session;
}

void main() {
  test('Las etiquetas de usuario y paciente deben corresponder al destino inmutable', () async {
    const slug = 'hospital_mia';
    final adminVector = copyWorkspace(admin.readWorkspaceAdminCorpus()[slug]),
        userForm = adminVector['forms']['users_edit']['data'],
        userId = '${userForm['resource_id']}';
    late final admin.WorkspaceAdminTransport adminTransport;
    adminTransport = admin.WorkspaceAdminTransport(
      slug,
      adminVector,
      responseOverride: (request) async {
        if (request.uri.path.endsWith('/administration/users/form/')) {
          final forged = copyWorkspace(adminVector['forms']['users_edit']);
          forged['data']['subject'] = {
            'id': 999999,
            'title': 'Otro usuario sintético',
          };
          return adminTransport.response(forged);
        }
        return null;
      },
    );
    final adminSession = await admin.workspaceAdminSession(
      slug,
      adminTransport,
    );
    addTearDown(adminSession.dispose);
    await expectLater(
      adminSession.api.formDefinition(
        ClinicalFormResource.workspace,
        id: userId,
        workspaceScope: ClinicalWorkspaceScope(
          family: 'administration',
          feature: 'users',
          action: 'edit',
          recordId: userId,
        ),
      ),
      throwsA(
        isA<ClinicalFailure>().having(
          (value) => value.code,
          'code',
          'invalid_response',
        ),
      ),
    );
    final clinicalVector = copyWorkspace(
      clinical.readWorkspaceClinicalCorpus()[slug],
    );
    late final clinical.WorkspaceClinicalTransport clinicalTransport;
    clinicalTransport = clinical.WorkspaceClinicalTransport(
      slug,
      clinicalVector,
      responseOverride: (request) async {
        if (request.uri.path.endsWith('/clinical/restrictions/form/')) {
          final forged = copyWorkspace(
            clinicalVector['forms']['restrictions_create'],
          );
          forged['data']['patient'] = {
            'id': 999999,
            'name': 'Otro paciente sintético',
          };
          return clinicalTransport.response(forged);
        }
        return null;
      },
    );
    final clinicalSession = await clinical.workspaceClinicalSession(
      slug,
      clinicalTransport,
    );
    addTearDown(clinicalSession.dispose);
    final scope = clinical.clinicalCorpusScope(
      clinicalVector,
      'restrictions_create',
    );
    await expectLater(
      clinicalSession.api.formDefinition(
        ClinicalFormResource.workspace,
        id: scope.recordId,
        workspaceScope: scope,
      ),
      throwsA(
        isA<ClinicalFailure>().having(
          (value) => value.code,
          'code',
          'invalid_response',
        ),
      ),
    );
  });
  for (final company in clinicCompanies) {
    testWidgets(
      'Administración ${company.slug} a320 texto2 muestra acciones locales sin crear cuentas',
      (tester) async {
        await documentSize(tester, scale: 2);
        final vector = copyWorkspace(
              admin.readWorkspaceAdminCorpus()[company.slug],
            ),
            transport = admin.WorkspaceAdminTransport(company.slug, vector),
            session = (await tester.runAsync(
              () => admin.workspaceAdminSession(company.slug, transport),
            ))!;
        addTearDown(session.dispose);
        final modules = await session.api.workspaceCatalog();
        await pumpWorkflowRoute(
          tester,
          ClinicalWorkspaceScreen(
            session: session,
            module: modules.singleWhere(
              (item) =>
                  item.family == 'administration' && item.feature == 'users',
            ),
          ),
        );
        await revealWorkspace(tester, find.text('Ver detalle').first);
        await tester.tap(find.text('Ver detalle').first);
        await tester.pumpAndSettle();
        await revealWorkspace(
          tester,
          find.byKey(const ValueKey('workspace-action-configure')),
        );
        expect(
          find.byKey(const ValueKey('workspace-action-edit')),
          findsOneWidget,
        );
        await tester.tap(
          find.byKey(const ValueKey('workspace-action-configure')),
        );
        await tester.pumpAndSettle();
        expect(find.textContaining('Crear usuario'), findsNothing);
        await revealWorkspace(tester, find.byType(CheckboxListTile).first);
        expect(find.byType(CheckboxListTile), findsWidgets);
        expect(
          transport.requests.where(
            (r) => r.method == 'POST' && r.uri.path.contains('/workspace/'),
          ),
          isEmpty,
        );
        session.suspend();
        await tester.pumpAndSettle();
        expect(find.byType(CheckboxListTile), findsNothing);
        expect(tester.takeException(), isNull);
      },
    );
    testWidgets(
      'Gastos ${company.slug} a320 texto2 conserva líneas originales de edición',
      (tester) async {
        await documentSize(tester, scale: 2);
        final vector = copyWorkspace(
              ops.readWorkspaceOperationsCorpus()[company.slug],
            ),
            transport = ops.WorkspaceOperationsTransport(company.slug, vector),
            session = await opsSession(tester, transport, company.slug);
        final form = vector['expense_edit_form']['data'] as Map,
            raw = form['scope'] as Map;
        await pumpWorkflowRoute(
          tester,
          ClinicalFormScreen(
            session: session,
            resource: ClinicalFormResource.workspace,
            id: '${form['resource_id']}',
            workspaceScope: ClinicalWorkspaceScope(
              family: 'clinical',
              feature: 'expenses',
              action: 'edit',
              recordId: '${raw['record_id']}',
              patientId: raw['patient_id'] == null
                  ? null
                  : '${raw['patient_id']}',
            ),
          ),
        );
        await revealWorkspace(
          tester,
          find.byKey(const Key('purchase-add-line')),
        );
        final lineCount = (form['line_form']['lines'] as List).length;
        expect(find.text('$lineCount de 100 líneas'), findsOneWidget);
        expect(find.byKey(const Key('purchase-create-supplier')), findsNothing);
        expect(
          transport.requests.where(
            (r) => r.method == 'POST' && r.uri.path.contains('/workspace/'),
          ),
          isEmpty,
        );
        expect(tester.takeException(), isNull);
      },
    );
  }

  for (final review in [false, true]) {
    testWidgets(
      'Compra con 2 altas auxiliares preserva líneas y renueva grant${review ? ' con aviso administrativo' : ''}',
      (tester) async {
        await documentSize(tester, width: 390);
        const slug = 'hospital_mia';
        final vector = copyWorkspace(ops.readWorkspaceOperationsCorpus()[slug]);
        late final ops.WorkspaceOperationsTransport transport;
        transport = ops.WorkspaceOperationsTransport(
          slug,
          vector,
          allowWrites: true,
          responseOverride: (request) async {
            if (review &&
                request.method == 'POST' &&
                request.uri.path.endsWith('/operations/purchases/')) {
              final response = copyWorkspace(vector['purchase_created']);
              response['data']['outcome'] = 'saved_requires_review';
              response['data']['warnings'] = [
                'La compra quedó registrada. Se requiere revisión administrativa del trámite original.',
              ];
              return transport.response(response);
            }
            return null;
          },
        );
        final session = await opsSession(tester, transport, slug);
        String? closed;
        await tester.pumpWidget(
          documentTestApp(
            Builder(
              builder: (context) => Scaffold(
                body: FilledButton(
                  onPressed: () async {
                    closed = await showClinicalForm(
                      context,
                      session: session,
                      resource: ClinicalFormResource.workspace,
                      workspaceScope: const ClinicalWorkspaceScope(
                        family: 'operations',
                        feature: 'purchases',
                        action: 'create',
                      ),
                    );
                  },
                  child: const Text('Abrir compra'),
                ),
              ),
            ),
          ),
        );
        await tester.tap(find.text('Abrir compra'));
        await tester.pumpAndSettle();
        final reference = find
            .byKey(const ValueKey('native-field-referencia_documento'))
            .last;
        await revealWorkspace(tester, reference);
        await tester.enterText(reference, 'REF-UI-SINTÉTICA');
        Future<void> addLine({required bool createProduct}) async {
          await revealWorkspace(
            tester,
            find.byKey(const Key('purchase-add-line')),
          );
          await tester.tap(find.byKey(const Key('purchase-add-line')));
          await tester.pumpAndSettle();
          if (createProduct) {
            final create = find.byKey(
              const Key('purchase-line-create-product'),
            );
            await revealWorkspace(tester, create);
            await tester.tap(create);
            await tester.pumpAndSettle();
            final name = find.byKey(const ValueKey('native-field-nombre')).last;
            await revealWorkspace(tester, name);
            await tester.enterText(name, 'Producto auxiliar sintético');
            final price = find
                .byKey(const ValueKey('native-field-precio'))
                .last;
            await revealWorkspace(tester, price);
            await tester.enterText(price, '12.50');
            final submit = find.byKey(const Key('native-form-submit')).last;
            await revealWorkspace(tester, submit);
            await tester.tap(submit);
            await tester.pumpAndSettle();
          } else {
            await revealWorkspace(tester, find.text('Buscar producto').last);
            await tester.tap(find.text('Buscar producto').last);
            await tester.pumpAndSettle();
            final first =
                vector['purchase_options']['producto']['data']['items'].first;
            await tester.tap(find.text(first['label']).last);
            await tester.pumpAndSettle();
          }
          final quantity = find.byKey(const ValueKey('purchase-line-cantidad'));
          await revealWorkspace(tester, quantity, up: true);
          await tester.enterText(quantity, createProduct ? '2.50' : '1.25');
          final cost = find.byKey(
            const ValueKey('purchase-line-costo_unitario'),
          );
          await revealWorkspace(tester, cost);
          await tester.enterText(cost, createProduct ? '9.75' : '7.50');
          final accept = find.byKey(const Key('purchase-line-accept'));
          await revealWorkspace(tester, accept);
          await tester.tap(accept);
          await tester.pumpAndSettle();
        }

        await addLine(createProduct: false);
        final supplier = find.byKey(const Key('purchase-create-supplier'));
        await revealWorkspace(tester, supplier, up: true);
        await tester.tap(supplier);
        await tester.pumpAndSettle();
        final supplierName = find
            .byKey(const ValueKey('native-field-nombre'))
            .last;
        await revealWorkspace(tester, supplierName);
        await tester.enterText(supplierName, 'Proveedor auxiliar sintético');
        final supplierSubmit = find.byKey(const Key('native-form-submit')).last;
        await revealWorkspace(tester, supplierSubmit);
        await tester.tap(supplierSubmit);
        await tester.pumpAndSettle();
        await addLine(createProduct: true);
        final submit = find.byKey(const Key('native-form-submit')).last;
        await revealWorkspace(tester, submit);
        final button = tester.widget<FilledButton>(submit);
        button.onPressed!();
        button.onPressed!();
        await tester.pumpAndSettle();
        final writes = transport.requests
            .where(
              (r) =>
                  r.method == 'POST' &&
                  (r.uri.path.contains('/workspace/') ||
                      r.uri.path.endsWith('/products/')),
            )
            .toList();
        expect(writes.length, 3);
        final purchase = writes.singleWhere(
              (r) => r.uri.path.endsWith('/operations/purchases/'),
            ),
            body = jsonDecode(purchase.body!) as Map,
            fields = body['fields'] as Map,
            lines = fields['lines'] as List;
        expect(
          body['submission_key'],
          vector['purchase_form_after_product']['data']['submission_key'],
        );
        expect(
          body['submission_key'],
          isNot(vector['purchase_form']['data']['submission_key']),
        );
        expect(fields['referencia_documento'], 'REF-UI-SINTÉTICA');
        expect(
          fields['proveedor'],
          '${vector['supplier_created']['data']['id']}',
        );
        expect(lines.length, 2);
        expect(lines[0]['cantidad'], '1.25');
        expect(lines[0]['costo_unitario'], '7.50');
        expect(
          lines[1]['producto'],
          '${vector['product_created']['data']['id']}',
        );
        expect(lines[1]['cantidad'], '2.50');
        expect(lines[1]['costo_unitario'], '9.75');
        if (review) {
          expect(closed, isNull);
          expect(
            find.byKey(const Key('workspace-review-result')),
            findsOneWidget,
          );
          expect(session.administrativeReviewNotice, isNotNull);
          await revealWorkspace(
            tester,
            find.byKey(const Key('workspace-review-ack')),
          );
          await tester.tap(find.byKey(const Key('workspace-review-ack')));
          await tester.pumpAndSettle();
          expect(session.administrativeReviewNotice, isNull);
        }
        expect(closed, '${vector['purchase_created']['data']['id']}');
        expect(writes.length, 3);
        expect(tester.takeException(), isNull);
      },
    );
  }

  testWidgets(
    'Guardar usuario confirmado vuelve a autorizar y descarta vistas anteriores',
    (tester) async {
      await documentSize(tester, width: 390);
      const slug = 'hospital_mia';
      final vector = copyWorkspace(admin.readWorkspaceAdminCorpus()[slug]),
          transport = admin.WorkspaceAdminTransport(
            slug,
            vector,
            allowWrites: true,
          ),
          session = (await tester.runAsync(
            () => admin.workspaceAdminSession(slug, transport),
          ))!;
      addTearDown(session.dispose);
      final generation = session.generation;
      final module = (await session.api.workspaceCatalog()).singleWhere(
        (item) => item.key == 'administration/users',
      );
      await pumpWorkflowRoute(
        tester,
        ClinicalWorkspaceScreen(session: session, module: module),
      );
      await revealWorkspace(tester, find.text('Ver detalle').first);
      await tester.tap(find.text('Ver detalle').first);
      await tester.pumpAndSettle();
      await revealWorkspace(
        tester,
        find.byKey(const ValueKey('workspace-action-edit')),
      );
      await tester.tap(find.byKey(const ValueKey('workspace-action-edit')));
      await tester.pumpAndSettle();
      final submit = find.byKey(const Key('native-form-submit')).last;
      await revealWorkspace(tester, submit);
      await tester.tap(submit);
      await tester.pumpAndSettle();
      final label =
          vector['forms']['users_edit']['data']['submit_confirmation']['confirm_label']
              as String;
      await tester.tap(find.text(label).last);
      await tester.pumpAndSettle();
      expect(session.ready, true);
      expect(session.generation, greaterThan(generation));
      expect(
        transport.requests
            .where(
              (r) => r.method == 'GET' && r.uri.path.endsWith('/bootstrap/'),
            )
            .length,
        2,
      );
      expect(
        transport.requests
            .where(
              (r) => r.method == 'POST' && r.uri.path.contains('/workspace/'),
            )
            .length,
        1,
      );
      expect(find.byKey(const Key('workspace-create')), findsNothing);
      expect(tester.takeException(), isNull);
    },
  );
  testWidgets(
    'La edición de singleton conserva configure con ID de recibo nulo',
    (tester) async {
      await documentSize(tester, width: 390);
      const slug = 'hospital_mia';
      final vector = copyWorkspace(admin.readWorkspaceAdminCorpus()[slug]),
          transport = admin.WorkspaceAdminTransport(slug, vector),
          session = (await tester.runAsync(
            () => admin.workspaceAdminSession(slug, transport),
          ))!;
      addTearDown(session.dispose);
      final module = (await session.api.workspaceCatalog()).singleWhere(
        (item) => item.key == 'administration/company',
      );
      await pumpWorkflowRoute(
        tester,
        ClinicalWorkspaceScreen(session: session, module: module),
      );
      final row = find.byKey(
            ValueKey(
              'workspace-record-${vector['details']['company']['data']['id']}',
            ),
          ),
          action = find.descendant(
            of: row,
            matching: find.text(module.configureLabel),
          );
      await revealWorkspace(tester, action);
      await tester.tap(action);
      await tester.pumpAndSettle();
      final request = transport.requests.lastWhere(
        (r) => r.uri.path.endsWith('/administration/company/form/'),
      );
      expect(request.uri.queryParameters['action'], 'configure');
      expect(request.uri.queryParameters.containsKey('record_id'), false);
      expect(find.byKey(const Key('native-form-close')), findsOneWidget);
      expect(tester.takeException(), isNull);
    },
  );

  testWidgets(
    'Aviso administrativo sobrevive fondo sin pisar guardado incierto y se borra en logout',
    (tester) async {
      await documentSize(tester, width: 390);
      const slug = 'medical_spa';
      final transport = ops.WorkspaceOperationsTransport(
            slug,
            copyWorkspace(ops.readWorkspaceOperationsCorpus()[slug]),
          ),
          session = await opsSession(tester, transport, slug);
      final intent = session.beginNativeSave(ClinicalFormResource.patient);
      session.finishNativeSave(intent, confirmed: false);
      final old = session.saveWarning,
          notice = session.markAdministrativeReview();
      await tester.pumpWidget(
        documentTestApp(
          Scaffold(
            body: AnimatedBuilder(
              animation: session,
              builder: (_, _) =>
                  ClinicalAdministrativeReviewBanner(session: session),
            ),
          ),
        ),
      );
      expect(
        find.byKey(const Key('native-administrative-review')),
        findsOneWidget,
      );
      session.suspend();
      await tester.pumpAndSettle();
      expect(identical(session.administrativeReviewNotice, notice), true);
      expect(identical(session.saveWarning, old), true);
      session.logout();
      await tester.pumpAndSettle();
      expect(session.administrativeReviewNotice, isNull);
      expect(
        transport.requests.where(
          (r) => r.method == 'POST' && r.uri.path.contains('/workspace/'),
        ),
        isEmpty,
      );
      expect(tester.takeException(), isNull);
    },
  );

  testWidgets('Descriptor falso con capnegada no dispara GET ni formularios', (
    tester,
  ) async {
    await documentSize(tester, width: 390);
    const slug = 'hospital_mia';
    final vector = copyWorkspace(ops.readWorkspaceOperationsCorpus()[slug]);
    vector['bootstrap']['capabilities']['workspace_operations_suppliers'] =
        false;
    final transport = ops.WorkspaceOperationsTransport(slug, vector),
        session = await opsSession(tester, transport, slug);
    await pumpWorkflowRoute(
      tester,
      ClinicalWorkspaceScreen(
        session: session,
        module: ops.operationModule('suppliers'),
      ),
    );
    expect(find.byKey(const Key('workspace-create')), findsNothing);
    expect(
      transport.requests.any((r) => r.uri.path.contains('/workspace/')),
      false,
    );
    expect(tester.takeException(), isNull);
  });

  testWidgets('Abrir disponibilidad conserva fecha y vista de Agenda', (
    tester,
  ) async {
    await documentSize(tester, width: 320, scale: 2);
    var taps = 0;
    DateTime? changed;
    await pumpWorkflowRoute(
      tester,
      AgendaScreen(
        snapshot: ClinicSnapshot(
          company: clinicCompanies.last,
          date: DateTime(2030, 2, 14),
          isPreview: false,
        ),
        initialView: 'month',
        onDateChanged: (date) => changed = date,
        onBack: () {},
        onAvailability: () => taps++,
      ),
    );
    await revealWorkspace(tester, find.byKey(const Key('agenda-availability')));
    await tester.tap(find.byKey(const Key('agenda-availability')));
    await tester.pumpAndSettle();
    expect(taps, 1);
    expect(changed, isNull);
    expect(tester.takeException(), isNull);
  });
  for (final company in clinicCompanies) {
    testWidgets(
      'Opciones clínicas ${company.slug} a320 texto2 usan sólo forms autorizados',
      (tester) async {
        await documentSize(tester, scale: 2);
        final vector = copyWorkspace(
              clinical.readWorkspaceClinicalCorpus()[company.slug],
            ),
            transport = clinical.WorkspaceClinicalTransport(
              company.slug,
              vector,
            ),
            session = (await tester.runAsync(
              () => clinical.workspaceClinicalSession(company.slug, transport),
            ))!;
        addTearDown(session.dispose);
        for (final key in [
          'evaluation_create',
          'tricopigmentation_create',
          'general_configure',
          'restrictions_create',
          'availability_create',
        ]) {
          final scope = clinical.clinicalCorpusScope(vector, key);
          await pumpWorkflowRoute(
            tester,
            ClinicalFormScreen(
              session: session,
              resource: ClinicalFormResource.workspace,
              id: scope.recordId,
              workspaceScope: scope,
            ),
          );
          expect(find.byKey(const Key('native-form-close')), findsOneWidget);
          expect(
            tester.takeException(),
            isNull,
            reason: '${company.slug}/$key',
          );
        }
        expect(
          transport.requests.where(
            (r) => r.method == 'POST' && r.uri.path.contains('/workspace/'),
          ),
          isEmpty,
        );
        session.invalidateSource(
          const ClinicalFailure(
            'source_device_authorization_required',
            status: 403,
          ),
        );
        await tester.pumpAndSettle();
        expect(find.byKey(const Key('native-form-submit')), findsNothing);
        expect(session.ready, true);
        expect(tester.takeException(), isNull);
      },
    );
  }
}
