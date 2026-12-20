// Fabricated private HTTP responses only. No sockets or provider operations.
import 'dart:async';
import 'dart:convert';

import 'package:clinica_mobile/src/clinical_api.dart';
import 'package:clinica_mobile/src/clinical_delivery_models.dart';
import 'package:clinica_mobile/src/clinical_delivery_state.dart';
import 'package:clinica_mobile/src/clinical_form_models.dart';
import 'package:clinica_mobile/src/clinical_registration_state.dart';
import 'package:clinica_mobile/src/clinical_state.dart';
import 'package:clinica_mobile/src/models.dart';
import 'package:clinica_mobile/src/screens/clinical_delivery_screen.dart';
import 'package:clinica_mobile/src/screens/clinical_delivery_composer_screen.dart';
import 'package:clinica_mobile/src/screens/clinical_form_screen.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'native_api_client_test.dart' as base;
import 'native_workflow_widgets_test.dart' show revealForm;

String get transientUrl =>
    'https://clinic.example.test/formularios/clinica/${'P' * 43}/';

ClinicalDeliveryScope deliveryScope(
  String kind, {
  String channel = 'whatsapp',
}) => ClinicalDeliveryScope(
  kind: kind,
  patientId: '5',
  channel: channel,
  recordId: kind == 'manuals' ? null : '11',
  manualIds: kind == 'manuals' ? const ['7', '8'] : const [],
);

List<Map<String, dynamic>> deliveryDocuments(ClinicalDeliveryScope scope) => [
  if (scope.kind == 'recipe') {'key': 'recipe:11', 'label': 'Receta médica'},
  if (scope.kind == 'recipe' || scope.kind == 'manuals')
    for (final id in scope.kind == 'manuals' ? scope.manualIds : ['7'])
      {
        'key': 'manual:$id',
        'label': 'Manual de cuidados y recomendaciones $id',
      },
  if (scope.kind == 'expense')
    {'key': 'expense:11:pdf', 'label': 'Gasto adicional sintético.pdf'},
  if (scope.kind == 'preconsultation')
    {'key': 'preconsultation:11', 'label': 'Formulario de historia clínica'},
];

Map<String, dynamic> deliveryFormData(
  ClinicalDeliveryScope scope, {
  bool preview = false,
  String? target,
}) => {
  'schema_version': 1,
  'title': 'Revisar envío clínico',
  'scope': scope.toJson(),
  'revision': (preview ? 'c' : 'a') * 64,
  'submission_key': 'b' * 32,
  'patient': {'id': 5, 'name': 'Paciente sintético autorizado'},
  'recipient': {
    'display':
        target ??
        (scope.channel == 'correo' ? 'paciente@example.test' : '+504 00000000'),
    'masked': false,
  },
  'documents': deliveryDocuments(scope),
  'recipient_fields': [
    if (scope.kind == 'expense')
      {
        'name': scope.channel == 'correo' ? 'email' : 'telefono',
        'type': scope.channel == 'correo' ? 'email' : 'phone',
        'label': scope.channel == 'correo'
            ? 'Correo del paciente'
            : 'Teléfono del paciente',
        'value': scope.channel == 'correo'
            ? 'paciente@example.test'
            : '00000000',
        'required': false,
      },
  ],
  'transient_required_fields': scope.kind == 'preconsultation'
      ? ['enlace_publico']
      : [],
  'requires_preview': scope.kind == 'expense' && !preview,
  'warning': 'Revisá el destinatario. No se repetirá automáticamente.',
  'submit_label': scope.channel == 'whatsapp_manual'
      ? 'Preparar mensaje'
      : 'Enviar',
  'submit_confirmation': {
    'title': 'Confirmar envío clínico',
    'message': 'Confirmá el canal, destinatario y documentos.',
    'confirm_label': 'Confirmar',
  },
  'status': 'ready',
  'retry_allowed': false,
};

