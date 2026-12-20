import 'dart:async';

import 'package:flutter/material.dart';

import '../clinical_api.dart';
import '../clinical_document_models.dart';
import '../clinical_files.dart';
import '../clinical_form_models.dart';
import '../clinical_record_state.dart';
import '../clinical_save_warning.dart';
import '../clinical_state.dart';
import '../theme.dart';
import '../widgets.dart';
import 'clinical_form_screen.dart';
import 'clinical_delivery_composer_screen.dart';
import 'clinical_delivery_history.dart';
import 'clinical_record_screen.dart';
import 'patients_screen.dart';
import '../models.dart';

enum ClinicalDocumentsSection { recipes, documents, manuals }

Future<String?> chooseClinicalDocumentPatient(
  BuildContext context, {
  required ClinicalSessionController session,
  required ClinicalDocumentsSection section,
}) => showModalBottomSheet<String>(
  context: context,
  isScrollControlled: true,
  useSafeArea: true,
  builder: (context) =>
      _DocumentPatientPicker(session: session, section: section),
);

class _DocumentPatientPicker extends StatefulWidget {
  const _DocumentPatientPicker({required this.session, required this.section});
  final ClinicalSessionController session;
  final ClinicalDocumentsSection section;
  @override
  State<_DocumentPatientPicker> createState() => _DocumentPatientPickerState();
}

