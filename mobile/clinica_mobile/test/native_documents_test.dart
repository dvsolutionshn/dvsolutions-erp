import 'dart:async';
import 'dart:convert';
import 'dart:typed_data';

import 'package:clinica_mobile/src/clinical_api.dart';
import 'package:clinica_mobile/src/clinical_files.dart';
import 'package:clinica_mobile/src/clinical_form_models.dart';
import 'package:clinica_mobile/src/clinical_form_state.dart';
import 'package:clinica_mobile/src/clinical_state.dart';
import 'package:clinica_mobile/src/models.dart';
import 'package:flutter_test/flutter_test.dart';

import 'native_api_client_test.dart' as fixtures;

Map<String, dynamic> documentBootstrap([String company = 'hospital_mia']) =>
    fixtures.testBootstrap(company)
      ..['capabilities'] = {
        'patients_list': true,
        'patient_detail': false,
        'agenda_read': true,
        'recipes_read': true,
        'recipe_create': true,
        'recipe_pdf': true,
        'clinical_documents_read': true,
        'clinical_documents_create': true,
        'clinical_manuals_read': true,
      };
Map<String, dynamic> documentEnvelope(
  Object data, [
  String company = 'hospital_mia',
]) => {'ok': true, 'company': fixtures.testCompany(company), 'data': data};
Map<String, dynamic> documentPage(
  Map<String, dynamic> data, [
  String company = 'hospital_mia',
]) => {
  ...documentEnvelope(data, company),
  'meta': {
    'page': 1,
    'page_size': 25,
    'total': 1,
    'has_more': false,
    'next_page': null,
    'projection': 'authorized',
  },
};
Map<String, dynamic> recipeLine({
  String? product,
  String name = 'Medicamento sintético',
}) => {
  'producto_id': product == null ? null : int.parse(product),
  'medicamento_manual': product == null ? name : '',
  'cantidad': '1',
  'indicaciones': 'Indicaciones sintéticas',
  'observaciones': '',
  'nombre': name,
};
Map<String, dynamic> recipeSummary() => {
  'id': 7,
  'patient_id': 1,
  'date': '2026-12-10',
  'diagnosis': 'Receta sintética',
  'can_pdf': true,
  'can_share': true,
};
Map<String, dynamic> documentItem({
  String kind = 'examen',
  bool download = true,
}) => {
  'id': 8,
  'patient_id': 1,
  'kind': kind,
  'category': kind == 'documento' ? 'laboratorio' : '',
  'title': 'Documento sintético',
  'occurred_at': '2026-12-10',
  'created_at': '2026-12-10T10:00:00',
  'status': '',
  'status_label': '',
  'description': 'Descripción sintética',
  'metadata': <Object>[],
  'files': [
    {
      'part': 'archivo',
      'label': 'Archivo',
      'extension': '.pdf',
      'mime_type': 'application/pdf',
      'size': 15,
      'max_read_bytes': 33554432,
      'too_large': false,
      'available': true,
      'can_view': download,
      'can_download': download,
      'can_share': download,
    },
  ],
};
Map<String, dynamic> documentSchema({
  bool recipe = true,
  String company = 'hospital_mia',
  String kind = 'examen',
  String category = '',
}) => documentEnvelope({
  'schema_version': 1,
  'resource_id': null,
  'revision': 'a' * 64,
  'submission_key': 'b' * 32,
  'scope': {
    'patient_id': 1,
    if (recipe) 'namespace': 'recipe',
    if (!recipe) 'kind': kind,
    if (!recipe) 'category': category,
  },
  'patient': {'id': 1, 'name': 'Paciente sintético'},
  'sections': [
    {
      'title': recipe ? 'Datos de la receta' : 'Datos del documento',
      'fields': recipe
          ? [
              {
                'name': 'fecha',
                'label': 'Fecha',
                'type': 'date',
                'required': true,
                'value': '2026-12-10',
              },
              {
                'name': 'diagnostico',
                'label': 'Diagnóstico',
                'type': 'textarea',
                'required': false,
                'value': '',
              },
              {
                'name': 'indicaciones',
                'label': 'Indicaciones',
                'type': 'textarea',
                'required': false,
                'value': '',
              },
              {
                'name': 'observaciones',
                'label': 'Observaciones',
                'type': 'textarea',
                'required': false,
                'value': '',
              },
            ]
          : [
              {
                'name': 'titulo',
                'label': 'Título',
                'type': 'text',
                'required': true,
                'value': '',
              },
              {
                'name': 'descripcion',
                'label': 'Descripción',
                'type': 'textarea',
                'required': false,
                'value': '',
              },
            ],
    },
  ],
  if (recipe)
    'recipe': {
      'medications': <Object>[],
      'manual_ids': <Object>[],
      'catalogue_enabled': company != 'hospital_mia',
      'max_medications': 80,
    },
  if (!recipe)
    'uploads': [
      {
        'name': 'archivo',
        'label': 'Archivo',
        'required': true,
        'max_bytes': 31457280,
        'allowed_extensions': ['.pdf', '.jpg'],
        'content_types': ['application/pdf', 'image/jpeg'],
        'media_kind': 'file',
      },
    ],
  if (!recipe) 'multipart_max_bytes': 33554432,
}, company);

