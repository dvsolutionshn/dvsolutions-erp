import 'dart:async';
import 'dart:convert';

import 'package:clinica_mobile/src/clinical_api.dart';
import 'package:clinica_mobile/src/clinical_form_models.dart';
import 'package:clinica_mobile/src/clinical_form_state.dart';
import 'package:clinica_mobile/src/clinical_record_models.dart';
import 'package:clinica_mobile/src/clinical_record_state.dart';
import 'package:clinica_mobile/src/clinical_state.dart';
import 'package:clinica_mobile/src/models.dart';
import 'package:flutter_test/flutter_test.dart';

import 'native_api_client_test.dart' as fixtures;

Map<String, dynamic> recordBootstrap([String company = 'hospital_mia']) =>
    fixtures.testBootstrap(company)
      ..['capabilities'] = {
        'patients_list': true,
        'patient_detail': true,
        'agenda_read': true,
        'clinical_record_read': true,
        'clinical_note_create': true,
      };
Map<String, dynamic> recordHub({
  String company = 'hospital_mia',
  bool limited = false,
  bool read = true,
  bool create = true,
  bool general = true,
}) => {
  'ok': true,
  'company': fixtures.testCompany(company),
  'data': {
    'patient': {
      'id': 1,
      'name': 'Paciente ficticio de expediente',
      if (!limited) 'record_code': 'QA-0001',
    },
    'projection': limited ? 'limited' : 'full',
    'sections': [
      {'key': 'notes', 'title': 'Notas clínicas'},
    ],
    'note_types': [
      {
        'namespace': 'specialty',
        'type': 'enfermeria',
        'label': 'Enfermería',
        'can_read': read,
        'can_create': create,
      },
      {
        'namespace': 'specialty',
        'type': 'capilar',
        'label': 'Capilar',
        'can_read': read,
        'can_create': create,
      },
    ],
    'can_read_general': general,
  },
};
Map<String, dynamic> recordNote({
  String type = 'enfermeria',
  bool locked = false,
  int id = 7,
  int patient = 1,
}) => {
  'id': id,
  'patient_id': patient,
  'namespace': 'specialty',
  'type': type,
  'title': type == 'enfermeria' ? 'Nota de Enfermería' : 'Nota Capilar',
  'occurred_at': '2026-12-10T09:15:00',
  'status': locked ? 'finalizada' : 'borrador',
  'status_label': locked ? 'Finalizada' : 'Borrador',
  'locked': locked,
  'can_edit': !locked,
  'author': 'Profesional ficticio',
  'created_at': '2026-12-10T09:16:00',
  'updated_at': '2026-12-10T09:17:00',
};
Map<String, dynamic> recordNotes({
  String company = 'hospital_mia',
  String? type,
  int page = 1,
  bool locked = false,
}) => {
  'ok': true,
  'company': fixtures.testCompany(company),
  'data': {
    'items': [
      recordNote(
        type: type ?? 'enfermeria',
        locked: locked,
        id: page == 1 ? 7 : 8,
      ),
    ],
  },
  'meta': {
    'page': page,
    'page_size': 25,
    'total': 26,
    'has_more': page == 1,
    'next_page': page == 1 ? 2 : null,
  },
};
Map<String, dynamic> recordDetail({
  String company = 'hospital_mia',
  String type = 'enfermeria',
  bool locked = false,
  int id = 7,
}) => {
  'ok': true,
  'company': fixtures.testCompany(company),
  'data': {
    ...recordNote(type: type, locked: locked, id: id),
    'sections': [
      {
        'title': 'Contenido de la atención',
        'fields': [
          {
            'label': 'Nota clínica',
            'value': 'Contenido clínico ficticio autorizado.',
          },
        ],
      },
    ],
    'audit': [
      {'label': 'Creada por', 'value': 'Profesional ficticio'},
      {'label': 'Actualizada', 'value': '10/12/2026 09:17 AM'},
    ],
  },
};
Map<String, dynamic> generalRecord({
  String company = 'hospital_mia',
  bool available = true,
  bool pending = false,
}) => {
  'ok': true,
  'company': fixtures.testCompany(company),
  'data': {
    'patient_id': 1,
    'available': available,
    'pending_completion': pending,
    'sections': available
        ? [
            {
              'title': 'Antecedentes declarados',
              'fields': [
                {
                  'label': 'Información recibida',
                  'value': 'Respuesta anamnésica ficticia, no es una nota.',
                },
              ],
            },
          ]
        : [],
  },
};
Map<String, dynamic> recordForm({
  String company = 'hospital_mia',
  String type = 'enfermeria',
  int? id,
}) => {
  'ok': true,
  'company': fixtures.testCompany(company),
  'data': {
    'schema_version': 1,
    'resource_id': id,
    'revision': 'a' * 64,
    'submission_key': 'b' * 32,
    'patient': {'id': 1, 'name': 'Paciente ficticio de expediente'},
    'scope': {'patient_id': 1, 'namespace': 'specialty', 'note_type': type},
    'sections': [
      {
        'title': 'Registro y nota clínica',
        'fields': [
          {
            'name': 'fecha_atencion',
            'label': 'Fecha de atención',
            'type': 'datetime',
            'required': true,
            'value': '2026-12-10T09:15:00',
          },
          {
            'name': 'observaciones',
            'label': 'Nota de atención',
            'type': 'textarea',
            'required': true,
            'value': id == null ? '' : 'Nota anterior ficticia',
          },
          if (type == 'capilar') ...[
            {
              'name': 'editar_respuestas_base',
              'label': 'Editar respuestas guardadas',
              'type': 'boolean',
              'required': false,
              'value': false,
            },
            {
              'name': 'respuesta_base',
              'label': 'Respuesta guardada',
              'type': 'choice',
              'required': false,
              'value': 'previa',
              'choices': [
                {'value': 'previa', 'label': 'Respuesta previa'},
                {'value': 'nueva', 'label': 'Respuesta corregida'},
              ],
              'enabled_if': {'field': 'editar_respuestas_base', 'value': true},
            },
          ],
          {
            'name': 'estado',
            'label': 'Estado',
            'type': 'choice',
            'required': true,
            'value': 'borrador',
            'choices': [
              {'value': 'borrador', 'label': 'Borrador'},
              {'value': 'finalizada', 'label': 'Finalizada'},
            ],
          },
        ],
      },
    ],
    if (type == 'enfermeria')
      'submit_confirmation': {
        'field': 'estado',
        'value': 'finalizada',
        'title': 'La nota quedará bloqueada',
        'message':
            'Al finalizar, esta nota quedará permanentemente en sólo lectura.',
        'confirm_label': 'Finalizar nota',
      },
  },
};

