// Real Django HTTP response corpus generated with synthetic data/policy only.
import 'dart:convert';
import 'dart:io';

import 'package:clinica_mobile/src/clinical_api.dart';
import 'package:clinica_mobile/src/clinical_form_models.dart';
import 'package:clinica_mobile/src/models.dart';
import 'package:flutter_test/flutter_test.dart';

Map<String, dynamic> readHistoryCorpus() => jsonDecode(
  utf8.decode(
    gzip.decode(
      base64Decode(
        File('test/fixtures/backend_synthetic_history_contract.json.gz.b64')
            .readAsStringSync()
            .trim(),
      ),
    ),
  ),
) as Map<String, dynamic>;

class HistoryCorpusVault implements DeviceCredentialVault {
  @override
  Future<String?> read(Uri origin, String username, String company) async =>
      null;
  @override
  Future<void> write(
    Uri origin,
    String username,
    String company,
    String value,
  ) async {}
}

class HistoryCorpusTransport implements ClinicalTransport {
  HistoryCorpusTransport(this.vector, {this.allowWrites = true});
  final Map<String, dynamic> vector;
  final bool allowWrites;
  String? selectedSchema;
  bool locked = false;
  final requests = <ClinicalRequest>[];
  @override
  Future<ClinicalResponse> send(ClinicalRequest request) async {
    requests.add(request);
    final path = request.uri.path;
    Map<String, dynamic> value;
    if (path.endsWith('/auth/login/')) {
      value = vector['login'] as Map<String, dynamic>;
    } else if (path.endsWith('/bootstrap/')) {
      value = vector['bootstrap'] as Map<String, dynamic>;
    } else if (path.endsWith('/auth/logout/')) {
      value = {'ok': true};
    } else if (path.endsWith('/record/general/')) {
      value = vector['general'] as Map<String, dynamic>;
    } else if (path.endsWith('/record/')) {
      value = vector['record'] as Map<String, dynamic>;
    } else if (path.endsWith('/notes/')) {
      value = vector['notes'] as Map<String, dynamic>;
    } else {
      final match = RegExp(r'/notes/specialty/([a-z_]+)/(?:([0-9]+)/)?')
          .firstMatch(path);
      if (match == null) throw StateError('Unexpected synthetic history route');
      final prefix = match.group(1) == 'enfermeria' ? 'nurse' : 'capillary';
      if (path.endsWith('/form/')) {
        value =
            vector[selectedSchema ??
                    '${prefix}_${match.group(2) == null ? 'create' : 'edit'}']
                as Map<String, dynamic>;
      } else if (request.method == 'POST') {
        if (!allowWrites) throw StateError('Rendering QA never submits notes');
        value =
            vector[match.group(2) == null ? 'saved' : 'edited']
                as Map<String, dynamic>;
      } else {
        value =
            vector[locked && prefix == 'nurse'
                    ? 'locked_detail'
                    : '${prefix}_detail']
                as Map<String, dynamic>;
      }
    }
    return ClinicalResponse(200, const {
      'content-type': 'application/json',
    }, utf8.encode(jsonEncode(value)));
  }
}

void main() {
  final corpus = readHistoryCorpus();
  for (final company in clinicCompanies) {
    test(
      'Corpus Django real sintético expediente/notas es compatible ${company.slug}',
      () async {
        final vector = corpus[company.slug] as Map<String, dynamic>,
            transport = HistoryCorpusTransport(vector);
        final expiry = DateTime.parse(vector['login']['expires_at'] as String);
        final api = ClinicalApiClient(
          config: ClinicalApiConfig.parse(
            'https://history-qa.example',
            enabled: true,
          ),
          transport: transport,
          vault: HistoryCorpusVault(),
          now: () => expiry.subtract(const Duration(hours: 8)),
        );
        final grant = await api.login(
          company: company.slug,
          username: 'synthetic',
          password: 'synthetic',
          isCurrent: () => true,
        );
        api.activate(grant);
        final bootstrap = await api.bootstrap();
        expect(bootstrap.capabilities.clinicalRecordRead, isTrue);
        final patientId = '${vector['record']['data']['patient']['id']}';
        final hub = await api.clinicalRecord(patientId);
        expect(hub.patientId, patientId);
        expect(hub.canReadGeneral, isTrue);
        final general = await api.clinicalGeneral(patientId);
        expect(general.available, isTrue);
        expect(general.sections, isNotEmpty);
        final list = await api.clinicalNotes(patientId);
        expect(list.items.length, 2);
        final nurseId = '${vector['nurse_detail']['data']['id']}',
            capillaryId = '${vector['capillary_detail']['data']['id']}';
        final nurseScope = ClinicalNoteScope(
          patientId: patientId,
          type: 'enfermeria',
        );
        final nurse = await api.clinicalNote(nurseScope, nurseId);
        expect(nurse.sections, isNotEmpty);
        expect(nurse.summary.canEdit, isTrue);
        transport.locked = true;
        final locked = await api.clinicalNote(nurseScope, nurseId);
        expect(locked.summary.locked, isTrue);
        expect(locked.summary.canEdit, isFalse);
        transport.locked = false;
        final create = await api.formDefinition(
          ClinicalFormResource.note,
          noteScope: nurseScope,
        );
        expect(create.patientName, hub.patientName);
        expect(create.submitConfirmation, isNotNull);
        final edit = await api.formDefinition(
          ClinicalFormResource.note,
          id: nurseId,
          noteScope: nurseScope,
        );
        expect(edit.noteScope?.patientId, patientId);
        expect(
          await api.saveForm(create, {
            'fecha_atencion': '2030-01-04T10:00',
            'observaciones': 'Texto ficticio',
            'estado': 'borrador',
          }),
          nurseId,
        );
        expect(
          await api.saveForm(edit, {
            'observaciones': 'Texto ficticio actualizado',
          }),
          nurseId,
        );
        final capillaryScope = ClinicalNoteScope(
          patientId: patientId,
          type: 'capilar',
        );
        final capillary = await api.clinicalNote(capillaryScope, capillaryId);
        expect(capillary.sections, isNotEmpty);
        for (final variant in [
          'capillary_create',
          'capillary_edit',
          'capillary_next',
        ]) {
          transport.selectedSchema = variant;
          final schema = await api.formDefinition(
            ClinicalFormResource.note,
            id: variant == 'capillary_edit' ? capillaryId : null,
            noteScope: capillaryScope,
          );
          expect(
            schema.fields.any((f) => f.name == 'datos_especialidad'),
            isFalse,
          );
          if (variant == 'capillary_next') {
            expect(schema.fields.any((f) => f.enabledIf != null), isTrue);
          }
        }
        expect(
          transport.requests.any((request) => request.method == 'DELETE'),
          isFalse,
        );
      },
    );
  }
}
