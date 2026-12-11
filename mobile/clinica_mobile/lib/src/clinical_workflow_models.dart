import 'clinical_record_models.dart';
import 'clinical_form_models.dart';

class ClinicalWorkflowItem {
  const ClinicalWorkflowItem({
    required this.id,
    required this.patientId,
    required this.namespace,
    required this.title,
    this.patientName,
    this.subtitle,
    this.date,
    this.status,
    this.canEdit = false,
    this.locked = false,
  });
  final String id, patientId, namespace, title;
  final String? patientName, subtitle, date, status;
  final bool canEdit, locked;
}

class ClinicalWorkflowPage {
  const ClinicalWorkflowPage({
    required this.items,
    required this.page,
    required this.total,
    required this.nextPage,
    this.patientId,
    this.patientName,
    this.states = const [],
  });
  final List<ClinicalWorkflowItem> items;
  final int page, total;
  final int? nextPage;
  final String? patientId, patientName;
  final List<ClinicalFormChoice> states;
}

class ClinicalWorkflowDetail {
  const ClinicalWorkflowDetail({required this.item, required this.sections});
  final ClinicalWorkflowItem item;
  final List<ClinicalReadSection> sections;
}

class ClinicalControlProgram {
  const ClinicalControlProgram({
    required this.id,
    required this.kind,
    required this.label,
    required this.active,
    required this.enabledSessions,
  });
  final String id, kind, label;
  final bool active;
  final int enabledSessions;
}

class ClinicalControlSlot {
  const ClinicalControlSlot({
    required this.number,
    required this.sessionId,
    required this.locked,
    required this.appointmentLinked,
    required this.canEdit,
  });
  final int number;
  final String? sessionId;
  final bool locked, appointmentLinked, canEdit;
}

class ClinicalControlSession {
  const ClinicalControlSession({
    required this.id,
    required this.programId,
    required this.kind,
    required this.number,
    required this.phase,
    required this.status,
    required this.statusLabel,
    required this.locked,
    required this.appointmentLinked,
    required this.canEdit,
    required this.occurredAt,
    this.additionalNumber,
    this.sections = const [],
    this.linkedNotice = '',
    this.linkedControl,
  });
  final String id,
      programId,
      kind,
      status,
      statusLabel,
      occurredAt,
      linkedNotice;
  final int number;
  final int? phase, additionalNumber;
  final bool locked, appointmentLinked, canEdit;
  final List<ClinicalReadSection> sections;
  final ClinicalLinkedControlDescriptor? linkedControl;
}

class ClinicalControlPage {
  const ClinicalControlPage({
    required this.patientId,
    required this.patientName,
    required this.kind,
    required this.label,
    required this.canRegister,
    required this.programs,
    required this.page,
    required this.total,
    required this.nextPage,
  });
  final String patientId, patientName, kind, label;
  final bool canRegister;
  final List<ClinicalControlProgram> programs;
  final int page, total;
  final int? nextPage;
}

class ClinicalControlBoard {
  const ClinicalControlBoard({
    required this.patientId,
    required this.patientName,
    required this.kind,
    required this.program,
    required this.phase,
    required this.phases,
    required this.canRegister,
    required this.canAddSlot,
    required this.sections,
    required this.slots,
    required this.sessions,
    required this.page,
    required this.total,
    required this.nextPage,
  });
  final String patientId, patientName, kind;
  final ClinicalControlProgram program;
  final int? phase;
  final Map<int, String> phases;
  final bool canRegister, canAddSlot;
  final List<ClinicalReadSection> sections;
  final List<ClinicalControlSlot> slots;
  final List<ClinicalControlSession> sessions;
  final int page, total;
  final int? nextPage;
}

const clinicalControlKinds = {'camara_hiperbarica', 'terapias_postquirurgicas'};
