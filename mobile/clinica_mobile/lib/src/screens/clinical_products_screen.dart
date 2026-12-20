import 'dart:async';

import 'package:flutter/material.dart';

import '../clinical_api.dart';
import '../clinical_form_models.dart';
import '../clinical_product_models.dart';
import '../clinical_record_state.dart';
import '../clinical_state.dart';
import '../theme.dart';
import '../widgets.dart';
import 'clinical_form_screen.dart';
import 'clinical_record_screen.dart';
import 'clinical_product_history_screen.dart';
import 'clinical_photos_screen.dart';

const stockOperationLabels = {
  'lot': 'Registrar lote nuevo',
  'entry': 'Registrar entrada',
  'adjust': 'Ajustar existencia',
  'transfer': 'Transferencia rápida',
};

bool canStockOperation(ClinicalSessionController session, String operation) =>
    session.ready &&
    session.bootstrap!.capabilities.allows(
      'stock_${operation == 'lot' ? 'lot_create' : operation}',
    );

Future<String?> showStockOperation(
  BuildContext context, {
  required ClinicalSessionController session,
  required String operation,
  String? productId,
}) async {
  if (!canStockOperation(session, operation)) return null;
  if (session.saveWarning?.resource == ClinicalFormResource.stockOperation) {
    ScaffoldMessenger.of(context).showSnackBar(
      const SnackBar(
        content: Text('Primero revisá el guardado anterior de inventario.'),
      ),
    );
    return null;
  }
  return showClinicalForm(
    context,
    session: session,
    resource: ClinicalFormResource.stockOperation,
    id: productId,
    stockScope: ClinicalStockScope(operation: operation, productId: productId),
  );
}

Future<void> showClinicalProducts(
  BuildContext context, {
  required ClinicalSessionController session,
  String? mode,
}) => showModalBottomSheet<void>(
  context: context,
  isScrollControlled: true,
  useSafeArea: true,
  builder: (_) => FractionallySizedBox(
    heightFactor: .96,
    child: ClinicalProductsScreen(
      session: session,
      initialMode: mode,
      onBack: () => Navigator.pop(context),
    ),
  ),
);

class ClinicalProductsScreen extends StatefulWidget {
  const ClinicalProductsScreen({
    super.key,
    required this.session,
    required this.onBack,
    this.initialMode,
  });
  final ClinicalSessionController session;
  final VoidCallback onBack;
  final String? initialMode;
  @override
  State<ClinicalProductsScreen> createState() => _ProductsState();
}

class _ProductsState extends State<ClinicalProductsScreen> {
  final _search = TextEditingController();
  late final ClinicalScopedRead<ClinicalProductPage> _read;
  String _mode = 'catalog', _filter = 'all', _query = '';
  int _page = 1;
  Timer? _debounce;
  bool _editing = false;
  bool get _canRead =>
      widget.session.bootstrap?.capabilities.allows(
        _mode == 'stock' ? 'inventory_read' : 'products_read',
      ) ==
      true;
  @override
  void initState() {
    super.initState();
    _mode =
        widget.initialMode ??
        (widget.session.bootstrap?.capabilities.allows('inventory_read') == true
            ? 'stock'
            : 'catalog');
    _read = ClinicalScopedRead(
      widget.session,
      () => widget.session.api.products(
        mode: _mode,
        query: _query,
        filter: _filter,
        page: _page,
      ),
    );
    widget.session.addListener(_privacy);
    if (_canRead) unawaited(_read.load());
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

  Future<void> _edit({String? id}) async {
    if (_editing || !_read.current) return;
    final cap = id == null ? 'product_create' : 'product_edit';
    if (!widget.session.bootstrap!.capabilities.allows(cap)) return;
    if (widget.session.saveWarning?.resource == ClinicalFormResource.product) {
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(
          content: Text('Primero revisá el guardado anterior de producto.'),
        ),
      );
      return;
    }
    setState(() => _editing = true);
    try {
      final saved = await showClinicalForm(
        context,
        session: widget.session,
        resource: ClinicalFormResource.product,
        id: id,
      );
      if (mounted && _read.current) {
        if (_canRead) await _read.load();
        if (saved != null && mounted) {
          ScaffoldMessenger.of(
            context,
          ).showSnackBar(const SnackBar(content: Text('Producto guardado.')));
        }
      }
    } finally {
      if (mounted) setState(() => _editing = false);
    }
  }

