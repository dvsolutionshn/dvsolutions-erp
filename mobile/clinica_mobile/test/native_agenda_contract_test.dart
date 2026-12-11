// Sanitized actual Django HTTP wire. No socket or clinical POST in renderers.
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

Map<String, dynamic> readAgendaCorpus() => jsonDecode(
  utf8.decode(
    gzip.decode(
      base64Decode(
        File('test/fixtures/backend_synthetic_agenda_contract.json.gz.b64')
            .readAsStringSync()
            .trim(),
      ),
    ),
  ),
) as Map<String, dynamic>;

class AgendaCorpusTransport extends workflows.WorkflowCorpusTransport {
  AgendaCorpusTransport(
    super.company,
    super.vector, {
    super.allowWrites = false,
    super.responseOverride,
  });

  @override
  Future<ClinicalResponse> send(ClinicalRequest request) async {
    final path = request.uri.path;
    if (!path.contains('/agenda/')) return super.send(request);
    requests.add(request);
    if (request.method == 'POST' && !allowWrites) {
      throw StateError('Agenda renderer never performs clinical writes');
    }
    final custom = await responseOverride?.call(request);
    if (custom != null) return custom;
    final action = RegExp(r'/actions/([a-z]+)/').firstMatch(path)?.group(1);
    if (action != null && path.endsWith('/form/')) {
      return response(vector['action_form_$action']);
    }
    if (action != null && request.method == 'POST') {
      return response(vector['action_result_$action']);
    }
    if (path.endsWith('/agenda/')) {
      return response(
        vector['calendar_${(request.uri.queryParameters['q'] ?? '').trim().isNotEmpty ? 'search' : request.uri.queryParameters['view'] ?? 'day'}'],
      );
    }
    if (RegExp(r'/agenda/[0-9]+/$').hasMatch(path)) {
      final id = path.split('/').reversed.skip(1).first;
      final key = clinicalAppointmentActions.firstWhere(
        (action) => '${vector['action_detail_$action']['data']['id']}' == id,
      );
      return response(vector['action_detail_$key']);
    }
    throw StateError('Unexpected synthetic agenda route');
  }
}

Future<ClinicalSessionController> agendaCorpusSession(
  String company,
  AgendaCorpusTransport transport,
) => workflows.workflowCorpusSession(company, transport);

Map<String, dynamic> _copy(dynamic value) =>
    jsonDecode(jsonEncode(value)) as Map<String, dynamic>;

ClinicalAppointmentActionScope _scope(
  Map<String, dynamic> vector,
  String action,
) {
  final raw = vector['action_form_$action']['data']['scope'];
  return ClinicalAppointmentActionScope(
    appointmentId: '${raw['appointment_id']}',
    action: raw['action'],
    sourceCompanySlug: raw['source_company_slug'],
  );
}

ClinicalFormController _controller(
  ClinicalSessionController session,
  ClinicalAppointmentActionScope scope,
) => ClinicalFormController(
  session,
  ClinicalFormResource.appointmentAction,
  id: scope.appointmentId,
  appointmentScope: scope,
);

Iterable<ClinicalRequest> _writes(AgendaCorpusTransport transport) =>
    transport.requests.where(
      (request) =>
          request.method == 'POST' && request.uri.path.contains('/actions/'),
    );

