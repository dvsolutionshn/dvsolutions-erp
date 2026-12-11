// Real HTTP-policy wire, fabricated records only. This transport opens no socket.
import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:clinica_mobile/src/clinical_api.dart';
import 'package:clinica_mobile/src/clinical_form_models.dart';
import 'package:clinica_mobile/src/clinical_form_state.dart';
import 'package:clinica_mobile/src/clinical_state.dart';
import 'package:clinica_mobile/src/models.dart';
import 'package:flutter_test/flutter_test.dart';

import 'native_workflow_contract_test.dart' as workflows;

Map<String, dynamic> readLinkedControlCorpus() => jsonDecode(
  utf8.decode(
    gzip.decode(
      base64Decode(
        File(
          'test/fixtures/backend_synthetic_linked_control_contract.json.gz.b64',
        ).readAsStringSync().trim(),
      ),
    ),
  ),
) as Map<String, dynamic>;

class LinkedControlCorpusTransport extends workflows.WorkflowCorpusTransport {
  LinkedControlCorpusTransport(
    super.company,
    super.vector, {
    super.allowWrites = false,
    super.responseOverride,
  });

  @override
  Future<ClinicalResponse> send(ClinicalRequest request) async {
    final path = request.uri.path;
    if (!path.contains('/controls/') &&
        !RegExp(r'/agenda/[0-9]+/$').hasMatch(path)) {
      return super.send(request);
    }
    requests.add(request);
    if (request.method == 'POST' && !allowWrites) {
      throw StateError(
        'Linked control renderer never performs clinical writes',
      );
    }
    final custom = await responseOverride?.call(request);
    if (custom != null) return custom;
    final short = path.contains('/agenda/')
        ? ['camera', 'post'].firstWhere(
            (key) =>
                '${vector['appointment_$key']['data']['id']}' ==
                path.split('/').reversed.skip(1).first,
          )
        : path.contains('/camara_hiperbarica/')
        ? 'camera'
        : 'post';
    if (request.method == 'POST' && path.endsWith('/linked/')) {
      return response(vector['draft_result_$short']);
    }
    if (path.endsWith('/linked/form/')) return response(vector['form_$short']);
    if (path.contains('/agenda/')) {
      return response(vector['appointment_$short']);
    }
    if (RegExp(r'/sessions/[0-9]+/$').hasMatch(path) &&
        vector.containsKey('control_detail_$short')) {
      return response(vector['control_detail_$short']);
    }
    throw StateError('Unexpected synthetic linked-control route');
  }
}

Future<ClinicalSessionController> linkedControlCorpusSession(
  String company,
  LinkedControlCorpusTransport transport,
) => workflows.workflowCorpusSession(company, transport);

Map<String, dynamic> _copy(dynamic value) =>
    jsonDecode(jsonEncode(value)) as Map<String, dynamic>;

ClinicalLinkedControlScope _scope(
  Map<String, dynamic> vector, [
  String short = 'camera',
]) {
  final raw = vector['form_$short']['data']['scope'];
  return ClinicalLinkedControlScope(
    patientId: '${raw['patient_id']}',
    kind: raw['kind'],
    programId: '${raw['program_id']}',
    sessionId: '${raw['session_id']}',
    appointmentId: '${raw['appointment_id']}',
    sourceCompanySlug: raw['source_company_slug'],
  );
}

ClinicalFormController _controller(
  ClinicalSessionController session,
  ClinicalLinkedControlScope scope,
) => ClinicalFormController(
  session,
  ClinicalFormResource.linkedControlSession,
  id: scope.sessionId,
  linkedScope: scope,
);

Iterable<ClinicalRequest> _writes(LinkedControlCorpusTransport transport) =>
    transport.requests.where(
      (request) =>
          request.method == 'POST' && request.uri.path.endsWith('/linked/'),
    );

