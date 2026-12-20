import 'dart:async';

import 'package:flutter/material.dart';

import '../clinical_api.dart';
import '../clinical_files.dart';
import '../clinical_form_models.dart';
import '../clinical_form_state.dart';
import '../clinical_state.dart';
import '../theme.dart';
import '../widgets.dart';

class ClinicalRecipeFields extends StatefulWidget {
  const ClinicalRecipeFields({super.key, required this.controller});
  final ClinicalFormController controller;
  @override
  State<ClinicalRecipeFields> createState() => _ClinicalRecipeFieldsState();
}

class _ClinicalRecipeFieldsState extends State<ClinicalRecipeFields> {
  bool _busy = false;
  bool _loadingTemplate = false;
  String? _error;
  final _manualLabels = <String, String>{};
  ClinicalFormController get _state => widget.controller;
  List<ClinicalMedicationLine> get _lines =>
      (_state.values['medications'] as List<ClinicalMedicationLine>?) ??
      const [];
  Future<void> _line([int? index]) async {
    if (_busy ||
        !_state.editable ||
        (index == null &&
            _lines.length >= _state.definition!.recipe!.maxMedications)) {
      return;
    }
    final value = await showModalBottomSheet<ClinicalMedicationLine>(
      context: context,
      isScrollControlled: true,
      isDismissible: false,
      enableDrag: false,
      useSafeArea: true,
      builder: (context) => _MedicationEditor(
        controller: _state,
        line: index == null ? null : _lines[index],
      ),
    );
    if (value != null && mounted && _state.current && _state.editable) {
      final items = [..._lines];
      if (index == null) {
        items.add(value);
      } else {
        items[index] = value;
      }
      _state.change(
        'medications',
        List<ClinicalMedicationLine>.unmodifiable(items),
      );
    }
  }

