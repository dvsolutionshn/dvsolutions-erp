// Actual Django HTTP envelopes from fabricated records; grants are inert.
import 'dart:convert';
import 'dart:io';

import 'package:clinica_mobile/src/clinical_api.dart';
import 'package:clinica_mobile/src/clinical_form_models.dart';
import 'package:clinica_mobile/src/clinical_form_state.dart';
import 'package:flutter_test/flutter_test.dart';

import 'native_api_client_test.dart' as base;
import 'native_invoices_contract_test.dart' as qa;

Map<String, dynamic> readInvoiceActionsCorpus() => jsonDecode(
  utf8.decode(
    gzip.decode(
      base64Decode(
        File(
          'test/fixtures/backend_synthetic_invoice_actions_contract.json.gz.b64',
        ).readAsStringSync().trim(),
      ),
    ),
  ),
) as Map<String, dynamic>;

const actionWireKeys = {
  'edit': ['edit_form', 'edit_saved'],
  'date': ['date_form', 'date_saved'],
  'fiscal': ['fiscal_form', 'fiscal_saved'],
  'void': ['void_form', 'voided'],
  'delete_draft': ['delete_draft_form', 'deleted_draft'],
  'delete_historical': ['delete_historical_form', 'deleted_historical'],
  'payment_create': ['payment_create_form', 'payment_created'],
  'payment_edit': ['payment_edit_form', 'payment_edited'],
  'payment_void': ['payment_void_form', 'payment_voided'],
  'send': ['delivery_form', 'delivery_sent'],
};

ClinicalInvoiceActionScope wireScope(
  Map<String, dynamic> vector,
  String action, {
  bool unknown = false,
}) {
  final raw =
      vector[unknown && action == 'send'
              ? 'delivery_unknown_form'
              : actionWireKeys[action]!.first]['data']['scope']
          as Map;
  return ClinicalInvoiceActionScope(
    invoiceId: '${raw['invoice_id']}',
    action: action,
    paymentId: raw['payment_id'] == null ? null : '${raw['payment_id']}',
  );
}

