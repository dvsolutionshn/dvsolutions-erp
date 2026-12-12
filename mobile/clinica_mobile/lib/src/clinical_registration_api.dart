part of 'clinical_api.dart';

extension ClinicalRegistrationApi on ClinicalApiClient {
  Future<ClinicalRegistrationLink> createRegistrationLink(
    ClinicalFormDefinition form,
  ) async {
    if (form.resource != ClinicalFormResource.registrationLink ||
        form.id != null ||
        form.fields.isNotEmpty ||
        form.sections.isNotEmpty ||
        !RegExp(r'^[a-f0-9]{64}$').hasMatch(form.revision) ||
        !RegExp(r'^[a-f0-9]{32}$').hasMatch(form.submissionKey)) {
      throw const ClinicalFailure('invalid_request');
    }
    final scope = _active();
    final json = await _request(
      'POST',
      'patients/registration-link/',
      headers: _headers(scope),
      expectedCompany: scope.company.slug,
      body: {
        'fields': <String, Object?>{},
        'revision': form.revision,
        'submission_key': form.submissionKey,
      },
    );
    final data = _object(json['data']);
    final id = _id(data), available = _boolean(data, 'token_available');
    final expiry = DateTime.tryParse(_string(data, 'expires_at'));
    final url = data['url'];
    if (data['generated'] != true ||
        expiry == null ||
        !expiry.isUtc ||
        (available ? url is! String : url != null)) {
      throw const ClinicalFailure('invalid_response');
    }
    if (available) {
      final value = url as String;
      final uri = Uri.tryParse(value);
      if (value.length > 3000 ||
          value.contains(RegExp(r'[\s%\\]')) ||
          uri == null ||
          uri.scheme != 'https' ||
          !uri.hasAuthority ||
          uri.host.isEmpty ||
          uri.origin != config.origin!.origin ||
          uri.userInfo.isNotEmpty ||
          uri.hasQuery ||
          uri.hasFragment ||
          !RegExp(r'^/formularios/clinica/nuevo/[A-Za-z0-9_-]{43}/$')
              .hasMatch(uri.path)) {
        throw const ClinicalFailure('invalid_response');
      }
    }
    return ClinicalRegistrationLink(
      id: id,
      tokenAvailable: available,
      url: available ? url as String : null,
      expiresAt: expiry,
    );
  }
}
