import 'dart:async';

import 'package:flutter/material.dart';

import '../clinical_api.dart';
import '../clinical_files.dart';
import '../clinical_document_models.dart';
import '../clinical_form_models.dart';
import '../clinical_workspace_models.dart';
import '../clinical_delivery_models.dart';
import '../clinical_record_state.dart';
import '../clinical_state.dart';
import '../models.dart';
import '../theme.dart';
import '../widgets.dart';
import 'clinical_form_screen.dart';
import 'clinical_delivery_composer_screen.dart';
import 'clinical_record_screen.dart';
import 'patients_screen.dart';

Future<void> showClinicalWorkspace(
  BuildContext context, {
  required ClinicalSessionController session,
  required ClinicalWorkspaceModule module,
  String? patientId,
  VoidCallback? onSaved,
}) async {
  if (!session.ready ||
      !session.bootstrap!.capabilities.allows(
        'workspace_${module.family}_${module.feature}',
      )) {
    return;
  }
  final generation = session.generation;
  if (module.kind == 'patient' && patientId == null) {
    if (!session.bootstrap!.capabilities.patientsList) return;
    patientId = await showModalBottomSheet<String>(
      context: context,
      isScrollControlled: true,
      useSafeArea: true,
      builder: (_) => _WorkspacePatientPicker(session: session),
    );
    if (!context.mounted ||
        !session.ready ||
        session.generation != generation ||
        patientId == null) {
      return;
    }
  }
  if (!context.mounted) return;
  await showModalBottomSheet<void>(
    context: context,
    isScrollControlled: true,
    useSafeArea: true,
    builder: (_) => FractionallySizedBox(
      heightFactor: .96,
      child: ClinicalWorkspaceScreen(
        session: session,
        module: module,
        patientId: patientId,
        onSaved: onSaved,
      ),
    ),
  );
}

Future<void> _afterWorkspaceSave(
  ClinicalSessionController session,
  ClinicalWorkspaceModule module,
  int generation,
  VoidCallback? onSaved,
) async {
  if (!session.ready || session.generation != generation) return;
  if (module.family == 'administration' && module.feature == 'users') {
    session.suspend();
    await session.refreshAuthorization();
  } else {
    onSaved?.call();
  }
}

class _WorkspacePatientPicker extends StatefulWidget {
  const _WorkspacePatientPicker({required this.session});
  final ClinicalSessionController session;
  @override
  State<_WorkspacePatientPicker> createState() =>
      _WorkspacePatientPickerState();
}

class _WorkspacePatientPickerState extends State<_WorkspacePatientPicker> {
  late final ClinicalReadController<PatientSummary> _read;
  @override
  void initState() {
    super.initState();
    _read = ClinicalReadController(
      widget.session,
      (q, d, p, page) => widget.session.api.patients(query: q, page: page),
    );
    _read.refresh();
  }

  @override
  void dispose() {
    _read.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => AnimatedBuilder(
    animation: _read,
    builder: (context, _) => PatientsScreen(
      snapshot: ClinicSnapshot(
        company: widget.session.bootstrap!.company,
        date: widget.session.selectedDate,
        isPreview: false,
        patients: _read.data?.items ?? const [],
      ),
      onBack: () => Navigator.pop(context),
      onSearch: _read.search,
      canChoosePatient: (_) => true,
      onChoosePatient: (patient) => Navigator.pop(context, patient.id),
      readStatus: ClinicReadStatus(
        loading: _read.loading,
        error: _read.failure?.message,
        onRetry: _read.refresh,
        page: _read.data?.page,
        total: _read.data?.total,
        onPrevious: (_read.data?.page ?? 1) > 1 ? _read.previousPage : null,
        onNext: _read.data?.nextPage == null ? null : _read.nextPage,
      ),
    ),
  );
}

class ClinicalWorkspaceScreen extends StatefulWidget {
  const ClinicalWorkspaceScreen({
    super.key,
    required this.session,
    required this.module,
    this.patientId,
    this.onSaved,
  });
  final ClinicalSessionController session;
  final ClinicalWorkspaceModule module;
  final String? patientId;
  final VoidCallback? onSaved;
  @override
  State<ClinicalWorkspaceScreen> createState() => _WorkspaceScreenState();
}

class _WorkspaceScreenState extends State<ClinicalWorkspaceScreen> {
  late final ClinicalScopedRead<ClinicalWorkspacePage> _read;
  final _search = TextEditingController();
  String _query = '';
  int _page = 1;
  bool _editing = false;
  Timer? _debounce;
  bool get _allowed =>
      widget.session.bootstrap?.capabilities.allows(
        'workspace_${widget.module.family}_${widget.module.feature}',
      ) ==
      true;
  @override
  void initState() {
    super.initState();
    _read = ClinicalScopedRead(
      widget.session,
      () => widget.session.api.workspaceList(
        widget.module,
        patientId: widget.patientId,
        query: _query,
        page: _page,
      ),
      sourceScoped: widget.module.sourceScoped,
    );
    widget.session.addListener(_privacy);
    if (widget.module.canRead && _allowed) unawaited(_read.load());
  }

