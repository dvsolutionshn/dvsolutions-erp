import 'package:flutter/material.dart';

import '../clinical_form_models.dart';
import '../clinical_form_state.dart';
import '../theme.dart';
import '../widgets.dart';
import 'clinical_form_screen.dart';

class ClinicalPurchaseFields extends StatefulWidget {
  const ClinicalPurchaseFields({super.key, required this.controller});
  final ClinicalFormController controller;
  @override
  State<ClinicalPurchaseFields> createState() => _PurchaseFieldsState();
}

class _PurchaseFieldsState extends State<ClinicalPurchaseFields> {
  bool _busy = false;
  int _nextId = 0;
  String? _error;
  ClinicalFormController get state => widget.controller;
  @override
  void initState() {
    super.initState();
    _nextId = state.definition?.purchase?.lines.length ?? 0;
  }

  List<ClinicalPurchaseLine> get lines =>
      (state.values['lines'] as List<ClinicalPurchaseLine>?) ?? const [];
  Future<void> _supplier() async {
    if (_busy ||
        !state.editable ||
        state.definition?.purchase?.canCreateSupplier != true) {
      return;
    }
    final generation = state.session.generation;
    ClinicalSavedResult? result;
    setState(() => _busy = true);
    try {
      await showClinicalForm(
        context,
        session: state.session,
        resource: ClinicalFormResource.workspace,
        workspaceScope: const ClinicalWorkspaceScope(
          family: 'operations',
          feature: 'suppliers',
          action: 'create',
        ),
        onSaved: (value) => result = value,
      );
      if (!mounted ||
          !state.editable ||
          state.session.generation != generation) {
        return;
      }
      if (result == null && state.session.saveWarning != null) {
        state.auxiliaryUnconfirmed();
        return;
      }
      if (result != null && !(await state.rebaseNewPurchaseAfterAuxiliary())) {
        return;
      }
      if (!mounted ||
          !state.editable ||
          state.session.generation != generation) {
        return;
      }
      if (result?.selected != null) {
        state.change('proveedor', result!.selected);
      } else if (result != null) {
        setState(
          () => _error = 'El proveedor se guardó. Buscalo en el selector autorizado para elegirlo.',
        );
      }
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _line([ClinicalPurchaseLine? existing]) async {
    if (_busy || !state.editable) return;
    final definition = state.definition!.purchase!;
    if (existing == null && lines.length >= definition.maxLines) return;
    setState(() => _busy = true);
    try {
      final localId = existing?.localId ?? ++_nextId;
      final value = await showModalBottomSheet<ClinicalPurchaseLine>(
        context: context,
        isScrollControlled: true,
        isDismissible: false,
        enableDrag: false,
        useSafeArea: true,
        builder: (_) => _PurchaseLineEditor(
          controller: state,
          localId: localId,
          existing: existing,
        ),
      );
      if (value == null || !mounted || !state.editable) return;
      final copied = [...lines];
      if (existing == null) {
        copied.add(value);
      } else {
        final index = copied.indexWhere((item) => item.localId == localId);
        if (index < 0) return;
        copied[index] = value;
      }
      state.change('lines', List<ClinicalPurchaseLine>.unmodifiable(copied));
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final form = state.definition!.purchase!;
    return ClinicCard(
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Text(
            form.title,
            style: const TextStyle(fontWeight: FontWeight.w800, fontSize: 20),
          ),
          const SizedBox(height: 8),
          Text(
            state.invoiceActionScope == null
                ? 'Las líneas y la cabecera se conservan mientras abrís un alta auxiliar. No se guarda ni se aplica este documento automáticamente.'
                : 'Revisá los productos, servicios, descuentos y notas. El total y las validaciones fiscales se confirman al guardar.',
            style: const TextStyle(color: ClinicColors.muted, height: 1.5),
          ),
          if (form.canCreateSupplier &&
              state.session.bootstrap!.capabilities.allows(
                'workspace_operations_suppliers',
              ))
            OutlinedButton.icon(
              key: const Key('purchase-create-supplier'),
              onPressed: _busy || !state.editable ? null : _supplier,
              icon: const Icon(Icons.person_add_alt_outlined),
              label: const Text('Crear proveedor sin salir'),
            ),
          for (final row in lines)
            Padding(
              padding: const EdgeInsets.only(top: 10),
              child: Card(
                child: Padding(
                  padding: const EdgeInsets.all(12),
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      for (final field in form.lineFields)
                        if (row.values[field.name] != null &&
                            !(state.invoiceActionScope != null &&
                                field.name == 'id'))
                          Text(
                            '${field.label}: ${row.values[field.name] is ClinicalRelationOption ? (row.values[field.name] as ClinicalRelationOption).label : row.values[field.name]}',
                          ),
                      Wrap(
                        children: [
                          TextButton(
                            onPressed: _busy || !state.editable
                                ? null
                                : () => _line(row),
                            child: const Text('Editar línea'),
                          ),
                          TextButton(
                            onPressed: _busy || !state.editable
                                ? null
                                : () => state.change(
                                    'lines',
                                    List<ClinicalPurchaseLine>.unmodifiable(
                                      lines.where(
                                        (item) => item.localId != row.localId,
                                      ),
                                    ),
                                  ),
                            child: const Text('Quitar línea'),
                          ),
                        ],
                      ),
                    ],
                  ),
                ),
              ),
            ),
          if (state.fieldErrors['lines'] != null)
            Text(
              state.fieldErrors['lines']!.join('\n'),
              style: const TextStyle(color: ClinicColors.danger),
            ),
          if (_error != null)
            Text(_error!, style: const TextStyle(color: ClinicColors.danger)),
          const SizedBox(height: 12),
          OutlinedButton.icon(
            key: const Key('purchase-add-line'),
            onPressed: _busy || !state.editable || lines.length >= form.maxLines
                ? null
                : () => _line(),
            icon: const Icon(Icons.add),
            label: Text(
              state.invoiceActionScope == null
                  ? 'Agregar producto'
                  : 'Agregar producto o servicio',
            ),
          ),
          Text(
            '${lines.length} de ${form.maxLines} líneas',
            style: const TextStyle(color: ClinicColors.muted),
          ),
        ],
      ),
    );
  }
}

