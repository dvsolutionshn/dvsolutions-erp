import 'dart:convert';
import 'dart:io';

import 'package:clinica_mobile/src/clinical_api.dart';
import 'package:clinica_mobile/src/clinical_form_models.dart';
import 'package:clinica_mobile/src/clinical_state.dart';
import 'package:clinica_mobile/src/models.dart';
import 'package:flutter_test/flutter_test.dart';

import 'native_api_client_test.dart' as fixtures;

Map<String, dynamic> readDocumentCorpus() => jsonDecode(
  utf8.decode(
    gzip.decode(
      base64Decode(
        File('test/fixtures/backend_synthetic_documents_contract.json.gz.b64')
            .readAsStringSync()
            .trim(),
      ),
    ),
  ),
) as Map<String, dynamic>;

class DocumentCorpusTransport implements ClinicalTransport {
  DocumentCorpusTransport(this.company, this.vector);
  final String company;
  final Map<String, dynamic> vector;
  final requests = <ClinicalRequest>[];
  @override
  Future<ClinicalResponse> send(ClinicalRequest request) async {
    requests.add(request);
    final path = request.uri.path;
    Map<String, dynamic> value;
    if (path.endsWith('/auth/login/')) {
      value = fixtures.testLogin(company);
    } else if (path.endsWith('/auth/logout/')) {
      value = {'ok': true};
    } else if (path.endsWith('/bootstrap/')) {
      value = vector['bootstrap'];
    } else if (path.endsWith('/patients/')) {
      value = vector['patients'];
    } else if (request.method == 'POST') {
      throw StateError('Wire/render corpus never performs clinical writes');
    } else if (path.endsWith('/recipes/form/')) {
      value = vector['recipe_create'];
    } else if (path.endsWith('/recipes/options/')) {
      value = vector['recipe_options'][request.uri.queryParameters['field']];
    } else if (path.contains('/recipes/templates/')) {
      value = vector['recipe_template'];
    } else if (path.endsWith('/recipes/')) {
      value = vector['recipe_list'];
    } else if (RegExp(r'/recipes/[0-9]+/$').hasMatch(path)) {
      value = vector['recipe_detail'];
    } else if (path.endsWith('/documents/catalog/')) {
      value = vector['document_catalog'];
    } else if (path.endsWith('/documents/')) {
      value =
          vector['docs_list_${request.uri.queryParameters['kind'] ?? 'examen'}'];
    } else if (path.contains('/documents/')) {
      final kind = RegExp(r'/documents/([a-z]+)/').firstMatch(path)!.group(1)!;
      value = path.endsWith('/form/')
          ? vector[kind == 'documento'
                ? 'docs_form_documento_${request.uri.queryParameters['category'] ?? 'documento'}'
                : 'docs_form_$kind']
          : vector['docs_detail_$kind'];
    } else if (path.endsWith('/manuals/')) {
      value = vector['manual_list'];
    } else if (RegExp(r'/manuals/[0-9]+/$').hasMatch(path)) {
      value = vector['manual_detail'];
    } else {
      throw StateError('Unexpected synthetic document route');
    }
    return ClinicalResponse(200, {
      'content-type': 'application/json',
    }, utf8.encode(jsonEncode(value)));
  }
}

Future<ClinicalSessionController> documentCorpusSession(
  String company,
  DocumentCorpusTransport transport,
) async {
  final session = ClinicalSessionController(
    ClinicalApiClient(
      config: ClinicalApiConfig.parse(
        'https://clinic.example.test',
        enabled: true,
      ),
      transport: transport,
      vault: fixtures.MemoryDeviceVault(),
      now: () => fixtures.testNow,
    ),
  )..selectedCompany = company;
  await session.login(username: 'qa', password: 'synthetic');
  return session;
}

void main() {
  final corpus = readDocumentCorpus();
  for (final company in clinicCompanies) {
    test(
      'DTO de recetas/documentos coincide con HTTP Django real sintético ${company.slug}',
      () async {
        final vector = corpus[company.slug] as Map<String, dynamic>,
            transport = DocumentCorpusTransport(company.slug, vector);
        final api = ClinicalApiClient(
          config: ClinicalApiConfig.parse(
            'https://clinic.example.test',
            enabled: true,
          ),
          transport: transport,
          vault: fixtures.MemoryDeviceVault(),
          now: () => fixtures.testNow,
        );
        final grant = await api.login(
          company: company.slug,
          username: 'qa',
          password: 'synthetic',
          isCurrent: () => true,
        );
        api.activate(grant);
        final bootstrap = await api.bootstrap();
        expect(bootstrap.capabilities.recipesRead, true);
        final patientId = '${vector['recipe_create']['data']['patient']['id']}';
        final recipes = await api.recipes(patientId);
        expect(recipes.items, isNotEmpty);
        final recipe = await api.recipe(patientId, recipes.items.first.id);
        expect(recipe.sections, isNotEmpty);
        final form = await api.formDefinition(
          ClinicalFormResource.recipe,
          patientId: patientId,
        );
        expect(form.recipe!.catalogueEnabled, company.slug != 'hospital_mia');
        expect(form.patientId, patientId);
        for (final field in ['producto', 'plantilla', 'manual']) {
          await api.recipeOptions(patientId, field);
        }
        final templateId = '${vector['recipe_template']['data']['id']}';
        expect(
          (await api.recipeTemplate(patientId, templateId)).medications,
          isNotEmpty,
        );
        final catalog = await api.documentCreationCatalog(patientId);
        expect(catalog.kinds.length, 4);
        for (final kind in clinicalKinds) {
          final list = await api.documents(patientId, kind: kind);
          expect(list.items, isNotEmpty);
          expect(
            (await api.document(patientId, kind, list.items.first.id)).sections,
            isNotEmpty,
          );
          if (kind != 'documento') {
            final schema = await api.formDefinition(
              ClinicalFormResource.document,
              patientId: patientId,
              documentKind: kind,
              documentCategory: '',
            );
            expect(schema.uploads, isNotEmpty);
          }
        }
        for (final category in catalog.categories) {
          final schema = await api.formDefinition(
            ClinicalFormResource.document,
            patientId: patientId,
            documentKind: 'documento',
            documentCategory: category.value,
          );
          expect(schema.documentCategory, category.value);
          expect(schema.patientId, patientId);
        }
        final manuals = await api.manuals();
        expect(manuals.items, isNotEmpty);
        expect(
          (await api.manual(manuals.items.first.id)).summary.files,
          isNotEmpty,
        );
        expect(
          transport.requests.where(
            (r) => r.method == 'POST' && !r.uri.path.endsWith('/login/'),
          ),
          isEmpty,
        );
        api.clearSession();
      },
    );
  }
}

const clinicalKinds = ['examen', 'evolucion', 'consentimiento', 'documento'];