class _DocumentPatientPickerState extends State<_DocumentPatientPicker> {
  late final ClinicalReadController<PatientSummary> _patients;
  late final int _scope;
  @override
  void initState() {
    super.initState();
    _scope = widget.session.generation;
    _patients = ClinicalReadController(
      widget.session,
      (query, date, period, page) =>
          widget.session.api.patients(query: query, page: page),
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
        canChoosePatient: (patient) =>
            widget.section == ClinicalDocumentsSection.recipes
            ? patient.canViewRecipes
            : patient.canViewDocuments,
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

Future<void> showClinicalDocuments(
  BuildContext context, {
  required ClinicalSessionController session,
  required String patientId,
  required ClinicalDocumentsSection section,
}) => showModalBottomSheet<void>(
  context: context,
  isScrollControlled: true,
  useSafeArea: true,
  builder: (context) => ClinicalDocumentsScreen(
    session: session,
    patientId: patientId,
    section: section,
  ),
);

class ClinicalDocumentsScreen extends StatefulWidget {
  const ClinicalDocumentsScreen({
    super.key,
    required this.session,
    required this.patientId,
    required this.section,
  });
  final ClinicalSessionController session;
  final String patientId;
  final ClinicalDocumentsSection section;
  @override
  State<ClinicalDocumentsScreen> createState() =>
      _ClinicalDocumentsScreenState();
}

class _ClinicalDocumentsScreenState extends State<ClinicalDocumentsScreen> {
  late final ClinicalScopedRead<ClinicalDocumentListing> _read;
  late final ClinicalScopedRead<ClinicalDocumentCreationCatalog> _catalog;
  int _page = 1;
  String _kind = 'examen', _category = '';
  bool _editorOpen = false;
  bool get _recipes => widget.section == ClinicalDocumentsSection.recipes;
  bool get _manuals => widget.section == ClinicalDocumentsSection.manuals;
  String get _title => _recipes
      ? 'Recetas'
      : _manuals
      ? 'Manuales PDF'
      : 'Exámenes y documentos';
  bool get _canRead {
    final caps = widget.session.bootstrap?.capabilities;
    return _recipes
        ? caps?.recipesRead == true
        : _manuals
        ? caps?.manualsRead == true
        : caps?.documentsRead == true;
  }

  bool get _canCreate {
    final caps = widget.session.bootstrap?.capabilities;
    return _recipes
        ? caps?.recipeCreate == true
        : !_manuals && caps?.documentCreate == true;
  }

  bool get _canSend =>
      widget.session.bootstrap?.capabilities.allows(
            'clinical_delivery_${_recipes ? 'recipe' : 'manuals'}',
          ) ==
          true &&
      (_recipes || _manuals);

  @override
  void initState() {
    super.initState();
    _catalog = ClinicalScopedRead(
      widget.session,
      () => widget.session.api.documentCreationCatalog(widget.patientId),
    );
    _read = ClinicalScopedRead(
      widget.session,
      () => _recipes
          ? widget.session.api.recipes(widget.patientId, page: _page)
          : _manuals
          ? widget.session.api.manuals(page: _page)
          : widget.session.api.documents(
              widget.patientId,
              kind: _kind,
              category: _category,
              page: _page,
            ),
    );
    if (_canRead) unawaited(_read.load());
  }

  @override
  void dispose() {
    _read.dispose();
    _catalog.dispose();
    super.dispose();
  }

  Future<void> _create() async {
    if (_editorOpen || !_read.current || !_canCreate) return;
    setState(() => _editorOpen = true);
    try {
      await _createScoped();
    } finally {
      if (mounted) setState(() => _editorOpen = false);
    }
  }

  Future<void> _createScoped() async {
    final resource = _recipes
        ? ClinicalFormResource.recipe
        : ClinicalFormResource.document;
    if (widget.session.saveWarning?.resource == resource) {
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(
          content: Text(
            'Revisá y reconocé el guardado anterior antes de crear otro registro.',
          ),
        ),
      );
      return;
    }
    var kind = _kind, category = _category;
    if (!_recipes) {
      if (_read.data == null) {
        await _catalog.load();
        if (!mounted || !_catalog.current || _catalog.data?.canCreate != true) {
          return;
        }
      }
      final options =
          (_read.data?.kinds ?? _catalog.data?.kinds)
              ?.where((item) => item.canCreate)
              .toList() ??
          const [];
      if (options.isEmpty) return;
      final selected = await showModalBottomSheet<ClinicalDocumentKind>(
        context: context,
        useSafeArea: true,
        builder: (context) => ListView(
          shrinkWrap: true,
          children: [
            const ListTile(title: Text('Registrar documento')),
            for (final item in options)
              ListTile(
                title: Text(item.label),
                onTap: () => Navigator.pop(context, item),
              ),
          ],
        ),
      );
      if (selected == null || !mounted || !_read.current) return;
      kind = selected.key;
      category = '';
      if (kind == 'documento') {
        final selectedCategory = await showModalBottomSheet<ClinicalFormChoice>(
          context: context,
          useSafeArea: true,
          builder: (context) => ListView(
            shrinkWrap: true,
            children: [
              const ListTile(title: Text('Tipo de documento')),
              for (final item
                  in _read.data?.categories ??
                      _catalog.data?.categories ??
                      const <ClinicalFormChoice>[])
                ListTile(
                  title: Text(item.label),
                  onTap: () => Navigator.pop(context, item),
                ),
            ],
          ),
        );
        if (selectedCategory == null || !mounted || !_read.current) return;
        category = selectedCategory.value;
      }
    }
    final result = await showClinicalForm(
      context,
      session: widget.session,
      resource: resource,
      patientId: widget.patientId,
      documentKind: _recipes ? null : kind,
      documentCategory: _recipes ? null : category,
    );
    if (!mounted || !_read.current) return;
    if (result != null && _canRead) {
      _page = 1;
      await _read.load();
    }
    if (result != null && mounted && _read.current && _recipes && _canSend) {
      await showClinicalSavedDeliveryActions(
        context,
        session: widget.session,
        kind: 'recipe',
        recordId: result,
        patientId: widget.patientId,
      );
    }
  }

  Future<void> _detail(ClinicalDocumentSummary item) =>
      showModalBottomSheet<void>(
        context: context,
        isScrollControlled: true,
        useSafeArea: true,
        showDragHandle: true,
        builder: (context) => _ClinicalDocumentDetailSheet(
          session: widget.session,
          patientId: widget.patientId,
          id: item.id,
          kind: item.kind ?? '',
          section: widget.section,
        ),
      );
  @override
  Widget build(BuildContext context) => AnimatedBuilder(
    animation: Listenable.merge([_read, _catalog, widget.session]),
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
                  data?.patientName ?? _catalog.data?.patientName ?? _title,
                  style: const TextStyle(
                    color: Colors.white,
                    fontSize: 23,
                    fontWeight: FontWeight.w800,
                  ),
                ),
                const SizedBox(height: 8),
                const Text(
                  'Acceso según los permisos actuales de esta empresa.',
                  style: TextStyle(color: Colors.white70, height: 1.5),
                ),
              ],
            ),
          ),
          if (widget.session.saveWarning != null)
            ClinicalSaveWarningBanner(session: widget.session),
          if (_canSend)
            Padding(
              padding: const EdgeInsets.symmetric(vertical: 12),
              child: OutlinedButton.icon(
                key: const Key('open-clinical-document-delivery'),
                onPressed: _editorOpen
                    ? null
                    : () => showClinicalDeliveryComposer(
                        context,
                        session: widget.session,
                        kind: _recipes ? 'recipe' : 'manuals',
                        patientId: widget.patientId.isEmpty
                            ? null
                            : widget.patientId,
                      ),
                icon: const Icon(Icons.send_outlined),
                label: Text(_recipes ? 'Enviar receta' : 'Compartir manuales'),
              ),
            ),
          if (_manuals &&
              widget.session.bootstrap!.capabilities.allows(
                'clinical_delivery_manuals_history',
              ))
            ClinicalDeliveryHistoryPanel(
              session: widget.session,
              patientId: widget.patientId.isEmpty ? null : widget.patientId,
            ),
          if (_canCreate)
            Padding(
              padding: const EdgeInsets.symmetric(vertical: 14),
              child: FilledButton.icon(
                key: const Key('create-native-clinical-document'),
                onPressed: _editorOpen ? null : _create,
                icon: const Icon(Icons.add),
                label: Text(_recipes ? 'Crear receta' : 'Registrar documento'),
              ),
            ),
          if (!_recipes && !_manuals && data != null) ...[
            const SizedBox(height: 12),
            SingleChildScrollView(
              scrollDirection: Axis.horizontal,
              child: Row(
                children: [
                  for (final kind in data.kinds)
                    Padding(
                      padding: const EdgeInsets.only(right: 8),
                      child: ChoiceChip(
                        label: Text(kind.label),
                        selected: _kind == kind.key,
                        onSelected: (_) {
                          setState(() {
                            _kind = kind.key;
                            _category = '';
                            _page = 1;
                          });
                          unawaited(_read.load());
                        },
                      ),
                    ),
                ],
              ),
            ),
            if (_kind == 'documento')
              Padding(
                padding: const EdgeInsets.only(top: 12),
                child: DropdownButtonFormField<String>(
                  key: ValueKey('docs-category-$_kind-$_category'),
                  initialValue: _category.isEmpty ? null : _category,
                  isExpanded: true,
                  decoration: const InputDecoration(labelText: 'Categoría'),
                  items: [
                    for (final c in data.categories)
                      DropdownMenuItem(value: c.value, child: Text(c.label)),
                  ],
                  onChanged: (value) {
                    if (value != null) {
                      setState(() {
                        _category = value;
                        _page = 1;
                      });
                      unawaited(_read.load());
                    }
                  },
                ),
              ),
          ],
          const SizedBox(height: 14),
          if (_catalog.loading || _catalog.failure != null)
            ClinicReadFeedback(
              status: ClinicReadStatus(
                loading: _catalog.loading,
                error: _catalog.failure?.message,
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
                'La consulta del historial no está autorizada para tu usuario. El registro disponible respeta tus permisos.',
              ),
            ),
          if (data != null) ...[
            if (data.items.isEmpty)
              const ClinicCard(
                child: Text('No hay documentos en esta selección.'),
              ),
            for (final item in data.items)
              Padding(
                padding: const EdgeInsets.only(bottom: 12),
                child: ClinicCard(
                  child: ListTile(
                    contentPadding: EdgeInsets.zero,
                    leading: Icon(
                      _recipes
                          ? Icons.medication_outlined
                          : Icons.description_outlined,
                      color: ClinicColors.navy2,
                    ),
                    title: Text(
                      item.title,
                      style: const TextStyle(fontWeight: FontWeight.w800),
                    ),
                    subtitle: item.date == null ? null : Text(item.date!),
                    trailing: const Icon(Icons.chevron_right),
                    onTap: () => _detail(item),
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
                onNext: data.nextPage != null
                    ? () {
                        _page = data.nextPage!;
                        unawaited(_read.load());
                      }
                    : null,
              ),
            ),
          ],
        ],
      );
    },
  );
}

