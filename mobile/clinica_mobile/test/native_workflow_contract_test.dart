// HTTP Django fixtures are synthetic; this transport never opens a real socket.
import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:clinica_mobile/src/clinical_api.dart';
import 'package:clinica_mobile/src/clinical_form_models.dart';
import 'package:clinica_mobile/src/clinical_form_state.dart';
import 'package:clinica_mobile/src/clinical_state.dart';
import 'package:clinica_mobile/src/clinical_workflow_models.dart';
import 'package:clinica_mobile/src/models.dart';
import 'package:flutter_test/flutter_test.dart';

import 'native_api_client_test.dart' as fixtures;

Map<String, dynamic> readWorkflowCorpus() => _readCorpus(
  'test/fixtures/backend_synthetic_workflow_contract.json.gz.b64',
);

Map<String, dynamic> readControlCorpus() =>
    _readCorpus('test/fixtures/backend_synthetic_control_contract.json.gz.b64');

Map<String, dynamic> _readCorpus(String path) => jsonDecode(
  utf8.decode(gzip.decode(base64Decode(File(path).readAsStringSync().trim()))),
) as Map<String, dynamic>;

class WorkflowCorpusTransport implements ClinicalTransport {
  WorkflowCorpusTransport(
    this.company,
    this.vector, {
    this.allowWrites = false,
    this.responseOverride,
  });
  final String company;
  final Map<String, dynamic> vector;
  final bool allowWrites;
  final FutureOr<ClinicalResponse?> Function(ClinicalRequest)? responseOverride;
  final requests = <ClinicalRequest>[];

  ClinicalResponse response(Map<String, dynamic> value) => ClinicalResponse(
    200,
    {'content-type': 'application/json'},
    utf8.encode(jsonEncode(value)),
  );

  @override
  Future<ClinicalResponse> send(ClinicalRequest request) async {
    requests.add(request);
    final path = request.uri.path;
    final authentication =
        path.endsWith('/auth/login/') || path.endsWith('/auth/logout/');
    if (request.method == 'POST' && !authentication && !allowWrites) {
      throw StateError('Workflow renderer never performs clinical writes');
    }
    final custom = await responseOverride?.call(request);
    if (custom != null) return custom;
    if (request.method == 'POST' && !authentication) {
      return response({
        'ok': true,
        'company': vector['bootstrap']['company'],
        'data': {'id': 909, 'saved': true},
      });
    }
    Map<String, dynamic> value;
    if (path.endsWith('/auth/login/')) {
      value = fixtures.testLogin(company);
    } else if (path.endsWith('/auth/logout/')) {
      value = {'ok': true};
    } else if (path.endsWith('/bootstrap/')) {
      value = vector['bootstrap'];
    } else if (path.endsWith('/patients/')) {
      value = vector['patients'];
    } else if (path.endsWith('/treatments/form/options/') ||
        path.endsWith('/treatments/options/')) {
      value = vector['treatment_options'][request.uri.queryParameters['field']];
    } else if (path.endsWith('/treatments/form/')) {
      value = vector['treatment_form'];
    } else if (RegExp(r'/patients/[0-9]+/treatments/$').hasMatch(path)) {
      value = vector['treatment_patient_list'];
    } else if (path.endsWith('/treatments/')) {
      value = vector['treatment_list'];
    } else if (RegExp(r'/treatments/[0-9]+/$').hasMatch(path)) {
      value = vector['treatment_detail'];
    } else if (path.endsWith('/plans/form/')) {
      value = vector['plan_form'];
    } else if (path.endsWith('/plans/')) {
      value = vector['plan_list'];
    } else if (RegExp(r'/plans/manual/[0-9]+/$').hasMatch(path)) {
      value = vector['plan_detail_manual'];
    } else if (RegExp(r'/plans/specialty/[0-9]+/$').hasMatch(path)) {
      value = vector['plan_detail_specialty'];
    } else if (path.endsWith('/record/')) {
      value = vector['therapy_record'];
    } else if (path.endsWith('/notes/specialty/terapias/form/')) {
      value = vector['therapy_form'];
    } else if (path.endsWith('/notes/')) {
      value = vector['therapy_list'];
    } else if (RegExp(r'/notes/specialty/terapias/[0-9]+/$').hasMatch(path)) {
      value = vector['therapy_note_detail'];
    } else {
      throw StateError('Unexpected synthetic workflow route');
    }
    return response(value);
  }
}

