import 'package:flutter/material.dart';

import '../models.dart';
import '../clinical_form_models.dart';
import '../theme.dart';
import '../widgets.dart';

enum _CalendarView {
  day('Día'),
  week('Semana'),
  month('Mes'),
  agenda('Agenda'),
  upcoming('Próximas'),
  year('Año');

  const _CalendarView(this.label);
  final String label;
}

enum _SearchPeriod {
  all('Todas las citas'),
  past('Anteriores'),
  future('Futuras');

  const _SearchPeriod(this.label);
  final String label;
}

class AgendaScreen extends StatefulWidget {
  const AgendaScreen({
    super.key,
    required this.snapshot,
    required this.onDateChanged,
    required this.onBack,
    this.readStatus,
    this.onSearch,
    this.onPeriod,
    this.onOpenAppointment,
    this.initialQuery = '',
    this.initialPeriod = 'all',
    this.onCreateAppointment,
    this.onAvailability,
    this.onSeries,
    this.initialView = 'day',
    this.calendar,
    this.onViewChanged,
    this.onCalendarChanged,
  });
  final ClinicSnapshot snapshot;
  final ValueChanged<DateTime> onDateChanged;
  final VoidCallback onBack;
  final ClinicReadStatus? readStatus;
  final ValueChanged<String>? onSearch;
  final ValueChanged<String>? onPeriod;
  final ValueChanged<AppointmentSummary>? onOpenAppointment;
  final String initialQuery;
  final String initialPeriod;
  final VoidCallback? onCreateAppointment;
  final VoidCallback? onAvailability;
  final VoidCallback? onSeries;
  final String initialView;
  final ClinicalAgendaCalendar? calendar;
  final ValueChanged<String>? onViewChanged;
  final ValueChanged<ClinicalCalendarSelection>? onCalendarChanged;

  @override
  State<AgendaScreen> createState() => _AgendaScreenState();
}

class _AgendaScreenState extends State<AgendaScreen> {
  final _search = TextEditingController();
  late DateTime _selectedDate;
  _CalendarView _view = _CalendarView.day;
  _SearchPeriod _period = _SearchPeriod.all;

  @override
  void initState() {
    super.initState();
    _selectedDate = DateUtils.dateOnly(widget.snapshot.date);
    _view = _CalendarView.values.firstWhere(
      (item) => item.name == widget.initialView,
      orElse: () => _CalendarView.day,
    );
    _search.text = widget.initialQuery;
    _period = _SearchPeriod.values.firstWhere(
      (item) => item.name == widget.initialPeriod,
      orElse: () => _SearchPeriod.all,
    );
  }

  @override
  void didUpdateWidget(covariant AgendaScreen oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (!DateUtils.isSameDay(oldWidget.snapshot.date, widget.snapshot.date)) {
      _selectedDate = DateUtils.dateOnly(widget.snapshot.date);
    }
    if (oldWidget.initialView != widget.initialView) {
      _view = _CalendarView.values.firstWhere(
        (item) => item.name == widget.initialView,
        orElse: () => _CalendarView.day,
      );
    }
    if (oldWidget.initialQuery != widget.initialQuery &&
        _search.text != widget.initialQuery) {
      _search.text = widget.initialQuery;
    }
    if (oldWidget.initialPeriod != widget.initialPeriod) {
      _period = _SearchPeriod.values.firstWhere(
        (item) => item.name == widget.initialPeriod,
        orElse: () => _SearchPeriod.all,
      );
    }
    if (oldWidget.snapshot.company.slug != widget.snapshot.company.slug) {
      _selectedDate = DateUtils.dateOnly(widget.snapshot.date);
      _search.clear();
      _period = _SearchPeriod.all;
    }
  }

  @override
  void dispose() {
    _search.dispose();
    super.dispose();
  }

  void _selectDate(DateTime date) {
    // Calendar components, not UTC conversion or a duration across midnight.
    final day = DateTime(date.year, date.month, date.day);
    setState(() => _selectedDate = day);
    widget.onDateChanged(day);
  }

  void _selectView(_CalendarView view) {
    setState(() => _view = view);
    widget.onViewChanged?.call(view.name);
  }

  void _navigate(DateTime date, _CalendarView view) {
    final day = DateTime(date.year, date.month, date.day);
    setState(() {
      _selectedDate = day;
      _view = view;
    });
    if (widget.onCalendarChanged != null) {
      widget.onCalendarChanged!(ClinicalCalendarSelection(day, view.name));
    } else {
      widget.onDateChanged(day);
      widget.onViewChanged?.call(view.name);
    }
  }

  Future<void> _pickDate() async {
    final result = await showDatePicker(
      context: context,
      initialDate: _selectedDate,
      firstDate: DateTime(
        _selectedDate.year < 2000 ? _selectedDate.year : 2000,
      ),
      lastDate: DateTime(
        _selectedDate.year > 2100 ? _selectedDate.year : 2100,
        12,
        31,
      ),
      helpText: 'Seleccionar fecha',
      cancelText: 'Cancelar',
      confirmText: 'Ver fecha',
      fieldLabelText: 'Fecha',
      fieldHintText: 'dd/mm/aaaa',
      errorFormatText: 'Fecha inválida',
      errorInvalidText: 'Elegí una fecha válida',
    );
    if (result != null && mounted) _selectDate(result);
  }

