// Unmodified actual Django-policy envelopes. Records are fabricated and grants
// inert. Transient URL body input below is deliberately synthetic, not exported.
import 'dart:convert';
import 'dart:io';

import 'package:clinica_mobile/src/clinical_api.dart';
import 'package:clinica_mobile/src/clinical_delivery_models.dart';
import 'package:clinica_mobile/src/clinical_delivery_state.dart';
import 'package:clinica_mobile/src/clinical_form_models.dart';
import 'package:flutter_test/flutter_test.dart';

import 'native_api_client_test.dart' as base;
import 'native_clinical_delivery_test.dart' as qa;

Map<String, dynamic> readClinicalDeliveryWire(String name) => jsonDecode(
  utf8.decode(
    gzip.decode(
      base64Decode(
        File('test/fixtures/backend_synthetic_${name}_contract.json.gz.b64')
            .readAsStringSync()
            .trim(),
      ),
    ),
  ),
) as Map<String, dynamic>;

ClinicalDeliveryScope wireDeliveryScope(Map<String, dynamic> form) {
  final row = form['data']['scope'] as Map;
  return ClinicalDeliveryScope(
    kind: row['kind'],
    patientId: '${row['patient_id']}',
    recordId: row['record_id'] == null ? null : '${row['record_id']}',
    manualIds: List<String>.unmodifiable(
      (row['manual_ids'] as List).map((v) => '$v'),
    ),
    channel: row['channel'],
  );
}

