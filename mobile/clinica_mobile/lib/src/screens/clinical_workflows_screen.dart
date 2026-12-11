import 'dart:async';

import 'package:flutter/material.dart';

import '../clinical_api.dart';
import '../clinical_form_models.dart';
import '../clinical_record_state.dart';
import '../clinical_record_models.dart';
import '../clinical_save_warning.dart';
import '../clinical_state.dart';
import '../clinical_workflow_models.dart';
import '../models.dart';
import '../theme.dart';
import '../widgets.dart';
import 'clinical_form_screen.dart';
import 'clinical_record_screen.dart';
import 'patients_screen.dart';

enum ClinicalPatientWorkArea {
  treatments,
  plans,
  therapies,
  registerTherapy,
  camera,
  postSurgical,
}

String _workflowDateLabel(String value) {
  final parsed = DateTime.tryParse(value);
  if (parsed == null) return value;
  final date = clinicShortDate(parsed);
  return value.contains('T')
      ? '$date · ${clinicTime(parsed, wallClock: true)}'
      : date;
}

ClinicalReadSection _workflowDisplaySection(ClinicalReadSection section) =>
    ClinicalReadSection(section.title, [
      for (final field in section.fields)
        ClinicalReadValue(
          field.label,
          const {
                'Inicio',
                'Finalización estimada',
                'Registrado',
              }.contains(field.label)
              ? _workflowDateLabel(field.value)
              : field.value,
        ),
    ]);

Future<String?> chooseClinicalWorkflowPatient(
  BuildContext context, {
  required ClinicalSessionController session,
  required ClinicalPatientWorkArea area,
}) => showModalBottomSheet<String>(
  context: context,
  isScrollControlled: true,
  useSafeArea: true,
  builder: (context) => _WorkflowPatientPicker(session: session, area: area),
);

class _WorkflowPatientPicker extends StatefulWidget {
  const _WorkflowPatientPicker({required this.session, required this.area});
  final ClinicalSessionController session;
  final ClinicalPatientWorkArea area;
  @override
  State<_WorkflowPatientPicker> createState() => _WorkflowPatientPickerState();
}

class _WorkflowPatientPickerState extends State<_WorkflowPatientPicker> {
  late final ClinicalReadController<PatientSummary> _patients;
  late final int _scope;
  @override
  void initState() {
    super.initState();
    _scope = widget.session.generation;
    _patients = ClinicalReadController(
      widget.session,
      (q, d, p, page) => widget.session.api.patients(query: q, page: page),
    );
    _patients.refresh();
  }