  Future<void> _operation(String operation) async {
    if (_editing || !_read.current) return;
    setState(() => _editing = true);
    try {
      await showStockOperation(
        context,
        session: widget.session,
        operation: operation,
      );
      if (mounted && _read.current && _canRead) await _read.load();
    } finally {
      if (mounted) setState(() => _editing = false);
    }
  }

  Future<void> _detail(ClinicalProduct item) async {
    if (!item.canOpenDetail || !_read.current) return;
    await showModalBottomSheet<void>(
      context: context,
      isScrollControlled: true,
      useSafeArea: true,
      showDragHandle: true,
      builder: (_) =>
          _ProductDetail(session: widget.session, id: item.id, mode: _mode),
    );
    if (mounted && _read.current && _canRead) await _read.load();
  }

  @override
  Widget build(BuildContext context) => AnimatedBuilder(
    animation: _read,
    builder: (context, _) {
      if (!_read.current) {
        return const Center(
          child: Text(
            'El acceso cambió. Los datos de productos se quitaron de la pantalla.',
          ),
        );
      }
      final caps = widget.session.bootstrap!.capabilities, data = _read.data;
      return ListView(
        padding: const EdgeInsets.all(16),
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
                const Text(
                  'Productos',
                  style: TextStyle(
                    color: Colors.white,
                    fontSize: 28,
                    fontWeight: FontWeight.w800,
                  ),
                ),
                const SizedBox(height: 8),
                Text(
                  _canRead
                      ? (_mode == 'stock'
                            ? 'Existencias, bodegas, lotes y vencimientos de la empresa activa.'
                            : 'Catálogo de productos y servicios con los datos autorizados.')
                      : 'Usá las operaciones autorizadas. Esta vista no consulta el catálogo ni las existencias.',
                  style: const TextStyle(color: Colors.white70, height: 1.5),
                ),
              ],
            ),
          ),
          const SizedBox(height: 14),
          if (caps.allows('products_read') && caps.allows('inventory_read'))
            Wrap(
              spacing: 10,
              children: [
                for (final mode in ['catalog', 'stock'])
                  ChoiceChip(
                    key: ValueKey('products-mode-$mode'),
                    label: Text(mode == 'catalog' ? 'Catálogo' : 'Existencias'),
                    selected: _mode == mode,
                    onSelected: (_) {
                      setState(() {
                        _mode = mode;
                        _filter = 'all';
                        _page = 1;
                      });
                      unawaited(_read.load());
                    },
                  ),
              ],
            ),
          if (caps.allows('product_create'))
            Padding(
              padding: const EdgeInsets.only(top: 12),
              child: FilledButton.icon(
                key: const Key('create-native-product'),
                onPressed: _editing ? null : () => _edit(),
                icon: const Icon(Icons.add),
                label: const Text('Crear producto'),
              ),
            ),
          if (caps.allows('inventory_history_read'))
            Padding(
              padding: const EdgeInsets.only(top: 12),
              child: OutlinedButton.icon(
                key: const Key('products-history'),
                onPressed: () =>
                    showProductHistory(context, session: widget.session),
                icon: const Icon(Icons.history),
                label: const Text('Historial de inventario'),
              ),
            ),
          for (final operation in clinicalStockOperations)
            if (canStockOperation(widget.session, operation))
              Padding(
                padding: const EdgeInsets.only(top: 10),
                child: OutlinedButton.icon(
                  key: ValueKey('products-stock-$operation'),
                  onPressed: _editing ? null : () => _operation(operation),
                  icon: const Icon(Icons.inventory_2_outlined),
                  label: Text(stockOperationLabels[operation]!),
                ),
              ),
          if (_canRead) ...[
            const SizedBox(height: 16),
            TextField(
              key: const Key('native-product-search'),
              controller: _search,
              maxLength: 100,
              decoration: const InputDecoration(
                labelText: 'Buscar producto',
                hintText: 'Nombre o código',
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
            if (_mode == 'stock')
              Padding(
                padding: const EdgeInsets.only(top: 12),
                child: Wrap(
                  spacing: 8,
                  runSpacing: 6,
                  children: [
                    for (final pair in {
                      'all': 'Todos',
                      'low': 'Stock bajo',
                      'empty': 'Sin stock',
                      'expiring': 'Próximos a vencer',
                    }.entries)
                      ChoiceChip(
                        key: ValueKey('native-stock-filter-${pair.key}'),
                        label: Text(pair.value),
                        selected: _filter == pair.key,
                        onSelected: (_) {
                          _debounce?.cancel();
                          setState(() {
                            _filter = pair.key;
                            _page = 1;
                          });
                          unawaited(_read.load());
                        },
                      ),
                  ],
                ),
              ),
            const SizedBox(height: 14),
            ClinicReadFeedback(
              status: ClinicReadStatus(
                loading: _read.loading,
                error: _read.failure?.message,
                onRetry: _read.load,
              ),
            ),
            if (data != null) ...[
              Text(
                '${data.total} productos',
                style: const TextStyle(color: ClinicColors.muted),
              ),
              if (data.items.isEmpty)
                const Padding(
                  padding: EdgeInsets.only(top: 12),
                  child: ClinicCard(
                    child: Text('No hay productos en esta búsqueda.'),
                  ),
                ),
              for (final item in data.items)
                Padding(
                  padding: const EdgeInsets.only(top: 12),
                  child: ClinicCard(
                    key: ValueKey('native-product-${item.id}'),
                    onTap: item.canOpenDetail ? () => _detail(item) : null,
                    child: ProductSummaryCard(product: item),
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
        ],
      );
    },
  );
}

class ProductSummaryCard extends StatelessWidget {
  const ProductSummaryCard({super.key, required this.product});
  final ClinicalProduct product;
  @override
  Widget build(BuildContext context) => Column(
    crossAxisAlignment: CrossAxisAlignment.start,
    children: [
      Text(
        product.name,
        style: const TextStyle(fontSize: 20, fontWeight: FontWeight.w800),
      ),
      if (product.code.isNotEmpty)
        Text(product.code, style: const TextStyle(color: ClinicColors.muted)),
      const SizedBox(height: 10),
      if (product.mode == 'catalog') ...[
        Text(product.kindLabel ?? ''),
        Text('Precio: ${product.price}'),
        if (product.active == false) const ClinicStatusChip(label: 'Inactivo'),
      ] else ...[
        Text(
          'Existencia total: ${product.total} ${product.unitLabel}',
          style: const TextStyle(fontWeight: FontWeight.w800),
        ),
        const SizedBox(height: 8),
        Wrap(
          spacing: 8,
          runSpacing: 6,
          children: [
            ClinicStatusChip(
              label: product.empty
                  ? 'Sin existencia'
                  : product.low
                  ? 'Stock bajo'
                  : 'Stock normal',
            ),
            if (product.expired)
              const ClinicStatusChip(
                label: 'Lote vencido',
                icon: Icons.warning_amber_outlined,
              ),
            if (product.expiring)
              const ClinicStatusChip(
                label: 'Próximo a vencer',
                icon: Icons.schedule,
              ),
          ],
        ),
        if (product.nextExpiry != null)
          Text(
            'Vencimiento más próximo: ${clinicShortDate(DateTime.parse(product.nextExpiry!))}',
          ),
      ],
    ],
  );
}

class _ProductDetail extends StatefulWidget {
  const _ProductDetail({
    required this.session,
    required this.id,
    required this.mode,
  });
  final ClinicalSessionController session;
  final String id, mode;
  @override
  State<_ProductDetail> createState() => _ProductDetailState();
}

class _ProductDetailState extends State<_ProductDetail> {
  late final ClinicalScopedRead<ClinicalProductDetail> _read;
  bool _editing = false;
  @override
  void initState() {
    super.initState();
    _read = ClinicalScopedRead(
      widget.session,
      () => widget.session.api.product(widget.id, mode: widget.mode),
    );
    unawaited(_read.load());
  }

  @override
  void dispose() {
    _read.dispose();
    super.dispose();
  }

  Future<void> _edit() async {
    if (_editing ||
        !_read.current ||
        !widget.session.bootstrap!.capabilities.allows('product_edit')) {
      return;
    }
    if (widget.session.saveWarning?.resource == ClinicalFormResource.product) {
      return;
    }
    setState(() => _editing = true);
    try {
      await showClinicalForm(
        context,
        session: widget.session,
        resource: ClinicalFormResource.product,
        id: widget.id,
      );
      if (mounted && _read.current) await _read.load();
    } finally {
      if (mounted) setState(() => _editing = false);
    }
  }

  Future<void> _operation(String operation) async {
    if (_editing || !_read.current) return;
    setState(() => _editing = true);
    try {
      await showStockOperation(
        context,
        session: widget.session,
        operation: operation,
        productId: widget.id,
      );
      if (mounted && _read.current) await _read.load();
    } finally {
      if (mounted) setState(() => _editing = false);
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
                    value?.product.name ?? 'Producto',
                    style: const TextStyle(
                      fontSize: 24,
                      fontWeight: FontWeight.w800,
                    ),
                  ),
                ),
                IconButton(
                  tooltip: 'Cerrar producto',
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
              ClinicCard(child: ProductSummaryCard(product: value.product)),
              if (value.photos != null &&
                  canOpenClinicalPhotos(widget.session, value.photos!))
                Padding(
                  padding: const EdgeInsets.only(top: 12),
                  child: OutlinedButton.icon(
                    key: const Key('product-photos'),
                    onPressed: _editing
                        ? null
                        : () async {
                            setState(() => _editing = true);
                            try {
                              await showClinicalPhotos(
                                context,
                                session: widget.session,
                                descriptor: value.photos!,
                              );
                              if (mounted && _read.current) await _read.load();
                            } finally {
                              if (mounted) setState(() => _editing = false);
                            }
                          },
                    icon: const Icon(Icons.photo_outlined),
                    label: const Text('Foto del producto'),
                  ),
                ),
              for (final section in value.sections)
                Padding(
                  padding: const EdgeInsets.only(top: 12),
                  child: ClinicalReadSectionCard(section: section),
                ),
              if (widget.session.bootstrap!.capabilities.allows(
                'inventory_history_read',
              ))
                Padding(
                  padding: const EdgeInsets.only(top: 12),
                  child: OutlinedButton.icon(
                    key: const Key('product-history'),
                    onPressed: () => showProductHistory(
                      context,
                      session: widget.session,
                      productId: widget.id,
                    ),
                    icon: const Icon(Icons.history),
                    label: const Text('Historial de este producto'),
                  ),
                ),
              if (widget.session.bootstrap!.capabilities.allows('product_edit'))
                Padding(
                  padding: const EdgeInsets.only(top: 14),
                  child: FilledButton.icon(
                    key: const Key('edit-native-product'),
                    onPressed: _editing ? null : _edit,
                    icon: const Icon(Icons.edit_outlined),
                    label: const Text('Editar producto'),
                  ),
                ),
              if (widget.session.bootstrap!.capabilities.allows(
                'inventory_read',
              ))
                Padding(
                  padding: const EdgeInsets.only(top: 12),
                  child: OutlinedButton.icon(
                    key: const Key('product-warehouses'),
                    onPressed: () => showModalBottomSheet<void>(
                      context: context,
                      isScrollControlled: true,
                      useSafeArea: true,
                      showDragHandle: true,
                      builder: (_) => _ProductWarehouses(
                        session: widget.session,
                        id: widget.id,
                      ),
                    ),
                    icon: const Icon(Icons.warehouse_outlined),
                    label: const Text('Existencias por bodega'),
                  ),
                ),
              if (widget.session.bootstrap!.capabilities.allows(
                'inventory_read',
              ))
                Padding(
                  padding: const EdgeInsets.only(top: 12),
                  child: OutlinedButton.icon(
                    key: const Key('product-lots'),
                    onPressed: () => showModalBottomSheet<void>(
                      context: context,
                      isScrollControlled: true,
                      useSafeArea: true,
                      showDragHandle: true,
                      builder: (_) =>
                          _ProductLots(session: widget.session, id: widget.id),
                    ),
                    icon: const Icon(Icons.inventory_2_outlined),
                    label: const Text('Lotes y vencimientos (FEFO)'),
                  ),
                ),
              for (final op in clinicalStockOperations)
                if (canStockOperation(widget.session, op))
                  Padding(
                    padding: const EdgeInsets.only(top: 10),
                    child: OutlinedButton(
                      key: ValueKey('product-stock-$op'),
                      onPressed: _editing ? null : () => _operation(op),
                      child: Text(stockOperationLabels[op]!),
                    ),
                  ),
            ],
          ],
        ),
      );
    },
  );
}

