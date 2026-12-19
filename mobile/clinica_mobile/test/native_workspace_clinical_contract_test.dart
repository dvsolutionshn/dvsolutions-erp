// Actual sanitized HTTP corpus. Renderers never open a socket or post a form.
import 'dart:convert';
import 'dart:io';

import 'package:clinica_mobile/src/clinical_api.dart';
import 'package:clinica_mobile/src/clinical_form_models.dart';
import 'package:clinica_mobile/src/clinical_form_state.dart';
import 'package:clinica_mobile/src/clinical_state.dart';
import 'package:flutter_test/flutter_test.dart';

import 'native_workflow_contract_test.dart' as workflows;

Map<String, dynamic> readWorkspaceClinicalCorpus() => jsonDecode(
  utf8.decode(
    gzip.decode(
      base64Decode(
        File(
          'test/fixtures/backend_synthetic_clinical_workspace_contract.json.gz.b64',
        ).readAsStringSync().trim(),
      ),
    ),
  ),
) as Map<String, dynamic>;

class WorkspaceClinicalTransport extends workflows.WorkflowCorpusTransport {
  WorkspaceClinicalTransport(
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
      throw StateError('Clinical workspace renderer cannot write');
    }
    final custom = await responseOverride?.call(request);
    if (custom != null) return custom;
    if (path.endsWith('/workspace/')) return response(vector['catalog']);
    final match = RegExp(r'/workspace/clinical/([a-z_]+)/').firstMatch(path);
    if (match == null) throw StateError('Unexpected clinical workspace route');
    final feature = match.group(1)!;
    if (path.endsWith('/form/')) {
      return response(
        vector['forms']['${feature}_${request.uri.queryParameters['action']}'],
      );
    }
    if (path.endsWith('/options/')) {
      return response(vector['availability_options']);
    }
    if (request.method == 'POST') return response(vector['saved'][feature]);
    if (RegExp(r'/[0-9]+/$').hasMatch(path)) {
      return response(vector['details'][feature]);
    }
    return response(vector['lists'][feature]);
  }
}

Future<ClinicalSessionController> workspaceClinicalSession(
  String company,
  WorkspaceClinicalTransport transport,
) => workflows.workflowCorpusSession(company, transport);

ClinicalWorkspaceScope clinicalCorpusScope(
  Map<String, dynamic> vector,
  String form,
) {
  final scope = vector['forms'][form]['data']['scope'];
  return ClinicalWorkspaceScope(
    family: scope['family'],
    feature: scope['feature'],
    action: scope['action'],
    recordId: scope['record_id'] == null ? null : '${scope['record_id']}',
    patientId: scope['patient_id'] == null ? null : '${scope['patient_id']}',
  );
}

