enum ClinicalFormResource {
  patient('patients', 'paciente'),
  appointment('agenda', 'cita');

  const ClinicalFormResource(this.path, this.label);
  final String path;
  final String label;
}

class ClinicalFormChoice {
  const ClinicalFormChoice(this.value, this.label);
  final String value;
  final String label;
}

class ClinicalRelationOption {
  const ClinicalRelationOption(this.id, this.label);
  final String id;
  final String label;
}

class ClinicalFormField {
  const ClinicalFormField({
    required this.name,
    required this.label,
    required this.type,
    required this.required,
    required this.value,
    this.helpText,
    this.maxLength,
    this.readOnly = false,
    this.choices = const [],
    this.lookupField,
  });
  final String name;
  final String label;
  final String type;
  final bool required;
  final Object? value;
  final String? helpText;
  final int? maxLength;
  final bool readOnly;
  final List<ClinicalFormChoice> choices;
  final String? lookupField;
}

class ClinicalFormSection {
  const ClinicalFormSection(this.title, this.fields);
  final String title;
  final List<ClinicalFormField> fields;
}

class ClinicalFormDefinition {
  const ClinicalFormDefinition({
    required this.resource,
    required this.id,
    required this.revision,
    required this.submissionKey,
    required this.sections,
  });
  final ClinicalFormResource resource;
  final String? id;
  final String revision;
  final String submissionKey;
  final List<ClinicalFormSection> sections;
  Iterable<ClinicalFormField> get fields =>
      sections.expand((section) => section.fields);
}
