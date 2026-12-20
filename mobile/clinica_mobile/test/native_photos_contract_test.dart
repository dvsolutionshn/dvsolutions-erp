// Sanitized real Django HTTP corpus. No socket, patient write or real send.
import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:clinica_mobile/src/clinical_api.dart';
import 'package:clinica_mobile/src/clinical_files.dart';
import 'package:clinica_mobile/src/clinical_form_models.dart';
import 'package:clinica_mobile/src/clinical_form_state.dart';
import 'package:clinica_mobile/src/clinical_photo_models.dart';
import 'package:flutter_test/flutter_test.dart';

import 'native_api_client_test.dart' as fixtures;
import 'native_workspace_extras_contract_test.dart' as extras;

Map<String, dynamic> readPhotosCorpus() => jsonDecode(
  utf8.decode(
    gzip.decode(
      base64Decode(
        File('test/fixtures/backend_synthetic_photos_contract.json.gz.b64')
            .readAsStringSync()
            .trim(),
      ),
    ),
  ),
) as Map<String, dynamic>;

Uint8List syntheticPhotoPng() => Uint8List.fromList(
  base64Decode(
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jPioAAAAASUVORK5CYII=',
  ),
);

class PhotoTransport extends extras.ExtrasTransport {
  PhotoTransport(
    super.company,
    super.vector, {
    super.allowWrites,
    super.responseOverride,
  });
  final multipartSnapshots = <Uint8List>[];
  final servedBytes = <Uint8List>[];
  @override
  Future<ClinicalResponse> send(ClinicalRequest request) async {
    final path = request.uri.path;
    final photo = RegExp(r'/workspace/(operations|clinical)/([a-z_]+_photos)/')
        .firstMatch(path);
    final patient = RegExp(r'/patients/[0-9]+/$').hasMatch(path),
        product = RegExp(r'/products/[0-9]+/$').hasMatch(path),
        appointment = RegExp(r'/agenda/[0-9]+/$').hasMatch(path);
    if (photo == null && !patient && !product && !appointment) {
      return super.send(request);
    }
    requests.add(request);
    if (request.method == 'POST' && !allowWrites) {
      throw StateError('Photo renderer cannot write');
    }
    final custom = await responseOverride?.call(request);
    if (custom != null) return custom;
    if (patient) return response(vector['patient_detail']);
    if (product) return response(vector['product_detail']);
    if (appointment) return response(vector['appointment_detail']);
    final feature = photo!.group(2)!;
    if (path.endsWith('/file/')) {
      final bytes = syntheticPhotoPng();
      servedBytes.add(bytes);
      return ClinicalResponse(200, {
        'content-type': 'image/png',
        'x-clinica-company': company,
      }, bytes);
    }
    if (path.endsWith('/form/')) return response(vector['forms'][feature]);
    if (request.method == 'POST') {
      if (request.binaryBody != null) {
        multipartSnapshots.add(Uint8List.fromList(request.binaryBody!));
      }
      return response(vector['saved'][feature]);
    }
    return response(vector['lists'][feature]);
  }
}

ClinicalWorkspaceScope photoScope(Map<String, dynamic> vector, String feature) {
  final scope = vector['forms'][feature]['data']['scope'];
  return ClinicalWorkspaceScope(
    family: scope['family'],
    feature: scope['feature'],
    action: scope['action'],
    recordId: scope['record_id'] == null ? null : '${scope['record_id']}',
    patientId: scope['patient_id'] == null ? null : '${scope['patient_id']}',
  );
}

ClinicalPhotoDescriptor photoDescriptor(
  Map<String, dynamic> vector,
  String feature, {
  bool read = true,
  bool upload = true,
}) => ClinicalPhotoDescriptor(
  scope: photoScope(vector, feature),
  label: vector['forms'][feature]['data']['title'],
  canRead: read,
  canUpload: upload,
);