void main() {
  final corpus = readWorkspaceClinicalCorpus();
  for (final company in corpus.keys) {
    test('clinical workspace actual wire $company', () async {
      final vector = corpus[company] as Map<String, dynamic>;
      final transport = WorkspaceClinicalTransport(company, vector);
      final session = await workspaceClinicalSession(company, transport);
      addTearDown(session.dispose);
      final modules = await session.api.workspaceCatalog();
      for (final feature in [
        'antecedents',
        'evaluation',
        'tricopigmentation',
        'restrictions',
        'general',
        'availability',
      ]) {
        final module = modules.singleWhere(
          (row) => row.key == 'clinical/$feature',
        );
        final patient = feature == 'availability'
            ? null
            : '${vector['patient_id']}';
        final page = await session.api.workspaceList(
          module,
          patientId: patient,
        );
        expect(
          page.items.length,
          (vector['lists'][feature]['data']['items'] as List).length,
        );
        expect(page.total, vector['lists'][feature]['meta']['total']);
        if (vector['details'].containsKey(feature)) {
          final detail = await session.api.workspaceDetail(
            module,
            '${vector['details'][feature]['data']['id']}',
            patientId: patient,
          );
          expect(detail.sections, isNotEmpty);
          expect(detail.canDocument, isFalse);
          expect(detail.canShare, isFalse);
        }
      }
      for (final key in (vector['forms'] as Map).keys) {
        final scope = clinicalCorpusScope(vector, key);
        final form = await session.api.formDefinition(
          ClinicalFormResource.workspace,
          id: scope.recordId,
          workspaceScope: scope,
        );
        expect(form.fields, isNotEmpty);
        expect(form.workspaceScope!.patientId, scope.patientId);
        if (scope.feature == 'availability') {
          expect(
            form.sourceName,
            company == 'hospital_mia' ? isNull : 'hospital_mia',
          );
          final options = await session.api.formOptions(
            ClinicalFormResource.workspace,
            workspaceScope: scope,
            field: 'profesional',
          );
          expect(options.items, isNotEmpty);
        }
      }
      expect(_writes(transport), isEmpty);
    });
  }

  test(
    'restriction and enable are separate confirmed intents, not a toggle retry',
    () async {
      const company = 'hospital_mia';
      final vector = _copy(corpus[company]);
      final transport = WorkspaceClinicalTransport(
        company,
        vector,
        allowWrites: true,
      );
      final session = await workspaceClinicalSession(company, transport);
      addTearDown(session.dispose);
      for (final action in ['create', 'configure']) {
        final controller = ClinicalFormController(
          session,
          ClinicalFormResource.workspace,
          workspaceScope: clinicalCorpusScope(vector, 'restrictions_$action'),
        );
        await controller.load();
        controller.change('motivo', 'Motivo explícito ficticio');
        controller.change('confirmar', true);
        expect(controller.requiresSubmitConfirmation, isTrue);
        final before = _writes(transport).length;
        await controller.submit();
        expect(_writes(transport).length, before);
        await controller.submit(confirmationAccepted: true);
        expect(_writes(transport).length, before + 1);
        expect(_writes(transport).last.uri.queryParameters['action'], action);
        await controller.submit(confirmationAccepted: true);
        expect(_writes(transport).length, before + 1);
        expect(controller.savedId, '${vector['patient_id']}');
        controller.dispose();
      }
    },
  );

  test(
    'patient scope cannot be replaced in a clinical form response',
    () async {
      const company = 'hospital_mia';
      final vector = _copy(corpus[company]);
      final scope = clinicalCorpusScope(vector, 'evaluation_create');
      vector['forms']['evaluation_create']['data']['scope']['patient_id'] =
          99999;
      final transport = WorkspaceClinicalTransport(company, vector);
      final session = await workspaceClinicalSession(company, transport);
      addTearDown(session.dispose);
      await expectLater(
        session.api.formDefinition(
          ClinicalFormResource.workspace,
          workspaceScope: scope,
        ),
        throwsA(isA<ClinicalFailure>()),
      );
      expect(_writes(transport), isEmpty);
    },
  );

  test('source revocation clears only source scoped draft and suspension clears every draft', () async {
    const company = 'medical_spa';
    final vector = _copy(corpus[company]);
    final transport = WorkspaceClinicalTransport(company, vector);
    final session = await workspaceClinicalSession(company, transport);
    addTearDown(session.dispose);
    final source = ClinicalFormController(
      session,
      ClinicalFormResource.workspace,
      workspaceScope: clinicalCorpusScope(vector, 'availability_create'),
    );
    final own = ClinicalFormController(
      session,
      ClinicalFormResource.workspace,
      workspaceScope: clinicalCorpusScope(vector, 'antecedents_configure'),
    );
    addTearDown(source.dispose);
    addTearDown(own.dispose);
    await source.load();
    await own.load();
    source.change('motivo', 'Horario ficticio');
    own.change('contenido', 'Datos de prueba propios');
    session.invalidateSource(
      const ClinicalFailure('source_access_denied', status: 403),
    );
    expect(source.values, isEmpty);
    expect(source.definition, isNull);
    expect(own.values['contenido'], 'Datos de prueba propios');
    session.suspend();
    expect(own.values, isEmpty);
    expect(own.definition, isNull);
    expect(_writes(transport), isEmpty);
  });

  test(
    'missing clinical capability never fetches the corresponding form',
    () async {
      const company = 'hospital_mia';
      final vector = _copy(corpus[company]);
      vector['bootstrap']['capabilities']['workspace_clinical_evaluation'] =
          false;
      final transport = WorkspaceClinicalTransport(company, vector);
      final session = await workspaceClinicalSession(company, transport);
      addTearDown(session.dispose);
      final controller = ClinicalFormController(
        session,
        ClinicalFormResource.workspace,
        workspaceScope: clinicalCorpusScope(vector, 'evaluation_create'),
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
    },
  );
}

Map<String, dynamic> _copy(dynamic value) =>
    jsonDecode(jsonEncode(value)) as Map<String, dynamic>;
Iterable<ClinicalRequest> _writes(WorkspaceClinicalTransport transport) =>
    transport.requests.where(
      (request) =>
          request.method == 'POST' && request.uri.path.contains('/workspace/'),
    );