void main() {
  final corpus = readAgendaCorpus();
  for (final company in clinicCompanies) {
    test('wire seis vistas y cuatro acciones ${company.slug}', () async {
      final vector = corpus[company.slug] as Map<String, dynamic>;
      final transport = AgendaCorpusTransport(company.slug, vector);
      final session = await agendaCorpusSession(company.slug, transport);
      addTearDown(session.dispose);
      for (final view in clinicAgendaViews) {
        final page = await session.api.agenda(date: '2030-01-04', view: view);
        expect(page.selectedDate, '2030-01-04');
        expect(page.sourceCompany, 'hospital_mia');
        expect(page.calendar!.view, view);
        expect(page.calendar!.searchScope, view == 'day' ? 'date' : 'range');
        expect(page.calendar!.days.length, lessThanOrEqualTo(61));
        expect(page.calendar!.months.length, view == 'year' ? 12 : 0);
        expect(page.calendar!.rangeStart.isUtc, false);
      }
      final search = await session.api.agenda(
        date: '2030-01-04',
        view: 'month',
        query: 'sintético',
      );
      expect(search.calendar!.searchScope, 'all_dates');
      expect(search.calendar!.days, isEmpty);
      for (final action in clinicalAppointmentActions) {
        final scope = _scope(vector, action);
        final detail = await session.api.appointmentDetail(scope.appointmentId);
        expect(
          detail.actions.map((item) => item.scope.action).toSet(),
          clinicalAppointmentActions,
        );
        final form = await session.api.formDefinition(
          ClinicalFormResource.appointmentAction,
          id: scope.appointmentId,
          appointmentScope: scope,
        );
        expect(form.appointmentScope!.action, action);
        expect(form.appointmentScope!.sourceCompanySlug, 'hospital_mia');
      }
      expect(_writes(transport), isEmpty);
      expect(session.selectedCompany, company.slug);
    });
  }

  test('scope de acción inválido no llega al transporte', () async {
    final vector = corpus['hospital_mia'] as Map<String, dynamic>;
    final transport = AgendaCorpusTransport('hospital_mia', vector);
    final session = await agendaCorpusSession('hospital_mia', transport);
    addTearDown(session.dispose);
    final before = transport.requests.length;
    for (final scope in [
      const ClinicalAppointmentActionScope(
        appointmentId: '../1',
        action: 'state',
        sourceCompanySlug: 'hospital_mia',
      ),
      const ClinicalAppointmentActionScope(
        appointmentId: '9223372036854775808',
        action: 'state',
        sourceCompanySlug: 'hospital_mia',
      ),
      const ClinicalAppointmentActionScope(
        appointmentId: '1',
        action: 'delete',
        sourceCompanySlug: 'hospital_mia',
      ),
      const ClinicalAppointmentActionScope(
        appointmentId: '1',
        action: 'state',
        sourceCompanySlug: 'outside',
      ),
    ]) {
      await expectLater(
        session.api.formDefinition(
          ClinicalFormResource.appointmentAction,
          id: scope.appointmentId,
          appointmentScope: scope,
        ),
        throwsA(isA<ClinicalFailure>()),
      );
    }
    expect(transport.requests.length, before);
  });

  test(
    'scope devuelto exige cita, acción, fuente y ninguna clave extra',
    () async {
      for (final key in [
        'appointment_id',
        'action',
        'source_company_slug',
        'extra',
      ]) {
        final vector = _copy(corpus['serviciosmedicos']),
            scope = _scope(vector, 'state');
        vector['action_form_state']['data']['scope'][key] = key == 'action'
            ? 'cancel'
            : key == 'source_company_slug'
            ? 'medical_spa'
            : 999;
        final transport = AgendaCorpusTransport('serviciosmedicos', vector);
        final session = await agendaCorpusSession(
          'serviciosmedicos',
          transport,
        );
        addTearDown(session.dispose);
        await expectLater(
          session.api.formDefinition(
            ClinicalFormResource.appointmentAction,
            id: scope.appointmentId,
            appointmentScope: scope,
          ),
          throwsA(isA<ClinicalFailure>()),
          reason: key,
        );
        expect(_writes(transport), isEmpty);
      }
    },
  );

  test('descriptor de acciones rechaza duplicados, acción desconocida o fuente ausente', () async {
    for (final key in ['duplicate', 'unknown', 'source']) {
      final vector = _copy(corpus['serviciosmedicos']),
          scope = _scope(vector, 'state');
      final detail = vector['action_detail_state'];
      if (key == 'duplicate') {
        detail['data']['actions'][1] = _copy(detail['data']['actions'][0]);
      } else if (key == 'unknown') {
        detail['data']['actions'][0]['action'] = 'delete';
      } else {
        detail['meta'].remove('source_company_slug');
      }
      final transport = AgendaCorpusTransport('serviciosmedicos', vector);
      final session = await agendaCorpusSession('serviciosmedicos', transport);
      addTearDown(session.dispose);
      await expectLater(
        session.api.appointmentDetail(scope.appointmentId),
        throwsA(isA<ClinicalFailure>()),
      );
      expect(_writes(transport), isEmpty);
    }
  });

  test('conteos y rangos forjados del calendario no se muestran', () async {
    for (final key in [
      'reverse',
      'negative',
      'duplicate',
      'oversize',
      'source',
      'selected',
      'search',
    ]) {
      final vector = _copy(corpus['serviciosmedicos']),
          wire = vector['calendar_month'];
      if (key == 'reverse') wire['meta']['range_end'] = '2029-12-01';
      if (key == 'negative') wire['data']['calendar']['days'][0]['count'] = -1;
      if (key == 'duplicate') {
        wire['data']['calendar']['days'][1] = _copy(
          wire['data']['calendar']['days'][0],
        );
      }
      if (key == 'oversize') {
        wire['data']['calendar']['days'] = List.generate(
          62,
          (_) => _copy(wire['data']['calendar']['days'][0]),
        );
      }
      if (key == 'source') wire['meta']['source_company_slug'] = 'medical_spa';
      if (key == 'selected') wire['meta']['selected_date'] = '2030-01-05';
      if (key == 'search') wire['meta']['search_scope'] = 'all_dates';
      final transport = AgendaCorpusTransport('serviciosmedicos', vector);
      final session = await agendaCorpusSession('serviciosmedicos', transport);
      addTearDown(session.dispose);
      await expectLater(
        session.api.agenda(date: '2030-01-04', view: 'month'),
        throwsA(isA<ClinicalFailure>()),
        reason: key,
      );
    }
  });

  test('vista desconocida se rechaza sin GET y API antigua conserva ausencia de view', () async {
    final vector = corpus['hospital_mia'] as Map<String, dynamic>;
    final transport = AgendaCorpusTransport('hospital_mia', vector);
    final session = await agendaCorpusSession('hospital_mia', transport);
    addTearDown(session.dispose);
    final before = transport.requests.length;
    await expectLater(
      session.api.agenda(date: '2030-01-04', view: 'inventada'),
      throwsA(isA<ClinicalFailure>()),
    );
    expect(transport.requests.length, before);
    final page = await session.api.agenda(date: '2030-01-04');
    expect(page.calendar, isNull);
    expect(
      transport.requests.last.uri.queryParameters.containsKey('view'),
      false,
    );
  });

  test(
    'cada acción exige su permiso aunque editar general esté permitido',
    () async {
      for (final action in clinicalAppointmentActions) {
        final vector = _copy(corpus['hospital_mia']),
            scope = _scope(vector, action);
        final caps = vector['bootstrap']['capabilities'];
        caps['agenda_edit'] = true;
        if (action == 'marks') {
          caps['agenda_mark_paid'] = false;
          caps['agenda_mark_courtesy'] = false;
        } else {
          caps['agenda_$action'] = false;
        }
        final transport = AgendaCorpusTransport('hospital_mia', vector);
        final session = await agendaCorpusSession('hospital_mia', transport);
        addTearDown(session.dispose);
        final controller = _controller(session, scope),
            before = transport.requests.length;
        addTearDown(controller.dispose);
        await controller.load();
        expect(controller.failure?.code, 'writes_disabled');
        expect(transport.requests.length, before);
      }
    },
  );

  test('permiso de acción basta sin conceder el editor general', () async {
    for (final action in clinicalAppointmentActions) {
      final vector = _copy(corpus['hospital_mia']);
      vector['bootstrap']['capabilities']['agenda_edit'] = false;
      final transport = AgendaCorpusTransport('hospital_mia', vector);
      final session = await agendaCorpusSession('hospital_mia', transport);
      addTearDown(session.dispose);
      final controller = _controller(session, _scope(vector, action));
      addTearDown(controller.dispose);
      await controller.load();
      expect(controller.failure, isNull);
      expect(controller.definition, isNotNull);
      expect(controller.editable, true);
    }
  });

  test(
    'cancelación necesita confirmación y doble toque produce un solo POST',
    () async {
      final vector = corpus['hospital_mia'] as Map<String, dynamic>;
      final gate = Completer<ClinicalResponse>();
      final transport = AgendaCorpusTransport(
        'hospital_mia',
        vector,
        allowWrites: true,
        responseOverride: (request) =>
            request.method == 'POST' && request.uri.path.contains('/actions/')
            ? gate.future
            : null,
      );
      final session = await agendaCorpusSession('hospital_mia', transport);
      addTearDown(session.dispose);
      final controller = _controller(session, _scope(vector, 'cancel'));
      addTearDown(controller.dispose);
      await controller.load();
      controller.change('motivo', 'Motivo ficticio sin persistencia local');
      expect(controller.requiresSubmitConfirmation, true);
      await controller.submit();
      expect(_writes(transport), isEmpty);
      final save = controller.submit(confirmationAccepted: true);
      await controller.submit(confirmationAccepted: true);
      expect(_writes(transport), hasLength(1));
      final body =
          jsonDecode(_writes(transport).single.body!) as Map<String, dynamic>;
      expect(body.keys.toSet(), {'fields', 'revision', 'submission_key'});
      expect((body['fields'] as Map).keys, ['motivo']);
      gate.complete(transport.response(vector['action_result_cancel']));
      await save;
      expect(controller.savedId, _scope(vector, 'cancel').appointmentId);
      expect(controller.values, isEmpty);
    },
  );

  test(
    'resultado desconocido sólo reintenta manualmente el mismo cuerpo y grant',
    () async {
      final vector = corpus['hospital_mia'] as Map<String, dynamic>;
      var attempts = 0;
      late AgendaCorpusTransport transport;
      transport = AgendaCorpusTransport(
        'hospital_mia',
        vector,
        allowWrites: true,
        responseOverride: (request) {
          if (request.method != 'POST' ||
              !request.uri.path.contains('/actions/')) {
            return null;
          }
          if (++attempts == 1) {
            throw const ClinicalFailure('network_unavailable');
          }
          return transport.response(vector['action_result_state']);
        },
      );
      final session = await agendaCorpusSession('hospital_mia', transport);
      addTearDown(session.dispose);
      final controller = _controller(session, _scope(vector, 'state'));
      addTearDown(controller.dispose);
      await controller.load();
      controller.change('estado', 'realizada');
      await controller.submit();
      expect(controller.ambiguous, true);
      expect(_writes(transport), hasLength(1));
      controller.change('estado', 'confirmada');
      await controller.load();
      expect(controller.values['estado'], 'realizada');
      expect(_writes(transport), hasLength(1));
      await controller.submit();
      expect(_writes(transport), hasLength(2));
      expect(_writes(transport).first.body, _writes(transport).last.body);
      expect(controller.savedId, _scope(vector, 'state').appointmentId);
    },
  );

  test(
    'revocar origen durante guardado limpia datos y descarta respuesta tardía',
    () async {
      final vector = corpus['serviciosmedicos'] as Map<String, dynamic>;
      final gate = Completer<ClinicalResponse>();
      final transport = AgendaCorpusTransport(
        'serviciosmedicos',
        vector,
        allowWrites: true,
        responseOverride: (request) =>
            request.method == 'POST' && request.uri.path.contains('/actions/')
            ? gate.future
            : null,
      );
      final session = await agendaCorpusSession('serviciosmedicos', transport);
      addTearDown(session.dispose);
      session.selectedDate = DateTime(2030, 1, 4);
      session.selectedAgendaView = 'month';
      final controller = _controller(session, _scope(vector, 'state'));
      addTearDown(controller.dispose);
      await controller.load();
      controller.change('estado', 'realizada');
      final save = controller.submit();
      session.invalidateSource(
        const ClinicalFailure('source_device_revoked', status: 403),
      );
      expect(controller.values, isEmpty);
      expect(controller.definition, isNull);
      expect(session.ready, true);
      expect(session.saveWarning, isNotNull);
      gate.complete(transport.response(vector['action_result_state']));
      await save;
      expect(controller.savedId, isNull);
      expect(clinicDate(session.selectedDate), '2030-01-04');
      expect(session.selectedAgendaView, 'month');
      expect(_writes(transport), hasLength(1));
    },
  );

  test(
    'expiración de formulario exige GET explícito sin reenviar la operación',
    () async {
      final vector = corpus['hospital_mia'] as Map<String, dynamic>;
      final transport = AgendaCorpusTransport(
        'hospital_mia',
        vector,
        allowWrites: true,
        responseOverride: (request) =>
            request.method == 'POST' && request.uri.path.contains('/actions/')
            ? const ClinicalResponse(
                409,
                {'content-type': 'application/json'},
                [
                  123,
                  34,
                  111,
                  107,
                  34,
                  58,
                  102,
                  97,
                  108,
                  115,
                  101,
                  44,
                  34,
                  99,
                  111,
                  100,
                  101,
                  34,
                  58,
                  34,
                  102,
                  111,
                  114,
                  109,
                  95,
                  101,
                  120,
                  112,
                  105,
                  114,
                  101,
                  100,
                  34,
                  44,
                  34,
                  101,
                  114,
                  114,
                  111,
                  114,
                  34,
                  58,
                  34,
                  69,
                  120,
                  112,
                  105,
                  114,
                  97,
                  100,
                  111,
                  34,
                  125,
                ],
              )
            : null,
      );
      final session = await agendaCorpusSession('hospital_mia', transport);
      addTearDown(session.dispose);
      final controller = _controller(session, _scope(vector, 'marks'));
      addTearDown(controller.dispose);
      await controller.load();
      controller.change('pagada', true);
      await controller.submit();
      expect(controller.needsReload, true);
      expect(controller.ambiguous, false);
      await controller.submit();
      expect(_writes(transport), hasLength(1));
      await controller.load();
      expect(controller.needsReload, false);
      expect(controller.editable, true);
    },
  );
}