fixtures.FakeClinicalTransport recordTransport({
  String company = 'hospital_mia',
  bool limited = false,
  bool read = true,
  bool create = true,
  bool general = true,
  bool locked = false,
  FutureOr<ClinicalResponse?> Function(ClinicalRequest)? override,
}) => fixtures.FakeClinicalTransport((request) async {
  final custom = await override?.call(request);
  if (custom != null) return custom;
  final path = request.uri.path;
  if (path.endsWith('/auth/login/')) {
    return fixtures.jsonResponse(fixtures.testLogin(company));
  }
  if (path.endsWith('/auth/logout/')) {
    return fixtures.jsonResponse({'ok': true});
  }
  if (path.endsWith('/bootstrap/')) {
    final value = recordBootstrap(company);
    value['capabilities']['patient_detail'] = !limited;
    value['capabilities']['clinical_note_create'] = create;
    return fixtures.jsonResponse(value);
  }
  if (path.endsWith('/patients/')) {
    final data = fixtures.testPatients(slug: company, detail: !limited);
    data['data']['items'][0]['can_view_record'] = true;
    return fixtures.jsonResponse(data);
  }
  if (path.endsWith('/patients/1/')) {
    return fixtures.jsonResponse({
      'ok': true,
      'company': fixtures.testCompany(company),
      'data': {
        'id': 1,
        'name': 'Paciente ficticio de expediente',
        'can_view_record': true,
      },
    });
  }
  if (path.endsWith('/agenda/')) {
    return fixtures.jsonResponse(
      fixtures.testAgenda(
        slug: company,
        day: request.uri.queryParameters['date']!,
      ),
    );
  }
  if (path.endsWith('/record/')) {
    return fixtures.jsonResponse(
      recordHub(
        company: company,
        limited: limited,
        read: read,
        create: create,
        general: general,
      ),
    );
  }
  if (path.endsWith('/record/general/')) {
    return fixtures.jsonResponse(generalRecord(company: company));
  }
  if (path.endsWith('/notes/')) {
    return fixtures.jsonResponse(
      recordNotes(
        company: company,
        type: request.uri.queryParameters['type'],
        page: int.parse(request.uri.queryParameters['page']!),
        locked: locked,
      ),
    );
  }
  final match = RegExp(r'/notes/specialty/([a-z_]+)/(?:([0-9]+)/)?')
      .firstMatch(path);
  if (match != null) {
    final type = match.group(1)!, id = match.group(2);
    if (path.endsWith('/form/')) {
      return fixtures.jsonResponse(
        recordForm(
          company: company,
          type: type,
          id: id == null ? null : int.parse(id),
        ),
      );
    }
    if (request.method == 'POST') {
      return fixtures.jsonResponse({
        'ok': true,
        'company': fixtures.testCompany(company),
        'data': {'id': id == null ? 17 : int.parse(id), 'saved': true},
      });
    }
    return fixtures.jsonResponse(
      recordDetail(
        company: company,
        type: type,
        id: int.parse(id!),
        locked: locked,
      ),
    );
  }
  throw StateError('Unexpected synthetic record route');
});