void main() {
  final corpus = readLinkedControlCorpus();
  for (final company in clinicCompanies) {
    test(
      'HTTP linked controls conserva fuente y empresa activa ${company.slug}',
      () async {
        final vector = corpus[company.slug] as Map<String, dynamic>;
        final transport = LinkedControlCorpusTransport(company.slug, vector);
        final session = await linkedControlCorpusSession(
          company.slug,
          transport,
        );
        addTearDown(session.dispose);
        expect(session.ready, true);
        for (final short in ['camera', 'post']) {
          final scope = _scope(vector, short);
          expect(
            session.bootstrap!.capabilities.allows(
              'linked_control_write_${scope.kind}',
            ),
            true,
          );
          final form = await session.api.formDefinition(
            ClinicalFormResource.linkedControlSession,
            id: scope.sessionId,
            linkedScope: scope,
          );
          expect(form.linkedScope!.sourceCompanySlug, 'hospital_mia');
          expect(form.patientId, scope.patientId);
          expect(form.id, scope.sessionId);
          expect(form.submitConfirmation!.field, 'accion');
          final appointment = await session.api.appointmentDetail(
            scope.appointmentId,
          );
          expect(appointment.linkedControls, hasLength(1));
          final descriptor = appointment.linkedControls.single;
          expect(descriptor.scope.sessionId, scope.sessionId);
          expect(descriptor.scope.appointmentId, scope.appointmentId);
          expect(descriptor.sourceName, isNotEmpty);
          expect(descriptor.canEdit, true);
        }
        expect(session.selectedCompany, company.slug);
        expect(_writes(transport), isEmpty);
      },
    );
  }

  test('scope linked inválido se rechaza antes del transporte', () async {
    final vector = corpus['hospital_mia'] as Map<String, dynamic>;
    final transport = LinkedControlCorpusTransport('hospital_mia', vector);
    final session = await linkedControlCorpusSession('hospital_mia', transport);
    addTearDown(session.dispose);
    final base = _scope(vector), before = transport.requests.length;
    for (final key in [
      'patient',
      'program',
      'session',
      'appointment',
      'kind',
      'source',
    ]) {
      final scope = ClinicalLinkedControlScope(
        patientId: key == 'patient' ? '../1' : base.patientId,
        programId: key == 'program' ? '9223372036854775808' : base.programId,
        sessionId: key == 'session' ? '01' : base.sessionId,
        appointmentId: key == 'appointment' ? '0' : base.appointmentId,
        kind: key == 'kind' ? 'enfermeria' : base.kind,
        sourceCompanySlug: key == 'source'
            ? 'medical_spa'
            : base.sourceCompanySlug,
      );
      await expectLater(
        session.api.formDefinition(
          ClinicalFormResource.linkedControlSession,
          id: scope.sessionId,
          linkedScope: scope,
        ),
        throwsA(isA<ClinicalFailure>()),
      );
    }
    expect(transport.requests.length, before);
  });

  test(
    'respuesta linked exige coincidencia de los seis componentes y empresa',
    () async {
      for (final key in [
        'patient_id',
        'program_id',
        'session_id',
        'appointment_id',
        'kind',
        'source_company_slug',
        'company',
        'extra',
      ]) {
        final vector = _copy(corpus['serviciosmedicos']),
            original = _scope(vector);
        if (key == 'company') {
          vector['form_camera']['company']['slug'] = 'hospital_mia';
        } else if (key == 'extra') {
          vector['form_camera']['data']['scope']['empresa'] = 1;
        } else {
          vector['form_camera']['data']['scope'][key] = key == 'kind'
              ? 'terapias_postquirurgicas'
              : key == 'source_company_slug'
              ? 'medical_spa'
              : 999;
        }
        final transport = LinkedControlCorpusTransport(
          'serviciosmedicos',
          vector,
        );
        final session = await linkedControlCorpusSession(
          'serviciosmedicos',
          transport,
        );
        addTearDown(session.dispose);
        await expectLater(
          session.api.formDefinition(
            ClinicalFormResource.linkedControlSession,
            id: original.sessionId,
            linkedScope: original,
          ),
          throwsA(isA<ClinicalFailure>()),
          reason: key,
        );
        expect(_writes(transport), isEmpty);
      }
    },
  );

  test('descriptor de agenda no acepta otra cita ni fuente inventada', () async {
    for (final key in ['appointment_id', 'source_company_slug']) {
      final vector = _copy(corpus['serviciosmedicos']), scope = _scope(vector);
      vector['appointment_camera']['data']['linked_controls'][0]['scope'][key] =
          key == 'appointment_id' ? 999 : 'medical_spa';
      final transport = LinkedControlCorpusTransport(
        'serviciosmedicos',
        vector,
      );
      final session = await linkedControlCorpusSession(
        'serviciosmedicos',
        transport,
      );
      addTearDown(session.dispose);
      await expectLater(
        session.api.appointmentDetail(scope.appointmentId),
        throwsA(isA<ClinicalFailure>()),
      );
    }
  });

  test('permiso exacto de área no hereda global ni control directo', () async {
    for (final short in ['camera', 'post']) {
      final vector = _copy(corpus['hospital_mia']),
          scope = _scope(vector, short);
      vector['bootstrap']['capabilities']['linked_control_write_${scope.kind}'] =
          false;
      vector['bootstrap']['capabilities']['linked_control_write'] = true;
      vector['bootstrap']['capabilities']['control_write_${scope.kind}'] = true;
      final transport = LinkedControlCorpusTransport('hospital_mia', vector);
      final session = await linkedControlCorpusSession(
        'hospital_mia',
        transport,
      );
      addTearDown(session.dispose);
      final controller = _controller(session, scope),
          before = transport.requests.length;
      addTearDown(controller.dispose);
      await controller.load();
      expect(controller.failure?.code, 'writes_disabled');
      expect(transport.requests.length, before);
    }
  });

  test(
    'descriptor locked no puede ofrecer edición ni abrir otro formulario',
    () async {
      final vector = _copy(corpus['serviciosmedicos']);
      final scope = _scope(vector);
      vector['appointment_camera']['data']['linked_controls'][0].addAll({
        'locked': true,
        'can_edit': true,
      });
      final transport = LinkedControlCorpusTransport(
        'serviciosmedicos',
        vector,
      );
      final session = await linkedControlCorpusSession(
        'serviciosmedicos',
        transport,
      );
      addTearDown(session.dispose);
      await expectLater(
        session.api.appointmentDetail(scope.appointmentId),
        throwsA(isA<ClinicalFailure>()),
      );
      expect(
        transport.requests.where(
          (request) => request.uri.path.endsWith('/linked/form/'),
        ),
        isEmpty,
      );
      expect(_writes(transport), isEmpty);
    },
  );

  test(
    'save genérico y campos fuera del esquema nunca envían linked POST',
    () async {
      final vector = corpus['hospital_mia'] as Map<String, dynamic>;
      final transport = LinkedControlCorpusTransport(
        'hospital_mia',
        vector,
        allowWrites: true,
      );
      final session = await linkedControlCorpusSession(
        'hospital_mia',
        transport,
      );
      addTearDown(session.dispose);
      final scope = _scope(vector);
      final form = await session.api.formDefinition(
        ClinicalFormResource.linkedControlSession,
        id: scope.sessionId,
        linkedScope: scope,
      );
      await expectLater(
        session.api.saveForm(form, const {}),
        throwsA(isA<ClinicalFailure>()),
      );
      for (final key in [
        'empresa',
        'paciente',
        'cita',
        'creado_por',
        'program_id',
      ]) {
        await expectLater(
          session.api.saveLinkedControlForm(form, {key: 1}),
          throwsA(isA<ClinicalFailure>()),
        );
      }
      expect(_writes(transport), isEmpty);
    },
  );

  test('draft_saved queda sólo lectura con valores y errores hasta recarga explícita', () async {
    final vector = corpus['serviciosmedicos'] as Map<String, dynamic>;
    late LinkedControlCorpusTransport transport;
    transport = LinkedControlCorpusTransport(
      'serviciosmedicos',
      vector,
      allowWrites: true,
      responseOverride: (request) => request.uri.path.endsWith('/linked/')
          ? transport.response(vector['draft_saved_result_camera'])
          : null,
    );
    final session = await linkedControlCorpusSession(
      'serviciosmedicos',
      transport,
    );
    addTearDown(session.dispose);
    final controller = _controller(session, _scope(vector));
    addTearDown(controller.dispose);
    await controller.load();
    controller.change('nota_enfermeria', 'Nota ficticia local conservada');
    controller.change('accion', 'finalizar');
    await controller.submit();
    expect(_writes(transport), isEmpty);
    await controller.submit(confirmationAccepted: true);
    expect(controller.linkedSave!.draftSaved, true);
    expect(controller.linkedSave!.fieldErrors, isEmpty);
    expect(
      controller.values['nota_enfermeria'],
      'Nota ficticia local conservada',
    );
    expect(controller.fieldErrors['firma_enfermeria'], isNotEmpty);
    expect(controller.editable, false);
    expect(controller.savedId, isNull);
    expect(controller.ambiguous, false);
    expect(session.saveWarning, isNull);
    controller.change('nota_enfermeria', 'No debe cambiar');
    await controller.submit(confirmationAccepted: true);
    expect(_writes(transport), hasLength(1));
    expect(
      controller.values['nota_enfermeria'],
      'Nota ficticia local conservada',
    );
    final before = transport.requests.length;
    await controller.load();
    expect(transport.requests.length, before + 1);
    expect(controller.linkedSave, isNull);
    expect(controller.fieldErrors, isEmpty);
    expect(controller.editable, true);
  });

  test(
    'replay draft_saved sin mensajes conserva aviso y exige GET manual',
    () async {
      final vector = corpus['hospital_mia'] as Map<String, dynamic>;
      late LinkedControlCorpusTransport transport;
      transport = LinkedControlCorpusTransport(
        'hospital_mia',
        vector,
        allowWrites: true,
        responseOverride: (request) => request.uri.path.endsWith('/linked/')
            ? transport.response(vector['draft_saved_replay_camera'])
            : null,
      );
      final session = await linkedControlCorpusSession(
        'hospital_mia',
        transport,
      );
      addTearDown(session.dispose);
      final controller = _controller(session, _scope(vector));
      addTearDown(controller.dispose);
      await controller.load();
      controller.change('accion', 'finalizar');
      await controller.submit(confirmationAccepted: true);
      expect(controller.linkedSave!.errorsNeedReload, true);
      expect(controller.fieldErrors, isEmpty);
      expect(controller.editable, false);
      expect(controller.savedId, isNull);
      expect(_writes(transport), hasLength(1));
    },
  );

  test(
    'finalización confirmada y doble toque producen sólo un POST sin autoría',
    () async {
      final vector = corpus['hospital_mia'] as Map<String, dynamic>;
      final gate = Completer<ClinicalResponse>();
      final transport = LinkedControlCorpusTransport(
        'hospital_mia',
        vector,
        allowWrites: true,
        responseOverride: (request) =>
            request.uri.path.endsWith('/linked/') ? gate.future : null,
      );
      final session = await linkedControlCorpusSession(
        'hospital_mia',
        transport,
      );
      addTearDown(session.dispose);
      final controller = _controller(session, _scope(vector));
      addTearDown(controller.dispose);
      await controller.load();
      controller.change('accion', 'finalizar');
      await controller.submit();
      expect(_writes(transport), isEmpty);
      final first = controller.submit(confirmationAccepted: true);
      await controller.submit(confirmationAccepted: true);
      expect(_writes(transport), hasLength(1));
      final body =
          jsonDecode(_writes(transport).single.body!) as Map<String, dynamic>;
      expect((body['fields'] as Map).keys, ['accion']);
      expect(body.keys.toSet(), {'fields', 'revision', 'submission_key'});
      gate.complete(transport.response(vector['finalized_result_camera']));
      await first;
      expect(controller.savedId, _scope(vector).sessionId);
      expect(controller.values, isEmpty);
      await controller.submit(confirmationAccepted: true);
      expect(_writes(transport), hasLength(1));
    },
  );

  test(
    'resultado inconsistentemente finalizado no se interpreta como éxito',
    () async {
      for (final key in ['id', 'outcome', 'finalized', 'errors_need_reload']) {
        final vector = _copy(corpus['hospital_mia']);
        final result = vector['draft_result_camera']['data'];
        result[key] = key == 'id'
            ? 999
            : key == 'outcome'
            ? 'saved'
            : true;
        late LinkedControlCorpusTransport transport;
        transport = LinkedControlCorpusTransport(
          'hospital_mia',
          vector,
          allowWrites: true,
          responseOverride: (request) => request.uri.path.endsWith('/linked/')
              ? transport.response(vector['draft_result_camera'])
              : null,
        );
        final session = await linkedControlCorpusSession(
          'hospital_mia',
          transport,
        );
        addTearDown(session.dispose);
        final scope = _scope(vector);
        final form = await session.api.formDefinition(
          ClinicalFormResource.linkedControlSession,
          id: scope.sessionId,
          linkedScope: scope,
        );
        await expectLater(
          session.api.saveLinkedControlForm(form, const {}),
          throwsA(isA<ClinicalFailure>()),
          reason: key,
        );
      }
    },
  );

  test(
    'revocación de fuente limpia formulario y descarta respuesta tardía',
    () async {
      final vector = corpus['serviciosmedicos'] as Map<String, dynamic>;
      final gate = Completer<ClinicalResponse>();
      final transport = LinkedControlCorpusTransport(
        'serviciosmedicos',
        vector,
        allowWrites: true,
        responseOverride: (request) =>
            request.uri.path.endsWith('/linked/') ? gate.future : null,
      );
      final session = await linkedControlCorpusSession(
        'serviciosmedicos',
        transport,
      );
      addTearDown(session.dispose);
      final controller = _controller(session, _scope(vector));
      addTearDown(controller.dispose);
      await controller.load();
      controller.change(
        'nota_enfermeria',
        'Dato ficticio que debe desaparecer',
      );
      final save = controller.submit();
      session.invalidateSource(
        const ClinicalFailure('source_device_revoked', status: 403),
      );
      expect(session.ready, true);
      expect(controller.values, isEmpty);
      expect(controller.definition, isNull);
      expect(controller.fieldErrors, isEmpty);
      expect(session.saveWarning, isNotNull);
      gate.complete(transport.response(vector['draft_saved_result_camera']));
      await save;
      expect(controller.values, isEmpty);
      expect(controller.linkedSave, isNull);
      expect(controller.savedId, isNull);
      expect(_writes(transport), hasLength(1));
    },
  );

  test(
    'suspender o cerrar sesión elimina borrador confirmado y mensajes clínicos',
    () async {
      for (final logout in [false, true]) {
        final vector = corpus['hospital_mia'] as Map<String, dynamic>;
        late LinkedControlCorpusTransport transport;
        transport = LinkedControlCorpusTransport(
          'hospital_mia',
          vector,
          allowWrites: true,
          responseOverride: (request) => request.uri.path.endsWith('/linked/')
              ? transport.response(vector['draft_saved_result_camera'])
              : null,
        );
        final session = await linkedControlCorpusSession(
          'hospital_mia',
          transport,
        );
        addTearDown(session.dispose);
        final controller = _controller(session, _scope(vector));
        addTearDown(controller.dispose);
        await controller.load();
        controller.change('accion', 'finalizar');
        await controller.submit(confirmationAccepted: true);
        expect(controller.fieldErrors, isNotEmpty);
        logout ? session.logout() : session.suspend();
        expect(controller.values, isEmpty);
        expect(controller.definition, isNull);
        expect(controller.linkedSave, isNull);
        expect(controller.fieldErrors, isEmpty);
        expect(controller.nonFieldErrors, isEmpty);
      }
    },
  );
}