class _PurchaseLineEditor extends StatefulWidget {
  const _PurchaseLineEditor({
    required this.controller,
    required this.localId,
    this.existing,
  });
  final ClinicalFormController controller;
  final int localId;
  final ClinicalPurchaseLine? existing;
  @override
  State<_PurchaseLineEditor> createState() => _PurchaseLineEditorState();
}

class _PurchaseLineEditorState extends State<_PurchaseLineEditor> {
  final _key = GlobalKey<FormState>();
  final _text = <String, TextEditingController>{};
  final _values = <String, Object?>{};
  bool _busy = false;
  String? _error;
  ClinicalFormController get state => widget.controller;
  @override
  void initState() {
    super.initState();
    for (final field in state.definition!.purchase!.lineFields) {
      if (field.readOnly || field.type == 'unsupported') {
        if (widget.existing?.values.containsKey(field.name) == true) {
          _values[field.name] = widget.existing!.values[field.name];
        }
        continue;
      }
      _values[field.name] = widget.existing?.values[field.name] ?? field.value;
      if (!{
        'relation',
        'choice',
        'boolean',
        'unsupported',
      }.contains(field.type)) {
        _text[field.name] = TextEditingController(
          text: '${_values[field.name] ?? ''}',
        );
      }
    }
    state.addListener(_privacy);
  }

  void _privacy() {
    if (!state.current) {
      for (final item in _text.values) {
        item.clear();
      }
      _values.clear();
      if (mounted) setState(() {});
    }
  }

  @override
  void dispose() {
    state.removeListener(_privacy);
    for (final item in _text.values) {
      item.clear();
      item.dispose();
    }
    _values.clear();
    super.dispose();
  }