class ControlCorpusTransport extends WorkflowCorpusTransport {
  ControlCorpusTransport(
    super.company,
    super.vector, {
    super.allowWrites = false,
    super.responseOverride,
  });

  @override
  Future<ClinicalResponse> send(ClinicalRequest request) async {
    final path = request.uri.path;
    if (!path.contains('/controls/')) return super.send(request);
    requests.add(request);
    if (request.method == 'POST' && !allowWrites) {
      throw StateError('Control renderer never performs clinical writes');
    }
    final custom = await responseOverride?.call(request);
    if (custom != null) return custom;
    if (request.method == 'POST') {
      final existing = RegExp(r'/(?:sessions|programs)/([0-9]+)/')
          .firstMatch(path);
      return response({
        'ok': true,
        'company': vector['bootstrap']['company'],
        'data': {
          'id': existing == null ? 909 : int.parse(existing.group(1)!),
          'saved': true,
        },
      });
    }
    final kind = RegExp(r'/controls/([a-z_]+)/').firstMatch(path)?.group(1);
    final short = kind == 'camara_hiperbarica' ? 'camera' : 'post';
    Map<String, dynamic> value;
    if (path.endsWith('/sessions/form/')) {
      value =
          vector['form_${short}_${request.uri.queryParameters['session_id'] == null ? 'create' : 'edit'}'];
    } else if (path.endsWith('/capacity/form/')) {
      value = vector['slot_form'];
    } else if (RegExp(r'/programs/[0-9]+/$').hasMatch(path)) {
      value =
          vector[short == 'camera'
              ? 'board_camera'
              : 'board_post_phase${request.uri.queryParameters['phase'] ?? '1'}'];
    } else if (RegExp(r'/sessions/[0-9]+/$').hasMatch(path)) {
      final id = RegExp(r'/sessions/([0-9]+)/').firstMatch(path)!.group(1);
      value = ['detail_$short', 'locked_detail', 'linked_detail']
          .map((key) => vector[key] as Map<String, dynamic>)
          .firstWhere(
            (item) =>
                '${item['data']['id']}' == id && item['data']['kind'] == kind,
          );
    } else if (RegExp(r'/controls/[a-z_]+/$').hasMatch(path)) {
      value = vector['control_list_$short'];
    } else {
      throw StateError('Unexpected synthetic control route');
    }
    return response(value);
  }
}

Future<ClinicalSessionController> workflowCorpusSession(
  String company,
  WorkflowCorpusTransport transport,
) async {
  final session = ClinicalSessionController(
    ClinicalApiClient(
      config: ClinicalApiConfig.parse(
        'https://clinic.example.test',
        enabled: true,
      ),
      transport: transport,
      vault: fixtures.MemoryDeviceVault(),
      now: () => fixtures.testNow,
    ),
  )..selectedCompany = company;
  await session.login(username: 'qa', password: 'synthetic');
  return session;
}

Future<ClinicalSessionController> controlCorpusSession(
  String company,
  ControlCorpusTransport transport,
) => workflowCorpusSession(company, transport);

Map<String, dynamic> _copy(Map<String, dynamic> value) =>
    jsonDecode(jsonEncode(value)) as Map<String, dynamic>;

