import 'package:clinica_mobile/src/clinical_state.dart';
import 'package:clinica_mobile/src/models.dart';
import 'package:clinica_mobile/src/screens/clinical_invoices_screen.dart';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';

import 'native_document_widgets_test.dart' show documentSize;
import 'native_workflow_widgets_test.dart' show revealForm, pumpWorkflowRoute;
import 'native_invoices_contract_test.dart' as qa;
import 'native_api_client_test.dart' as base;

Future<ClinicalSessionController> widgetInvoiceSession(
  WidgetTester tester,
  qa.InvoiceTransport transport,
) async {
  final session = (await tester.runAsync(() => qa.invoiceSession(transport)))!;
  addTearDown(session.dispose);
  return session;
}

Future<void> populateInvoice(WidgetTester tester) async {
  final client = find.byKey(const Key('invoice-client-search'));
  await revealForm(tester, client);
  await tester.enterText(client, 'Paciente');
  await tester.pump(const Duration(milliseconds: 250));
  await tester.pumpAndSettle();
  await revealForm(tester, find.text('Elegir'));
  await tester.tap(find.text('Elegir'));
  await tester.pumpAndSettle();
  final product = find.byKey(const Key('invoice-product-search'));
  await revealForm(tester, product);
  await tester.enterText(product, 'Servicio');
  await tester.pump(const Duration(milliseconds: 250));
  await tester.pumpAndSettle();
  await revealForm(tester, find.text('Agregar'));
  await tester.tap(find.text('Agregar'));
  await tester.pumpAndSettle();
}

