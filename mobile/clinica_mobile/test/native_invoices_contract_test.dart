// Synthetic local transport only. Never calls a live service or sends a message.
import 'dart:async';
import 'dart:convert';

import 'package:clinica_mobile/src/clinical_api.dart';
import 'package:clinica_mobile/src/clinical_invoice_models.dart';
import 'package:clinica_mobile/src/clinical_invoice_state.dart';
import 'package:clinica_mobile/src/clinical_state.dart';
import 'package:clinica_mobile/src/models.dart';
import 'package:flutter_test/flutter_test.dart';

import 'native_api_client_test.dart' as base;

Map<String, dynamic> invoiceField(
  String name,
  String type, {
  Object? value,
  bool required = true,
  List<Map<String, Object?>> choices = const [],
}) => {
  'name': name,
  'label': name,
  'type': type,
  'required': required,
  'value':
      value ??
      (type == 'boolean'
          ? false
          : type == 'relation'
          ? null
          : ''),
  'read_only': false,
  'choices': choices,
  if (type == 'relation') 'lookup': {'field': name},
};
Map<String, dynamic> invoiceFormData({
  String revision = 'a',
  bool auxiliary = false,
}) => {
  'schema_version': 1,
  'resource_id': null,
  'revision': revision * 64,
  'submission_key': 'b' * 32,
  'title': auxiliary ? 'Nuevo producto o servicio' : 'Facturación rápida',
  'help_text': '',
  'scope': <String, Object?>{
    'family': 'operations',
    'feature': auxiliary ? 'invoice_products' : 'invoices',
    'action': 'create',
    'record_id': null,
    'patient_id': null,
  },
  'sections': [
    {
      'title': auxiliary ? 'Producto' : 'Pago',
      'fields': auxiliary
          ? [
              invoiceField('nombre', 'text'),
              invoiceField('codigo', 'text', required: false),
              invoiceField(
                'tipo_item',
                'choice',
                value: 'producto',
                choices: [
                  {'value': 'producto', 'label': 'Producto'},
                  {'value': 'servicio', 'label': 'Servicio'},
                ],
              ),
              invoiceField('precio', 'decimal'),
              invoiceField('impuesto_id', 'relation'),
              invoiceField('controla_inventario', 'boolean'),
              invoiceField('lote_inicial', 'text', required: false),
              invoiceField('vencimiento_lote', 'date', required: false),
              invoiceField('warehouse_1', 'decimal', required: false),
              invoiceField('descripcion', 'textarea', required: false),
            ]
          : [
              invoiceField('client_ref', 'relation'),
              invoiceField('fecha', 'date', value: '2026-12-10'),
              invoiceField(
                'metodo',
                'choice',
                value: 'efectivo',
                choices: [
                  {'value': 'efectivo', 'label': 'Efectivo'},
                  {'value': 'transferencia', 'label': 'Transferencia'},
                ],
              ),
              invoiceField('cuenta_financiera', 'relation'),
              invoiceField('referencia', 'text', required: false),
            ],
    },
  ],
  if (!auxiliary)
    'invoice': {
      'lines': [],
      'max_lines': 100,
      'prices_include_tax': true,
      'can_create_product': true,
      'client_lookup': true,
      'line_fields': [
        invoiceField('producto_id', 'relation'),
        invoiceField('cantidad', 'decimal'),
        invoiceField('precio_unitario', 'decimal'),
        invoiceField('comentario', 'textarea', required: false),
      ],
    },
};
Map<String, dynamic> invoiceProductData([int id = 7]) => {
  'id': id,
  'label': id == 7 ? 'Servicio sintético' : 'Nuevo producto sintético',
  'details': {
    'codigo': 'SYN-$id',
    'tipo_item': 'servicio',
    'precio': '115.00',
    'impuesto': '15.00',
    'impuesto_id': 1,
  },
};
Map<String, dynamic> invoiceSummaryData() => {
  'id': 11,
  'title': '000-001-01-00001234',
  'subtitle': 'Paciente sintético',
  'number': '000-001-01-00001234',
  'number_last4': '1234',
  'client_name': 'Paciente sintético',
  'total': '115.00',
  'currency': 'HNL',
  'date': '2026-12-10',
  'state': 'emitida',
  'state_label': 'Emitida',
  'can_edit': false,
  'can_open_detail': true,
  'can_document': true,
};

