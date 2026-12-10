// These fixture responses were emitted by the real Django native views against
// a synthetic in-memory QA database and approved device-policy source. Session
// tokens were replaced before export; no real records or usable secrets exist.
import 'dart:convert';
import 'dart:io';

import 'package:clinica_mobile/src/clinical_api.dart';
import 'package:clinica_mobile/src/models.dart';
import 'package:flutter_test/flutter_test.dart';

class _Vault implements DeviceCredentialVault {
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

class _BackendCorpus implements ClinicalTransport {
  _BackendCorpus(this.responses);
  final Map<String, dynamic> responses;
  @override
  Future<ClinicalResponse> send(ClinicalRequest request) async {
    final path = request.uri.path;
    final key = path.endsWith('/auth/login/')
        ? 'login'
        : path.endsWith('/bootstrap/')
        ? 'bootstrap'
        : path.endsWith('/patients/')
        ? 'patients'
        : RegExp(r'/patients/[0-9]+/$').hasMatch(path)
        ? 'patient_detail'
        : path.endsWith('/agenda/')
        ? 'agenda'
        : RegExp(r'/agenda/[0-9]+/$').hasMatch(path)
        ? 'appointment_detail'
        : null;
    final value = key == null ? {'ok': true} : responses[key];
    return ClinicalResponse(200, const {
      'content-type': 'application/json',
    }, utf8.encode(jsonEncode(value)));
  }
}

void main() {
  final corpus = jsonDecode(
    File('test/fixtures/backend_synthetic_contract.json').readAsStringSync(),
  ) as Map<String, dynamic>;
  for (final company in clinicCompanies) {
    test(
      'JSON Django real sintético es compatible con Dart: ${company.slug}',
      () async {
        final vector = corpus[company.slug] as Map<String, dynamic>;
        final expires = DateTime.parse(vector['login']['expires_at'] as String);
        final api = ClinicalApiClient(
          config: ClinicalApiConfig.parse(
            'https://native-qa.example',
            enabled: true,
          ),
          transport: _BackendCorpus(vector),
          vault: _Vault(),
          now: () => expires.subtract(const Duration(hours: 8)),
        );
        final grant = await api.login(
          company: company.slug,
          username: 'synthetic-corpus',
          password: 'synthetic',
          isCurrent: () => true,
        );
        api.activate(grant);
        final bootstrap = await api.bootstrap();
        expect(bootstrap.company.slug, company.slug);
        final patients = await api.patients();
        expect(patients.items, hasLength(1));
        final person = await api.patientDetail(patients.items.single.id);
        expect(person['name'], vector['patient_detail']['data']['name']);
        final day = vector['agenda']['meta']['selected_date'] as String;
        final agenda = await api.agenda(date: day);
        expect(agenda.items, hasLength(1));
        final appointment = await api.appointmentDetail(agenda.items.single.id);
        expect(appointment.virtual, isTrue);
        expect(appointment.paid, isTrue);
        expect(clinicDate(appointment.displayStart), day);
        expect(
          appointment.displayEnd.isAfter(appointment.displayStart),
          isTrue,
        );
        await api.logout();
        expect(api.hasSession, isFalse);
      },
    );
  }
}
