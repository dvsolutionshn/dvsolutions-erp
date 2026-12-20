import 'dart:async';

import 'package:flutter/material.dart';

import '../clinical_api.dart';
import '../clinical_delivery_models.dart';
import '../clinical_record_state.dart';
import '../clinical_save_warning.dart';
import '../clinical_state.dart';
import '../theme.dart';
import '../widgets.dart';
import 'clinical_delivery_screen.dart';

Future<ClinicalDeliveryReceipt?> showClinicalExpenseDelivery(
  BuildContext context, {
  required ClinicalSessionController session,
  required String recordId,
}) => showModalBottomSheet<ClinicalDeliveryReceipt>(
  context: context,
  isScrollControlled: true,
  useSafeArea: true,
  builder: (_) => FractionallySizedBox(
    heightFactor: .96,
    child: _ExpenseDeliveryEntry(session: session, recordId: recordId),
  ),
);

Future<void> showClinicalSavedDeliveryActions(
  BuildContext context, {
  required ClinicalSessionController session,
  required String kind,
  required String recordId,
  String? patientId,
}) async {
  if (!session.ready ||
      !session.bootstrap!.capabilities.allows(
        clinicalDeliveryCapability(kind),
      )) {
    return;
  }
  final generation = session.generation;
  final send = await showModalBottomSheet<bool>(
    context: context,
    isScrollControlled: true,
    useSafeArea: true,
    builder: (context) => AnimatedBuilder(
      animation: session,
      builder: (context, _) =>
          !session.ready || session.generation != generation
          ? const SizedBox.shrink()
          : Padding(
              padding: const EdgeInsets.all(20),
              child: Column(
                mainAxisSize: MainAxisSize.min,
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  Text(
                    kind == 'recipe'
                        ? 'Receta guardada'
                        : 'Gasto adicional guardado',
                    style: const TextStyle(
                      fontSize: 23,
                      fontWeight: FontWeight.w800,
                    ),
                  ),
                  const SizedBox(height: 12),
                  const Text(
                    'El guardado está confirmado. No se envió ningún mensaje automáticamente.',
                  ),
                  const SizedBox(height: 16),
                  FilledButton.icon(
                    key: const Key('saved-clinical-delivery'),
                    onPressed: () => Navigator.pop(context, true),
                    icon: const Icon(Icons.send_outlined),
                    label: const Text('Revisar opciones de envío'),
                  ),
                  TextButton(
                    onPressed: () => Navigator.pop(context, false),
                    child: const Text('Volver sin enviar'),
                  ),
                ],
              ),
            ),
    ),
  );
  if (!context.mounted ||
      send != true ||
      !session.ready ||
      session.generation != generation) {
    return;
  }
  if (kind == 'expense') {
    await showClinicalExpenseDelivery(
      context,
      session: session,
      recordId: recordId,
    );
  } else {
    await showClinicalDeliveryComposer(
      context,
      session: session,
      kind: kind,
      recordId: recordId,
      patientId: patientId,
    );
  }
}

class _ExpenseDeliveryEntry extends StatefulWidget {
  const _ExpenseDeliveryEntry({required this.session, required this.recordId});
  final ClinicalSessionController session;
  final String recordId;
  @override
  State<_ExpenseDeliveryEntry> createState() => _ExpenseDeliveryEntryState();
}

