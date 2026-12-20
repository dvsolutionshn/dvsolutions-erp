import 'clinical_record_models.dart';
import 'clinical_form_models.dart';

const clinicalWorkspaceFeatures = {
  'operations': {
    'suppliers',
    'purchases',
    'receipts',
    'product_photos',
    'invoices',
    'invoice_products',
  },
  'administration': {
    'clinical',
    'professionals',
    'services',
    'agenda_catalog',
    'users',
    'roles',
    'company',
    'advanced',
    'communication',
    'recipe_templates',
    'manuals',
  },
  'clinical': {
    'antecedents',
    'evaluation',
    'tricopigmentation',
    'general',
    'restrictions',
    'availability',
    'expenses',
    'preconsultations',
    'series',
    'photos',
    'patient_photos',
    'appointment_photos',
  },
};

class ClinicalWorkspaceModule {
  const ClinicalWorkspaceModule({
    required this.family,
    required this.feature,
    required this.title,
    required this.kind,
    required this.canRead,
    required this.canCreate,
    required this.canConfigure,
    this.sourceName,
    this.createLabel = 'Crear',
    this.configureLabel = 'Configurar',
  });
  final String family, feature, title, kind;
  final bool canRead, canCreate, canConfigure;
  final String? sourceName;
  final String createLabel, configureLabel;
  bool get sourceScoped =>
      family == 'clinical' &&
      {'availability', 'series', 'appointment_photos'}.contains(feature);
  String get key => '$family/$feature';
  ClinicalWorkspaceScope scope({
    String action = 'create',
    String? recordId,
    String? patientId,
  }) => ClinicalWorkspaceScope(
    family: family,
    feature: feature,
    action: action,
    recordId: recordId,
    patientId: patientId,
  );
}

class ClinicalWorkspaceItem {
  const ClinicalWorkspaceItem({
    required this.id,
    required this.title,
    required this.subtitle,
    required this.canEdit,
    required this.canOpenDetail,
  });
  final String id, title, subtitle;
  final bool canEdit, canOpenDetail;
}

class ClinicalWorkspacePage {
  const ClinicalWorkspacePage({
    required this.title,
    required this.items,
    required this.canCreate,
    required this.page,
    required this.total,
    required this.nextPage,
    this.features = const [],
  });
  final String title;
  final List<ClinicalWorkspaceItem> items;
  final bool canCreate;
  final int page, total;
  final int? nextPage;
  final List<ClinicalWorkspaceModule> features;
}

class ClinicalWorkspaceAction {
  const ClinicalWorkspaceAction(this.action, this.label);
  final String action, label;
}

class ClinicalWorkspaceDetail {
  const ClinicalWorkspaceDetail({
    required this.id,
    required this.title,
    required this.sections,
    required this.actions,
    required this.canDocument,
    required this.canShare,
  });
  final String id, title;
  final List<ClinicalReadSection> sections;
  final List<ClinicalWorkspaceAction> actions;
  final bool canDocument, canShare;
}
