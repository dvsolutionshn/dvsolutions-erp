import 'dart:async';

import 'package:flutter/material.dart';

import '../clinical_api.dart';
import '../clinical_document_models.dart';
import '../clinical_files.dart';
import '../clinical_form_models.dart';
import '../clinical_invoice_models.dart';
import '../clinical_invoice_state.dart';
import '../clinical_record_state.dart';
import '../clinical_state.dart';
import '../theme.dart';
import '../widgets.dart';
import 'clinical_form_screen.dart';

String invoiceMoney(String value, [String currency = 'HNL']) {
  final number = double.tryParse(value);
  if (number == null || !number.isFinite) return '—';
  final parts = number.toStringAsFixed(2).split('.');
  final grouped = parts.first.replaceAllMapped(
    RegExp(r'\B(?=(\d{3})+(?!\d))'),
    (_) => ',',
  );
  return '${currency == 'USD' ? r'$ ' : 'L. '}$grouped.${parts.last}';
}

String _date(String value) {
  final parts = value.split('-');
  return parts.length == 3 ? '${parts[2]}/${parts[1]}/${parts[0]}' : value;
}

Widget _gap([double height = 12]) => SizedBox(height: height);
Widget _notice(String text, {bool error = false}) => Container(
  padding: const EdgeInsets.all(13),
  decoration: BoxDecoration(
    color: error ? const Color(0xFFFFF1F2) : const Color(0xFFE9F8F4),
    borderRadius: BorderRadius.circular(15),
  ),
  child: Text(
    text,
    style: TextStyle(
      color: error ? ClinicColors.danger : ClinicColors.navy2,
      height: 1.5,
    ),
  ),
);
Widget _moneyRow(String label, String value, {bool total = false}) => Padding(
  padding: const EdgeInsets.symmetric(vertical: 7),
  child: Row(
    crossAxisAlignment: CrossAxisAlignment.start,
    children: [
      Expanded(
        child: Text(label, style: const TextStyle(color: ClinicColors.muted)),
      ),
      const SizedBox(width: 12),
      Flexible(
        child: Text(
          value,
          textAlign: TextAlign.right,
          style: TextStyle(
            fontSize: total ? 23 : 14,
            fontWeight: FontWeight.w800,
            color: ClinicColors.navy,
          ),
        ),
      ),
    ],
  ),
);
Widget _step(int number, String title, List<Widget> children) => ClinicCard(
  child: Column(
    crossAxisAlignment: CrossAxisAlignment.stretch,
    children: [
      Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Container(
            width: 27,
            height: 27,
            decoration: BoxDecoration(
              gradient: const LinearGradient(
                colors: [ClinicColors.teal, ClinicColors.blue],
              ),
              borderRadius: BorderRadius.circular(9),
            ),
            alignment: Alignment.center,
            child: Text(
              '$number',
              style: const TextStyle(
                color: Colors.white,
                fontWeight: FontWeight.w900,
              ),
            ),
          ),
          const SizedBox(width: 9),
          Expanded(
            child: Text(
              title,
              style: const TextStyle(fontWeight: FontWeight.w900, fontSize: 17),
            ),
          ),
        ],
      ),
      _gap(),
      ...children,
    ],
  ),
);

class ClinicalQuickInvoiceScreen extends StatefulWidget {
  const ClinicalQuickInvoiceScreen({
    super.key,
    required this.session,
    required this.onBack,
    this.onInvoices,
    this.active = true,
  });
  final ClinicalSessionController session;
  final VoidCallback onBack;
  final VoidCallback? onInvoices;
  final bool active;
  @override
  State<ClinicalQuickInvoiceScreen> createState() => _QuickInvoiceState();
}

class _QuickInvoiceState extends State<ClinicalQuickInvoiceScreen> {
  late ClinicalInvoiceController _state;
  final _clientSearch = TextEditingController(),
      _productSearch = TextEditingController();
  Timer? _clientTimer, _productTimer;
  bool _auxiliary = false, _confirming = false;
  String? _quickDelivery;
  @override
  void initState() {
    super.initState();
    _state = ClinicalInvoiceController(widget.session);
    widget.session.addListener(_privacy);
    unawaited(_state.load());
  }

  void _privacy() {
    if (!_state.current) {
      _clientTimer?.cancel();
      _productTimer?.cancel();
      _clientSearch.clear();
      _productSearch.clear();
      _quickDelivery = null;
    }
  }

  @override
  void didUpdateWidget(covariant ClinicalQuickInvoiceScreen oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (!widget.active) {
      _clientTimer?.cancel();
      _productTimer?.cancel();
    }
  }

  @override
  void dispose() {
    widget.session.removeListener(_privacy);
    _clientTimer?.cancel();
    _productTimer?.cancel();
    _clientSearch.clear();
    _productSearch.clear();
    _clientSearch.dispose();
    _productSearch.dispose();
    _state.dispose();
    super.dispose();
  }

  Future<void> _back([VoidCallback? action]) async {
    if (!_state.saving && !_auxiliary && mounted) (action ?? widget.onBack)();
  }

  Future<void> _selectDate() async {
    if (!_state.editable) return;
    final selected = await showDatePicker(
      context: context,
      initialDate: DateTime.tryParse(_state.date) ?? DateTime.now(),
      firstDate: DateTime(1900),
      lastDate: DateTime(2200),
    );
    if (selected != null && mounted && _state.editable) {
      _state.date =
          '${selected.year.toString().padLeft(4, '0')}-${selected.month.toString().padLeft(2, '0')}-${selected.day.toString().padLeft(2, '0')}';
      _state.changed();
    }
  }

  double get _gross => _state.lines.fold(
    0,
    (sum, line) =>
        sum +
        (double.tryParse(line.quantity) ?? 0) *
            (double.tryParse(line.price) ?? 0),
  );
  double get _tax => _state.lines.fold(0, (sum, line) {
    final amount =
            (double.tryParse(line.quantity) ?? 0) *
            (double.tryParse(line.price) ?? 0),
        rate = double.tryParse(line.product.tax) ?? 0;
    return sum +
        (_state.definition?.pricesIncludeTax == true
            ? amount - amount / (1 + rate / 100)
            : amount * rate / 100);
  });
  double get _payable =>
      _gross + (_state.definition?.pricesIncludeTax == true ? 0 : _tax);

  Future<void> _submit() async {
    if (!_state.editable || _confirming || _auxiliary) return;
    final error = _state.validate();
    if (error != null) {
      _state.message = error;
      _state.changed();
      setState(() => _state.message = error);
      return;
    }
    setState(() => _confirming = true);
    try {
      final confirmed = await showDialog<bool>(
        context: context,
        builder: (context) => AlertDialog(
          title: const Text('Revisar y generar factura'),
          content: Text(
            'Se generará una factura para ${_state.client!.name}.\n\nTotal estimado: ${invoiceMoney(_payable.toString())}\n\n${_state.definition!.form.submitConfirmation?.message ?? 'El servidor validará el importe, los productos, la caja y las reglas fiscales antes de emitir.'}',
          ),
          actions: [
            TextButton(
              onPressed: () => Navigator.pop(context, false),
              child: const Text('Cancelar'),
            ),
            FilledButton(
              onPressed: () => Navigator.pop(context, true),
              child: const Text('Generar factura'),
            ),
          ],
        ),
      );
      if (confirmed == true && mounted && _state.editable) {
        await _state.save();
        if (mounted && _state.savedId != null) {
          _clientSearch.clear();
          _productSearch.clear();
        }
      }
    } finally {
      if (mounted) setState(() => _confirming = false);
    }
  }