class _ExpenseDeliveryEntryState extends State<_ExpenseDeliveryEntry> {
  late final ClinicalScopedRead<ClinicalDeliveryRecordContext> _read;
  @override
  void initState() {
    super.initState();
    _read = ClinicalScopedRead(
      widget.session,
      () => widget.session.api.expenseDeliveryContext(widget.recordId),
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
    animation: _read,
    builder: (context, _) {
      if (!_read.current) return const SizedBox.shrink();
      final data = _read.data;
      if (data != null) {
        return ClinicalDeliveryComposerScreen(
          session: widget.session,
          kind: 'expense',
          patientId: data.patientId,
          recordId: data.recordId,
        );
      }
      return ListView(
        padding: const EdgeInsets.all(18),
        children: [
          Row(
            children: [
              const Expanded(
                child: Text(
                  'Enviar gasto adicional',
                  style: TextStyle(fontSize: 25, fontWeight: FontWeight.w800),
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
        ],
      );
    },
  );
}

Future<ClinicalDeliveryReceipt?> showClinicalDeliveryComposer(
  BuildContext context, {
  required ClinicalSessionController session,
  required String kind,
  String? patientId,
  String? recordId,
  List<String> manualIds = const [],
  String? preconsultationUrl,
}) async {
  if (!session.ready ||
      !session.bootstrap!.capabilities.allows(
        clinicalDeliveryCapability(kind),
      )) {
    return null;
  }
  final transient = ClinicalDeliveryTransientInput(preconsultationUrl);
  preconsultationUrl = null;
  try {
    return await showModalBottomSheet<ClinicalDeliveryReceipt>(
      context: context,
      isScrollControlled: true,
      useSafeArea: true,
      builder: (_) => FractionallySizedBox(
        heightFactor: .96,
        child: ClinicalDeliveryComposerScreen(
          session: session,
          kind: kind,
          patientId: patientId,
          recordId: recordId,
          manualIds: manualIds,
          transientInput: transient,
        ),
      ),
    );
  } finally {
    transient.clear();
  }
}

class ClinicalDeliveryComposerScreen extends StatefulWidget {
  const ClinicalDeliveryComposerScreen({
    super.key,
    required this.session,
    required this.kind,
    this.patientId,
    this.recordId,
    this.manualIds = const [],
    this.transientInput,
  });
  final ClinicalSessionController session;
  final String kind;
  final String? patientId, recordId;
  final List<String> manualIds;
  final ClinicalDeliveryTransientInput? transientInput;
  @override
  State<ClinicalDeliveryComposerScreen> createState() =>
      _DeliveryComposerState();
}

class _DeliveryComposerState extends State<ClinicalDeliveryComposerScreen> {
  late final ClinicalScopedRead<List<ClinicalDeliveryChannel>> _channels;
  late final ClinicalScopedRead<ClinicalManualDeliveryHistory> _history;
  String? _patientId, _recordId, _patientLabel, _recordLabel;
  final _manuals = <String, ClinicalDeliveryChoice>{};
  final _completed = <String, String>{};
  ClinicalDeliveryReceipt? _lastReceipt;
  bool _childOpen = false, _historyOpen = false;
  int _historyPage = 1;
  bool get _manual => widget.kind == 'manuals';
  bool get _ready =>
      _patientId != null && (_manual ? _manuals.isNotEmpty : _recordId != null);
  String get _title => switch (widget.kind) {
    'recipe' => 'Enviar receta',
    'manuals' => 'Compartir manuales',
    'expense' => 'Enviar gasto adicional',
    _ => 'Enviar preconsulta',
  };
  List<String> get _manualIds =>
      _manuals.keys.toList()
        ..sort((a, b) => int.parse(a).compareTo(int.parse(b)));
  @override
  void initState() {
    super.initState();
    _patientId = widget.patientId;
    _recordId = widget.recordId;
    for (final id in widget.manualIds) {
      _manuals[id] = ClinicalDeliveryChoice(
        id: id,
        label: 'Manual seleccionado',
      );
    }
    _channels = ClinicalScopedRead(
      widget.session,
      () => widget.session.api.clinicalDeliveryChannelsFor(
        widget.kind,
        patientId: _patientId!,
        recordId: _recordId,
        manualIds: _manualIds,
      ),
    );
    _history = ClinicalScopedRead(
      widget.session,
      () => widget.session.api.manualDeliveryHistory(
        patientId: _patientId,
        page: _historyPage,
      ),
    );
    widget.session.addListener(_privacy);
    if (_ready) unawaited(_channels.load());
  }

  void _privacy() {
    if (!_channels.current) {
      _patientId = _recordId = _patientLabel = _recordLabel = null;
      _manuals.clear();
      _completed.clear();
      widget.transientInput?.clear();
    }
  }

  @override
  void dispose() {
    widget.session.removeListener(_privacy);
    widget.transientInput?.clear();
    _manuals.clear();
    _completed.clear();
    _channels.dispose();
    _history.dispose();
    super.dispose();
  }

  void _changedSelection() {
    _completed.clear();
    _channels.clear();
    _history.clear();
    if (_ready) unawaited(_channels.load());
    if (_historyOpen) unawaited(_history.load());
  }

  Future<void> _choosePatient() async {
    if (_childOpen ||
        !_channels.current ||
        !widget.session.bootstrap!.capabilities.patientsList) {
      return;
    }
    setState(() => _childOpen = true);
    final value = await chooseClinicalDeliveryOption(
      context,
      session: widget.session,
      kind: widget.kind,
      field: 'patient',
    );
    if (!mounted || !_channels.current) return;
    setState(() {
      _childOpen = false;
      if (value != null) {
        _patientId = value.id;
        _patientLabel = value.label;
        if (!_manual) _recordId = _recordLabel = null;
        _changedSelection();
      }
    });
  }

  Future<void> _chooseDocuments() async {
    if (widget.kind == 'recipe' &&
        !widget.session.bootstrap!.capabilities.recipesRead) {
      return;
    }
    if (_childOpen || !_channels.current || (!_manual && _patientId == null)) {
      return;
    }
    setState(() => _childOpen = true);
    if (_manual) {
      final values = await showModalBottomSheet<List<ClinicalDeliveryChoice>>(
        context: context,
        isScrollControlled: true,
        useSafeArea: true,
        builder: (_) => FractionallySizedBox(
          heightFactor: .94,
          child: _ManualDeliveryPicker(
            session: widget.session,
            selected: Map.unmodifiable(_manuals),
          ),
        ),
      );
      if (!mounted || !_channels.current) return;
      setState(() {
        _childOpen = false;
        if (values != null) {
          _manuals
            ..clear()
            ..addEntries(values.map((value) => MapEntry(value.id, value)));
          _changedSelection();
        }
      });
    } else {
      final value = await chooseClinicalDeliveryOption(
        context,
        session: widget.session,
        kind: widget.kind,
        field: 'document',
        patientId: _patientId,
      );
      if (!mounted || !_channels.current) return;
      setState(() {
        _childOpen = false;
        if (value != null) {
          _recordId = value.id;
          _recordLabel = value.label;
          _changedSelection();
        }
      });
    }
  }

  Future<void> _open(ClinicalDeliveryChannel channel) async {
    if (_childOpen ||
        !_channels.current ||
        !_ready ||
        _completed.containsKey(channel.value) ||
        widget.session.saveWarning != null) {
      return;
    }
    setState(() => _childOpen = true);
    final pending = showClinicalDelivery(
      context,
      session: widget.session,
      scope: ClinicalDeliveryScope(
        kind: widget.kind,
        patientId: _patientId!,
        recordId: _recordId,
        manualIds: List.unmodifiable(_manualIds),
        channel: channel.value,
      ),
      preconsultationUrl: widget.transientInput?.preconsultationUrl,
    );
    // The child owns the only transient input lease from this point onward.
    widget.transientInput?.clear();
    final result = await pending;
    if (!mounted || !_channels.current) return;
    setState(() {
      _childOpen = false;
      if (result != null) {
        _completed[channel.value] = result.status;
        _lastReceipt = result;
      }
    });
  }

  @override
  Widget build(BuildContext context) => AnimatedBuilder(
    animation: Listenable.merge([_channels, _history, widget.session]),
    builder: (context, _) {
      if (!_channels.current) return const SizedBox.shrink();
      return ListView(
        padding: const EdgeInsets.all(18),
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
                onPressed: _childOpen
                    ? null
                    : () => Navigator.pop(context, _lastReceipt),
                icon: const Icon(Icons.close),
              ),
            ],
          ),
          Text(
            widget.session.bootstrap!.company.name,
            style: const TextStyle(color: ClinicColors.muted),
          ),
          const SizedBox(height: 14),
          if (widget.session.saveWarning != null)
            ClinicalSaveWarningBanner(session: widget.session),
          ClinicCard(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                const Text(
                  'Paciente',
                  style: TextStyle(fontWeight: FontWeight.w800),
                ),
                const SizedBox(height: 8),
                Text(
                  _patientLabel ??
                      (_patientId == null
                          ? 'Seleccioná un paciente autorizado.'
                          : 'Paciente del registro seleccionado'),
                ),
                if (widget.patientId == null)
                  OutlinedButton.icon(
                    key: const Key('delivery-choose-patient'),
                    onPressed:
                        _childOpen ||
                            !widget.session.bootstrap!.capabilities.patientsList
                        ? null
                        : _choosePatient,
                    icon: const Icon(Icons.person_search_outlined),
                    label: const Text('Buscar paciente'),
                  ),
                if (_patientId == null &&
                    !widget.session.bootstrap!.capabilities.patientsList)
                  const Text(
                    'Abrí el envío desde un registro autorizado. El permiso de envío no habilita buscar pacientes.',
                  ),
                const SizedBox(height: 8),
                const Text(
                  'La búsqueda conserva el permiso original; no habilita el directorio ni el expediente.',
                  style: TextStyle(
                    color: ClinicColors.muted,
                    fontSize: 12,
                    height: 1.5,
                  ),
                ),
              ],
            ),
          ),
          const SizedBox(height: 14),
          ClinicCard(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                Text(
                  _manual ? 'Manuales seleccionados' : 'Documento',
                  style: const TextStyle(fontWeight: FontWeight.w800),
                ),
                const SizedBox(height: 8),
                Text(
                  _manual
                      ? '${_manuals.length} seleccionados'
                      : _recordLabel ??
                            (_recordId == null
                                ? 'Elegí el documento que deseas enviar.'
                                : 'Documento guardado seleccionado'),
                ),
                if (_manual || widget.recordId == null)
                  OutlinedButton.icon(
                    key: const Key('delivery-choose-document'),
                    onPressed:
                        _childOpen ||
                            (!_manual && _patientId == null) ||
                            (widget.kind == 'recipe' &&
                                !widget
                                    .session
                                    .bootstrap!
                                    .capabilities
                                    .recipesRead)
                        ? null
                        : _chooseDocuments,
                    icon: const Icon(Icons.description_outlined),
                    label: Text(
                      _manual ? 'Elegir manuales' : 'Elegir documento',
                    ),
                  ),
                if (widget.kind == 'recipe' &&
                    _recordId == null &&
                    !widget.session.bootstrap!.capabilities.recipesRead)
                  const Text(
                    'Elegí enviar desde la receta guardada. Este permiso no habilita consultar el historial.',
                  ),
              ],
            ),
          ),
          const SizedBox(height: 14),
          ClinicReadFeedback(
            status: ClinicReadStatus(
              loading: _channels.loading,
              error: _channels.failure?.message,
              onRetry: _ready ? _channels.load : null,
            ),
          ),
          if (_channels.data != null) ...[
            const Text(
              '¿Cómo deseas compartirlo?',
              style: TextStyle(fontSize: 19, fontWeight: FontWeight.w800),
            ),
            if (_channels.data!.isEmpty)
              const Text(
                'No hay canales disponibles con estos permisos y configuración.',
              ),
            for (final channel in _channels.data!)
              Padding(
                padding: const EdgeInsets.only(top: 12),
                child: OutlinedButton.icon(
                  key: ValueKey('delivery-channel-${channel.value}'),
                  onPressed:
                      _childOpen ||
                          _completed.containsKey(channel.value) ||
                          (widget.kind == 'preconsultation' &&
                              widget.transientInput?.preconsultationUrl ==
                                  null) ||
                          widget.session.saveWarning != null
                      ? null
                      : () => _open(channel),
                  icon: Icon(
                    channel.value == 'correo'
                        ? Icons.email_outlined
                        : channel.value == 'whatsapp_manual'
                        ? Icons.copy_outlined
                        : Icons.send_outlined,
                  ),
                  label: Text(
                    _completed.containsKey(channel.value)
                        ? '${channel.label} · ${switch (_completed[channel.value]) {
                            'sent' => 'aceptado',
                            'prepared' => 'preparado',
                            'partial' => 'parcial',
                            _ => 'sin confirmar',
                          }}'
                        : channel.label,
                  ),
                ),
              ),
          ],
          if (widget.kind == 'preconsultation' &&
              widget.transientInput?.preconsultationUrl == null &&
              !_childOpen)
            const Padding(
              padding: EdgeInsets.only(top: 14),
              child: Text(
                'El enlace completo sólo está disponible al generarlo; no se recupera ni se regenera desde esta pantalla.',
              ),
            ),
          if (_manual &&
              widget.session.bootstrap!.capabilities.allows(
                'clinical_delivery_manuals_history',
              )) ...[
            const SizedBox(height: 18),
            OutlinedButton(
              key: const Key('manual-delivery-history'),
              onPressed: () {
                setState(() => _historyOpen = !_historyOpen);
                if (_historyOpen) unawaited(_history.load());
              },
              child: Text(
                _historyOpen
                    ? 'Ocultar historial de envíos'
                    : 'Historial de envíos',
              ),
            ),
            if (_historyOpen) _historyView(),
          ],
          const SizedBox(height: 18),
          const Text(
            'En el siguiente paso revisás el destinatario real y los documentos antes de confirmar. No se envía nada al elegir una opción.',
            style: TextStyle(
              color: ClinicColors.muted,
              fontSize: 12,
              height: 1.5,
            ),
          ),
        ],
      );
    },
  );

  Widget _historyView() {
    final data = _history.data;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        ClinicReadFeedback(
          status: ClinicReadStatus(
            loading: _history.loading,
            error: _history.failure?.message,
            onRetry: _history.load,
          ),
        ),
        if (data != null) ...[
          if (data.items.isEmpty)
            const Text('No hay envíos en esta selección.'),
          for (final item in data.items)
            Padding(
              padding: const EdgeInsets.only(top: 12),
              child: ClinicCard(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.stretch,
                  children: [
                    Text(switch (item.state) {
                      'preparado' => 'Preparado · no enviado por la app',
                      'enviado' => 'Envío registrado',
                      'parcial' => 'Envío parcial registrado',
                      _ => 'Envío fallido registrado',
                    }, style: const TextStyle(fontWeight: FontWeight.w800)),
                    Text(clinicalDeliveryChannelLabel(item.channel)),
                    Text(
                      '${clinicShortDate(DateTime.parse(item.date).toLocal())} · ${clinicTime(DateTime.parse(item.date).toLocal())}',
                    ),
                    for (final doc in item.documents) Text('• ${doc.label}'),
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
                      _historyPage--;
                      unawaited(_history.load());
                    }
                  : null,
              onNext: data.nextPage != null
                  ? () {
                      _historyPage = data.nextPage!;
                      unawaited(_history.load());
                    }
                  : null,
            ),
          ),
        ],
      ],
    );
  }
}

