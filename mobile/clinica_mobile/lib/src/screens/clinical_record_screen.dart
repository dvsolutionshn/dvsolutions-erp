import 'dart:async';

import 'package:flutter/material.dart';

import '../clinical_form_models.dart';
import '../clinical_record_models.dart';
import '../clinical_record_state.dart';
import '../clinical_state.dart';
import '../clinical_save_warning.dart';
import '../theme.dart';
import '../widgets.dart';
import 'clinical_form_screen.dart';

Future<void> showClinicalRecord(
  BuildContext context, {
  required ClinicalSessionController session,
  required String patientId,
  String? initialArea,
  bool createInitially = false,
}) => showModalBottomSheet<void>(
  context: context,
  isScrollControlled: true,
  useSafeArea: true,
  builder: (context) => ClinicalRecordScreen(
    session: session,
    patientId: patientId,
    initialArea: initialArea,
    createInitially: createInitially,
  ),
);

class ClinicalRecordScreen extends StatefulWidget {
  const ClinicalRecordScreen({
    super.key,
    required this.session,
    required this.patientId,
    this.initialArea,
    this.createInitially = false,
  });
  final ClinicalSessionController session;
  final String patientId;
  final String? initialArea;
  final bool createInitially;
  @override
  State<ClinicalRecordScreen> createState() => _ClinicalRecordScreenState();
}

class _ClinicalRecordScreenState extends State<ClinicalRecordScreen> {
  late final ClinicalScopedRead<ClinicalRecordHub> _hub;
  late final ClinicalReadController<ClinicalNoteSummary> _notes;
  ClinicalRecordHub? _lastHub;
  String? _area;
  bool _editorOpen = false;
  bool _initialFormOpened = false;
  Iterable<ClinicalRecordArea> _areas(ClinicalRecordHub hub) => hub.noteTypes
      .where(
        (area) => widget.initialArea == null || area.type == widget.initialArea,
      )
      .map(
        (area) => widget.initialArea != 'terapias'
            ? area
            : ClinicalRecordArea(
                type: area.type,
                label: area.label,
                canRead:
                    area.canRead &&
                    widget.session.bootstrap!.capabilities.allows(
                      'therapies_read',
                    ),
                canCreate:
                    area.canCreate &&
                    widget.session.bootstrap!.capabilities.allows(
                      'therapy_note_create',
                    ),
              ),
      );
  @override
  void initState() {
    super.initState();
    final session = widget.session, patientId = widget.patientId;
    _area = widget.initialArea;
    _notes = ClinicalReadController(
      session,
      (type, date, period, page) => session.api.clinicalNotes(
        patientId,
        type: type.isEmpty ? null : type,
        page: page,
      ),
    );
    _hub = ClinicalScopedRead(
      session,
      () => session.api.clinicalRecord(patientId),
    )..addListener(_hubChanged);
    unawaited(_hub.load());
  }

  void _hubChanged() {
    final hub = _hub.data;
    if (identical(hub, _lastHub)) return;
    _lastHub = hub;
    _notes.clear();
    if (hub != null) {
      if (widget.initialArea == null &&
          _area != null &&
          !hub.noteTypes.any((item) => item.type == _area && item.canRead)) {
        _area = null;
      }
      if (_areas(hub).any((item) => item.canRead)) {
        _notes.query = _area ?? '';
        _notes.refresh();
      }
      if (widget.createInitially &&
          !_initialFormOpened &&
          _areas(hub).any((item) => item.canCreate)) {
        _initialFormOpened = true;
        WidgetsBinding.instance.addPostFrameCallback((_) {
          if (mounted && _hub.current) unawaited(_chooseArea());
        });
      }
    }
  }

  @override
  void dispose() {
    _hub.removeListener(_hubChanged);
    _hub.dispose();
    _notes.dispose();
    _lastHub = null;
    super.dispose();
  }

  void _selectArea(String? area) {
    setState(() => _area = area);
    _notes.query = area ?? '';
    _notes.refresh();
  }