  Future<void> _newProduct() async {
    if (_auxiliary ||
        !_state.editable ||
        _state.definition?.canCreateProduct != true) {
      return;
    }
    setState(() => _auxiliary = true);
    try {
      final product = await showModalBottomSheet<ClinicalInvoiceProduct>(
        context: context,
        isScrollControlled: true,
        isDismissible: false,
        enableDrag: false,
        useSafeArea: true,
        builder: (_) => _InvoiceProductForm(
          session: widget.session,
          initialName: _productSearch.text.trim(),
        ),
      );
      if (!mounted || !_state.current) return;
      if (product != null) {
        await _state.rebaseAfterProduct(product);
        _productSearch.clear();
      } else if (widget.session.saveWarning != null) {
        _state.auxiliaryUnconfirmed();
      }
    } finally {
      if (mounted) setState(() => _auxiliary = false);
    }
  }

  Future<void> _restart() async {
    if (!_state.current || _state.savedId == null || _auxiliary) return;
    _quickDelivery = null;
    _state.dispose();
    _state = ClinicalInvoiceController(widget.session);
    setState(() {});
    await _state.load();
  }

  Future<void> _sendCreatedInvoice() async {
    if (!_state.current ||
        _state.savedId == null ||
        _auxiliary ||
        _quickDelivery != null ||
        widget.session.saveWarning != null ||
        !widget.session.bootstrap!.capabilities.allows('invoice_send')) {
      return;
    }
    ClinicalSavedResult? result;
    setState(() => _auxiliary = true);
    try {
      await showClinicalForm(
        context,
        session: widget.session,
        resource: ClinicalFormResource.invoiceAction,
        id: _state.savedId,
        invoiceActionScope: ClinicalInvoiceActionScope(
          invoiceId: _state.savedId!,
          action: 'send',
        ),
        onSaved: (value) => result = value,
      );
      if (mounted && _state.current) {
        _quickDelivery =
            result?.invoiceDeliveryStatus ??
            (widget.session.saveWarning == null ? null : 'unknown');
      }
    } finally {
      if (mounted) setState(() => _auxiliary = false);
    }
  }