class _ClinicalDocumentDetailSheet extends StatefulWidget {
  const _ClinicalDocumentDetailSheet({
    required this.session,
    required this.patientId,
    required this.id,
    required this.kind,
    required this.section,
  });
  final ClinicalSessionController session;
  final String patientId, id, kind;
  final ClinicalDocumentsSection section;
  @override
  State<_ClinicalDocumentDetailSheet> createState() =>
      _ClinicalDocumentDetailState();
}

class _ClinicalDocumentDetailState extends State<_ClinicalDocumentDetailSheet> {
  late final ClinicalScopedRead<ClinicalDocumentDetail> _read;
  bool _fileBusy = false;
  String? _fileError;
  @override
  void initState() {
    super.initState();
    _read = ClinicalScopedRead(
      widget.session,
      () => widget.section == ClinicalDocumentsSection.recipes
          ? widget.session.api.recipe(widget.patientId, widget.id)
          : widget.section == ClinicalDocumentsSection.manuals
          ? widget.session.api.manual(widget.id)
          : widget.session.api.document(
              widget.patientId,
              widget.kind,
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

  Future<void> _file(bool share, [ClinicalFileDescriptor? descriptor]) async {
    if (_fileBusy || !_read.current) return;
    final detail = _read.data;
    if (detail == null ||
        (descriptor == null
            ? share
                  ? !detail.summary.canShareFile
                  : !detail.summary.canViewFile
            : share
            ? !descriptor.canShare
            : !descriptor.canView)) {
      return;
    }
    final scope = widget.session.generation;
    setState(() {
      _fileBusy = true;
      _fileError = null;
    });
    ClinicalDownloadedFile? downloaded;
    try {
      downloaded = widget.section == ClinicalDocumentsSection.recipes
          ? await widget.session.api.recipePdf(widget.patientId, widget.id)
          : widget.section == ClinicalDocumentsSection.manuals
          ? await widget.session.api.manualFile(widget.id)
          : await widget.session.api.documentFile(
              widget.patientId,
              widget.kind,
              widget.id,
              descriptor!,
            );
      if (!mounted || !_read.current || scope != widget.session.generation) {
        return;
      }
      final file = downloaded;
      await widget.session.runNativeFileInteraction<void>(
        () => share
            ? ClinicalFiles.share(file.bytes, file.mime, file.name)
            : ClinicalFiles.view(file.bytes, file.mime, file.name),
      );
    } catch (error) {
      if (error is ClinicalFailure && error.endsSession) {
        widget.session.invalidate(error);
      } else if (mounted && _read.current) {
        setState(
          () => _fileError = error is ClinicalFailure
              ? error.message
              : error is ClinicalFileFailure
              ? error.message
              : 'No se pudo abrir el archivo.',
        );
      }
    } finally {
      downloaded?.clear();
      if (!share &&
          widget.session.generation == scope &&
          !widget.session.nativeFileInteractionActive) {
        await ClinicalFiles.clear(preserveExports: true);
      }
      if (mounted) setState(() => _fileBusy = false);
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
                    value?.summary.title ?? 'Documento clínico',
                    style: const TextStyle(
                      fontSize: 24,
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
            ClinicReadFeedback(
              status: ClinicReadStatus(
                loading: _read.loading,
                error: _read.failure?.message,
                onRetry: _read.load,
              ),
            ),
            if (value != null) ...[
              for (final section in value.sections)
                Padding(
                  padding: const EdgeInsets.only(bottom: 14),
                  child: ClinicalReadSectionCard(section: section),
                ),
              if (widget.section == ClinicalDocumentsSection.recipes)
                _fileButtons(
                  canView: value.summary.canViewFile,
                  canShare: value.summary.canShareFile,
                ),
              if (widget.section == ClinicalDocumentsSection.recipes &&
                  widget.session.bootstrap!.capabilities.allows(
                    'clinical_delivery_recipe',
                  ))
                Padding(
                  padding: const EdgeInsets.only(top: 12),
                  child: OutlinedButton.icon(
                    key: const Key('recipe-delivery-options'),
                    onPressed: _fileBusy
                        ? null
                        : () => showClinicalDeliveryComposer(
                            context,
                            session: widget.session,
                            kind: 'recipe',
                            patientId: widget.patientId,
                            recordId: widget.id,
                          ),
                    icon: const Icon(Icons.send_outlined),
                    label: const Text('Enviar receta'),
                  ),
                ),
              for (final file in value.summary.files)
                ClinicCard(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.stretch,
                    children: [
                      Text(
                        file.part == 'imagen'
                            ? 'Imagen'
                            : file.part == 'video'
                            ? 'Video'
                            : 'Archivo',
                        style: const TextStyle(
                          fontWeight: FontWeight.w800,
                          fontSize: 18,
                        ),
                      ),
                      if (file.tooLarge)
                        const Text(
                          'El archivo se conserva completo, pero supera el límite de lectura de la app (32 MiB).',
                        ),
                      if (!file.available) const Text('Archivo no disponible.'),
                      _fileButtons(
                        canView:
                            file.canView && file.available && !file.tooLarge,
                        canShare:
                            file.canShare && file.available && !file.tooLarge,
                        descriptor: file,
                      ),
                    ],
                  ),
                ),
            ],
            if (_fileBusy) const Center(child: CircularProgressIndicator()),
            if (_fileError != null)
              Text(
                _fileError!,
                style: const TextStyle(color: ClinicColors.danger),
              ),
            const SizedBox(height: 14),
            const Text(
              'Compartir abre el selector del sistema. No se envía nada automáticamente.',
              style: TextStyle(
                color: ClinicColors.muted,
                fontSize: 12,
                height: 1.5,
              ),
            ),
          ],
        ),
      );
    },
  );
  Widget _fileButtons({
    required bool canView,
    required bool canShare,
    ClinicalFileDescriptor? descriptor,
  }) => Wrap(
    spacing: 12,
    children: [
      if (canView)
        OutlinedButton.icon(
          onPressed: _fileBusy ? null : () => _file(false, descriptor),
          icon: const Icon(Icons.picture_as_pdf_outlined),
          label: const Text('Ver archivo'),
        ),
      if (canShare)
        OutlinedButton.icon(
          onPressed: _fileBusy ? null : () => _file(true, descriptor),
          icon: const Icon(Icons.ios_share),
          label: const Text('Compartir'),
        ),
    ],
  );
}
