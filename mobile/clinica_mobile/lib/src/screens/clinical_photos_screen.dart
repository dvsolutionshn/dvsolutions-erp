import 'dart:async';

import 'package:flutter/material.dart';

import '../clinical_api.dart';
import '../clinical_document_models.dart';
import '../clinical_files.dart';
import '../clinical_form_models.dart';
import '../clinical_photo_models.dart';
import '../clinical_record_state.dart';
import '../clinical_save_warning.dart';
import '../clinical_state.dart';
import '../theme.dart';
import '../widgets.dart';
import 'clinical_form_screen.dart';

bool canUploadClinicalPhoto(
  ClinicalSessionController session,
  ClinicalPhotoDescriptor descriptor,
) =>
    session.ready &&
    descriptor.canUpload &&
    descriptor.scope.photo &&
    session.bootstrap!.capabilities.allows(
      'workspace_${descriptor.scope.family}_${descriptor.scope.feature}',
    );

bool canOpenClinicalPhotos(
  ClinicalSessionController session,
  ClinicalPhotoDescriptor descriptor,
) =>
    session.ready &&
    descriptor.scope.photo &&
    (descriptor.canRead || canUploadClinicalPhoto(session, descriptor));

Future<void> showClinicalPhotos(
  BuildContext context, {
  required ClinicalSessionController session,
  required ClinicalPhotoDescriptor descriptor,
  VoidCallback? onSaved,
}) async {
  if (!canOpenClinicalPhotos(session, descriptor)) return;
  await showModalBottomSheet<void>(
    context: context,
    isScrollControlled: true,
    useSafeArea: true,
    isDismissible: false,
    enableDrag: false,
    builder: (_) => ClinicalPhotosScreen(
      session: session,
      descriptor: descriptor,
      onSaved: onSaved,
    ),
  );
}

/// Metadata stays in the scoped read controller; bytes go only to the existing
/// private OS bridge. No Flutter image cache, URL launcher or background fetch.
class ClinicalPhotosScreen extends StatefulWidget {
  const ClinicalPhotosScreen({
    super.key,
    required this.session,
    required this.descriptor,
    this.onSaved,
  });
  final ClinicalSessionController session;
  final ClinicalPhotoDescriptor descriptor;
  final VoidCallback? onSaved;
  @override
  State<ClinicalPhotosScreen> createState() => _ClinicalPhotosState();
}

class _ClinicalPhotosState extends State<ClinicalPhotosScreen> {
  late final ClinicalScopedRead<ClinicalPhotoPage> _read;
  int _page = 1;
  bool _editorOpen = false, _fileBusy = false;
  String? _fileError;
  @override
  void initState() {
    super.initState();
    _read = ClinicalScopedRead(
      widget.session,
      () => widget.session.api.photos(widget.descriptor.scope, page: _page),
      sourceScoped: widget.descriptor.scope.sourceScoped,
    );
    if (widget.descriptor.canRead) unawaited(_read.load());
  }

  @override
  void dispose() {
    _read.dispose();
    super.dispose();
  }