  @override
  Widget build(BuildContext context) => AnimatedBuilder(
    animation: _state,
    builder: (context, _) {
      if (!_state.current) return const SizedBox.shrink();
      final enabled = _state.editable && !_auxiliary && !_confirming;
      final methods =
          _state.definition?.form.fields
              .where((f) => f.name == 'metodo')
              .firstOrNull
              ?.choices ??
          const <ClinicalFormChoice>[];
      return PopScope(
        canPop:
            !widget.active || (!_state.dirty && !_state.saving && !_auxiliary),
        onPopInvokedWithResult: (popped, result) {
          if (!popped && widget.active) unawaited(_back());
        },
        child: Align(
          alignment: Alignment.topCenter,
          child: ConstrainedBox(
            constraints: const BoxConstraints(maxWidth: 760),
            child: ListView(
              padding: const EdgeInsets.all(15),
              children: [
                Align(
                  alignment: Alignment.centerLeft,
                  child: TextButton.icon(
                    onPressed: _state.saving ? null : () => _back(),
                    icon: const Icon(Icons.arrow_back),
                    label: const Text('Volver al panel'),
                  ),
                ),
                ClinicCard(
                  gradient: const LinearGradient(
                    colors: [ClinicColors.navy, ClinicColors.navy2],
                  ),
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.stretch,
                    children: [
                      Text(
                        'Caja móvil · ${widget.session.bootstrap!.company.name}',
                        style: const TextStyle(
                          color: Colors.white70,
                          fontSize: 12,
                        ),
                      ),
                      _gap(6),
                      const Text(
                        'Facturación rápida',
                        style: TextStyle(
                          color: Colors.white,
                          fontSize: 25,
                          fontWeight: FontWeight.w900,
                        ),
                      ),
                      _gap(9),
                      const Text(
                        'Cobra con un flujo corto, comprueba el total y genera el documento fiscal completo sin salir de la app.',
                        style: TextStyle(color: Colors.white70, height: 1.5),
                      ),
                      if (widget.onInvoices != null) ...[
                        _gap(),
                        Align(
                          alignment: Alignment.centerLeft,
                          child: OutlinedButton(
                            onPressed: _state.saving
                                ? null
                                : () => _back(widget.onInvoices),
                            style: OutlinedButton.styleFrom(
                              foregroundColor: Colors.white,
                            ),
                            child: const Text('Ver Facturas'),
                          ),
                        ),
                      ],
                      _gap(),
                      const Wrap(
                        spacing: 12,
                        runSpacing: 7,
                        children: [
                          Text(
                            '1 · Paciente',
                            style: TextStyle(color: Colors.white),
                          ),
                          Text(
                            '2 · Conceptos',
                            style: TextStyle(color: Colors.white),
                          ),
                          Text(
                            '3 · Pago',
                            style: TextStyle(color: Colors.white),
                          ),
                        ],
                      ),
                    ],
                  ),
                ),
                _gap(),
                if (_state.loading) const LinearProgressIndicator(),
                if (_state.failure != null) ...[
                  _notice(_state.failure!.message, error: true),
                  _gap(),
                  if (_state.definition == null && !_state.ambiguous)
                    OutlinedButton(
                      onPressed: _state.loading ? null : _state.load,
                      child: const Text('Volver a consultar'),
                    ),
                ],
                if (_state.ambiguous || widget.session.saveWarning != null) ...[
                  _notice(
                    'El guardado quedó sin confirmar. No se enviará otra factura ni se reintentará automáticamente. Consultá las facturas y revisá el resultado antes de emitir otra.',
                    error: true,
                  ),
                  _gap(),
                ],
                if (_state.message != null) ...[
                  _notice(_state.message!, error: _state.needsReload),
                  _gap(),
                ],
                if (_state.needsReload &&
                    !_state.ambiguous &&
                    widget.session.saveWarning == null) ...[
                  OutlinedButton(
                    key: const Key('invoice-renew'),
                    onPressed: _state.loading ? null : _state.renew,
                    child: const Text(
                      'Actualizar formulario sin perder el borrador',
                    ),
                  ),
                  _gap(),
                ],
                for (final error in [
                  ..._state.nonFieldErrors,
                  ..._state.fieldErrors.entries.expand(
                    (e) => e.value.map((v) => '${e.key}: $v'),
                  ),
                ]) ...[_notice(error, error: true), _gap()],
                if (_state.savedId != null) ...[
                  ClinicCard(
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.stretch,
                      children: [
                        const Text(
                          'Factura creada correctamente',
                          style: TextStyle(
                            fontWeight: FontWeight.w900,
                            fontSize: 19,
                          ),
                        ),
                        _gap(),
                        if (widget.session.bootstrap!.capabilities.allows(
                          'invoices_read',
                        )) ...[
                          FilledButton(
                            onPressed: () => showClinicalInvoiceDetail(
                              context,
                              session: widget.session,
                              id: _state.savedId!,
                            ),
                            child: const Text('Ver factura'),
                          ),
                          _gap(),
                        ],
                        if (widget.session.bootstrap!.capabilities.allows(
                          'invoice_print',
                        ))
                          _InvoiceFileButtons(
                            session: widget.session,
                            id: _state.savedId!,
                            canView: widget.session.bootstrap!.capabilities
                                .allows('invoice_print'),
                            canShare: widget.session.bootstrap!.capabilities
                                .allows('invoice_print'),
                          ),
                        _gap(),
                        if (widget.session.bootstrap!.capabilities.allows(
                          'invoice_send',
                        )) ...[
                          OutlinedButton.icon(
                            key: const Key('invoice-created-send-whatsapp'),
                            onPressed:
                                _auxiliary ||
                                    _quickDelivery != null ||
                                    widget.session.saveWarning != null
                                ? null
                                : _sendCreatedInvoice,
                            icon: const Icon(Icons.send_outlined),
                            label: Text(
                              _quickDelivery == 'sent'
                                  ? 'Envío aceptado por WhatsApp'
                                  : _quickDelivery == 'unknown'
                                  ? 'Envío sin confirmar'
                                  : 'Enviar por WhatsApp',
                            ),
                          ),
                          _gap(),
                        ],
                        OutlinedButton(
                          onPressed: _auxiliary ? null : _restart,
                          child: const Text('Nueva factura'),
                        ),
                      ],
                    ),
                  ),
                ] else if (_state.definition != null) ...[
                  _step(1, 'Paciente o cliente', [
                    TextField(
                      key: const Key('invoice-client-search'),
                      controller: _clientSearch,
                      enabled: enabled,
                      decoration: const InputDecoration(
                        hintText: 'Buscar por nombre, identidad o teléfono',
                        prefixIcon: Icon(Icons.search),
                      ),
                      onChanged: (value) {
                        _state.clientTextChanged(value);
                        _clientTimer?.cancel();
                        _clientTimer = Timer(
                          const Duration(milliseconds: 220),
                          () => _state.searchClients(value),
                        );
                      },
                    ),
                    if (_state.searchingClients)
                      const LinearProgressIndicator(),
                    if (_state.client != null) ...[
                      _gap(),
                      _notice(
                        'Cliente seleccionado: ${_state.client!.name}${_state.client!.rtn.isEmpty ? '' : ' · ${_state.client!.rtn}'}',
                      ),
                    ],
                    for (final client in _state.clients.take(8)) ...[
                      _gap(7),
                      _result(
                        client.name,
                        [
                          client.rtn,
                          client.phone,
                        ].where((v) => v.isNotEmpty).join(' · '),
                        'Elegir',
                        enabled
                            ? () {
                                _state.selectClient(client);
                                _clientSearch.text = client.name;
                              }
                            : null,
                      ),
                    ],
                  ]),
                  _gap(),
                  _step(2, 'Servicios y productos', [
                    Wrap(
                      spacing: 7,
                      runSpacing: 7,
                      children: [
                        for (final item in const {
                          'todos': 'Todos',
                          'servicio': 'Servicios',
                          'producto': 'Productos',
                          'recientes': 'Recientes',
                        }.entries)
                          ChoiceChip(
                            key: ValueKey('invoice-category-${item.key}'),
                            label: Text(item.value),
                            selected: _state.category == item.key,
                            onSelected: enabled
                                ? (_) {
                                    _state.category = item.key;
                                    _state.changed();
                                    unawaited(
                                      _state.searchProducts(
                                        _productSearch.text,
                                      ),
                                    );
                                  }
                                : null,
                          ),
                      ],
                    ),
                    _gap(),
                    TextField(
                      key: const Key('invoice-product-search'),
                      controller: _productSearch,
                      enabled: enabled,
                      decoration: const InputDecoration(
                        hintText: 'Buscar servicio, producto o código',
                        prefixIcon: Icon(Icons.search),
                      ),
                      onChanged: (value) {
                        _state.productTextChanged();
                        _productTimer?.cancel();
                        _productTimer = Timer(
                          const Duration(milliseconds: 220),
                          () => _state.searchProducts(value),
                        );
                      },
                    ),
                    if (_state.searchingProducts)
                      const LinearProgressIndicator(),
                    for (final product in _filteredProducts()) ...[
                      _gap(7),
                      _result(
                        product.name,
                        [
                          product.code,
                          product.kind == 'servicio' ? 'Servicio' : 'Producto',
                          invoiceMoney(product.price),
                        ].where((v) => v.isNotEmpty).join(' · '),
                        'Agregar',
                        enabled
                            ? () {
                                _state.add(product);
                                _productSearch.clear();
                              }
                            : null,
                      ),
                    ],
                    if (_state.definition!.canCreateProduct) ...[
                      _gap(),
                      OutlinedButton.icon(
                        key: const Key('invoice-create-product'),
                        onPressed: enabled ? _newProduct : null,
                        icon: const Icon(Icons.add),
                        label: const Text(
                          'Crear producto sin salir de la factura',
                        ),
                      ),
                    ],
                    _gap(),
                    Text(
                      'Detalle del cobro · ${_state.lines.length} conceptos',
                      style: const TextStyle(fontWeight: FontWeight.w900),
                    ),
                    _gap(),
                    if (_state.lines.isEmpty)
                      const Text(
                        'Agrega al menos un producto o servicio para cobrar.',
                        style: TextStyle(color: ClinicColors.muted),
                      ),
                    for (final line in _state.lines) ...[
                      _InvoiceLineEditor(
                        key: ObjectKey(line),
                        line: line,
                        enabled: enabled,
                        onChanged: _state.changed,
                        onRemove: () => _state.remove(line),
                        onQuantity: (delta) => _state.quantity(line, delta),
                      ),
                      _gap(9),
                    ],
                  ]),
                  _gap(),
                  _step(3, 'Pago y confirmación', [
                    TextFormField(
                      key: ValueKey('invoice-date-${_state.date}'),
                      initialValue: _state.date,
                      enabled: enabled,
                      readOnly: true,
                      decoration: const InputDecoration(
                        labelText: 'Fecha de factura',
                        hintText: 'AAAA-MM-DD',
                      ),
                      onTap: enabled ? _selectDate : null,
                    ),
                    _gap(),
                    DropdownButtonFormField<String>(
                      key: ValueKey('invoice-method-${_state.method}'),
                      initialValue: methods.any((m) => m.value == _state.method)
                          ? _state.method
                          : null,
                      isExpanded: true,
                      decoration: const InputDecoration(
                        labelText: 'Método de pago',
                      ),
                      items: [
                        for (final method in methods)
                          DropdownMenuItem(
                            value: method.value,
                            child: Text(method.label),
                          ),
                      ],
                      onChanged: enabled
                          ? (value) {
                              if (value != null) _state.changeMethod(value);
                            }
                          : null,
                    ),
                    _gap(),
                    DropdownButtonFormField<String>(
                      key: ValueKey('invoice-account-${_state.accountId}'),
                      initialValue: _state.accountId,
                      isExpanded: true,
                      decoration: const InputDecoration(
                        labelText: 'Caja o banco',
                      ),
                      items: [
                        for (final account in _state.accounts)
                          DropdownMenuItem(
                            value: account.id,
                            child: Text(account.name),
                          ),
                      ],
                      onChanged: enabled
                          ? (value) {
                              _state.accountId = value;
                              _state.changed();
                            }
                          : null,
                    ),
                    _gap(),
                    TextFormField(
                      key: const Key('invoice-reference'),
                      enabled: enabled,
                      initialValue: _state.reference,
                      maxLength: _state.definition!.form.fields
                          .where((f) => f.name == 'referencia')
                          .first
                          .maxLength,
                      decoration: const InputDecoration(
                        labelText: 'Referencia',
                        hintText:
                            'Voucher, transferencia u observación opcional',
                      ),
                      onChanged: (value) {
                        _state.reference = value;
                        _state.changed();
                      },
                    ),
                    _gap(),
                    _moneyRow(
                      'Subtotal estimado',
                      invoiceMoney(
                        (_state.definition!.pricesIncludeTax
                                ? _gross - _tax
                                : _gross)
                            .toString(),
                      ),
                    ),
                    _moneyRow(
                      _state.definition!.pricesIncludeTax
                          ? 'Impuestos incluidos'
                          : 'Impuestos estimados',
                      invoiceMoney(_tax.toString()),
                    ),
                    _moneyRow('Descuentos', invoiceMoney('0')),
                    const Divider(),
                    _moneyRow(
                      'Total a cobrar',
                      invoiceMoney(_payable.toString()),
                      total: true,
                    ),
                    _gap(),
                    _notice(
                      'Documento fiscal: la app validará paciente, productos, caja e inventario antes de generar la factura y su PDF.',
                    ),
                    _gap(),
                    const Text(
                      'Vista previa. El total y las validaciones fiscales se confirman en el servidor al emitir.',
                      style: TextStyle(color: ClinicColors.muted, fontSize: 11),
                    ),
                    _gap(),
                    FilledButton(
                      key: const Key('invoice-submit'),
                      onPressed: enabled && widget.session.saveWarning == null
                          ? _submit
                          : null,
                      child: Text(
                        _state.saving
                            ? 'Generando factura…'
                            : 'Revisar y generar factura',
                      ),
                    ),
                  ]),
                ],
                const SizedBox(height: 30),
              ],
            ),
          ),
        ),
      );
    },
  );

  Iterable<ClinicalInvoiceProduct> _filteredProducts() {
    var values = _state.products
        .where(
          (p) =>
              _state.category == 'todos' ||
              (_state.category == 'recientes'
                  ? _state.recentIds.contains(p.id)
                  : p.kind == _state.category),
        )
        .toList();
    if (_state.category == 'recientes') {
      values.sort(
        (a, b) => _state.recentIds
            .indexOf(a.id)
            .compareTo(_state.recentIds.indexOf(b.id)),
      );
    }
    return values.take(10);
  }
}