class _ProductWarehouses extends StatefulWidget {
  const _ProductWarehouses({required this.session, required this.id});
  final ClinicalSessionController session;
  final String id;
  @override
  State<_ProductWarehouses> createState() => _ProductWarehousesState();
}

class _ProductWarehousesState extends State<_ProductWarehouses> {
  late final ClinicalScopedRead<ClinicalWarehouseStockPage> _read;
  int _page = 1;
  @override
  void initState() {
    super.initState();
    _read = ClinicalScopedRead(
      widget.session,
      () => widget.session.api.productWarehouses(widget.id, page: _page),
    );
    if (widget.session.bootstrap!.capabilities.allows('inventory_read')) {
      unawaited(_read.load());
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
                    'Existencias por bodega',
                    style: TextStyle(fontSize: 24, fontWeight: FontWeight.w800),
                  ),
                ),
                IconButton(
                  tooltip: 'Cerrar bodegas',
                  onPressed: () => Navigator.pop(context),
                  icon: const Icon(Icons.close),
                ),
              ],
            ),
            const Text(
              'Cada cantidad incluye todos los lotes activos de esa bodega. El total general es el registrado por el sistema; no se recalcula desde las páginas.',
              style: TextStyle(color: ClinicColors.muted, height: 1.5),
            ),
            ClinicReadFeedback(
              status: ClinicReadStatus(
                loading: _read.loading,
                error: _read.failure?.message,
                onRetry: _read.load,
              ),
            ),
            if (value != null) ...[
              const SizedBox(height: 12),
              ClinicCard(child: ProductSummaryCard(product: value.product)),
              if (value.items.isEmpty)
                const Padding(
                  padding: EdgeInsets.only(top: 12),
                  child: ClinicCard(
                    child: Text(
                      'No hay existencias por bodega en esta selección.',
                    ),
                  ),
                ),
              for (final row in value.items)
                Padding(
                  padding: const EdgeInsets.only(top: 12),
                  child: ClinicCard(
                    key: ValueKey('product-warehouse-${row.id}'),
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Text(
                          row.name,
                          style: const TextStyle(
                            fontWeight: FontWeight.w800,
                            fontSize: 19,
                          ),
                        ),
                        Text(
                          'Cantidad: ${row.quantity} ${value.product.unitLabel}',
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
        ),
      );
    },
  );
}