  List<AppointmentSummary> get _appointments {
    if (!widget.snapshot.isPreview) return widget.snapshot.appointments;
    final query = _normalize(_search.text.trim());
    final today = DateUtils.dateOnly(DateTime.now());
    final result = widget.snapshot.appointments.where((item) {
      final start = item.displayStart;
      if (query.isEmpty && !DateUtils.isSameDay(start, _selectedDate)) {
        return false;
      }
      if (query.isNotEmpty && !_normalize(item.patientName).contains(query)) {
        return false;
      }
      if (_period == _SearchPeriod.past && !start.isBefore(today)) return false;
      if (_period == _SearchPeriod.future && start.isBefore(today)) {
        return false;
      }
      return true;
    }).toList()..sort((a, b) => a.startsAt.compareTo(b.startsAt));
    return result;
  }

  @override
  Widget build(BuildContext context) {
    final appointments = _appointments;
    final searching = _search.text.trim().isNotEmpty;
    final ready = widget.snapshot.isPreview || widget.readStatus?.ready == true;
    return Align(
      alignment: Alignment.topCenter,
      child: ConstrainedBox(
        constraints: const BoxConstraints(maxWidth: 760),
        child: ListView(
          padding: const EdgeInsets.fromLTRB(14, 8, 14, 28),
          children: [
            Align(
              alignment: Alignment.centerLeft,
              child: TextButton.icon(
                onPressed: widget.onBack,
                icon: const Icon(Icons.arrow_back, size: 18),
                label: const Text('Volver al panel'),
              ),
            ),
            const SizedBox(height: 8),
            ClinicCard(
              gradient: const LinearGradient(
                colors: [ClinicColors.navy, ClinicColors.navy2],
                begin: Alignment.topLeft,
                end: Alignment.bottomRight,
              ),
              border: Border.all(color: Colors.transparent),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text(
                    widget.snapshot.company.name.toUpperCase(),
                    style: TextStyle(
                      color: Colors.white.withValues(alpha: .75),
                      fontSize: 10,
                      fontWeight: FontWeight.w800,
                      letterSpacing: 1.3,
                    ),
                  ),
                  const SizedBox(height: 8),
                  Text(
                    'Calendario de citas',
                    style: const TextStyle(
                      color: Colors.white,
                      fontSize: 24,
                      height: 1.15,
                      fontWeight: FontWeight.w800,
                    ),
                  ),
                  const SizedBox(height: 8),
                  Text(
                    clinicLongDate(_selectedDate),
                    style: TextStyle(
                      color: Colors.white.withValues(alpha: .85),
                      fontSize: 13,
                      height: 1.4,
                    ),
                  ),
                  const SizedBox(height: 14),
                  if (widget.snapshot.isPreview ||
                      widget.onCreateAppointment != null)
                    FilledButton.icon(
                      style: FilledButton.styleFrom(
                        backgroundColor: Colors.white,
                        foregroundColor: ClinicColors.navy2,
                      ),
                      onPressed: !widget.snapshot.isPreview
                          ? widget.onCreateAppointment
                          : () => showClinicPreview(
                              context,
                              title: 'Nueva cita',
                              isPreview: widget.snapshot.isPreview,
                            ),
                      icon: const Icon(Icons.add, size: 19),
                      label: Text(
                        widget.snapshot.isPreview
                            ? 'Nueva cita · vista previa'
                            : 'Nueva cita',
                      ),
                    ),
                  if (widget.onSeries != null) ...[
                    const SizedBox(height: 8),
                    OutlinedButton.icon(
                      onPressed: widget.onSeries,
                      style: OutlinedButton.styleFrom(
                        foregroundColor: Colors.white,
                        side: BorderSide(
                          color: Colors.white.withValues(alpha: .4),
                        ),
                      ),
                      icon: const Icon(Icons.event_repeat),
                      label: const Text('Agendar serie de citas'),
                    ),
                  ],
                  if (widget.onAvailability != null) ...[
                    const SizedBox(height: 10),
                    OutlinedButton.icon(
                      key: const Key('agenda-availability'),
                      style: OutlinedButton.styleFrom(
                        foregroundColor: Colors.white,
                        side: const BorderSide(color: Colors.white70),
                      ),
                      onPressed: widget.onAvailability,
                      icon: const Icon(Icons.event_busy_outlined),
                      label: const Text('No disponible / bloqueos'),
                    ),
                  ],
                ],
              ),
            ),
            const SizedBox(height: 12),
            ClinicCard(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  const Text(
                    'Buscar citas de un paciente',
                    style: TextStyle(fontSize: 17, fontWeight: FontWeight.w800),
                  ),
                  const SizedBox(height: 6),
                  Text(
                    widget.snapshot.isPreview
                        ? 'Búsqueda en los datos de demostración disponibles; el historial real no está conectado.'
                        : 'Consultá las citas autorizadas por nombre, incluidas las anteriores y futuras. Horarios de la clínica.',
                    style: const TextStyle(
                      fontSize: 12,
                      color: ClinicColors.muted,
                      height: 1.5,
                    ),
                  ),
                  const SizedBox(height: 14),
                  TextField(
                    key: const ValueKey('agenda-patient-search'),
                    controller: _search,
                    onChanged: (value) {
                      setState(() {});
                      widget.onSearch?.call(value);
                    },
                    maxLength: 100,
                    textInputAction: TextInputAction.search,
                    decoration: InputDecoration(
                      labelText: 'Nombre del paciente',
                      hintText: 'Buscar por nombre...',
                      prefixIcon: const Icon(Icons.search),
                      suffixIcon: _search.text.isEmpty
                          ? null
                          : IconButton(
                              tooltip: 'Limpiar búsqueda',
                              onPressed: () {
                                setState(_search.clear);
                                widget.onSearch?.call('');
                              },
                              icon: const Icon(Icons.close),
                            ),
                    ),
                  ),
                  const SizedBox(height: 14),
                  DropdownButtonFormField<_SearchPeriod>(
                    key: ValueKey(
                      'agenda-period-${widget.snapshot.company.slug}',
                    ),
                    initialValue: _period,
                    isExpanded: true,
                    decoration: const InputDecoration(
                      labelText: 'Citas que deseas consultar',
                    ),
                    style: Theme.of(context).textTheme.bodyMedium
                        ?.copyWith(color: ClinicColors.ink, fontSize: 14),
                    items: [
                      for (final period in _SearchPeriod.values)
                        DropdownMenuItem(
                          value: period,
                          child: Text(period.label),
                        ),
                    ],
                    onChanged: (value) {
                      if (value != null) {
                        setState(() => _period = value);
                        widget.onPeriod?.call(value.name);
                      }
                    },
                  ),
                ],
              ),
            ),
            const SizedBox(height: 14),
            SingleChildScrollView(
              scrollDirection: Axis.horizontal,
              child: Row(
                children: [
                  for (final view in _CalendarView.values)
                    Padding(
                      padding: const EdgeInsets.only(right: 7),
                      child: ChoiceChip(
                        key: ValueKey('agenda-view-${view.name}'),
                        label: Text(view.label),
                        selected: _view == view,
                        showCheckmark: false,
                        selectedColor: ClinicColors.navy2,
                        labelStyle: TextStyle(
                          color: _view == view
                              ? Colors.white
                              : ClinicColors.muted,
                          fontSize: 12,
                          fontWeight: FontWeight.w800,
                        ),
                        onSelected: (_) => _selectView(view),
                      ),
                    ),
                ],
              ),
            ),
            const SizedBox(height: 14),
            ClinicCard(
              key: const ValueKey('agenda-date-picker'),
              onTap: _pickDate,
              semanticLabel:
                  'Seleccionar fecha. ${clinicLongDate(_selectedDate)}',
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  const Text(
                    'IR DIRECTO A UNA FECHA',
                    style: TextStyle(
                      color: ClinicColors.muted,
                      fontSize: 10,
                      fontWeight: FontWeight.w800,
                      letterSpacing: 1,
                    ),
                  ),
                  const SizedBox(height: 9),
                  Row(
                    children: [
                      Expanded(
                        child: Text(
                          clinicShortDate(_selectedDate),
                          style: const TextStyle(
                            fontSize: 18,
                            fontWeight: FontWeight.w800,
                          ),
                        ),
                      ),
                      const Icon(
                        Icons.calendar_month_outlined,
                        color: ClinicColors.navy2,
                      ),
                    ],
                  ),
                ],
              ),
            ),
            const SizedBox(height: 14),
            if (widget.snapshot.isPreview && _view != _CalendarView.day)
              _ViewPreview(
                view: _view,
                isPreview: widget.snapshot.isPreview,
                onDay: () => _selectView(_CalendarView.day),
              )
            else ...[
              if (_view == _CalendarView.day) _dayStrip(),
              if (!widget.snapshot.isPreview &&
                  widget.calendar != null &&
                  !searching) ...[
                _rangeNavigation(widget.calendar!),
                if (_view == _CalendarView.month)
                  _monthCalendar(widget.calendar!),
                if (_view == _CalendarView.year)
                  _yearCalendar(widget.calendar!),
                if (_view == _CalendarView.week)
                  _weekCalendar(widget.calendar!),
              ],
              const SizedBox(height: 20),
              ClinicSectionHeader(
                eyebrow: searching
                    ? 'Citas por paciente'
                    : 'Agenda · ${_view.label}',
                title: ready
                    ? '${widget.readStatus?.total ?? appointments.length} cita${(widget.readStatus?.total ?? appointments.length) == 1 ? '' : 's'}'
                    : 'Consultar citas',
              ),
              const SizedBox(height: 12),
              if (widget.readStatus != null)
                ClinicReadFeedback(status: widget.readStatus!),
              if (ready && appointments.isEmpty)
                ClinicCard(
                  child: Column(
                    children: [
                      const Icon(
                        Icons.event_available_outlined,
                        size: 34,
                        color: ClinicColors.muted,
                      ),
                      const SizedBox(height: 12),
                      Text(
                        widget.snapshot.isPreview
                            ? 'No hay citas de demostración en esta selección.'
                            : 'No hay citas autorizadas en esta selección.',
                        textAlign: TextAlign.center,
                        style: const TextStyle(
                          color: ClinicColors.muted,
                          height: 1.5,
                        ),
                      ),
                    ],
                  ),
                ),
              if (ready)
                for (final appointment in appointments) ...[
                  _AppointmentCard(
                    appointment: appointment,
                    showDate: searching || _view != _CalendarView.day,
                    onOpen: () {
                      if (widget.snapshot.isPreview) {
                        _showAppointment(context, appointment);
                      } else {
                        widget.onOpenAppointment?.call(appointment);
                      }
                    },
                  ),
                  const SizedBox(height: 10),
                ],
              if (ready && widget.readStatus != null)
                ClinicReadPager(status: widget.readStatus!),
            ],
          ],
        ),
      ),
    );
  }

  Widget _dayStrip() {
    const labels = ['Lun', 'Mar', 'Mié', 'Jue', 'Vie', 'Sáb', 'Dom'];
    return SingleChildScrollView(
      scrollDirection: Axis.horizontal,
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          for (var offset = -3; offset <= 3; offset++)
            Builder(
              builder: (context) {
                final day = DateTime(
                  _selectedDate.year,
                  _selectedDate.month,
                  _selectedDate.day + offset,
                );
                final selected = DateUtils.isSameDay(day, _selectedDate);
                final count = widget.snapshot.isPreview
                    ? widget.snapshot.appointments
                          .where(
                            (item) =>
                                DateUtils.isSameDay(item.displayStart, day),
                          )
                          .length
                    : selected &&
                          widget.readStatus?.ready == true &&
                          _search.text.trim().isEmpty
                    ? widget.readStatus?.total
                    : null;
                return Padding(
                  padding: const EdgeInsets.only(right: 7),
                  child: Semantics(
                    button: true,
                    selected: selected,
                    label: count == null
                        ? clinicLongDate(day)
                        : '${clinicLongDate(day)}, $count citas',
                    onTap: () => _selectDate(day),
                    excludeSemantics: true,
                    child: Container(
                      width: 66,
                      decoration: BoxDecoration(
                        gradient: selected
                            ? const LinearGradient(
                                colors: [ClinicColors.teal, ClinicColors.blue],
                                begin: Alignment.topLeft,
                                end: Alignment.bottomRight,
                              )
                            : null,
                        color: selected ? null : Colors.white,
                        borderRadius: BorderRadius.circular(17),
                        border: Border.all(
                          color: selected
                              ? Colors.transparent
                              : ClinicColors.line,
                        ),
                      ),
                      child: Material(
                        type: MaterialType.transparency,
                        borderRadius: BorderRadius.circular(17),
                        clipBehavior: Clip.antiAlias,
                        child: InkWell(
                          key: ValueKey('agenda-day-${clinicDate(day)}'),
                          onTap: () => _selectDate(day),
                          child: Padding(
                            padding: const EdgeInsets.symmetric(
                              vertical: 12,
                              horizontal: 6,
                            ),
                            child: Column(
                              mainAxisSize: MainAxisSize.min,
                              children: [
                                Text(
                                  labels[day.weekday - 1],
                                  style: TextStyle(
                                    color: selected
                                        ? Colors.white
                                        : ClinicColors.muted,
                                    fontSize: 11,
                                    fontWeight: FontWeight.w700,
                                  ),
                                ),
                                const SizedBox(height: 6),
                                Text(
                                  '${day.day}',
                                  style: TextStyle(
                                    color: selected
                                        ? Colors.white
                                        : ClinicColors.ink,
                                    fontSize: 23,
                                    fontWeight: FontWeight.w800,
                                  ),
                                ),
                                const SizedBox(height: 6),
                                Text(
                                  count == null ? '—' : '$count',
                                  style: TextStyle(
                                    color: selected
                                        ? Colors.white
                                        : ClinicColors.navy2,
                                    fontSize: 10,
                                    fontWeight: FontWeight.w800,
                                  ),
                                ),
                              ],
                            ),
                          ),
                        ),
                      ),
                    ),
                  ),
                );
              },
            ),
        ],
      ),
    );
  }

  Widget _rangeNavigation(ClinicalAgendaCalendar value) => Padding(
    padding: const EdgeInsets.only(bottom: 14),
    child: Row(
      children: [
        IconButton(
          tooltip: 'Período anterior',
          key: const Key('agenda-previous-range'),
          onPressed: value.previousDate == null
              ? null
              : () => _selectDate(value.previousDate!),
          icon: const Icon(Icons.chevron_left),
        ),
        Expanded(
          child: Text(
            '${clinicShortDate(value.rangeStart)} – ${clinicShortDate(value.rangeEnd)}',
            textAlign: TextAlign.center,
            style: const TextStyle(
              color: ClinicColors.navy2,
              fontWeight: FontWeight.w700,
              height: 1.5,
            ),
          ),
        ),
        IconButton(
          tooltip: 'Período siguiente',
          key: const Key('agenda-next-range'),
          onPressed: value.nextDate == null
              ? null
              : () => _selectDate(value.nextDate!),
          icon: const Icon(Icons.chevron_right),
        ),
      ],
    ),
  );

  Widget _weekCalendar(ClinicalAgendaCalendar value) => Padding(
    padding: const EdgeInsets.only(bottom: 14),
    child: SingleChildScrollView(
      scrollDirection: Axis.horizontal,
      child: Row(
        children: [
          for (final day in value.days)
            Padding(
              padding: const EdgeInsets.only(right: 8),
              child: ActionChip(
                key: ValueKey('agenda-week-${clinicDate(day.date)}'),
                label: Text('${clinicShortDate(day.date)} · ${day.total}'),
                onPressed: () => _navigate(day.date, _CalendarView.day),
              ),
            ),
        ],
      ),
    ),
  );

  Widget _monthCalendar(ClinicalAgendaCalendar value) {
    if (MediaQuery.textScalerOf(context).scale(14) > 20) {
      return Column(
        children: [
          for (final day in value.days)
            Padding(
              padding: const EdgeInsets.only(bottom: 8),
              child: ClinicCard(
                key: ValueKey('agenda-month-${clinicDate(day.date)}'),
                onTap: () => _navigate(day.date, _CalendarView.day),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(
                      clinicLongDate(day.date),
                      style: const TextStyle(fontWeight: FontWeight.w800),
                    ),
                    Text(
                      '${day.total} citas',
                      style: const TextStyle(color: ClinicColors.muted),
                    ),
                  ],
                ),
              ),
            ),
        ],
      );
    }
    final first = DateTime(_selectedDate.year, _selectedDate.month, 1);
    final length = DateTime(_selectedDate.year, _selectedDate.month + 1, 0).day;
    final leading = first.weekday - 1;
    final rows = ((leading + length) / 7).ceil();
    final counts = {
      for (final day in value.days) clinicDate(day.date): day.total,
    };
    const labels = ['L', 'M', 'M', 'J', 'V', 'S', 'D'];
    return Padding(
      padding: const EdgeInsets.only(bottom: 14),
      child: ClinicCard(
        child: Column(
          children: [
            Row(
              children: [
                for (final label in labels)
                  Expanded(
                    child: Text(
                      label,
                      textAlign: TextAlign.center,
                      style: const TextStyle(
                        fontWeight: FontWeight.w800,
                        color: ClinicColors.muted,
                      ),
                    ),
                  ),
              ],
            ),
            const SizedBox(height: 10),
            for (var row = 0; row < rows; row++)
              Row(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  for (var col = 0; col < 7; col++)
                    Expanded(
                      child: Builder(
                        builder: (context) {
                          final number = row * 7 + col - leading + 1;
                          if (number < 1 || number > length) {
                            return const SizedBox(height: 62);
                          }
                          final day = DateTime(first.year, first.month, number),
                              count =
                                  counts[clinicDate(
                                    DateTime(first.year, first.month, number),
                                  )];
                          final selected = DateUtils.isSameDay(
                            day,
                            _selectedDate,
                          );
                          return Semantics(
                            button: true,
                            selected: selected,
                            excludeSemantics: true,
                            onTap: () => _navigate(day, _CalendarView.day),
                            label:
                                '${clinicLongDate(day)}${count == null ? '' : ', $count citas'}',
                            child: InkWell(
                              key: ValueKey('agenda-month-${clinicDate(day)}'),
                              borderRadius: BorderRadius.circular(12),
                              onTap: () => _navigate(day, _CalendarView.day),
                              child: Container(
                                constraints: const BoxConstraints(
                                  minHeight: 62,
                                ),
                                decoration: BoxDecoration(
                                  color: selected ? ClinicColors.navy2 : null,
                                  borderRadius: BorderRadius.circular(12),
                                ),
                                padding: const EdgeInsets.symmetric(
                                  vertical: 8,
                                ),
                                child: Column(
                                  children: [
                                    Text(
                                      '$number',
                                      style: TextStyle(
                                        fontWeight: FontWeight.w800,
                                        color: selected
                                            ? Colors.white
                                            : ClinicColors.ink,
                                      ),
                                    ),
                                    const SizedBox(height: 4),
                                    Text(
                                      count == null ? '—' : '$count',
                                      style: TextStyle(
                                        fontSize: 11,
                                        color: selected
                                            ? Colors.white70
                                            : ClinicColors.muted,
                                      ),
                                    ),
                                  ],
                                ),
                              ),
                            ),
                          );
                        },
                      ),
                    ),
                ],
              ),
          ],
        ),
      ),
    );
  }

  Widget _yearCalendar(ClinicalAgendaCalendar value) => Padding(
    padding: const EdgeInsets.only(bottom: 14),
    child: Column(
      children: [
        for (final month in value.months)
          Padding(
            padding: const EdgeInsets.only(bottom: 8),
            child: ClinicCard(
              key: ValueKey('agenda-year-${month.month.month}'),
              onTap: () => _navigate(month.month, _CalendarView.month),
              child: Row(
                children: [
                  const Icon(
                    Icons.calendar_month_outlined,
                    color: ClinicColors.navy2,
                  ),
                  const SizedBox(width: 12),
                  Expanded(
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Text(
                          _monthLabel(month.month),
                          style: const TextStyle(fontWeight: FontWeight.w800),
                        ),
                        const SizedBox(height: 4),
                        Text(
                          '${month.total} citas',
                          style: const TextStyle(color: ClinicColors.muted),
                        ),
                      ],
                    ),
                  ),
                  const Icon(Icons.chevron_right),
                ],
              ),
            ),
          ),
      ],
    ),
  );

  String _monthLabel(DateTime month) {
    const labels = [
      'Enero',
      'Febrero',
      'Marzo',
      'Abril',
      'Mayo',
      'Junio',
      'Julio',
      'Agosto',
      'Septiembre',
      'Octubre',
      'Noviembre',
      'Diciembre',
    ];
    return '${labels[month.month - 1]} ${month.year}';
  }
}

