part of 'clinical_api.dart';

const _photoMime = {
  '.jpg': 'image/jpeg',
  '.jpeg': 'image/jpeg',
  '.png': 'image/png',
  '.webp': 'image/webp',
};

void _validatePhotoCompany(ClinicalWorkspaceScope scope, String company) {
  if (scope.feature == 'appointment_photos' &&
      !{'hospital_mia', 'serviciosmedicos'}.contains(company)) {
    throw const ClinicalFailure('invalid_request');
  }
}

void _matchPhotoScope(Object? value, ClinicalWorkspaceScope expected) {
  final raw = _object(value), actual = expected.toJson();
  if (raw.length != 5 ||
      actual.entries.any((entry) => raw[entry.key] != entry.value) ||
      !actual.keys.every(raw.containsKey)) {
    throw const ClinicalFailure('invalid_response');
  }
}

ClinicalPhotoDescriptor? _photoDescriptor(
  Object? value, {
  required String family,
  required String feature,
  String? recordId,
  String? patientId,
}) {
  if (value == null) return null;
  final data = _object(value);
  final scope = ClinicalWorkspaceScope(
    family: family,
    feature: feature,
    action: feature == 'product_photos' ? 'edit' : 'configure',
    recordId: recordId,
    patientId: patientId,
  );
  _validateWorkspaceScope(scope);
  if (data.length != 4 ||
      !data.keys.every({'scope', 'label', 'can_read', 'can_upload'}.contains)) {
    throw const ClinicalFailure('invalid_response');
  }
  _matchPhotoScope(data['scope'], scope);
  return ClinicalPhotoDescriptor(
    scope: scope,
    label: _string(data, 'label'),
    canRead: _boolean(data, 'can_read'),
    canUpload: _boolean(data, 'can_upload'),
  );
}

List<ClinicalUploadDefinition> _photoUploads(
  Map<String, dynamic> data,
  ClinicalWorkspaceScope scope,
  Iterable<ClinicalFormField> fields,
) {
  final part = scope.photoPart!;
  final uploads = _documentUploads(data['uploads'], allowedNames: {part});
  if (fields.isNotEmpty ||
      data['multipart_max_bytes'] != 32 * 1024 * 1024 ||
      uploads.length != 1) {
    throw const ClinicalFailure('invalid_response');
  }
  final upload = uploads.single;
  if (upload.field != part ||
      !upload.required ||
      upload.maximumBytes != scope.photoMaximumBytes ||
      upload.extensions.length != 4 ||
      upload.extensions.toSet().length != 4 ||
      !upload.extensions.toSet().containsAll({'jpg', 'jpeg', 'png', 'webp'}) ||
      upload.contentTypes.length != 3 ||
      upload.contentTypes.toSet().length != 3 ||
      !upload.contentTypes.toSet().containsAll(_photoMime.values)) {
    throw const ClinicalFailure('invalid_response');
  }
  return uploads;
}

ClinicalPhotoFile _photoFile(
  Map<String, dynamic> data,
  ClinicalWorkspaceScope scope,
) {
  const keys = {
    'photo_id',
    'extension',
    'mime_type',
    'size',
    'can_view',
    'can_share',
    'available',
    'too_large',
  };
  if (data.length != keys.length || !data.keys.every(keys.contains)) {
    throw const ClinicalFailure('invalid_response');
  }
  final id = data['photo_id'],
      extension = _string(data, 'extension'),
      mime = _string(data, 'mime_type'),
      size = data['size'];
  if ((scope.feature == 'appointment_photos'
          ? id is! int || id < 1
          : id != null) ||
      _photoMime[extension] != mime ||
      _boolean(data, 'can_share') != false ||
      (size != null && (size is! int || size < 0))) {
    throw const ClinicalFailure('invalid_response');
  }
  return ClinicalPhotoFile(
    photoId: id == null ? null : '$id',
    extension: extension,
    mime: mime,
    size: size as int?,
    canView: _boolean(data, 'can_view'),
    canShare: _boolean(data, 'can_share'),
    available: _boolean(data, 'available'),
    tooLarge: _boolean(data, 'too_large'),
  );
}

