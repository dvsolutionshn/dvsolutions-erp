import 'dart:async';

import 'package:flutter/material.dart';

import '../clinical_api.dart';
import '../clinical_form_models.dart';
import '../clinical_form_state.dart';
import '../clinical_state.dart';
import '../theme.dart';
import '../widgets.dart';
import 'clinical_form_screen.dart';

class ClinicalAppointmentAuxiliaryButton extends StatefulWidget {
  const ClinicalAppointmentAuxiliaryButton({
    super.key,
    required this.controller,
    required this.kind,
    this.onSelected,
  });
  final ClinicalFormController controller;
  final String kind;
  final ValueChanged<ClinicalRelationOption>? onSelected;
  @override
  State<ClinicalAppointmentAuxiliaryButton> createState() => _AuxiliaryState();
}

class _AuxiliaryState extends State<ClinicalAppointmentAuxiliaryButton> {
  bool _busy = false;
  Future<void> _open() async {
    final state = widget.controller;
    if (_busy || !state.editable || state.session.saveWarning != null) return;
    final generation = state.session.generation,
        source = state.session.sourceGeneration;
    final company = state.definition?.sourceName;
    // Source authority is server-bound; slug comes from the current auxiliary
    // descriptor, never from a patient/option or an editable text field.
    final scope = ClinicalAppointmentAuxiliaryScope(
      kind: widget.kind,
      appointmentId: state.id,
      sourceCompanySlug:
          state.definition!.sourceCompanySlug ??
          state.session.bootstrap!.company.slug,
    );
    ClinicalSavedResult? result;
    setState(() => _busy = true);
    try {
      await showClinicalForm(
        context,
        session: state.session,
        resource: ClinicalFormResource.appointmentAuxiliary,
        id: state.id,
        appointmentAuxiliaryScope: scope,
        sourceCompanyName: company,
        onSaved: (v) => result = v,
      );
      if (!mounted ||
          !state.current ||
          generation != state.session.generation ||
          source != state.session.sourceGeneration) {
        return;
      }
      if (result == null) {
        if (state.session.saveWarning != null) state.auxiliaryUnconfirmed();
        return;
      }
      if (!await state.rebaseAppointmentAfterAuxiliary() ||
          !mounted ||
          !state.editable) {
        return;
      }
      if (result?.selected != null) {
        if (widget.kind == 'patient') {
          state.change('paciente', result!.selected);
        }
        widget.onSelected?.call(result!.selected!);
      }
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  @override
  Widget build(BuildContext context) => OutlinedButton.icon(
    key: ValueKey('appointment-quick-${widget.kind}'),
    onPressed: _busy || !widget.controller.editable ? null : _open,
    icon: Icon(
      widget.kind == 'patient' ? Icons.person_add_alt_outlined : Icons.add,
    ),
    label: Text(
      widget.kind == 'patient'
          ? 'Crear paciente sin salir'
          : 'Agregar tratamiento',
    ),
  );
}

class ClinicalAppointmentFields extends StatefulWidget {
  const ClinicalAppointmentFields({super.key, required this.controller});
  final ClinicalFormController controller;
  @override
  State<ClinicalAppointmentFields> createState() => _AppointmentFieldsState();
}

class _AppointmentFieldsState extends State<ClinicalAppointmentFields> {
  ClinicalFormController get state => widget.controller;
  String? _patient, _service;
  String? _hour, _period;
  int _request = 0;
  bool _loading = false;
  String? _error;
  List<ClinicalAppointmentChoice> _choices = const [];
  List<ClinicalAppointmentDetailItem> get _items =>
      (state.values['appointment_details']
          as List<ClinicalAppointmentDetailItem>?) ??
      const [];
  String? _relation(String name) {
    final value = state.values[name];
    return value is ClinicalRelationOption ? value.id : null;
  }

  String get _kind =>
      state.definition?.appointment?.services[_relation('servicio_clinico')] ??
      'none';
  @override
  void initState() {
    super.initState();
    _patient = _relation('paciente');
    _service = _relation('servicio_clinico');
    _hour = '${state.values['hora_cita'] ?? ''}';
    _period = '${state.values['periodo_cita'] ?? ''}';
    state.addListener(_changed);
    scheduleMicrotask(_load);
  }

  void _changed() {
    if (!state.current) {
      _request++;
      _choices = const [];
      _patient = _service = null;
      _error = null;
      _loading = false;
      if (mounted) setState(() {});
      return;
    }
    final patient = _relation('paciente'),
        service = _relation('servicio_clinico');
    final hour = '${state.values['hora_cita'] ?? ''}',
        period = '${state.values['periodo_cita'] ?? ''}';
    final changedClock = hour != _hour || period != _period;
    _hour = hour;
    _period = period;
    if (changedClock && state.editable && _items.isNotEmpty) {
      state.change(
        'appointment_details',
        List<ClinicalAppointmentDetailItem>.unmodifiable([
          _items.first.at(hour, period),
          ..._items.skip(1),
        ]),
      );
    }
    if (patient != _patient || service != _service) {
      final changedService = service != _service;
      _patient = patient;
      _service = service;
      if (changedService && state.editable && _items.isNotEmpty) {
        state.change(
          'appointment_details',
          const <ClinicalAppointmentDetailItem>[],
        );
      }
      unawaited(_load());
    }
    if (mounted) setState(() {});
  }

  Future<void> _load() async {
    final ticket = ++_request, patient = _relation('paciente'), kind = _kind;
    _choices = const [];
    _error = null;
    if (!state.current || patient == null || kind == 'none') {
      if (mounted) setState(() => _loading = false);
      return;
    }
    if (mounted) setState(() => _loading = true);
    try {
      if (kind == 'tratamientos') {
        // Request a single bounded catalogue page only in the explicit picker.
        _choices = const [];
      } else {
        final result = await state.session.api.appointmentProgress(
          patient,
          appointmentId: state.id,
        );
        if (!state.current || ticket != _request) return;
        _choices = List.unmodifiable(
          result.choices.where((v) => v.kind == kind),
        );
      }
    } catch (error) {
      if (!state.current || ticket != _request) return;
      if (error is ClinicalFailure && error.endsSession) {
        state.session.invalidate(error);
        return;
      }
      if (error is ClinicalFailure && error.code.startsWith('source_')) {
        state.session.invalidateSource(error);
        return;
      }
      _error = error is ClinicalFailure
          ? error.message
          : 'No se pudieron consultar las opciones de la cita.';
    } finally {
      if (mounted && state.current && ticket == _request) {
        setState(() => _loading = false);
      }
    }
  }

  void _select(ClinicalAppointmentChoice choice, bool selected) {
    if (!state.editable || choice.completed) return;
    if (!selected) {
      state.change(
        'appointment_details',
        List<ClinicalAppointmentDetailItem>.unmodifiable(
          _items.where((v) => v.key != choice.key),
        ),
      );
      return;
    }
    final form = state.definition!.appointment!;
    if (_items.length >= form.maxDetails ||
        _items.any((v) => v.key == choice.key)) {
      return;
    }
    final hour = '${state.values['hora_cita'] ?? ''}',
        period = '${state.values['periodo_cita'] ?? ''}';
    state.change(
      'appointment_details',
      List<ClinicalAppointmentDetailItem>.unmodifiable([
        ..._items,
        choice.values.at(hour, period),
      ]),
    );
  }

  void _time(
    ClinicalAppointmentDetailItem item, {
    String? hour,
    String? period,
  }) {
    if (!state.editable) return;
    final changed = item.at(hour ?? item.hour, period ?? item.period);
    state.change(
      'appointment_details',
      List<ClinicalAppointmentDetailItem>.unmodifiable([
        for (final value in _items) value.key == item.key ? changed : value,
      ]),
    );
    if (_items.firstOrNull?.key == item.key) {
      if (hour != null) state.change('hora_cita', hour);
      if (period != null) state.change('periodo_cita', period);
    }
  }

  Future<void> _createdTreatment(ClinicalRelationOption option) async {
    try {
      final result = await state.session.api.appointmentTreatmentChoices(
        option.label,
        appointmentId: state.id,
      );
      if (!mounted || !state.editable || _kind != 'tratamientos') return;
      final found = result.items
          .where((c) => '${c.values.values['opcion_id']}' == option.id)
          .firstOrNull;
      if (found != null) {
        _select(found, true);
      } else {
        setState(
          () => _error = 'El tratamiento se guardó. Buscalo en el selector autorizado para elegirlo.',
        );
      }
    } catch (error) {
      if (!mounted || !state.current) return;
      if (error is ClinicalFailure && error.endsSession) {
        state.session.invalidate(error);
        return;
      }
      if (error is ClinicalFailure && error.code.startsWith('source_')) {
        state.session.invalidateSource(error);
        return;
      }
      setState(
        () => _error = 'El tratamiento se guardó. No se pudo actualizar el selector; los datos de la cita se conservan.',
      );
    }
  }

  Future<void> _pick() async {
    if (!state.editable || _loading || _patient == null) return;
    await showModalBottomSheet<void>(
      context: context,
      isScrollControlled: true,
      useSafeArea: true,
      builder: (_) => _AppointmentChoicePicker(
        controller: state,
        kind: _kind,
        choices: _choices,
        onSelect: _select,
      ),
    );
  }

  @override
  void dispose() {
    _request++;
    state.removeListener(_changed);
    _choices = const [];
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final form = state.definition?.appointment;
    if (!state.current || form?.detailsEnabled != true || _kind == 'none') {
      return const SizedBox.shrink();
    }
    return ClinicCard(
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          const Text(
            'Detalle de la atención',
            style: TextStyle(fontSize: 20, fontWeight: FontWeight.w800),
          ),
          const SizedBox(height: 8),
          const Text(
            'Seleccione los servicios de esta cita. Puede asignar una hora diferente a cada uno.',
          ),
          if (_patient == null)
            const Padding(
              padding: EdgeInsets.only(top: 12),
              child: Text(
                'Seleccione el paciente para consultar las opciones autorizadas.',
              ),
            ),
          if (_loading) const LinearProgressIndicator(),
          if (_error != null) ...[
            Text(_error!, style: const TextStyle(color: ClinicColors.danger)),
            TextButton(
              onPressed: _load,
              child: const Text('Volver a consultar'),
            ),
          ],
          OutlinedButton.icon(
            key: const Key('appointment-select-services'),
            onPressed: state.editable && !_loading && _patient != null
                ? _pick
                : null,
            icon: const Icon(Icons.checklist_outlined),
            label: const Text('Seleccionar servicios'),
          ),
          if (_kind == 'tratamientos' && form!.canCreateTreatment)
            ClinicalAppointmentAuxiliaryButton(
              controller: state,
              kind: 'treatment',
              onSelected: (value) => unawaited(_createdTreatment(value)),
            ),
          for (final item in _items)
            Padding(
              padding: const EdgeInsets.only(top: 12),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  Text(
                    item.label,
                    style: const TextStyle(fontWeight: FontWeight.w800),
                  ),
                  DropdownButtonFormField<String>(
                    key: ValueKey(
                      'appointment-detail-${item.key}-hour-${item.hour}',
                    ),
                    initialValue: form!.hours.any((v) => v.value == item.hour)
                        ? item.hour
                        : null,
                    isExpanded: true,
                    decoration: InputDecoration(
                      labelText: 'Hora',
                      helperText: form.hours.any((v) => v.value == item.hour)
                          ? null
                          : 'Hora registrada: ${item.hour}',
                    ),
                    items: [
                      for (final c in form.hours)
                        DropdownMenuItem(value: c.value, child: Text(c.label)),
                    ],
                    onChanged: state.editable
                        ? (v) {
                            if (v != null) _time(item, hour: v);
                          }
                        : null,
                  ),
                  DropdownButtonFormField<String>(
                    key: ValueKey(
                      'appointment-detail-${item.key}-period-${item.period}',
                    ),
                    initialValue:
                        form.periods.any((v) => v.value == item.period)
                        ? item.period
                        : null,
                    isExpanded: true,
                    decoration: const InputDecoration(labelText: 'AM / PM'),
                    items: [
                      for (final c in form.periods)
                        DropdownMenuItem(value: c.value, child: Text(c.label)),
                    ],
                    onChanged: state.editable
                        ? (v) {
                            if (v != null) _time(item, period: v);
                          }
                        : null,
                  ),
                  TextButton(
                    onPressed: state.editable
                        ? () => state.change(
                            'appointment_details',
                            List<ClinicalAppointmentDetailItem>.unmodifiable(
                              _items.where((v) => v.key != item.key),
                            ),
                          )
                        : null,
                    child: const Text('Quitar servicio'),
                  ),
                ],
              ),
            ),
          if (state.fieldErrors['appointment_details'] != null)
            Text(
              state.fieldErrors['appointment_details']!.join('\n'),
              style: const TextStyle(color: ClinicColors.danger),
            ),
        ],
      ),
    );
  }
}