class InvoiceTransport implements ClinicalTransport {
  InvoiceTransport(this.company, {this.responseOverride});
  final String company;
  final FutureOr<ClinicalResponse?> Function(ClinicalRequest)? responseOverride;
  final requests = <ClinicalRequest>[];
  int formLoads = 0;
  bool schemaChanged = false;
  Map<String, dynamic> envelope(Map<String, dynamic> data) => {
    'ok': true,
    'company': base.testCompany(company),
    'data': data,
  };
  Map<String, dynamic> page(
    List<Object?> items, {
    int number = 1,
    int? total,
  }) => {
    ...envelope({'items': items}),
    'meta': {
      'page': number,
      'page_size': 25,
      'total': total ?? items.length,
      'has_more': false,
      'next_page': null,
    },
  };
  @override
  Future<ClinicalResponse> send(ClinicalRequest request) async {
    requests.add(request);
    final custom = await responseOverride?.call(request);
    if (custom != null) return custom;
    final path = request.uri.path;
    if (path.endsWith('/auth/login/')) {
      return base.jsonResponse(base.testLogin(company));
    }
    if (path.endsWith('/auth/logout/')) return base.jsonResponse({'ok': true});
    if (path.endsWith('/bootstrap/')) {
      return base.jsonResponse({
        ...base.testBootstrap(company),
        'capabilities': {
          'patients_list': false,
          'patient_detail': false,
          'agenda_read': false,
          'invoices_read': true,
          'invoice_create': true,
          'invoice_product_create': true,
          'invoice_print': true,
          'workspace_operations_invoices': true,
          'workspace_operations_invoice_products': true,
        },
      });
    }
    if (path.endsWith('/workspace/')) {
      return base.jsonResponse(envelope({'modules': []}));
    }
    if (path.endsWith('/invoice_products/form/')) {
      return base.jsonResponse(envelope(invoiceFormData(auxiliary: true)));
    }
    if (path.endsWith('/invoices/form/')) {
      formLoads++;
      final data = invoiceFormData(revision: formLoads == 1 ? 'a' : 'c');
      if (schemaChanged && formLoads > 1) {
        data['invoice']['can_create_product'] = false;
      }
      return base.jsonResponse(envelope(data));
    }
    if (path.endsWith('/options/')) {
      final field = request.uri.queryParameters['field'];
      final rows = field == 'client_ref'
          ? [
              {
                'id': 5,
                'kind': 'patient',
                'label': 'Paciente sintético',
                'details': {'rtn': '0801-SYN', 'telefono': '00000000'},
              },
            ]
          : field == 'producto_id'
          ? [invoiceProductData()]
          : field == 'impuesto_id'
          ? [
              {'id': 1, 'label': 'ISV 15%'},
            ]
          : [
              {
                'id': 1,
                'label': 'Caja sintética',
                'details': {'tipo': 'caja'},
              },
              {
                'id': 2,
                'label': 'Banco sintético',
                'details': {'tipo': 'banco'},
              },
            ];
      return base.jsonResponse(page(rows));
    }
    if (request.method == 'POST' && path.endsWith('/invoice_products/')) {
      return base.jsonResponse(
        envelope({'id': 8, 'saved': true, 'product': invoiceProductData(8)}),
      );
    }
    if (request.method == 'POST' && path.endsWith('/invoices/')) {
      return base.jsonResponse(envelope({'id': 11, 'saved': true}));
    }
    if (path.endsWith('/invoices/')) {
      return base.jsonResponse({
        ...page([invoiceSummaryData()]),
        'data': {
          'title': 'Facturas',
          'can_create': true,
          'items': [invoiceSummaryData()],
        },
      });
    }
    if (path.endsWith('/invoices/11/')) {
      return base.jsonResponse(
        envelope({
          'id': 11,
          'title': 'Factura sintética',
          'can_edit': false,
          'can_document': true,
          'can_share': true,
          'invoice': {
            ...invoiceSummaryData(),
            'lines': [],
            'can_ticket': false,
          },
          'sections': [
            {
              'title': 'Cliente',
              'fields': [
                {'label': 'Nombre', 'value': 'Paciente sintético'},
              ],
            },
            {
              'title': 'Productos y servicios',
              'fields': [
                {
                  'label': 'Servicio sintético',
                  'value': 'Cantidad 1.00 · Total L. 115.00\nNota sintética',
                },
              ],
            },
            {
              'title': 'Historial de cambios',
              'fields': [
                {
                  'label': 'Emisión',
                  'value': 'Registro de auditoría sintético',
                },
              ],
            },
          ],
        }),
      );
    }
    if (path.endsWith('/invoices/11/document/')) {
      return ClinicalResponse(200, {
        'content-type': 'application/pdf',
        'x-clinica-company': company,
        'content-disposition': 'attachment; filename="factura-11.pdf"',
      }, utf8.encode('%PDF-synthetic\n%%EOF'));
    }
    throw StateError('Unexpected synthetic invoice route');
  }
}