Widget _result(
  String title,
  String subtitle,
  String action,
  VoidCallback? onTap,
) => ClinicCard(
  radius: 16,
  padding: const EdgeInsets.all(13),
  onTap: onTap,
  child: Column(
    crossAxisAlignment: CrossAxisAlignment.stretch,
    children: [
      Text(title, style: const TextStyle(fontWeight: FontWeight.w800)),
      if (subtitle.isNotEmpty) ...[
        _gap(4),
        Text(
          subtitle,
          style: const TextStyle(color: ClinicColors.muted, fontSize: 12),
        ),
      ],
      _gap(4),
      Text(
        action,
        style: const TextStyle(
          color: ClinicColors.navy2,
          fontWeight: FontWeight.w800,
        ),
      ),
    ],
  ),
);

class _InvoiceLineEditor extends StatefulWidget {
  const _InvoiceLineEditor({
    super.key,
    required this.line,
    required this.enabled,
    required this.onChanged,
    required this.onRemove,
    required this.onQuantity,
  });
  final ClinicalInvoiceLine line;
  final bool enabled;
  final VoidCallback onChanged, onRemove;
  final ValueChanged<int> onQuantity;
  @override
  State<_InvoiceLineEditor> createState() => _InvoiceLineEditorState();
}

class _InvoiceLineEditorState extends State<_InvoiceLineEditor> {
  late final TextEditingController _quantity, _price, _note;
  bool _showNote = false;
  @override
  void initState() {
    super.initState();
    _quantity = TextEditingController(text: widget.line.quantity);
    _price = TextEditingController(text: widget.line.price);
    _note = TextEditingController(text: widget.line.note);
    _showNote = widget.line.note.isNotEmpty;
  }

  @override
  void didUpdateWidget(covariant _InvoiceLineEditor old) {
    super.didUpdateWidget(old);
    if (_quantity.text != widget.line.quantity) {
      _quantity.text = widget.line.quantity;
    }
  }

  @override
  void dispose() {
    for (final c in [_quantity, _price, _note]) {
      c.clear();
      c.dispose();
    }
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => ClinicCard(
    radius: 17,
    color: const Color(0xFFF8FBFD),
    padding: const EdgeInsets.all(13),
    child: Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Text(
          widget.line.product.name,
          style: const TextStyle(fontWeight: FontWeight.w900),
        ),
        _gap(5),
        Text(
          '${invoiceMoney(widget.line.price)} c/u · ${invoiceMoney(((double.tryParse(widget.line.price) ?? 0) * (double.tryParse(widget.line.quantity) ?? 0)).toString())}',
          style: const TextStyle(color: ClinicColors.muted, fontSize: 12),
        ),
        _gap(),
        TextField(
          key: ValueKey('invoice-quantity-${widget.line.product.id}'),
          controller: _quantity,
          enabled: widget.enabled,
          keyboardType: const TextInputType.numberWithOptions(decimal: true),
          decoration: const InputDecoration(labelText: 'Cantidad'),
          onChanged: (v) {
            widget.line.quantity = v;
            widget.onChanged();
          },
        ),
        Wrap(
          spacing: 7,
          children: [
            IconButton(
              tooltip: 'Restar cantidad',
              onPressed: widget.enabled ? () => widget.onQuantity(-1) : null,
              icon: const Icon(Icons.remove),
            ),
            IconButton(
              tooltip: 'Sumar cantidad',
              onPressed: widget.enabled ? () => widget.onQuantity(1) : null,
              icon: const Icon(Icons.add),
            ),
            TextButton.icon(
              onPressed: widget.enabled ? widget.onRemove : null,
              icon: const Icon(Icons.close, color: ClinicColors.danger),
              label: const Text(
                'Quitar',
                style: TextStyle(color: ClinicColors.danger),
              ),
            ),
          ],
        ),
        TextField(
          key: ValueKey('invoice-price-${widget.line.product.id}'),
          controller: _price,
          enabled: widget.enabled,
          keyboardType: const TextInputType.numberWithOptions(decimal: true),
          decoration: const InputDecoration(labelText: 'Precio / monto'),
          onChanged: (v) {
            widget.line.price = v;
            widget.onChanged();
          },
        ),
        Align(
          alignment: Alignment.centerLeft,
          child: TextButton(
            onPressed: () => setState(() => _showNote = !_showNote),
            child: Text(widget.line.note.isEmpty ? '+ Nota' : 'Editar nota'),
          ),
        ),
        if (_showNote)
          TextField(
            key: ValueKey('invoice-note-${widget.line.product.id}'),
            controller: _note,
            enabled: widget.enabled,
            maxLength: 1000,
            minLines: 2,
            maxLines: 5,
            decoration: const InputDecoration(
              labelText: 'Nota de esta línea',
              hintText: 'Comentario para esta línea de la factura',
            ),
            onChanged: (v) {
              widget.line.note = v;
              widget.onChanged();
            },
          ),
      ],
    ),
  );
}

class ClinicalInvoicesScreen extends StatefulWidget {
  const ClinicalInvoicesScreen({
    super.key,
    required this.session,
    required this.onBack,
  });
  final ClinicalSessionController session;
  final VoidCallback onBack;
  @override
  State<ClinicalInvoicesScreen> createState() => _InvoicesState();
}

class _InvoicesState extends State<ClinicalInvoicesScreen> {
  late final ClinicalScopedRead<ClinicalPage<ClinicalInvoiceSummary>> _read;
  final _search = TextEditingController();
  Timer? _timer;
  String _query = '';
  int _page = 1;
  @override
  void initState() {
    super.initState();
    _read = ClinicalScopedRead(
      widget.session,
      () => widget.session.api.invoices(query: _query, page: _page),
    );
    widget.session.addListener(_privacy);
    if (widget.session.bootstrap?.capabilities.allows('invoices_read') ==
        true) {
      unawaited(_read.load());
    }
  }

  void _privacy() {
    if (!_read.current) {
      _timer?.cancel();
      _search.clear();
      _query = '';
    }
  }

