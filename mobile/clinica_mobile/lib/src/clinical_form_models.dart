enum ClinicalFormResource {
  patient('patients', 'paciente'),
  appointment('agenda', 'cita'),
  note('notes', 'nota clínica'),
  recipe('recipes', 'receta'),
  document('documents', 'documento clínico'),
  treatment('treatments', 'tratamiento'),
  plan('plans', 'plan de tratamiento'),
  controlSession('controls', 'sesión de control'),
  controlCapacity('controls', 'cupo de control');

  const ClinicalFormResource(this.path, this.label);
  final String path;
  final String label;
}

const clinicalNoteTypes = {
  'capilar',
  'cirugia_plastica',
  'medicina_estetica',
  'enfermeria',
  'terapias',
  'evaluacion_integral',
  'tricopigmentacion',
  'camara_hiperbarica',
  'terapias_postquirurgicas',
};

class ClinicalNoteScope {
  const ClinicalNoteScope({required this.patientId, required this.type});
  final String patientId;
  final String type;
  String get namespace => 'specialty';
}

class ClinicalControlScope {
  const ClinicalControlScope({
    required this.patientId,
    required this.kind,
    this.programId,
    this.sessionId,
    this.phase,
    this.number,
  });
  final String patientId, kind;
  final String? programId, sessionId;
  final int? phase, number;
}

class ClinicalFieldCondition {
  const ClinicalFieldCondition(this.field, this.value);
  final String field;
  final Object? value;
}

class ClinicalSubmitConfirmation {
  const ClinicalSubmitConfirmation({
    required this.field,
    required this.value,
    required this.title,
    required this.message,
    required this.confirmLabel,
  });
  final String field;
  final Object? value;
  final String title;
  final String message;
  final String confirmLabel;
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
    this.enabledIf,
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
  final ClinicalFieldCondition? enabledIf;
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
    this.noteScope,
    this.patientName,
    this.submitConfirmation,
    this.patientId,
    this.recipe,
    this.uploads = const [],
    this.documentKind,
    this.documentCategory,
    this.controlScope,
  });
  final ClinicalFormResource resource;
  final String? id;
  final String revision;
  final String submissionKey;
  final List<ClinicalFormSection> sections;
  final ClinicalNoteScope? noteScope;
  final String? patientName;
  final ClinicalSubmitConfirmation? submitConfirmation;
  final String? patientId;
  final ClinicalRecipeForm? recipe;
  final List<ClinicalUploadDefinition> uploads;
  final String? documentKind;
  final String? documentCategory;
  final ClinicalControlScope? controlScope;
  Iterable<ClinicalFormField> get fields =>
      sections.expand((section) => section.fields);
}

class ClinicalMedicationLine {
  const ClinicalMedicationLine({
    this.productId,
    this.name = '',
    this.manual = '',
    this.quantity = '',
    this.instructions = '',
    this.notes = '',
  });
  final String? productId;
  final String name;
  final String manual;
  final String quantity;
  final String instructions;
  final String notes;
  Map<String, Object?> toJson() => {
    'producto_id': productId == null ? null : int.parse(productId!),
    'medicamento_manual': manual,
    'cantidad': quantity,
    'indicaciones': instructions,
    'observaciones': notes,
  };
}

class ClinicalRecipeForm {
  const ClinicalRecipeForm({
    required this.catalogueEnabled,
    required this.medications,
    required this.manualIds,
  });
  final bool catalogueEnabled;
  final List<ClinicalMedicationLine> medications;
  final List<String> manualIds;
}

class ClinicalUploadDefinition {
  const ClinicalUploadDefinition({
    required this.field,
    required this.extensions,
    required this.maximumBytes,
    required this.required,
    required this.label,
    required this.contentTypes,
  });
  final String field;
  final List<String> extensions;
  final int maximumBytes;
  final bool required;
  final String label;
  final List<String> contentTypes;
}
