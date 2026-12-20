import 'dart:async';

import 'package:flutter/material.dart';

import '../clinical_api.dart';
import '../clinical_form_models.dart';
import '../clinical_record_state.dart';
import '../clinical_state.dart';
import '../theme.dart';
import '../widgets.dart';
import 'clinical_controls_screen.dart';
import 'clinical_form_screen.dart';

Future<void> showAppointmentControls(
  BuildContext context, {
  required ClinicalSessionController session,
  required String kind,
}) => showModalBottomSheet<void>(
  context: context,
  isScrollControlled: true,
  useSafeArea: true,
  builder: (_) => _AppointmentControlList(session: session, kind: kind),
);

class _AppointmentControlList extends StatefulWidget {
  const _AppointmentControlList({required this.session, required this.kind});
  final ClinicalSessionController session;
  final String kind;
  @override
  State<_AppointmentControlList> createState() => _ControlListState();
}

class _ControlListState extends State<_AppointmentControlList> {
  late final ClinicalReadController<ClinicalAppointmentControlListItem> _items;
  final _search = TextEditingController();
  late final int _generation, _source;
  bool get _current =>
      widget.session.ready &&
      widget.session.generation == _generation &&
      widget.session.sourceGeneration == _source;
  @override
  void initState() {
    super.initState();
    _generation = widget.session.generation;
    _source = widget.session.sourceGeneration;
    widget.session.addListener(_privacy);
    _items = ClinicalReadController(
      widget.session,
      (q, date, period, page) => widget.session.api.appointmentControls(
        widget.kind,
        date: date,
        query: q,
        page: page,
      ),
      sourceScoped: true,
    );
    _items.date =
        '${widget.session.selectedDate.year.toString().padLeft(4, '0')}-${widget.session.selectedDate.month.toString().padLeft(2, '0')}-${widget.session.selectedDate.day.toString().padLeft(2, '0')}';
    _items.refresh();
  }

  void _privacy() {
    if (!_current) _search.clear();
  }

  @override
  void dispose() {
    widget.session.removeListener(_privacy);
    _items.dispose();
    _search.clear();
    _search.dispose();
    super.dispose();
  }

  Future<void> _date() async {
    if (!_current) return;
    final current = DateTime.parse(_items.date),
        date = await showDatePicker(
          context: context,
          initialDate: current,
          firstDate: DateTime(1900),
          lastDate: DateTime(2150),
          helpText: 'Fecha de la agenda',
        );
    if (date != null && mounted && _current) _items.selectDate(date);
  }

  @override
  Widget build(BuildContext context) => AnimatedBuilder(
    animation: Listenable.merge([_items, widget.session]),
    builder: (context, _) {
      if (!_current) return const SizedBox.shrink();
      final data = _items.data;
      return FractionallySizedBox(
        heightFactor: .96,
        child: Scaffold(
          appBar: AppBar(
            title: Text(
              widget.kind == 'camara_hiperbarica'
                  ? 'Cámara desde citas'
                  : 'Postquirúrgicas desde citas',
            ),
          ),
          body: ListView(
            padding: const EdgeInsets.all(18),
            children: [
              const Text(
                'Citas del día',
                style: TextStyle(fontSize: 20, fontWeight: FontWeight.w800),
              ),
              const Text('Origen: Hospital Mía · Controles vinculados a citas'),
              OutlinedButton.icon(
                onPressed: _date,
                icon: const Icon(Icons.calendar_month_outlined),
                label: Text(_items.date),
              ),
              Wrap(
                spacing: 12,
                children: [
                  TextButton(
                    onPressed: () => _items.selectDate(
                      DateTime.parse(_items.date)
                          .subtract(const Duration(days: 1)),
                    ),
                    child: const Text('Día anterior'),
                  ),
                  TextButton(
                    onPressed: () => _items.selectDate(
                      DateTime.parse(_items.date).add(const Duration(days: 1)),
                    ),
                    child: const Text('Día siguiente'),
                  ),
                ],
              ),
              TextField(
                key: const Key('appointment-control-search'),
                controller: _search,
                maxLength: 200,
                autocorrect: false,
                enableSuggestions: false,
                enableIMEPersonalizedLearning: false,
                decoration: const InputDecoration(
                  labelText: 'Buscar paciente en las citas de este día',
                  counterText: '',
                ),
                onChanged: _items.search,
              ),
              if (_items.loading) const LinearProgressIndicator(),
              if (_items.failure != null) ...[
                Text(_items.failure!.message),
                OutlinedButton(
                  onPressed: _items.refresh,
                  child: const Text('Volver a consultar'),
                ),
              ],
              if (data != null && data.items.isEmpty)
                const Padding(
                  padding: EdgeInsets.only(top: 18),
                  child: Text(
                    'No hay citas de este tipo para la fecha seleccionada.',
                  ),
                ),
              for (final item
                  in data?.items ??
                      const <ClinicalAppointmentControlListItem>[])
                Padding(
                  padding: const EdgeInsets.only(top: 12),
                  child: ClinicCard(
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.stretch,
                      children: [
                        Text(
                          item.time.substring(11, 16),
                          style: const TextStyle(fontWeight: FontWeight.w800),
                        ),
                        Text(item.patientName),
                        FilledButton(
                          key: ValueKey(
                            'appointment-control-list-${item.appointmentId}',
                          ),
                          onPressed: () async {
                            await showAppointmentControl(
                              context,
                              session: widget.session,
                              action: item.action,
                            );
                            if (mounted && _current) _items.refresh();
                          },
                          child: const Text('Abrir control de la cita'),
                        ),
                      ],
                    ),
                  ),
                ),
              if (data != null)
                Wrap(
                  spacing: 12,
                  children: [
                    if (data.page > 1)
                      TextButton(
                        onPressed: _items.previousPage,
                        child: const Text('Anterior'),
                      ),
                    Text('Página ${data.page}'),
                    if (data.nextPage != null)
                      TextButton(
                        onPressed: _items.nextPage,
                        child: const Text('Siguiente'),
                      ),
                  ],
                ),
            ],
          ),
        ),
      );
    },
  );
}