Future<ClinicalSessionController> invoiceSession(
  InvoiceTransport transport,
) async {
  final session = ClinicalSessionController(
    ClinicalApiClient(
      config: ClinicalApiConfig.parse(
        'https://clinic.example.test',
        enabled: true,
      ),
      transport: transport,
      vault: base.MemoryDeviceVault(),
      now: () => base.testNow,
    ),
  )..selectedCompany = transport.company;
  await session.login(username: 'synthetic', password: 'synthetic');
  return session;
}

Future<ClinicalInvoiceController> draft(InvoiceTransport transport) async {
  final session = await invoiceSession(transport);
  addTearDown(session.dispose);
  final state = ClinicalInvoiceController(session);
  addTearDown(state.dispose);
  await state.load();
  state.selectClient(
    (await session.api.invoiceClients('Paciente')).items.first,
  );
  state.add((await session.api.invoiceProducts('Servicio')).items.first);
  return state;
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  for (final code in ['form_expired', 'revision_conflict']) {
    test(
      'explicit $code renewal preserves complete draft and never autoPOSTs',
      () async {
        var attempts = 0;
        final transport = InvoiceTransport(
              'hospital_mia',
              responseOverride: (request) {
                if (request.method == 'POST' &&
                    request.uri.path.endsWith('/invoices/') &&
                    attempts++ == 0) {
                  return base.jsonResponse({'ok': false, 'code': code}, 409);
                }
                return null;
              },
            ),
            state = await draft(transport);
        final line = state.lines.single;
        line.note = 'Nota conservada';
        line.quantity = '2.25';
        line.price = '90.00';
        state.reference = 'Referencia conservada';
        state.date = '2026-12-09';
        state.changeMethod('transferencia');
        expect(await state.save(), false);
        expect(state.needsReload, true);
        expect(state.ambiguous, false);
        expect(await state.save(), false);
        expect(transport.formLoads, 1);
        expect(await state.renew(), true);
        expect(transport.formLoads, 2);
        expect(identical(state.lines.single, line), true);
        expect(line.note, 'Nota conservada');
        expect(line.quantity, '2.25');
        expect(line.price, '90.00');
        expect(state.reference, 'Referencia conservada');
        expect(state.date, '2026-12-09');
        expect(state.accountId, '2');
        expect(state.client!.kind, 'patient');
        expect(state.definition!.form.revision, 'c' * 64);
        expect(
          transport.requests
              .where(
                (r) => r.method == 'POST' && r.uri.path.endsWith('/invoices/'),
              )
              .length,
          1,
        );
        expect(await state.save(), true);
      },
    );
  }
  test('unknown save cannot renew or load a new grant', () async {
    final transport = InvoiceTransport(
          'hospital_mia',
          responseOverride: (r) {
            if (r.method == 'POST' && r.uri.path.endsWith('/invoices/')) {
              throw const ClinicalFailure('network_unavailable');
            }
            return null;
          },
        ),
        state = await draft(transport);
    expect(await state.save(), false);
    expect(await state.renew(), false);
    await state.load();
    expect(transport.formLoads, 1);
    expect(state.lines.length, 1);
  });
  test('recent products stay session RAM only and do not require broader catalog privileges', () async {
    final transport = InvoiceTransport('medical_spa'),
        state = await draft(transport);
    final before = transport.requests.length;
    state.category = 'recientes';
    await state.searchProducts('');
    expect(state.products.single.id, '7');
    expect(transport.requests.length, before);
    state.session.suspend();
    expect(state.recentProducts, isEmpty);
    expect(state.recentIds, isEmpty);
  });
  for (final company in clinicCompanies) {
    test(
      'invoice typed contracts and original decimal strings ${company.slug}',
      () async {
        final transport = InvoiceTransport(company.slug),
            state = await draft(transport);
        expect(state.definition!.maxLines, 100);
        expect(state.date, '2026-12-10');
        expect(state.accountId, '1');
        state.changeMethod('transferencia');
        expect(state.accountId, '2');
        state.lines.first.quantity = '1.25';
        state.lines.first.price = '115.00';
        state.lines.first.note = 'Nota sintética completa';
        state.reference = 'Referencia sintética';
        expect(await state.save(), true);
        final request = transport.requests.singleWhere(
          (r) => r.method == 'POST' && r.uri.path.endsWith('/invoices/'),
        );
        final body = jsonDecode(request.body!) as Map;
        expect(body.keys.toSet(), {'fields', 'revision', 'submission_key'});
        expect(body['fields']['client_ref'], {'kind': 'patient', 'id': 5});
        expect(body['fields']['lines'].single, {
          'producto_id': '7',
          'cantidad': '1.25',
          'precio_unitario': '115.00',
          'comentario': 'Nota sintética completa',
        });
        expect(request.uri.queryParameters['action'], 'create');
        expect(state.savedId, '11');
        expect(await state.save(), false);
        final page = await state.session.api.invoices(query: 'Paciente');
        expect(page.items.single.shortNumber, '1234');
        final detail = await state.session.api.invoice('11');
        expect(detail.canTicket, false);
        expect(detail.sections.length, 3);
        expect(
          transport.requests.any((r) => r.uri.path.contains('whatsapp')),
          false,
        );
      },
    );
  }
  test('confirmed auxiliary renews grant preserving client lines notes payment reference', () async {
    final transport = InvoiceTransport('hospital_mia'),
        state = await draft(transport);
    final line = state.lines.first;
    line.note = 'Conservar nota';
    line.price = '95.00';
    state.reference = 'Referencia original';
    state.changeMethod('transferencia');
    expect(
      await state.rebaseAfterProduct(
        const ClinicalInvoiceProduct(
          '8',
          'Auxiliar',
          'AUX',
          'producto',
          '10.00',
          '0.00',
        ),
      ),
      true,
    );
    expect(identical(state.lines.first, line), true);
    expect(state.lines.first.note, 'Conservar nota');
    expect(state.lines.first.price, '95.00');
    expect(state.client!.kind, 'patient');
    expect(state.reference, 'Referencia original');
    expect(state.accountId, '2');
    expect(state.definition!.form.revision, 'c' * 64);
    expect(state.lines.length, 2);
  });
  test('changed auxiliary schema keeps draft and blocks submission', () async {
    final transport = InvoiceTransport('hospital_mia')..schemaChanged = true,
        state = await draft(transport);
    expect(
      await state.rebaseAfterProduct(
        const ClinicalInvoiceProduct(
          '8',
          'Auxiliar',
          'AUX',
          'producto',
          '10.00',
          '0.00',
        ),
      ),
      false,
    );
    expect(state.needsReload, true);
    expect(state.lines.length, 2);
    expect(await state.save(), false);
    expect(
      transport.requests.where(
        (r) => r.method == 'POST' && r.uri.path.endsWith('/invoices/'),
      ),
      isEmpty,
    );
  });
  test('unknown save blocks retry and keeps complete draft', () async {
    final transport = InvoiceTransport(
          'hospital_mia',
          responseOverride: (r) {
            if (r.method == 'POST' && r.uri.path.endsWith('/invoices/')) {
              throw const ClinicalFailure('network_unavailable');
            }
            return null;
          },
        ),
        state = await draft(transport);
    state.lines.first.note = 'Nota no perdida';
    expect(await state.save(), false);
    expect(state.ambiguous, true);
    expect(state.lines.first.note, 'Nota no perdida');
    expect(state.session.saveWarning, isNotNull);
    expect(await state.save(), false);
    expect(
      transport.requests
          .where((r) => r.method == 'POST' && r.uri.path.endsWith('/invoices/'))
          .length,
      1,
    );
  });
  test(
    'validation preserves draft and permits explicit corrected submit',
    () async {
      var attempts = 0;
      final transport = InvoiceTransport(
            'hospital_mia',
            responseOverride: (r) {
              if (r.method == 'POST' &&
                  r.uri.path.endsWith('/invoices/') &&
                  attempts++ == 0) {
                return base.jsonResponse({
                  'ok': false,
                  'code': 'validation_error',
                  'field_errors': {
                    'fecha': ['Fecha no autorizada'],
                  },
                  'non_field_errors': [],
                }, 422);
              }
              return null;
            },
          ),
          state = await draft(transport);
      expect(await state.save(), false);
      expect(state.ambiguous, false);
      expect(state.lines.length, 1);
      expect(state.fieldErrors['fecha'], ['Fecha no autorizada']);
      expect(await state.save(), true);
    },
  );
  test(
    'session suspension clears all RAM and rejects late client response',
    () async {
      final pending = Completer<ClinicalResponse>();
      final transport = InvoiceTransport(
            'hospital_mia',
            responseOverride: (r) {
              if (r.uri.path.endsWith('/options/') &&
                  r.uri.queryParameters['q'] == 'Demorado') {
                return pending.future;
              }
              return null;
            },
          ),
          state = await draft(transport);
      state.reference = 'Privado';
      final search = state.searchClients('Demorado');
      state.session.suspend();
      pending.complete(
        base.jsonResponse(
          transport.page([
            {
              'id': 9,
              'kind': 'client',
              'label': 'Respuesta tardía',
              'details': {'rtn': '', 'telefono': ''},
            },
          ]),
        ),
      );
      await search;
      expect(state.current, false);
      expect(state.definition, isNull);
      expect(state.client, isNull);
      expect(state.lines, isEmpty);
      expect(state.clients, isEmpty);
      expect(state.reference, isEmpty);
      expect(state.recentIds, isEmpty);
    },
  );
  test('newer search discards late previous results', () async {
    final pending = Completer<ClinicalResponse>();
    final transport = InvoiceTransport(
          'hospital_mia',
          responseOverride: (r) {
            if (r.uri.queryParameters['q'] == 'Demorado') return pending.future;
            return null;
          },
        ),
        state = await draft(transport);
    final first = state.searchClients('Demorado');
    state.clientTextChanged('Nuevo');
    await state.searchClients('Nuevo');
    pending.complete(
      base.jsonResponse(
        transport.page([
          {
            'id': 9,
            'kind': 'client',
            'label': 'Viejo',
            'details': {'rtn': '', 'telefono': ''},
          },
        ]),
      ),
    );
    await first;
    expect(state.clients.single.name, 'Paciente sintético');
  });
  for (final mutation in ['last4', 'money', 'company', 'scope', 'clientkind']) {
    test('rejects altered $mutation contract', () async {
      final transport = InvoiceTransport(
        'hospital_mia',
        responseOverride: (r) {
          if (mutation == 'scope' && r.uri.path.endsWith('/invoices/form/')) {
            final data = invoiceFormData();
            data['scope']['patient_id'] = 9;
            return base.jsonResponse({
              'ok': true,
              'company': base.testCompany(),
              'data': data,
            });
          }
          if (mutation == 'clientkind' &&
              r.uri.queryParameters['field'] == 'client_ref') {
            return base.jsonResponse({
              'ok': true,
              'company': base.testCompany(),
              'data': {
                'items': [
                  {
                    'id': 5,
                    'kind': 'unknown',
                    'label': 'Inválido',
                    'details': {'rtn': '', 'telefono': ''},
                  },
                ],
              },
              'meta': {
                'page': 1,
                'page_size': 25,
                'total': 1,
                'has_more': false,
                'next_page': null,
              },
            });
          }
          if (r.uri.path.endsWith('/invoices/') && r.method == 'GET') {
            final row = invoiceSummaryData();
            if (mutation == 'last4') row['number_last4'] = '9999';
            if (mutation == 'money') row['total'] = 115.0;
            return base.jsonResponse({
              'ok': true,
              'company': base.testCompany(
                mutation == 'company' ? 'medical_spa' : 'hospital_mia',
              ),
              'data': {
                'items': [row],
              },
              'meta': {
                'page': 1,
                'page_size': 25,
                'total': 1,
                'has_more': false,
                'next_page': null,
              },
            });
          }
          return null;
        },
      );
      final session = await invoiceSession(transport);
      addTearDown(session.dispose);
      expect(
        mutation == 'scope'
            ? session.api.invoiceForm()
            : mutation == 'clientkind'
            ? session.api.invoiceClients('Inválido')
            : session.api.invoices(),
        throwsA(
          isA<ClinicalFailure>().having(
            (e) => e.code,
            'code',
            'invalid_response',
          ),
        ),
      );
    });
  }
}