  @override
  void dispose() {
    widget.session.removeListener(_privacy);
    _timer?.cancel();
    _search.clear();
    _search.dispose();
    _read.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => AnimatedBuilder(
    animation: _read,
    builder: (context, _) {
      if (!_read.current) return const SizedBox.shrink();
      final data = _read.data;
      return Align(
        alignment: Alignment.topCenter,
        child: ConstrainedBox(
          constraints: const BoxConstraints(maxWidth: 760),
          child: ListView(
            padding: const EdgeInsets.all(15),
            children: [
              Align(
                alignment: Alignment.centerLeft,
                child: TextButton.icon(
                  onPressed: widget.onBack,
                  icon: const Icon(Icons.arrow_back),
                  label: const Text('Volver al panel'),
                ),
              ),
              ClinicCard(
                gradient: const LinearGradient(
                  colors: [ClinicColors.navy, Color(0xFF168B65)],
                ),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.stretch,
                  children: [
                    Text(
                      widget.session.bootstrap!.company.name,
                      style: const TextStyle(color: Colors.white70),
                    ),
                    _gap(6),
                    const Text(
                      'Facturas',
                      style: TextStyle(
                        color: Colors.white,
                        fontSize: 25,
                        fontWeight: FontWeight.w900,
                      ),
                    ),
                    _gap(7),
                    const Text(
                      'Consulta el documento completo en PDF o abre el detalle para ver su historial y las acciones disponibles.',
                      style: TextStyle(color: Colors.white70, height: 1.5),
                    ),
                  ],
                ),
              ),
              _gap(),
              ClinicCard(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.stretch,
                  children: [
                    TextField(
                      key: const Key('invoices-client-search'),
                      controller: _search,
                      decoration: const InputDecoration(
                        labelText: 'Buscar por cliente',
                        hintText: 'Nombre del cliente…',
                        prefixIcon: Icon(Icons.search),
                      ),
                      onChanged: (value) {
                        _timer?.cancel();
                        _query = value;
                        _page = 1;
                        _read.clear();
                        _timer = Timer(
                          const Duration(milliseconds: 220),
                          _read.load,
                        );
                      },
                    ),
                    _gap(7),
                    if (data != null)
                      Text(
                        _query.isEmpty
                            ? '${data.total} facturas en esta empresa'
                            : '${data.total} facturas para este cliente',
                        style: const TextStyle(
                          color: ClinicColors.muted,
                          fontSize: 11,
                        ),
                      ),
                  ],
                ),
              ),
              _gap(),
              if (_read.loading) const LinearProgressIndicator(),
              if (_read.failure != null) ...[
                _notice(_read.failure!.message, error: true),
                OutlinedButton(
                  onPressed: _read.load,
                  child: const Text('Volver a consultar'),
                ),
              ],
              if (data != null && data.items.isEmpty)
                _notice(
                  _query.isEmpty
                      ? 'Todavía no hay facturas registradas para esta empresa.'
                      : 'No hay facturas para ese cliente en esta empresa. Probá con otro nombre.',
                ),
              for (final invoice
                  in data?.items ?? const <ClinicalInvoiceSummary>[]) ...[
                _InvoiceRow(
                  session: widget.session,
                  invoice: invoice,
                  onChanged: () {
                    if (_read.current) unawaited(_read.load());
                  },
                ),
                _gap(9),
              ],
              if (data != null)
                Wrap(
                  alignment: WrapAlignment.spaceBetween,
                  spacing: 8,
                  runSpacing: 8,
                  children: [
                    if (_page > 1)
                      OutlinedButton(
                        onPressed: () {
                          _page--;
                          unawaited(_read.load());
                        },
                        child: const Text('Anterior'),
                      ),
                    Text('Página ${data.page}'),
                    if (data.nextPage != null)
                      OutlinedButton(
                        onPressed: () {
                          _page = data.nextPage!;
                          unawaited(_read.load());
                        },
                        child: const Text('Siguiente'),
                      ),
                  ],
                ),
              _gap(30),
            ],
          ),
        ),
      );
    },
  );
}

class _InvoiceRow extends StatelessWidget {
  const _InvoiceRow({
    required this.session,
    required this.invoice,
    this.onChanged,
  });
  final ClinicalSessionController session;
  final ClinicalInvoiceSummary invoice;
  final VoidCallback? onChanged;
  @override
  Widget build(BuildContext context) => ClinicCard(
    radius: 18,
    padding: const EdgeInsets.all(13),
    child: LayoutBuilder(
      builder: (context, constraints) {
        final narrow =
            constraints.maxWidth < 300 ||
            MediaQuery.textScalerOf(context).scale(14) > 19;
        final copy = Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Text(
              '#${invoice.shortNumber}',
              style: const TextStyle(
                color: Color(0xFF168B65),
                fontWeight: FontWeight.w900,
              ),
            ),
            _gap(5),
            Text(
              invoice.client,
              style: const TextStyle(fontWeight: FontWeight.w900),
            ),
            _gap(5),
            Text(
              invoiceMoney(invoice.total, invoice.currency),
              style: const TextStyle(
                fontWeight: FontWeight.w900,
                color: ClinicColors.navy,
              ),
            ),
            _gap(5),
            Text(
              '${_date(invoice.date)} · ${invoice.stateLabel.toUpperCase()}',
              style: const TextStyle(color: ClinicColors.muted, fontSize: 11),
            ),
          ],
        );
        final actions = Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            if (invoice.canDocument)
              _InvoiceFileButtons(
                session: session,
                id: invoice.id,
                canView: true,
                canShare: false,
                compact: true,
              ),
            TextButton(
              key: ValueKey('invoice-detail-${invoice.id}'),
              onPressed: () async {
                await showClinicalInvoiceDetail(
                  context,
                  session: session,
                  id: invoice.id,
                );
                onChanged?.call();
              },
              child: const Row(
                mainAxisSize: MainAxisSize.min,
                children: [
                  Flexible(child: Text('Detalle')),
                  Text(' · '),
                  Icon(Icons.more_vert, size: 16),
                ],
              ),
            ),
          ],
        );
        return narrow
            ? Column(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [copy, _gap(7), actions],
              )
            : Row(
                children: [
                  Expanded(child: copy),
                  const SizedBox(width: 9),
                  SizedBox(width: 100, child: actions),
                ],
              );
      },
    ),
  );
}

Future<void> showClinicalInvoiceDetail(
  BuildContext context, {
  required ClinicalSessionController session,
  required String id,
}) => showModalBottomSheet<void>(
  context: context,
  isScrollControlled: true,
  useSafeArea: true,
  showDragHandle: true,
  builder: (_) => ClinicalInvoiceDetailScreen(session: session, id: id),
);

class ClinicalInvoiceDetailScreen extends StatefulWidget {
  const ClinicalInvoiceDetailScreen({
    super.key,
    required this.session,
    required this.id,
  });
  final ClinicalSessionController session;
  final String id;
  @override
  State<ClinicalInvoiceDetailScreen> createState() => _InvoiceDetailState();
}

class _InvoiceDetailState extends State<ClinicalInvoiceDetailScreen> {
  late final ClinicalScopedRead<ClinicalInvoiceDetail> _read;
  bool _acting = false;

  bool get _canAct =>
      _read.current &&
      !_read.loading &&
      !_acting &&
      widget.session.saveWarning == null;

  Future<void> _action(
    ClinicalInvoiceAction action, {
    String? paymentId,
  }) async {
    if (!_canAct) return;
    final detail = _read.data;
    final offered = paymentId == null
        ? detail?.actions
        : detail?.payments.where((p) => p.id == paymentId).firstOrNull?.actions;
    if (offered?.any((a) => a.action == action.action) != true) return;
    final scope = ClinicalInvoiceActionScope(
      invoiceId: widget.id,
      action: action.action,
      paymentId: paymentId,
    );
    setState(() => _acting = true);
    String? saved;
    try {
      saved = await showClinicalForm(
        context,
        session: widget.session,
        resource: ClinicalFormResource.invoiceAction,
        id: widget.id,
        invoiceActionScope: scope,
      );
    } finally {
      if (mounted && _read.current) {
        setState(() => _acting = false);
        // A completed deletion cannot be safely queried as an existing invoice.
        if (saved != null && scope.deleting) {
          _read.clear();
          Navigator.pop(context);
        } else {
          // Also refresh after cancellation/unknown outcomes: only GET, never
          // replay a mutation or trust the descriptor used by the closed form.
          await _read.load();
        }
      }
    }
  }

