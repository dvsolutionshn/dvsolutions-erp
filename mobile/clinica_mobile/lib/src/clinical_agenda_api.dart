part of 'clinical_api.dart';

void _validateAppointmentScope(ClinicalAppointmentActionScope scope) {
  _validateId(scope.appointmentId);
  if (BigInt.parse(scope.appointmentId) > BigInt.parse('9223372036854775807') ||
      !clinicalAppointmentActions.contains(scope.action) ||
      !_allowed(scope.sourceCompanySlug)) {
    throw const ClinicalFailure('invalid_request');
  }
}

void _matchAppointmentScope(
  Map<String, dynamic> data,
  ClinicalAppointmentActionScope requested,
) {
  const keys = {'appointment_id', 'action', 'source_company_slug'};
  if (data.keys.toSet().difference(keys).isNotEmpty ||
      !keys.every(data.containsKey) ||
      _relationId(data['appointment_id']) != requested.appointmentId ||
      data['action'] != requested.action ||
      data['source_company_slug'] != requested.sourceCompanySlug) {
    throw const ClinicalFailure('invalid_response');
  }
}

List<ClinicalAppointmentAction> _appointmentActions(
  Map<String, dynamic> data, {
  String? sourceFromMeta,
}) {
  final raw = data['actions'] ?? const [];
  if (raw is! List ||
      raw.length > clinicalAppointmentActions.length ||
      (raw.isNotEmpty &&
          (sourceFromMeta == null || !_allowed(sourceFromMeta)))) {
    throw const ClinicalFailure('invalid_response');
  }
  final seen = <String>{};
  return List.unmodifiable(
    raw.map((value) {
      final item = _object(value), action = _string(item, 'action');
      if (!clinicalAppointmentActions.contains(action) || !seen.add(action)) {
        throw const ClinicalFailure('invalid_response');
      }
      return ClinicalAppointmentAction(
        scope: ClinicalAppointmentActionScope(
          appointmentId: _id(data),
          action: action,
          sourceCompanySlug: sourceFromMeta!,
        ),
        label: _string(item, 'label'),
        canExecute: _boolean(item, 'can_execute'),
      );
    }),
  );
}

DateTime _agendaDay(Object? value) {
  if (value is! String) throw const ClinicalFailure('invalid_response');
  _day(value);
  return DateTime.parse(value);
}

int _agendaCount(Object? value) {
  if (value is! int || value < 0 || value > 2147483647) {
    throw const ClinicalFailure('invalid_response');
  }
  return value;
}

// Calendar components stay wall-clock values, regardless of the device zone.
abstract final class DateUtilsCompat {
  static bool outsideDayRange(DateTime value, DateTime first, DateTime last) {
    final day = DateTime(value.year, value.month, value.day);
    return day.isBefore(first) || day.isAfter(last);
  }
}

ClinicalAgendaCalendar? _agendaCalendar(
  Map<String, dynamic> json, {
  required String view,
  required String selectedDate,
  required bool searching,
}) {
  final meta = _object(json['meta']), data = _object(json['data']);
  // Existing day responses remain compatible; new views require explicit data.
  if (!meta.containsKey('view') && view == 'day') return null;
  if (meta['view'] != view) throw const ClinicalFailure('invalid_response');
  final first = _agendaDay(meta['range_start']),
      last = _agendaDay(meta['range_end']);
  final previous = meta['previous_date'] == null
      ? null
      : _agendaDay(meta['previous_date']);
  final next = meta['next_date'] == null ? null : _agendaDay(meta['next_date']);
  final searchScope = _string(meta, 'search_scope');
  final selected = _agendaDay(selectedDate);
  if (last.isBefore(first) ||
      last.difference(first).inDays > 366 ||
      (view != 'upcoming' &&
          DateUtilsCompat.outsideDayRange(selected, first, last)) ||
      (view == 'upcoming' && selected.isAfter(last)) ||
      searchScope !=
          (searching
              ? 'all_dates'
              : view == 'day'
              ? 'date'
              : 'range')) {
    throw const ClinicalFailure('invalid_response');
  }
  final aggregate = _object(data['calendar']);
  final rawDays = aggregate['days'], rawMonths = aggregate['months'];
  if (rawDays is! List ||
      rawDays.length > 61 ||
      rawMonths is! List ||
      rawMonths.length > 12 ||
      (searching && (rawDays.isNotEmpty || rawMonths.isNotEmpty))) {
    throw const ClinicalFailure('invalid_response');
  }
  final seenDays = <String>{}, seenMonths = <String>{};
  final days = <ClinicalCalendarDay>[];
  for (final raw in rawDays) {
    final item = _object(raw), date = _agendaDay(item['date']);
    final total = _agendaCount(item['count']);
    if (!seenDays.add(clinicDate(date)) ||
        DateUtilsCompat.outsideDayRange(date, first, last)) {
      throw const ClinicalFailure('invalid_response');
    }
    days.add(ClinicalCalendarDay(date, total));
  }
  final months = <ClinicalCalendarMonth>[];
  for (final raw in rawMonths) {
    final item = _object(raw), month = _string(item, 'month');
    if (!RegExp(r'^[0-9]{4}-(0[1-9]|1[0-2])$').hasMatch(month)) {
      throw const ClinicalFailure('invalid_response');
    }
    final date = _agendaDay('$month-01'), total = _agendaCount(item['count']);
    if (!seenMonths.add(month) ||
        date.year != DateTime.parse(selectedDate).year) {
      throw const ClinicalFailure('invalid_response');
    }
    months.add(ClinicalCalendarMonth(date, total));
  }
  days.sort((a, b) => a.date.compareTo(b.date));
  months.sort((a, b) => a.month.compareTo(b.month));
  return ClinicalAgendaCalendar(
    view: view,
    rangeStart: first,
    rangeEnd: last,
    previousDate: previous,
    nextDate: next,
    searchScope: searchScope,
    days: List.unmodifiable(days),
    months: List.unmodifiable(months),
  );
}
