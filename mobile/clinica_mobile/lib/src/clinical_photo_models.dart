import 'clinical_form_models.dart';

/// Record-bound authority projected only by an authorized detail response.
/// No media URL, storage key or image bytes enter this descriptor.
class ClinicalPhotoDescriptor {
  const ClinicalPhotoDescriptor({
    required this.scope,
    required this.label,
    required this.canRead,
    required this.canUpload,
  });
  final ClinicalWorkspaceScope scope;
  final String label;
  final bool canRead, canUpload;
}

class ClinicalPhotoFile {
  const ClinicalPhotoFile({
    required this.photoId,
    required this.extension,
    required this.mime,
    required this.size,
    required this.canView,
    required this.canShare,
    required this.available,
    required this.tooLarge,
  });
  final String? photoId;
  final String extension, mime;
  final int? size;
  final bool canView, canShare, available, tooLarge;
}

class ClinicalPhotoPage {
  const ClinicalPhotoPage({
    required this.label,
    required this.canUpload,
    required this.items,
    required this.page,
    required this.total,
    required this.nextPage,
    required this.unsupportedCount,
  });
  final String label;
  final bool canUpload;
  final List<ClinicalPhotoFile> items;
  final int page, total;
  final int? nextPage;
  final int unsupportedCount;
}
