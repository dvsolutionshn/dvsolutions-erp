/// Delivery projections are private, in-memory values, never durable drafts.
const clinicalDeliveryKinds = {
  'recipe',
  'manuals',
  'preconsultation',
  'expense',
};
const clinicalDeliveryChannels = {'whatsapp', 'correo', 'whatsapp_manual'};
const clinicalDeliveryStatuses = {'sent', 'partial', 'unknown', 'prepared'};
const clinicalDeliveryItemStatuses = {
  'sent',
  'unknown',
  'not_attempted',
  'prepared',
};

String clinicalDeliveryCapability(String kind) => switch (kind) {
  'recipe' => 'clinical_delivery_recipe',
  'manuals' => 'clinical_delivery_manuals',
  'preconsultation' => 'clinical_delivery_preconsultation',
  'expense' => 'clinical_delivery_expenses',
  _ => '',
};

/// A mutable RAM lease lets a covered route discard its transient input too.
class ClinicalDeliveryTransientInput {
  ClinicalDeliveryTransientInput(this.preconsultationUrl);
  String? preconsultationUrl;
  void clear() => preconsultationUrl = null;
}

class ClinicalDeliveryScope {
  const ClinicalDeliveryScope({
    required this.kind,
    required this.patientId,
    required this.channel,
    this.recordId,
    this.manualIds = const [],
  });
  final String kind, patientId, channel;
  final String? recordId;
  final List<String> manualIds;

  Map<String, Object?> toJson() => {
    'kind': kind,
    'patient_id': int.parse(patientId),
    'record_id': recordId == null ? null : int.parse(recordId!),
    'manual_ids': manualIds.map(int.parse).toList(growable: false),
    'channel': channel,
  };
}

class ClinicalDeliveryDocument {
  const ClinicalDeliveryDocument({required this.key, required this.label});
  final String key, label;
}

class ClinicalDeliveryConfirmation {
  const ClinicalDeliveryConfirmation({
    required this.title,
    required this.message,
    required this.confirmLabel,
  });
  final String title, message, confirmLabel;
}

class ClinicalDeliveryRecipientField {
  const ClinicalDeliveryRecipientField({
    required this.name,
    required this.label,
    required this.type,
    required this.value,
    required this.required,
  });
  final String name, label, type, value;
  final bool required;
}

class ClinicalDeliveryDefinition {
  const ClinicalDeliveryDefinition({
    required this.scope,
    required this.title,
    required this.revision,
    required this.submissionKey,
    required this.patientName,
    required this.recipient,
    required this.recipientMasked,
    required this.documents,
    required this.submitLabel,
    required this.confirmation,
    this.recipientFields = const [],
    this.warning = '',
    this.requiresPreview = false,
  });
  final ClinicalDeliveryScope scope;
  final String title, revision, submissionKey, patientName, recipient;
  final bool recipientMasked;
  final List<ClinicalDeliveryDocument> documents;
  final String submitLabel;
  final ClinicalDeliveryConfirmation confirmation;
  final List<ClinicalDeliveryRecipientField> recipientFields;
  final String warning;
  final bool requiresPreview;
}

class ClinicalDeliveryItemResult {
  const ClinicalDeliveryItemResult({required this.key, required this.status});
  final String key, status;
}

class ClinicalDeliveryReceipt {
  const ClinicalDeliveryReceipt({
    required this.scope,
    required this.status,
    required this.items,
    required this.acceptedCount,
    this.preparedText,
  });
  final ClinicalDeliveryScope scope;
  final String status;
  final List<ClinicalDeliveryItemResult> items;
  final int acceptedCount;

  /// Signed message text exists in the first authorized response only.
  /// It must not be added to a receipt, log, draft, cache or retry request.
  final String? preparedText;
  bool get uncertain =>
      status == 'unknown' ||
      status == 'partial' ||
      items.any((item) => item.status == 'unknown');
}

class ClinicalDeliveryChoice {
  const ClinicalDeliveryChoice({required this.id, required this.label});
  final String id, label;
}

class ClinicalDeliveryChannel {
  const ClinicalDeliveryChannel(this.value, this.label);
  final String value, label;
}

class ClinicalDeliveryRecordContext {
  const ClinicalDeliveryRecordContext({
    required this.kind,
    required this.patientId,
    required this.recordId,
  });
  final String kind, patientId, recordId;
}

class ClinicalManualDeliveryHistoryItem {
  const ClinicalManualDeliveryHistoryItem({
    required this.id,
    required this.date,
    required this.channel,
    required this.state,
    required this.documents,
  });
  final String id, date, channel, state;
  final List<ClinicalDeliveryDocument> documents;
}

class ClinicalManualDeliveryHistory {
  const ClinicalManualDeliveryHistory({
    required this.items,
    required this.page,
    required this.total,
    required this.nextPage,
  });
  final List<ClinicalManualDeliveryHistoryItem> items;
  final int page, total;
  final int? nextPage;
}

class ClinicalDeliveryChoices {
  const ClinicalDeliveryChoices({
    required this.items,
    required this.page,
    required this.total,
    required this.nextPage,
  });
  final List<ClinicalDeliveryChoice> items;
  final int page, total;
  final int? nextPage;
}
