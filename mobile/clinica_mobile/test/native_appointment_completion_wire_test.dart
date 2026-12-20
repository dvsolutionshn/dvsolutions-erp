// Actual Django-policy envelopes from fabricated records, inert grants only.
import 'dart:convert';
import 'dart:io';

import 'package:clinica_mobile/src/clinical_api.dart';
import 'package:clinica_mobile/src/clinical_form_models.dart';
import 'package:clinica_mobile/src/clinical_form_state.dart';
import 'package:flutter_test/flutter_test.dart';

import 'native_api_client_test.dart' as base;
import 'native_invoices_contract_test.dart' as invoices;

Map<String, dynamic> readCompletionWire(String name) => jsonDecode(
  utf8.decode(
    gzip.decode(
      base64Decode(
        File('test/fixtures/backend_synthetic_${name}_contract.json.gz.b64')
            .readAsStringSync()
            .trim(),
      ),
    ),
  ),
) as Map<String, dynamic>;

class AppointmentCompletionWireTransport extends invoices.InvoiceTransport {
  AppointmentCompletionWireTransport(
    super.company,
    this.vector, {
    this.linked = false,
    this.short = 'camera',
    this.readonly = false,
    this.finalized = false,
  });
  final Map<String, dynamic> vector;
  final bool linked, readonly, finalized;
  final String short;
  Map<String, dynamic> get control => vector[short] as Map<String, dynamic>;
  @override
  Future<ClinicalResponse> send(ClinicalRequest request) async {
    final path = request.uri.path;
    if (path.contains('/auth/')) return super.send(request);
    requests.add(request);
    if (path.endsWith('/bootstrap/')) {
      return base.jsonResponse(
        vector[readonly ? 'readonly_bootstrap' : 'bootstrap'],
      );
    }
    if (linked) {
      if (RegExp(r'/agenda/controls/[^/]+/$').hasMatch(path)) {
        return base.jsonResponse(
          control[readonly ? 'readonly_listing' : 'listing'],
        );
      }
      if (RegExp(r'/agenda/[0-9]+/$').hasMatch(path)) {
        return base.jsonResponse(control['appointment_before']);
      }
      if (path.endsWith('/linked/form/')) {
        return base.jsonResponse(control['correction_form']);
      }
      if (path.endsWith('/linked/') && request.method == 'POST') {
        return base.jsonResponse(control['finalized']);
      }
      if (path.endsWith('/form/')) {
        return base.jsonResponse(
          control[finalized ? 'direct_finalized_form' : 'create_form'],
        );
      }
      if (request.method == 'POST') {
        return base.jsonResponse(
          control[finalized ? 'direct_finalized_result' : 'created'],
        );
      }
      return base.jsonResponse(
        control[readonly
            ? 'readonly_detail'
            : finalized
            ? 'direct_finalized_detail'
            : 'detail_locked'],
      );
    }
    if (path.endsWith('/agenda/form/')) {
      return base.jsonResponse(vector['form']);
    }
    if (path.endsWith('/agenda/form/options/')) {
      return base.jsonResponse(vector['treatment_options']);
    }
    if (path.endsWith('/agenda/progress/')) {
      return base.jsonResponse(vector['progress']);
    }
    if (path.contains('/auxiliaries/')) {
      final kind = path.contains('/patient/') ? 'patient' : 'treatment';
      return base.jsonResponse(
        vector['${kind}_${request.method == 'POST' ? 'result' : 'form'}'],
      );
    }
    if (request.method == 'POST' && path.endsWith('/agenda/')) {
      return base.jsonResponse(vector['appointment_result']);
    }
    if (RegExp(r'/agenda/[0-9]+/$').hasMatch(path)) {
      return base.jsonResponse(vector['detail']);
    }
    throw StateError('Unexpected actual appointment wire route $path');
  }
}