Future<void> showAppointmentControl(
  BuildContext context, {
  required ClinicalSessionController session,
  required ClinicalAppointmentControlAction action,
}) => showModalBottomSheet<void>(
  context: context,
  isScrollControlled: true,
  useSafeArea: true,
  builder: (_) =>
      ClinicalAppointmentControlScreen(session: session, action: action),
);

class ClinicalAppointmentControlScreen extends StatefulWidget {
  const ClinicalAppointmentControlScreen({
    super.key,
    required this.session,
    required this.action,
  });
  final ClinicalSessionController session;
  final ClinicalAppointmentControlAction action;
  @override
  State<ClinicalAppointmentControlScreen> createState() => _ControlState();
}

class _ControlState extends State<ClinicalAppointmentControlScreen> {
  late final ClinicalScopedRead<ClinicalAppointmentControlDetail> _read;
  bool _busy = false;
  @override
  void initState() {
    super.initState();
    _read = ClinicalScopedRead(
      widget.session,
      () => widget.session.api.appointmentControlDetail(widget.action.scope),
      sourceScoped: true,
    );
    unawaited(_read.load());
  }

  @override
  void dispose() {
    _read.dispose();
    super.dispose();
  }

  Future<void> _edit() async {
    if (_busy || !_read.current) return;
    final data = _read.data;
    if (data == null) return;
    setState(() => _busy = true);
    try {
      if (data.linkedControl != null) {
        await showClinicalLinkedControlForm(
          context,
          session: widget.session,
          descriptor: data.linkedControl!,
        );
      } else if (data.canCreate) {
        await showClinicalForm(
          context,
          session: widget.session,
          resource: ClinicalFormResource.linkedControlCreate,
          id: widget.action.scope.appointmentId,
          linkedCreateScope: widget.action.scope,
          sourceCompanyName: data.sourceName,
        );
      }
    } finally {
      if (mounted && _read.current) {
        setState(() => _busy = false);
        await _read.load();
      }
    }
  }

  @override
  Widget build(BuildContext context) => AnimatedBuilder(
    animation: Listenable.merge([_read, widget.session]),
    builder: (context, _) {
      if (!_read.current) return const SizedBox.shrink();
      final data = _read.data;
      return FractionallySizedBox(
        heightFactor: .96,
        child: Scaffold(
          appBar: AppBar(
            title: Text(widget.action.label),
            automaticallyImplyLeading: false,
            actions: [
              IconButton(
                onPressed: _busy ? null : () => Navigator.pop(context),
                tooltip: 'Volver a la cita',
                icon: const Icon(Icons.close),
              ),
            ],
          ),
          body: ListView(
            padding: const EdgeInsets.all(18),
            children: [
              Text(
                'Origen: ${data?.sourceName ?? widget.action.sourceName}',
                style: const TextStyle(fontWeight: FontWeight.w800),
              ),
              const SizedBox(height: 12),
              if (_read.loading) const LinearProgressIndicator(),
              if (_read.failure != null) ...[
                Text(_read.failure!.message),
                OutlinedButton(
                  onPressed: _read.load,
                  child: const Text('Volver a consultar'),
                ),
              ],
              if (data != null) ...[
                if (data.locked)
                  const ClinicStatusChip(
                    label: 'Solo lectura · Sesión bloqueada',
                    color: ClinicColors.navy2,
                  ),
                for (final section in data.sections)
                  Padding(
                    padding: const EdgeInsets.only(top: 14),
                    child: ClinicCard(
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.stretch,
                        children: [
                          Text(
                            section.title,
                            style: const TextStyle(
                              fontSize: 18,
                              fontWeight: FontWeight.w800,
                            ),
                          ),
                          for (final field in section.fields) ...[
                            const SizedBox(height: 12),
                            Text(
                              field.label,
                              style: const TextStyle(color: ClinicColors.muted),
                            ),
                            Text(field.value),
                          ],
                        ],
                      ),
                    ),
                  ),
                if (!data.locked &&
                    (data.canCreate ||
                        data.linkedControl != null &&
                            canEditClinicalLinkedControl(
                              widget.session,
                              data.linkedControl!,
                            ))) ...[
                  const SizedBox(height: 18),
                  FilledButton(
                    key: const Key('appointment-control-open-editor'),
                    onPressed: _busy || widget.session.saveWarning != null
                        ? null
                        : _edit,
                    child: Text(
                      data.linkedControl == null
                          ? 'Registrar sesión de esta cita'
                          : 'Editar sesión de esta cita',
                    ),
                  ),
                ],
              ],
            ],
          ),
        ),
      );
    },
  );
}