class _AppointmentChoicePicker extends StatefulWidget {
  const _AppointmentChoicePicker({
    required this.controller,
    required this.kind,
    required this.choices,
    required this.onSelect,
  });
  final ClinicalFormController controller;
  final String kind;
  final List<ClinicalAppointmentChoice> choices;
  final void Function(ClinicalAppointmentChoice, bool) onSelect;
  @override
  State<_AppointmentChoicePicker> createState() => _ChoicePickerState();
}

class _ChoicePickerState extends State<_AppointmentChoicePicker> {
  late final ClinicalReadController<ClinicalAppointmentChoice> _catalog;
  final _search = TextEditingController();
  ClinicalFormController get state => widget.controller;
  @override
  void initState() {
    super.initState();
    _catalog = ClinicalReadController(
      state.session,
      (q, date, period, page) => state.session.api.appointmentTreatmentChoices(
        q,
        appointmentId: state.id,
        page: page,
      ),
      sourceScoped: true,
    );
    state.addListener(_privacy);
    if (widget.kind == 'tratamientos') _catalog.refresh();
  }

  void _privacy() {
    if (!state.current) _search.clear();
  }

  @override
  void dispose() {
    state.removeListener(_privacy);
    _catalog.dispose();
    _search.clear();
    _search.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => AnimatedBuilder(
    animation: Listenable.merge([state, _catalog]),
    builder: (context, _) {
      if (!state.current) return const SizedBox.shrink();
      final selected =
              (state.values['appointment_details']
                  as List<ClinicalAppointmentDetailItem>?) ??
              const [],
          choices = widget.kind == 'tratamientos'
              ? _catalog.data?.items ?? const <ClinicalAppointmentChoice>[]
              : widget.choices
                    .where(
                      (v) => v.label.toLowerCase().contains(
                        _search.text.toLowerCase(),
                      ),
                    )
                    .toList(growable: false);
      return FractionallySizedBox(
        heightFactor: .94,
        child: Scaffold(
          appBar: AppBar(
            title: const Text('Servicios de esta cita'),
            actions: [
              TextButton(
                onPressed: () => Navigator.pop(context),
                child: const Text('Listo'),
              ),
            ],
          ),
          body: Column(
            children: [
              Padding(
                padding: const EdgeInsets.all(16),
                child: TextField(
                  key: const Key('appointment-service-search'),
                  controller: _search,
                  maxLength: 200,
                  autocorrect: false,
                  enableSuggestions: false,
                  enableIMEPersonalizedLearning: false,
                  decoration: const InputDecoration(
                    labelText: 'Buscar servicio',
                    counterText: '',
                  ),
                  onChanged: widget.kind == 'tratamientos'
                      ? _catalog.search
                      : (_) => setState(() {}),
                ),
              ),
              Text('${selected.length} servicios seleccionados'),
              if (_catalog.loading) const LinearProgressIndicator(),
              if (_catalog.failure != null) Text(_catalog.failure!.message),
              Expanded(
                child: ListView.builder(
                  key: const Key('appointment-service-options'),
                  itemCount: choices.length,
                  itemBuilder: (context, index) {
                    final choice = choices[index];
                    return CheckboxListTile(
                      title: Text(
                        '${choice.label}${choice.completed ? ' · Realizada' : ''}',
                      ),
                      value:
                          choice.completed ||
                          selected.any((v) => v.key == choice.key),
                      onChanged: state.editable && !choice.completed
                          ? (v) => widget.onSelect(choice, v == true)
                          : null,
                    );
                  },
                ),
              ),
              if (widget.kind == 'tratamientos' && _catalog.data != null)
                Wrap(
                  spacing: 12,
                  children: [
                    if (_catalog.data!.page > 1)
                      TextButton(
                        onPressed: _catalog.previousPage,
                        child: const Text('Anterior'),
                      ),
                    Text('Página ${_catalog.data!.page}'),
                    if (_catalog.data!.nextPage != null)
                      TextButton(
                        onPressed: _catalog.nextPage,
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