  @override
  void dispose() {
    _patients.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => AnimatedBuilder(
    animation: _patients,
    builder: (context, _) {
      if (!widget.session.ready || widget.session.generation != _scope) {
        return const SizedBox.shrink();
      }
      return PatientsScreen(
        snapshot: ClinicSnapshot(
          company: widget.session.bootstrap!.company,
          date: widget.session.selectedDate,
          isPreview: false,
          patients: _patients.data?.items ?? const [],
        ),
        onBack: () => Navigator.pop(context),
        onSearch: _patients.search,
        canChoosePatient: (patient) => switch (widget.area) {
          ClinicalPatientWorkArea.treatments => patient.canViewTreatments,
          ClinicalPatientWorkArea.plans => patient.canViewPlans,
          ClinicalPatientWorkArea.therapies ||
          ClinicalPatientWorkArea.registerTherapy => patient.canViewRecord,
          ClinicalPatientWorkArea.camera ||
          ClinicalPatientWorkArea.postSurgical => patient.canViewControls,
        },
        onChoosePatient: (patient) => Navigator.pop(context, patient.id),
        readStatus: ClinicReadStatus(
          loading: _patients.loading,
          error: _patients.failure?.message,
          page: _patients.data?.page,
          total: _patients.data?.total,
          onRetry: _patients.refresh,
          onPrevious: (_patients.data?.page ?? 1) > 1
              ? _patients.previousPage
              : null,
          onNext: _patients.data?.nextPage != null ? _patients.nextPage : null,
        ),
      );
    },
  );
}

Future<void> showClinicalTreatments(
  BuildContext context, {
  required ClinicalSessionController session,
  String? patientId,
  bool plans = false,
}) => showModalBottomSheet<void>(
  context: context,
  isScrollControlled: true,
  useSafeArea: true,
  builder: (context) => ClinicalTreatmentsScreen(
    session: session,
    patientId: patientId,
    plans: plans,
  ),
);

class ClinicalTreatmentsScreen extends StatefulWidget {
  const ClinicalTreatmentsScreen({
    super.key,
    required this.session,
    this.patientId,
    this.plans = false,
  });
  final ClinicalSessionController session;
  final String? patientId;
  final bool plans;
  @override
  State<ClinicalTreatmentsScreen> createState() => _ClinicalTreatmentsState();
}

class _ClinicalTreatmentsState extends State<ClinicalTreatmentsScreen> {
  late final ClinicalScopedRead<ClinicalWorkflowPage> _read;
  final _query = TextEditingController();
  Timer? _debounce;
  int _page = 1;
  String _stateFilter = '';
  bool _creating = false;
  String get _title => widget.plans ? 'Planes por paciente' : 'Tratamientos';
  bool get _canRead =>
      widget.session.bootstrap?.capabilities.allows(
        widget.plans ? 'plans_read' : 'treatments_read',
      ) ==
      true;
  bool get _canCreate =>
      widget.session.bootstrap?.capabilities.allows(
        widget.plans ? 'plan_create' : 'treatment_create',
      ) ==
      true;
  @override
  void initState() {
    super.initState();
    _read = ClinicalScopedRead(
      widget.session,
      () => widget.plans
          ? widget.session.api.plans(widget.patientId!, page: _page)
          : widget.session.api.treatments(
              patientId: widget.patientId,
              query: _query.text,
              state: _stateFilter,
              page: _page,
            ),
    );
    widget.session.addListener(_privacy);
    if (_canRead) unawaited(_read.load());
  }

  void _privacy() {
    if (!_read.current) {
      _debounce?.cancel();
      _query.clear();
    }
  }

  @override
  void dispose() {
    widget.session.removeListener(_privacy);
    _debounce?.cancel();
    _query.clear();
    _query.dispose();
    _read.dispose();
    super.dispose();
  }

  Future<void> _create() async {
    if (_creating || !_read.current || !_canCreate) return;
    final resource = widget.plans
        ? ClinicalFormResource.plan
        : ClinicalFormResource.treatment;
    if (widget.session.saveWarning?.resource == resource) {
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(
          content: Text('Revisá el guardado anterior antes de registrar otro.'),
        ),
      );
      return;
    }
    setState(() => _creating = true);
    try {
      var patientId = widget.patientId;
      if (patientId == null) {
        final patient = await showModalBottomSheet<ClinicalRelationOption>(
          context: context,
          isScrollControlled: true,
          useSafeArea: true,
          builder: (context) => ClinicalRelationPicker(
            session: widget.session,
            resource: ClinicalFormResource.treatment,
            resourceId: null,
            label: 'Paciente',
            lookupField: 'paciente',
          ),
        );
        if (!mounted || !_read.current || patient == null) return;
        patientId = patient.id;
      }
      final saved = await showClinicalForm(
        context,
        session: widget.session,
        resource: resource,
        patientId: patientId,
      );
      if (mounted && _read.current && saved != null && _canRead) {
        _page = 1;
        await _read.load();
      }
    } finally {
      if (mounted) setState(() => _creating = false);
    }
  }