class _ProductLots extends StatefulWidget {
  const _ProductLots({required this.session, required this.id});
  final ClinicalSessionController session;
  final String id;
  @override
  State<_ProductLots> createState() => _ProductLotsState();
}

class _ProductLotsState extends State<_ProductLots> {
  late final ClinicalScopedRead<ClinicalProductStockPage> _read;
  int _page = 1;
  @override
  void initState() {
    super.initState();
    _read = ClinicalScopedRead(
      widget.session,
      () => widget.session.api.productStock(widget.id, page: _page),
    );
    if (widget.session.bootstrap!.capabilities.allows('inventory_read')) {
      unawaited(_read.load());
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
      final value = _read.data;
      if (!_read.current) return const SizedBox.shrink();
      return FractionallySizedBox(
        heightFactor: .94,
        child: ListView(
          padding: const EdgeInsets.all(18),
          children: [
            Row(
              children: [
                const Expanded(
                  child: Text(
                    'Lotes y bodegas',
                    style: TextStyle(fontSize: 24, fontWeight: FontWeight.w800),
                  ),
                ),
                IconButton(
                  tooltip: 'Cerrar lotes',
                  onPressed: () => Navigator.pop(context),
                  icon: const Icon(Icons.close),
                ),
              ],
            ),
            const Text(
              'Orden FEFO del sistema: vencimiento más próximo primero. No se calculan ni suman existencias desde esta pantalla.',
              style: TextStyle(color: ClinicColors.muted, height: 1.5),
            ),
            ClinicReadFeedback(
              status: ClinicReadStatus(
                loading: _read.loading,
                error: _read.failure?.message,
                onRetry: _read.load,
              ),
            ),
            if (value != null) ...[
              const SizedBox(height: 12),
              ClinicCard(child: ProductSummaryCard(product: value.product)),
              if (value.items.isEmpty)
                const Padding(
                  padding: EdgeInsets.only(top: 12),
                  child: ClinicCard(
                    child: Text('No hay lotes registrados en esta selección.'),
                  ),
                ),
              for (final row in value.items)
                Padding(
                  padding: const EdgeInsets.only(top: 12),
                  child: ClinicCard(
                    key: ValueKey('product-lot-${row.id}'),
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Text(
                          'Lote ${row.number}',
                          style: const TextStyle(
                            fontSize: 19,
                            fontWeight: FontWeight.w800,
                          ),
                        ),
                        Text('Bodega: ${row.warehouse}'),
                        Text('Cantidad: ${row.quantity}'),
                        Text(
                          'Vencimiento: ${row.expiry == null ? 'Sin vencimiento' : clinicShortDate(DateTime.parse(row.expiry!))}',
                        ),
                        if (row.expired)
                          const ClinicStatusChip(
                            label: 'Vencido',
                            icon: Icons.warning_amber_outlined,
                          ),
                        if (row.expiring)
                          const ClinicStatusChip(label: 'Próximo a vencer'),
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
        ),
      );
    },
  );
}