String _normalize(String value) {
  var result = value.toLowerCase();
  const accents = {
    'á': 'a',
    'é': 'e',
    'í': 'i',
    'ó': 'o',
    'ú': 'u',
    'ü': 'u',
    'ñ': 'n',
  };
  accents.forEach((from, to) => result = result.replaceAll(from, to));
  return result;
}

class _ViewPreview extends StatelessWidget {
  const _ViewPreview({
    required this.view,
    required this.onDay,
    this.isPreview = true,
  });
  final _CalendarView view;
  final VoidCallback onDay;
  final bool isPreview;

  @override
  Widget build(BuildContext context) => ClinicCard(
    key: ValueKey('agenda-preview-${view.name}'),
    child: Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        ClinicStatusChip(
          label: isPreview
              ? 'Vista previa · sin conexión'
              : 'Adaptación nativa pendiente',
          icon: Icons.info_outline,
        ),
        const SizedBox(height: 16),
        Text(
          'Vista ${view.label}',
          style: const TextStyle(fontSize: 21, fontWeight: FontWeight.w800),
        ),
        const SizedBox(height: 9),
        const Text(
          'Esta demostración no consulta el calendario real. La selección de fecha se conserva. Iniciá sesión en la conexión clínica autorizada para usar las vistas completas.',
          style: TextStyle(color: ClinicColors.muted, height: 1.5),
        ),
        const SizedBox(height: 18),
        OutlinedButton(
          onPressed: onDay,
          child: const Text('Ver el día seleccionado'),
        ),
      ],
    ),
  );
}

