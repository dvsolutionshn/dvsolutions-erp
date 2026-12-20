// Synthetic private transport only; no live service, document, or send.
import 'dart:convert';

import 'package:clinica_mobile/src/clinical_api.dart';
import 'package:clinica_mobile/src/clinical_form_models.dart';
import 'package:clinica_mobile/src/clinical_form_state.dart';
import 'package:clinica_mobile/src/screens/clinical_invoices_screen.dart';
import 'package:clinica_mobile/src/screens/clinical_form_screen.dart';
import 'package:clinica_mobile/src/models.dart';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';

import 'native_api_client_test.dart' as base;
import 'native_document_widgets_test.dart' show documentSize;
import 'native_workflow_widgets_test.dart' show pumpWorkflowRoute, revealForm;
import 'native_invoices_contract_test.dart' as qa;
import 'native_invoices_widgets_test.dart' show widgetInvoiceSession;
import 'native_invoices_widgets_test.dart' show populateInvoice;

Map<String, dynamic> actionDetail({
  List<Map<String, dynamic>>? actions,
  String deliveryStatus = 'ready',
}) => {
  'id': 11,
  'can_edit': actions == null || actions.any((a) => a['action'] == 'edit'),
  'can_document': true,
  'can_share': true,
  'invoice': {...qa.invoiceSummaryData(), 'can_ticket': false},
  'sections': [
    {
      'title': 'Cliente',
      'fields': [
        {'label': 'Nombre', 'value': 'Paciente sintético'},
      ],
    },
  ],
  'actions':
      actions ??
      [
        for (final pair in [
          ['edit', 'Editar factura'],
          ['date', 'Corregir fecha'],
          ['fiscal', 'Corrección fiscal histórica'],
          ['void', 'Anular factura'],
          ['delete_historical', 'Eliminar factura'],
          ['payment_create', 'Registrar cobro'],
          ['send', 'Enviar por WhatsApp'],
        ])
          {'action': pair[0], 'label': pair[1]},
      ],
  'can_use_payments': true,
  'payments': [
    {
      'id': 31,
      'can_document': true,
      'sections': [
        {
          'title': '10/12/2026 · Efectivo',
          'fields': [
            {'label': 'Dinero recibido', 'value': 'L. 115.00'},
            {'label': 'Referencia', 'value': 'Referencia sintética'},
          ],
        },
      ],
      'actions': [
        {'action': 'payment_edit', 'label': 'Corregir cobro'},
        {'action': 'payment_void', 'label': 'Anular cobro'},
      ],
    },
  ],
  'delivery': {'status': deliveryStatus, 'label': 'Estado de envío sintético'},
};

Map<String, dynamic> actionForm(String action) => {
  'schema_version': 1,
  'resource_id': 11,
  'revision': 'a' * 64,
  'submission_key': 'b' * 32,
  'title': action == 'send' ? 'Enviar por WhatsApp' : 'Corregir fecha',
  'help_text': '',
  'scope': {'invoice_id': 11, 'action': action, 'payment_id': null},
  'sections': [
    {
      'title': 'Revisar',
      'fields': action == 'send'
          ? [
              {
                ...qa.invoiceField(
                  'recipient',
                  'text',
                  value: '+504 •••• 0000',
                ),
                'read_only': true,
              },
              qa.invoiceField('confirm', 'boolean'),
            ]
          : [
              qa.invoiceField('fecha_emision', 'date', value: '2026-12-10'),
              qa.invoiceField(
                'motivo_auditoria',
                'textarea',
                value: 'Motivo sintético',
              ),
            ],
    },
  ],
  'submit_confirmation': {
    'field': action == 'send' ? 'confirm' : 'motivo_auditoria',
    'value': action == 'send' ? true : 'Motivo sintético',
    'always': true,
    'title': 'Confirmar acción',
    'message': 'Revisá el destinatario y los datos antes de continuar.',
    'confirm_label': 'Confirmar acción',
  },
  if (action == 'edit')
    'purchase': {
      'title': 'Productos y servicios',
      'max_lines': 100,
      'can_create_supplier': false,
      'can_create_product': false,
      'line_fields': [
        {...qa.invoiceField('id', 'text', required: false), 'read_only': true},
        qa.invoiceField('producto', 'relation'),
        qa.invoiceField('cantidad', 'decimal', value: '1.00'),
        qa.invoiceField('precio_unitario', 'decimal', value: '115.00'),
        qa.invoiceField('impuesto', 'relation'),
        qa.invoiceField('comentario', 'textarea', required: false),
      ],
      'lines': [
        {
          'id': '41',
          'producto': {'id': 7, 'label': 'Servicio sintético'},
          'cantidad': '1.00',
          'precio_unitario': '115.00',
          'impuesto': {'id': 1, 'label': 'ISV sintético'},
          'comentario': 'Nota íntegra sintética',
        },
      ],
    },
};