void main() {
  testWidgets(
    'POS create plus print without invoice read can open success PDF only',
    (tester) async {
      await documentSize(tester, width: 390);
      final calls = <MethodCall>[],
          messenger =
              TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger;
      messenger.setMockMethodCallHandler(
        const MethodChannel('clinica/native_files'),
        (call) async {
          calls.add(call);
          return null;
        },
      );
      addTearDown(
        () => messenger.setMockMethodCallHandler(
          const MethodChannel('clinica/native_files'),
          null,
        ),
      );
      final transport = qa.InvoiceTransport(
            'hospital_mia',
            responseOverride: (request) {
              if (request.uri.path.endsWith('/bootstrap/')) {
                return base.jsonResponse({
                  ...base.testBootstrap(),
                  'capabilities': {
                    'invoice_create': true,
                    'invoice_print': true,
                    'invoices_read': false,
                    'invoice_product_create': true,
                    'workspace_operations_invoices': true,
                    'workspace_operations_invoice_products': true,
                  },
                });
              }
              return null;
            },
          ),
          session = await widgetInvoiceSession(tester, transport);
      await pumpWorkflowRoute(
        tester,
        ClinicalQuickInvoiceScreen(session: session, onBack: () {}),
      );
      await populateInvoice(tester);
      await revealForm(tester, find.byKey(const Key('invoice-submit')));
      await tester.tap(find.byKey(const Key('invoice-submit')));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Generar factura'));
      await tester.pumpAndSettle();
      expect(find.text('Ver factura'), findsNothing);
      expect(find.text('Abrir PDF'), findsOneWidget);
      await revealForm(tester, find.text('Abrir PDF'));
      await tester.tap(find.text('Abrir PDF'));
      await tester.pumpAndSettle();
      expect(calls.where((c) => c.method == 'view').length, 1);
      expect(
        transport.requests.where(
          (r) =>
              r.method == 'GET' &&
              (r.uri.path.endsWith('/invoices/') ||
                  RegExp(r'/invoices/[0-9]+/$').hasMatch(r.uri.path)),
        ),
        isEmpty,
      );
      expect(tester.takeException(), isNull);
    },
  );
  for (final company in clinicCompanies) {
    testWidgets('three original invoice cards ${company.slug} at320 text2', (
      tester,
    ) async {
      await documentSize(tester, scale: 2);
      final transport = qa.InvoiceTransport(company.slug),
          session = await widgetInvoiceSession(tester, transport);
      await pumpWorkflowRoute(
        tester,
        ClinicalQuickInvoiceScreen(
          session: session,
          onBack: () {},
          onInvoices: () {},
        ),
      );
      expect(find.text('Facturación rápida'), findsOneWidget);
      expect(find.text('1 · Paciente'), findsOneWidget);
      await populateInvoice(tester);
      expect(find.text('Servicio sintético'), findsOneWidget);
      await revealForm(
        tester,
        find.byKey(const ValueKey('invoice-quantity-7')),
      );
      await tester.enterText(
        find.byKey(const ValueKey('invoice-quantity-7')),
        '1.25',
      );
      await revealForm(tester, find.byKey(const ValueKey('invoice-price-7')));
      await tester.enterText(
        find.byKey(const ValueKey('invoice-price-7')),
        '95.00',
      );
      await revealForm(tester, find.text('+ Nota'));
      await tester.tap(find.text('+ Nota'));
      await tester.pumpAndSettle();
      await revealForm(tester, find.byKey(const ValueKey('invoice-note-7')));
      await tester.enterText(
        find.byKey(const ValueKey('invoice-note-7')),
        'Nota sintética completa',
      );
      await tester.pumpAndSettle();
      await revealForm(tester, find.byKey(const Key('invoice-reference')));
      await tester.enterText(
        find.byKey(const Key('invoice-reference')),
        'Referencia sintética',
      );
      await revealForm(tester, find.byKey(const Key('invoice-submit')));
      expect(find.text('Revisar y generar factura'), findsOneWidget);
      expect(
        transport.requests.where(
          (r) => r.method == 'POST' && r.uri.path.endsWith('/invoices/'),
        ),
        isEmpty,
      );
      expect(tester.takeException(), isNull);
    });
    testWidgets(
      'compact list last4 customer amount and read detail ${company.slug} at320 text2',
      (tester) async {
        await documentSize(tester, scale: 2);
        final transport = qa.InvoiceTransport(company.slug),
            session = await widgetInvoiceSession(tester, transport);
        await pumpWorkflowRoute(
          tester,
          ClinicalInvoicesScreen(session: session, onBack: () {}),
        );
        await revealForm(tester, find.text('#1234'));
        expect(find.text('#1234'), findsOneWidget);
        expect(find.text('Paciente sintético'), findsOneWidget);
        expect(find.text('L. 115.00'), findsOneWidget);
        await revealForm(
          tester,
          find.byKey(const ValueKey('invoice-detail-11')),
        );
        await tester.tap(find.byKey(const ValueKey('invoice-detail-11')));
        await tester.pumpAndSettle();
        expect(find.text('Tu factura'), findsOneWidget);
        expect(find.text('000-001-01-00001234'), findsOneWidget);
        await revealForm(
          tester,
          find.textContaining('todavía no están adaptadas'),
        );
        expect(find.text('Editar factura'), findsNothing);
        expect(find.text('Eliminar factura'), findsNothing);
        expect(tester.takeException(), isNull);
      },
    );
  }
  testWidgets(
    'native confirmation is explicit and no invoice retry after success',
    (tester) async {
      await documentSize(tester, width: 390);
      final transport = qa.InvoiceTransport('hospital_mia'),
          session = await widgetInvoiceSession(tester, transport);
      await pumpWorkflowRoute(
        tester,
        ClinicalQuickInvoiceScreen(session: session, onBack: () {}),
      );
      await populateInvoice(tester);
      await revealForm(tester, find.byKey(const Key('invoice-submit')));
      await tester.tap(find.byKey(const Key('invoice-submit')));
      await tester.pumpAndSettle();
      expect(find.text('Generar factura'), findsOneWidget);
      expect(
        transport.requests.where(
          (r) => r.method == 'POST' && r.uri.path.endsWith('/invoices/'),
        ),
        isEmpty,
      );
      await tester.tap(find.text('Generar factura'));
      await tester.pumpAndSettle();
      expect(find.text('Factura creada correctamente'), findsOneWidget);
      expect(
        transport.requests
            .where(
              (r) => r.method == 'POST' && r.uri.path.endsWith('/invoices/'),
            )
            .length,
        1,
      );
      expect(find.text('Enviar por WhatsApp'), findsNothing);
      expect(find.text('Comprobante'), findsNothing);
      expect(tester.takeException(), isNull);
    },
  );
  testWidgets(
    'auxiliary uses original fields and preserves invoice client line note',
    (tester) async {
      await documentSize(tester, width: 390);
      final transport = qa.InvoiceTransport('hospital_mia'),
          session = await widgetInvoiceSession(tester, transport);
      await pumpWorkflowRoute(
        tester,
        ClinicalQuickInvoiceScreen(session: session, onBack: () {}),
      );
      await populateInvoice(tester);
      await revealForm(tester, find.text('+ Nota'));
      await tester.tap(find.text('+ Nota'));
      await tester.pumpAndSettle();
      await revealForm(tester, find.byKey(const ValueKey('invoice-note-7')));
      await tester.enterText(
        find.byKey(const ValueKey('invoice-note-7')),
        'Nota conservada',
      );
      await revealForm(tester, find.byKey(const Key('invoice-create-product')));
      await tester.tap(find.byKey(const Key('invoice-create-product')));
      await tester.pumpAndSettle();
      expect(find.text('Nuevo producto o servicio'), findsOneWidget);
      expect(find.text('este campo requiere'), findsNothing);
      await revealForm(
        tester,
        find.byKey(const ValueKey('invoice-product-nombre')),
      );
      await tester.enterText(
        find.byKey(const ValueKey('invoice-product-nombre')),
        'Nuevo producto sintético',
      );
      await revealForm(
        tester,
        find.byKey(const ValueKey('invoice-product-precio')),
      );
      await tester.enterText(
        find.byKey(const ValueKey('invoice-product-precio')),
        '115.00',
      );
      final tax = find.byWidgetPredicate(
        (w) =>
            w is DropdownButtonFormField<String> &&
            w.decoration.labelText == 'impuesto_id',
      );
      await revealForm(tester, tax);
      await tester.tap(tax);
      await tester.pumpAndSettle();
      await tester.tap(find.text('ISV 15%').last);
      await tester.pumpAndSettle();
      await revealForm(tester, find.text('Guardar y agregar a la factura'));
      await tester.tap(find.text('Guardar y agregar a la factura'));
      await tester.pumpAndSettle();
      expect(transport.formLoads, 2);
      await revealForm(tester, find.byKey(const ValueKey('invoice-note-7')));
      expect(find.text('Nota conservada'), findsOneWidget);
      expect(find.text('Servicio sintético'), findsOneWidget);
      await revealForm(tester, find.text('Nuevo producto sintético'));
      expect(find.text('Nuevo producto sintético'), findsOneWidget);
      expect(tester.takeException(), isNull);
    },
  );
  testWidgets(
    'PDF uses private native bridge only on tap, bytes cleared, sharing explicit',
    (tester) async {
      await documentSize(tester, width: 390);
      final calls = <MethodCall>[];
      final messenger =
          TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger;
      messenger.setMockMethodCallHandler(
        const MethodChannel('clinica/native_files'),
        (call) async {
          calls.add(call);
          return null;
        },
      );
      addTearDown(
        () => messenger.setMockMethodCallHandler(
          const MethodChannel('clinica/native_files'),
          null,
        ),
      );
      final transport = qa.InvoiceTransport('hospital_mia'),
          session = await widgetInvoiceSession(tester, transport);
      await pumpWorkflowRoute(
        tester,
        ClinicalInvoiceDetailScreen(session: session, id: '11'),
      );
      expect(
        calls.where((c) => c.method == 'view' || c.method == 'share'),
        isEmpty,
      );
      await revealForm(tester, find.text('Abrir PDF'));
      await tester.tap(find.text('Abrir PDF'));
      await tester.pumpAndSettle();
      final view = calls.singleWhere((c) => c.method == 'view');
      final args = view.arguments as Map;
      expect(args.keys.toSet(), {'name', 'mime', 'bytes'});
      expect((args['bytes'] as Uint8List).take(5), [37, 80, 68, 70, 45]);
      expect(calls.any((c) => c.method == 'share'), false);
      expect(
        transport.requests.any((r) => r.uri.path.endsWith('/bootstrap/')),
        true,
      );
      expect(tester.takeException(), isNull);
    },
  );
  testWidgets('suspension clears entered invoice text', (tester) async {
    await documentSize(tester, width: 390);
    final transport = qa.InvoiceTransport('medical_spa'),
        session = await widgetInvoiceSession(tester, transport);
    await pumpWorkflowRoute(
      tester,
      ClinicalQuickInvoiceScreen(session: session, onBack: () {}),
    );
    await populateInvoice(tester);
    session.suspend();
    await tester.pumpAndSettle();
    expect(find.text('Paciente sintético'), findsNothing);
    expect(find.text('Servicio sintético'), findsNothing);
    expect(find.byKey(const Key('invoice-client-search')), findsNothing);
    expect(tester.takeException(), isNull);
  });
}
