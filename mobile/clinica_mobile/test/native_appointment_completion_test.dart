// Synthetic private transport. No sockets, provider calls or domain writes.
import 'dart:convert';
import 'dart:async';

import 'package:clinica_mobile/src/clinical_api.dart';
import 'package:clinica_mobile/src/clinical_form_models.dart';
import 'package:clinica_mobile/src/clinical_form_state.dart';
import 'package:clinica_mobile/src/clinical_state.dart';
import 'package:clinica_mobile/src/models.dart';
import 'package:clinica_mobile/src/screens/clinical_form_screen.dart';
import 'package:clinica_mobile/src/screens/clinical_appointment_control_screen.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'native_api_client_test.dart' as base;
import 'native_invoices_contract_test.dart' as invoices;
import 'native_document_widgets_test.dart' show documentSize;
import 'native_workflow_widgets_test.dart' show revealForm, pumpWorkflowRoute;

Map<String, dynamic> field(
  String name,
  String type, {
  Object? value,
  bool required = false,
  bool readOnly = false,
  List<Map<String, dynamic>> choices = const [],
}) => {
  'name': name,
  'label': name,
  'type': type,
  'required': required,
  'read_only': readOnly,
  'value':
      value ??
      (type == 'boolean'
          ? false
          : type == 'relation'
          ? null
          : ''),
  if (type == 'relation') 'lookup': {'field': name},
  if (choices.isNotEmpty) 'choices': choices,
};
Map<String, dynamic> createScope() => {
  'patient_id': 5,
  'kind': 'camara_hiperbarica',
  'program_id': null,
  'session_id': null,
  'appointment_id': 11,
  'source_company_slug': 'hospital_mia',
};
Map<String, dynamic> controlDescriptor({
  bool create = true,
  bool locked = false,
}) => {
  'kind': 'camara_hiperbarica',
  'label': 'Cámara hiperbárica · Con cita',
  'appointment_id': 11,
  'source_company': base.testCompany(),
  'can_create': create,
  'can_read': true,
  'locked': locked,
  'scope': createScope(),
};
Map<String, dynamic> existingDescriptor({bool locked = false}) => {
  'scope': {...createScope(), 'program_id': 7, 'session_id': 77},
  'source_company': base.testCompany(),
  'can_edit': !locked,
  'locked': locked,
};
Map<String, dynamic> appointmentCompletionForm(
  String company, {
  String revision = 'a',
  bool linked = false,
  bool auxiliary = false,
  String kind = 'patient',
}) => {
  'schema_version': 1,
  'resource_id': linked ? 11 : null,
  'revision': revision * 64,
  'submission_key': 'b' * 32,
  'source_company': base.testCompany(),
  'title': linked ? 'Registrar sesión' : 'Programar atención',
  if (linked) 'scope': createScope(),
  if (linked) 'patient': {'id': 5, 'name': 'Paciente sintético'},
  if (auxiliary)
    'scope': {
      'kind': kind,
      'appointment_id': null,
      'source_company_slug': 'hospital_mia',
    },
  'sections': [
    {
      'title': auxiliary
          ? 'Alta auxiliar'
          : linked
          ? 'Sesión de la cita'
          : 'Paciente y atención',
      'fields': auxiliary
          ? [field('nombre', 'text', required: true)]
          : linked
          ? [
              field(
                'observaciones',
                'textarea',
                value: 'Observación del control',
              ),
              field(
                'accion',
                'choice',
                value: 'borrador',
                choices: [
                  {'value': 'borrador', 'label': 'Guardar borrador'},
                  {'value': 'finalizar', 'label': 'Finalizar sesión'},
                ],
              ),
            ]
          : [
              field(
                'paciente',
                'relation',
                value: {'id': 5, 'label': 'Paciente sintético'},
                required: true,
              ),
              field(
                'servicio_clinico',
                'relation',
                value: {'id': 1, 'label': 'Cámara hiperbárica'},
                required: true,
              ),
              field('fecha_cita', 'date', value: '2026-12-10'),
              field(
                'hora_cita',
                'choice',
                value: '09:00',
                choices: [
                  {'value': '09:00', 'label': '09:00'},
                  {'value': '10:00', 'label': '10:00'},
                ],
              ),
              field(
                'periodo_cita',
                'choice',
                value: 'AM',
                choices: [
                  {'value': 'AM', 'label': 'AM'},
                  {'value': 'PM', 'label': 'PM'},
                ],
              ),
              field(
                'observacion',
                'textarea',
                value: 'Nota de la cita preservada',
              ),
              {
                ...field(
                  'enviar_confirmacion_whatsapp',
                  'boolean',
                  value: true,
                  readOnly: true,
                ),
                'help_text':
                    'El procesamiento original activa esta notificación.',
              },
            ],
    },
  ],
  if (!auxiliary && !linked)
    'appointment': {
      'details_enabled': company == 'hospital_mia',
      'max_details': 32,
      'initial_details': [],
      'services': [
        {'id': 1, 'kind': 'camara_hiperbarica'},
        {'id': 2, 'kind': 'tratamientos'},
      ],
      'hours': [
        {'value': '09:00', 'label': '09:00'},
        {'value': '10:00', 'label': '10:00'},
      ],
      'periods': [
        {'value': 'AM', 'label': 'AM'},
        {'value': 'PM', 'label': 'PM'},
      ],
      'can_create_patient': true,
      'can_create_treatment': company == 'hospital_mia',
    },
  if (linked)
    'submit_confirmation': {
      'field': 'accion',
      'value': 'finalizar',
      'title': 'Finalizar sesión',
      'message': 'Una sesión finalizada se bloquea.',
      'confirm_label': 'Confirmar finalizar',
    },
};