void main() {
  final corpus = readPhotosCorpus();
  for (final company in corpus.keys) {
    test(
      'photo actual wire, scopes, protected read and original receipt $company',
      () async {
        final vector = extras.copyExtras(corpus[company]);
        final transport = PhotoTransport(company, vector, allowWrites: true);
        final session = await extras.extrasSession(company, transport);
        addTearDown(session.dispose);
        final patient = await session.api.patientDetail(
          '${vector['patient_id']}',
        );
        expect(
          (patient['photos'] as ClinicalPhotoDescriptor).scope.patientId,
          '${vector['patient_id']}',
        );
        final product = await session.api.product(
          '${vector['product_id']}',
          mode: 'catalog',
        );
        expect(product.photos!.scope.recordId, '${vector['product_id']}');
        if (vector['appointment_detail'] != null) {
          final appointment = await session.api.appointmentDetail(
            '${vector['appointment_detail']['data']['id']}',
          );
          expect(appointment.photos!.scope.sourceScoped, isTrue);
        }
        for (final feature in (vector['forms'] as Map).keys.cast<String>()) {
          final scope = photoScope(vector, feature);
          final form = await session.api.formDefinition(
            ClinicalFormResource.workspace,
            id: scope.recordId,
            workspaceScope: scope,
          );
          expect(form.fields, isEmpty);
          expect(form.uploads.single.field, scope.photoPart);
          expect(form.uploads.single.maximumBytes, scope.photoMaximumBytes);
          expect(
            form.uploads.single.extensions,
            unorderedEquals(['jpg', 'jpeg', 'png', 'webp']),
          );
          expect(scope.sourceScoped, feature == 'appointment_photos');
          final page = await session.api.photos(scope);
          expect(page.total, vector['lists'][feature]['meta']['total']);
          expect(page.items, isNotEmpty);
          expect(page.items.every((file) => !file.canShare), isTrue);
          final downloaded = await session.api.photoFile(
            scope,
            page.items.first,
          );
          expect(downloaded.bytes, syntheticPhotoPng());
          expect(transport.servedBytes.last.every((byte) => byte == 0), isTrue);
          downloaded.clear();
          final fileRequest = transport.requests.last;
          expect(fileRequest.uri.queryParameters['action'], scope.action);
          expect(
            fileRequest.uri.queryParameters.containsKey('photo_id'),
            feature == 'appointment_photos',
          );
          expect(extras.extrasWrites(transport), isEmpty);
        }
        for (final feature in (vector['forms'] as Map).keys.cast<String>()) {
          final scope = photoScope(vector, feature);
          final form = await session.api.formDefinition(
            ClinicalFormResource.workspace,
            id: scope.recordId,
            workspaceScope: scope,
          );
          final saved = await session.api.saveFormResult(
            form,
            {},
            files: {
              scope.photoPart!: ClinicalPickedFile(
                name: 'sintetica.png',
                bytes: syntheticPhotoPng(),
                mime: 'image/png',
              ),
            },
          );
          expect(saved.id, scope.photoOwnerId);
          expect(saved.outcome, 'saved');
          final request = extras.extrasWrites(transport).last;
          expect(request.binaryBody!.every((byte) => byte == 0), isTrue);
          expect(
            utf8.decode(
              transport.multipartSnapshots.last,
              allowMalformed: true,
            ),
            contains('name="${scope.photoPart}"; filename="sintetica.png"'),
          );
        }
      },
    );
  }

  test(
    'photo scopes cannot target another action, family or identity shape',
    () async {
      final vector = extras.copyExtras(corpus['hospital_mia']);
      final transport = PhotoTransport('hospital_mia', vector);
      final session = await extras.extrasSession('hospital_mia', transport);
      addTearDown(session.dispose);
      for (final scope in [
        const ClinicalWorkspaceScope(
          family: 'operations',
          feature: 'product_photos',
          action: 'create',
        ),
        const ClinicalWorkspaceScope(
          family: 'clinical',
          feature: 'patient_photos',
          action: 'configure',
          recordId: '1',
          patientId: '1',
        ),
        const ClinicalWorkspaceScope(
          family: 'clinical',
          feature: 'patient_photos',
          action: 'configure',
        ),
        const ClinicalWorkspaceScope(
          family: 'clinical',
          feature: 'appointment_photos',
          action: 'edit',
          recordId: '1',
        ),
        const ClinicalWorkspaceScope(
          family: 'clinical',
          feature: 'appointment_photos',
          action: 'configure',
          recordId: '1',
          patientId: '1',
        ),
      ]) {
        await expectLater(
          session.api.formDefinition(
            ClinicalFormResource.workspace,
            id: scope.recordId,
            workspaceScope: scope,
          ),
          throwsA(isA<ClinicalFailure>()),
        );
      }
      expect(extras.extrasWrites(transport), isEmpty);
      for (final company in ['medical_spa', 'luque_aestetic']) {
        final other = PhotoTransport(
          company,
          extras.copyExtras(corpus[company]),
        );
        final session = await extras.extrasSession(company, other);
        await expectLater(
          session.api.formDefinition(
            ClinicalFormResource.workspace,
            id: '1',
            workspaceScope: const ClinicalWorkspaceScope(
              family: 'clinical',
              feature: 'appointment_photos',
              action: 'configure',
              recordId: '1',
            ),
          ),
          throwsA(isA<ClinicalFailure>()),
        );
        expect(
          other.requests.where(
            (r) => r.uri.path.contains('appointment_photos'),
          ),
          isEmpty,
        );
        session.dispose();
      }
    },
  );

  test(
    'photo schema is upload-only and closes parts, format, limit and context',
    () async {
      for (final modify in <void Function(Map<String, dynamic>)>[
        (data) => data['uploads'][0]['name'] = 'archivo',
        (data) => data['uploads'][0]['required'] = false,
        (data) => data['uploads'][0]['max_bytes'] = 30 * 1024 * 1024,
        (data) => data['uploads'][0]['allowed_extensions'] = [
          'jpg',
          'jpeg',
          'png',
          'webp',
          'heic',
        ],
        (data) => data['multipart_max_bytes'] = 64 * 1024 * 1024,
        (data) => data['scope']['patient_id'] = 99999,
        (data) =>
            data['patient'] = {'id': 999999, 'name': 'Otro paciente sintético'},
        (data) => data['sections'] = [
          {
            'title': 'No editable',
            'fields': [
              {
                'name': 'nombre',
                'label': 'Nombre',
                'type': 'text',
                'required': false,
                'read_only': false,
                'value': '',
              },
            ],
          },
        ],
      ]) {
        final vector = extras.copyExtras(corpus['hospital_mia']);
        final scope = photoScope(vector, 'patient_photos');
        modify(vector['forms']['patient_photos']['data']);
        final transport = PhotoTransport('hospital_mia', vector);
        final session = await extras.extrasSession('hospital_mia', transport);
        await expectLater(
          session.api.formDefinition(
            ClinicalFormResource.workspace,
            workspaceScope: scope,
          ),
          throwsA(isA<ClinicalFailure>()),
        );
        expect(extras.extrasWrites(transport), isEmpty);
        session.dispose();
      }
    },
  );

  test(
    'photo descriptor is bound to its detail and contains no file URL/path',
    () async {
      for (final modify in <void Function(Map<String, dynamic>)>[
        (data) => data['photos']['scope']['patient_id'] = 999999,
        (data) => data['photos']['scope']['record_id'] = 1,
        (data) => data['photos']['scope']['action'] = 'edit',
        (data) => data['photos']['url'] = 'https://foreign.invalid/photo',
      ]) {
        final vector = extras.copyExtras(corpus['hospital_mia']);
        modify(vector['patient_detail']['data']);
        final transport = PhotoTransport('hospital_mia', vector);
        final session = await extras.extrasSession('hospital_mia', transport);
        await expectLater(
          session.api.patientDetail('${vector['patient_id']}'),
          throwsA(isA<ClinicalFailure>()),
        );
        session.dispose();
      }
    },
  );

  test('photo metadata rejects sharing, foreign IDs, URLs, unknown formats and duplicate IDs', () async {
    for (final modify in <void Function(Map<String, dynamic>)>[
      (data) => data['items'][0]['can_share'] = true,
      (data) => data['items'][0]['photo_id'] = 99,
      (data) => data['items'][0]['url'] = 'https://foreign.invalid/photo',
      (data) => data['items'][0]['extension'] = '.heic',
      (data) => data['items'][0]['mime_type'] = 'image/jpeg',
      (data) => data['scope']['record_id'] = 999999,
      (data) => data['unsupported_count'] = -1,
    ]) {
      final vector = extras.copyExtras(corpus['hospital_mia']);
      modify(vector['lists']['product_photos']['data']);
      final transport = PhotoTransport('hospital_mia', vector);
      final session = await extras.extrasSession('hospital_mia', transport);
      await expectLater(
        session.api.photos(photoScope(vector, 'product_photos')),
        throwsA(isA<ClinicalFailure>()),
      );
      session.dispose();
    }
    final vector = extras.copyExtras(corpus['hospital_mia']);
    final rows = vector['lists']['appointment_photos']['data']['items'] as List;
    rows.add(extras.copyExtras(rows.first));
    vector['lists']['appointment_photos']['meta']['total'] = rows.length;
    final transport = PhotoTransport('hospital_mia', vector);
    final session = await extras.extrasSession('hospital_mia', transport);
    addTearDown(session.dispose);
    await expectLater(
      session.api.photos(photoScope(vector, 'appointment_photos')),
      throwsA(isA<ClinicalFailure>()),
    );
  });

  test('photo mutation permits exactly one required original part and owner receipt', () async {
    final vector = extras.copyExtras(corpus['hospital_mia']);
    final transport = PhotoTransport('hospital_mia', vector, allowWrites: true);
    final session = await extras.extrasSession('hospital_mia', transport);
    addTearDown(session.dispose);
    final scope = photoScope(vector, 'patient_photos');
    final form = await session.api.formDefinition(
      ClinicalFormResource.workspace,
      workspaceScope: scope,
    );
    final file = ClinicalPickedFile(
      name: 'qa.png',
      bytes: syntheticPhotoPng(),
      mime: 'image/png',
    );
    for (final files in [
      {},
      {'archivo': file},
      {'foto_perfil': file, 'foto': file},
    ]) {
      await expectLater(
        session.api.saveFormResult(
          form,
          {},
          files: files.cast<String, ClinicalPickedFile>(),
        ),
        throwsA(isA<ClinicalFailure>()),
      );
    }
    await expectLater(
      session.api.saveFormResult(
        form,
        {'nombre': 'No modificar'},
        files: {'foto_perfil': file},
      ),
      throwsA(isA<ClinicalFailure>()),
    );
    expect(extras.extrasWrites(transport), isEmpty);
    final prior = extras.copyExtras(vector['saved']['patient_photos']['data']);
    for (final invalid in [
      ClinicalPickedFile(
        name: 'too-large.png',
        bytes: Uint8List(8 * 1024 * 1024 + 1),
        mime: 'image/png',
      ),
      ClinicalPickedFile(
        name: 'unsupported.heic',
        bytes: syntheticPhotoPng(),
        mime: 'image/heic',
      ),
    ]) {
      await expectLater(
        session.api.saveFormResult(form, {}, files: {'foto_perfil': invalid}),
        throwsA(isA<ClinicalFailure>()),
      );
    }
    expect(extras.extrasWrites(transport), isEmpty);
    for (final receipt in [
      {...prior, 'id': 999999},
      {...prior, 'photo_id': 1},
      {...prior, 'outcome': 'saved'},
    ]) {
      vector['saved']['patient_photos']['data'] = receipt;
      await expectLater(
        session.api.saveFormResult(form, {}, files: {'foto_perfil': file}),
        throwsA(isA<ClinicalFailure>()),
      );
    }
  });

  test('photo source invalidation clears appointment selection only; suspension clears every draft', () async {
    final vector = extras.copyExtras(corpus['serviciosmedicos']);
    final transport = PhotoTransport('serviciosmedicos', vector);
    final session = await extras.extrasSession('serviciosmedicos', transport);
    addTearDown(session.dispose);
    final ownScope = photoScope(vector, 'patient_photos'),
        sourceScope = photoScope(vector, 'appointment_photos');
    final own = ClinicalFormController(
          session,
          ClinicalFormResource.workspace,
          workspaceScope: ownScope,
        ),
        source = ClinicalFormController(
          session,
          ClinicalFormResource.workspace,
          id: sourceScope.recordId,
          workspaceScope: sourceScope,
        );
    addTearDown(own.dispose);
    addTearDown(source.dispose);
    await own.load();
    await source.load();
    final ownBytes = syntheticPhotoPng(), sourceBytes = syntheticPhotoPng();
    own.attachUpload(
      ownScope.photoPart!,
      ClinicalPickedFile(name: 'own.png', bytes: ownBytes, mime: 'image/png'),
    );
    source.attachUpload(
      sourceScope.photoPart!,
      ClinicalPickedFile(
        name: 'source.png',
        bytes: sourceBytes,
        mime: 'image/png',
      ),
    );
    session.invalidateSource(
      const ClinicalFailure('source_device_revoked', status: 403),
    );
    expect(source.uploads, isEmpty);
    expect(sourceBytes.every((byte) => byte == 0), isTrue);
    expect(own.uploads, isNotEmpty);
    session.suspend();
    expect(own.uploads, isEmpty);
    expect(ownBytes.every((byte) => byte == 0), isTrue);
    expect(extras.extrasWrites(transport), isEmpty);
  });

  test('photo unknown response reuses same multipart intent without automatic retry', () async {
    final vector = extras.copyExtras(corpus['hospital_mia']);
    var first = true;
    final bodies = <Uint8List>[];
    final transport = PhotoTransport(
      'hospital_mia',
      vector,
      allowWrites: true,
      responseOverride: (request) {
        if (request.method == 'POST' &&
            request.uri.path.contains('/workspace/')) {
          bodies.add(Uint8List.fromList(request.binaryBody!));
          if (first) {
            first = false;
            throw StateError('Synthetic lost photo receipt');
          }
        }
        return null;
      },
    );
    final session = await extras.extrasSession('hospital_mia', transport);
    addTearDown(session.dispose);
    final scope = photoScope(vector, 'patient_photos');
    final state = ClinicalFormController(
      session,
      ClinicalFormResource.workspace,
      workspaceScope: scope,
    );
    addTearDown(state.dispose);
    await state.load();
    state.attachUpload(
      scope.photoPart!,
      ClinicalPickedFile(
        name: 'same.png',
        bytes: syntheticPhotoPng(),
        mime: 'image/png',
      ),
    );
    await state.submit();
    expect(state.ambiguous, isTrue);
    expect(bodies, hasLength(1));
    await state.submit();
    expect(bodies, hasLength(2));
    expect(bodies.first, bodies.last);
    expect(state.savedId, scope.photoOwnerId);
    expect(state.uploads, isEmpty);
  });

  test(
    'private photo file forbids share and refuses wrong MIME or unsafe bytes',
    () async {
      final vector = extras.copyExtras(corpus['hospital_mia']);
      late final PhotoTransport transport;
      var bad = false;
      var wrongMime = false;
      transport = PhotoTransport(
        'hospital_mia',
        vector,
        responseOverride: (request) {
          if (bad && request.uri.path.endsWith('/file/')) {
            return ClinicalResponse(200, {
              'content-type': wrongMime ? 'image/jpeg' : 'image/png',
              'x-clinica-company': 'hospital_mia',
            }, wrongMime ? syntheticPhotoPng() : utf8.encode('not an image'));
          }
          return null;
        },
      );
      final session = await extras.extrasSession('hospital_mia', transport);
      addTearDown(session.dispose);
      final scope = photoScope(vector, 'product_photos');
      final page = await session.api.photos(scope);
      await expectLater(
        session.api.photoFile(scope, page.items.first, share: true),
        throwsA(isA<ClinicalFailure>()),
      );
      expect(
        transport.requests.where((r) => r.uri.path.endsWith('/file/')),
        isEmpty,
      );
      bad = true;
      await expectLater(
        session.api.photoFile(scope, page.items.first),
        throwsA(isA<ClinicalFailure>()),
      );
      wrongMime = true;
      await expectLater(
        session.api.photoFile(scope, page.items.first),
        throwsA(isA<ClinicalFailure>()),
      );
    },
  );
  test('photo helper unavailability keeps session and never automatically repeats an upload', () async {
    final vector = extras.copyExtras(corpus['hospital_mia']);
    final transport = PhotoTransport(
      'hospital_mia',
      vector,
      allowWrites: true,
      responseOverride: (request) {
        if (request.method == 'POST' &&
            request.uri.path.contains('/workspace/')) {
          return fixtures.jsonResponse({
            'ok': false,
            'code': 'photo_save_unavailable',
          }, 503);
        }
        return null;
      },
    );
    final session = await extras.extrasSession('hospital_mia', transport);
    addTearDown(session.dispose);
    final scope = photoScope(vector, 'patient_photos');
    final state = ClinicalFormController(
      session,
      ClinicalFormResource.workspace,
      workspaceScope: scope,
    );
    addTearDown(state.dispose);
    await state.load();
    state.attachUpload(
      scope.photoPart!,
      ClinicalPickedFile(
        name: 'qa.png',
        bytes: syntheticPhotoPng(),
        mime: 'image/png',
      ),
    );
    await state.submit();
    expect(session.ready, isTrue);
    expect(state.failure!.code, 'photo_save_unavailable');
    expect(state.ambiguous, isTrue);
    expect(extras.extrasWrites(transport), hasLength(1));
    expect(state.uploads, isNotEmpty);
  });
}
