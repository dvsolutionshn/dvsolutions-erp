import 'clinical_appointment_models.dart';
export 'clinical_appointment_models.dart';

enum ClinicalFormResource {
  patient('patients', 'paciente'),
  registrationLink('patients', 'enlace de registro'),
  product('products', 'producto'),
  stockOperation('inventory', 'operación de inventario'),
  workspace('workspace', 'gestión autorizada'),
  invoiceAction('invoices', 'acción de factura'),
  appointment('agenda', 'cita'),
  appointmentAuxiliary('agenda', 'alta auxiliar de cita'),
  appointmentAction('agenda', 'acción de cita'),
  note('notes', 'nota clínica'),
  recipe('recipes', 'receta'),
  document('documents', 'documento clínico'),
  treatment('treatments', 'tratamiento'),
  plan('plans', 'plan de tratamiento'),
  controlSession('controls', 'sesión de control'),
  linkedControlSession('controls', 'sesión de la cita'),
  linkedControlCreate('agenda', 'primer control de la cita'),
  clinicalDelivery('delivery', 'envío clínico'),
  controlCapacity('controls', 'cupo de control');

  const ClinicalFormResource(this.path, this.label);
  final String path;
  final String label;
}

const clinicalInvoiceActions = {
  'edit',
  'date',
  'fiscal',
  'void',
  'delete_draft',
  'delete_historical',
  'payment_create',
  'payment_edit',
  'payment_void',
  'send',
};

class ClinicalInvoiceActionScope {
  const ClinicalInvoiceActionScope({
    required this.invoiceId,
    required this.action,
    this.paymentId,
  });
  final String invoiceId, action;
  final String? paymentId;
  bool get deleting => {'delete_draft', 'delete_historical'}.contains(action);
  bool get sending => action == 'send';
  Map<String, Object?> toJson() => {
    'invoice_id': int.parse(invoiceId),
    'action': action,
    'payment_id': paymentId == null ? null : int.parse(paymentId!),
  };
}

class ClinicalWorkspaceScope {
  const ClinicalWorkspaceScope({
    required this.family,
    required this.feature,
    required this.action,
    this.recordId,
    this.patientId,
  });
  final String family, feature, action;
  final String? recordId, patientId;
  bool get sourceScoped =>
      family == 'clinical' &&
      {'availability', 'series', 'appointment_photos'}.contains(feature);
  bool get photo => photoPart != null;
  String? get photoPart => switch ((family, feature)) {
    ('operations', 'product_photos') => 'foto',
    ('clinical', 'patient_photos') => 'foto_perfil',
    ('clinical', 'appointment_photos') => 'fotos_cirugia',
    _ => null,
  };
  int get photoMaximumBytes =>
      (feature == 'patient_photos' ? 8 : 30) * 1024 * 1024;
  String? get photoOwnerId =>
      feature == 'patient_photos' ? patientId : recordId;
  bool get createsSeries => family == 'clinical' && feature == 'series';
  bool get createsPreconsultation =>
      family == 'clinical' && feature == 'preconsultations';
  bool get recipeTemplate =>
      family == 'administration' && feature == 'recipe_templates';
  bool get manual => family == 'administration' && feature == 'manuals';
  Map<String, Object?> toJson() => {
    'family': family,
    'feature': feature,
    'action': action,
    'record_id': recordId == null ? null : int.parse(recordId!),
    'patient_id': patientId == null ? null : int.parse(patientId!),
  };
}

class ClinicalSavedResult {
  const ClinicalSavedResult(
    this.id, {
    this.selected,
    this.outcome = 'saved',
    this.warnings = const [],
    this.series,
    this.preconsultation,
    this.invoiceDeliveryStatus,
    this.appointments,
  });
  final String id;
  final ClinicalRelationOption? selected;
  final String outcome;
  final List<String> warnings;
  final ClinicalSeriesCreated? series;
  final ClinicalPreconsultationLink? preconsultation;
  final String? invoiceDeliveryStatus;
  final ClinicalAppointmentsCreated? appointments;
  bool get requiresReview => outcome == 'saved_requires_review';
  bool get requiresAcknowledgment =>
      series != null ||
      preconsultation != null ||
      invoiceDeliveryStatus != null ||
      appointments != null;
}

class ClinicalAppointmentsCreated {
  const ClinicalAppointmentsCreated(this.createdIds);
  final List<String> createdIds;
  int get count => createdIds.length;
}

class ClinicalAppointmentAuxiliaryScope {
  const ClinicalAppointmentAuxiliaryScope({
    required this.kind,
    required this.sourceCompanySlug,
    this.appointmentId,
  });
  final String kind, sourceCompanySlug;
  final String? appointmentId;
  Map<String, Object?> toJson() => {
    'kind': kind,
    'appointment_id': appointmentId == null ? null : int.parse(appointmentId!),
    'source_company_slug': sourceCompanySlug,
  };
}

class ClinicalLinkedControlCreateScope {
  const ClinicalLinkedControlCreateScope({
    required this.patientId,
    required this.kind,
    required this.appointmentId,
    required this.sourceCompanySlug,
  });
  final String patientId, kind, appointmentId, sourceCompanySlug;
  Map<String, Object?> toJson() => {
    'patient_id': int.parse(patientId),
    'kind': kind,
    'program_id': null,
    'session_id': null,
    'appointment_id': int.parse(appointmentId),
    'source_company_slug': sourceCompanySlug,
  };
}

class ClinicalAppointmentControlAction {
  const ClinicalAppointmentControlAction({
    required this.scope,
    required this.label,
    required this.sourceName,
    required this.sourceInitial,
    required this.canCreate,
    required this.canRead,
    required this.locked,
  });
  final ClinicalLinkedControlCreateScope scope;
  final String label, sourceName, sourceInitial;
  final bool canCreate, canRead, locked;
}

