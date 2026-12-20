// Sanitized real Django HTTP envelopes. All grants are inert fixture values.
import 'dart:convert';
import 'dart:io';

import 'package:clinica_mobile/src/clinical_api.dart';
import 'package:clinica_mobile/src/clinical_invoice_state.dart';
import 'package:flutter_test/flutter_test.dart';

import 'native_api_client_test.dart' as base;
import 'native_invoices_contract_test.dart' as qa;

Map<String, dynamic> readInvoicesCorpus() => jsonDecode(
  utf8.decode(
    gzip.decode(
      base64Decode(
        File('test/fixtures/backend_synthetic_invoices_contract.json.gz.b64')
            .readAsStringSync()
            .trim(),
      ),
    ),
  ),
) as Map<String, dynamic>;

class InvoiceWireTransport extends qa.InvoiceTransport {
  InvoiceWireTransport(super.company, this.vector, {this.allowWrites = false});
  final Map<String, dynamic> vector;
  final bool allowWrites;
  @override
  Future<ClinicalResponse> send(ClinicalRequest request) async {
    final path = request.uri.path;
    if (path.contains('/auth/')) return super.send(request);
    requests.add(request);
    if (request.method == 'POST' && !allowWrites) {
      throw StateError('Renderer cannot write invoices');
    }
    if (path.endsWith('/bootstrap/')) {
      return base.jsonResponse(vector['bootstrap']);
    }
    if (path.endsWith('/workspace/')) {
      return base.jsonResponse(vector['catalog']);
    }
    if (path.endsWith('/invoice_products/form/')) {
      return base.jsonResponse(vector['invoice_product_form']);
    }
    if (path.endsWith('/invoices/form/')) {
      return base.jsonResponse(vector['invoice_form']);
    }
    if (path.endsWith('/options/')) {
      return base.jsonResponse(
        vector['options'][request.uri.queryParameters['field']],
      );
    }
    if (path.endsWith('/invoices/') && request.method == 'POST') {
      return base.jsonResponse(vector['invoice_created']);
    }
    if (path.endsWith('/invoices/')) {
      return base.jsonResponse(vector['invoices']);
    }
    if (RegExp(r'/invoices/[0-9]+/$').hasMatch(path)) {
      return base.jsonResponse(vector['invoice_detail']);
    }
    throw StateError('Unexpected sanitized invoice route');
  }
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  final corpus = readInvoicesCorpus();
  for (final company in corpus.keys) {
    test(
      'real Django invoice and auxiliary native contracts $company',
      () async {
        final vector = corpus[company] as Map<String, dynamic>,
            transport = InvoiceWireTransport(
              company,
              vector,
              allowWrites: true,
            ),
            session = await qa.invoiceSession(transport);
        addTearDown(session.dispose);
        final form = await session.api.invoiceForm();
        expect(form.form.submitConfirmation!.always, true);
        expect(form.maxLines, 100);
        expect(form.form.fields.length, 5);
        final clients = await session.api.invoiceClients('ficticio'),
            products = await session.api.invoiceProducts('ficticio'),
            accounts = await session.api.invoiceAccounts();
        expect(clients.items.single.kind, 'patient');
        expect(products.items.every((p) => p.price == '115.00'), true);
        expect(accounts.items, isNotEmpty);
        final auxiliary = await session.api.invoiceProductForm();
        expect(
          auxiliary.fields.map((f) => f.name),
          containsAll([
            'nombre',
            'codigo',
            'precio',
            'impuesto_id',
            'controla_inventario',
          ]),
        );
        final state = ClinicalInvoiceController(session);
        addTearDown(state.dispose);
        await state.load();
        state.selectClient(clients.items.single);
        state.add(products.items.firstWhere((p) => p.kind == 'servicio'));
        state.lines.single.quantity = '2.00';
        state.lines.single.note = 'Nota ficticia de la línea';
        expect(await state.save(), true);
        final invoices = await session.api.invoices();
        expect(invoices.items.single.shortNumber, '0001');
        expect(invoices.items.single.total, '230.00');
        final detail = await session.api.invoice(invoices.items.single.id);
        expect(detail.summary.total, '230.00');
        expect(
          detail.sections
              .expand((s) => s.fields)
              .any((f) => f.value.contains('Nota ficticia de la línea')),
          true,
        );
        expect(detail.canTicket, false);
        expect(detail.summary.canDocument, true);
      },
    );
  }
}
