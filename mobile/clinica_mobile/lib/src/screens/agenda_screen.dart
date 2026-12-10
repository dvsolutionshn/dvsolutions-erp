import 'package:flutter/material.dart';

import '../models.dart';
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
  });
  final ClinicSnapshot snapshot;
  final ValueChanged<DateTime> onDateChanged;
  final VoidCallback onBack;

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
  }

  @override
  void didUpdateWidget(covariant AgendaScreen oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (!DateUtils.isSameDay(oldWidget.snapshot.date, widget.snapshot.date)) {
      _selectedDate = DateUtils.dateOnly(widget.snapshot.date);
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
    final query = _normalize(_search.text.trim());
    final today = DateUtils.dateOnly(DateTime.now());
    final result = widget.snapshot.appointments.where((item) {
      final start = item.startsAt.toLocal();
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
                  FilledButton.icon(
                    style: FilledButton.styleFrom(
                      backgroundColor: Colors.white,
                      foregroundColor: ClinicColors.navy2,
                    ),
                    onPressed: () =>
                        showClinicPreview(context, title: 'Nueva cita'),
                    icon: const Icon(Icons.add, size: 19),
                    label: const Text('Nueva cita · vista previa'),
                  ),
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
                  const Text(
                    'Búsqueda en los datos de demostración disponibles; el historial real no está conectado.',
                    style: TextStyle(
                      fontSize: 12,
                      color: ClinicColors.muted,
                      height: 1.5,
                    ),
                  ),
                  const SizedBox(height: 14),
                  TextField(
                    key: const ValueKey('agenda-patient-search'),
                    controller: _search,
                    onChanged: (_) => setState(() {}),
                    textInputAction: TextInputAction.search,
                    decoration: InputDecoration(
                      labelText: 'Nombre del paciente',
                      hintText: 'Buscar por nombre...',
                      prefixIcon: const Icon(Icons.search),
                      suffixIcon: _search.text.isEmpty
                          ? null
                          : IconButton(
                              tooltip: 'Limpiar búsqueda',
                              onPressed: () => setState(_search.clear),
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
                      if (value != null) setState(() => _period = value);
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
                        onSelected: (_) => setState(() => _view = view),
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
            if (_view != _CalendarView.day)
              _ViewPreview(
                view: _view,
                onDay: () => setState(() => _view = _CalendarView.day),
              )
            else ...[
              _dayStrip(),
              const SizedBox(height: 20),
              ClinicSectionHeader(
                eyebrow: searching ? 'Citas por paciente' : 'Agenda del día',
                title:
                    '${appointments.length} cita${appointments.length == 1 ? '' : 's'}',
              ),
              const SizedBox(height: 12),
              if (appointments.isEmpty)
                const ClinicCard(
                  child: Column(
                    children: [
                      Icon(
                        Icons.event_available_outlined,
                        size: 34,
                        color: ClinicColors.muted,
                      ),
                      SizedBox(height: 12),
                      Text(
                        'No hay citas de demostración en esta selección.',
                        textAlign: TextAlign.center,
                        style: TextStyle(
                          color: ClinicColors.muted,
                          height: 1.5,
                        ),
                      ),
                    ],
                  ),
                ),
              for (final appointment in appointments) ...[
                _AppointmentCard(
                  appointment: appointment,
                  showDate: searching,
                  onOpen: () => _showAppointment(context, appointment),
                ),
                const SizedBox(height: 10),
              ],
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
                final count = widget.snapshot.appointments
                    .where(
                      (item) =>
                          DateUtils.isSameDay(item.startsAt.toLocal(), day),
                    )
                    .length;
                return Padding(
                  padding: const EdgeInsets.only(right: 7),
                  child: Semantics(
                    button: true,
                    selected: selected,
                    label: '${clinicLongDate(day)}, $count citas',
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
                                  '$count',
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
  const _ViewPreview({required this.view, required this.onDay});
  final _CalendarView view;
  final VoidCallback onDay;

  @override
  Widget build(BuildContext context) => ClinicCard(
    key: ValueKey('agenda-preview-${view.name}'),
    child: Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        const ClinicStatusChip(
          label: 'Vista previa · en preparación',
          icon: Icons.info_outline,
        ),
        const SizedBox(height: 16),
        Text(
          'Vista ${view.label}',
          style: const TextStyle(fontSize: 21, fontWeight: FontWeight.w800),
        ),
        const SizedBox(height: 9),
        const Text(
          'Este calendario nativo todavía no está implementado. La selección de fecha se conserva; no se cargan ni modifican citas reales.',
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
    final service = Color(appointment.serviceColor);
    final professional = Color(appointment.professionalColor);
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
                if (appointment.paid || appointment.courtesy) ...[
                  Align(
                    alignment: Alignment.centerRight,
                    child: ClinicStatusChip(
                      label: appointment.paid ? 'PAGADA' : 'CORTESÍA',
                      color: appointment.paid
                          ? const Color(0xFF16724F)
                          : const Color(0xFF7E22CE),
                    ),
                  ),
                  const SizedBox(height: 7),
                ],
                if (showDate) ...[
                  Text(
                    clinicShortDate(appointment.startsAt.toLocal()),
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
                            clinicTime(appointment.startsAt),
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
                          const SizedBox(height: 5),
                          Text(
                            appointment.service,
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
                const SizedBox(height: 10),
                ClinicStatusChip(
                  label: appointment.professional,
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
                    if (appointment.courtesy)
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
    builder: (context) => FractionallySizedBox(
      heightFactor: .85,
      child: SafeArea(
        top: false,
        child: ListView(
          padding: const EdgeInsets.fromLTRB(20, 4, 20, 24),
          children: [
            const ClinicStatusChip(
              label: 'Vista previa · sólo lectura',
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
                  _DetailValue(
                    label: 'Tipo de consulta',
                    value: appointment.service,
                  ),
                  _DetailValue(
                    label: 'Profesional',
                    value: appointment.professional,
                  ),
                  _DetailValue(
                    label: 'Inicio',
                    value:
                        '${clinicShortDate(appointment.startsAt.toLocal())} · ${clinicTime(appointment.startsAt)}',
                  ),
                  _DetailValue(
                    label: 'Finalización',
                    value:
                        '${clinicShortDate(appointment.endsAt.toLocal())} · ${clinicTime(appointment.endsAt)}',
                  ),
                  _DetailValue(label: 'Estado', value: appointment.status),
                  _DetailValue(
                    label: 'Modalidad',
                    value: appointment.virtual ? 'Virtual' : 'Presencial',
                  ),
                  _DetailValue(
                    label: 'Pago',
                    value: appointment.paid
                        ? 'Pagada'
                        : appointment.courtesy
                        ? 'Cortesía'
                        : 'Sin marca de pago',
                  ),
                ],
              ),
            ),
            const SizedBox(height: 16),
            const Text(
              'No se puede editar, reagendar ni guardar desde esta vista previa. Ningún cambio se envía al sistema.',
              style: TextStyle(color: ClinicColors.muted, height: 1.5),
            ),
            const SizedBox(height: 20),
            FilledButton(
              onPressed: () => Navigator.of(context).pop(),
              child: const Text('Cerrar'),
            ),
          ],
        ),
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