  Future<void> _edit(ClinicalNoteScope scope, {String? id}) async {
    if (_editorOpen || !_hub.current) return;
    if (id == null &&
        widget.session.saveWarning?.resource == ClinicalFormResource.note) {
      await showDialog<void>(
        context: context,
        builder: (context) => AlertDialog(
          title: const Text('Primero revisá el guardado anterior'),
          content: const Text(
            'Una nota quedó sin confirmar. Consultá el expediente y reconocé el aviso antes de crear otra para evitar duplicados.',
          ),
          actions: [
            TextButton(
              onPressed: () => Navigator.pop(context),
              child: const Text('Entendido'),
            ),
          ],
        ),
      );
      return;
    }
    _editorOpen = true;
    final generation = widget.session.generation;
    final result = await showClinicalForm(
      context,
      session: widget.session,
      resource: ClinicalFormResource.note,
      id: id,
      noteScope: scope,
    );
    _editorOpen = false;
    if (!mounted || !_hub.current || generation != widget.session.generation) {
      return;
    }
    await _hub.load();
    if (result != null) {
      if (mounted && _hub.current) {
        ScaffoldMessenger.of(context).showSnackBar(
          const SnackBar(content: Text('Nota guardada correctamente.')),
        );
      }
    }
  }

  Future<void> _chooseArea() async {
    final areas =
        (_hub.data == null
            ? null
            : _areas(_hub.data!).where((item) => item.canCreate).toList()) ??
        const <ClinicalRecordArea>[];
    if (widget.initialArea != null && areas.length == 1) {
      await _edit(areas.single.scopeFor(widget.patientId));
      return;
    }
    final area = await showModalBottomSheet<ClinicalRecordArea>(
      context: context,
      useSafeArea: true,
      showDragHandle: true,
      builder: (context) => ListView(
        shrinkWrap: true,
        children: [
          const Padding(
            padding: EdgeInsets.all(20),
            child: Text(
              'Registrar nota clínica',
              style: TextStyle(fontWeight: FontWeight.w800, fontSize: 20),
            ),
          ),
          for (final area in areas)
            ListTile(
              title: Text(area.label),
              trailing: const Icon(Icons.chevron_right),
              onTap: () => Navigator.pop(context, area),
            ),
        ],
      ),
    );
    if (area != null && mounted && _hub.current) {
      await _edit(area.scopeFor(widget.patientId));
    }
  }

  Future<void> _note(ClinicalNoteSummary note) async {
    final scope = note.scope, id = note.id;
    final edit = await showModalBottomSheet<bool>(
      context: context,
      isScrollControlled: true,
      useSafeArea: true,
      builder: (context) =>
          _NoteDetailSheet(session: widget.session, scope: scope, id: id),
    );
    if (edit == true && mounted && _hub.current) await _edit(scope, id: id);
  }

  Future<void> _general() async {
    final patientId = widget.patientId, session = widget.session;
    await showModalBottomSheet<void>(
      context: context,
      isScrollControlled: true,
      useSafeArea: true,
      builder: (context) =>
          _GeneralRecordSheet(session: session, patientId: patientId),
    );
  }