Map<String, dynamic> deliveryReceiptData(
  ClinicalDeliveryScope scope,
  String status, {
  bool includeText = true,
}) {
  final docs = deliveryDocuments(scope);
  return {
    'scope': scope.toJson(),
    'status': status,
    'sent': status == 'sent',
    'accepted_count': status == 'sent'
        ? docs.length
        : status == 'partial'
        ? 1
        : 0,
    'retry_allowed': false,
    'items': [
      for (var i = 0; i < docs.length; i++)
        {
          'key': docs[i]['key'],
          'status': status == 'sent'
              ? 'sent'
              : status == 'prepared'
              ? 'prepared'
              : status == 'partial' && i == 0
              ? 'sent'
              : i == (status == 'partial' ? 1 : 0)
              ? 'unknown'
              : 'not_attempted',
        },
    ],
    if (status == 'prepared' && includeText)
      'prepared_text': 'Texto firmado sintético para copiar; no enviado.',
  };
}

class ClinicalDeliveryTransport implements ClinicalTransport {
  ClinicalDeliveryTransport(this.company);
  final String company;
  final requests = <ClinicalRequest>[];
  bool unknown = false, readonly = false, paged = false;
  String status = 'sent';
  Future<ClinicalResponse>? delayedPost;
  void Function(Map<String, dynamic>)? alterForm, alterReceipt;
  final sentScopes = <String>{};
  Map<String, dynamic> envelope(Map<String, dynamic> data) => {
    'ok': true,
    'company': base.testCompany(company),
    'data': data,
  };
  Map<String, dynamic> page(
    Map<String, dynamic> data, {
    int page = 1,
    bool more = false,
  }) => {
    ...envelope(data),
    'meta': {
      'page': page,
      'page_size': 25,
      'total': more ? 26 : 1,
      'has_more': more,
      'next_page': more ? page + 1 : null,
    },
  };
  int get sends => requests
      .where(
        (r) =>
            r.method == 'POST' &&
            RegExp(
              r'/delivery/(?:recipe|manuals|expense|preconsultation)/(?:whatsapp|correo|whatsapp_manual)/$',
            ).hasMatch(r.uri.path),
      )
      .length;
  @override
  Future<ClinicalResponse> send(ClinicalRequest request) async {
    requests.add(request);
    final path = request.uri.path, query = request.uri.queryParameters;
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
          for (final kind in clinicalDeliveryKinds)
            clinicalDeliveryCapability(kind): !readonly,
          'clinical_delivery_manuals_history': true,
          'workspace_clinical_preconsultations': true,
        },
      });
    }
    if (path.endsWith('/context/')) {
      return base.jsonResponse(
        envelope({'kind': 'expense', 'patient_id': 5, 'record_id': 11}),
      );
    }
    if (path.endsWith('/history/')) {
      return base.jsonResponse(
        page({
          'items': [
            {
              'id': 1,
              'date': '2026-12-10T12:00:00Z',
              'channel': 'whatsapp_manual',
              'state': 'preparado',
              'documents': [
                {'key': 'manual:7', 'label': 'Cuidados'},
              ],
            },
          ],
        }),
      );
    }
    if (path.endsWith('/channels/')) {
      return base.jsonResponse(
        envelope({
          'channels': [
            {'value': 'whatsapp', 'label': 'WhatsApp automático'},
            if (!path.contains('/preconsultation/'))
              {'value': 'correo', 'label': 'Correo electrónico'},
            if (path.contains('/manuals/'))
              {'value': 'whatsapp_manual', 'label': 'WhatsApp con enlaces'},
          ],
        }),
      );
    }
    if (path.contains('/delivery/') && path.endsWith('/options/')) {
      final kind = path.split('/delivery/')[1].split('/').first;
      final field = query['field']!, number = int.parse(query['page']!);
      return base.jsonResponse(
        page(
          {
            'kind': kind,
            'field': field,
            'items': [
              {
                'id': field == 'patient'
                    ? 5
                    : number == 1
                    ? 7
                    : 8,
                'label': field == 'patient'
                    ? 'Paciente autorizado'
                    : 'Manual $number',
              },
            ],
          },
          page: number,
          more: paged && number == 1,
        ),
      );
    }
    if (path.contains('/workspace/clinical/preconsultations/')) {
      final scope = {
        'family': 'clinical',
        'feature': 'preconsultations',
        'action': 'create',
        'patient_id': 5,
        'record_id': null,
      };
      if (path.endsWith('/form/')) {
        return base.jsonResponse(
          envelope({
            'schema_version': 1,
            'resource_id': null,
            'revision': 'a' * 64,
            'submission_key': 'b' * 32,
            'scope': scope,
            'title': 'Generar preconsulta',
            'sections': [
              {'title': 'Paciente', 'fields': []},
            ],
          }),
        );
      }
      return base.jsonResponse(
        envelope({
          'id': 11,
          'saved': true,
          'generated': true,
          'token_available': true,
          'url': transientUrl,
          'expires_at': '2026-12-17T12:00:00Z',
        }),
      );
    }
    if (!path.contains('/delivery/')) {
      throw StateError('Unexpected fabricated route');
    }
    final bits = path.split('/delivery/')[1].split('/');
    final kind = bits[0], channel = bits[1];
    final scope = ClinicalDeliveryScope(
      kind: kind,
      patientId: query['patient_id']!,
      recordId: query['record_id'],
      manualIds: query['manual_ids']?.split(',') ?? [],
      channel: channel,
    );
    final identity = '$kind/$channel';
    if (path.endsWith('/form/') || path.endsWith('/preview/')) {
      if (sentScopes.contains(identity)) {
        return base.jsonResponse({
          'ok': false,
          'code': status == 'sent' ? 'delivery_sent' : 'delivery_unknown',
        }, 409);
      }
      String? target;
      if (path.endsWith('/preview/')) {
        final fields = jsonDecode(request.body!)['fields'] as Map;
        target = '${fields.values.single}';
      }
      final value = deliveryFormData(
        scope,
        preview: path.endsWith('/preview/'),
        target: target,
      );
      alterForm?.call(value);
      return base.jsonResponse(envelope(value));
    }
    if (request.method == 'POST') {
      if (delayedPost != null) return delayedPost!;
      sentScopes.add(identity);
      if (unknown) throw const ClinicalFailure('network_unavailable');
    }
    final value = deliveryReceiptData(
      scope,
      channel == 'whatsapp_manual' ? 'prepared' : status,
      includeText: request.method == 'POST',
    );
    alterReceipt?.call(value);
    return base.jsonResponse(envelope(value));
  }
}