  Future<void> _edit() async {
    if (_editorOpen ||
        _fileBusy ||
        !_read.current ||
        !canUploadClinicalPhoto(widget.session, widget.descriptor) ||
        _read.data?.canUpload == false) {
      return;
    }
    if (widget.session.saveWarning?.resource ==
        ClinicalFormResource.workspace) {
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(
          content: Text('Primero revisá el guardado anterior de gestión.'),
        ),
      );
      return;
    }
    setState(() => _editorOpen = true);
    try {
      final scope = widget.descriptor.scope;
      final saved = await showClinicalForm(
        context,
        session: widget.session,
        resource: ClinicalFormResource.workspace,
        id: scope.recordId,
        workspaceScope: scope,
      );
      if (!mounted || !_read.current) return;
      if (saved != null) {
        widget.onSaved?.call();
        _page = 1;
      }
      if (widget.descriptor.canRead) await _read.load();
    } finally {
      if (mounted) setState(() => _editorOpen = false);
    }
  }

  Future<void> _file(ClinicalPhotoFile file) async {
    final page = _read.data;
    if (_fileBusy ||
        _editorOpen ||
        !_read.current ||
        page == null ||
        !page.items.contains(file) ||
        !file.available ||
        file.tooLarge ||
        !file.canView ||
        file.canShare) {
      return;
    }
    setState(() {
      _fileBusy = true;
      _fileError = null;
    });
    ClinicalDownloadedFile? downloaded;
    final generation = widget.session.generation;
    try {
      downloaded = await widget.session.api.photoFile(
        widget.descriptor.scope,
        file,
      );
      if (!mounted || !_read.current || !identical(page, _read.data)) return;
      final value = downloaded;
      await widget.session.runNativeFileInteraction<void>(
        () => ClinicalFiles.view(value.bytes, value.mime, value.name),
      );
    } catch (error) {
      if (error is ClinicalFailure && error.endsSession) {
        widget.session.invalidate(error);
      } else if (error is ClinicalFailure && error.code.startsWith('source_')) {
        widget.session.invalidateSource(error);
      } else if (mounted && _read.current) {
        setState(
          () => _fileError = error is ClinicalFailure
              ? error.message
              : error is ClinicalFileFailure
              ? error.message
              : 'No se pudo abrir la foto. El original se conserva.',
        );
      }
    } finally {
      downloaded?.clear();
      if (widget.session.generation == generation &&
          !widget.session.nativeFileInteractionActive) {
        await ClinicalFiles.clear(preserveExports: true);
      }
      if (mounted) setState(() => _fileBusy = false);
    }
  }

  void _selectPage(int page) {
    if (!_read.current || _fileBusy || _editorOpen) return;
    _page = page;
    _fileError = null;
    unawaited(_read.load());
  }

  @override
  Widget build(BuildContext context) => AnimatedBuilder(
    animation: _read,
    builder: (context, _) {
      final data = _read.data, scope = widget.descriptor.scope;
      final upload =
          canUploadClinicalPhoto(widget.session, widget.descriptor) &&
          data?.canUpload != false;
      return PopScope<void>(
        canPop: !_fileBusy && !_editorOpen,
        child: FractionallySizedBox(
          heightFactor: .94,
          child: Scaffold(
            backgroundColor: ClinicColors.background,
            appBar: AppBar(
              automaticallyImplyLeading: false,
              title: Text(
                _read.current
                    ? (data?.label ?? widget.descriptor.label)
                    : 'Fotos',
              ),
              actions: [
                IconButton(
                  key: const Key('native-photos-close'),
                  onPressed: _fileBusy || _editorOpen
                      ? null
                      : () => Navigator.pop(context),
                  tooltip: 'Cerrar fotos',
                  icon: const Icon(Icons.close),
                ),
              ],
            ),
            body: SafeArea(
              top: false,
              child: !_read.current
                  ? const Padding(
                      padding: EdgeInsets.all(22),
                      child: Text(
                        'El acceso cambió o la app pasó a segundo plano. Las fotos y los datos locales se quitaron de esta pantalla. Cerrá y consultá nuevamente.',
                      ),
                    )
                  : ListView(
                      padding: const EdgeInsets.all(16),
                      children: [
                        ClinicalSaveWarningBanner(session: widget.session),
                        ClinicCard(
                          child: Text(
                            scope.feature == 'appointment_photos'
                                ? 'Las fotos pertenecen a esta cirugía de la agenda autorizada. Añadir una imagen no reemplaza las anteriores.'
                                : 'Sólo se modifica la foto de este registro. El archivo anterior se conserva; no se cambian otros datos.',
                          ),
                        ),
                        const SizedBox(height: 12),
                        if (widget.descriptor.canRead)
                          ClinicReadFeedback(
                            status: ClinicReadStatus(
                              loading: _read.loading,
                              error: _read.failure?.message,
                              onRetry: _read.load,
                            ),
                          ),
                        if (data != null) ...[
                          if (data.unsupportedCount > 0)
                            Padding(
                              padding: const EdgeInsets.only(bottom: 12),
                              child: ClinicCard(
                                key: const Key('native-photos-unsupported'),
                                child: Text(
                                  '${data.unsupportedCount} archivo(s) anterior(es) de otros formatos se conservan. No se abren desde esta pantalla; no se habilita acceso a videos ni a otros archivos.',
                                ),
                              ),
                            ),
                          if (data.items.isEmpty)
                            const ClinicCard(
                              child: Text('No hay fotos en esta selección.'),
                            ),
                          for (
                            var index = 0;
                            index < data.items.length;
                            index++
                          )
                            Padding(
                              padding: const EdgeInsets.only(bottom: 12),
                              child: ClinicCard(
                                key: ValueKey(
                                  'native-photo-${data.items[index].photoId ?? 'single'}',
                                ),
                                child: Column(
                                  crossAxisAlignment:
                                      CrossAxisAlignment.stretch,
                                  children: [
                                    Text(
                                      scope.feature == 'appointment_photos'
                                          ? 'Foto ${(_page - 1) * 25 + index + 1}'
                                          : 'Foto actual',
                                      style: const TextStyle(
                                        fontWeight: FontWeight.w800,
                                      ),
                                    ),
                                    Text(data.items[index].mime),
                                    if (!data.items[index].available)
                                      const Text(
                                        'El archivo no está disponible. Su referencia se conserva.',
                                      ),
                                    if (data.items[index].tooLarge)
                                      const Text(
                                        'La foto supera el límite de lectura de esta pantalla. El original se conserva.',
                                      ),
                                    Wrap(
                                      spacing: 8,
                                      runSpacing: 8,
                                      children: [
                                        if (data.items[index].available &&
                                            !data.items[index].tooLarge &&
                                            data.items[index].canView)
                                          OutlinedButton.icon(
                                            key: ValueKey(
                                              'native-photo-view-${data.items[index].photoId ?? 'single'}',
                                            ),
                                            onPressed: _fileBusy || _editorOpen
                                                ? null
                                                : () =>
                                                      _file(data.items[index]),
                                            icon: const Icon(
                                              Icons.visibility_outlined,
                                            ),
                                            label: const Text('Ver foto'),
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
                              onPrevious:
                                  data.page > 1 && !_fileBusy && !_editorOpen
                                  ? () => _selectPage(data.page - 1)
                                  : null,
                              onNext:
                                  data.nextPage != null &&
                                      !_fileBusy &&
                                      !_editorOpen
                                  ? () => _selectPage(data.nextPage!)
                                  : null,
                            ),
                          ),
                        ],
                        if (_fileBusy)
                          const Center(child: CircularProgressIndicator()),
                        if (_fileError != null)
                          Text(
                            _fileError!,
                            style: const TextStyle(color: ClinicColors.danger),
                          ),
                        if (upload) ...[
                          const SizedBox(height: 14),
                          FilledButton.icon(
                            key: const Key('native-photo-upload'),
                            onPressed: _fileBusy || _editorOpen ? null : _edit,
                            icon: const Icon(
                              Icons.add_photo_alternate_outlined,
                            ),
                            label: Text(
                              scope.feature == 'appointment_photos'
                                  ? 'Añadir foto'
                                  : 'Cambiar foto',
                            ),
                          ),
                        ],
                        const SizedBox(height: 16),
                        const Text(
                          'La imagen se abre sólo mediante el visor privado del dispositivo. No se descarga ni se comparte automáticamente, y no se guarda en la galería desde esta pantalla.',
                          style: TextStyle(
                            color: ClinicColors.muted,
                            fontSize: 12,
                            height: 1.5,
                          ),
                        ),
                      ],
                    ),
            ),
          ),
        ),
      );
    },
  );
}