  @override
  Widget build(BuildContext context) => AnimatedBuilder(
    animation: Listenable.merge([_hub, _notes, widget.session]),
    builder: (context, _) {
      final hub = _hub.data;
      return FractionallySizedBox(
        heightFactor: .96,
        child: Scaffold(
          backgroundColor: ClinicColors.background,
          appBar: AppBar(
            automaticallyImplyLeading: false,
            title: Text(
              widget.initialArea == 'terapias'
                  ? 'Terapias'
                  : 'Expediente clínico',
              style: const TextStyle(fontSize: 20, fontWeight: FontWeight.w800),
            ),
            actions: [
              IconButton(
                onPressed: () => Navigator.pop(context),
                tooltip: 'Cerrar expediente',
                icon: const Icon(Icons.close),
              ),
            ],
          ),
          body: SafeArea(
            top: false,
            child: !_hub.current
                ? const Padding(
                    padding: EdgeInsets.all(22),
                    child: Text(
                      'El acceso cambió. Los datos del expediente se quitaron de la memoria.',
                    ),
                  )
                : ListView(
                    padding: const EdgeInsets.fromLTRB(16, 10, 16, 28),
                    children: [
                      ClinicReadFeedback(
                        status: ClinicReadStatus(
                          loading: _hub.loading,
                          error: _hub.failure?.message,
                          onRetry: _hub.load,
                        ),
                      ),
                      if (hub != null) ...[
                        if (widget.session.saveWarning != null) ...[
                          ClinicalSaveWarningBanner(session: widget.session),
                          const SizedBox(height: 16),
                        ],
                        ClinicCard(
                          gradient: const LinearGradient(
                            colors: [ClinicColors.navy, ClinicColors.navy2],
                          ),
                          child: Column(
                            crossAxisAlignment: CrossAxisAlignment.start,
                            children: [
                              Text(
                                widget.session.bootstrap!.company.name,
                                style: const TextStyle(
                                  color: Colors.white70,
                                  fontSize: 12,
                                ),
                              ),
                              const SizedBox(height: 10),
                              Text(
                                hub.patientName,
                                key: const Key('record-patient-name'),
                                style: const TextStyle(
                                  color: Colors.white,
                                  fontSize: 23,
                                  fontWeight: FontWeight.w800,
                                ),
                              ),
                              if (hub.recordCode != null) ...[
                                const SizedBox(height: 7),
                                Text(
                                  hub.recordCode!,
                                  style: const TextStyle(color: Colors.white70),
                                ),
                              ],
                              const SizedBox(height: 10),
                              Text(
                                widget.initialArea=='terapias'
                                    ? 'Notas de terapias por fecha, usando el registro clínico existente.'
                                    : hub.projection == 'limited'
                                    ? 'Sólo se muestran las áreas y acciones autorizadas para tu usuario.'
                                    : 'Historia general y notas profesionales, conservadas por separado.',
                                style: const TextStyle(
                                  color: Colors.white70,
                                  height: 1.5,
                                ),
                              ),
                            ],
                          ),
                        ),
                        const SizedBox(height: 16),
                        if (widget.initialArea == null &&
                            hub.canReadGeneral) ...[
                          ClinicCard(
                            key: const Key('open-general-record'),
                            onTap: _general,
                            child: const Row(
                              children: [
                                Icon(
                                  Icons.history_edu_outlined,
                                  color: ClinicColors.navy2,
                                ),
                                SizedBox(width: 12),
                                Expanded(
                                  child: Column(
                                    crossAxisAlignment:
                                        CrossAxisAlignment.start,
                                    children: [
                                      Text(
                                        'Historia general',
                                        style: TextStyle(
                                          fontSize: 17,
                                          fontWeight: FontWeight.w800,
                                        ),
                                      ),
                                      SizedBox(height: 5),
                                      Text(
                                        'Consultar respuestas y antecedentes. No es una nota nueva.',
                                        style: TextStyle(
                                          color: ClinicColors.muted,
                                          fontSize: 12,
                                          height: 1.4,
                                        ),
                                      ),
                                    ],
                                  ),
                                ),
                                Icon(Icons.chevron_right),
                              ],
                            ),
                          ),
                          const SizedBox(height: 16),
                        ],
                        if (_areas(hub).any((item) => item.canCreate)) ...[
                          FilledButton.icon(
                            key: const Key('create-clinical-note'),
                            onPressed: _chooseArea,
                            icon: const Icon(Icons.note_add_outlined),
                            label: Text(
                              widget.initialArea == 'terapias'
                                  ? 'Registrar terapia'
                                  : 'Registrar nota clínica',
                            ),
                          ),
                          const SizedBox(height: 20),
                        ],
                        if (_areas(hub).any((item) => item.canRead)) ...[
                          const ClinicSectionHeader(
                            eyebrow: 'Atenciones por fecha',
                            title: 'Notas clínicas',
                          ),
                          const SizedBox(height: 12),
                          SingleChildScrollView(
                            scrollDirection: Axis.horizontal,
                            child: Row(
                              children: [
                                if (widget.initialArea == null)
                                  Padding(
                                    padding: const EdgeInsets.only(right: 8),
                                    child: ChoiceChip(
                                      label: const Text('Todas'),
                                      selected: _area == null,
                                      onSelected: (_) => _selectArea(null),
                                    ),
                                  ),
                                for (final area in _areas(
                                  hub,
                                ).where((item) => item.canRead))
                                  Padding(
                                    padding: const EdgeInsets.only(right: 8),
                                    child: ChoiceChip(
                                      label: Text(area.label),
                                      selected: _area == area.type,
                                      onSelected: (_) => _selectArea(area.type),
                                    ),
                                  ),
                              ],
                            ),
                          ),
                          const SizedBox(height: 14),
                          ClinicReadFeedback(
                            status: ClinicReadStatus(
                              loading: _notes.loading,
                              error: _notes.failure?.message,
                              onRetry: _notes.refresh,
                            ),
                          ),
                          if (_notes.data != null) ...[
                            for (final note in _notes.data!.items) ...[
                              _NoteSummaryCard(
                                note: note,
                                onTap: () => _note(note),
                              ),
                              const SizedBox(height: 12),
                            ],
                            if (_notes.data!.items.isEmpty)
                              const ClinicCard(
                                child: Text(
                                  'No hay notas registradas en esta selección.',
                                ),
                              ),
                            ClinicReadPager(
                              status: ClinicReadStatus(
                                page: _notes.data!.page,
                                total: _notes.data!.total,
                                onNext: _notes.data!.nextPage == null
                                    ? null
                                    : _notes.nextPage,
                                onPrevious: _notes.data!.page > 1
                                    ? _notes.previousPage
                                    : null,
                              ),
                            ),
                          ],
                        ] else
                          const ClinicCard(
                            child: Text(
                              'La lectura de notas anteriores no está habilitada para tu usuario. Los accesos de registro disponibles respetan tus permisos.',
                            ),
                          ),
                      ],
                    ],
                  ),
          ),
        ),
      );
    },
  );
}