Future<ClinicalSessionController> deliverySession(
  ClinicalDeliveryTransport transport,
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

class DeliveryClipboard implements RegistrationClipboard {
  final values = <String>[];
  @override
  Future<void> copy(String value) async {
    values.add(value);
  }
}

Future<void> pumpDelivery(
  WidgetTester tester,
  Widget child, {
  double width = 390,
}) async {
  tester.view.physicalSize = Size(width, 900);
  tester.view.devicePixelRatio = 1;
  addTearDown(tester.view.resetPhysicalSize);
  addTearDown(tester.view.resetDevicePixelRatio);
  await tester.pumpWidget(
    MaterialApp(
      builder: (context, child) => MediaQuery(
        data: MediaQuery.of(context)
            .copyWith(textScaler: TextScaler.linear(width == 320 ? 2 : 1)),
        child: child!,
      ),
      home: Scaffold(body: child),
    ),
  );
  await tester.pumpAndSettle();
}

Future<void> tapDelivery(WidgetTester tester, Key key) async {
  if (find.byKey(key).evaluate().isEmpty) {
    await revealForm(tester, find.byKey(key));
  }
  await tester.ensureVisible(find.byKey(key));
  await tester.pumpAndSettle();
  await tester.tap(find.byKey(key));
  await tester.pumpAndSettle();
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  for (final company in clinicCompanies) {
    test(
      '${company.slug} exact four delivery contracts and independent history',
      () async {
        final transport = ClinicalDeliveryTransport(company.slug),
            session = await deliverySession(transport);
        addTearDown(session.dispose);
        for (final kind in clinicalDeliveryKinds) {
          final scope = deliveryScope(kind);
          var form = await session.api.deliveryForm(scope);
          final values = {
            for (final field in form.recipientFields) field.name: field.value,
          };
          if (kind == 'expense') {
            form = await session.api.previewClinicalDelivery(scope, values);
          }
          final result = await session.api.sendClinicalDelivery(
            form,
            recipientValues: values,
            preconsultationUrl: kind == 'preconsultation' ? transientUrl : null,
          );
          expect(result.status, 'sent');
          final post = transport.requests.last;
          expect(post.timeout, const Duration(seconds: 90));
          final body = jsonDecode(post.body!) as Map;
          expect(body.keys.toSet(), {'fields', 'revision', 'submission_key'});
          expect(body['fields'], {
            'confirm': true,
            ...values,
            if (kind == 'preconsultation') 'enlace_publico': transientUrl,
          });
          expect(post.uri.query, isNot(contains('enlace_publico')));
          expect(
            (await session.api.clinicalDeliveryStatus(form)).status,
            'sent',
          );
        }
        expect(session.bootstrap!.capabilities.patientsList, false);
        expect((await session.api.expenseDeliveryContext('11')).patientId, '5');
        expect(
          (await session.api.manualDeliveryHistory()).items.single.state,
          'preparado',
        );
      },
    );
    for (final width in [320.0, 390.0]) {
      testWidgets(
        '${company.slug} explicit preview and confirmation responsive $width',
        (tester) async {
          final transport = ClinicalDeliveryTransport(company.slug),
              session = (await tester.runAsync(
                () => deliverySession(transport),
              ))!;
          addTearDown(session.dispose);
          await pumpDelivery(
            tester,
            ClinicalDeliveryScreen(
              session: session,
              scope: deliveryScope('expense', channel: 'correo'),
            ),
            width: width,
          );
          expect(transport.sends, 0);
          await tapDelivery(tester, const Key('clinical-delivery-preview'));
          await tapDelivery(tester, const Key('clinical-delivery-send'));
          expect(transport.sends, 0);
          expect(find.text('paciente@example.test'), findsWidgets);
          await tapDelivery(tester, const Key('clinical-delivery-confirm'));
          expect(transport.sends, 1);
          expect(
            find.byKey(const Key('clinical-delivery-receipt')),
            findsOneWidget,
          );
          expect(find.byKey(const Key('clinical-delivery-send')), findsNothing);
          expect(tester.takeException(), isNull);
        },
      );
    }
  }

  test('expense preview is mandatory and raw override survives original descriptor defaults', () async {
    final transport = ClinicalDeliveryTransport('hospital_mia'),
        session = await deliverySession(transport);
    addTearDown(session.dispose);
    final state = ClinicalDeliveryController(
      session,
      deliveryScope('expense', channel: 'correo'),
    );
    addTearDown(state.dispose);
    await state.load();
    expect(state.canSend, false);
    await state.send(confirmationAccepted: true);
    expect(transport.sends, 0);
    state.changeRecipient('email', 'override@example.test');
    await state.previewRecipient();
    expect(state.definition!.recipient, 'override@example.test');
    expect(state.recipientValues['email'], 'override@example.test');
    expect(
      state.definition!.recipientFields.single.value,
      'paciente@example.test',
    );
    state.changeRecipient('email', 'second@example.test');
    expect(state.canSend, false);
    await state.previewRecipient();
    await state.send(confirmationAccepted: true);
    expect(jsonDecode(transport.requests.last.body!)['fields'], {
      'confirm': true,
      'email': 'second@example.test',
    });
  });

  test(
    'unknown is terminal; explicit status read never clears warning or resends',
    () async {
      final transport = ClinicalDeliveryTransport('hospital_mia')
        ..unknown = true;
      final session = await deliverySession(transport);
      addTearDown(session.dispose);
      final state = ClinicalDeliveryController(
        session,
        deliveryScope('recipe'),
      );
      addTearDown(state.dispose);
      await state.load();
      await state.send(confirmationAccepted: true);
      expect(state.ambiguous, true);
      final warning = session.saveWarning;
      expect(warning!.resource, ClinicalFormResource.clinicalDelivery);
      await state.load();
      await state.send(confirmationAccepted: true);
      expect(transport.sends, 1);
      await state.refreshStatus();
      expect(state.result!.status, 'sent');
      expect(state.ambiguous, true);
      expect(identical(session.saveWarning, warning), true);
      expect(transport.sends, 1);
    },
  );

  test('partial preserves exact per-document statuses and no retry', () async {
    final transport = ClinicalDeliveryTransport('hospital_mia')
      ..status = 'partial';
    final session = await deliverySession(transport);
    addTearDown(session.dispose);
    final state = ClinicalDeliveryController(session, deliveryScope('manuals'));
    addTearDown(state.dispose);
    await state.load();
    await state.send(confirmationAccepted: true);
    expect(state.result!.items.map((item) => item.status), ['sent', 'unknown']);
    expect(state.result!.acceptedCount, 1);
    expect(session.saveWarning, isNotNull);
    await state.send(confirmationAccepted: true);
    expect(transport.sends, 1);
  });

  test('prepared signed text never sends or copies automatically and clears on suspension', () async {
    final transport = ClinicalDeliveryTransport('hospital_mia'),
        session = await deliverySession(transport);
    addTearDown(session.dispose);
    final clipboard = DeliveryClipboard(),
        state = ClinicalDeliveryController(
          session,
          deliveryScope('manuals', channel: 'whatsapp_manual'),
          clipboard: clipboard,
        );
    addTearDown(state.dispose);
    await state.load();
    await state.send(confirmationAccepted: true);
    expect(state.result!.status, 'prepared');
    expect(state.result!.acceptedCount, 0);
    expect(clipboard.values, isEmpty);
    await state.copy();
    expect(clipboard.values.single, state.result!.preparedText);
    session.suspend();
    expect(state.result, isNull);
    expect(state.definition, isNull);
    expect(state.canCopy, false);
  });

  test(
    'unrelated Hospital agenda source denial does not discard own-company send',
    () async {
      final transport = ClinicalDeliveryTransport('medical_spa'),
          session = await deliverySession(transport);
      addTearDown(session.dispose);
      final state = ClinicalDeliveryController(
        session,
        deliveryScope('recipe'),
      );
      addTearDown(state.dispose);
      await state.load();
      session.invalidateSource(
        const ClinicalFailure('source_access_denied', status: 403),
      );
      expect(state.current, true);
      expect(state.definition, isNotNull);
      await state.send(confirmationAccepted: true);
      expect(state.result!.status, 'sent');
      expect(session.bootstrap!.capabilities.patientsList, false);
    },
  );

  test(
    'suspension during POST keeps marker and drops late success and raw link',
    () async {
      final transport = ClinicalDeliveryTransport('hospital_mia'),
          session = await deliverySession(transport);
      addTearDown(session.dispose);
      final delayed = Completer<ClinicalResponse>();
      transport.delayedPost = delayed.future;
      final lease = ClinicalDeliveryTransientInput(transientUrl),
          scope = deliveryScope('preconsultation');
      final state = ClinicalDeliveryController(
        session,
        scope,
        transientInput: lease,
      );
      addTearDown(state.dispose);
      await state.load();
      final sending = state.send(confirmationAccepted: true);
      session.suspend();
      expect(lease.preconsultationUrl, isNull);
      expect(session.saveWarning, isNotNull);
      delayed.complete(
        base.jsonResponse(
          transport.envelope(deliveryReceiptData(scope, 'sent')),
        ),
      );
      await sending;
      expect(state.result, isNull);
      expect(session.saveWarning, isNotNull);
    },
  );

  test(
    'closed selectors never request expense/preconsulta directories',
    () async {
      final transport = ClinicalDeliveryTransport('hospital_mia'),
          session = await deliverySession(transport);
      addTearDown(session.dispose);
      final before = transport.requests.length;
      for (final kind in ['expense', 'preconsultation']) {
        await expectLater(
          session.api.deliveryChoices(kind, field: 'patient'),
          throwsA(isA<ClinicalFailure>()),
        );
      }
      expect(transport.requests.length, before);
      expect(
        (await session.api.deliveryChoices(
          'manuals',
          field: 'document',
        )).items.single.id,
        '7',
      );
      expect(transport.requests.last.uri.queryParameters['page_size'], '25');
    },
  );

  test(
    'foreign scope and noncanonical document descriptors fail closed',
    () async {
      for (final mutate in <void Function(Map<String, dynamic>)>[
        (row) => row['scope']['patient_id'] = 6,
        (row) => row['documents'][0]['key'] = 'https:11',
        (row) => row['documents'][0]['key'] = 'recipe:9223372036854775808',
        (row) => row['documents'][0]['key'] = 'recipe:12',
        (row) => row['retry_allowed'] = true,
        (row) => row['recipient_fields'] = [
          {'name': 'email'},
        ],
      ]) {
        final transport = ClinicalDeliveryTransport('hospital_mia')
          ..alterForm = mutate;
        final session = await deliverySession(transport);
        await expectLater(
          session.api.deliveryForm(deliveryScope('recipe')),
          throwsA(isA<ClinicalFailure>()),
        );
        session.dispose();
      }
    },
  );

  test(
    'malformed item receipt becomes unknown and never triggers retry',
    () async {
      final transport = ClinicalDeliveryTransport('hospital_mia')
        ..alterReceipt = (row) => row['items'][0]['key'] = 'recipe:12';
      final session = await deliverySession(transport);
      addTearDown(session.dispose);
      final state = ClinicalDeliveryController(
        session,
        deliveryScope('recipe'),
      );
      addTearDown(state.dispose);
      await state.load();
      await state.send(confirmationAccepted: true);
      expect(session.saveWarning, isNotNull);
      expect(state.result, isNull);
      expect(transport.sends, 1);
    },
  );

  testWidgets(
    'fresh generator result sends only its RAM link with no history read',
    (tester) async {
      final transport = ClinicalDeliveryTransport('hospital_mia'),
          session = (await tester.runAsync(() => deliverySession(transport)))!;
      addTearDown(session.dispose);
      await pumpDelivery(
        tester,
        ClinicalFormScreen(
          session: session,
          resource: ClinicalFormResource.workspace,
          workspaceScope: const ClinicalWorkspaceScope(
            family: 'clinical',
            feature: 'preconsultations',
            action: 'create',
            patientId: '5',
          ),
        ),
      );
      await tapDelivery(tester, const Key('native-form-submit'));
      expect(
        find.byKey(const Key('workspace-preconsultation-send')),
        findsOneWidget,
      );
      await tapDelivery(tester, const Key('workspace-preconsultation-send'));
      await tapDelivery(tester, const ValueKey('delivery-channel-whatsapp'));
      await tapDelivery(tester, const Key('clinical-delivery-send'));
      await tapDelivery(tester, const Key('clinical-delivery-confirm'));
      expect(transport.sends, 1);
      final post = transport.requests.lastWhere(
        (r) => r.method == 'POST' && r.uri.path.contains('/delivery/'),
      );
      expect(jsonDecode(post.body!)['fields'], {
        'confirm': true,
        'enlace_publico': transientUrl,
      });
      expect(
        transport.requests.where((r) => r.uri.path.endsWith('/patients/')),
        isEmpty,
      );
    },
  );

  testWidgets(
    'send-only composer loads server channels without document/PDF/directory read',
    (tester) async {
      final transport = ClinicalDeliveryTransport('medical_spa'),
          session = (await tester.runAsync(() => deliverySession(transport)))!;
      addTearDown(session.dispose);
      await pumpDelivery(
        tester,
        ClinicalDeliveryComposerScreen(
          session: session,
          kind: 'recipe',
          patientId: '5',
          recordId: '11',
        ),
      );
      expect(
        find.byKey(const ValueKey('delivery-channel-whatsapp')),
        findsOneWidget,
      );
      expect(transport.sends, 0);
      expect(
        transport.requests.where((r) => r.uri.path.contains('/patients/')),
        isEmpty,
      );
      expect(
        transport.requests.where((r) => r.uri.path.endsWith('/form/')),
        isEmpty,
      );
    },
  );

  testWidgets(
    'missing directory rights disables selectors without a forbidden request',
    (tester) async {
      final transport = ClinicalDeliveryTransport('hospital_mia'),
          session = (await tester.runAsync(() => deliverySession(transport)))!;
      addTearDown(session.dispose);
      await pumpDelivery(
        tester,
        ClinicalDeliveryComposerScreen(session: session, kind: 'recipe'),
      );
      expect(
        tester
            .widget<OutlinedButton>(
              find.byKey(const Key('delivery-choose-patient')),
            )
            .onPressed,
        isNull,
      );
      expect(
        tester
            .widget<OutlinedButton>(
              find.byKey(const Key('delivery-choose-document')),
            )
            .onPressed,
        isNull,
      );
      expect(
        transport.requests.where((r) => r.uri.path.endsWith('/options/')),
        isEmpty,
      );
      expect(session.ready, true);
    },
  );

  testWidgets(
    'saved expense send-only uses actual plural capability and technical context',
    (tester) async {
      final transport = ClinicalDeliveryTransport('medical_spa'),
          session = (await tester.runAsync(() => deliverySession(transport)))!;
      addTearDown(session.dispose);
      expect(
        session.bootstrap!.capabilities.allows('clinical_delivery_expenses'),
        true,
      );
      expect(
        session.bootstrap!.capabilities.allows('clinical_delivery_expense'),
        false,
      );
      await pumpDelivery(
        tester,
        Builder(
          builder: (context) => FilledButton(
            onPressed: () => showClinicalSavedDeliveryActions(
              context,
              session: session,
              kind: 'expense',
              recordId: '11',
            ),
            child: const Text('Guardado'),
          ),
        ),
      );
      await tester.tap(find.text('Guardado'));
      await tester.pumpAndSettle();
      await tapDelivery(tester, const Key('saved-clinical-delivery'));
      expect(
        find.byKey(const ValueKey('delivery-channel-whatsapp')),
        findsOneWidget,
      );
      expect(
        transport.requests
            .where((r) => r.uri.path.contains('/records/11/context/'))
            .length,
        1,
      );
      expect(
        transport.requests.where(
          (r) =>
              r.uri.path.contains('/workspace/') ||
              r.uri.path.endsWith('/patients/'),
        ),
        isEmpty,
      );
    },
  );

  testWidgets(
    'session revocation clears the open strong confirmation projection',
    (tester) async {
      final transport = ClinicalDeliveryTransport('hospital_mia'),
          session = (await tester.runAsync(() => deliverySession(transport)))!;
      addTearDown(session.dispose);
      await pumpDelivery(
        tester,
        ClinicalDeliveryScreen(
          session: session,
          scope: deliveryScope('recipe'),
        ),
      );
      await tapDelivery(tester, const Key('clinical-delivery-send'));
      session.suspend();
      await tester.pumpAndSettle();
      expect(find.byKey(const Key('clinical-delivery-confirm')), findsNothing);
      expect(find.text('Paciente sintético autorizado'), findsNothing);
      expect(transport.sends, 0);
      expect(tester.takeException(), isNull);
    },
  );

  test(
    'disposing an active send keeps unknown marker and ignores completion',
    () async {
      final transport = ClinicalDeliveryTransport('hospital_mia'),
          session = await deliverySession(transport),
          delayed = Completer<ClinicalResponse>();
      addTearDown(session.dispose);
      transport.delayedPost = delayed.future;
      final scope = deliveryScope('recipe'),
          state = ClinicalDeliveryController(session, scope);
      await state.load();
      final pending = state.send(confirmationAccepted: true);
      state.dispose();
      expect(
        session.saveWarning!.resource,
        ClinicalFormResource.clinicalDelivery,
      );
      delayed.complete(
        base.jsonResponse(
          transport.envelope(deliveryReceiptData(scope, 'sent')),
        ),
      );
      await pending;
      expect(session.saveWarning, isNotNull);
    },
  );
}