  Future<void> _choose(ClinicalFormField field) async {
    if (_busy || !state.editable) return;
    setState(() => _busy = true);
    try {
      final value = await showModalBottomSheet<ClinicalRelationOption>(
        context: context,
        isScrollControlled: true,
        useSafeArea: true,
        builder: (_) => ClinicalRelationPicker(
          session: state.session,
          resource: state.resource,
          lookupField: field.lookupField ?? field.name,
          resourceId: state.id,
          label: field.label,
          workspaceScope: state.workspaceScope,
          invoiceActionScope: state.invoiceActionScope,
        ),
      );
      if (value != null && mounted && state.editable) {
        final old = _values[field.name];
        final changed =
            (old is ClinicalRelationOption ? old.id : '$old') != value.id;
        setState(() {
          _values[field.name] = value;
          final defaults = value.invoiceDefaults;
          if (state.invoiceActionScope?.action == 'edit' &&
              field.name == 'producto' &&
              changed &&
              defaults != null) {
            _values['precio_unitario'] = defaults.price;
            _text['precio_unitario']?.text = defaults.price;
            _values['impuesto'] = defaults.tax;
            if ('${_values['cantidad'] ?? ''}'.trim().isEmpty) {
              _values['cantidad'] = '1.00';
              _text['cantidad']?.text = '1.00';
            }
          }
        });
      }
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _product() async {
    if (_busy || !state.editable) return;
    final generation = state.session.generation;
    ClinicalSavedResult? result;
    setState(() => _busy = true);
    try {
      await showClinicalForm(
        context,
        session: state.session,
        resource: ClinicalFormResource.product,
        onSaved: (value) => result = value,
      );
      if (!mounted ||
          !state.editable ||
          state.session.generation != generation) {
        return;
      }
      if (result == null && state.session.saveWarning != null) {
        state.auxiliaryUnconfirmed();
        return;
      }
      if (result != null && !(await state.rebaseNewPurchaseAfterAuxiliary())) {
        return;
      }
      if (!mounted ||
          !state.editable ||
          state.session.generation != generation) {
        return;
      }
      final candidates = state.definition!.purchase!.lineFields.where(
        (field) =>
            field.type == 'relation' &&
            {'producto', 'producto_id'}.contains(field.name),
      );
      if (result?.selected != null && candidates.length == 1) {
        setState(() => _values[candidates.single.name] = result!.selected);
      } else if (result != null) {
        setState(
          () => _error = 'El producto se guardó. Buscalo en el selector autorizado para elegirlo.',
        );
      }
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    if (!state.current) {
      return const Padding(
        padding: EdgeInsets.all(24),
        child: Text('El acceso cambió. El borrador se quitó de la memoria.'),
      );
    }
    final definition = state.definition!.purchase!;
    return FractionallySizedBox(
      heightFactor: .95,
      child: Scaffold(
        appBar: AppBar(
          title: const Text('Detalle de línea'),
          leading: IconButton(
            tooltip: 'Volver sin cambiar la línea',
            onPressed: _busy ? null : () => Navigator.pop(context),
            icon: const Icon(Icons.arrow_back),
          ),
        ),
        body: Form(
          key: _key,
          child: ListView(
            padding: const EdgeInsets.all(18),
            children: [
              for (final field in definition.lineFields)
                Padding(
                  padding: const EdgeInsets.only(bottom: 18),
                  child: _field(field),
                ),
              if (definition.canCreateProduct &&
                  state.session.bootstrap!.capabilities.allows(
                    'product_create',
                  ))
                OutlinedButton.icon(
                  key: const Key('purchase-line-create-product'),
                  onPressed: _busy || !state.editable ? null : _product,
                  icon: const Icon(Icons.add_box_outlined),
                  label: const Text('Crear producto sin salir'),
                ),
              if (_error != null)
                Text(
                  _error!,
                  style: const TextStyle(color: ClinicColors.danger),
                ),
              FilledButton(
                key: const Key('purchase-line-accept'),
                onPressed: _busy || !state.editable
                    ? null
                    : () {
                        if (_key.currentState?.validate() != true) return;
                        Navigator.pop(
                          context,
                          ClinicalPurchaseLine(widget.localId, _values),
                        );
                      },
                child: const Text('Conservar línea'),
              ),
            ],
          ),
        ),
      ),
    );
  }

  Widget _field(ClinicalFormField field) {
    // Original formset identity is retained in RAM, never shown as an input.
    if (state.invoiceActionScope != null && field.name == 'id') {
      return const SizedBox.shrink();
    }
    final enabled = state.editable && !_busy && !field.readOnly;
    final decoration = InputDecoration(
      labelText: '${field.label}${field.required ? ' *' : ''}',
      helperText: field.helpText,
      counterText: '',
    );
    String? required(Object? value) =>
        field.required && (value == null || '$value'.trim().isEmpty)
        ? 'Este dato es obligatorio.'
        : null;
    if (field.readOnly || field.type == 'unsupported') {
      return Text(
        '${field.label}: ${field.value is ClinicalRelationOption ? (field.value as ClinicalRelationOption).label : field.value ?? ''}',
      );
    }
    if (field.type == 'relation') {
      return FormField<Object?>(
        initialValue: _values[field.name],
        validator: (_) => required(_values[field.name]),
        builder: (entry) => InputDecorator(
          decoration: decoration.copyWith(errorText: entry.errorText),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              if (_values[field.name] is ClinicalRelationOption)
                Text((_values[field.name] as ClinicalRelationOption).label),
              OutlinedButton(
                onPressed: enabled ? () => _choose(field) : null,
                child: Text('Buscar ${field.label.toLowerCase()}'),
              ),
            ],
          ),
        ),
      );
    }
    if (field.type == 'choice') {
      return DropdownButtonFormField<String>(
        initialValue:
            _values[field.name] is String &&
                (_values[field.name] as String).isNotEmpty
            ? _values[field.name] as String
            : null,
        isExpanded: true,
        decoration: decoration,
        items: [
          for (final choice in field.choices)
            DropdownMenuItem(value: choice.value, child: Text(choice.label)),
        ],
        validator: required,
        onChanged: enabled
            ? (value) => setState(() => _values[field.name] = value)
            : null,
      );
    }
    if (field.type == 'boolean') {
      return CheckboxListTile(
        title: Text(field.label),
        value: _values[field.name] == true,
        onChanged: enabled
            ? (value) => setState(() => _values[field.name] = value == true)
            : null,
      );
    }
    return TextFormField(
      key: ValueKey('purchase-line-${field.name}'),
      controller: _text[field.name],
      enabled: enabled,
      decoration: decoration,
      maxLength: field.maxLength ?? (field.type == 'textarea' ? 16000 : 1000),
      minLines: field.type == 'textarea' ? 3 : 1,
      maxLines: field.type == 'textarea' ? 6 : 1,
      autocorrect: false,
      enableSuggestions: false,
      enableIMEPersonalizedLearning: false,
      autofillHints: const [],
      keyboardType: field.type == 'decimal'
          ? const TextInputType.numberWithOptions(decimal: true, signed: true)
          : field.type == 'integer'
          ? TextInputType.number
          : TextInputType.text,
      validator: required,
      onChanged: (value) => _values[field.name] = value,
    );
  }
}
