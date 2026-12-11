import 'dart:async';

import 'package:flutter/material.dart';

import '../clinical_api.dart';
import '../clinical_form_models.dart';
import '../clinical_record_state.dart';
import '../clinical_save_warning.dart';
import '../clinical_state.dart';
import '../clinical_workflow_models.dart';
import '../theme.dart';
import '../widgets.dart';
import 'clinical_form_screen.dart';
import 'clinical_record_screen.dart';

bool canEditClinicalLinkedControl(
  ClinicalSessionController session,
  ClinicalLinkedControlDescriptor descriptor,
) =>
    session.ready &&
    descriptor.canEdit &&
    session.bootstrap!.capabilities.allows(
      'linked_control_write_${descriptor.scope.kind}',
    );

Future<String?> showClinicalLinkedControlForm(
  BuildContext context, {
  required ClinicalSessionController session,
  required ClinicalLinkedControlDescriptor descriptor,
}) async {
  if (!canEditClinicalLinkedControl(session, descriptor)) return null;
  if (session.saveWarning?.resource ==
      ClinicalFormResource.linkedControlSession) {
    ScaffoldMessenger.of(context).showSnackBar(
      const SnackBar(content: Text('Primero revisá el guardado anterior.')),
    );
    return null;
  }
  return showClinicalForm(
    context,
    session: session,
    resource: ClinicalFormResource.linkedControlSession,
    id: descriptor.scope.sessionId,
    linkedScope: descriptor.scope,
    sourceCompanyName: descriptor.sourceName,
  );
}

Future<void> showClinicalControls(
  BuildContext context, {
  required ClinicalSessionController session,
  required String patientId,
  required String kind,
}) => showModalBottomSheet<void>(
  context: context,
  isScrollControlled: true,
  useSafeArea: true,
  builder: (context) => ClinicalControlsScreen(
    session: session,
    patientId: patientId,
    kind: kind,
  ),
);

class ClinicalControlsScreen extends StatefulWidget {
  const ClinicalControlsScreen({
    super.key,
    required this.session,
    required this.patientId,
    required this.kind,
  });
  final ClinicalSessionController session;
  final String patientId, kind;
  @override
  State<ClinicalControlsScreen> createState() => _ClinicalControlsState();
}

class _ClinicalControlsState extends State<ClinicalControlsScreen> {
  late final ClinicalScopedRead<ClinicalControlPage> _read;
  int _page = 1;
  bool _editing = false;
  String get _title => widget.kind == 'camara_hiperbarica'
      ? 'Cámara hiperbárica'
      : 'Seguimiento postquirúrgico';
  bool get _canRead =>
      widget.session.bootstrap?.capabilities.allows(
        'controls_read_${widget.kind}',
      ) ==
      true;
  bool get _canWrite =>
      widget.session.bootstrap?.capabilities.allows(
        'control_write_${widget.kind}',
      ) ==
      true;
  @override
  void initState() {
    super.initState();
    _read = ClinicalScopedRead(
      widget.session,
      () => widget.session.api.controlPrograms(
        widget.patientId,
        widget.kind,
        page: _page,
      ),
    );
    if (_canRead) unawaited(_read.load());
  }

  @override
  void dispose() {
    _read.dispose();
    super.dispose();
  }