class _AppointmentCard extends StatelessWidget {
  const _AppointmentCard({
    required this.appointment,
    required this.showDate,
    required this.onOpen,
  });
  final AppointmentSummary appointment;
  final bool showDate;
  final VoidCallback onOpen;

  @override
  Widget build(BuildContext context) {
    final service = Color(
      appointment.serviceColor ?? ClinicColors.line.toARGB32(),
    );
    final professional = Color(
      appointment.professionalColor ?? ClinicColors.line.toARGB32(),
    );
    final professionalInk =
        ThemeData.estimateBrightnessForColor(professional) == Brightness.dark
        ? Colors.white
        : ClinicColors.ink;
    return ClinicCard(
      key: ValueKey('agenda-appointment-${appointment.id}'),
      onTap: onOpen,
      padding: EdgeInsets.zero,
      radius: 19,
      color: Color.lerp(Colors.white, service, .12)!,
      child: Stack(
        children: [
          Positioned(
            top: 0,
            bottom: 0,
            left: 0,
            child: SizedBox(width: 4, child: ColoredBox(color: service)),
          ),
          Positioned(
            top: 0,
            bottom: 0,
            right: 0,
            child: SizedBox(width: 3, child: ColoredBox(color: professional)),
          ),
          Padding(
            padding: const EdgeInsets.fromLTRB(15, 14, 9, 15),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                if (appointment.paid == true ||
                    appointment.courtesy == true) ...[
                  Align(
                    alignment: Alignment.centerRight,
                    child: ClinicStatusChip(
                      label: appointment.paid == true ? 'PAGADA' : 'CORTESÍA',
                      color: appointment.paid == true
                          ? const Color(0xFF16724F)
                          : const Color(0xFF7E22CE),
                    ),
                  ),
                  const SizedBox(height: 7),
                ],
                if (showDate) ...[
                  Text(
                    clinicShortDate(appointment.displayStart),
                    style: const TextStyle(
                      color: ClinicColors.navy2,
                      fontSize: 11,
                      fontWeight: FontWeight.w800,
                    ),
                  ),
                  const SizedBox(height: 7),
                ],
                Row(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Expanded(
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Text(
                            clinicTime(
                              appointment.startsAt,
                              wallClock: appointment.wallClock,
                            ),
                            style: const TextStyle(
                              color: ClinicColors.navy,
                              fontSize: 12,
                              fontWeight: FontWeight.w800,
                            ),
                          ),
                          const SizedBox(height: 5),
                          Text(
                            appointment.patientName,
                            style: const TextStyle(
                              fontSize: 16,
                              fontWeight: FontWeight.w800,
                              height: 1.25,
                            ),
                          ),
                          if (appointment.service != null)
                            const SizedBox(height: 5),
                          if (appointment.service != null)
                            Text(
                              appointment.service!,
                              style: const TextStyle(
                                color: ClinicColors.muted,
                                fontSize: 12,
                                height: 1.4,
                              ),
                            ),
                        ],
                      ),
                    ),
                    IconButton(
                      tooltip: 'Ver detalle de la cita',
                      onPressed: onOpen,
                      icon: const Icon(
                        Icons.more_horiz,
                        color: ClinicColors.navy,
                      ),
                    ),
                  ],
                ),
                if (appointment.professional != null)
                  const SizedBox(height: 10),
                if (appointment.professional != null)
                  ClinicStatusChip(
                    label: appointment.professional!,
                    color: professionalInk,
                    background: professional,
                  ),
                const SizedBox(height: 9),
                Wrap(
                  spacing: 7,
                  runSpacing: 7,
                  children: [
                    ClinicStatusChip(
                      label: appointment.status.toUpperCase(),
                      color: const Color(0xFF806013),
                      background: const Color(0xFFFFF5D9),
                    ),
                    if (appointment.virtual)
                      const ClinicStatusChip(
                        label: 'VIRTUAL',
                        icon: Icons.computer_outlined,
                        color: Color(0xFF176575),
                      ),
                    if (appointment.courtesy == true)
                      const ClinicStatusChip(
                        label: 'CORTESÍA',
                        color: Color(0xFF7E22CE),
                      ),
                  ],
                ),
              ],
            ),
          ),
        ],
      ),
    );
  }
}