  void _privacy() {
    if (!_read.current) {
      _search.clear();
      _query = '';
      _debounce?.cancel();
    }
  }

  @override
  void dispose() {
    widget.session.removeListener(_privacy);
    _debounce?.cancel();
    _search.clear();
    _search.dispose();
    _read.dispose();
    super.dispose();
  }

  Future<void> _form(String action, {String? id}) async {
    if (_editing || !_read.current || !_allowed) return;
    if (widget.session.saveWarning?.resource ==
        ClinicalFormResource.workspace) {
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(
          content: Text('Primero revisá el guardado anterior de gestión.'),
        ),
      );
      return;
    }
    setState(() => _editing = true);
    final generation = widget.session.generation;
    try {
      final saved = await showClinicalForm(
        context,
        session: widget.session,
        resource: ClinicalFormResource.workspace,
        id: id,
        workspaceScope: widget.module.scope(
          action: action,
          recordId: id,
          patientId: widget.patientId,
        ),
      );
      if (saved != null) {
        await _afterWorkspaceSave(
          widget.session,
          widget.module,
          generation,
          widget.onSaved,
        );
        if (mounted &&
            _read.current &&
            widget.module.family == 'clinical' &&
            widget.module.feature == 'expenses' &&
            widget.session.bootstrap!.capabilities.allows(
              clinicalDeliveryCapability('expense'),
            )) {
          await showClinicalSavedDeliveryActions(
            context,
            session: widget.session,
            kind: 'expense',
            recordId: saved,
          );
        }
      }
      if (mounted && _read.current && widget.module.canRead) await _read.load();
    } finally {
      if (mounted) setState(() => _editing = false);
    }
  }

  Future<void> _detail(ClinicalWorkspaceItem item) async {
    if (!_read.current || !item.canOpenDetail || !_allowed) return;
    await showModalBottomSheet<void>(
      context: context,
      isScrollControlled: true,
      useSafeArea: true,
      showDragHandle: true,
      builder: (_) => _WorkspaceDetail(
        session: widget.session,
        module: widget.module,
        id: item.id,
        patientId: widget.patientId,
        onSaved: widget.onSaved,
      ),
    );
    if (mounted && _read.current && widget.module.canRead) await _read.load();
  }