fixtures.FakeClinicalTransport documentTransport({
  String company = 'hospital_mia',
  FutureOr<ClinicalResponse?> Function(ClinicalRequest)? override,
}) => fixtures.FakeClinicalTransport((request) async {
  final custom = await override?.call(request);
  if (custom != null) return custom;
  final path = request.uri.path;
  if (path.endsWith('/auth/login/')) {
    return fixtures.jsonResponse(fixtures.testLogin(company));
  }
  if (path.endsWith('/bootstrap/')) {
    return fixtures.jsonResponse(documentBootstrap(company));
  }
  if (path.endsWith('/auth/logout/')) {
    return fixtures.jsonResponse({'ok': true});
  }
  if (path.endsWith('/patients/')) {
    final value = fixtures.testPatients(slug: company, detail: false);
    value['data']['items'][0]['can_view_recipes'] = true;
    value['data']['items'][0]['can_view_documents'] = true;
    return fixtures.jsonResponse(value);
  }
  if (path.endsWith('/agenda/')) {
    return fixtures.jsonResponse(fixtures.testAgenda(slug: company));
  }
  if (path.endsWith('/recipes/form/')) {
    return fixtures.jsonResponse(documentSchema(company: company));
  }
  if (path.endsWith('/recipes/options/')) {
    return fixtures.jsonResponse(
      documentPage({
        'items': [
          {'id': 9, 'label': 'Opción sintética'},
        ],
      }, company),
    );
  }
  if (path.endsWith('/recipes/templates/9/')) {
    return fixtures.jsonResponse(
      documentEnvelope({
        'id': 9,
        'label': 'Plantilla sintética',
        'diagnostico': 'Diagnóstico de plantilla',
        'indicaciones_generales': 'Indicaciones de plantilla',
        'observaciones': '',
        'medications': [recipeLine(name: 'Línea de plantilla')],
      }, company),
    );
  }
  if (path.endsWith('/recipes/7/')) {
    return fixtures.jsonResponse(
      documentEnvelope({
        ...recipeSummary(),
        'instructions': 'Indicaciones generales',
        'observations': 'Observación sintética',
        'medications': [recipeLine()],
        'manuals': <Object>[],
      }, company),
    );
  }
  if (path.endsWith('/recipes/')) {
    return fixtures.jsonResponse(
      request.method == 'POST'
          ? documentEnvelope({'id': 7, 'saved': true}, company)
          : documentPage({
              'patient': {'id': 1, 'name': 'Paciente sintético'},
              'items': [recipeSummary()],
            }, company),
    );
  }
  if (path.endsWith('/documents/examen/form/')) {
    return fixtures.jsonResponse(
      documentSchema(recipe: false, company: company),
    );
  }
  if (path.endsWith('/documents/catalog/')) {
    return fixtures.jsonResponse(
      documentEnvelope({
        'patient': {'id': 1, 'name': 'Paciente sintético'},
        'can_create': true,
        'kinds': [
          {'key': 'examen', 'label': 'Exámenes', 'can_create': true},
        ],
        'categories': [
          {'key': 'laboratorio', 'label': 'Laboratorio'},
        ],
      }, company),
    );
  }
  if (path.endsWith('/documents/examen/8/')) {
    return fixtures.jsonResponse(documentEnvelope(documentItem(), company));
  }
  if (path.endsWith('/documents/examen/') && request.method == 'POST') {
    return fixtures.jsonResponse(
      documentEnvelope({'id': 8, 'saved': true}, company),
    );
  }
  if (path.endsWith('/documents/')) {
    return fixtures.jsonResponse(
      documentPage({
        'patient': {'id': 1, 'name': 'Paciente sintético'},
        'can_create': true,
        'items': [documentItem()],
        'kinds': [
          {'key': 'examen', 'label': 'Exámenes', 'can_create': true},
          {'key': 'evolucion', 'label': 'Evolución', 'can_create': true},
          {
            'key': 'consentimiento',
            'label': 'Consentimientos',
            'can_create': true,
          },
          {'key': 'documento', 'label': 'Documentos', 'can_create': true},
        ],
        'categories': [
          {'key': 'laboratorio', 'label': 'Laboratorio'},
        ],
      }, company),
    );
  }
  if (path.endsWith('/pdf/') || path.endsWith('/file/')) {
    return ClinicalResponse(200, {
      'content-type': 'application/pdf',
      'x-clinica-company': company,
    }, utf8.encode('%PDF-synthetic'));
  }
  throw StateError('Unexpected synthetic request');
});
Future<ClinicalSessionController> documentSession(
  fixtures.FakeClinicalTransport transport, {
  String company = 'hospital_mia',
}) async {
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
  );
  session.selectedCompany = company;
  await session.login(username: 'qa', password: 'synthetic');
  expect(session.ready, true);
  return session;
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  for (final company in clinicCompanies) {
    test('Receta y documentos nativos scope ${company.slug}', () async {
      var encodedMultipart = '';
      final transport = documentTransport(
            company: company.slug,
            override: (request) {
              if (request.binaryBody != null) {
                encodedMultipart = latin1.decode(request.binaryBody!);
              }
              return null;
            },
          ),
          session = await documentSession(transport, company: company.slug);
      addTearDown(session.dispose);
      final recipes = await session.api.recipes('1');
      expect(recipes.items.single.id, '7');
      final recipe = await session.api.recipe('1', '7');
      expect(recipe.sections.length, 2);
      final form = ClinicalFormController(
        session,
        ClinicalFormResource.recipe,
        patientId: '1',
      );
      addTearDown(form.dispose);
      await form.load();
      expect(
        form.definition!.recipe!.catalogueEnabled,
        company.slug != 'hospital_mia',
      );
      form.change('diagnostico', 'Diagnóstico escrito');
      form.change('medications', const [
        ClinicalMedicationLine(
          manual: 'Manual sintético',
          quantity: '2',
          instructions: 'Indicación',
        ),
      ]);
      form.change('manuales', const ['9']);
      await form.submit();
      expect(form.savedId, '7');
      final write = transport.requests.lastWhere(
        (r) => r.method == 'POST' && r.uri.path.endsWith('/recipes/'),
      );
      final fields = jsonDecode(write.body!)['fields'];
      expect(fields['medications'][0]['producto_id'], null);
      expect(fields['manuales'], [9]);
      expect(fields['diagnostico'], 'Diagnóstico escrito');
      final documents = await session.api.documents('1', kind: 'examen');
      expect(documents.items.single.kind, 'examen');
      final detail = await session.api.document('1', 'examen', '8');
      expect(detail.summary.files.single.canShare, true);
      final upload = ClinicalFormController(
        session,
        ClinicalFormResource.document,
        patientId: '1',
        documentKind: 'examen',
        documentCategory: '',
      );
      addTearDown(upload.dispose);
      await upload.load();
      upload.change('titulo', 'Examen QA');
      final selected = ClinicalPickedFile(
        name: 'sintetico.pdf',
        bytes: Uint8List.fromList(utf8.encode('%PDF-synthetic')),
        mime: 'application/pdf',
      );
      upload.attachUpload('archivo', selected);
      await upload.submit();
      expect(upload.savedId, '8');
      final multipart = transport.requests.lastWhere(
        (r) => r.binaryBody != null,
      );
      final text = encodedMultipart;
      expect(multipart.binaryBody!.every((byte) => byte == 0), true);
      expect(text, contains('name="fields"'));
      expect(text, contains('name="revision"'));
      expect(text, contains('name="submission_key"'));
      expect(text, contains('name="archivo"; filename="sintetico.pdf"'));
      expect(text, contains('"titulo":"Examen QA"'));
      expect(selected.bytes.every((byte) => byte == 0), true);
      final pdf = await session.api.recipePdf('1', '7');
      expect(pdf.mime, 'application/pdf');
      pdf.clear();
      expect(pdf.bytes.every((v) => v == 0), true);
    });
  }
  test('Binary company, redirect y MIME inválidos nunca se entregan', () async {
    for (final fault in ['company', 'redirect', 'mime', 'partial']) {
      final transport = documentTransport(
        override: (request) => request.uri.path.endsWith('/pdf/')
            ? ClinicalResponse(
                fault == 'redirect'
                    ? 302
                    : fault == 'partial'
                    ? 206
                    : 200,
                {
                  'content-type': fault == 'mime'
                      ? 'text/html'
                      : 'application/pdf',
                  'x-clinica-company': fault == 'company'
                      ? 'medical_spa'
                      : 'hospital_mia',
                },
                utf8.encode('%PDF-synthetic'),
              )
            : null,
      );
      final session = await documentSession(transport);
      addTearDown(session.dispose);
      await expectLater(
        session.api.recipePdf('1', '7'),
        throwsA(isA<ClinicalFailure>()),
      );
    }
  });
  test(
    'Sesión y scope ajenos rechazan recetas/formularios antes de mostrar datos',
    () async {
      final transport = documentTransport(
        override: (request) {
          if (request.uri.path.endsWith('/recipes/form/')) {
            final data = documentSchema();
            data['data']['scope']['patient_id'] = 2;
            return fixtures.jsonResponse(data);
          }
          return null;
        },
      );
      final session = await documentSession(transport);
      addTearDown(session.dispose);
      await expectLater(
        session.api.formDefinition(ClinicalFormResource.recipe, patientId: '1'),
        throwsA(isA<ClinicalFailure>()),
      );
      expect(
        transport.requests.where(
          (r) => r.method == 'POST' && !r.uri.path.endsWith('/login/'),
        ),
        isEmpty,
      );
    },
  );
  test('Multipart ambiguo conserva intención, bloquea doble toque y descarta bytes al suspender', () async {
    final pending = Completer<ClinicalResponse>();
    final transport = documentTransport(
      override: (r) =>
          r.method == 'POST' && r.uri.path.endsWith('/documents/examen/')
          ? pending.future
          : null,
    );
    final session = await documentSession(transport);
    addTearDown(session.dispose);
    final form = ClinicalFormController(
      session,
      ClinicalFormResource.document,
      patientId: '1',
      documentKind: 'examen',
      documentCategory: '',
    );
    addTearDown(form.dispose);
    await form.load();
    form.change('titulo', 'QA');
    final data = Uint8List.fromList(utf8.encode('%PDF-private-synthetic'));
    form.attachUpload(
      'archivo',
      ClinicalPickedFile(name: 'qa.pdf', bytes: data, mime: 'application/pdf'),
    );
    final first = form.submit();
    await form.submit();
    expect(transport.requests.where((r) => r.binaryBody != null).length, 1);
    session.suspend();
    expect(form.uploads, isEmpty);
    expect(data.every((b) => b == 0), true);
    pending.complete(
      fixtures.jsonResponse(documentEnvelope({'id': 8, 'saved': true})),
    );
    await first;
    expect(form.savedId, isNull);
    expect(session.saveWarning?.resource, ClinicalFormResource.document);
  });
}