  Future<void> _register() async {
    if (_editing || !_read.current || !_canWrite) return;
    if (widget.session.saveWarning?.resource ==
        ClinicalFormResource.controlSession) {
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(
          content: Text(
            'Revisá el guardado anterior antes de registrar otra sesión.',
          ),
        ),
      );
      return;
    }
    setState(() => _editing = true);
    try {
      final saved = await showClinicalForm(
        context,
        session: widget.session,
        resource: ClinicalFormResource.controlSession,
        controlScope: ClinicalControlScope(
          patientId: widget.patientId,
          kind: widget.kind,
        ),
      );
      if (mounted && _read.current && saved != null && _canRead) {
        await _read.load();
      }
    } finally {
      if (mounted) setState(() => _editing = false);
    }
  }

  Future<void> _board(ClinicalControlProgram program) async {
    await showModalBottomSheet<void>(
      context: context,
      isScrollControlled: true,
      useSafeArea: true,
      builder: (context) => _ControlBoardScreen(
        session: widget.session,
        patientId: widget.patientId,
        kind: widget.kind,
        programId: program.id,
      ),
    );
    if (mounted && _read.current && _canRead) await _read.load();
  }

  @override
  Widget build(BuildContext context) => AnimatedBuilder(
    animation: _read,
    builder: (context, _) {
      if (!_read.current) return const SizedBox.shrink();
      final data = _read.data;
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
                tooltip: 'Cerrar controles',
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
                  data?.patientName ?? _title,
                  style: const TextStyle(
                    color: Colors.white,
                    fontSize: 23,
                    fontWeight: FontWeight.w800,
                  ),
                ),
                const SizedBox(height: 8),
                const Text(
                  'Programas y sesiones del paciente. Se conservan los controles y bloqueos originales.',
                  style: TextStyle(color: Colors.white70, height: 1.5),
                ),
              ],
            ),
          ),
          if (widget.session.saveWarning != null)
            ClinicalSaveWarningBanner(session: widget.session),
          if (_canWrite && (data?.canRegister ?? true))
            Padding(
              padding: const EdgeInsets.symmetric(vertical: 14),
              child: FilledButton.icon(
                key: const Key('register-native-control'),
                onPressed: _editing ? null : _register,
                icon: const Icon(Icons.add),
                label: const Text('Registrar sesión'),
              ),
            ),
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
                'La consulta de programas anteriores no está autorizada. El registro disponible respeta tus permisos.',
              ),
            ),
          if (data != null) ...[
            if (data.programs.isEmpty)
              const ClinicCard(
                child: Text(
                  'No hay programas registrados. El programa y su primera sesión se guardan juntos desde Registrar sesión.',
                ),
              ),
            for (final program in data.programs)
              Padding(
                padding: const EdgeInsets.only(top: 12),
                child: ClinicCard(
                  key: ValueKey('native-control-program-${program.id}'),
                  onTap: () => _board(program),
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Text(
                        program.label,
                        style: const TextStyle(
                          fontSize: 19,
                          fontWeight: FontWeight.w800,
                        ),
                      ),
                      const SizedBox(height: 8),
                      ClinicStatusChip(
                        label: program.active ? 'Activo' : 'Inactivo',
                      ),
                      Text(
                        '${program.enabledSessions} cupos habilitados',
                        style: const TextStyle(color: ClinicColors.muted),
                      ),
                      const SizedBox(height: 8),
                      const Text('Ver programa y sesiones'),
                    ],
                  ),
                ),
              ),
            ClinicReadPager(
              status: ClinicReadStatus(
                page: data.page,
                total: data.total,
                onPrevious: data.page > 1
                    ? () {
                        _page--;
                        unawaited(_read.load());
                      }
                    : null,
                onNext: data.nextPage == null
                    ? null
                    : () {
                        _page = data.nextPage!;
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

class _ControlBoardScreen extends StatefulWidget {
  const _ControlBoardScreen({
    required this.session,
    required this.patientId,
    required this.kind,
    required this.programId,
  });
  final ClinicalSessionController session;
  final String patientId, kind, programId;
  @override
  State<_ControlBoardScreen> createState() => _ControlBoardState();
}

class _ControlBoardState extends State<_ControlBoardScreen> {
  late final ClinicalScopedRead<ClinicalControlBoard> _read;
  int _page = 1;
  int? _phase;
  bool _editing = false;
  bool get _canWrite =>
      widget.session.bootstrap?.capabilities.allows(
        'control_write_${widget.kind}',
      ) ==
      true;
  ClinicalControlScope get _scope => ClinicalControlScope(
    patientId: widget.patientId,
    kind: widget.kind,
    programId: widget.programId,
    phase: _phase,
  );
  @override
  void initState() {
    super.initState();
    _phase = widget.kind == 'terapias_postquirurgicas' ? 1 : null;
    _read = ClinicalScopedRead(
      widget.session,
      () => widget.session.api.controlBoard(_scope, page: _page),
    );
    unawaited(_read.load());
  }

  @override
  void dispose() {
    _read.dispose();
    super.dispose();
  }

  Future<void> _edit(
    ClinicalControlScope scope, {
    bool capacity = false,
  }) async {
    if (_editing || !_read.current || !_canWrite) return;
    final resource = capacity
        ? ClinicalFormResource.controlCapacity
        : ClinicalFormResource.controlSession;
    if (widget.session.saveWarning?.resource == resource) {
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(content: Text('Primero revisá el guardado anterior.')),
      );
      return;
    }
    setState(() => _editing = true);
    try {
      await showClinicalForm(
        context,
        session: widget.session,
        resource: resource,
        id: capacity ? scope.programId : scope.sessionId,
        controlScope: scope,
      );
      if (mounted && _read.current) await _read.load();
    } finally {
      if (mounted) setState(() => _editing = false);
    }
  }

  Future<void> _slot(ClinicalControlSlot slot) async {
    final scope = ClinicalControlScope(
      patientId: widget.patientId,
      kind: widget.kind,
      programId: widget.programId,
      sessionId: slot.sessionId,
      phase: _phase,
      number: slot.sessionId == null ? slot.number : null,
    );
    if (slot.sessionId == null) {
      if (slot.canEdit && _canWrite) await _edit(scope);
      return;
    }
    final edit = await showModalBottomSheet<bool>(
      context: context,
      isScrollControlled: true,
      useSafeArea: true,
      showDragHandle: true,
      builder: (context) =>
          _ControlSessionDetail(session: widget.session, scope: scope),
    );
    if (mounted && _read.current) {
      if (edit == true) {
        await _edit(scope);
      } else {
        await _read.load();
      }
    }
  }

  @override
  Widget build(BuildContext context) => AnimatedBuilder(
    animation: _read,
    builder: (context, _) {
      if (!_read.current) return const SizedBox.shrink();
      final data = _read.data;
      return ListView(
        padding: const EdgeInsets.all(16),
        children: [
          Row(
            children: [
              Expanded(
                child: Text(
                  data?.program.label ?? 'Programa clínico',
                  style: const TextStyle(
                    fontSize: 24,
                    fontWeight: FontWeight.w800,
                  ),
                ),
              ),
              IconButton(
                tooltip: 'Cerrar programa',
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
          if (data != null) ...[
            Text(
              data.patientName,
              style: const TextStyle(
                color: ClinicColors.navy2,
                fontWeight: FontWeight.w700,
              ),
            ),
            const SizedBox(height: 12),
            if (data.phases.isNotEmpty)
              Wrap(
                spacing: 10,
                children: [
                  for (final phase in data.phases.entries)
                    ChoiceChip(
                      key: ValueKey('native-control-phase-${phase.key}'),
                      label: Text(phase.value),
                      selected: _phase == phase.key,
                      onSelected: (_) {
                        setState(() {
                          _phase = phase.key;
                          _page = 1;
                        });
                        unawaited(_read.load());
                      },
                    ),
                ],
              ),
            for (final section in data.sections)
              Padding(
                padding: const EdgeInsets.only(top: 12),
                child: ClinicalReadSectionCard(section: section),
              ),
            const SizedBox(height: 14),
            Text(
              '${data.total} cupos habilitados',
              style: const TextStyle(fontWeight: FontWeight.w800, fontSize: 18),
            ),
            if (data.canAddSlot && _canWrite)
              Padding(
                padding: const EdgeInsets.symmetric(vertical: 12),
                child: OutlinedButton.icon(
                  key: const Key('native-control-add-slot'),
                  onPressed: _editing
                      ? null
                      : () => _edit(
                          ClinicalControlScope(
                            patientId: widget.patientId,
                            kind: widget.kind,
                            programId: widget.programId,
                          ),
                          capacity: true,
                        ),
                  icon: const Icon(Icons.add_circle_outline),
                  label: const Text('Habilitar sesión adicional'),
                ),
              ),
            for (final slot in data.slots)
              Padding(
                padding: const EdgeInsets.only(top: 10),
                child: ClinicCard(
                  key: ValueKey('native-control-slot-${slot.number}'),
                  onTap:
                      _editing ||
                          slot.sessionId == null &&
                              (!slot.canEdit || !_canWrite)
                      ? null
                      : () => _slot(slot),
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Text(
                        'Sesión ${slot.number}',
                        style: const TextStyle(
                          fontWeight: FontWeight.w800,
                          fontSize: 18,
                        ),
                      ),
                      const SizedBox(height: 6),
                      if (slot.sessionId == null)
                        Text(
                          slot.canEdit && _canWrite
                              ? 'Registrar sesión'
                              : 'Sin registro',
                        )
                      else ...[
                        Text(
                          slot.appointmentLinked
                              ? 'Desde cita · ver atención'
                              : slot.locked
                              ? 'Finalizada · bloqueada'
                              : 'Ver registro',
                        ),
                        if (slot.locked)
                          const Icon(
                            Icons.lock_outline,
                            color: ClinicColors.navy2,
                          ),
                      ],
                    ],
                  ),
                ),
              ),
            ClinicReadPager(
              status: ClinicReadStatus(
                page: data.page,
                total: data.total,
                onPrevious: data.page > 1
                    ? () {
                        _page--;
                        unawaited(_read.load());
                      }
                    : null,
                onNext: data.nextPage == null
                    ? null
                    : () {
                        _page = data.nextPage!;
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

class _ControlSessionDetail extends StatefulWidget {
  const _ControlSessionDetail({required this.session, required this.scope});
  final ClinicalSessionController session;
  final ClinicalControlScope scope;
  @override
  State<_ControlSessionDetail> createState() => _ControlSessionDetailState();
}

class _ControlSessionDetailState extends State<_ControlSessionDetail> {
  late final ClinicalScopedRead<ClinicalControlSession> _read;
  bool _editingLinked = false;
  @override
  void initState() {
    super.initState();
    _read = ClinicalScopedRead(
      widget.session,
      () => widget.session.api.controlSession(widget.scope),
      sourceScoped: widget.session.bootstrap?.company.slug == 'hospital_mia',
    );
    unawaited(_read.load());
  }

  Future<void> _editLinked(ClinicalLinkedControlDescriptor descriptor) async {
    if (_editingLinked ||
        !_read.current ||
        !canEditClinicalLinkedControl(widget.session, descriptor)) {
      return;
    }
    setState(() => _editingLinked = true);
    try {
      await showClinicalLinkedControlForm(
        context,
        session: widget.session,
        descriptor: descriptor,
      );
      if (mounted && _read.current) await _read.load();
    } finally {
      if (mounted) setState(() => _editingLinked = false);
    }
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
      if (!_read.current) {
        return SafeArea(
          child: Padding(
            padding: const EdgeInsets.all(20),
            child: Column(
              mainAxisSize: MainAxisSize.min,
              children: [
                Text(
                  widget.session.sourceFailure?.message ?? 'El acceso cambió. Los datos del control se quitaron de la memoria.',
                ),
                const SizedBox(height: 14),
                FilledButton(
                  onPressed: () => Navigator.pop(context, false),
                  child: const Text('Cerrar'),
                ),
              ],
            ),
          ),
        );
      }
      final value = _read.data;
      return FractionallySizedBox(
        heightFactor: .94,
        child: ListView(
          padding: const EdgeInsets.all(18),
          children: [
            Row(
              children: [
                Expanded(
                  child: Text(
                    value == null
                        ? 'Control clínico'
                        : 'Sesión ${value.number}',
                    style: const TextStyle(
                      fontSize: 24,
                      fontWeight: FontWeight.w800,
                    ),
                  ),
                ),
                IconButton(
                  tooltip: 'Cerrar sesión clínica',
                  onPressed: () => Navigator.pop(context, false),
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
            if (value != null) ...[
              Wrap(
                spacing: 10,
                children: [
                  ClinicStatusChip(label: value.statusLabel),
                  if (value.locked)
                    const ClinicStatusChip(
                      label: 'Sólo lectura',
                      icon: Icons.lock_outline,
                    ),
                ],
              ),
              if (value.linkedNotice.isNotEmpty)
                Padding(
                  padding: const EdgeInsets.symmetric(vertical: 14),
                  child: ClinicCard(child: Text(value.linkedNotice)),
                ),
              if (value.linkedControl != null) ...[
                Padding(
                  padding: const EdgeInsets.only(top: 12),
                  child: Text(
                    'Origen: ${value.linkedControl!.sourceName}',
                    key: const Key('native-linked-control-origin'),
                  ),
                ),
                if (!value.locked &&
                    canEditClinicalLinkedControl(
                      widget.session,
                      value.linkedControl!,
                    ))
                  Padding(
                    padding: const EdgeInsets.symmetric(vertical: 14),
                    child: FilledButton.icon(
                      key: const Key('edit-native-linked-control-session'),
                      onPressed: _editingLinked
                          ? null
                          : () => _editLinked(value.linkedControl!),
                      icon: const Icon(Icons.edit_calendar_outlined),
                      label: const Text('Editar sesión de la cita'),
                    ),
                  ),
              ],
              for (final section in value.sections)
                Padding(
                  padding: const EdgeInsets.only(top: 14),
                  child: ClinicalReadSectionCard(section: section),
                ),
              if (value.canEdit &&
                  !value.locked &&
                  !value.appointmentLinked &&
                  widget.session.bootstrap!.capabilities.allows(
                    'control_write_${value.kind}',
                  ))
                Padding(
                  padding: const EdgeInsets.only(top: 14),
                  child: FilledButton.icon(
                    key: const Key('edit-native-control-session'),
                    onPressed: () => Navigator.pop(context, true),
                    icon: const Icon(Icons.edit_outlined),
                    label: const Text('Editar sesión'),
                  ),
                ),
            ],
          ],
        ),
      );
    },
  );
}
