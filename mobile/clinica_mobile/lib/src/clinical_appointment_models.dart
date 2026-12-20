import 'clinical_form_models.dart';
import 'clinical_record_models.dart';

class ClinicalAppointmentDetailItem {
  ClinicalAppointmentDetailItem(Map<String, Object?> values)
    : values = Map.unmodifiable(values);
  final Map<String, Object?> values;
  String get key => '${values['clave']}';
  String get kind => '${values['tipo']}';
  String get hour => '${values['hora'] ?? ''}';
  String get period => '${values['periodo'] ?? ''}';
  String get label => values['opcion_nombre'] != null
      ? '${values['opcion_nombre']}'
      : values['fase'] != null
      ? 'Fase ${values['fase']} · Sesión ${values['sesion']}'
      : values['sesion'] != null
      ? 'Sesión ${values['sesion']}'
      : key;
  ClinicalAppointmentDetailItem at(String hour, String period) =>
      ClinicalAppointmentDetailItem({
        ...values,
        'hora': hour,
        'periodo': period,
      });
  Map<String, Object?> toJson() => Map.from(values);
}

class ClinicalAppointmentForm {
  const ClinicalAppointmentForm({
    required this.detailsEnabled,
    required this.maxDetails,
    required this.initialDetails,
    required this.services,
    required this.hours,
    required this.periods,
    required this.canCreatePatient,
    required this.canCreateTreatment,
  });
  final bool detailsEnabled, canCreatePatient, canCreateTreatment;
  final int maxDetails;
  final List<ClinicalAppointmentDetailItem> initialDetails;
  final Map<String, String> services;
  final List<ClinicalFormChoice> hours, periods;
}

class ClinicalAppointmentChoice {
  const ClinicalAppointmentChoice({
    required this.key,
    required this.kind,
    required this.label,
    required this.values,
    required this.completed,
  });
  final String key, kind, label;
  final ClinicalAppointmentDetailItem values;
  final bool completed;
}

class ClinicalAppointmentProgress {
  const ClinicalAppointmentProgress(
    this.patientId,
    this.choices,
    this.therapyCapacity,
  );
  final String patientId;
  final List<ClinicalAppointmentChoice> choices;
  final int therapyCapacity;
}

class ClinicalAppointmentControlDetail {
  const ClinicalAppointmentControlDetail({
    required this.id,
    required this.kind,
    required this.patientId,
    required this.sourceName,
    required this.sourceInitial,
    required this.sections,
    required this.canCreate,
    required this.locked,
    required this.linkedControl,
  });
  final String id, kind, patientId, sourceName, sourceInitial;
  final List<ClinicalReadSection> sections;
  final bool canCreate, locked;
  final ClinicalLinkedControlDescriptor? linkedControl;
}

class ClinicalAppointmentControlListItem {
  const ClinicalAppointmentControlListItem({
    required this.appointmentId,
    required this.patientId,
    required this.patientName,
    required this.time,
    required this.action,
  });
  final String appointmentId, patientId, patientName, time;
  final ClinicalAppointmentControlAction action;
}