class _NoteSummaryCard extends StatelessWidget {
  const _NoteSummaryCard({required this.note, required this.onTap});
  final ClinicalNoteSummary note;
  final VoidCallback? onTap;
  @override
  Widget build(BuildContext context) => ClinicCard(
    key: ValueKey('clinical-note-${note.type}-${note.id}'),
    onTap: onTap,
    child: Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Row(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Expanded(
              child: Text(
                note.title,
                style: const TextStyle(
                  fontWeight: FontWeight.w800,
                  fontSize: 17,
                ),
              ),
            ),
            const SizedBox(width: 8),
            if (onTap != null) const Icon(Icons.chevron_right),
          ],
        ),
        const SizedBox(height: 8),
        Text(
          '${clinicShortDate(note.occurredAt)} · ${clinicTime(note.occurredAt, wallClock: true)}',
          style: const TextStyle(color: ClinicColors.muted, fontSize: 12),
        ),
        if (note.author != null)
          Padding(
            padding: const EdgeInsets.only(top: 5),
            child: Text(
              note.author!,
              style: const TextStyle(color: ClinicColors.muted, fontSize: 12),
            ),
          ),
        const SizedBox(height: 12),
        Wrap(
          spacing: 8,
          runSpacing: 8,
          children: [
            ClinicStatusChip(label: note.statusLabel),
            if (note.locked)
              const ClinicStatusChip(
                label: 'Sólo lectura',
                icon: Icons.lock_outline,
              ),
          ],
        ),
      ],
    ),
  );
}

class _NoteDetailSheet extends StatefulWidget {
  const _NoteDetailSheet({
    required this.session,
    required this.scope,
    required this.id,
  });
  final ClinicalSessionController session;
  final ClinicalNoteScope scope;
  final String id;
  @override
  State<_NoteDetailSheet> createState() => _NoteDetailSheetState();
}

class _NoteDetailSheetState extends State<_NoteDetailSheet> {
  late final ClinicalScopedRead<ClinicalNoteDetail> _state;
  @override
  void initState() {
    super.initState();
    final session = widget.session, scope = widget.scope, id = widget.id;
    _state = ClinicalScopedRead(
      session,
      () => session.api.clinicalNote(scope, id),
    );
    unawaited(_state.load());
  }