  Future<void> _detail(ClinicalWorkflowItem item) => showModalBottomSheet<void>(
    context: context,
    isScrollControlled: true,
    useSafeArea: true,
    showDragHandle: true,
    builder: (context) => _WorkflowDetailSheet(
      session: widget.session,
      id: item.id,
      patientId: item.patientId,
      namespace: item.namespace,
    ),
  );
  @override
  Widget build(BuildContext context) => AnimatedBuilder(
    animation: _read,
    builder: (context, _) {
      if (!_read.current) return const SizedBox.shrink();
      final value = _read.data;
      return ListView(
        padding: const EdgeInsets.all(16),
        children: [
          Row(
            children: [
              Expanded(
                child: Text(
                  _title,
                  style: const TextStyle(
                    fontSize: 25,
                    fontWeight: FontWeight.w800,
                  ),
                ),
              ),
              IconButton(
                tooltip: 'Cerrar',
                onPressed: () => Navigator.pop(context),
                icon: const Icon(Icons.close),
              ),
            ],
          ),
          const SizedBox(height: 14),
          ClinicCard(
            gradient: const LinearGradient(
              colors: [ClinicColors.navy, ClinicColors.navy2],
            ),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  widget.session.bootstrap!.company.name,
                  style: const TextStyle(color: Colors.white70),
                ),
                const SizedBox(height: 8),
                Text(
                  value?.patientName ?? _title,
                  style: const TextStyle(
                    color: Colors.white,
                    fontSize: 23,
                    fontWeight: FontWeight.w800,
                  ),
                ),
                const SizedBox(height: 8),
                Text(
                  widget.plans
                      ? 'Historial de planes clínicos. Los registros anteriores se conservan.'
                      : 'Tratamientos de la empresa activa, con los permisos del sistema.',
                  style: const TextStyle(color: Colors.white70, height: 1.5),
                ),
              ],
            ),
          ),
          if (widget.session.saveWarning != null)
            ClinicalSaveWarningBanner(session: widget.session),
          if (_canCreate)
            Padding(
              padding: const EdgeInsets.symmetric(vertical: 14),
              child: FilledButton.icon(
                key: const Key('create-native-workflow'),
                onPressed: _creating ? null : _create,
                icon: const Icon(Icons.add),
                label: Text(
                  widget.plans ? 'Agregar al historial' : 'Crear tratamiento',
                ),
              ),
            ),
          if (!widget.plans && _canRead)
            Padding(
              padding: const EdgeInsets.only(top: 12),
              child: TextField(
                key: const Key('native-treatment-search'),
                controller: _query,
                enableIMEPersonalizedLearning: false,
                maxLength: 100,
                decoration: const InputDecoration(
                  labelText: 'Buscar tratamientos',
                  prefixIcon: Icon(Icons.search),
                ),
                onChanged: (value) {
                  _debounce?.cancel();
                  _debounce = Timer(const Duration(milliseconds: 300), () {
                    if (_read.current) {
                      _page = 1;
                      unawaited(_read.load());
                    }
                  });
                },
              ),
            ),
          if (!widget.plans && _canRead && value?.states.isNotEmpty == true)
            Padding(
              padding: const EdgeInsets.only(top: 12),
              child: DropdownButtonFormField<String>(
                key: ValueKey('native-treatment-state-$_stateFilter'),
                initialValue: _stateFilter,
                isExpanded: true,
                decoration: const InputDecoration(
                  labelText: 'Estado del tratamiento',
                ),
                items: [
                  const DropdownMenuItem(value: '', child: Text('Todos')),
                  for (final option in value!.states)
                    DropdownMenuItem(
                      value: option.value,
                      child: Text(option.label),
                    ),
                ],
                onChanged: (selected) {
                  if (selected != null) {
                    _debounce?.cancel();
                    setState(() {
                      _stateFilter = selected;
                      _page = 1;
                    });
                    unawaited(_read.load());
                  }
                },
              ),
            ),
          const SizedBox(height: 14),
          if (_canRead)
            ClinicReadFeedback(
              status: ClinicReadStatus(
                loading: _read.loading,
                error: _read.failure?.message,
                onRetry: _read.load,
              ),
            ),
          if (!_canRead)
            const ClinicCard(
              child: Text(
                'La consulta de registros anteriores no está autorizada. Podés usar las acciones de registro disponibles.',
              ),
            ),
          if (value != null) ...[
            if (value.items.isEmpty)
              const ClinicCard(
                child: Text('No hay registros en esta selección.'),
              ),
            for (final item in value.items)
              Padding(
                padding: const EdgeInsets.only(bottom: 12),
                child: ClinicCard(
                  key: ValueKey('workflow-${item.namespace}-${item.id}'),
                  onTap: () => _detail(item),
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Text(
                        item.title,
                        style: const TextStyle(
                          fontWeight: FontWeight.w800,
                          fontSize: 18,
                        ),
                      ),
                      if (item.patientName != null) Text(item.patientName!),
                      if (item.date != null)
                        Text(
                          _workflowDateLabel(item.date!),
                          style: const TextStyle(color: ClinicColors.muted),
                        ),
                      if (item.status?.isNotEmpty == true)
                        ClinicStatusChip(label: item.status!),
                      if (item.subtitle?.isNotEmpty == true)
                        Text(
                          item.subtitle!,
                          style: const TextStyle(height: 1.5),
                        ),
                    ],
                  ),
                ),
              ),
            ClinicReadPager(
              status: ClinicReadStatus(
                page: value.page,
                total: value.total,
                onPrevious: value.page > 1
                    ? () {
                        _page--;
                        unawaited(_read.load());
                      }
                    : null,
                onNext: value.nextPage == null
                    ? null
                    : () {
                        _page = value.nextPage!;
                        unawaited(_read.load());
                      },
              ),
            ),
          ],
        ],
      );
    },
  );
}