Future<void> _showAppointment(
  BuildContext context,
  AppointmentSummary appointment,
) async {
  await showModalBottomSheet<void>(
    context: context,
    isScrollControlled: true,
    useSafeArea: true,
    builder: (context) => ClinicAppointmentDetails(appointment: appointment),
  );
}

class ClinicAppointmentDetails extends StatelessWidget {
  const ClinicAppointmentDetails({
    super.key,
    required this.appointment,
    this.isPreview = true,
    this.onEdit,
    this.onEditLinkedControl,
    this.onControlAction,
    this.editableLinkedKinds = const {},
    this.onAction,
    this.executableActions = const {},
    this.onPhotos,
  });
  final AppointmentSummary appointment;
  final bool isPreview;
  final VoidCallback? onEdit;
  final ValueChanged<ClinicalLinkedControlDescriptor>? onEditLinkedControl;
  final ValueChanged<ClinicalAppointmentControlAction>? onControlAction;
  final Set<String> editableLinkedKinds;
  final ValueChanged<ClinicalAppointmentAction>? onAction;
  final Set<String> executableActions;
  final VoidCallback? onPhotos;

  @override
  Widget build(BuildContext context) => FractionallySizedBox(
    heightFactor: .85,
    child: SafeArea(
      top: false,
      child: ListView(
        padding: const EdgeInsets.fromLTRB(20, 4, 20, 24),
        children: [
          ClinicStatusChip(
            label: isPreview
                ? 'Vista previa · sólo lectura'
                : 'Consulta autorizada',
            icon: Icons.visibility_outlined,
          ),
          const SizedBox(height: 16),
          Text(
            'Detalle de la cita',
            style: Theme.of(context).textTheme.labelLarge
                ?.copyWith(color: ClinicColors.muted),
          ),
          const SizedBox(height: 7),
          Text(
            appointment.patientName,
            style: Theme.of(context).textTheme.headlineSmall
                ?.copyWith(fontWeight: FontWeight.w800),
          ),
          const SizedBox(height: 18),
          ClinicCard(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                if (appointment.service != null)
                  _DetailValue(
                    label: 'Tipo de consulta',
                    value: appointment.service!,
                  ),
                if (appointment.professional != null)
                  _DetailValue(
                    label: 'Profesional',
                    value: appointment.professional!,
                  ),
                _DetailValue(
                  label: 'Inicio',
                  value:
                      '${clinicShortDate(appointment.displayStart)} · ${clinicTime(appointment.startsAt, wallClock: appointment.wallClock)}',
                ),
                _DetailValue(
                  label: 'Finalización',
                  value:
                      '${clinicShortDate(appointment.displayEnd)} · ${clinicTime(appointment.endsAt, wallClock: appointment.wallClock)}',
                ),
                _DetailValue(label: 'Estado', value: appointment.status),
                _DetailValue(
                  label: 'Modalidad',
                  value: appointment.virtual ? 'Virtual' : 'Presencial',
                ),
                if (appointment.paid == true ||
                    appointment.courtesy == true ||
                    (appointment.paid != null && appointment.courtesy != null))
                  _DetailValue(
                    label: 'Pago',
                    value: appointment.paid == true
                        ? 'Pagada'
                        : appointment.courtesy == true
                        ? 'Cortesía'
                        : 'Sin marca de pago',
                  ),
              ],
            ),
          ),
          const SizedBox(height: 16),
          Text(
            isPreview
                ? 'No se puede editar, reagendar ni guardar desde esta vista previa. Ningún cambio se envía al sistema.'
                : onEdit == null
                ? 'Los campos mostrados dependen de los permisos de esta sesión.'
                : 'Podés editar los datos de esta cita usando los permisos actuales del sistema.',
            style: const TextStyle(color: ClinicColors.muted, height: 1.5),
          ),
          const SizedBox(height: 20),
          if (onEdit != null) ...[
            FilledButton.icon(
              key: const Key('edit-native-appointment'),
              onPressed: onEdit,
              icon: const Icon(Icons.edit_outlined),
              label: const Text('Editar cita'),
            ),
            const SizedBox(height: 12),
          ],
          if (onPhotos != null) ...[
            OutlinedButton.icon(
              key: const Key('appointment-photos'),
              onPressed: onPhotos,
              icon: const Icon(Icons.photo_library_outlined),
              label: const Text('Fotos de la cirugía'),
            ),
            const SizedBox(height: 12),
          ],
          if (onEditLinkedControl != null)
            for (final descriptor in appointment.linkedControls)
              if (descriptor.canEdit &&
                  !appointment.controlActions.any(
                    (a) => a.scope.kind == descriptor.scope.kind,
                  ) &&
                  editableLinkedKinds.contains(descriptor.scope.kind))
                Padding(
                  padding: const EdgeInsets.only(bottom: 12),
                  child: OutlinedButton.icon(
                    key: ValueKey(
                      'edit-native-appointment-control-${descriptor.scope.kind}',
                    ),
                    onPressed: () => onEditLinkedControl!(descriptor),
                    icon: const Icon(Icons.edit_calendar_outlined),
                    label: Text(
                      'Editar sesión de ${descriptor.scope.kind == 'camara_hiperbarica' ? 'cámara hiperbárica' : 'terapia postquirúrgica'} · ${descriptor.sourceName}',
                    ),
                  ),
                ),
          if (onControlAction != null)
            for (final action in appointment.controlActions)
              if (action.canRead || action.canCreate)
                Padding(
                  padding: const EdgeInsets.only(bottom: 12),
                  child: OutlinedButton.icon(
                    key: ValueKey('appointment-control-${action.scope.kind}'),
                    onPressed: () => onControlAction!(action),
                    icon: Icon(
                      action.canCreate
                          ? Icons.add_circle_outline
                          : Icons.visibility_outlined,
                    ),
                    label: Text(action.label),
                  ),
                ),
          if (onAction != null)
            for (final action in appointment.actions)
              if (action.canExecute &&
                  executableActions.contains(action.scope.action))
                Padding(
                  padding: const EdgeInsets.only(bottom: 12),
                  child: OutlinedButton.icon(
                    key: ValueKey(
                      'native-appointment-action-${action.scope.action}',
                    ),
                    onPressed: () => onAction!(action),
                    icon: Icon(switch (action.scope.action) {
                      'reschedule' => Icons.edit_calendar_outlined,
                      'state' => Icons.fact_check_outlined,
                      'cancel' => Icons.event_busy_outlined,
                      _ => Icons.bookmark_border,
                    }),
                    label: Text(action.label),
                  ),
                ),
          FilledButton(
            onPressed: () => Navigator.of(context).pop(),
            child: const Text('Cerrar'),
          ),
        ],
      ),
    ),
  );
}

class _DetailValue extends StatelessWidget {
  const _DetailValue({required this.label, required this.value});
  final String label;
  final String value;

  @override
  Widget build(BuildContext context) => Padding(
    padding: const EdgeInsets.only(bottom: 14),
    child: Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Text(
          label.toUpperCase(),
          style: const TextStyle(
            color: ClinicColors.muted,
            fontSize: 10,
            fontWeight: FontWeight.w800,
            letterSpacing: .8,
          ),
        ),
        const SizedBox(height: 5),
        Text(
          value,
          style: const TextStyle(
            fontSize: 15,
            fontWeight: FontWeight.w700,
            height: 1.4,
          ),
        ),
      ],
    ),
  );
}