  @override
  void dispose() {
    _state.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => AnimatedBuilder(
    animation: _state,
    builder: (context, _) => FractionallySizedBox(
      heightFactor: .94,
      child: Scaffold(
        appBar: AppBar(
          automaticallyImplyLeading: false,
          title: const Text('Nota clínica'),
          actions: [
            IconButton(
              onPressed: () => Navigator.pop(context),
              tooltip: 'Cerrar nota',
              icon: const Icon(Icons.close),
            ),
          ],
        ),
        body: SafeArea(
          top: false,
          child: !_state.current
              ? const SizedBox.shrink()
              : ListView(
                  padding: const EdgeInsets.all(16),
                  children: [
                    ClinicReadFeedback(
                      status: ClinicReadStatus(
                        loading: _state.loading,
                        error: _state.failure?.message,
                        onRetry: _state.load,
                      ),
                    ),
                    if (_state.data != null) ...[
                      _NoteSummaryCard(note: _state.data!.summary, onTap: null),
                      const SizedBox(height: 16),
                      for (final section in _state.data!.sections) ...[
                        ClinicalReadSectionCard(section: section),
                        const SizedBox(height: 14),
                      ],
                      if (_state.data!.audit.isNotEmpty) ...[
                        ClinicalReadSectionCard(
                          section: ClinicalReadSection(
                            'Historial del registro',
                            _state.data!.audit,
                          ),
                        ),
                        const SizedBox(height: 14),
                      ],
                      if (_state.data!.summary.locked)
                        const ClinicCard(
                          child: Text(
                            'Esta nota está finalizada o bloqueada. Sólo puede consultarse.',
                          ),
                        )
                      else if (_state.data!.summary.canEdit)
                        FilledButton.icon(
                          key: const Key('edit-clinical-note'),
                          onPressed: () => Navigator.pop(context, true),
                          icon: const Icon(Icons.edit_outlined),
                          label: const Text('Editar nota'),
                        ),
                    ],
                  ],
                ),
        ),
      ),
    ),
  );
}

class _GeneralRecordSheet extends StatefulWidget {
  const _GeneralRecordSheet({required this.session, required this.patientId});
  final ClinicalSessionController session;
  final String patientId;
  @override
  State<_GeneralRecordSheet> createState() => _GeneralRecordSheetState();
}

class _GeneralRecordSheetState extends State<_GeneralRecordSheet> {
  late final ClinicalScopedRead<ClinicalGeneralRecord> _state;
  @override
  void initState() {
    super.initState();
    final session = widget.session, patientId = widget.patientId;
    _state = ClinicalScopedRead(
      session,
      () => session.api.clinicalGeneral(patientId),
    );
    unawaited(_state.load());
  }

  @override
  void dispose() {
    _state.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => AnimatedBuilder(
    animation: _state,
    builder: (context, _) => FractionallySizedBox(
      heightFactor: .94,
      child: Scaffold(
        appBar: AppBar(
          automaticallyImplyLeading: false,
          title: const Text('Historia general'),
          actions: [
            IconButton(
              onPressed: () => Navigator.pop(context),
              tooltip: 'Cerrar historia general',
              icon: const Icon(Icons.close),
            ),
          ],
        ),
        body: SafeArea(
          top: false,
          child: !_state.current
              ? const SizedBox.shrink()
              : ListView(
                  padding: const EdgeInsets.all(16),
                  children: [
                    const ClinicStatusChip(
                      label: 'Historia anamnésica · sólo consulta',
                      icon: Icons.visibility_outlined,
                    ),
                    const SizedBox(height: 14),
                    ClinicReadFeedback(
                      status: ClinicReadStatus(
                        loading: _state.loading,
                        error: _state.failure?.message,
                        onRetry: _state.load,
                      ),
                    ),
                    if (_state.data != null) ...[
                      if (!_state.data!.available ||
                          _state.data!.pendingCompletion)
                        ClinicCard(
                          child: Text(
                            _state.data!.pendingCompletion
                                ? 'La historia general está pendiente de completar por el profesional. Las respuestas disponibles se consultan sin reemplazarlas ni registrarlas como una nota nueva.'
                                : 'Todavía no hay una historia general disponible en esta sección.',
                          ),
                        ),
                      for (final section in _state.data!.sections) ...[
                        ClinicalReadSectionCard(section: section),
                        const SizedBox(height: 14),
                      ],
                    ],
                  ],
                ),
        ),
      ),
    ),
  );
}

class ClinicalReadSectionCard extends StatelessWidget {
  const ClinicalReadSectionCard({super.key, required this.section});
  final ClinicalReadSection section;
  @override
  Widget build(BuildContext context) => ClinicCard(
    child: Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Text(
          section.title,
          style: const TextStyle(fontWeight: FontWeight.w800, fontSize: 18),
        ),
        const SizedBox(height: 14),
        if (section.fields.isEmpty)
          const Text(
            'Sin contenido registrado.',
            style: TextStyle(color: ClinicColors.muted),
          ),
        for (final field in section.fields)
          Padding(
            padding: const EdgeInsets.only(bottom: 16),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  field.label,
                  style: const TextStyle(
                    fontSize: 12,
                    color: ClinicColors.muted,
                    fontWeight: FontWeight.w700,
                  ),
                ),
                const SizedBox(height: 6),
                Text(
                  field.value,
                  style: const TextStyle(fontSize: 14, height: 1.5),
                ),
              ],
            ),
          ),
      ],
    ),
  );
}
