// Actual sanitized administration wire, with no sockets or real file writes.
import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:clinica_mobile/src/clinical_api.dart';
import 'package:clinica_mobile/src/clinical_files.dart';
import 'package:clinica_mobile/src/clinical_form_models.dart';
import 'package:clinica_mobile/src/clinical_form_state.dart';
import 'package:flutter_test/flutter_test.dart';

import 'native_workspace_extras_contract_test.dart' as extras;

Map<String, dynamic> readDocumentAdminCorpus() => jsonDecode(
  utf8.decode(
    gzip.decode(
      base64Decode(
        File(
          'test/fixtures/backend_synthetic_administration_documents_contract.json.gz.b64',
        ).readAsStringSync().trim(),
      ),
    ),
  ),
) as Map<String, dynamic>;

class DocumentAdminTransport extends extras.ExtrasTransport {
  DocumentAdminTransport(
    super.company,
    super.vector, {
    super.allowWrites,
    super.responseOverride,
  });
  final multipartSnapshots = <Uint8List>[];
  @override
  Future<ClinicalResponse> send(ClinicalRequest request) async {
    final path = request.uri.path;
    if (!path.contains('/workspace/administration/')) {
      return super.send(request);
    }
    requests.add(request);
    if (request.method == 'POST' && !allowWrites) {
      throw StateError('Document admin renderer cannot write');
    }
    if (request.binaryBody != null) {
      multipartSnapshots.add(Uint8List.fromList(request.binaryBody!));
    }
    final custom = await responseOverride?.call(request);
    if (custom != null) return custom;
    final feature = RegExp(r'/administration/([a-z_]+)/')
        .firstMatch(path)!
        .group(1)!;
    if (path.endsWith('/form/')) {
      return response(
        vector['forms']['${feature}_${request.uri.queryParameters['action']}'],
      );
    }
    if (path.endsWith('/options/')) {
      return response(vector['options']['recipe_template_products']);
    }
    if (request.method == 'POST') return response(vector['saved'][feature]);
    if (RegExp(r'/[0-9]+/$').hasMatch(path)) {
      return response(vector['details'][feature]);
    }
    return response(vector['lists'][feature]);
  }
}

ClinicalWorkspaceScope documentAdminScope(
  Map<String, dynamic> vector,
  String key,
) {
  final raw = vector['forms'][key]['data']['scope'];
  return ClinicalWorkspaceScope(
    family: raw['family'],
    feature: raw['feature'],
    action: raw['action'],
    recordId: raw['record_id'] == null ? null : '${raw['record_id']}',
  );
}

