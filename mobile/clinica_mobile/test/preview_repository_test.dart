import 'dart:convert';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:clinica_mobile/src/models.dart';
import 'package:clinica_mobile/src/preview_repository.dart';

void main() {
  test('Sólo están las cuatro empresas autorizadas', () {
    expect(clinicCompanies.map((company) => company.slug).toSet(), {
      'hospital_mia',
      'medical_spa',
      'luque_aestetic',
      'serviciosmedicos',
    });
    expect(
      () => PreviewRepository().load(
        const ClinicCompany('otra', 'Otra', 'O'),
        DateTime(2026),
      ),
      throwsArgumentError,
    );
  });

  test('Fechas sin conversión UTC y ejemplos ligados al día elegido', () {
    for (final company in clinicCompanies) {
      for (final date in [
        DateTime(2026, 11, 30),
        DateTime(2026, 12, 31),
        DateTime(2027, 1, 1),
      ]) {
        final snapshot = PreviewRepository().load(company, date);
        expect(clinicDate(snapshot.date), clinicDate(date));
        expect(
          snapshot.appointments.every(
            (item) => clinicDate(item.startsAt) == clinicDate(date),
          ),
          isTrue,
        );
        expect(
          snapshot.appointments.every(
            (item) => item.endsAt.isAfter(item.startsAt),
          ),
          isTrue,
        );
        expect(snapshot.appointments.first.virtual, isTrue);
        expect(snapshot.appointments.first.paid, isTrue);
        expect(snapshot.appointments.last.courtesy, isTrue);
        expect(
          snapshot.patients.every((item) => item.id.startsWith('preview-')),
          isTrue,
        );
      }
    }
  });

  test('Las fechas de cada empresa son inmutables y no se mezclan', () {
    final repository = PreviewRepository();
    final first = repository.load(
      clinicCompanies.first,
      DateTime(2026, 12, 31),
    );
    repository.load(clinicCompanies.last, DateTime(2027, 1, 1));
    expect(first.company.slug, 'hospital_mia');
    expect(clinicDate(first.date), '2026-12-31');
  });

  test('La API es una propuesta: no hay conexión ni endpoints habilitados', () {
    final contract = jsonDecode(
      File('docs/api_contract.json').readAsStringSync(),
    ) as Map<String, dynamic>;
    expect(contract['pending'], isTrue);
    expect(contract['endpoints_live'], isFalse);
    expect(contract['production_connection_enabled'], isFalse);
  });

  test(
    'El cliente no contiene navegador; el modo preview no usa transporte',
    () {
      final sources = Directory('lib')
          .listSync(recursive: true)
          .whereType<File>()
          .where((file) => file.path.endsWith('.dart'))
          .map((file) => file.readAsStringSync())
          .join('\n');
      for (final forbidden in [
        'dart:html',
        'package:webview',
        'package:url_launcher',
        'dart:io',
      ]) {
        expect(sources.contains(forbidden), isFalse, reason: forbidden);
      }
      final preview = File('lib/src/preview_repository.dart')
          .readAsStringSync();
      expect(preview.contains('package:http'), isFalse);
      expect(preview.contains('ClinicalApiClient'), isFalse);
      expect(preview.contains('ClinicalTransport'), isFalse);
    },
  );
}
