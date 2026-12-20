import 'clinical_record_models.dart';
import 'clinical_form_models.dart';
import 'clinical_photo_models.dart';

const clinicalProductModes = {'catalog', 'stock'};
const clinicalStockFilters = {'all', 'low', 'empty', 'expiring'};

class ClinicalProduct {
  const ClinicalProduct({
    required this.id,
    required this.mode,
    required this.name,
    required this.code,
    required this.unitLabel,
    required this.canOpenDetail,
    this.price,
    this.total,
    this.minimum,
    this.stockState,
    this.nextExpiry,
    this.kindLabel,
    this.active,
    this.low = false,
    this.empty = false,
    this.expiring = false,
    this.expired = false,
  });
  final String id, mode, name, code, unitLabel;
  final bool canOpenDetail;
  final String? price, total, minimum, stockState, nextExpiry, kindLabel;
  final bool? active;
  final bool low, empty, expiring, expired;
}

class ClinicalProductPage {
  const ClinicalProductPage({
    required this.mode,
    required this.items,
    required this.page,
    required this.total,
    required this.nextPage,
  });
  final String mode;
  final List<ClinicalProduct> items;
  final int page, total;
  final int? nextPage;
}

class ClinicalProductDetail {
  const ClinicalProductDetail(this.product, this.sections, {this.photos});
  final ClinicalProduct product;
  final List<ClinicalReadSection> sections;
  final ClinicalPhotoDescriptor? photos;
}

class ClinicalProductLot {
  const ClinicalProductLot({
    required this.id,
    required this.lotId,
    required this.number,
    required this.warehouseId,
    required this.warehouse,
    required this.quantity,
    required this.expiry,
    required this.expired,
    required this.expiring,
  });
  final String id, lotId, number, warehouseId, warehouse, quantity;
  final String? expiry;
  final bool expired, expiring;
}

class ClinicalProductStockPage {
  const ClinicalProductStockPage({
    required this.product,
    required this.items,
    required this.page,
    required this.total,
    required this.nextPage,
  });
  final ClinicalProduct product;
  final List<ClinicalProductLot> items;
  final int page, total;
  final int? nextPage;
}

class ClinicalWarehouseStock {
  const ClinicalWarehouseStock(this.id, this.name, this.quantity);
  final String id, name, quantity;
}

class ClinicalWarehouseStockPage {
  const ClinicalWarehouseStockPage({
    required this.product,
    required this.items,
    required this.page,
    required this.total,
    required this.nextPage,
  });
  final ClinicalProduct product;
  final List<ClinicalWarehouseStock> items;
  final int page, total;
  final int? nextPage;
}

class ClinicalInventoryMovement {
  const ClinicalInventoryMovement({
    required this.id,
    required this.origin,
    required this.productId,
    required this.productName,
    required this.occurredAt,
    required this.typeLabel,
    required this.warehouse,
    required this.actor,
    required this.quantity,
    required this.before,
    required this.after,
    required this.lotNumber,
    required this.expiry,
    required this.reference,
    required this.observation,
  });
  final String id,
      origin,
      productId,
      productName,
      occurredAt,
      typeLabel,
      warehouse,
      actor,
      quantity,
      before,
      after,
      reference,
      observation;
  final String? lotNumber, expiry;
}

class ClinicalInventoryHistory {
  const ClinicalInventoryHistory({
    required this.items,
    required this.types,
    required this.page,
    required this.total,
    required this.nextPage,
    required this.entries,
    required this.exits,
  });
  final List<ClinicalInventoryMovement> items;
  final List<ClinicalFormChoice> types;
  final int page, total, entries, exits;
  final int? nextPage;
}