  Future<void> _more() async {
    if (!_canAct) return;
    final actions =
        _read.data?.actions
            .where((a) => !{'payment_create', 'send'}.contains(a.action))
            .toList() ??
        [];
    if (actions.isEmpty) return;
    final action = await showModalBottomSheet<ClinicalInvoiceAction>(
      context: context,
      useSafeArea: true,
      isScrollControlled: true,
      showDragHandle: true,
      builder: (context) => AnimatedBuilder(
        animation: widget.session,
        builder: (context, _) => !_read.current
            ? const SizedBox.shrink()
            : ListView(
                shrinkWrap: true,
                padding: const EdgeInsets.fromLTRB(18, 0, 18, 24),
                children: [
                  const Text(
                    'Más acciones',
                    style: TextStyle(fontSize: 23, fontWeight: FontWeight.w900),
                  ),
                  _gap(),
                  for (final action in actions)
                    ListTile(
                      key: ValueKey('invoice-action-${action.action}'),
                      contentPadding: EdgeInsets.zero,
                      title: Text(
                        action.label,
                        style: TextStyle(
                          color: action.destructive
                              ? ClinicColors.danger
                              : ClinicColors.navy,
                        ),
                      ),
                      trailing: const Icon(Icons.chevron_right),
                      onTap: () {
                        if (_canAct) Navigator.pop(context, action);
                      },
                    ),
                ],
              ),
      ),
    );
    if (action != null && mounted && _canAct) await _action(action);
  }

  Widget _payment(ClinicalInvoicePayment payment) => Padding(
    padding: const EdgeInsets.only(top: 12),
    child: ClinicCard(
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          for (final section in payment.sections) ...[
            Text(
              section.title,
              style: const TextStyle(fontWeight: FontWeight.w800),
            ),
            for (final field in section.fields)
              LayoutBuilder(
                builder: (context, constraints) {
                  final value = field.label == 'Fecha'
                      ? _date(field.value)
                      : field.value;
                  if (constraints.maxWidth >= 300 &&
                      MediaQuery.textScalerOf(context).scale(14) <= 19) {
                    return _moneyRow(field.label, value);
                  }
                  return Padding(
                    padding: const EdgeInsets.symmetric(vertical: 8),
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.stretch,
                      children: [
                        Text(
                          field.label,
                          style: const TextStyle(color: ClinicColors.muted),
                        ),
                        _gap(4),
                        Text(
                          value,
                          style: const TextStyle(fontWeight: FontWeight.w800),
                        ),
                      ],
                    ),
                  );
                },
              ),
          ],
          for (final action in payment.actions)
            TextButton(
              key: ValueKey('invoice-payment-${payment.id}-${action.action}'),
              onPressed: _canAct
                  ? () => _action(action, paymentId: payment.id)
                  : null,
              child: Text(
                action.label,
                style: TextStyle(
                  color: action.destructive ? ClinicColors.danger : null,
                ),
              ),
            ),
          if (payment.canDocument)
            _InvoiceFileButtons(
              session: widget.session,
              id: widget.id,
              paymentId: payment.id,
              canView: true,
              canShare: false,
            ),
        ],
      ),
    ),
  );
  @override
  void initState() {
    super.initState();
    _read = ClinicalScopedRead(
      widget.session,
      () => widget.session.api.invoice(widget.id),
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
    animation: Listenable.merge([_read, widget.session]),
    builder: (context, _) {
      if (!_read.current) return const SizedBox.shrink();
      final detail = _read.data;
      return FractionallySizedBox(
        heightFactor: .95,
        child: ListView(
          padding: const EdgeInsets.all(18),
          children: [
            Align(
              alignment: Alignment.centerLeft,
              child: TextButton.icon(
                onPressed: _acting ? null : () => Navigator.pop(context),
                icon: const Icon(Icons.arrow_back),
                label: const Text('Volver a facturas'),
              ),
            ),
            const ClinicSectionHeader(
              eyebrow: 'Facturación',
              title: 'Tu factura',
            ),
            if (detail?.actions.any(
                  (a) => !{'payment_create', 'send'}.contains(a.action),
                ) ==
                true)
              Align(
                alignment: Alignment.centerRight,
                child: TextButton.icon(
                  key: const Key('invoice-more-actions'),
                  onPressed: _canAct ? _more : null,
                  icon: const Icon(Icons.more_vert),
                  label: const Text('Más acciones'),
                ),
              ),
            _gap(),
            if (_read.loading) const LinearProgressIndicator(),
            if (_read.failure != null) ...[
              _notice(_read.failure!.message, error: true),
              OutlinedButton(
                onPressed: _read.load,
                child: const Text('Volver a consultar'),
              ),
            ],
            if (detail != null) ...[
              ClinicCard(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.stretch,
                  children: [
                    const Text(
                      'NÚMERO DE FACTURA',
                      style: TextStyle(
                        color: ClinicColors.muted,
                        fontSize: 11,
                        fontWeight: FontWeight.w800,
                      ),
                    ),
                    _gap(7),
                    Text(
                      detail.summary.number.isEmpty
                          ? 'Sin número · Borrador'
                          : detail.summary.number,
                      style: const TextStyle(
                        fontSize: 21,
                        fontWeight: FontWeight.w900,
                      ),
                    ),
                    _gap(),
                    ClinicStatusChip(
                      label: detail.summary.stateLabel.toUpperCase(),
                      color: detail.summary.state == 'anulada'
                          ? ClinicColors.danger
                          : ClinicColors.navy2,
                    ),
                    _moneyRow('Fecha', _date(detail.summary.date)),
                    _moneyRow(
                      'Total',
                      invoiceMoney(
                        detail.summary.total,
                        detail.summary.currency,
                      ),
                      total: true,
                    ),
                    if (detail.summary.state == 'anulada')
                      _notice(
                        'Esta factura está ANULADA. Su anulación y motivo se conservan en el historial.',
                        error: true,
                      ),
                    _gap(),
                    _InvoiceFileButtons(
                      session: widget.session,
                      id: widget.id,
                      canView: detail.summary.canDocument,
                      canShare: detail.summary.canShare,
                      canTicket: detail.canTicket,
                    ),
                    for (final action in detail.actions.where(
                      (a) => a.action == 'send',
                    )) ...[
                      _gap(7),
                      OutlinedButton.icon(
                        key: const Key('invoice-send-whatsapp'),
                        onPressed: _canAct ? () => _action(action) : null,
                        icon: const Icon(Icons.send_outlined),
                        label: Text(action.label),
                      ),
                    ],
                    if (detail.delivery != null) ...[
                      _gap(7),
                      _notice(
                        detail.delivery!.label,
                        error: detail.delivery!.status == 'unknown',
                      ),
                    ],
                  ],
                ),
              ),
              _gap(),
              for (final section in detail.sections) ...[
                ClinicCard(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.stretch,
                    children: [
                      Text(
                        section.title,
                        style: const TextStyle(
                          fontWeight: FontWeight.w900,
                          fontSize: 17,
                        ),
                      ),
                      _gap(),
                      for (final field in section.fields) ...[
                        Text(
                          field.label,
                          style: const TextStyle(
                            color: ClinicColors.muted,
                            fontSize: 12,
                          ),
                        ),
                        _gap(4),
                        Text(field.value, style: const TextStyle(height: 1.45)),
                        _gap(),
                      ],
                    ],
                  ),
                ),
                _gap(),
              ],
              if (detail.canUsePayments)
                ClinicCard(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.stretch,
                    children: [
                      const Text(
                        'Cobros de esta factura',
                        style: TextStyle(
                          fontWeight: FontWeight.w900,
                          fontSize: 17,
                        ),
                      ),
                      for (final action in detail.actions.where(
                        (a) => a.action == 'payment_create',
                      )) ...[
                        _gap(),
                        FilledButton(
                          key: const Key('invoice-register-payment'),
                          onPressed: _canAct ? () => _action(action) : null,
                          child: Text(action.label),
                        ),
                      ],
                      if (detail.payments.isEmpty) ...[
                        _gap(),
                        const Text('Todavía no hay cobros registrados.'),
                      ] else
                        ExpansionTile(
                          tilePadding: EdgeInsets.zero,
                          title: Text(
                            'Cobros registrados · ${detail.payments.length}',
                          ),
                          children: [
                            for (final payment in detail.payments)
                              _payment(payment),
                          ],
                        ),
                      _gap(),
                      const Text(
                        'Las correcciones de cobros utilizan el procesamiento y los permisos existentes. No son una edición únicamente documental del recibo.',
                        style: TextStyle(
                          color: ClinicColors.muted,
                          height: 1.5,
                        ),
                      ),
                    ],
                  ),
                ),
            ],
            _gap(25),
          ],
        ),
      );
    },
  );
}