class _ManualDeliveryPicker extends StatefulWidget {
  const _ManualDeliveryPicker({required this.session, required this.selected});
  final ClinicalSessionController session;
  final Map<String, ClinicalDeliveryChoice> selected;
  @override
  State<_ManualDeliveryPicker> createState() => _ManualDeliveryPickerState();
}

class _ManualDeliveryPickerState extends State<_ManualDeliveryPicker> {
  late final ClinicalScopedRead<ClinicalDeliveryChoices> _read;
  late final Map<String, ClinicalDeliveryChoice> _selected;
  final _search = TextEditingController();
  Timer? _debounce;
  String _query = '';
  int _page = 1;
  @override
  void initState() {
    super.initState();
    _selected = Map.from(widget.selected);
    _read = ClinicalScopedRead(
      widget.session,
      () => widget.session.api.deliveryChoices(
        'manuals',
        field: 'document',
        query: _query,
        page: _page,
      ),
    );
    widget.session.addListener(_privacy);
    unawaited(_read.load());
  }

  void _privacy() {
    if (!_read.current) {
      _selected.clear();
      _search.clear();
      _query = '';
      _debounce?.cancel();
    }
  }

  @override
  void dispose() {
    widget.session.removeListener(_privacy);
    _selected.clear();
    _debounce?.cancel();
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
      return Column(
        children: [
          Padding(
            padding: const EdgeInsets.all(16),
            child: Column(
              children: [
                Row(
                  children: [
                    const Expanded(
                      child: Text(
                        'Elegir manuales',
                        style: TextStyle(
                          fontSize: 23,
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
                TextField(
                  controller: _search,
                  decoration: const InputDecoration(labelText: 'Buscar manual'),
                  onChanged: (value) {
                    _debounce?.cancel();
                    _debounce = Timer(const Duration(milliseconds: 350), () {
                      _query = value;
                      _page = 1;
                      unawaited(_read.load());
                    });
                  },
                ),
                Text('${_selected.length} seleccionados · máximo técnico 80'),
                if (_selected.length == 80)
                  const Text(
                    'Se alcanzó el límite. No se omitirá ningún manual seleccionado.',
                  ),
                ClinicReadFeedback(
                  status: ClinicReadStatus(
                    loading: _read.loading,
                    error: _read.failure?.message,
                    onRetry: _read.load,
                  ),
                ),
              ],
            ),
          ),
          Expanded(
            child: ListView.builder(
              itemCount: data?.items.length ?? 0,
              itemBuilder: (context, index) {
                final item = data!.items[index],
                    selected = _selected.containsKey(item.id);
                return CheckboxListTile(
                  value: selected,
                  title: Text(item.label),
                  onChanged: !selected && _selected.length >= 80
                      ? null
                      : (value) {
                          setState(() {
                            if (value == true) {
                              _selected[item.id] = item;
                            } else {
                              _selected.remove(item.id);
                            }
                          });
                        },
                );
              },
            ),
          ),
          if (data != null)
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
          Padding(
            padding: const EdgeInsets.all(16),
            child: FilledButton(
              key: const Key('delivery-use-manuals'),
              onPressed: _selected.isEmpty
                  ? null
                  : () => Navigator.pop(
                      context,
                      List<ClinicalDeliveryChoice>.unmodifiable(
                        _selected.values,
                      ),
                    ),
              child: const Text('Usar manuales seleccionados'),
            ),
          ),
        ],
      );
    },
  );
}
