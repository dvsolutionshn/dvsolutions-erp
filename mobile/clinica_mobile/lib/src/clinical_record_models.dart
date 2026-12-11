import 'clinical_form_models.dart';

class ClinicalRecordSectionLink {
  const ClinicalRecordSectionLink(this.key, this.title);
  final String key;
  final String title;
}

class ClinicalRecordArea {
  const ClinicalRecordArea({
    required this.type,
    required this.label,
    required this.canRead,
    required this.canCreate,
  });
  final String type;
  final String label;
  final bool canRead;
  final bool canCreate;
  ClinicalNoteScope scopeFor(String patientId) =>
      ClinicalNoteScope(patientId: patientId, type: type);
}

class ClinicalRecordHub {
  const ClinicalRecordHub({
    required this.patientId,
    required this.patientName,
    required this.recordCode,
    required this.projection,
    required this.sections,
    required this.noteTypes,
    required this.canReadGeneral,
  });
  final String patientId;
  final String patientName;
  final String? recordCode;
  final String projection;
  final List<ClinicalRecordSectionLink> sections;
  final List<ClinicalRecordArea> noteTypes;
  final bool canReadGeneral;
}

class ClinicalReadValue {
  const ClinicalReadValue(this.label, this.value);
  final String label;
  final String value;
}

class ClinicalReadSection {
  const ClinicalReadSection(this.title, this.fields);
  final String title;
  final List<ClinicalReadValue> fields;
}

class ClinicalGeneralRecord {
  const ClinicalGeneralRecord({
    required this.patientId,
    required this.available,
    required this.pendingCompletion,
    required this.sections,
    this.completedAt,
  });
  final String patientId;
  final bool available;
  final bool pendingCompletion;
  final DateTime? completedAt;
  final List<ClinicalReadSection> sections;
}

class ClinicalNoteSummary {
  const ClinicalNoteSummary({
    required this.id,
    required this.patientId,
    required this.type,
    required this.title,
    required this.occurredAt,
    required this.status,
    required this.statusLabel,
    required this.locked,
    required this.canEdit,
    this.author,
  });
  final String id;
  final String patientId;
  final String type;
  final String title;
  final DateTime occurredAt;
  final String status;
  final String statusLabel;
  final bool locked;
  final bool canEdit;
  final String? author;
  ClinicalNoteScope get scope =>
      ClinicalNoteScope(patientId: patientId, type: type);
}

class ClinicalNoteDetail {
  const ClinicalNoteDetail({
    required this.summary,
    required this.sections,
    required this.audit,
  });
  final ClinicalNoteSummary summary;
  final List<ClinicalReadSection> sections;
  final List<ClinicalReadValue> audit;
}