class AppointmentCompletionTransport extends invoices.InvoiceTransport {
  AppointmentCompletionTransport(super.company);
  bool unknown = false, locked = false, areaOnly = false, multi = false;
  bool requireClinical = false, validation = false;
  Future<ClinicalResponse>? stalledPost;
  @override
  Future<ClinicalResponse> send(ClinicalRequest request) async {
    final path = request.uri.path;
    if (path.contains('/auth/')) return super.send(request);
    requests.add(request);
    if (request.method == 'POST' && stalledPost != null) return stalledPost!;
    if (path.endsWith('/bootstrap/')) {
      return base.jsonResponse({
        ...base.testBootstrap(company),
        'capabilities': {
          'agenda_read': !areaOnly,
          'agenda_create': true,
          'agenda_edit': true,
          'patients_list': false,
          'agenda_quick_patient': true,
          'agenda_quick_treatment': company == 'hospital_mia',
          'linked_control_read_camara_hiperbarica': true,
          'linked_control_write_camara_hiperbarica': true,
        },
      });
    }
    if (path.endsWith('/workspace/')) {
      return base.jsonResponse(envelope({'modules': []}));
    }
    if (path.endsWith('/agenda/form/')) {
      formLoads++;
      return base.jsonResponse(
        envelope(
          appointmentCompletionForm(
            company,
            revision: formLoads == 1 ? 'a' : 'c',
          ),
        ),
      );
    }
    if (path.contains('/auxiliaries/')) {
      if (request.method == 'POST') {
        if (unknown) throw const ClinicalFailure('network_unavailable');
        return base.jsonResponse(
          envelope({
            'id': 12,
            'saved': true,
            'selected': {'id': 12, 'label': 'Paciente nuevo sintético'},
          }),
        );
      }
      return base.jsonResponse(
        envelope(
          appointmentCompletionForm(
            company,
            auxiliary: true,
            kind: path.contains('/treatment/') ? 'treatment' : 'patient',
          ),
        ),
      );
    }
    if (path.endsWith('/agenda/progress/')) {
      return base.jsonResponse(
        envelope({
          'patient_id': int.parse(request.uri.queryParameters['patient_id']!),
          'therapy_capacity': 30,
          'choices': [
            {
              'key': 'camara-1',
              'kind': 'camara_hiperbarica',
              'label': 'Sesión 1',
              'completed': true,
              'values': {'tipo': 'camara', 'clave': 'camara-1', 'sesion': 1},
            },
            {
              'key': 'camara-2',
              'kind': 'camara_hiperbarica',
              'label': 'Sesión 2',
              'completed': false,
              'values': {'tipo': 'camara', 'clave': 'camara-2', 'sesion': 2},
            },
          ],
        }),
      );
    }
    if (path.endsWith('/agenda/controls/camara_hiperbarica/')) {
      return base.jsonResponse({
        ...page([
          {
            'appointment_id': 11,
            'patient_id': 5,
            'patient_name': 'Paciente sintético',
            'time': '2026-12-10T09:00:00',
            'control_action': controlDescriptor(
              create: !locked,
              locked: locked,
            ),
          },
        ]),
        'data': {
          'kind': 'camara_hiperbarica',
          'label': 'Cámara desde citas',
          'source_company': base.testCompany(),
          'date': request.uri.queryParameters['date'],
          'items': [
            {
              'appointment_id': 11,
              'patient_id': 5,
              'patient_name': 'Paciente sintético',
              'time': '${request.uri.queryParameters['date']}T09:00:00',
              'control_action': controlDescriptor(
                create: !locked,
                locked: locked,
              ),
            },
          ],
        },
      });
    }
    if (path.endsWith('/agenda/11/controls/camara_hiperbarica/form/')) {
      final form = appointmentCompletionForm(company, linked: true);
      if (requireClinical) {
        form['sections'][0]['fields'][0]['required'] = true;
        form['sections'][0]['fields'][0]['value'] = '';
      }
      return base.jsonResponse(envelope(form));
    }
    if (path.endsWith('/sessions/77/linked/form/')) {
      final form = appointmentCompletionForm(company, linked: true);
      form['resource_id'] = 77;
      form['scope'] = existingDescriptor()['scope'];
      return base.jsonResponse(envelope(form));
    }
    if (path.endsWith('/agenda/11/controls/camara_hiperbarica/')) {
      if (request.method == 'POST') {
        if (unknown) throw const ClinicalFailure('network_unavailable');
        if (validation) {
          return base.jsonResponse({
            'ok': false,
            'code': 'validation_error',
            'field_errors': {
              'observaciones': [
                'Dato clínico requerido por el formulario original.',
              ],
            },
            'non_field_errors': [],
          }, 422);
        }
        return base.jsonResponse(
          envelope({
            'id': 77,
            'saved': true,
            'outcome': 'draft_saved',
            'finalized': false,
            'field_errors': {},
            'non_field_errors': ['Faltan datos; borrador guardado.'],
            'linked_control': existingDescriptor(),
          }),
        );
      }
      return base.jsonResponse(
        envelope({
          'id': 11,
          'patient_id': 5,
          'kind': 'camara_hiperbarica',
          'source_company': base.testCompany(),
          'can_create': !locked,
          'locked': locked,
          'linked_control': locked ? existingDescriptor(locked: true) : null,
          'sections': [
            {
              'title': 'Sesión de la cita',
              'fields': [
                {
                  'label': 'Estado',
                  'value': locked ? 'Finalizada' : 'Sin registro',
                },
              ],
            },
          ],
        }),
      );
    }
    if (path.endsWith('/agenda/') && request.method == 'POST') {
      return base.jsonResponse(
        envelope(
          multi
              ? {
                  'id': 11,
                  'saved': true,
                  'outcome': 'appointments_created',
                  'created_ids': [11, 12],
                  'count': 2,
                }
              : {'id': 11, 'saved': true},
        ),
      );
    }
    throw StateError('Unexpected synthetic appointment route $path');
  }
}