extension ClinicalPhotosApi on ClinicalApiClient {
  Future<ClinicalPhotoPage> photos(
    ClinicalWorkspaceScope scope, {
    int page = 1,
    int pageSize = 25,
  }) async {
    _validateWorkspaceScope(scope);
    if (!scope.photo) throw const ClinicalFailure('invalid_request');
    final active = _active();
    _validatePhotoCompany(scope, active.company.slug);
    final json = await _request(
      'GET',
      'workspace/${scope.family}/${scope.feature}/',
      headers: _headers(active),
      expectedCompany: active.company.slug,
      query: {
        ..._workspaceQuery(scope),
        ..._query('', page, pageSize)..remove('q'),
      },
    );
    final data = _object(json['data']);
    final unsupported = data['unsupported_count'];
    if (data.length != 5 ||
        !data.keys.every(
          {
            'scope',
            'label',
            'can_upload',
            'items',
            'unsupported_count',
          }.contains,
        ) ||
        unsupported is! int ||
        unsupported < 0) {
      throw const ClinicalFailure('invalid_response');
    }
    _matchPhotoScope(data['scope'], scope);
    final result = _documentPage(
      json,
      page,
      pageSize,
      (raw) => _photoFile(_object(raw), scope),
    );
    if (scope.feature != 'appointment_photos' &&
        (result.items.length > 1 ||
            result.total + unsupported > 1 ||
            result.nextPage != null)) {
      throw const ClinicalFailure('invalid_response');
    }
    if (scope.feature == 'appointment_photos' &&
        result.items.map((file) => file.photoId).toSet().length !=
            result.items.length) {
      throw const ClinicalFailure('invalid_response');
    }
    return ClinicalPhotoPage(
      label: _string(data, 'label'),
      canUpload: _boolean(data, 'can_upload'),
      items: result.items,
      page: result.page,
      total: result.total,
      nextPage: result.nextPage,
      unsupportedCount: unsupported,
    );
  }

  Future<ClinicalDownloadedFile> photoFile(
    ClinicalWorkspaceScope scope,
    ClinicalPhotoFile file, {
    bool share = false,
  }) async {
    _validateWorkspaceScope(scope);
    _validatePhotoCompany(scope, _active().company.slug);
    if (!scope.photo ||
        !file.available ||
        share ||
        !file.canView ||
        file.canShare ||
        _photoMime[file.extension] != file.mime ||
        (scope.feature == 'appointment_photos'
            ? file.photoId == null
            : file.photoId != null)) {
      throw const ClinicalFailure('invalid_request');
    }
    if (file.photoId != null) _validateId(file.photoId!);
    if (file.tooLarge || (file.size ?? 0) > 32 * 1024 * 1024) {
      throw const ClinicalFailure('file_too_large');
    }
    final downloaded = await _protectedFile(
      'workspace/${scope.family}/${scope.feature}/file/',
      query: {..._workspaceQuery(scope), 'photo_id': ?file.photoId},
      name:
          'foto-${scope.photoOwnerId}${file.photoId == null ? '' : '-${file.photoId}'}${file.extension}',
      allowedTypes: {file.mime},
    );
    final bytes = downloaded.bytes;
    bool starts(List<int> signature, [int offset = 0]) =>
        bytes.length >= offset + signature.length &&
        List.generate(
          signature.length,
          (index) => bytes[offset + index] == signature[index],
        ).every((value) => value);
    final valid = switch (file.mime) {
      'image/jpeg' => starts(const [255, 216, 255]),
      'image/png' => starts(const [137, 80, 78, 71, 13, 10, 26, 10]),
      'image/webp' =>
        starts(const [82, 73, 70, 70]) && starts(const [87, 69, 66, 80], 8),
      _ => false,
    };
    if (!valid) {
      downloaded.clear();
      throw const ClinicalFailure('invalid_response');
    }
    return downloaded;
  }
}