qa.InvoiceTransport actionTransport(
  String company, {
  Map<String, dynamic>? detail,
  ClinicalResponse? postResponse,
}) => qa.InvoiceTransport(
  company,
  responseOverride: (request) {
    if (request.uri.path.endsWith('/bootstrap/')) {
      return base.jsonResponse({
        ...base.testBootstrap(company),
        'capabilities': {
          'invoices_read': true,
          'invoice_print': true,
          for (final action in [
            'edit',
            'date',
            'fiscal',
            'void',
            'delete_draft',
            'delete_historical',
            'payment_create',
            'payment_edit',
            'payment_void',
          ])
            'invoice_action_$action': true,
          'invoice_send': true,
        },
      });
    }
    if (request.uri.path.endsWith('/invoices/11/')) {
      return base.jsonResponse({
        'ok': true,
        'company': base.testCompany(company),
        'data': detail ?? actionDetail(),
      });
    }
    final match = RegExp(r'/invoices/11/actions/([^/]+)/(form/)?$')
        .firstMatch(request.uri.path);
    if (match != null) {
      if (request.method == 'POST' && postResponse != null) return postResponse;
      return base.jsonResponse({
        'ok': true,
        'company': base.testCompany(company),
        'data': request.method == 'POST'
            ? {'id': 11, 'saved': true}
            : actionForm(match.group(1)!),
      });
    }
    if (request.uri.path.endsWith('/payments/31/receipt/')) {
      return ClinicalResponse(200, {
        'content-type': 'application/pdf',
        'x-clinica-company': company,
      }, utf8.encode('%PDF-synthetic\n%%EOF'));
    }
    return null;
  },
);

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  for (final company in clinicCompanies) {
    test('closed action descriptors and ledger ${company.slug}', () async {
      final transport = actionTransport(company.slug),
          session = await qa.invoiceSession(transport);
      addTearDown(session.dispose);
      final detail = await session.api.invoice('11');
      expect(detail.actions.length, 7);
      expect(detail.payments.single.id, '31');
      expect(detail.payments.single.actions.last.destructive, true);
      expect(detail.delivery!.status, 'ready');
      expect(
        transport.requests.where(
          (r) => r.method == 'POST' && r.uri.path.contains('/actions/'),
        ),
        isEmpty,
      );
    });
    testWidgets(
      'original more actions and payments ${company.slug} 320 text2',
      (tester) async {
        await documentSize(tester, scale: 2);
        final transport = actionTransport(company.slug),
            session = await widgetInvoiceSession(tester, transport);
        await pumpWorkflowRoute(
          tester,
          ClinicalInvoiceDetailScreen(session: session, id: '11'),
        );
        await revealForm(tester, find.byKey(const Key('invoice-more-actions')));
        await tester.tap(find.byKey(const Key('invoice-more-actions')));
        await tester.pumpAndSettle();
        expect(find.text('Editar factura'), findsOneWidget);
        await revealForm(tester, find.text('Eliminar factura'));
        expect(find.text('Eliminar factura'), findsOneWidget);
        expect(find.text('Registrar cobro'), findsNothing);
        session.suspend();
        await tester.pumpAndSettle();
        expect(find.text('Eliminar factura'), findsNothing);
        expect(find.text('Paciente sintético'), findsNothing);
        expect(tester.takeException(), isNull);
      },
    );
  }
  for (final actions in [
    [
      {'action': 'browser', 'label': 'No permitido'},
    ],
    [
      {'action': 'date', 'label': 'Fecha'},
      {'action': 'date', 'label': 'Otra'},
    ],
    [
      {'action': 'delete_draft', 'label': 'Eliminar'},
      {'action': 'delete_historical', 'label': 'Eliminar'},
    ],
    [
      {'action': 'date', 'label': 'Fecha', 'url': 'https://example.invalid'},
    ],
  ]) {
    test('malformed action descriptor fails closed $actions', () async {
      final transport = actionTransport(
            'hospital_mia',
            detail: actionDetail(actions: actions),
          ),
          session = await qa.invoiceSession(transport);
      addTearDown(session.dispose);
      await expectLater(
        session.api.invoice('11'),
        throwsA(isA<ClinicalFailure>()),
      );
    });
  }
  test('unknown delivery cannot advertise another send', () async {
    final session = await qa.invoiceSession(
      actionTransport(
        'medical_spa',
        detail: actionDetail(deliveryStatus: 'unknown'),
      ),
    );
    addTearDown(session.dispose);
    await expectLater(
      session.api.invoice('11'),
      throwsA(isA<ClinicalFailure>()),
    );
  });
  test('unknown mutation is frozen without resending', () async {
    final transport = actionTransport(
          'hospital_mia',
          postResponse: base.jsonResponse({
            'ok': false,
            'code': 'storage_unavailable',
          }, 503),
        ),
        session = await qa.invoiceSession(transport);
    addTearDown(session.dispose);
    final state = ClinicalFormController(
      session,
      ClinicalFormResource.invoiceAction,
      id: '11',
      invoiceActionScope: const ClinicalInvoiceActionScope(
        invoiceId: '11',
        action: 'date',
      ),
    );
    addTearDown(state.dispose);
    await state.load();
    expect(state.definition, isNotNull);
    await state.submit(confirmationAccepted: true);
    expect(
      state.ambiguous,
      true,
      reason:
          '${state.failure?.code} / ${state.failure?.status} / ${transport.requests.map((r) => '${r.method} ${r.uri.path}')}',
    );
    expect(session.saveWarning, isNotNull);
    await state.submit(confirmationAccepted: true);
    expect(
      transport.requests
          .where((r) => r.method == 'POST' && r.uri.path.contains('/actions/'))
          .length,
      1,
    );
    session.suspend();
    expect(state.values, isEmpty);
    expect(state.definition, isNull);
  });
  test('full edit payload retains original line identity and notes', () async {
    final transport = actionTransport('hospital_mia'),
        session = await qa.invoiceSession(transport);
    addTearDown(session.dispose);
    final state = ClinicalFormController(
      session,
      ClinicalFormResource.invoiceAction,
      id: '11',
      invoiceActionScope: const ClinicalInvoiceActionScope(
        invoiceId: '11',
        action: 'edit',
      ),
    );
    addTearDown(state.dispose);
    await state.load();
    expect(state.definition?.purchase?.lines.single.values['id'], '41');
    await state.submit(confirmationAccepted: true);
    final posted = transport.requests.singleWhere(
          (r) => r.method == 'POST' && r.uri.path.contains('/actions/'),
        ),
        fields = (jsonDecode(posted.body!) as Map)['fields'] as Map;
    expect(fields['fecha_emision'], '2026-12-10');
    expect(fields['motivo_auditoria'], 'Motivo sintético');
    expect((fields['lines'] as List).single, {
      'id': '41',
      'producto': '7',
      'cantidad': '1.00',
      'precio_unitario': '115.00',
      'impuesto': '1',
      'comentario': 'Nota íntegra sintética',
    });
  });
  for (final action in ['send', 'date']) {
    test('only send uses bounded provider timeout: $action', () async {
      final transport = actionTransport(
            'hospital_mia',
            postResponse: action == 'send'
                ? base.jsonResponse({
                    'ok': true,
                    'company': base.testCompany('hospital_mia'),
                    'data': {
                      'id': 11,
                      'status': 'sent',
                      'sent': true,
                      'retry_allowed': false,
                    },
                  })
                : null,
          ),
          session = await qa.invoiceSession(transport);
      addTearDown(session.dispose);
      final state = ClinicalFormController(
        session,
        ClinicalFormResource.invoiceAction,
        id: '11',
        invoiceActionScope: ClinicalInvoiceActionScope(
          invoiceId: '11',
          action: action,
        ),
      );
      addTearDown(state.dispose);
      await state.load();
      if (action == 'send') state.change('confirm', true);
      await state.submit(confirmationAccepted: true);
      final posted = transport.requests.singleWhere(
        (r) => r.method == 'POST' && r.uri.path.contains('/actions/'),
      );
      expect(posted.timeout, Duration(seconds: action == 'send' ? 90 : 15));
    });
  }
  test('original edit allows explicitly removing every line', () async {
    final transport = actionTransport('serviciosmedicos'),
        session = await qa.invoiceSession(transport);
    addTearDown(session.dispose);
    final state = ClinicalFormController(
      session,
      ClinicalFormResource.invoiceAction,
      id: '11',
      invoiceActionScope: const ClinicalInvoiceActionScope(
        invoiceId: '11',
        action: 'edit',
      ),
    );
    addTearDown(state.dispose);
    await state.load();
    state.change('lines', const <ClinicalPurchaseLine>[]);
    await state.submit(confirmationAccepted: true);
    final posted = transport.requests.singleWhere(
      (r) => r.method == 'POST' && r.uri.path.contains('/actions/'),
    );
    expect((jsonDecode(posted.body!) as Map)['fields']['lines'], isEmpty);
  });
  for (final status in ['sent', 'unknown']) {
    testWidgets('explicit delivery $status acknowledgement never resends', (
      tester,
    ) async {
      await documentSize(tester, scale: 2);
      final transport = actionTransport(
            'medical_spa',
            postResponse: base.jsonResponse({
              'ok': true,
              'company': base.testCompany('medical_spa'),
              'data': {
                'id': 11,
                'status': status,
                'sent': status == 'sent',
                'retry_allowed': false,
              },
            }),
          ),
          session = await widgetInvoiceSession(tester, transport);
      ClinicalSavedResult? acknowledged;
      await pumpWorkflowRoute(
        tester,
        ClinicalFormScreen(
          session: session,
          resource: ClinicalFormResource.invoiceAction,
          id: '11',
          invoiceActionScope: const ClinicalInvoiceActionScope(
            invoiceId: '11',
            action: 'send',
          ),
          onSaved: (value) => acknowledged = value,
        ),
      );
      await revealForm(
        tester,
        find.byKey(const ValueKey('native-field-confirm')),
      );
      await tester.tap(find.byType(SwitchListTile));
      await tester.pumpAndSettle();
      await revealForm(tester, find.byKey(const Key('native-form-submit')));
      await tester.tap(find.byKey(const Key('native-form-submit')));
      await tester.pumpAndSettle();
      expect(
        transport.requests.where(
          (r) => r.method == 'POST' && r.uri.path.contains('/actions/'),
        ),
        isEmpty,
      );
      await tester.tap(find.text('Confirmar acción').last);
      await tester.pumpAndSettle();
      await revealForm(
        tester,
        find.byKey(const Key('invoice-delivery-result')),
      );
      expect(
        find.text(
          status == 'unknown'
              ? 'Envío sin confirmar'
              : 'Envío aceptado por WhatsApp',
        ),
        findsOneWidget,
      );
      expect(find.text('Verificar el mismo intento'), findsNothing);
      expect(session.saveWarning != null, status == 'unknown');
      await revealForm(tester, find.byKey(const Key('invoice-delivery-ack')));
      await tester.tap(find.byKey(const Key('invoice-delivery-ack')));
      await tester.pumpAndSettle();
      expect(acknowledged?.invoiceDeliveryStatus, status);
      expect(
        transport.requests
            .where(
              (r) => r.method == 'POST' && r.uri.path.contains('/actions/'),
            )
            .length,
        1,
      );
      final posted = transport.requests.singleWhere(
        (r) => r.method == 'POST' && r.uri.path.contains('/actions/'),
      );
      expect((jsonDecode(posted.body!) as Map)['fields'], {'confirm': true});
      expect(session.saveWarning != null, status == 'unknown');
      expect(tester.takeException(), isNull);
    });
  }
  testWidgets('action form closure refreshes parent detail with GET only', (
    tester,
  ) async {
    await documentSize(tester, width: 390);
    final transport = actionTransport('luque_aestetic'),
        session = await widgetInvoiceSession(tester, transport);
    await pumpWorkflowRoute(
      tester,
      ClinicalInvoiceDetailScreen(session: session, id: '11'),
    );
    await tester.tap(find.byKey(const Key('invoice-more-actions')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const ValueKey('invoice-action-date')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('native-form-close')));
    await tester.pumpAndSettle();
    expect(find.text('Tu factura'), findsOneWidget);
    expect(
      transport.requests
          .where(
            (r) => r.method == 'GET' && r.uri.path.endsWith('/invoices/11/'),
          )
          .length,
      2,
    );
    expect(
      transport.requests.where(
        (r) => r.method == 'POST' && r.uri.path.contains('/actions/'),
      ),
      isEmpty,
    );
    expect(tester.takeException(), isNull);
  });
  testWidgets('send confirmation discards recipient context after suspension', (
    tester,
  ) async {
    await documentSize(tester, width: 390);
    final transport = actionTransport('medical_spa'),
        session = await widgetInvoiceSession(tester, transport);
    await pumpWorkflowRoute(
      tester,
      ClinicalFormScreen(
        session: session,
        resource: ClinicalFormResource.invoiceAction,
        id: '11',
        invoiceActionScope: const ClinicalInvoiceActionScope(
          invoiceId: '11',
          action: 'send',
        ),
      ),
    );
    await revealForm(
      tester,
      find.byKey(const ValueKey('native-field-confirm')),
    );
    await tester.tap(find.byType(SwitchListTile));
    await tester.pumpAndSettle();
    await revealForm(tester, find.byKey(const Key('native-form-submit')));
    await tester.tap(find.byKey(const Key('native-form-submit')));
    await tester.pumpAndSettle();
    session.suspend();
    await tester.pumpAndSettle();
    expect(find.text('+504 •••• 0000'), findsNothing);
    expect(find.text('Confirmar acción'), findsNothing);
    expect(find.text('El acceso cambió'), findsOneWidget);
    expect(
      transport.requests.where(
        (r) => r.method == 'POST' && r.uri.path.contains('/actions/'),
      ),
      isEmpty,
    );
    expect(tester.takeException(), isNull);
  });
  testWidgets(
    'changed invoice product applies only original catalog defaults',
    (tester) async {
      await documentSize(tester, width: 390);
      final source = actionTransport('hospital_mia');
      final transport = qa.InvoiceTransport(
            'hospital_mia',
            responseOverride: (request) {
              if (request.uri.path.endsWith('/actions/edit/options/')) {
                return base.jsonResponse(
                  source.page([
                    for (final id in [7, 8])
                      {
                        'id': id,
                        'label': id == 7 ? 'Mismo producto' : 'Otro producto',
                        'details': {
                          'precio': id == 7 ? '115.00' : '250.00',
                          'impuesto': {
                            'id': id == 7 ? 1 : 2,
                            'label': id == 7
                                ? 'ISV sintético'
                                : 'Exento sintético',
                          },
                        },
                      },
                  ]),
                );
              }
              return source.responseOverride?.call(request);
            },
          ),
          session = await widgetInvoiceSession(tester, transport);
      await pumpWorkflowRoute(
        tester,
        ClinicalFormScreen(
          session: session,
          resource: ClinicalFormResource.invoiceAction,
          id: '11',
          invoiceActionScope: const ClinicalInvoiceActionScope(
            invoiceId: '11',
            action: 'edit',
          ),
        ),
      );
      await revealForm(tester, find.text('Editar línea'));
      await tester.tap(find.text('Editar línea'));
      await tester.pumpAndSettle();
      Finder input(String name) => find.byWidgetPredicate(
        (w) => w is TextField && w.decoration?.labelText == '$name *',
      );
      await revealForm(tester, input('precio_unitario'));
      await tester.enterText(input('precio_unitario'), '90.00');
      await revealForm(tester, input('cantidad'));
      await tester.enterText(input('cantidad'), '2.50');
      Future<void> choose(String label) async {
        await revealForm(tester, find.text('Buscar producto'));
        await tester.tap(find.text('Buscar producto'));
        await tester.pumpAndSettle();
        await tester.tap(find.text(label).last);
        await tester.pumpAndSettle();
      }

      await choose('Mismo producto');
      expect(
        tester.widget<TextField>(input('precio_unitario')).controller!.text,
        '90.00',
      );
      await choose('Otro producto');
      expect(
        tester.widget<TextField>(input('precio_unitario')).controller!.text,
        '250.00',
      );
      expect(
        tester.widget<TextField>(input('cantidad')).controller!.text,
        '2.50',
      );
      expect(find.text('Exento sintético'), findsOneWidget);
      await revealForm(tester, input('cantidad'));
      await tester.enterText(input('cantidad'), '');
      await choose('Mismo producto');
      expect(
        tester.widget<TextField>(input('cantidad')).controller!.text,
        '1.00',
      );
      expect(
        tester.widget<TextField>(input('precio_unitario')).controller!.text,
        '115.00',
      );
      expect(find.text('Nota íntegra sintética'), findsOneWidget);
      expect(tester.takeException(), isNull);
    },
  );
  testWidgets('POS send-only success sends without invoice read or print', (
    tester,
  ) async {
    await documentSize(tester, width: 390);
    final source = actionTransport(
      'hospital_mia',
      postResponse: base.jsonResponse({
        'ok': true,
        'company': base.testCompany('hospital_mia'),
        'data': {
          'id': 11,
          'status': 'sent',
          'sent': true,
          'retry_allowed': false,
        },
      }),
    );
    final transport = qa.InvoiceTransport(
          'hospital_mia',
          responseOverride: (request) {
            if (request.uri.path.endsWith('/bootstrap/')) {
              return base.jsonResponse({
                ...base.testBootstrap('hospital_mia'),
                'capabilities': {
                  'invoice_create': true,
                  'invoice_send': true,
                  'invoice_product_create': true,
                  'workspace_operations_invoices': true,
                  'workspace_operations_invoice_products': true,
                  'invoices_read': false,
                  'invoice_print': false,
                },
              });
            }
            if (request.uri.path.contains('/actions/')) {
              return source.responseOverride?.call(request);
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
    expect(find.text('Abrir PDF'), findsNothing);
    await revealForm(
      tester,
      find.byKey(const Key('invoice-created-send-whatsapp')),
    );
    await tester.tap(find.byKey(const Key('invoice-created-send-whatsapp')));
    await tester.pumpAndSettle();
    await revealForm(
      tester,
      find.byKey(const ValueKey('native-field-confirm')),
    );
    await tester.tap(find.byType(SwitchListTile));
    await tester.pumpAndSettle();
    await revealForm(tester, find.byKey(const Key('native-form-submit')));
    await tester.tap(find.byKey(const Key('native-form-submit')));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Confirmar acción').last);
    await tester.pumpAndSettle();
    await revealForm(tester, find.byKey(const Key('invoice-delivery-ack')));
    await tester.tap(find.byKey(const Key('invoice-delivery-ack')));
    await tester.pumpAndSettle();
    await revealForm(
      tester,
      find.byKey(const Key('invoice-created-send-whatsapp')),
    );
    expect(
      tester
          .widget<OutlinedButton>(
            find.byKey(const Key('invoice-created-send-whatsapp')),
          )
          .onPressed,
      isNull,
    );
    expect(find.text('Envío aceptado por WhatsApp'), findsOneWidget);
    expect(
      transport.requests.where(
        (r) =>
            r.method == 'GET' &&
            RegExp(r'/invoices/(?:[0-9]+/)?$').hasMatch(r.uri.path),
      ),
      isEmpty,
    );
    expect(tester.takeException(), isNull);
  });
  testWidgets('ledger receipt uses the same private native bridge', (
    tester,
  ) async {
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
    final transport = actionTransport('serviciosmedicos'),
        session = await widgetInvoiceSession(tester, transport);
    await pumpWorkflowRoute(
      tester,
      ClinicalInvoiceDetailScreen(session: session, id: '11'),
    );
    await revealForm(tester, find.text('Cobros registrados · 1'));
    await tester.tap(find.text('Cobros registrados · 1'));
    await tester.pumpAndSettle();
    await revealForm(tester, find.text('Ver recibo'));
    await tester.tap(find.text('Ver recibo'));
    await tester.pumpAndSettle();
    expect(calls.where((c) => c.method == 'view').length, 1);
    expect(calls.where((c) => c.method == 'share'), isEmpty);
    expect(tester.takeException(), isNull);
  });
}