  @override
  Widget build(BuildContext context) => AnimatedBuilder(
    animation: _read,
    builder: (context, _) {
      if (!_read.current) {
        return const Center(
          child: Text(
            'El acceso cambió. Los datos se quitaron de esta pantalla.',
          ),
        );
      }
      if (!_allowed) {
        return const Center(
          child: Text(
            'Esta opción no está disponible con tus permisos actuales.',
          ),
        );
      }
      final data = _read.data, module = widget.module;
      return ListView(
        padding: const EdgeInsets.all(18),
        children: [
          Align(
            alignment: Alignment.centerLeft,
            child: TextButton.icon(
              onPressed: () => Navigator.pop(context),
              icon: const Icon(Icons.arrow_back),
              label: const Text('Volver'),
            ),
          ),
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
                if (module.sourceName != null)
                  Text(
                    'Origen: ${module.sourceName}',
                    style: const TextStyle(color: Colors.white70),
                  ),
                Text(
                  module.title,
                  style: const TextStyle(
                    fontSize: 26,
                    fontWeight: FontWeight.w800,
                    color: Colors.white,
                  ),
                ),
                const SizedBox(height: 8),
                const Text(
                  'Sólo los datos y acciones autorizados de la empresa activa.',
                  style: TextStyle(color: Colors.white70, height: 1.5),
                ),
              ],
            ),
          ),
          const SizedBox(height: 14),
          if (module.canCreate)
            FilledButton.icon(
              key: const Key('workspace-create'),
              onPressed: _editing ? null : () => _form('create'),
              icon: const Icon(Icons.add),
              label: Text(module.createLabel),
            ),
          if (module.canConfigure)
            Padding(
              padding: const EdgeInsets.only(top: 10),
              child: OutlinedButton.icon(
                key: const Key('workspace-configure'),
                onPressed: _editing ? null : () => _form('configure'),
                icon: const Icon(Icons.tune),
                label: Text(module.configureLabel),
              ),
            ),
          if (module.canRead) ...[
            const SizedBox(height: 14),
            TextField(
              key: const Key('workspace-search'),
              controller: _search,
              maxLength: 100,
              decoration: const InputDecoration(
                labelText: 'Buscar',
                prefixIcon: Icon(Icons.search),
                counterText: '',
              ),
              onChanged: (value) {
                _query = value;
                _page = 1;
                _debounce?.cancel();
                _read.clear();
                _debounce = Timer(const Duration(milliseconds: 300), () {
                  if (_read.current) unawaited(_read.load());
                });
              },
            ),
            ClinicReadFeedback(
              status: ClinicReadStatus(
                loading: _read.loading,
                error: _read.failure?.message,
                onRetry: _read.load,
              ),
            ),
            if (data != null) ...[
              for (final child in data.features.where(
                (module) => widget.session.bootstrap!.capabilities.allows(
                  'workspace_${module.family}_${module.feature}',
                ),
              ))
                Padding(
                  padding: const EdgeInsets.only(top: 12),
                  child: ClinicCard(
                    child: ListTile(
                      title: Text(child.title),
                      trailing: const Icon(Icons.chevron_right),
                      onTap: () => showClinicalWorkspace(
                        context,
                        session: widget.session,
                        module: child,
                        onSaved: widget.onSaved,
                      ),
                    ),
                  ),
                ),
              if (data.items.isEmpty && data.features.isEmpty)
                const Padding(
                  padding: EdgeInsets.only(top: 12),
                  child: ClinicCard(
                    child: Text('No hay resultados en esta selección.'),
                  ),
                ),
              for (final item in data.items)
                Padding(
                  padding: const EdgeInsets.only(top: 12),
                  child: ClinicCard(
                    key: ValueKey('workspace-record-${item.id}'),
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Text(
                          item.title,
                          style: const TextStyle(
                            fontSize: 20,
                            fontWeight: FontWeight.w800,
                          ),
                        ),
                        if (item.subtitle.isNotEmpty)
                          Text(
                            item.subtitle,
                            style: const TextStyle(
                              color: ClinicColors.muted,
                              height: 1.5,
                            ),
                          ),
                        Wrap(
                          spacing: 8,
                          children: [
                            if (item.canOpenDetail)
                              TextButton(
                                onPressed: () => _detail(item),
                                child: const Text('Ver detalle'),
                              ),
                            if (item.canEdit &&
                                (module.kind != 'singleton' ||
                                    module.canConfigure))
                              TextButton(
                                onPressed: _editing
                                    ? null
                                    : () => module.kind == 'singleton'
                                          ? _form('configure')
                                          : _form('edit', id: item.id),
                                child: Text(
                                  module.kind == 'singleton'
                                      ? module.configureLabel
                                      : 'Editar',
                                ),
                              ),
                          ],
                        ),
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
          ] else
            const Padding(
              padding: EdgeInsets.only(top: 14),
              child: ClinicCard(
                child: Text(
                  'Usá la acción autorizada. No se consulta el directorio ni su historial.',
                ),
              ),
            ),
        ],
      );
    },
  );
}

class _WorkspaceDetail extends StatefulWidget {
  const _WorkspaceDetail({
    required this.session,
    required this.module,
    required this.id,
    this.patientId,
    this.onSaved,
  });
  final ClinicalSessionController session;
  final ClinicalWorkspaceModule module;
  final String id;
  final String? patientId;
  final VoidCallback? onSaved;
  @override
  State<_WorkspaceDetail> createState() => _WorkspaceDetailState();
}

class _WorkspaceDetailState extends State<_WorkspaceDetail> {
  late final ClinicalScopedRead<ClinicalWorkspaceDetail> _read;
  bool _busy = false;
  String? _error;
  @override
  void initState() {
    super.initState();
    _read = ClinicalScopedRead(
      widget.session,
      () => widget.session.api.workspaceDetail(
        widget.module,
        widget.id,
        patientId: widget.patientId,
      ),
      sourceScoped: widget.module.sourceScoped,
    );
    unawaited(_read.load());
  }

  @override
  void dispose() {
    _read.dispose();
    super.dispose();
  }