Future<ClinicalSessionController> completionSession(
  AppointmentCompletionTransport transport,
) => invoices.invoiceSession(transport);

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  for (final company in clinicCompanies) {
    test(
      'typed appointment descriptors preserve four-company scope ${company.slug}',
      () async {
        final transport = AppointmentCompletionTransport(company.slug),
            session = await completionSession(transport);
        addTearDown(session.dispose);
        final form = await session.api.formDefinition(
          ClinicalFormResource.appointment,
        );
        expect(
          form.appointment!.detailsEnabled,
          company.slug == 'hospital_mia',
        );
        expect(form.appointment!.canCreatePatient, true);
        expect(
          form.fields
              .firstWhere((v) => v.name == 'enviar_confirmacion_whatsapp')
              .readOnly,
          true,
        );
        final state = ClinicalFormController(
          session,
          ClinicalFormResource.appointment,
        );
        addTearDown(state.dispose);
        await state.load();
        state.change('observacion', 'Texto completo preservado');
        expect(await state.rebaseAppointmentAfterAuxiliary(), true);
        expect(state.values['observacion'], 'Texto completo preservado');
        expect(
          transport.requests.where(
            (r) => r.method == 'POST' && r.uri.path.contains('/agenda/'),
          ),
          isEmpty,
        );
      },
    );
    testWidgets('appointment editor ${company.slug} 320 text2 privacy', (
      tester,
    ) async {
      await documentSize(tester, scale: 2);
      final transport = AppointmentCompletionTransport(company.slug),
          session = (await tester.runAsync(
            () => completionSession(transport),
          ))!;
      addTearDown(session.dispose);
      await pumpWorkflowRoute(
        tester,
        ClinicalFormScreen(
          session: session,
          resource: ClinicalFormResource.appointment,
        ),
      );
      await revealForm(
        tester,
        find.byKey(const ValueKey('appointment-quick-patient')),
      );
      expect(find.text('Crear paciente sin salir'), findsOneWidget);
      session.suspend();
      await tester.pumpAndSettle();
      expect(find.text('Paciente sintético'), findsNothing);
      expect(tester.takeException(), isNull);
    });
  }
  test(
    'unknown first create is frozen and retains no PHI after suspension',
    () async {
      final transport = AppointmentCompletionTransport('hospital_mia')
            ..unknown = true,
          session = await completionSession(transport);
      addTearDown(session.dispose);
      final state = ClinicalFormController(
        session,
        ClinicalFormResource.linkedControlCreate,
        id: '11',
        linkedCreateScope: const ClinicalLinkedControlCreateScope(
          patientId: '5',
          kind: 'camara_hiperbarica',
          appointmentId: '11',
          sourceCompanySlug: 'hospital_mia',
        ),
      );
      addTearDown(state.dispose);
      await state.load();
      expect(state.definition, isNotNull);
      await state.submit();
      expect(state.ambiguous, true);
      await state.submit();
      expect(
        transport.requests
            .where(
              (r) => r.method == 'POST' && r.uri.path.contains('/controls/'),
            )
            .length,
        1,
      );
      session.suspend();
      expect(state.values, isEmpty);
      expect(session.saveWarning, isNotNull);
    },
  );
  testWidgets(
    'area-only reader opens locked control without agenda directory',
    (tester) async {
      await documentSize(tester, width: 390);
      final transport = AppointmentCompletionTransport('hospital_mia')
            ..areaOnly = true
            ..locked = true,
          session = (await tester.runAsync(
            () => completionSession(transport),
          ))!;
      addTearDown(session.dispose);
      final action = ClinicalAppointmentControlAction(
        scope: const ClinicalLinkedControlCreateScope(
          patientId: '5',
          kind: 'camara_hiperbarica',
          appointmentId: '11',
          sourceCompanySlug: 'hospital_mia',
        ),
        label: 'Cámara desde citas',
        sourceName: 'Hospital Mía',
        sourceInitial: 'H',
        canCreate: false,
        canRead: true,
        locked: true,
      );
      await pumpWorkflowRoute(
        tester,
        ClinicalAppointmentControlScreen(session: session, action: action),
      );
      expect(find.text('Finalizada'), findsOneWidget);
      expect(
        find.byKey(const Key('appointment-control-open-editor')),
        findsNothing,
      );
      expect(
        transport.requests.where(
          (r) => r.method == 'GET' && RegExp(r'/agenda/$').hasMatch(r.uri.path),
        ),
        isEmpty,
      );
      expect(tester.takeException(), isNull);
    },
  );
  testWidgets(
    'selected server choice serializes original row and time without raw JSON',
    (tester) async {
      await documentSize(tester, width: 390);
      final transport = AppointmentCompletionTransport('hospital_mia'),
          session = (await tester.runAsync(
            () => completionSession(transport),
          ))!;
      addTearDown(session.dispose);
      await pumpWorkflowRoute(
        tester,
        ClinicalFormScreen(
          session: session,
          resource: ClinicalFormResource.appointment,
        ),
      );
      await revealForm(
        tester,
        find.byKey(const Key('appointment-select-services')),
      );
      await tester.tap(find.byKey(const Key('appointment-select-services')));
      await tester.pumpAndSettle();
      await revealForm(tester, find.text('Sesión 2'));
      await tester.tap(find.text('Sesión 2'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Listo'));
      await tester.pumpAndSettle();
      await revealForm(tester, find.byKey(const Key('native-form-submit')));
      await tester.tap(find.byKey(const Key('native-form-submit')));
      await tester.pumpAndSettle();
      final post = transport.requests.singleWhere(
        (r) => r.method == 'POST' && r.uri.path.endsWith('/agenda/'),
      );
      final fields = (jsonDecode(post.body!) as Map)['fields'] as Map;
      expect(fields['appointment_details'], [
        {
          'tipo': 'camara',
          'clave': 'camara-2',
          'sesion': 2,
          'hora': '09:00',
          'periodo': 'AM',
        },
      ]);
      expect(fields.containsKey('detalles_agenda'), false);
      expect(fields.containsKey('enviar_confirmacion_whatsapp'), false);
      expect(tester.takeException(), isNull);
    },
  );
  testWidgets(
    'inline patient returns to untouched appointment draft without parent POST',
    (tester) async {
      await documentSize(tester, width: 390);
      final transport = AppointmentCompletionTransport('hospital_mia'),
          session = (await tester.runAsync(
            () => completionSession(transport),
          ))!;
      addTearDown(session.dispose);
      await pumpWorkflowRoute(
        tester,
        ClinicalFormScreen(
          session: session,
          resource: ClinicalFormResource.appointment,
        ),
      );
      await revealForm(
        tester,
        find.byKey(const Key('appointment-quick-patient')),
      );
      await tester.tap(find.byKey(const Key('appointment-quick-patient')));
      await tester.pumpAndSettle();
      await revealForm(
        tester,
        find.byKey(const ValueKey('native-field-nombre')),
      );
      await tester.enterText(
        find.byKey(const ValueKey('native-field-nombre')),
        'Paciente nuevo sintético',
      );
      await revealForm(
        tester,
        find.byKey(const Key('native-form-submit')).last,
      );
      await tester.tap(find.byKey(const Key('native-form-submit')).last);
      await tester.pumpAndSettle();
      expect(transport.formLoads, 2);
      expect(find.text('Paciente nuevo sintético'), findsOneWidget);
      await revealForm(
        tester,
        find.byKey(const ValueKey('native-field-observacion')),
      );
      expect(find.text('Nota de la cita preservada'), findsOneWidget);
      expect(
        transport.requests.where(
          (r) => r.method == 'POST' && r.uri.path.endsWith('/agenda/'),
        ),
        isEmpty,
      );
      expect(tester.takeException(), isNull);
    },
  );
  test(
    'unknown auxiliary cannot reissue another payload or renew intent',
    () async {
      final transport = AppointmentCompletionTransport('hospital_mia')
            ..unknown = true,
          session = await completionSession(transport);
      addTearDown(session.dispose);
      final state = ClinicalFormController(
        session,
        ClinicalFormResource.appointmentAuxiliary,
        appointmentAuxiliaryScope: const ClinicalAppointmentAuxiliaryScope(
          kind: 'patient',
          sourceCompanySlug: 'hospital_mia',
        ),
      );
      addTearDown(state.dispose);
      await state.load();
      state.change('nombre', 'Paciente nuevo sintético');
      await state.submit();
      expect(state.ambiguous, true);
      await state.submit();
      await state.load();
      expect(
        transport.requests
            .where(
              (r) => r.method == 'POST' && r.uri.path.contains('/auxiliaries/'),
            )
            .length,
        1,
      );
      expect(
        session.saveWarning?.resource,
        ClinicalFormResource.appointmentAuxiliary,
      );
    },
  );
  for (final finalize in [false, true]) {
    testWidgets(
      'first linked ${finalize ? 'finalize fallback' : 'incomplete draft'} uses original server validation',
      (tester) async {
        await documentSize(tester, width: 390);
        final transport = AppointmentCompletionTransport('hospital_mia')
              ..requireClinical = true,
            session = (await tester.runAsync(
              () => completionSession(transport),
            ))!;
        addTearDown(session.dispose);
        await pumpWorkflowRoute(
          tester,
          ClinicalFormScreen(
            session: session,
            resource: ClinicalFormResource.linkedControlCreate,
            id: '11',
            linkedCreateScope: const ClinicalLinkedControlCreateScope(
              patientId: '5',
              kind: 'camara_hiperbarica',
              appointmentId: '11',
              sourceCompanySlug: 'hospital_mia',
            ),
          ),
        );
        final button = find.byKey(
          Key(finalize ? 'linked-create-finalize' : 'native-form-submit'),
        );
        await revealForm(tester, button);
        await tester.tap(button);
        await tester.pumpAndSettle();
        if (finalize) {
          expect(
            transport.requests.where(
              (r) => r.method == 'POST' && r.uri.path.contains('/controls/'),
            ),
            isEmpty,
          );
          await tester.tap(find.text('Confirmar finalizar'));
          await tester.pumpAndSettle();
        }
        expect(
          find.text('Borrador guardado; la sesión no se finalizó.'),
          findsOneWidget,
        );
        expect(find.byKey(const Key('linked-create-finalize')), findsNothing);
        final posted = transport.requests
            .where(
              (r) => r.method == 'POST' && r.uri.path.contains('/controls/'),
            )
            .toList();
        expect(posted.length, 1);
        expect(
          (jsonDecode(posted.single.body!) as Map)['fields']['accion'],
          finalize ? 'finalizar' : 'borrador',
        );
        expect(tester.takeException(), isNull);
      },
    );
  }
  testWidgets(
    'first linked finalize422 retains text and does not claim a committed draft',
    (tester) async {
      await documentSize(tester, width: 390);
      final transport = AppointmentCompletionTransport('hospital_mia')
            ..validation = true,
          session = (await tester.runAsync(
            () => completionSession(transport),
          ))!;
      addTearDown(session.dispose);
      await pumpWorkflowRoute(
        tester,
        ClinicalFormScreen(
          session: session,
          resource: ClinicalFormResource.linkedControlCreate,
          id: '11',
          linkedCreateScope: const ClinicalLinkedControlCreateScope(
            patientId: '5',
            kind: 'camara_hiperbarica',
            appointmentId: '11',
            sourceCompanySlug: 'hospital_mia',
          ),
        ),
      );
      await revealForm(tester, find.byKey(const Key('linked-create-finalize')));
      await tester.tap(find.byKey(const Key('linked-create-finalize')));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Confirmar finalizar'));
      await tester.pumpAndSettle();
      expect(
        find.text('Borrador guardado; la sesión no se finalizó.'),
        findsNothing,
      );
      expect(find.text('Observación del control'), findsOneWidget);
      expect(
        transport.requests
            .where(
              (r) => r.method == 'POST' && r.uri.path.contains('/controls/'),
            )
            .length,
        1,
      );
      expect(tester.takeException(), isNull);
    },
  );
  testWidgets(
    'committed first draft correction uses existing linked editor without second create',
    (tester) async {
      await documentSize(tester, width: 390);
      final transport = AppointmentCompletionTransport('hospital_mia'),
          session = (await tester.runAsync(
            () => completionSession(transport),
          ))!;
      addTearDown(session.dispose);
      await pumpWorkflowRoute(
        tester,
        ClinicalFormScreen(
          session: session,
          resource: ClinicalFormResource.linkedControlCreate,
          id: '11',
          linkedCreateScope: const ClinicalLinkedControlCreateScope(
            patientId: '5',
            kind: 'camara_hiperbarica',
            appointmentId: '11',
            sourceCompanySlug: 'hospital_mia',
          ),
        ),
      );
      await revealForm(tester, find.byKey(const Key('native-form-submit')));
      await tester.tap(find.byKey(const Key('native-form-submit')));
      await tester.pumpAndSettle();
      await revealForm(
        tester,
        find.byKey(const Key('native-linked-draft-correct')),
      );
      await tester.tap(find.byKey(const Key('native-linked-draft-correct')));
      await tester.pumpAndSettle();
      expect(
        transport.requests
            .where(
              (r) =>
                  r.method == 'GET' &&
                  r.uri.path.endsWith('/sessions/77/linked/form/'),
            )
            .length,
        1,
      );
      expect(
        transport.requests
            .where(
              (r) =>
                  r.method == 'GET' &&
                  r.uri.path.endsWith(
                    '/agenda/11/controls/camara_hiperbarica/form/',
                  ),
            )
            .length,
        1,
      );
      expect(
        transport.requests
            .where(
              (r) => r.method == 'POST' && r.uri.path.contains('/controls/'),
            )
            .length,
        1,
      );
      expect(tester.takeException(), isNull);
    },
  );
  for (final resource in [
    ClinicalFormResource.appointmentAuxiliary,
    ClinicalFormResource.linkedControlCreate,
  ]) {
    test(
      'source revocation quarantines pending new resource $resource immediately',
      () async {
        final transport = AppointmentCompletionTransport('medical_spa'),
            session = await completionSession(transport);
        addTearDown(session.dispose);
        final create = resource == ClinicalFormResource.linkedControlCreate,
            state = ClinicalFormController(
              session,
              resource,
              id: create ? '11' : null,
              linkedCreateScope: create
                  ? const ClinicalLinkedControlCreateScope(
                      patientId: '5',
                      kind: 'camara_hiperbarica',
                      appointmentId: '11',
                      sourceCompanySlug: 'hospital_mia',
                    )
                  : null,
              appointmentAuxiliaryScope: create
                  ? null
                  : const ClinicalAppointmentAuxiliaryScope(
                      kind: 'patient',
                      sourceCompanySlug: 'hospital_mia',
                    ),
            );
        addTearDown(state.dispose);
        await state.load();
        if (!create) state.change('nombre', 'Paciente ficticio');
        final response = Completer<ClinicalResponse>();
        transport.stalledPost = response.future;
        final saving = state.submit();
        await Future<void>.delayed(Duration.zero);
        session.invalidateSource(
          const ClinicalFailure('source_access_denied', status: 403),
        );
        expect(session.ready, true);
        expect(state.values, isEmpty);
        expect(state.definition, isNull);
        expect(session.saveWarning?.sourceScoped, true);
        expect(session.saveWarning?.resource, resource);
        response.complete(
          base.jsonResponse(
            transport.envelope(
              create
                  ? {
                      'id': 77,
                      'saved': true,
                      'outcome': 'draft',
                      'finalized': false,
                      'linked_control': existingDescriptor(),
                    }
                  : {
                      'id': 12,
                      'saved': true,
                      'selected': {'id': 12, 'label': 'Paciente ficticio'},
                    },
            ),
          ),
        );
        await saving;
        expect(state.savedId, isNull);
        expect(session.saveWarning?.resource, resource);
      },
    );
  }
}