class InvoiceActionsWireTransport extends qa.InvoiceTransport {
  InvoiceActionsWireTransport(
    super.company,
    this.vector, {
    this.detailKey = 'detail_before',
    this.readOnly = false,
    this.unknown = false,
    this.allowWrites = true,
  });
  final Map<String, dynamic> vector;
  final String detailKey;
  final bool readOnly, unknown, allowWrites;
  @override
  Future<ClinicalResponse> send(ClinicalRequest request) async {
    final path = request.uri.path;
    if (path.contains('/auth/')) return super.send(request);
    requests.add(request);
    if (path.endsWith('/bootstrap/')) {
      return base.jsonResponse(
        vector[readOnly ? 'readonly_bootstrap' : 'bootstrap'],
      );
    }
    if (RegExp(r'/invoices/[0-9]+/$').hasMatch(path)) {
      return base.jsonResponse(
        vector[readOnly ? 'readonly_detail' : detailKey],
      );
    }
    final match = RegExp(r'/invoices/[0-9]+/actions/([^/]+)/(form/|options/)?$')
        .firstMatch(path);
    if (match != null) {
      final action = match.group(1)!;
      if (request.method == 'POST') {
        if (!allowWrites) throw StateError('Render transport cannot write');
        return base.jsonResponse(
          vector[action == 'send' && unknown
              ? 'delivery_unknown'
              : actionWireKeys[action]!.last],
        );
      }
      if (match.group(2) == 'options/') {
        return base.jsonResponse(
          vector[request.uri.queryParameters['field'] == 'producto'
              ? 'edit_options_product'
              : 'edit_options_tax'],
        );
      }
      return base.jsonResponse(
        vector[unknown && action == 'send'
            ? 'delivery_unknown_form'
            : actionWireKeys[action]!.first],
      );
    }
    throw StateError('Unexpected actual Django fixture route $path');
  }
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  final corpus = readInvoiceActionsCorpus();
  for (final company in corpus.keys) {
    final vector = corpus[company] as Map<String, dynamic>;
    test(
      'real Django action forms, options and validated fields $company',
      () async {
        final transport = InvoiceActionsWireTransport(company, vector),
            session = await qa.invoiceSession(transport);
        addTearDown(session.dispose);
        for (final action in actionWireKeys.keys) {
          final scope = wireScope(vector, action),
              state = ClinicalFormController(
                session,
                ClinicalFormResource.invoiceAction,
                id: scope.invoiceId,
                invoiceActionScope: scope,
              );
          await state.load();
          expect(state.failure, isNull, reason: '$company $action');
          expect(state.definition, isNotNull, reason: '$company $action');
          expect(state.definition!.submitConfirmation!.always, true);
          final fields = Map<String, dynamic>.from(
            vector['requests'][action] as Map,
          );
          for (final entry in fields.entries) {
            if (entry.key == 'lines') {
              state.change('lines', [
                for (final row in entry.value as List)
                  ClinicalPurchaseLine(
                    (entry.value as List).indexOf(row) + 1,
                    Map<String, Object?>.from(row as Map),
                  ),
              ]);
            } else {
              state.change(entry.key, entry.value);
            }
          }
          await state.submit(confirmationAccepted: true);
          expect(state.failure, isNull, reason: '$company $action result');
          expect(state.savedId ?? state.workspaceResult?.id, scope.invoiceId);
          if (action == 'send') {
            expect(state.workspaceResult!.invoiceDeliveryStatus, 'sent');
            state.acknowledgeWorkspaceResult();
          }
          state.dispose();
        }
        final scope = wireScope(vector, 'edit');
        final products = await session.api.formOptions(
          ClinicalFormResource.invoiceAction,
          resourceId: scope.invoiceId,
          invoiceActionScope: scope,
          field: 'producto',
        );
        expect(products.items, isNotEmpty);
        expect(products.items.every((p) => p.invoiceDefaults != null), true);
        final taxes = await session.api.formOptions(
          ClinicalFormResource.invoiceAction,
          resourceId: scope.invoiceId,
          invoiceActionScope: scope,
          field: 'impuesto',
        );
        expect(taxes.items, isNotEmpty);
        expect(taxes.items.every((p) => p.invoiceDefaults == null), true);
        final posted = transport.requests
            .where(
              (r) => r.method == 'POST' && r.uri.path.contains('/actions/'),
            )
            .toList();
        expect(posted.length, actionWireKeys.length);
        expect((jsonDecode(posted.last.body!) as Map)['fields'], {
          'confirm': true,
        });
      },
    );
    for (final key in [
      'detail_before',
      'detail_after_edit',
      'detail_after_payment',
      'delivery_detail',
      'delivery_detail_unknown',
    ]) {
      test('real Django detail $key $company', () async {
        final transport = InvoiceActionsWireTransport(
              company,
              vector,
              detailKey: key,
            ),
            session = await qa.invoiceSession(transport);
        addTearDown(session.dispose);
        final detail = await session.api.invoice(
          '${vector[key]['data']['id']}',
        );
        if (key == 'detail_after_payment') expect(detail.payments, isNotEmpty);
        if (key.startsWith('delivery_detail')) {
          expect(
            detail.delivery!.status,
            key.endsWith('unknown') ? 'unknown' : 'sent',
          );
          expect(detail.actions.where((a) => a.action == 'send'), isEmpty);
        }
      });
    }
    test('real Django readonly action suppression $company', () async {
      final transport = InvoiceActionsWireTransport(
            company,
            vector,
            readOnly: true,
          ),
          session = await qa.invoiceSession(transport);
      addTearDown(session.dispose);
      final detail = await session.api.invoice(
        '${vector['readonly_detail']['data']['id']}',
      );
      expect(detail.actions, isEmpty);
      expect(detail.payments.expand((p) => p.actions), isEmpty);
    });
    test('real Django unknown receipt freezes delivery $company', () async {
      final transport = InvoiceActionsWireTransport(
            company,
            vector,
            unknown: true,
          ),
          session = await qa.invoiceSession(transport),
          scope = wireScope(vector, 'send', unknown: true),
          state = ClinicalFormController(
            session,
            ClinicalFormResource.invoiceAction,
            id: scope.invoiceId,
            invoiceActionScope: scope,
          );
      addTearDown(state.dispose);
      addTearDown(session.dispose);
      await state.load();
      state.change('confirm', true);
      await state.submit(confirmationAccepted: true);
      expect(state.workspaceResult!.invoiceDeliveryStatus, 'unknown');
      expect(session.saveWarning, isNotNull);
      await state.submit(confirmationAccepted: true);
      expect(
        transport.requests
            .where(
              (r) => r.method == 'POST' && r.uri.path.contains('/actions/'),
            )
            .length,
        1,
      );
    });
  }
}