Future<ClinicalSessionController> recordSession(
  fixtures.FakeClinicalTransport transport, {
  String company = 'hospital_mia',
}) async {
  final session = ClinicalSessionController(fixtures.testClient(transport))
    ..selectedCompany = company;
  await session.login(username: 'synthetic', password: 'synthetic');
  return session;
}

void main() {
  for (final company in clinicCompanies) {
    test(
      'Expediente/notas/historia general respetan alcance ${company.slug}',
      () async {
        final transport = recordTransport(company: company.slug);
        final session = await recordSession(transport, company: company.slug);
        addTearDown(session.dispose);
        final hub = await session.api.clinicalRecord('1');
        expect(hub.patientId, '1');
        expect(hub.noteTypes.length, 2);
        final list = await session.api.clinicalNotes(
          '1',
          type: 'enfermeria',
          page: 2,
        );
        expect(list.page, 2);
        expect(
          transport.requests.last.uri.queryParameters['namespace'],
          'specialty',
        );
        expect(list.items.single.type, 'enfermeria');
        final note = await session.api.clinicalNote(
          const ClinicalNoteScope(patientId: '1', type: 'enfermeria'),
          '7',
        );
        expect(note.summary.occurredAt.hour, 9);
        expect(note.sections.single.fields.single.value, contains('ficticio'));
        final general = await session.api.clinicalGeneral('1');
        expect(general.available, isTrue);
        expect(
          general.sections.single.fields.single.value,
          contains('no es una nota'),
        );
      },
    );
    test(
      'Crear/editar nota scoped reusa schema/receipt sin tocar historia general ${company.slug}',
      () async {
        final transport = recordTransport(company: company.slug);
        final session = await recordSession(transport, company: company.slug);
        addTearDown(session.dispose);
        for (final id in <String?>[null, '7']) {
          final form = ClinicalFormController(
            session,
            ClinicalFormResource.note,
            id: id,
            noteScope: const ClinicalNoteScope(
              patientId: '1',
              type: 'enfermeria',
            ),
          );
          await form.load();
          expect(
            form.definition!.patientName,
            'Paciente ficticio de expediente',
          );
          form.change('observaciones', 'Nueva nota fechada');
          await form.submit();
          expect(form.savedId, id ?? '17');
          final write = transport.requests.last;
          expect(
            write.uri.path,
            '/api/clinica/mobile/v1/patients/1/notes/specialty/enfermeria/${id == null ? '' : '$id/'}',
          );
          final body = jsonDecode(write.body!) as Map;
          expect(body.keys.toSet(), {'fields', 'revision', 'submission_key'});
          expect(body['fields']['observaciones'], 'Nueva nota fechada');
          expect(write.method, 'POST');
          form.dispose();
        }
        expect(transport.requests.where((r) => r.method == 'DELETE'), isEmpty);
        expect(
          transport.requests.any(
            (r) =>
                r.uri.path.endsWith('/record/general/') && r.method == 'POST',
          ),
          isFalse,
        );
      },
    );
  }
  test('Guardias de cuestionario son metadata: no cambia ni envía preguntas deshabilitadas', () async {
    final transport = recordTransport();
    final session = await recordSession(transport);
    addTearDown(session.dispose);
    final form = ClinicalFormController(
      session,
      ClinicalFormResource.note,
      noteScope: const ClinicalNoteScope(patientId: '1', type: 'capilar'),
    );
    addTearDown(form.dispose);
    await form.load();
    form.change('respuesta_base', 'nueva');
    expect(form.values['respuesta_base'], 'previa');
    form.change('observaciones', 'Nota nueva');
    await form.submit();
    expect(
      (jsonDecode(transport.requests.last.body!)['fields'] as Map).containsKey(
        'respuesta_base',
      ),
      isFalse,
    );
    final edited = ClinicalFormController(
      session,
      ClinicalFormResource.note,
      id: '7',
      noteScope: const ClinicalNoteScope(patientId: '1', type: 'capilar'),
    );
    addTearDown(edited.dispose);
    await edited.load();
    edited.change('editar_respuestas_base', true);
    edited.change('respuesta_base', 'nueva');
    await edited.submit();
    expect(
      jsonDecode(transport.requests.last.body!)['fields']['respuesta_base'],
      'nueva',
    );
  });
  test('Finalización exige confirmación metadata antes de POST y respeta bloqueo de lectura', () async {
    final transport = recordTransport(locked: true);
    final session = await recordSession(transport);
    addTearDown(session.dispose);
    final form = ClinicalFormController(
      session,
      ClinicalFormResource.note,
      noteScope: const ClinicalNoteScope(patientId: '1', type: 'enfermeria'),
    );
    addTearDown(form.dispose);
    await form.load();
    form.change('observaciones', 'Nota');
    form.change('estado', 'finalizada');
    expect(form.requiresSubmitConfirmation, isTrue);
    final count = transport.requests.length;
    await form.submit();
    expect(transport.requests.length, count);
    await form.submit(confirmationAccepted: true);
    expect(form.savedId, '17');
    final detail = await session.api.clinicalNote(
      const ClinicalNoteScope(patientId: '1', type: 'enfermeria'),
      '7',
    );
    expect(detail.summary.locked, isTrue);
    expect(detail.summary.canEdit, isFalse);
  });
  test(
    'Scope equivocado de nota/schema nunca se presenta ni habilita guardado',
    () async {
      for (final fault in ['patient', 'type', 'id', 'company', 'schema']) {
        final transport = recordTransport(
          override: (request) {
            if (!request.uri.path.contains('/notes/specialty/')) return null;
            final data = fault == 'schema' ? recordForm(id: 7) : recordDetail();
            if (fault == 'patient') data['data']['patient_id'] = 2;
            if (fault == 'type') data['data']['type'] = 'capilar';
            if (fault == 'id') data['data']['id'] = 8;
            if (fault == 'company') {
              data['company'] = fixtures.testCompany('medical_spa');
            }
            if (fault == 'schema') data['data']['scope']['patient_id'] = 2;
            return fixtures.jsonResponse(data);
          },
        );
        final session = await recordSession(transport);
        addTearDown(session.dispose);
        await expectLater(
          fault == 'schema'
              ? session.api.formDefinition(
                  ClinicalFormResource.note,
                  id: '7',
                  noteScope: const ClinicalNoteScope(
                    patientId: '1',
                    type: 'enfermeria',
                  ),
                )
              : session.api.clinicalNote(
                  const ClinicalNoteScope(patientId: '1', type: 'enfermeria'),
                  '7',
                ),
          throwsA(isA<ClinicalFailure>()),
        );
        expect(
          transport.requests.any(
            (r) => r.method == 'POST' && !r.uri.path.endsWith('/auth/login/'),
          ),
          isFalse,
        );
      }
    },
  );
  test('Suspensión/403 descarta cuerpo y auditoría y una respuesta tardía no restaura nota', () async {
    final pending = Completer<ClinicalResponse>();
    final transport = recordTransport(
      override: (request) =>
          request.uri.path.endsWith('/enfermeria/7/') ? pending.future : null,
    );
    final session = await recordSession(transport);
    addTearDown(session.dispose);
    final read = ClinicalScopedRead<ClinicalNoteDetail>(
      session,
      () => session.api.clinicalNote(
        const ClinicalNoteScope(patientId: '1', type: 'enfermeria'),
        '7',
      ),
    );
    addTearDown(read.dispose);
    final loading = read.load();
    session.suspend();
    pending.complete(fixtures.jsonResponse(recordDetail()));
    await loading;
    expect(read.data, isNull);
    expect(read.failure, isNull);
    expect(read.current, isFalse);
  });
  test('Historia general pendiente nunca se finge completa ni se transforma en nota', () async {
    final transport = recordTransport(
      override: (r) => r.uri.path.endsWith('/record/general/')
          ? fixtures.jsonResponse(
              generalRecord(available: false, pending: true),
            )
          : null,
    );
    final session = await recordSession(transport);
    addTearDown(session.dispose);
    final value = await session.api.clinicalGeneral('1');
    expect(value.available, isFalse);
    expect(value.pendingCompletion, isTrue);
    expect(value.sections, isEmpty);
  });
  test(
    'Texto clínico heredado extenso se consulta y se preserva sin reenviarlo',
    () async {
      final legacy = 'x' * 200001;
      final transport = recordTransport(
        override: (request) {
          if (request.uri.path.endsWith('/enfermeria/7/form/')) {
            final schema = recordForm(id: 7);
            final field = schema['data']['sections'][0]['fields'][1];
            field['value'] = legacy;
            field['read_only'] = true;
            return fixtures.jsonResponse(schema);
          }
          if (request.uri.path.endsWith('/enfermeria/7/') &&
              request.method == 'GET') {
            final detail = recordDetail();
            detail['data']['sections'][0]['fields'][0]['value'] = legacy;
            return fixtures.jsonResponse(detail);
          }
          return null;
        },
      );
      final session = await recordSession(transport);
      addTearDown(session.dispose);
      const scope = ClinicalNoteScope(patientId: '1', type: 'enfermeria');
      final note = await session.api.clinicalNote(scope, '7');
      expect(note.sections.first.fields.first.value, legacy);
      final form = ClinicalFormController(
        session,
        ClinicalFormResource.note,
        id: '7',
        noteScope: scope,
      );
      addTearDown(form.dispose);
      await form.load();
      expect(form.definition, isNotNull);
      expect(
        (form.definition!.fields
                    .firstWhere((field) => field.name == 'observaciones')
                    .value
                as String)
            .length,
        legacy.length,
      );
      expect(form.values.containsKey('observaciones'), isFalse);
      form.change('observaciones', 'No debe cambiarse');
      expect(form.values.containsKey('observaciones'), isFalse);
      form.change('fecha_atencion', '2026-12-11T10:00:00');
      await form.submit();
      final saved = transport.requests.lastWhere(
        (request) =>
            request.method == 'POST' &&
            request.uri.path.endsWith('/enfermeria/7/'),
      );
      final body = jsonDecode(saved.body!) as Map;
      expect(body['fields'], {'fecha_atencion': '2026-12-11T10:00:00'});
    },
  );
}