class ClinicalDeliveryWireTransport extends qa.ClinicalDeliveryTransport {
  ClinicalDeliveryWireTransport(
    super.company,
    this.bootstrap,
    this.vector, {
    this.preview,
    this.target,
    this.history,
    this.options,
  });
  final Map<String, dynamic> bootstrap, vector;
  final Map<String, dynamic>? preview, target, history, options;
  int _submitted = 0;
  @override
  Future<ClinicalResponse> send(ClinicalRequest request) async {
    final path = request.uri.path;
    if (path.contains('/auth/')) return super.send(request);
    requests.add(request);
    if (path.endsWith('/bootstrap/')) return base.jsonResponse(bootstrap);
    if (path.endsWith('/context/')) return base.jsonResponse(target!);
    if (path.endsWith('/history/')) return base.jsonResponse(history!);
    if (path.endsWith('/options/')) return base.jsonResponse(options!);
    if (path.endsWith('/preview/')) return base.jsonResponse(preview!);
    if (path.endsWith('/form/')) return base.jsonResponse(vector['form']);
    if (path.endsWith('/status/')) {
      return base.jsonResponse(vector['status'] ?? vector['replay']);
    }
    if (request.method == 'POST') {
      _submitted++;
      return base.jsonResponse(vector[_submitted == 1 ? 'result' : 'replay']);
    }
    throw StateError('Unexpected actual delivery wire route');
  }
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  final documents = readClinicalDeliveryWire('clinical_delivery_documents'),
      recipes = readClinicalDeliveryWire('recipe_manual_delivery'),
      outcomes = readClinicalDeliveryWire('recipe_manual_delivery_outcomes');
  for (final company in documents.keys) {
    final doc = documents[company] as Map<String, dynamic>,
        recipe = recipes[company] as Map<String, dynamic>;
    for (final kind in ['recipe', 'manuals']) {
      test(
        'actual $company $kind registered recipient Cloud form/result/replay/status',
        () async {
          final raw = recipe[kind] as Map<String, dynamic>,
              transport = ClinicalDeliveryWireTransport(
                company,
                recipe['bootstrap'],
                raw,
              ),
              session = await qa.deliverySession(transport);
          addTearDown(session.dispose);
          expect(
            session.bootstrap!.capabilities.allows(
              clinicalDeliveryCapability(kind),
            ),
            true,
          );
          final scope = wireDeliveryScope(raw['form']),
              form = await session.api.deliveryForm(scope);
          expect(form.requiresPreview, false);
          expect(form.recipientFields, isEmpty);
          final result = await session.api.sendClinicalDelivery(form);
          expect(result.status, 'sent');
          expect(result.acceptedCount, form.documents.length);
          final replay = await session.api.sendClinicalDelivery(form);
          expect(replay.status, result.status);
          expect(replay.preparedText, isNull);
          final status = await session.api.clinicalDeliveryStatus(form);
          expect(
            status.items.map((v) => v.key),
            form.documents.map((v) => v.key),
          );
          final posted = transport.requests
              .where((r) => r.method == 'POST' && r.uri.path.contains('/delivery/'))
              .first;
          expect(jsonDecode(posted.body!)['fields'], {'confirm': true});
          expect(posted.uri.queryParameters['patient_id'], scope.patientId);
        },
      );
    }
    for (final channel in ['whatsapp', 'correo']) {
      test(
        'actual $company expense $channel initial/preview/original fields/result/status',
        () async {
          final raw = {
                'form': doc['${channel}_form'],
                'result': doc['${channel}_sent'],
                'replay': doc['${channel}_status'],
                'status': doc['${channel}_status'],
              },
              transport = ClinicalDeliveryWireTransport(
                company,
                doc['bootstrap'],
                raw,
                preview: doc['${channel}_preview'],
                target: doc['expense_target'],
              ),
              session = await qa.deliverySession(transport);
          addTearDown(session.dispose);
          expect(
            session.bootstrap!.capabilities.allows(
              'clinical_delivery_expenses',
            ),
            true,
          );
          final scope = wireDeliveryScope(raw['form']),
              target = await session.api.expenseDeliveryContext(
                scope.recordId!,
              );
          expect(target.patientId, scope.patientId);
          final state = ClinicalDeliveryController(session, scope);
          addTearDown(state.dispose);
          await state.load();
          expect(state.needsPreview, true);
          expect(state.canSend, false);
          final fields = Map<String, dynamic>.from(doc['${channel}_fields']);
          for (final entry in fields.entries.where((v) => v.key != 'confirm')) {
            state.changeRecipient(entry.key, entry.value as String);
          }
          await state.previewRecipient();
          expect(
            state.definition!.recipient,
            doc['${channel}_preview']['data']['recipient']['display'],
          );
          await state.send(confirmationAccepted: true);
          expect(state.result!.status, 'sent');
          final posted = transport.requests.last;
          expect(jsonDecode(posted.body!)['fields'], fields);
          expect(posted.uri.queryParameters['record_id'], scope.recordId);
          await state.refreshStatus();
          expect(state.result!.status, 'sent');
          expect(transport.sends, 1);
        },
      );
    }
    test(
      'actual $company preconsultation fresh descriptor and body-only transient input',
      () async {
        final raw = {
              'form': doc['preconsultation_form'],
              'result': doc['preconsultation_sent'],
              'replay': doc['preconsultation_replayed'],
              'status': doc['preconsultation_status'],
            },
            transport = ClinicalDeliveryWireTransport(
              company,
              doc['bootstrap'],
              raw,
            ),
            session = await qa.deliverySession(transport);
        addTearDown(session.dispose);
        expect(doc['preconsultation_transient_field'], 'enlace_publico');
        final scope = wireDeliveryScope(raw['form']),
            form = await session.api.deliveryForm(scope);
        expect(form.recipientFields, isEmpty);
        final result = await session.api.sendClinicalDelivery(
          form,
          preconsultationUrl: qa.transientUrl,
        );
        expect(result.status, 'sent');
        final post = transport.requests.last;
        expect(jsonDecode(post.body!)['fields'], {
          'confirm': true,
          'enlace_publico': qa.transientUrl,
        });
        expect(post.uri.toString(), isNot(contains('enlace_publico')));
        expect(
          (await session.api.clinicalDeliveryStatus(form)).preparedText,
          isNull,
        );
        expect(
          (await session.api.sendClinicalDelivery(
            form,
            preconsultationUrl: qa.transientUrl,
          )).status,
          'sent',
        );
      },
    );
    test(
      'actual $company independent manual history and sender metadata choices',
      () async {
        final transport = ClinicalDeliveryWireTransport(
              company,
              recipe['bootstrap'],
              recipe['manuals'],
              history: recipe['history'],
              options: recipe['manual_options'],
            ),
            session = await qa.deliverySession(transport);
        addTearDown(session.dispose);
        expect(
          session.bootstrap!.capabilities.allows(
            'clinical_delivery_manuals_history',
          ),
          true,
        );
        final history = await session.api.manualDeliveryHistory(),
            options = await session.api.deliveryChoices(
              'manuals',
              field: 'document',
            );
        expect(history.items, isNotEmpty);
        expect(
          options.items.length,
          recipe['manual_options']['data']['items'].length,
        );
        expect(
          history.items.expand((v) => v.documents).map((v) => v.key),
          everyElement(startsWith('manual:')),
        );
        expect(
          transport.requests.where((r) => r.uri.path.endsWith('/patients/')),
          isEmpty,
        );
      },
    );
  }
  for (final name in ['partial', 'prepared', 'smtp_recipe', 'smtp_manuals']) {
    test(
      'actual terminal $name is sanitized, replayed without text and never auto-retried',
      () async {
        final raw =
                (name.startsWith('smtp_')
                        ? outcomes['smtp_unknown'][name.substring(5)]
                        : outcomes[name])
                    as Map<String, dynamic>,
            bootstrap =
                recipes['hospital_mia']['bootstrap'] as Map<String, dynamic>,
            transport = ClinicalDeliveryWireTransport(
              'hospital_mia',
              bootstrap,
              raw,
            ),
            session = await qa.deliverySession(transport);
        addTearDown(session.dispose);
        final scope = wireDeliveryScope(raw['form']),
            state = ClinicalDeliveryController(session, scope);
        addTearDown(state.dispose);
        await state.load();
        await state.send(confirmationAccepted: true);
        expect(
          state.result!.status,
          name == 'prepared'
              ? 'prepared'
              : name == 'partial'
              ? 'partial'
              : 'unknown',
        );
        expect(
          state.result!.items.map((v) => v.status),
          (raw['result']['data']['items'] as List).map((v) => v['status']),
        );
        expect(transport.sends, 1);
        await state.send(confirmationAccepted: true);
        await state.load();
        expect(transport.sends, 1);
        final marker = session.saveWarning;
        if (name != 'prepared') {
          expect(marker!.resource, ClinicalFormResource.clinicalDelivery);
        }
        await state.refreshStatus();
        expect(state.result!.preparedText, isNull);
        expect(identical(session.saveWarning, marker), true);
        expect(transport.sends, 1);
      },
    );
  }
}
