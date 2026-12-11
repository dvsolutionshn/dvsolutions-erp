import 'dart:typed_data';

import 'clinical_form_models.dart';
import 'clinical_record_models.dart';

/// Patient-bound projections. No remote URL is accepted from these DTOs.
class ClinicalDocumentHub {
  const ClinicalDocumentHub({
    required this.patientId,
    required this.patientName,
    required this.canCreate,
    required this.items,
  });
  final String patientId;
  final String patientName;
  final bool canCreate;
  final List<ClinicalDocumentSummary> items;
}

class ClinicalDocumentSummary {
  const ClinicalDocumentSummary({
    required this.id,
    required this.patientId,
    required this.title,
    this.date,
    this.kind,
    this.canViewFile = false,
    this.canShareFile = false,
    this.category,
    this.files = const [],
  });
  final String id;
  final String patientId;
  final String title;
  final String? date;
  final String? kind;
  final bool canViewFile;
  final bool canShareFile;
  final String? category;
  final List<ClinicalFileDescriptor> files;
}

class ClinicalDocumentDetail {
  const ClinicalDocumentDetail({
    required this.summary,
    required this.sections,
    this.file,
  });
  final ClinicalDocumentSummary summary;
  final List<ClinicalReadSection> sections;
  final ClinicalFileDescriptor? file;
}

class ClinicalFileDescriptor {
  const ClinicalFileDescriptor({
    required this.name,
    required this.mime,
    required this.size,
    required this.canView,
    required this.canShare,
    this.part = 'archivo',
    this.tooLarge = false,
    this.available = true,
  });
  final String name;
  final String mime;
  final int? size;
  final bool canView;
  final bool canShare;
  final String part;
  final bool tooLarge;
  final bool available;
}

class ClinicalDownloadedFile {
  ClinicalDownloadedFile({
    required this.name,
    required this.mime,
    required this.bytes,
  });
  final String name;
  final String mime;
  final Uint8List bytes;
  void clear() => bytes.fillRange(0, bytes.length, 0);
}

class ClinicalRecipeTemplate {
  const ClinicalRecipeTemplate({
    required this.id,
    required this.title,
    required this.medications,
    required this.manualIds,
    this.diagnosis = '',
    this.instructions = '',
    this.notes = '',
  });
  final String id;
  final String title;
  final List<ClinicalMedicationLine> medications;
  final List<String> manualIds;
  final String diagnosis, instructions, notes;
}

class ClinicalDocumentKind {
  const ClinicalDocumentKind(this.key, this.label, this.canCreate);
  final String key;
  final String label;
  final bool canCreate;
}

class ClinicalDocumentListing {
  const ClinicalDocumentListing({
    required this.patientId,
    required this.patientName,
    required this.items,
    required this.page,
    required this.total,
    required this.nextPage,
    required this.canCreate,
    this.kinds = const [],
    this.categories = const [],
  });
  final String patientId;
  final String patientName;
  final List<ClinicalDocumentSummary> items;
  final int page;
  final int total;
  final int? nextPage;
  final bool canCreate;
  final List<ClinicalDocumentKind> kinds;
  final List<ClinicalFormChoice> categories;
}

class ClinicalDocumentCreationCatalog {
  const ClinicalDocumentCreationCatalog({
    required this.patientId,
    required this.patientName,
    required this.canCreate,
    required this.kinds,
    required this.categories,
  });
  final String patientId, patientName;
  final bool canCreate;
  final List<ClinicalDocumentKind> kinds;
  final List<ClinicalFormChoice> categories;
}

const clinicalDocumentKinds = {
  'examen',
  'evolucion',
  'consentimiento',
  'documento',
};
const clinicalDocumentCategories = {
  'laboratorio',
  'radiologico',
  'documento',
  'remision',
  'detalle_remision',
  'incapacidad',
};