void main() {
  final corpus = readDocumentAdminCorpus();
  for (final company in corpus.keys) {
    test(
      'template and manual actual wire are company-scoped $company',
      () async {
        final vector = extras.copyExtras(corpus[company]);
        final transport = DocumentAdminTransport(company, vector);
        final session = await extras.extrasSession(company, transport);
        addTearDown(session.dispose);
        final modules = await session.api.workspaceCatalog();
        for (final feature in ['recipe_templates', 'manuals']) {
          final module = modules.singleWhere(
            (row) => row.key == 'administration/$feature',
          );
          final page = await session.api.workspaceList(module);
          expect(page.items, isNotEmpty);
          final detail = await session.api.workspaceDetail(
            module,
            page.items.first.id,
          );
          expect(detail.actions.map((item) => item.action), contains('edit'));
          for (final action in ['create', 'edit']) {
            final scope = documentAdminScope(vector, '${feature}_$action');
            final form = await session.api.formDefinition(
              ClinicalFormResource.workspace,
              id: scope.recordId,
              workspaceScope: scope,
            );
            expect(form.patientId, isNull);
            expect(form.workspaceScope!.patientId, isNull);
            if (feature == 'recipe_templates') {
              expect(form.recipe!.maxMedications, 80);
              expect(form.recipe!.manualIds, isEmpty);
              final options = await session.api.formOptions(
                ClinicalFormResource.workspace,
                workspaceScope: scope,
                resourceId: scope.recordId,
                field: 'producto',
              );
              expect(
                options.total,
                vector['options']['recipe_template_products']['meta']['total'],
              );
            } else {
              expect(form.uploads.single.field, 'archivo');
              expect(form.uploads.single.maximumBytes, 20 * 1024 * 1024);
              expect(form.uploads.single.extensions, ['pdf']);
              expect(form.uploads.single.required, action == 'create');
            }
          }
        }
        expect(extras.extrasWrites(transport), isEmpty);
      },
    );

    test(
      'template edit preserves full original medication text without patient/manual associations $company',
      () async {
        final vector = extras.copyExtras(corpus[company]);
        final transport = DocumentAdminTransport(
          company,
          vector,
          allowWrites: true,
        );
        final session = await extras.extrasSession(company, transport);
        addTearDown(session.dispose);
        final scope = documentAdminScope(vector, 'recipe_templates_edit');
        final state = ClinicalFormController(
          session,
          ClinicalFormResource.workspace,
          id: scope.recordId,
          workspaceScope: scope,
        );
        addTearDown(state.dispose);
        await state.load();
        final medications =
            state.values['medications'] as List<ClinicalMedicationLine>;
        state.change('observaciones', 'Edición explícita sintética');
        await state.submit(confirmationAccepted: true);
        final request = extras.extrasWrites(transport).single;
        final fields = jsonDecode(request.body!)['fields'] as Map;
        expect(
          fields['medications'],
          medications.map((line) => line.toJson()).toList(),
        );
        expect(
          fields.keys,
          unorderedEquals([
            'nombre',
            'diagnostico',
            'indicaciones_generales',
            'observaciones',
            'activa',
            'medications',
          ]),
        );
        expect(request.uri.queryParameters['record_id'], scope.recordId);
        expect(request.uri.queryParameters.containsKey('patient_id'), isFalse);
        expect(fields.containsKey('manuales'), isFalse);
        expect(state.savedId, scope.recordId);
        await state.submit();
        expect(extras.extrasWrites(transport), hasLength(1));
      },
    );
  }

  test('manual edit omission preserves original; explicit PDF replacement is bounded and wiped', () async {
    final vector = extras.copyExtras(corpus['hospital_mia']);
    final transport = DocumentAdminTransport(
      'hospital_mia',
      vector,
      allowWrites: true,
    );
    final session = await extras.extrasSession('hospital_mia', transport);
    addTearDown(session.dispose);
    final scope = documentAdminScope(vector, 'manuals_edit');
    final form = await session.api.formDefinition(
      ClinicalFormResource.workspace,
      id: scope.recordId,
      workspaceScope: scope,
    );
    await session.api.saveFormResult(form, {'descripcion': 'Sin reemplazar'});
    expect(
      utf8.decode(transport.multipartSnapshots.single),
      isNot(contains('filename=')),
    );
    final bytes = Uint8List.fromList(
      utf8.encode('%PDF-1.4\nSynthetic original PDF\n%%EOF'),
    );
    await session.api.saveFormResult(
      form,
      {'descripcion': 'Reemplazo explícito'},
      files: {
        'archivo': ClinicalPickedFile(
          name: 'manual-sintetico.pdf',
          bytes: bytes,
          mime: 'application/pdf',
        ),
      },
    );
    final captured = utf8.decode(transport.multipartSnapshots.last);
    expect(
      captured,
      contains('name="archivo"; filename="manual-sintetico.pdf"'),
    );
    expect(captured, contains('%PDF-1.4'));
    expect(
      extras
          .extrasWrites(transport)
          .last
          .binaryBody!
          .every((value) => value == 0),
      isTrue,
    );
    final prior = extras.extrasWrites(transport).length;
    for (final file in [
      ClinicalPickedFile(
        name: 'not.pdf',
        bytes: Uint8List(20 * 1024 * 1024 + 1),
        mime: 'application/pdf',
      ),
      ClinicalPickedFile(
        name: 'other.jpg',
        bytes: Uint8List.fromList([1]),
        mime: 'image/jpeg',
      ),
    ]) {
      await expectLater(
        session.api.saveFormResult(form, {}, files: {'archivo': file}),
        throwsA(isA<ClinicalFailure>()),
      );
    }
    expect(extras.extrasWrites(transport).length, prior);
  });

  test('admin document schema refuses unrelated source, patient, limits or attachment associations', () async {
    final original = corpus['hospital_mia'];
    for (final modify in <void Function(Map<String, dynamic>)>[
      (data) => data['recipe']['max_medications'] = 100,
      (data) => data['recipe']['manual_ids'] = [1],
      (data) => data['scope']['patient_id'] = 1,
      (data) => data['source_company'] = fixturesCompany('medical_spa'),
    ]) {
      final vector = extras.copyExtras(original);
      modify(vector['forms']['recipe_templates_edit']['data']);
      final transport = DocumentAdminTransport('hospital_mia', vector);
      final session = await extras.extrasSession('hospital_mia', transport);
      final scope = documentAdminScope(vector, 'recipe_templates_edit');
      await expectLater(
        session.api.formDefinition(
          ClinicalFormResource.workspace,
          id: scope.recordId,
          workspaceScope: scope,
        ),
        throwsA(isA<ClinicalFailure>()),
      );
      expect(extras.extrasWrites(transport), isEmpty);
      session.dispose();
    }
    for (final modify in <void Function(Map<String, dynamic>)>[
      (data) => data['uploads'][0]['max_bytes'] = 30 * 1024 * 1024,
      (data) => data['uploads'][0]['allowed_extensions'] = ['.pdf', '.jpg'],
      (data) => data['uploads'][0]['required'] = true,
      (data) => data['multipart_max_bytes'] = 64 * 1024 * 1024,
    ]) {
      final vector = extras.copyExtras(original);
      modify(vector['forms']['manuals_edit']['data']);
      final transport = DocumentAdminTransport('hospital_mia', vector);
      final session = await extras.extrasSession('hospital_mia', transport);
      final scope = documentAdminScope(vector, 'manuals_edit');
      await expectLater(
        session.api.formDefinition(
          ClinicalFormResource.workspace,
          id: scope.recordId,
          workspaceScope: scope,
        ),
        throwsA(isA<ClinicalFailure>()),
      );
      session.dispose();
    }
  });
}

Map<String, dynamic> fixturesCompany(String slug) => {
  'slug': slug,
  'name': slug,
  'initial': 'S',
};