class ClinicalSeriesCreated {
  const ClinicalSeriesCreated(this.createdIds);
  final List<String> createdIds;
  int get count => createdIds.length;
}

/// The one-response URL is retained only by the authorized form in RAM.
class ClinicalPreconsultationLink {
  const ClinicalPreconsultationLink({
    required this.id,
    required this.tokenAvailable,
    required this.url,
    required this.expiresAt,
  });
  final String id;
  final bool tokenAvailable;
  final String? url;
  final DateTime expiresAt;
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

const clinicalAppointmentActions = {'reschedule', 'state', 'cancel', 'marks'};

const clinicalStockOperations = {'lot', 'entry', 'adjust', 'transfer'};

class ClinicalStockScope {
  const ClinicalStockScope({required this.operation, this.productId});
  final String operation;
  final String? productId;
}

class ClinicalAppointmentActionScope {
  const ClinicalAppointmentActionScope({
    required this.appointmentId,
    required this.action,
    required this.sourceCompanySlug,
  });
  final String appointmentId, action, sourceCompanySlug;
}

class ClinicalAppointmentAction {
  const ClinicalAppointmentAction({
    required this.scope,
    required this.label,
    required this.canExecute,
  });
  final ClinicalAppointmentActionScope scope;
  final String label;
  final bool canExecute;
}

/// Server-authorized identity of one existing Hospital appointment control.
/// It never changes the company selected for the native session.
class ClinicalLinkedControlScope {
  const ClinicalLinkedControlScope({
    required this.patientId,
    required this.kind,
    required this.programId,
    required this.sessionId,
    required this.appointmentId,
    required this.sourceCompanySlug,
  });
  final String patientId, kind, programId, sessionId, appointmentId;
  final String sourceCompanySlug;
}

class ClinicalLinkedControlSave {
  const ClinicalLinkedControlSave({
    required this.id,
    required this.outcome,
    required this.finalized,
    required this.errorsNeedReload,
    this.fieldErrors = const {},
    this.nonFieldErrors = const [],
    this.linkedControl,
  });
  final String id, outcome;
  final bool finalized, errorsNeedReload;
  final Map<String, List<String>> fieldErrors;
  final List<String> nonFieldErrors;
  final ClinicalLinkedControlDescriptor? linkedControl;
  bool get draftSaved => outcome == 'draft_saved';
}

class ClinicalLinkedControlDescriptor {
  const ClinicalLinkedControlDescriptor({
    required this.scope,
    required this.canEdit,
    required this.sourceName,
    required this.sourceInitial,
  });
  final ClinicalLinkedControlScope scope;
  final bool canEdit;
  final String sourceName, sourceInitial;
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
    this.always = false,
  });
  final String field;
  final Object? value;
  final String title;
  final String message;
  final String confirmLabel;
  final bool always;
}

class ClinicalFormChoice {
  const ClinicalFormChoice(this.value, this.label);
  final String value;
  final String label;
}

class ClinicalRelationOption {
  const ClinicalRelationOption(
    this.id,
    this.label, {
    this.invoiceDefaults,
    this.appointmentChoice,
  });
  final String id;
  final String label;
  final ClinicalInvoiceLineDefaults? invoiceDefaults;
  final ClinicalAppointmentChoice? appointmentChoice;
}

class ClinicalInvoiceLineDefaults {
  const ClinicalInvoiceLineDefaults(this.price, this.tax);
  final String price;
  final ClinicalRelationOption? tax;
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
    this.linkedScope,
    this.linkedCreateScope,
    this.appointmentAuxiliaryScope,
    this.appointment,
    this.appointmentScope,
    this.title,
    this.helpText,
    this.stockScope,
    this.workspaceScope,
    this.invoiceActionScope,
    this.purchase,
    this.sourceName,
    this.sourceCompanySlug,
    this.subjectName,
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
  final ClinicalLinkedControlScope? linkedScope;
  final ClinicalLinkedControlCreateScope? linkedCreateScope;
  final ClinicalAppointmentAuxiliaryScope? appointmentAuxiliaryScope;
  final ClinicalAppointmentForm? appointment;
  final ClinicalAppointmentActionScope? appointmentScope;
  final String? title, helpText;
  final ClinicalStockScope? stockScope;
  final ClinicalWorkspaceScope? workspaceScope;
  final ClinicalInvoiceActionScope? invoiceActionScope;
  final ClinicalPurchaseForm? purchase;
  final String? sourceName;
  final String? sourceCompanySlug;
  final String? subjectName;
  Iterable<ClinicalFormField> get fields =>
      sections.expand((section) => section.fields);
}

class ClinicalPurchaseForm {
  const ClinicalPurchaseForm({
    required this.lineFields,
    required this.maxLines,
    required this.canCreateSupplier,
    required this.canCreateProduct,
    this.title = 'Productos de la compra',
    this.lines = const [],
  });
  final List<ClinicalFormField> lineFields;
  final int maxLines;
  final bool canCreateSupplier, canCreateProduct;
  final String title;
  final List<ClinicalPurchaseLine> lines;
}

class ClinicalPurchaseLine {
  ClinicalPurchaseLine(this.localId, Map<String, Object?> values)
    : values = Map.unmodifiable(values);
  final int localId;
  final Map<String, Object?> values;
  Map<String, Object?> toJson() => values.map(
    (key, value) =>
        MapEntry(key, value is ClinicalRelationOption ? value.id : value ?? ''),
  );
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
    this.maxMedications = 100,
  });
  final bool catalogueEnabled;
  final List<ClinicalMedicationLine> medications;
  final List<String> manualIds;
  final int maxMedications;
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
