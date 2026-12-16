import 'dart:async';

import 'package:flutter/material.dart';

import '../clinical_api.dart';
import '../clinical_product_models.dart';
import '../clinical_record_state.dart';
import '../clinical_record_models.dart';
import '../clinical_state.dart';
import '../theme.dart';
import '../widgets.dart';
import 'clinical_record_screen.dart';

Future<void> showProductHistory(
  BuildContext context, {
  required ClinicalSessionController session,
  String? productId,
}) => showModalBottomSheet<void>(
  context: context,
  isScrollControlled: true,
  useSafeArea: true,
  showDragHandle: true,
  builder: (_) =>
      ClinicalProductHistoryScreen(session: session, productId: productId),
);

class ClinicalProductHistoryScreen extends StatefulWidget {
  const ClinicalProductHistoryScreen({
    super.key,
    required this.session,
    this.productId,
  });
  final ClinicalSessionController session;
  final String? productId;
  @override
  State<ClinicalProductHistoryScreen> createState() => _HistoryState();
}

class _HistoryState extends State<ClinicalProductHistoryScreen> {
  late final ClinicalScopedRead<ClinicalInventoryHistory> _read;
  String _type = '', _from = '', _to = '';
  int _page = 1;
  @override
  void initState() {
    super.initState();
    _read = ClinicalScopedRead(
      widget.session,
      () => widget.session.api.productHistory(
        productId: widget.productId,
        type: _type,
        dateFrom: _from,
        dateTo: _to,
        page: _page,
      ),
    );
    if (widget.session.bootstrap!.capabilities.allows('inventory_history_read')) {
      unawaited(_read.load());
    }
  }

  @override
  void dispose() {
    _read.dispose();
    super.dispose();
  }

  Future<void> _date(bool from) async {
    final prior = from ? _from : _to;
    final selected = prior.isEmpty ? DateTime.now() : DateTime.parse(prior);
    final day = await showDatePicker(
      context: context,
      initialDate: selected,
      firstDate: DateTime(1900),
      lastDate: DateTime(2200),
      helpText: from ? 'Desde' : 'Hasta',
      cancelText: 'Cancelar',
      confirmText: 'Aplicar',
    );
    if (!mounted || !_read.current || day == null) return;
    final value =
        '${day.year.toString().padLeft(4, '0')}-${day.month.toString().padLeft(2, '0')}-${day.day.toString().padLeft(2, '0')}';
    final first = from ? value : _from, last = from ? _to : value;
    if (first.isNotEmpty && last.isNotEmpty && first.compareTo(last) > 0) {
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(
          content: Text('La fecha inicial no puede ser posterior a la final.'),
        ),
      );
      return;
    }
    setState(() {
      if (from) {
        _from = value;
      } else {
        _to = value;
      }
      _page = 1;
    });
    await _read.load();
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
                const Expanded(
                  child: Text(
                    'Historial de inventario',
                    style: TextStyle(fontSize: 24, fontWeight: FontWeight.w800),
                  ),
                ),
                IconButton(
                  tooltip: 'Cerrar historial de inventario',
                  onPressed: () => Navigator.pop(context),
                  icon: const Icon(Icons.close),
                ),
              ],
            ),
            Text(
              widget.session.bootstrap!.company.name,
              style: const TextStyle(color: ClinicColors.muted),
            ),
            const SizedBox(height: 12),
            if (widget.session.bootstrap!.capabilities.allows(
              'inventory_history_read',
            )) ...[
              if (value != null)
                DropdownButtonFormField<String>(
                  key: const Key('inventory-history-type'),
                  initialValue: _type,
                  isExpanded: true,
                  decoration: const InputDecoration(
                    labelText: 'Tipo de movimiento',
                  ),
                  items: [
                    const DropdownMenuItem(value: '', child: Text('Todos')),
                    for (final type in value.types)
                      DropdownMenuItem(
                        value: type.value,
                        child: Text(type.label),
                      ),
                  ],
                  onChanged: (type) {
                    if (type != null) {
                      setState(() {
                        _type = type;
                        _page = 1;
                      });
                      unawaited(_read.load());
                    }
                  },
                ),
              const SizedBox(height: 10),
              Wrap(
                spacing: 8,
                runSpacing: 8,
                children: [
                  OutlinedButton(
                    key: const Key('inventory-history-from'),
                    onPressed: () => _date(true),
                    child: Text(
                      _from.isEmpty
                          ? 'Desde'
                          : clinicShortDate(DateTime.parse(_from)),
                    ),
                  ),
                  OutlinedButton(
                    key: const Key('inventory-history-to'),
                    onPressed: () => _date(false),
                    child: Text(
                      _to.isEmpty
                          ? 'Hasta'
                          : clinicShortDate(DateTime.parse(_to)),
                    ),
                  ),
                  if (_from.isNotEmpty || _to.isNotEmpty)
                    TextButton(
                      onPressed: () {
                        setState(() {
                          _from = '';
                          _to = '';
                          _page = 1;
                        });
                        unawaited(_read.load());
                      },
                      child: const Text('Limpiar fechas'),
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
                Padding(
                  padding: const EdgeInsets.symmetric(vertical: 12),
                  child: ClinicCard(
                    child: Text(
                      '${value.total} registros · ${value.entries} de entrada · ${value.exits} de salida\nLos conteos representan movimientos, no unidades ni importes.',
                      style: const TextStyle(height: 1.5),
                    ),
                  ),
                ),
                if (value.items.isEmpty)
                  const ClinicCard(
                    child: Text('No hay movimientos en esta selección.'),
                  ),
                for (final row in value.items)
                  Padding(
                    padding: const EdgeInsets.only(bottom: 12),
                    child: ClinicalReadSectionCard(
                      key: ValueKey(
                        'inventory-movement-${row.origin}-${row.id}',
                      ),
                      section: ClinicalReadSection(row.productName, [
                        ClinicalReadValue(
                          'Fecha',
                          '${clinicShortDate(DateTime.parse(row.occurredAt))} · ${clinicTime(DateTime.parse(row.occurredAt), wallClock: true)}',
                        ),
                        ClinicalReadValue('Tipo', row.typeLabel),
                        ClinicalReadValue('Bodega', row.warehouse),
                        ClinicalReadValue('Cantidad', row.quantity),
                        ClinicalReadValue('Antes', row.before),
                        ClinicalReadValue('Después', row.after),
                        if (row.lotNumber != null)
                          ClinicalReadValue('Lote', row.lotNumber!),
                        if (row.expiry != null)
                          ClinicalReadValue(
                            'Vencimiento',
                            clinicShortDate(DateTime.parse(row.expiry!)),
                          ),
                        ClinicalReadValue('Referencia', row.reference),
                        ClinicalReadValue('Observación', row.observation),
                        ClinicalReadValue('Usuario', row.actor),
                      ]),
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
            ] else
              const ClinicCard(
                child: Text(
                  'El historial no está disponible con tus permisos actuales.',
                ),
              ),
          ],
        ),
      );
    },
  );
}
