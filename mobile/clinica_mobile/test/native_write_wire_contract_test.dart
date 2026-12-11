import 'dart:convert';
import 'dart:io';

import 'package:clinica_mobile/src/clinical_form_models.dart';
import 'package:clinica_mobile/src/models.dart';
import 'package:flutter_test/flutter_test.dart';

import 'native_api_client_test.dart' as fixtures;

Map<String, dynamic> readNativeWriteCorpus() => jsonDecode(
  utf8.decode(
    gzip.decode(
      base64Decode(
        File('test/fixtures/backend_synthetic_write_contract.json.gz.b64')
            .readAsStringSync()
            .trim(),
      ),
    ),
  ),
) as Map<String, dynamic>;

void main() {
  final corpus = readNativeWriteCorpus();
  for (final company in clinicCompanies) {
    test(
      'Schema/guardado Django real sintético es compatible con Dart ${company.slug}',
      () async {
        final vector = corpus[company.slug] as Map<String, dynamic>;
        final transport = fixtures.FakeClinicalTransport((request) {
          if (request.uri.path.endsWith('/auth/login/')) {
            return fixtures.jsonResponse(fixtures.testLogin(company.slug));
          }
          final prefix = request.uri.path.contains('/patients/')
              ? 'patient'
              : 'appointment';
          if (request.uri.path.endsWith('/form/')) {
            return fixtures.jsonResponse(
              vector['${prefix}_${RegExp(r'/(patients|agenda)/[0-9]+/').hasMatch(request.uri.path) ? 'edit' : 'create'}']
                  as Map<String, dynamic>,
            );
          }
          return fixtures.jsonResponse(
            vector['${prefix}_saved'] as Map<String, dynamic>,
          );
        });
        final api = fixtures.testClient(transport);
        await fixtures.authenticate(api, company: company.slug);
      for (final resource in [ClinicalFormResource.patient, ClinicalFormResource.appointment]) {
          final prefix = resource == ClinicalFormResource.patient
              ? 'patient'
              : 'appointment';
          final id = '${vector['${prefix}_edit']['data']['resource_id']}';
          final create = await api.formDefinition(
            resource,
            date: resource == ClinicalFormResource.appointment
                ? '2030-01-04'
                : null,
          );
          final edit = await api.formDefinition(resource, id: id);
          expect(create.id, isNull);
          expect(edit.id, id);
          expect(create.sections.length, greaterThan(1));
          expect(create.fields.any((field) => field.type == 'boolean'), isTrue);
          expect(
            create.fields.any((field) => field.name.contains('foto')),
            isFalse,
          );
          final body = <String, Object?>{};
          for (final field in edit.fields.where((field) => !field.readOnly)) {
            body[field.name] = field.value is ClinicalRelationOption
                ? (field.value as ClinicalRelationOption).id
                : field.value ?? '';
          }
          expect(await api.saveForm(create, body), id);
          expect(await api.saveForm(edit, body), id);
          final last = jsonDecode(transport.requests.last.body!) as Map;
          expect(last.keys.toSet(), {'fields', 'revision', 'submission_key'});
          expect(
            last['fields'].values.every(
              (value) => value is String || value is bool || value is List,
            ),
            isTrue,
          );
          if (resource == ClinicalFormResource.appointment) {
            expect(last['fields']['virtual'], isTrue);
            expect(last['fields']['pagada'], isTrue);
            expect(last['fields']['periodo_cita'], 'AM');
            expect(last['fields']['fecha_cita'], '2030-01-04');
            expect(last['fields'].containsKey('crear_serie'), isFalse);
            expect(last['fields'].containsKey('detalles_agenda'), isFalse);
          }
        }
      },
    );
  }
}
