// Fabricated, sanitized HTTP contracts. This transport never opens a socket.
import 'dart:convert';
import 'dart:io';

import 'package:clinica_mobile/src/clinical_api.dart';
import 'package:clinica_mobile/src/clinical_form_models.dart';
import 'package:clinica_mobile/src/clinical_form_state.dart';
import 'package:clinica_mobile/src/clinical_state.dart';
import 'package:clinica_mobile/src/clinical_workspace_models.dart';
import 'package:flutter_test/flutter_test.dart';

import 'native_workflow_contract_test.dart' as workflows;

Map<String, dynamic> readWorkspaceAdminCorpus() => jsonDecode(
  utf8.decode(
    gzip.decode(
      base64Decode(
        File(
          'test/fixtures/backend_synthetic_administration_contract.json.gz.b64',
        ).readAsStringSync().trim(),
      ),
    ),
  ),
) as Map<String, dynamic>;

class WorkspaceAdminTransport extends workflows.WorkflowCorpusTransport {
  WorkspaceAdminTransport(
    super.company,
    super.vector, {
    super.allowWrites = false,
    super.responseOverride,
  });

  @override
  Future<ClinicalResponse> send(ClinicalRequest request) async {
    final path = request.uri.path;
    if (!path.contains('/workspace/')) return super.send(request);
    requests.add(request);
    if (request.method == 'POST' && !allowWrites) {
      throw StateError('Administrative renderer never writes');
    }
    final custom = await responseOverride?.call(request);
    if (custom != null) return custom;
    if (path.endsWith('/workspace/')) return response(vector['catalog']);
    final match = RegExp(r'/workspace/administration/([a-z_]+)/')
        .firstMatch(path);
    if (match == null) throw StateError('Unexpected administrative route');
    final feature = match.group(1)!;
    if (path.endsWith('/form/')) {
      return response(
        vector['forms']['${feature}_${request.uri.queryParameters['action']}'],
      );
    }
    if (path.endsWith('/options/')) return response(vector['options']['roles']);
    if (request.method == 'POST') {
      return response({
        'ok': true,
        'company': vector['bootstrap']['company'],
        'data': {
          'id': int.parse(request.uri.queryParameters['record_id'] ?? '909'),
          'saved': true,
        },
      });
    }
    if (RegExp(r'/[0-9]+/$').hasMatch(path)) {
      return response(vector['details'][feature]);
    }
    return response(vector['lists'][feature]);
  }
}

Future<ClinicalSessionController> workspaceAdminSession(
  String company,
  WorkspaceAdminTransport transport,
) => workflows.workflowCorpusSession(company, transport);

ClinicalWorkspaceModule adminModule(String feature) => ClinicalWorkspaceModule(
  family: 'administration',
  feature: feature,
  title: feature,
  kind: {'company', 'advanced', 'communication'}.contains(feature)
      ? 'singleton'
      : 'collection',
  canRead: true,
  canCreate: {'professionals', 'services', 'agenda_catalog'}.contains(feature),
  canConfigure: {'company', 'advanced', 'communication'}.contains(feature),
);