class _WorkflowDetailSheet extends StatefulWidget {
  const _WorkflowDetailSheet({
    required this.session,
    required this.id,
    required this.patientId,
    required this.namespace,
  });
  final ClinicalSessionController session;
  final String id, patientId, namespace;
  @override
  State<_WorkflowDetailSheet> createState() => _WorkflowDetailState();
}

class _WorkflowDetailState extends State<_WorkflowDetailSheet> {
  late final ClinicalScopedRead<ClinicalWorkflowDetail> _read;
  @override
  void initState() {
    super.initState();
    _read = ClinicalScopedRead(
      widget.session,
      () => widget.namespace == 'treatment'
          ? widget.session.api.treatment(widget.id, patientId: widget.patientId)
          : widget.session.api.plan(
              widget.patientId,
              widget.namespace,
              widget.id,
            ),
    );
    unawaited(_read.load());
  }

  @override
  void dispose() {
    _read.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => AnimatedBuilder(
    animation: _read,
    builder: (context, _) {
      if (!_read.current) return const SizedBox.shrink();
      return FractionallySizedBox(
        heightFactor: .94,
        child: ListView(
          padding: const EdgeInsets.all(18),
          children: [
            Row(
              children: [
                Expanded(
                  child: Text(
                    _read.data?.item.title ?? 'Detalle clínico',
                    style: const TextStyle(
                      fontSize: 24,
                      fontWeight: FontWeight.w800,
                    ),
                  ),
                ),
                IconButton(
                  tooltip: 'Cerrar detalle clínico',
                  onPressed: () => Navigator.pop(context),
                  icon: const Icon(Icons.close),
                ),
              ],
            ),
            ClinicReadFeedback(
              status: ClinicReadStatus(
                loading: _read.loading,
                error: _read.failure?.message,
                onRetry: _read.load,
              ),
            ),
            for (final section
                in _read.data?.sections ?? const <ClinicalReadSection>[])
              Padding(
                padding: const EdgeInsets.only(bottom: 14),
                child: ClinicalReadSectionCard(
                  section: _workflowDisplaySection(section),
                ),
              ),
          ],
        ),
      );
    },
  );
}