  Future<void> _template() async {
    if (_busy || !_state.editable) return;
    setState(() => _busy = true);
    try {
      final option = await _recipeOption(
        context,
        _state,
        'plantilla',
        'Elegir plantilla',
      );
      if (option == null || !mounted || !_state.current) return;
      setState(() => _loadingTemplate = true);
      final template = await _state.session.api.recipeTemplate(
        _state.patientId!,
        option.id,
      );
      if (!mounted || !_state.current) return;
      setState(() => _loadingTemplate = false);
      final approved = await showDialog<bool>(
        context: context,
        builder: (context) => AlertDialog(
          title: Text('Aplicar ${template.title}'),
          content: SingleChildScrollView(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              mainAxisSize: MainAxisSize.min,
              children: [
                Text(
                  'Se añadirán ${template.medications.length} medicamentos y los textos de la plantilla. No se reemplazan las líneas ni los textos que ya escribiste.',
                ),
                if (template.diagnosis.isNotEmpty)
                  Text('\nDiagnóstico: ${template.diagnosis}'),
                if (template.instructions.isNotEmpty)
                  Text('\nIndicaciones: ${template.instructions}'),
                if (template.notes.isNotEmpty)
                  Text('\nObservaciones: ${template.notes}'),
              ],
            ),
          ),
          actions: [
            TextButton(
              onPressed: () => Navigator.pop(context, false),
              child: const Text('Cancelar'),
            ),
            FilledButton(
              onPressed: () => Navigator.pop(context, true),
              child: const Text('Añadir a la receta'),
            ),
          ],
        ),
      );
      if (approved != true || !mounted || !_state.editable) return;
      _state.change(
        'medications',
        List<ClinicalMedicationLine>.unmodifiable([
          ..._lines,
          ...template.medications,
        ]),
      );
      for (final entry in {
        'diagnostico': template.diagnosis,
        'indicaciones': template.instructions,
        'observaciones': template.notes,
      }.entries) {
        if (entry.value.isNotEmpty) {
          final previous = '${_state.values[entry.key] ?? ''}';
          _state.change(
            entry.key,
            previous.isEmpty ? entry.value : '$previous\n${entry.value}',
          );
        }
      }
    } catch (error) {
      if (mounted && _state.current) {
        setState(
          () => _error = error is ClinicalFailure
              ? error.message
              : 'No se pudo cargar la plantilla.',
        );
        if (error is ClinicalFailure && error.endsSession) {
          _state.session.invalidate(error);
        }
      }
    } finally {
      if (mounted) {
        setState(() {
          _busy = false;
          _loadingTemplate = false;
        });
      }
    }
  }

  Future<void> _manual() async {
    final option = await _recipeOption(
      context,
      _state,
      'manual',
      'Adjuntar manual',
    );
    if (option == null || !mounted || !_state.editable) return;
    final ids = List<String>.from(
      _state.values['manuales'] as List<String>? ?? const [],
    );
    if (!ids.contains(option.id)) ids.add(option.id);
    _manualLabels[option.id] = option.label;
    _state.change('manuales', List<String>.unmodifiable(ids));
  }

  @override
  Widget build(BuildContext context) => ClinicCard(
    child: Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        const Text(
          'Medicamentos',
          style: TextStyle(fontSize: 19, fontWeight: FontWeight.w800),
        ),
        const SizedBox(height: 8),
        const Text(
          'Usá el catálogo autorizado o escribí un medicamento manual. Revisá las indicaciones antes de guardar.',
          style: TextStyle(color: ClinicColors.muted, height: 1.5),
        ),
        for (var i = 0; i < _lines.length; i++)
          Padding(
            padding: const EdgeInsets.only(top: 12),
            child: Card(
              child: Padding(
                padding: const EdgeInsets.all(12),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.stretch,
                  children: [
                    Text(
                      _lines[i].name.isEmpty
                          ? _lines[i].manual
                          : _lines[i].name,
                      style: const TextStyle(fontWeight: FontWeight.w800),
                    ),
                    if (_lines[i].quantity.isNotEmpty)
                      Text('Cantidad: ${_lines[i].quantity}'),
                    if (_lines[i].instructions.isNotEmpty)
                      Text(_lines[i].instructions),
                    if (_lines[i].notes.isNotEmpty) Text(_lines[i].notes),
                    Wrap(
                      children: [
                        TextButton(
                          onPressed: _state.editable ? () => _line(i) : null,
                          child: const Text('Editar'),
                        ),
                        TextButton(
                          onPressed: _state.editable
                              ? () {
                                  final value = [..._lines]..removeAt(i);
                                  _state.change(
                                    'medications',
                                    List<ClinicalMedicationLine>.unmodifiable(
                                      value,
                                    ),
                                  );
                                }
                              : null,
                          child: const Text('Quitar'),
                        ),
                      ],
                    ),
                  ],
                ),
              ),
            ),
          ),
        for (final error
            in _state.fieldErrors['medications'] ?? const <String>[])
          Text(error, style: const TextStyle(color: ClinicColors.danger)),
        const SizedBox(height: 12),
        Wrap(
          spacing: 10,
          children: [
            OutlinedButton.icon(
              key: const Key('add-native-medication'),
              onPressed:
                  _state.editable &&
                      !_busy &&
                      _lines.length < _state.definition!.recipe!.maxMedications
                  ? () => _line()
                  : null,
              icon: const Icon(Icons.add),
              label: const Text('Agregar medicamento'),
            ),
            if (_state.workspaceScope?.recipeTemplate != true)
              OutlinedButton.icon(
                onPressed: _state.editable && !_busy ? _template : null,
                icon: const Icon(Icons.playlist_add),
                label: const Text('Aplicar plantilla'),
              ),
          ],
        ),
        if (_state.workspaceScope?.recipeTemplate != true &&
            _state.session.bootstrap?.capabilities.manualsRead == true) ...[
          const Divider(height: 28),
          const Text(
            'Manuales opcionales',
            style: TextStyle(fontWeight: FontWeight.w800),
          ),
          Wrap(
            spacing: 8,
            children: [
              for (final id
                  in _state.values['manuales'] as List<String>? ?? const [])
                InputChip(
                  label: Text(_manualLabels[id] ?? 'Manual seleccionado'),
                  onDeleted: _state.editable
                      ? () {
                          final ids = List<String>.from(
                            _state.values['manuales'] as List<String>,
                          )..remove(id);
                          _state.change(
                            'manuales',
                            List<String>.unmodifiable(ids),
                          );
                        }
                      : null,
                ),
            ],
          ),
          OutlinedButton.icon(
            onPressed: _state.editable ? _manual : null,
            icon: const Icon(Icons.attach_file),
            label: const Text('Adjuntar manual'),
          ),
        ],
        if (_loadingTemplate) const LinearProgressIndicator(),
        if (_error != null)
          Text(_error!, style: const TextStyle(color: ClinicColors.danger)),
      ],
    ),
  );
}

