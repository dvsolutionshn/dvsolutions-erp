import 'models.dart';

/// Synthetic, memory-only data for visual parity. Never authenticates or saves.
class PreviewRepository {
  ClinicSnapshot load(ClinicCompany company, DateTime selectedDate) {
    if (!clinicCompanies.any((item) => item.slug == company.slug)) {
      throw ArgumentError('Empresa fuera del alcance clínico.');
    }
    final day = DateTime(
      selectedDate.year,
      selectedDate.month,
      selectedDate.day,
    );
    return ClinicSnapshot(
      company: company,
      date: day,
      userName: 'Doctora · demostración',
      patientTotal: 3,
      productTotal: 0,
      invoiceTotal: 0,
      patients: const [
        PatientSummary(
          id: 'preview-1',
          name: 'Paciente de ejemplo 01',
          code: 'DEMO-0001',
        ),
        PatientSummary(
          id: 'preview-2',
          name: 'Paciente de ejemplo 02',
          code: 'DEMO-0002',
        ),
        PatientSummary(
          id: 'preview-3',
          name: 'Paciente de ejemplo 03',
          code: 'DEMO-0003',
        ),
      ],
      appointments: [
        AppointmentSummary(
          id: 'preview-${clinicDate(day)}-1',
          patientName: 'Paciente de ejemplo · ${day.day}/${day.month}',
          startsAt: DateTime(day.year, day.month, day.day, 9),
          endsAt: DateTime(day.year, day.month, day.day, 9, 45),
          service: 'Consulta general',
          professional: 'Profesional de ejemplo',
          virtual: true,
          paid: true,
        ),
        AppointmentSummary(
          id: 'preview-${clinicDate(day)}-2',
          patientName: 'Paciente de ejemplo 02',
          startsAt: DateTime(day.year, day.month, day.day, 10),
          endsAt: DateTime(day.year, day.month, day.day, 11),
          service: 'Terapias',
          professional: 'Enfermería · ejemplo',
          serviceColor: 0xFFD69B25,
          professionalColor: 0xFF7357D5,
          courtesy: true,
        ),
      ],
    );
  }
}