void main() {
  final corpus = readWorkspaceAdminCorpus();
  for (final company in corpus.keys) {
    test('administrative nine-feature HTTP contracts $company', () async {
      final vector = corpus[company] as Map<String, dynamic>;
      final transport = WorkspaceAdminTransport(company, vector);
      final session = await workspaceAdminSession(company, transport);
      addTearDown(session.dispose);
      final modules = (await session.api.workspaceCatalog())
          .where((row) => row.family == 'administration')
          .toList();
      expect(modules.length, 9);
      for (final module in modules) {
        final page = await session.api.workspaceList(module);
        if (module.feature == 'clinical') {
          expect(page.items, isEmpty);
          expect(page.features, isNotEmpty);
        } else {
          final expected = vector['details'][module.feature]['data'];
          final detail = await session.api.workspaceDetail(
            module,
            '${expected['id']}',
          );
          expect(detail.sections, isNotEmpty);
          expect(detail.canDocument, isFalse);
          expect(detail.canShare, isFalse);
          if (module.feature == 'roles') expect(detail.actions, isEmpty);
          if (module.feature == 'users') {
            expect(detail.actions.map((row) => row.action), [
              'edit',
              'configure',
            ]);
          }
        }
      }
      for (final feature in ['company', 'advanced', 'communication']) {
        final form = await session.api.formDefinition(
          ClinicalFormResource.workspace,
          workspaceScope: adminModule(feature).scope(action: 'configure'),
        );
        expect(form.id, isNull);
        expect(form.workspaceScope!.recordId, isNull);
        expect(form.submitConfirmation, isNotNull);
        expect(
          form.fields.any(
            (field) => field.name == 'whatsapp_token' || field.name == 'logo',
          ),
          isFalse,
        );
      }
      final userId = '${vector['details']['users']['data']['id']}';
      final form = await session.api.formDefinition(
        ClinicalFormResource.workspace,
        id: userId,
        workspaceScope: adminModule('users')
            .scope(action: 'configure', recordId: userId),
      );
      expect(
        form.fields
            .expand((field) => field.choices)
            .map((choice) => choice.value)
            .toSet()
            .length,
        227,
      );
      expect(
        form.fields.every(
          (field) => field.type == 'multichoice' && field.choices.length <= 80,
        ),
        isTrue,
      );
      final roles = await session.api.formOptions(
        ClinicalFormResource.workspace,
        resourceId: userId,
        workspaceScope: adminModule('users')
            .scope(action: 'edit', recordId: userId),
        field: 'rol_sistema',
      );
      expect(roles.items, isNotEmpty);
      expect(_writes(transport), isEmpty);
    });
  }

  test(
    'contact edit cannot include fiscal identity accounts or protected options',
    () async {
      const company = 'hospital_mia';
      final transport = WorkspaceAdminTransport(
        company,
        _copy(corpus[company]),
        allowWrites: true,
      );
      final session = await workspaceAdminSession(company, transport);
      addTearDown(session.dispose);
      final controller = ClinicalFormController(
        session,
        ClinicalFormResource.workspace,
        workspaceScope: adminModule('company').scope(action: 'configure'),
      );
      addTearDown(controller.dispose);
      await controller.load();
      for (final key in [
        'rtn',
        'slug',
        'activa',
        'estado_licencia',
        'modulos_activos',
        'logo',
        'is_superuser',
      ]) {
        controller.change(
          key,
          key == 'activa' || key == 'is_superuser' ? true : 'forbidden',
        );
      }
      controller.change('telefono', '5550101');
      await controller.submit();
      expect(_writes(transport), isEmpty);
      await controller.submit(confirmationAccepted: true);
      final body =
          jsonDecode(_writes(transport).single.body!) as Map<String, dynamic>;
      final fields = body['fields'] as Map;
      for (final key in [
        'rtn',
        'slug',
        'activa',
        'estado_licencia',
        'modulos_activos',
        'logo',
        'is_superuser',
      ]) {
        expect(fields.containsKey(key), isFalse);
      }
      expect(fields['telefono'], '5550101');
      expect(
        _writes(transport).single.uri.queryParameters.containsKey('record_id'),
        isFalse,
      );
    },
  );

  test('forged administrative grant company feature action and record are rejected', () async {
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
        vector['forms']['company_configure']['company']['slug'] = 'medical_spa';
      } else {
        vector['forms']['company_configure']['data']['scope'][key] =
            switch (key) {
              'family' => 'operations',
              'feature' => 'users',
              'action' => 'create',
              _ => 5,
            };
      }
      final transport = WorkspaceAdminTransport(company, vector);
      final session = await workspaceAdminSession(company, transport);
      await expectLater(
        session.api.formDefinition(
          ClinicalFormResource.workspace,
          workspaceScope: adminModule('company').scope(action: 'configure'),
        ),
        throwsA(isA<ClinicalFailure>()),
      );
      expect(_writes(transport), isEmpty);
      session.dispose();
    }
  });

  test('uncertain administrative save has no auto retry and verifies same intention', () async {
    const company = 'hospital_mia';
    var first = true;
    final transport = WorkspaceAdminTransport(
      company,
      _copy(corpus[company]),
      allowWrites: true,
      responseOverride: (request) {
        if (request.method == 'POST' &&
            request.uri.path.contains('/workspace/') &&
            first) {
          first = false;
          throw const ClinicalFailure('network_unavailable');
        }
        return null;
      },
    );
    final session = await workspaceAdminSession(company, transport);
    addTearDown(session.dispose);
    final controller = ClinicalFormController(
      session,
      ClinicalFormResource.workspace,
      workspaceScope: adminModule('company').scope(action: 'configure'),
    );
    addTearDown(controller.dispose);
    await controller.load();
    controller.change('telefono', '5550102');
    await controller.submit(confirmationAccepted: true);
    expect(controller.ambiguous, isTrue);
    expect(_writes(transport).length, 1);
    controller.change('telefono', 'Must not replace frozen intent');
    await controller.submit();
    expect(_writes(transport).length, 2);
    expect(_writes(transport).first.body, _writes(transport).last.body);
    expect(controller.savedId, isNotNull);
  });

  test(
    'Hospital source revocation does not invalidate own administrative draft',
    () async {
      const company = 'serviciosmedicos';
      final transport = WorkspaceAdminTransport(
        company,
        _copy(corpus[company]),
      );
      final session = await workspaceAdminSession(company, transport);
      addTearDown(session.dispose);
      final controller = ClinicalFormController(
        session,
        ClinicalFormResource.workspace,
        workspaceScope: adminModule('communication').scope(action: 'configure'),
      );
      addTearDown(controller.dispose);
      await controller.load();
      controller.change('mensaje_cita_confirmacion', 'Borrador propio');
      session.invalidateSource(
        const ClinicalFailure(
          'source_device_authorization_required',
          status: 403,
        ),
      );
      expect(session.ready, isTrue);
      expect(controller.editable, isTrue);
      expect(controller.values['mensaje_cita_confirmacion'], 'Borrador propio');
      expect(
        (await session.api.workspaceList(adminModule('users'))).items,
        isNotEmpty,
      );
      expect(_writes(transport), isEmpty);
    },
  );
}

Map<String, dynamic> _copy(dynamic value) =>
    jsonDecode(jsonEncode(value)) as Map<String, dynamic>;
Iterable<ClinicalRequest> _writes(WorkspaceAdminTransport transport) =>
    transport.requests.where(
      (request) =>
          request.method == 'POST' && request.uri.path.contains('/workspace/'),
    );