class _InvoiceFileButtons extends StatefulWidget {
  const _InvoiceFileButtons({
    required this.session,
    required this.id,
    required this.canView,
    required this.canShare,
    this.canTicket = false,
    this.compact = false,
    this.paymentId,
  });
  final ClinicalSessionController session;
  final String id;
  final String? paymentId;
  final bool canView, canShare, canTicket, compact;
  @override
  State<_InvoiceFileButtons> createState() => _InvoiceFileButtonsState();
}

class _InvoiceFileButtonsState extends State<_InvoiceFileButtons> {
  bool _busy = false;
  String? _error;
  late final int _scope;
  @override
  void initState() {
    super.initState();
    _scope = widget.session.generation;
    widget.session.addListener(_privacy);
  }

  bool get _current =>
      mounted && widget.session.ready && widget.session.generation == _scope;
  void _privacy() {
    if (!_current && mounted) setState(() => _error = null);
  }

  @override
  void dispose() {
    widget.session.removeListener(_privacy);
    _error = null;
    super.dispose();
  }

  Future<void> _file(bool share, {String kind = 'pdf'}) async {
    if (_busy ||
        !_current ||
        (share ? !widget.canShare : !widget.canView) ||
        (kind == 'ticket' && !widget.canTicket)) {
      return;
    }
    setState(() {
      _busy = true;
      _error = null;
    });
    ClinicalDownloadedFile? file;
    try {
      file = widget.paymentId == null
          ? await widget.session.api.invoiceDocument(widget.id, kind: kind)
          : await widget.session.api.invoicePaymentReceipt(
              widget.id,
              widget.paymentId!,
            );
      if (!_current) return;
      final opened = file;
      await widget.session.runNativeFileInteraction<void>(
        () => share
            ? ClinicalFiles.share(opened.bytes, opened.mime, opened.name)
            : ClinicalFiles.view(opened.bytes, opened.mime, opened.name),
      );
    } catch (error) {
      if (error is ClinicalFailure && error.endsSession) {
        widget.session.invalidate(error);
      } else if (_current) {
        setState(
          () => _error = error is ClinicalFailure
              ? error.message
              : error is ClinicalFileFailure
              ? error.message
              : 'No se pudo abrir el archivo.',
        );
      }
    } finally {
      file?.clear();
      if (!share &&
          widget.session.generation == _scope &&
          !widget.session.nativeFileInteractionActive) {
        await ClinicalFiles.clear(preserveExports: true);
      }
      if (mounted) setState(() => _busy = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    if (!_current) return const SizedBox.shrink();
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        if (widget.canView)
          FilledButton(
            onPressed: _busy ? null : () => _file(false),
            child: Text(
              _busy
                  ? 'Abriendo…'
                  : widget.paymentId != null
                  ? 'Ver recibo'
                  : widget.compact
                  ? 'Ver PDF'
                  : 'Abrir PDF',
            ),
          ),
        if (widget.canShare) ...[
          _gap(7),
          OutlinedButton.icon(
            onPressed: _busy ? null : () => _file(true),
            icon: const Icon(Icons.share_outlined),
            label: const Text('Compartir PDF'),
          ),
        ],
        if (widget.canTicket) ...[
          _gap(7),
          OutlinedButton(
            onPressed: _busy ? null : () => _file(false, kind: 'ticket'),
            child: const Text('Ver comprobante PDF'),
          ),
        ],
        if (_error != null) ...[_gap(7), _notice(_error!, error: true)],
      ],
    );
  }
}

class _InvoiceProductForm extends StatefulWidget {
  const _InvoiceProductForm({required this.session, required this.initialName});
  final ClinicalSessionController session;
  final String initialName;
  @override
  State<_InvoiceProductForm> createState() => _InvoiceProductFormState();
}

class _InvoiceProductFormState extends State<_InvoiceProductForm> {
  late final int _scope;
  ClinicalFormDefinition? _definition;
  final _text = <String, TextEditingController>{};
  final _values = <String, Object?>{};
  final _relations = <String, List<ClinicalRelationOption>>{};
  bool _loading = true, _saving = false, _ambiguous = false, _dirty = false;
  String? _error;
  final _errors = <String, List<String>>{};
  bool get _current =>
      mounted && widget.session.ready && widget.session.generation == _scope;
  @override
  void initState() {
    super.initState();
    _scope = widget.session.generation;
    widget.session.addListener(_privacy);
    unawaited(_load());
  }

  void _privacy() {
    if (_current) return;
    for (final c in _text.values) {
      c.clear();
    }
    _values.clear();
    _definition = null;
    _error = null;
    _errors.clear();
    if (mounted) setState(() {});
  }

  @override
  void dispose() {
    widget.session.removeListener(_privacy);
    for (final c in _text.values) {
      c.clear();
      c.dispose();
    }
    _text.clear();
    _values.clear();
    _definition = null;
    super.dispose();
  }

  Future<void> _load() async {
    try {
      final form = await widget.session.api.invoiceProductForm();
      if (!_current) return;
      _definition = form;
      for (final field in form.fields) {
        _values[field.name] = field.value;
        if (!{'boolean', 'choice', 'relation'}.contains(field.type)) {
          var value = '${field.value ?? ''}';
          if (field.name == 'nombre' &&
              widget.initialName.isNotEmpty &&
              !RegExp(r'^\d{5,}$').hasMatch(widget.initialName)) {
            value = widget.initialName;
          }
          if (field.name == 'codigo' &&
              RegExp(r'^\d{5,}$').hasMatch(widget.initialName)) {
            value = widget.initialName;
          }
          _values[field.name] = value;
          _text[field.name] = TextEditingController(text: value);
        }
        if (field.type == 'relation' && !field.readOnly) {
          final options = <ClinicalRelationOption>[];
          int? page = 1;
          while (page != null) {
            final result = await widget.session.api.formOptions(
              ClinicalFormResource.workspace,
              field: field.name,
              workspaceScope: clinicalInvoiceProductScope,
              page: page,
            );
            if (!_current) return;
            options.addAll(result.items);
            page = result.nextPage;
            if (options.length > 1000 ||
                options.map((v) => v.id).toSet().length != options.length) {
              throw const ClinicalFailure('invalid_response');
            }
          }
          _relations[field.name] = options;
          if (field.value is ClinicalRelationOption) {
            _values[field.name] = (field.value as ClinicalRelationOption).id;
          }
        }
      }
    } catch (error) {
      if (error is ClinicalFailure && error.endsSession) {
        widget.session.invalidate(error);
      } else if (_current) {
        _error = error is ClinicalFailure
            ? error.message
            : 'No se pudo cargar el formulario.';
      }
    } finally {
      if (_current) setState(() => _loading = false);
    }
  }