Future<ClinicalRelationOption?> _recipeOption(
  BuildContext context,
  ClinicalFormController controller,
  String field,
  String title,
) => showModalBottomSheet<ClinicalRelationOption>(
  context: context,
  isScrollControlled: true,
  useSafeArea: true,
  builder: (context) =>
      _RecipeOptionPicker(controller: controller, field: field, title: title),
);

class _RecipeOptionPicker extends StatefulWidget {
  const _RecipeOptionPicker({
    required this.controller,
    required this.field,
    required this.title,
  });
  final ClinicalFormController controller;
  final String field, title;
  @override
  State<_RecipeOptionPicker> createState() => _RecipeOptionState();
}

class _RecipeOptionState extends State<_RecipeOptionPicker> {
  late final ClinicalReadController<ClinicalRelationOption> _read;
  final _search = TextEditingController();
  @override
  void initState() {
    super.initState();
    final c = widget.controller;
    _read = ClinicalReadController(
      c.session,
      (query, date, period, page) => c.workspaceScope?.recipeTemplate == true
          ? c.session.api.formOptions(
              ClinicalFormResource.workspace,
              resourceId: c.id,
              workspaceScope: c.workspaceScope,
              field: widget.field,
              query: query,
              page: page,
            )
          : c.session.api.recipeOptions(
              c.patientId!,
              widget.field,
              query: query,
              page: page,
            ),
    )..addListener(_changed);
    _read.refresh();
  }

  void _changed() {
    if (!widget.controller.current) _search.clear();
  }

  @override
  void dispose() {
    _read.removeListener(_changed);
    _read.dispose();
    _search.clear();
    _search.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => AnimatedBuilder(
    animation: _read,
    builder: (context, _) {
      if (!widget.controller.current) return const SizedBox.shrink();
      return FractionallySizedBox(
        heightFactor: .86,
        child: ListView(
          padding: const EdgeInsets.all(18),
          children: [
            Text(
              widget.title,
              style: const TextStyle(fontSize: 23, fontWeight: FontWeight.w800),
            ),
            TextField(
              controller: _search,
              onChanged: _read.search,
              enableIMEPersonalizedLearning: false,
              decoration: const InputDecoration(
                labelText: 'Buscar',
                prefixIcon: Icon(Icons.search),
              ),
            ),
            ClinicReadFeedback(
              status: ClinicReadStatus(
                loading: _read.loading,
                error: _read.failure?.message,
                onRetry: _read.refresh,
              ),
            ),
            for (final option
                in _read.data?.items ?? const <ClinicalRelationOption>[])
              ListTile(
                title: Text(option.label),
                onTap: () => Navigator.pop(context, option),
              ),
            if (_read.data?.items.isEmpty == true)
              const Text('No hay opciones autorizadas para esta búsqueda.'),
            Wrap(
              alignment: WrapAlignment.spaceBetween,
              spacing: 8,
              runSpacing: 8,
              children: [
                TextButton(
                  onPressed: _read.data != null && _read.data!.page > 1
                      ? _read.previousPage
                      : null,
                  child: const Text('Anterior'),
                ),
                TextButton(
                  onPressed: _read.data?.nextPage != null
                      ? _read.nextPage
                      : null,
                  child: const Text('Siguiente'),
                ),
              ],
            ),
          ],
        ),
      );
    },
  );
}

class _MedicationEditor extends StatefulWidget {
  const _MedicationEditor({required this.controller, this.line});
  final ClinicalFormController controller;
  final ClinicalMedicationLine? line;
  @override
  State<_MedicationEditor> createState() => _MedicationEditorState();
}

class _MedicationEditorState extends State<_MedicationEditor> {
  final _form = GlobalKey<FormState>();
  late final List<TextEditingController> _text;
  ClinicalRelationOption? _product;
  late int _scope;
  bool get _current =>
      widget.controller.current &&
      widget.controller.session.generation == _scope;
  @override
  void initState() {
    super.initState();
    _scope = widget.controller.session.generation;
    final line = widget.line;
    _text = [
      line?.manual ?? '',
      line?.quantity ?? '',
      line?.instructions ?? '',
      line?.notes ?? '',
    ].map((value) => TextEditingController(text: value)).toList();
    if (line?.productId != null) {
      _product = ClinicalRelationOption(line!.productId!, line.name);
    }
    widget.controller.session.addListener(_changed);
  }