ClinicalLinkedControlCreateScope scopeFromCreate(Map<String, dynamic> form) {
  final scope = form['data']['scope'] as Map;
  return ClinicalLinkedControlCreateScope(
    patientId: '${scope['patient_id']}',
    kind: scope['kind'],
    appointmentId: '${scope['appointment_id']}',
    sourceCompanySlug: scope['source_company_slug'],
  );
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  final appointments = readCompletionWire('appointment_completion'),
      linked = readCompletionWire('linked_create');
  for (final company in appointments.keys) {
    final vector = appointments[company] as Map<String, dynamic>;
    test('actual original appointment and inline patient $company', () async {
      final transport = AppointmentCompletionWireTransport(company, vector),
          session = await invoices.invoiceSession(transport);
      addTearDown(session.dispose);
      session.selectedDate = DateTime(2030, 1, 4);
      final form = await session.api.formDefinition(
        ClinicalFormResource.appointment,
        date: '2030-01-04',
      );
      expect(form.appointment!.detailsEnabled, company == 'hospital_mia');
      expect(form.appointment!.canCreatePatient, true);
      final rawScope = vector['patient_form']['data']['scope'],
          scope = ClinicalAppointmentAuxiliaryScope(
            kind: 'patient',
            appointmentId: rawScope['appointment_id'] == null
                ? null
                : '${rawScope['appointment_id']}',
            sourceCompanySlug: rawScope['source_company_slug'],
          );
      final child = await session.api.formDefinition(
        ClinicalFormResource.appointmentAuxiliary,
        id: scope.appointmentId,
        appointmentAuxiliaryScope: scope,
      );
      final patient = await session.api.saveFormResult(
        child,
        Map<String, Object?>.from(vector['patient_request'] as Map),
      );
      expect(patient.selected!.id, '${vector['patient_result']['data']['id']}');
      final saved = await session.api.saveFormResult(
        form,
        Map<String, Object?>.from(vector['appointment_request'] as Map),
      );
      expect(saved.id, '${vector['appointment_result']['data']['id']}');
      final detail = await session.api.appointmentDetail(saved.id);
      expect(detail.id, saved.id);
      expect(session.selectedCompany, company);
    });
    if (company == 'hospital_mia') {
      test(
        'actual server progress and treatment catalogue metadata $company',
        () async {
          final transport = AppointmentCompletionWireTransport(company, vector),
              session = await invoices.invoiceSession(transport);
          addTearDown(session.dispose);
          final progress = await session.api.appointmentProgress(
            '${vector['progress']['data']['patient_id']}',
          );
          expect(progress.choices, isNotEmpty);
          final options = await session.api.appointmentTreatmentChoices('');
          expect(options.items, isNotEmpty);
          expect(options.items.every((v) => v.kind == 'tratamientos'), true);
          final rawScope = vector['treatment_form']['data']['scope'],
              scope = ClinicalAppointmentAuxiliaryScope(
                kind: 'treatment',
                sourceCompanySlug: rawScope['source_company_slug'],
              );
          final form = await session.api.formDefinition(
            ClinicalFormResource.appointmentAuxiliary,
            appointmentAuxiliaryScope: scope,
          );
          final result = await session.api.saveFormResult(form, {
            'nombre': 'Hidrofacial sintético',
          });
          expect(result.selected!.id, result.id);
        },
      );
    }
  }
  for (final company in linked.keys) {
    final vector = linked[company] as Map<String, dynamic>;
    for (final short in ['camera', 'post']) {
      test(
        'actual first control, committed draft correction and protected read $company $short',
        () async {
          final transport = AppointmentCompletionWireTransport(
                company,
                vector,
                linked: true,
                short: short,
              ),
              session = await invoices.invoiceSession(transport),
              raw = vector[short] as Map<String, dynamic>,
              scope = scopeFromCreate(raw['create_form']);
          addTearDown(session.dispose);
          final appointment = await session.api.appointmentDetail(
            scope.appointmentId,
          );
          expect(
            appointment.controlActions.single.scope.appointmentId,
            scope.appointmentId,
          );
          final list = await session.api.appointmentControls(
            scope.kind,
            date: '2030-01-04',
          );
          expect(
            list.items.any((v) => v.appointmentId == scope.appointmentId),
            true,
          );
          final form = await session.api.formDefinition(
            ClinicalFormResource.linkedControlCreate,
            id: scope.appointmentId,
            linkedCreateScope: scope,
          );
          final saved = await session.api.createLinkedControlForm(
            form,
            Map<String, Object?>.from(raw['create_fields'] as Map),
          );
          expect(saved.draftSaved, true);
          expect(saved.linkedControl!.scope.sessionId, saved.id);
          final edit = await session.api.formDefinition(
            ClinicalFormResource.linkedControlSession,
            id: saved.id,
            linkedScope: saved.linkedControl!.scope,
          );
          final finalized = await session.api.saveLinkedControlForm(
            edit,
            Map<String, Object?>.from(raw['correction_fields'] as Map),
          );
          expect(finalized.finalized, true);
          final detail = await session.api.appointmentControlDetail(scope);
          expect(detail.locked, true);
          expect(detail.canCreate, false);
          expect(detail.linkedControl!.canEdit, false);
        },
      );
      test('actual direct first finalized receipt $company $short', () async {
        final raw = vector[short] as Map<String, dynamic>,
            transport = AppointmentCompletionWireTransport(
              company,
              vector,
              linked: true,
              short: short,
              finalized: true,
            ),
            session = await invoices.invoiceSession(transport),
            scope = scopeFromCreate(raw['direct_finalized_form']);
        addTearDown(session.dispose);
        final form = await session.api.formDefinition(
          ClinicalFormResource.linkedControlCreate,
          id: scope.appointmentId,
          linkedCreateScope: scope,
        );
        final result = await session.api.createLinkedControlForm(
          form,
          Map<String, Object?>.from(raw['direct_finalized_fields'] as Map),
        );
        expect(result.finalized, true);
        expect(result.linkedControl!.canEdit, false);
      });
      test(
        'actual readonly source listing without new write permission $company $short',
        () async {
          final raw = vector[short] as Map<String, dynamic>,
              transport = AppointmentCompletionWireTransport(
                company,
                vector,
                linked: true,
                short: short,
                readonly: true,
              ),
              session = await invoices.invoiceSession(transport),
              scope = scopeFromCreate(raw['create_form']);
          addTearDown(session.dispose);
          final list = await session.api.appointmentControls(
            scope.kind,
            date: '2030-01-04',
          );
          expect(
            list.items.any((v) => v.appointmentId == scope.appointmentId),
            true,
          );
          final detail = await session.api.appointmentControlDetail(scope);
          expect(detail.locked, true);
          expect(detail.linkedControl!.canEdit, false);
          final state = ClinicalFormController(
            session,
            ClinicalFormResource.linkedControlCreate,
            id: scope.appointmentId,
            linkedCreateScope: scope,
          );
          addTearDown(state.dispose);
          await state.load();
          expect(state.definition, isNull);
          expect(
            transport.requests.where(
              (r) => r.method == 'POST' && !r.uri.path.contains('/auth/'),
            ),
            isEmpty,
          );
        },
      );
    }
  }
}