  Future<void> _close() async {
    if (_saving) return;
    if (_dirty && !_ambiguous) {
      final discard = await showDialog<bool>(
        context: context,
        builder: (context) => AlertDialog(
          title: const Text('¿Descartar el producto?'),
          content: const Text(
            'La factura y sus conceptos se conservan. Este producto no se guardará.',
          ),
          actions: [
            TextButton(
              onPressed: () => Navigator.pop(context, false),
              child: const Text('Seguir editando'),
            ),
            TextButton(
              onPressed: () => Navigator.pop(context, true),
              child: const Text('Descartar'),
            ),
          ],
        ),
      );
      if (discard != true) return;
    }
    if (mounted && _current) Navigator.pop(context);
  }

  Future<void> _save() async {
    if (!_current ||
        _saving ||
        _ambiguous ||
        _definition == null ||
        widget.session.saveWarning != null) {
      return;
    }
    setState(() {
      _saving = true;
      _error = null;
      _errors.clear();
    });
    final intent = widget.session.beginNativeSave(
      ClinicalFormResource.workspace,
    );
    try {
      final fields = <String, Object?>{
        for (final f in _definition!.fields.where((f) => !f.readOnly))
          f.name: _values[f.name] ?? '',
      };
      final product = await widget.session.api.saveInvoiceProduct(
        _definition!,
        fields,
      );
      widget.session.finishNativeSave(intent, confirmed: true);
      if (mounted && _current) Navigator.pop(context, product);
    } on ClinicalValidationFailure catch (error) {
      widget.session.finishNativeSave(intent, confirmed: true);
      if (_current) {
        _errors.addAll(error.fieldErrors);
        _error = error.nonFieldErrors.join('\n');
      }
    } catch (error) {
      final safe = error is ClinicalFailure
          ? error
          : const ClinicalFailure('network_unavailable');
      final uncertain =
          safe.code == 'network_unavailable' ||
          safe.code == 'invalid_response' ||
          safe.status == 0 ||
          safe.status >= 500;
      widget.session.finishNativeSave(intent, confirmed: !uncertain);
      if (safe.endsSession) {
        widget.session.invalidate(safe);
      } else if (_current) {
        _ambiguous = uncertain;
        _error = uncertain
            ? 'El producto quedó sin confirmar. No se reintentará automáticamente. Cerrá y revisá el resultado antes de continuar.'
            : safe.message;
      }
    } finally {
      if (_current) setState(() => _saving = false);
    }
  }

  Widget _field(ClinicalFormField field) {
    final inventoryOnly =
        field.name.startsWith('warehouse_') ||
        {'lote_inicial', 'vencimiento_lote'}.contains(field.name);
    if (inventoryOnly && _values['controla_inventario'] != true) {
      return const SizedBox.shrink();
    }
    final condition = field.enabledIf;
    final visible =
        condition == null || _values[condition.field] == condition.value;
    if (!visible) return const SizedBox.shrink();
    final enabled =
        !_saving &&
        !_ambiguous &&
        !field.readOnly &&
        !(field.name == 'controla_inventario' &&
            _values['tipo_item'] == 'servicio');
    final error = _errors[field.name]?.join('\n');
    void change(Object? v) {
      setState(() {
        _values[field.name] = v;
        _dirty = true;
        if (field.name == 'tipo_item' && v == 'servicio') {
          _values['controla_inventario'] = false;
        }
      });
    }

    Widget input;
    if (field.type == 'boolean') {
      input = CheckboxListTile(
        contentPadding: EdgeInsets.zero,
        title: Text(field.label),
        value: _values[field.name] == true,
        onChanged: enabled ? (v) => change(v ?? false) : null,
      );
    } else if (field.type == 'choice') {
      final value = '${_values[field.name] ?? ''}';
      input = DropdownButtonFormField<String>(
        key: ValueKey('invoice-product-${field.name}-$value'),
        initialValue: field.choices.any((c) => c.value == value) ? value : null,
        isExpanded: true,
        decoration: InputDecoration(labelText: field.label, errorText: error),
        items: [
          for (final c in field.choices)
            DropdownMenuItem(value: c.value, child: Text(c.label)),
        ],
        onChanged: enabled ? change : null,
      );
    } else if (field.type == 'relation') {
      final options =
          _relations[field.name] ?? const <ClinicalRelationOption>[];
      final value = '${_values[field.name] ?? ''}';
      input = DropdownButtonFormField<String>(
        key: ValueKey('invoice-product-${field.name}-$value'),
        initialValue: options.any((c) => c.id == value) ? value : null,
        isExpanded: true,
        decoration: InputDecoration(labelText: field.label, errorText: error),
        items: [
          for (final option in options)
            DropdownMenuItem(value: option.id, child: Text(option.label)),
        ],
        onChanged: enabled ? change : null,
      );
    } else {
      input = TextField(
        key: ValueKey('invoice-product-${field.name}'),
        controller: _text[field.name],
        enabled: enabled,
        readOnly: field.type == 'date',
        maxLength: field.maxLength,
        maxLines: field.type == 'textarea' ? 4 : 1,
        keyboardType: field.type == 'decimal'
            ? const TextInputType.numberWithOptions(decimal: true)
            : field.type == 'date'
            ? TextInputType.datetime
            : TextInputType.text,
        decoration: InputDecoration(
          labelText: field.label,
          errorText: error,
          helperText: field.helpText,
        ),
        onChanged: change,
        onTap: field.type == 'date' && enabled
            ? () async {
                final date = await showDatePicker(
                  context: context,
                  initialDate:
                      DateTime.tryParse('${_values[field.name] ?? ''}') ??
                      DateTime.now(),
                  firstDate: DateTime(1900),
                  lastDate: DateTime(2200),
                );
                if (date != null && mounted && _current) {
                  final value =
                      '${date.year.toString().padLeft(4, '0')}-${date.month.toString().padLeft(2, '0')}-${date.day.toString().padLeft(2, '0')}';
                  _text[field.name]!.text = value;
                  change(value);
                }
              }
            : null,
      );
    }
    return Padding(padding: const EdgeInsets.only(bottom: 13), child: input);
  }

  @override
  Widget build(BuildContext context) {
    if (!_current) return const SizedBox.shrink();
    return PopScope(
      canPop: false,
      onPopInvokedWithResult: (popped, _) {
        if (!popped) unawaited(_close());
      },
      child: FractionallySizedBox(
        heightFactor: .96,
        child: ListView(
          padding: EdgeInsets.fromLTRB(
            18,
            18,
            18,
            24 + MediaQuery.viewInsetsOf(context).bottom,
          ),
          children: [
            Align(
              alignment: Alignment.centerLeft,
              child: TextButton.icon(
                onPressed: _saving ? null : _close,
                icon: const Icon(Icons.arrow_back),
                label: const Text('Volver a la factura'),
              ),
            ),
            const ClinicSectionHeader(
              eyebrow: 'Facturación rápida',
              title: 'Nuevo producto o servicio',
            ),
            _gap(),
            if (_loading) const LinearProgressIndicator(),
            if (_error != null) ...[_notice(_error!, error: true), _gap()],
            for (final section
                in _definition?.sections ?? const <ClinicalFormSection>[]) ...[
              ClinicCard(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.stretch,
                  children: [
                    Text(
                      section.title,
                      style: const TextStyle(fontWeight: FontWeight.w900),
                    ),
                    _gap(),
                    for (final field in section.fields) _field(field),
                  ],
                ),
              ),
              _gap(),
            ],
            FilledButton(
              onPressed: _definition == null || _saving || _ambiguous
                  ? null
                  : _save,
              child: Text(
                _saving
                    ? 'Guardando producto…'
                    : 'Guardar y agregar a la factura',
              ),
            ),
          ],
        ),
      ),
    );
  }
}