  Future<void> _edit(ClinicalWorkspaceAction action) async {
    if (_busy || !_read.current) return;
    final targetId =
        widget.module.kind == 'singleton' && action.action == 'configure'
        ? null
        : widget.id;
    setState(() => _busy = true);
    final generation = widget.session.generation;
    try {
      final saved = await showClinicalForm(
        context,
        session: widget.session,
        resource: ClinicalFormResource.workspace,
        id: targetId,
        workspaceScope: widget.module.scope(
          action: action.action,
          recordId: targetId,
          patientId: widget.patientId,
        ),
      );
      if (saved != null) {
        await _afterWorkspaceSave(
          widget.session,
          widget.module,
          generation,
          widget.onSaved,
        );
      }
      if (mounted && _read.current) await _read.load();
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _file(bool share) async {
    if (_busy ||
        !_read.current ||
        _read.data?.canDocument != true ||
        (share && _read.data?.canShare != true)) {
      return;
    }
    final scope = widget.session.generation;
    ClinicalDownloadedFile? file;
    setState(() {
      _busy = true;
      _error = null;
    });
    try {
      file = await widget.session.api.workspaceDocument(
        widget.module,
        widget.id,
        patientId: widget.patientId,
      );
      if (!mounted || !_read.current || scope != widget.session.generation) {
        return;
      }
      final opened = file;
      await widget.session.runNativeFileInteraction<void>(
        () => share
            ? ClinicalFiles.share(opened.bytes, opened.mime, opened.name)
            : ClinicalFiles.view(opened.bytes, opened.mime, opened.name),
      );
    } catch (error) {
      if (error is ClinicalFailure && error.endsSession) {
        widget.session.invalidate(error);
      } else if (mounted && _read.current) {
        setState(
          () => _error = error is ClinicalFailure
              ? error.message
              : error is ClinicalFileFailure
              ? error.message
              : 'No se pudo abrir el documento.',
        );
      }
    } finally {
      file?.clear();
      if (!share &&
          widget.session.generation == scope &&
          !widget.session.nativeFileInteractionActive) {
        await ClinicalFiles.clear(preserveExports: true);
      }
      if (mounted) setState(() => _busy = false);
    }
  }

  @override
  Widget build(BuildContext context) => AnimatedBuilder(
    animation: _read,
    builder: (context, _) {
      if (!_read.current) return const SizedBox.shrink();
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
                    value?.title ?? widget.module.title,
                    style: const TextStyle(
                      fontSize: 24,
                      fontWeight: FontWeight.w800,
                    ),
                  ),
                ),
                IconButton(
                  tooltip: 'Cerrar detalle',
                  onPressed: () => Navigator.pop(context),
                  icon: const Icon(Icons.close),
                ),
              ],
            ),
            Text(
              widget.session.bootstrap!.company.name,
              style: const TextStyle(color: ClinicColors.muted),
            ),
            ClinicReadFeedback(
              status: ClinicReadStatus(
                loading: _read.loading,
                error: _read.failure?.message,
                onRetry: _read.load,
              ),
            ),
            if (value != null) ...[
              for (final action in value.actions)
                Padding(
                  padding: const EdgeInsets.only(top: 12),
                  child: FilledButton(
                    key: ValueKey('workspace-action-${action.action}'),
                    onPressed: _busy ? null : () => _edit(action),
                    child: Text(action.label),
                  ),
                ),
              for (final section in value.sections)
                Padding(
                  padding: const EdgeInsets.only(top: 12),
                  child: ClinicalReadSectionCard(section: section),
                ),
              if (value.canDocument)
                Padding(
                  padding: const EdgeInsets.only(top: 12),
                  child: OutlinedButton.icon(
                    onPressed: _busy ? null : () => _file(false),
                    icon: const Icon(Icons.picture_as_pdf_outlined),
                    label: const Text('Ver PDF original'),
                  ),
                ),
              if (widget.module.family == 'clinical' &&
                  widget.module.feature == 'expenses' &&
                  widget.session.bootstrap!.capabilities.allows(
                    clinicalDeliveryCapability('expense'),
                  ))
                Padding(
                  padding: const EdgeInsets.only(top: 12),
                  child: OutlinedButton.icon(
                    key: const Key('expense-delivery-options'),
                    onPressed: _busy
                        ? null
                        : () => showClinicalExpenseDelivery(
                            context,
                            session: widget.session,
                            recordId: widget.id,
                          ),
                    icon: const Icon(Icons.send_outlined),
                    label: const Text('Enviar gasto adicional'),
                  ),
                ),
              if (value.canDocument && value.canShare)
                Padding(
                  padding: const EdgeInsets.only(top: 12),
                  child: OutlinedButton.icon(
                    onPressed: _busy ? null : () => _file(true),
                    icon: const Icon(Icons.share_outlined),
                    label: const Text('Compartir documento'),
                  ),
                ),
              if (_error != null)
                Text(
                  _error!,
                  style: const TextStyle(color: ClinicColors.danger),
                ),
              if (_busy)
                const Padding(
                  padding: EdgeInsets.all(16),
                  child: Center(child: CircularProgressIndicator()),
                ),
            ],
          ],
        ),
      );
    },
  );
}
