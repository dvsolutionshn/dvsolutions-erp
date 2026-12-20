import 'clinical_form_models.dart';
import 'clinical_record_models.dart';

const clinicalInvoiceScope = ClinicalWorkspaceScope(
  family: 'operations',
  feature: 'invoices',
  action: 'create',
);
const clinicalInvoiceProductScope = ClinicalWorkspaceScope(
  family: 'operations',
  feature: 'invoice_products',
  action: 'create',
);

class ClinicalInvoiceClient {
  const ClinicalInvoiceClient(
    this.id,
    this.kind,
    this.name,
    this.rtn,
    this.phone,
  );
  final String id, kind, name, rtn, phone;
  Map<String, Object?> toJson() => {'kind': kind, 'id': int.parse(id)};
}

class ClinicalInvoiceProduct {
  const ClinicalInvoiceProduct(
    this.id,
    this.name,
    this.code,
    this.kind,
    this.price,
    this.tax,
  );
  final String id, name, code, kind, price, tax;
}

class ClinicalInvoiceAccount {
  const ClinicalInvoiceAccount(this.id, this.name, this.kind);
  final String id, name, kind;
}

class ClinicalInvoiceForm {
  const ClinicalInvoiceForm(
    this.form, {
    required this.maxLines,
    required this.pricesIncludeTax,
    required this.canCreateProduct,
    required this.lineFields,
  });
  final ClinicalFormDefinition form;
  final int maxLines;
  final bool pricesIncludeTax, canCreateProduct;
  final List<ClinicalFormField> lineFields;
}

/// User-entered strings are retained verbatim in RAM until the explicit submit.
class ClinicalInvoiceLine {
  ClinicalInvoiceLine(
    this.product, {
    this.quantity = '1',
    String? price,
    this.note = '',
  }) : price = price ?? product.price;
  final ClinicalInvoiceProduct product;
  String quantity, price, note;
  Map<String, Object?> toJson() => {
    'producto_id': product.id,
    'cantidad': quantity,
    'precio_unitario': price,
    'comentario': note,
  };
}

class ClinicalInvoiceSummary {
  const ClinicalInvoiceSummary({
    required this.id,
    required this.number,
    required this.shortNumber,
    required this.client,
    required this.total,
    required this.currency,
    required this.date,
    required this.state,
    required this.stateLabel,
    required this.canDocument,
    required this.canShare,
  });
  final String id,
      number,
      shortNumber,
      client,
      total,
      currency,
      date,
      state,
      stateLabel;
  final bool canDocument, canShare;
}

class ClinicalInvoiceDetail {
  const ClinicalInvoiceDetail(
    this.summary,
    this.sections, {
    required this.canTicket,
    this.actions = const [],
    this.payments = const [],
    this.canUsePayments = false,
    this.delivery,
  });
  final ClinicalInvoiceSummary summary;
  final List<ClinicalReadSection> sections;
  final bool canTicket;
  final List<ClinicalInvoiceAction> actions;
  final List<ClinicalInvoicePayment> payments;
  final bool canUsePayments;
  final ClinicalInvoiceDelivery? delivery;
}

/// Only actions freshly advertised by the invoice detail are displayed.
/// No web URLs or client-supplied permission decisions are carried here.
class ClinicalInvoiceAction {
  const ClinicalInvoiceAction(this.action, this.label);
  final String action, label;
  bool get destructive =>
      action == 'void' ||
      action.startsWith('delete_') ||
      action == 'payment_void';
}

class ClinicalInvoicePayment {
  const ClinicalInvoicePayment({
    required this.id,
    required this.sections,
    required this.actions,
    required this.canDocument,
  });
  final String id;
  final List<ClinicalReadSection> sections;
  final List<ClinicalInvoiceAction> actions;
  final bool canDocument;
}

class ClinicalInvoiceDelivery {
  const ClinicalInvoiceDelivery(this.status, this.label);
  final String status, label;
}