void main() {
  final corpus = readWorkflowCorpus();
  final controls = readControlCorpus();
  for (final company in clinicCompanies) {
    test(
      'contrato HTTP tratamientos/planes/terapias ${company.slug}',
      () async {
        final vector = corpus[company.slug] as Map<String, dynamic>;
        final transport = WorkflowCorpusTransport(company.slug, vector);
        final session = await workflowCorpusSession(company.slug, transport);
        addTearDown(session.dispose);
        expect(session.ready, true);
        final api = session.api;
        for (final flag in [
          'treatments_read',
          'treatment_create',
          'plans_read',
          'plan_create',
          'therapies_read',
          'therapy_note_create',
        ]) {
          expect(
            session.bootstrap!.capabilities.allows(flag),
            true,
            reason: flag,
          );
        }
        final patientId =
            '${vector['treatment_form']['data']['patient']['id']}';
        final treatments = await api.treatments();
        expect(treatments.items, isNotEmpty);
        final own = await api.treatments(patientId: patientId);
        expect(own.patientId, patientId);
        final detail = await api.treatment(
          treatments.items.first.id,
          patientId: patientId,
        );
        expect(detail.item.patientId, patientId);
        expect(detail.sections, isNotEmpty);
        for (final field in ['paciente', 'servicio']) {
          expect(
            (await api.formOptions(
              ClinicalFormResource.treatment,
              field: field,
              patientId: field == 'servicio' ? patientId : null,
            )).items,
            isNotEmpty,
          );
        }
        for (final resource in [
          ClinicalFormResource.treatment,
          ClinicalFormResource.plan,
        ]) {
          final form = await api.formDefinition(resource, patientId: patientId);
          expect(form.patientId, patientId);
          expect(form.fields.any((field) => field.name == 'paciente'), false);
          expect(form.id, isNull);
        }
        final plans = await api.plans(patientId);
        expect(
          plans.items.map((item) => item.namespace),
          containsAll(['manual', 'specialty']),
        );
        for (final item in plans.items.where(
          (item) =>
              item.id == '${vector['plan_detail_manual']['data']['id']}' &&
                  item.namespace == 'manual' ||
              item.id == '${vector['plan_detail_specialty']['data']['id']}' &&
                  item.namespace == 'specialty',
        )) {
          expect(
            (await api.plan(patientId, item.namespace, item.id)).sections,
            isNotEmpty,
          );
        }
        final therapyScope = ClinicalNoteScope(
          patientId: patientId,
          type: 'terapias',
        );
        final record = await api.clinicalRecord(patientId);
        expect(record.noteTypes.any((type) => type.type == 'terapias'), true);
        final therapy = await api.clinicalNotes(patientId, type: 'terapias');
        expect(therapy.items, isNotEmpty);
        expect(
          (await api.clinicalNote(
            therapyScope,
            therapy.items.first.id,
          )).summary.type,
          'terapias',
        );
        expect(
          (await api.formDefinition(
            ClinicalFormResource.note,
            noteScope: therapyScope,
          )).noteScope!.type,
          'terapias',
        );
        expect(
          transport.requests.where(
            (request) =>
                request.method == 'POST' &&
                !request.uri.path.endsWith('/auth/login/'),
          ),
          isEmpty,
        );
      },
    );
  }

  test('create-only carga compositores sin GET de historia y no acepta paciente editable', () async {
    final vector = _copy(corpus['hospital_mia']);
    final caps = vector['bootstrap']['capabilities'] as Map<String, dynamic>;
    caps.addAll({
      'treatments_read': false,
      'plans_read': false,
      'clinical_record_read': false,
      'patients_list': false,
    });
    final transport = WorkflowCorpusTransport('hospital_mia', vector);
    final session = await workflowCorpusSession('hospital_mia', transport);
    addTearDown(session.dispose);
    final patientId = '${vector['treatment_form']['data']['patient']['id']}';
    for (final resource in [
      ClinicalFormResource.treatment,
      ClinicalFormResource.plan,
    ]) {
      final controller = ClinicalFormController(
        session,
        resource,
        patientId: patientId,
      );
      await controller.load();
      expect(controller.failure, isNull);
      expect(controller.definition, isNotNull);
      expect(controller.values.containsKey('paciente'), false);
      controller.dispose();
    }
    expect(
      transport.requests.where(
        (request) =>
            request.method == 'GET' &&
            !request.uri.path.endsWith('/bootstrap/') &&
            !request.uri.path.endsWith('/form/'),
      ),
      isEmpty,
    );
  });

  test(
    'flags exactos false bloquean compositor aunque haya permisos generales',
    () async {
      final vector = _copy(corpus['hospital_mia']);
      (vector['bootstrap']['capabilities'] as Map<String, dynamic>).addAll({
        'treatment_create': false,
        'plan_create': false,
      });
      final transport = WorkflowCorpusTransport('hospital_mia', vector);
      final session = await workflowCorpusSession('hospital_mia', transport);
      addTearDown(session.dispose);
      final before = transport.requests.length;
      for (final resource in [
        ClinicalFormResource.treatment,
        ClinicalFormResource.plan,
      ]) {
        final controller = ClinicalFormController(
          session,
          resource,
          patientId: '1',
        );
        await controller.load();
        expect(controller.failure?.code, 'writes_disabled');
        controller.dispose();
      }
      expect(transport.requests.length, before);
    },
  );

  test(
    'scope paciente/namespace y compañía forjados se rechazan al leer schema',
    () async {
      for (final change in ['patient', 'namespace', 'company']) {
        final vector = _copy(corpus['hospital_mia']);
        final raw = vector['treatment_form'] as Map<String, dynamic>;
        if (change == 'patient') raw['data']['scope']['patient_id'] = 999;
        if (change == 'namespace') raw['data']['scope']['namespace'] = 'plan';
        if (change == 'company') raw['company']['slug'] = 'medical_spa';
        final transport = WorkflowCorpusTransport('hospital_mia', vector);
        final session = await workflowCorpusSession('hospital_mia', transport);
        await expectLater(
          session.api.formDefinition(
            ClinicalFormResource.treatment,
            patientId: '1',
          ),
          throwsA(isA<ClinicalFailure>()),
        );
        session.dispose();
      }
    },
  );

  test('guardado tratamiento doble toque usa sólo un POST sin autoría ni paciente en body', () async {
    final vector = _copy(corpus['hospital_mia']);
    final pending = Completer<ClinicalResponse>();
    final transport = WorkflowCorpusTransport(
      'hospital_mia',
      vector,
      allowWrites: true,
      responseOverride: (request) {
        if (request.method == 'POST' &&
            request.uri.path.endsWith('/treatments/')) {
          return pending.future;
        }
        return null;
      },
    );
    final session = await workflowCorpusSession('hospital_mia', transport);
    addTearDown(session.dispose);
    final controller = ClinicalFormController(
      session,
      ClinicalFormResource.treatment,
      patientId: '1',
    );
    addTearDown(controller.dispose);
    await controller.load();
    controller.change('nombre', 'Nombre sintético');
    final save = controller.submit();
    await controller.submit();
    expect(
      transport.requests
          .where(
            (request) =>
                request.method == 'POST' &&
                request.uri.path.endsWith('/treatments/'),
          )
          .length,
      1,
    );
    final request = transport.requests.last;
    final body = jsonDecode(request.body!) as Map<String, dynamic>;
    expect((body['fields'] as Map).keys, isNot(contains('paciente')));
    expect((body['fields'] as Map).keys, isNot(contains('profesional')));
    expect((body['fields'] as Map).keys, isNot(contains('creado_por')));
    pending.complete(
      transport.response({
        'ok': true,
        'company': vector['bootstrap']['company'],
        'data': {'id': 909, 'saved': true},
      }),
    );
    await save;
    expect(controller.savedId, '909');
  });

  test(
    'catálogos treatment rechazan paciente no canónico antes de transporte',
    () async {
      final transport = WorkflowCorpusTransport(
        'hospital_mia',
        _copy(corpus['hospital_mia']),
      );
      final session = await workflowCorpusSession('hospital_mia', transport);
      addTearDown(session.dispose);
      final before = transport.requests.length;
      for (final patientId in ['../1', '01', '0', '1?company=medical_spa']) {
        await expectLater(
          session.api.formOptions(
            ClinicalFormResource.treatment,
            field: 'servicio',
            patientId: patientId,
          ),
          throwsA(isA<ClinicalFailure>()),
        );
      }
      expect(transport.requests.length, before);
    },
  );

  for (final company in clinicCompanies) {
    test('contrato HTTP controles directos ${company.slug}', () async {
      final vector = controls[company.slug] as Map<String, dynamic>;
      final transport = ControlCorpusTransport(company.slug, vector);
      final session = await workflowCorpusSession(company.slug, transport);
      addTearDown(session.dispose);
      final patientId = '${vector['patients']['data']['items'][0]['id']}';
      for (final kind in clinicalControlKinds) {
        final short = kind == 'camara_hiperbarica' ? 'camera' : 'post';
        final programs = await session.api.controlPrograms(patientId, kind);
        expect(programs.programs, isNotEmpty);
        final programId = programs.programs.first.id;
        final scope = ClinicalControlScope(
          patientId: patientId,
          kind: kind,
          programId: programId,
          phase: short == 'post' ? 1 : null,
        );
        final board = await session.api.controlBoard(scope);
        expect(board.patientId, patientId);
        expect(board.slots.length, lessThanOrEqualTo(25));
        expect(board.program.id, programId);
        final detailId = '${vector['detail_$short']['data']['id']}';
        final editScope = ClinicalControlScope(
          patientId: patientId,
          kind: kind,
          programId: programId,
          sessionId: detailId,
          phase: short == 'post' ? 1 : null,
          number: 1,
        );
        expect((await session.api.controlSession(editScope)).id, detailId);
        final form = await session.api.formDefinition(
          ClinicalFormResource.controlSession,
          id: detailId,
          controlScope: editScope,
        );
        expect(form.controlScope!.programId, programId);
        expect(form.controlScope!.sessionId, detailId);
        expect(form.submitConfirmation!.field, 'accion');
        if (short == 'post') {
          final capacity = await session.api.formDefinition(
            ClinicalFormResource.controlCapacity,
            id: programId,
            controlScope: scope,
          );
          expect(capacity.submitConfirmation!.field, 'confirmar');
          expect(
            (await session.api.controlBoard(
              ClinicalControlScope(
                patientId: patientId,
                kind: kind,
                programId: programId,
                phase: 2,
              ),
            )).phase,
            2,
          );
        }
      }
      for (final key in ['locked_detail', 'linked_detail']) {
        final raw = vector[key]['data'];
        final scope = ClinicalControlScope(
          patientId: patientId,
          kind: raw['kind'],
          sessionId: '${raw['id']}',
        );
        expect((await session.api.controlSession(scope)).canEdit, false);
      }
      expect(
        transport.requests.where(
          (request) =>
              request.method == 'POST' &&
              !request.uri.path.endsWith('/auth/login/'),
        ),
        isEmpty,
      );
    });
  }

  test(
    'control exacto false no hereda permiso global ni el permiso de otra área',
    () async {
      final vector = _copy(controls['hospital_mia']);
      (vector['bootstrap']['capabilities'] as Map<String, dynamic>).addAll({
        'control_write': true,
        'control_write_camara_hiperbarica': false,
      });
      final transport = ControlCorpusTransport('hospital_mia', vector);
      final session = await workflowCorpusSession('hospital_mia', transport);
      addTearDown(session.dispose);
      final before = transport.requests.length;
      final controller = ClinicalFormController(
        session,
        ClinicalFormResource.controlSession,
        controlScope: const ClinicalControlScope(
          patientId: '1',
          kind: 'camara_hiperbarica',
        ),
      );
      addTearDown(controller.dispose);
      await controller.load();
      expect(controller.failure?.code, 'writes_disabled');
      expect(transport.requests.length, before);
    },
  );

  test('control adopta programa resuelto por servidor y finalización requiere confirmación una vez', () async {
    final vector = _copy(controls['hospital_mia']);
    final transport = ControlCorpusTransport(
      'hospital_mia',
      vector,
      allowWrites: true,
    );
    final session = await workflowCorpusSession('hospital_mia', transport);
    addTearDown(session.dispose);
    final raw = vector['form_camera_edit']['data'];
    final controller = ClinicalFormController(
      session,
      ClinicalFormResource.controlSession,
      id: '${raw['resource_id']}',
      controlScope: ClinicalControlScope(
        patientId: '${raw['scope']['patient_id']}',
        kind: 'camara_hiperbarica',
        sessionId: '${raw['scope']['session_id']}',
      ),
    );
    addTearDown(controller.dispose);
    await controller.load();
    expect(controller.failure, isNull);
    expect(
      controller.definition!.controlScope!.programId,
      '${raw['scope']['program_id']}',
    );
    controller.change('accion', 'finalizar');
    expect(controller.requiresSubmitConfirmation, true);
    await controller.submit();
    expect(
      transport.requests.where(
        (request) =>
            request.method == 'POST' && request.uri.path.contains('/controls/'),
      ),
      isEmpty,
    );
    await controller.submit(confirmationAccepted: true);
    await controller.submit(confirmationAccepted: true);
    final writes = transport.requests
        .where(
          (request) =>
              request.method == 'POST' &&
              request.uri.path.contains('/controls/'),
        )
        .toList();
    expect(writes.length, 1);
    expect(
      writes.single.uri.queryParameters['program_id'],
      '${raw['scope']['program_id']}',
    );
    final fields =
        (jsonDecode(writes.single.body!) as Map<String, dynamic>)['fields']
            as Map;
    for (final forbidden in [
      'empresa',
      'paciente',
      'creado_por',
      'actualizado_por',
      'cita',
    ]) {
      expect(fields.containsKey(forbidden), false);
    }
    expect(controller.savedId, '${raw['resource_id']}');
  });

  test('cupo postquirúrgico exige confirmación y conserva programa como resource id', () async {
    final vector = _copy(controls['hospital_mia']);
    final transport = ControlCorpusTransport(
      'hospital_mia',
      vector,
      allowWrites: true,
    );
    final session = await workflowCorpusSession('hospital_mia', transport);
    addTearDown(session.dispose);
    final raw = vector['slot_form']['data'];
    final controller = ClinicalFormController(
      session,
      ClinicalFormResource.controlCapacity,
      id: '${raw['resource_id']}',
      controlScope: ClinicalControlScope(
        patientId: '${raw['scope']['patient_id']}',
        kind: 'terapias_postquirurgicas',
        programId: '${raw['scope']['program_id']}',
      ),
    );
    addTearDown(controller.dispose);
    await controller.load();
    controller.change('confirmar', true);
    await controller.submit();
    expect(
      transport.requests.where(
        (request) =>
            request.method == 'POST' && request.uri.path.contains('/capacity/'),
      ),
      isEmpty,
    );
    await controller.submit(confirmationAccepted: true);
    expect(controller.savedId, '${raw['resource_id']}');
  });

  test(
    'scope control forjado y sesión locked editable se rechazan sin salvar',
    () async {
      for (final mutate in ['patient', 'program', 'kind', 'editable_locked']) {
        final vector = _copy(controls['hospital_mia']);
        final raw = vector['form_camera_edit']['data'];
        if (mutate == 'patient') raw['scope']['patient_id'] = 999;
        if (mutate == 'program') raw['scope']['program_id'] = 999;
        if (mutate == 'kind') raw['scope']['kind'] = 'terapias_postquirurgicas';
        if (mutate == 'editable_locked') {
          vector['locked_detail']['data']['can_edit'] = true;
        }
        final transport = ControlCorpusTransport('hospital_mia', vector);
        final session = await workflowCorpusSession('hospital_mia', transport);
        if (mutate == 'editable_locked') {
          final locked = vector['locked_detail']['data'];
          await expectLater(
            session.api.controlSession(
              ClinicalControlScope(
                patientId: '1',
                kind: locked['kind'],
                sessionId: '${locked['id']}',
              ),
            ),
            throwsA(isA<ClinicalFailure>()),
          );
        } else {
          await expectLater(
            session.api.formDefinition(
              ClinicalFormResource.controlSession,
              id: '${raw['resource_id']}',
              controlScope: ClinicalControlScope(
                patientId: '1',
                kind: 'camara_hiperbarica',
                programId: '${vector['detail_camera']['data']['program_id']}',
                sessionId: '${raw['resource_id']}',
              ),
            ),
            throwsA(isA<ClinicalFailure>()),
          );
        }
        expect(
          transport.requests.where(
            (request) =>
                request.method == 'POST' &&
                request.uri.path.contains('/controls/'),
          ),
          isEmpty,
        );
        session.dispose();
      }
    },
  );

  test('controles limitan parámetros y scopes antes del transporte', () async {
    final transport = ControlCorpusTransport(
      'hospital_mia',
      _copy(controls['hospital_mia']),
    );
    final session = await controlCorpusSession('hospital_mia', transport);
    addTearDown(session.dispose);
    final before = transport.requests.length;
    for (final scope in [
      const ClinicalControlScope(
        patientId: '../1',
        kind: 'camara_hiperbarica',
        programId: '1',
      ),
      const ClinicalControlScope(patientId: '1', kind: 'other', programId: '1'),
      const ClinicalControlScope(
        patientId: '1',
        kind: 'camara_hiperbarica',
        programId: '1',
        phase: 1,
      ),
      const ClinicalControlScope(
        patientId: '1',
        kind: 'terapias_postquirurgicas',
        programId: '1',
        phase: 3,
      ),
      const ClinicalControlScope(
        patientId: '1',
        kind: 'terapias_postquirurgicas',
        programId: '0',
        number: 0,
      ),
    ]) {
      await expectLater(
        session.api.controlBoard(scope),
        throwsA(isA<ClinicalFailure>()),
      );
    }
    await expectLater(
      session.api.controlPrograms('1', 'camara_hiperbarica', pageSize: 51),
      throwsA(isA<ClinicalFailure>()),
    );
    expect(transport.requests.length, before);
  });

  test(
    'Terapias no hereda creación ni edición de flags generales de historia',
    () async {
      for (final editing in [false, true]) {
        final vector = _copy(corpus['hospital_mia']);
        (vector['bootstrap']['capabilities'] as Map<String, dynamic>).addAll({
          'clinical_note_create': true,
          'clinical_record_read': true,
          'therapy_note_create': editing,
          'therapies_read': !editing,
        });
        final transport = WorkflowCorpusTransport('hospital_mia', vector);
        final session = await workflowCorpusSession('hospital_mia', transport);
        final before = transport.requests.length;
        final controller = ClinicalFormController(
          session,
          ClinicalFormResource.note,
          id: editing ? '1' : null,
          noteScope: const ClinicalNoteScope(patientId: '1', type: 'terapias'),
        );
        await controller.load();
        expect(controller.failure?.code, 'writes_disabled');
        expect(controller.definition, isNull);
        expect(transport.requests.length, before);
        controller.dispose();
        session.dispose();
      }
    },
  );
}