  void _changed() {
    if (!_current) {
      for (final controller in _text) {
        controller.clear();
      }
      _product = null;
      if (mounted) setState(() {});
    }
  }

  @override
  void dispose() {
    widget.controller.session.removeListener(_changed);
    for (final text in _text) {
      text.clear();
      text.dispose();
    }
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    if (!_current) return const SizedBox.shrink();
    return Padding(
      padding: EdgeInsets.only(bottom: MediaQuery.viewInsetsOf(context).bottom),
      child: Form(
        key: _form,
        child: ListView(
          shrinkWrap: true,
          padding: const EdgeInsets.all(18),
          children: [
            const Text(
              'Medicamento',
              style: TextStyle(fontSize: 23, fontWeight: FontWeight.w800),
            ),
            if (widget.controller.definition?.recipe?.catalogueEnabled == true)
              OutlinedButton.icon(
                onPressed: () async {
                  final option = await _recipeOption(
                    context,
                    widget.controller,
                    'producto',
                    'Buscar medicamento',
                  );
                  if (option != null && mounted && _current) {
                    setState(() => _product = option);
                  }
                },
                icon: const Icon(Icons.search),
                label: Text(_product?.label ?? 'Buscar en el catálogo'),
              ),
            if (_product != null)
              TextButton(
                onPressed: () => setState(() => _product = null),
                child: const Text('Usar medicamento manual'),
              ),
            for (var i = 0; i < _text.length; i++)
              Padding(
                padding: const EdgeInsets.only(top: 12),
                child: TextFormField(
                  controller: _text[i],
                  enabled: i != 0 || _product == null,
                  enableIMEPersonalizedLearning: false,
                  autocorrect: false,
                  maxLength: i == 0
                      ? 220
                      : i == 1
                      ? 100
                      : 16000,
                  minLines: i >= 2 ? 2 : 1,
                  maxLines: i >= 2 ? 4 : 1,
                  decoration: InputDecoration(
                    labelText: const [
                      'Medicamento manual',
                      'Cantidad',
                      'Indicaciones',
                      'Observaciones',
                    ][i],
                  ),
                  validator: i == 0
                      ? (value) =>
                            _product == null && (value ?? '').trim().isEmpty
                            ? 'Escribí el medicamento o elegí uno del catálogo.'
                            : null
                      : null,
                ),
              ),
            Wrap(
              spacing: 12,
              children: [
                TextButton(
                  onPressed: () => Navigator.pop(context),
                  child: const Text('Cancelar'),
                ),
                FilledButton(
                  onPressed: () {
                    if (!_form.currentState!.validate()) return;
                    Navigator.pop(
                      context,
                      ClinicalMedicationLine(
                        productId: _product?.id,
                        name: _product?.label ?? '',
                        manual: _product == null ? _text[0].text : '',
                        quantity: _text[1].text,
                        instructions: _text[2].text,
                        notes: _text[3].text,
                      ),
                    );
                  },
                  child: Text(
                    widget.controller.workspaceScope?.recipeTemplate == true
                        ? 'Agregar a la plantilla'
                        : 'Agregar a la receta',
                  ),
                ),
              ],
            ),
          ],
        ),
      ),
    );
  }
}

class ClinicalUploadFields extends StatefulWidget {
  const ClinicalUploadFields({super.key, required this.controller});
  final ClinicalFormController controller;
  @override
  State<ClinicalUploadFields> createState() => _ClinicalUploadFieldsState();
}

class _ClinicalUploadFieldsState extends State<ClinicalUploadFields> {
  bool _busy = false;
  String? _error;
  Future<void> _pick(ClinicalUploadDefinition upload) async {
    final controller = widget.controller;
    if (_busy || !controller.editable) return;
    setState(() {
      _busy = true;
      _error = null;
    });
    try {
      final result = await controller.session.runNativeFileInteraction(
        () => ClinicalFiles.pickFile(
          extensions: upload.extensions,
          maxBytes: upload.maximumBytes,
        ),
      );
      if (result != null) controller.attachUpload(upload.field, result);
    } catch (error) {
      if (mounted && controller.current) {
        setState(
          () => _error = error is ClinicalFileFailure
              ? error.message
              : 'No se pudo seleccionar el archivo.',
        );
      }
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final controller = widget.controller;
    return ClinicCard(
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Text(
            controller.workspaceScope?.photo == true
                ? 'Imagen de este registro'
                : 'Archivos del documento',
            style: const TextStyle(fontWeight: FontWeight.w800, fontSize: 19),
          ),
          for (final upload
              in controller.definition?.uploads ??
                  const <ClinicalUploadDefinition>[]) ...[
            const SizedBox(height: 14),
            Text(
              '${upload.label}${upload.required ? ' *' : ''}',
              style: const TextStyle(fontWeight: FontWeight.w700),
            ),
            Text(
              '${upload.extensions.join(', ')} · máximo ${(upload.maximumBytes / (1024 * 1024)).toStringAsFixed(0)} MiB',
              style: const TextStyle(color: ClinicColors.muted),
            ),
            if (controller.uploads[upload.field] != null)
              Text(controller.uploads[upload.field]!.name),
            Wrap(
              spacing: 12,
              children: [
                OutlinedButton.icon(
                  onPressed: controller.editable && !_busy
                      ? () => _pick(upload)
                      : null,
                  icon: const Icon(Icons.attach_file),
                  label: Text(
                    controller.uploads.containsKey(upload.field)
                        ? 'Cambiar archivo'
                        : 'Seleccionar archivo',
                  ),
                ),
                if (controller.uploads.containsKey(upload.field))
                  TextButton(
                    onPressed: controller.editable && !_busy
                        ? () => controller.attachUpload(upload.field, null)
                        : null,
                    child: const Text('Quitar selección'),
                  ),
              ],
            ),
            for (final error
                in controller.fieldErrors[upload.field] ?? const <String>[])
              Text(error, style: const TextStyle(color: ClinicColors.danger)),
          ],
          if (_busy) const LinearProgressIndicator(),
          if (_error != null)
            Text(_error!, style: const TextStyle(color: ClinicColors.danger)),
          const Text(
            'El original del dispositivo no se cambia. Sólo se adjunta al guardar.',
            style: TextStyle(
              color: ClinicColors.muted,
              fontSize: 12,
              height: 1.5,
            ),
          ),
        ],
      ),
    );
  }
}
