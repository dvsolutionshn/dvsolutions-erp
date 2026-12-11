"""Bounded native calendar ranges over the original mobile agenda policy.

Date windows and navigation match CRM's _contexto_calendario. Appointment
projection, source/device checks and Servicios' Unicode professional predicate
remain the existing authorities. Every view returns at most one requested page;
calendar summaries contain only <=61 day counts or 12 month counts, never a
year of patient records in memory. Name searches retain the old all-date scope.
"""

from datetime import date as calendar_date, datetime, time, timedelta, timezone as datetime_timezone

from django.db.models import Count, Q
from django.db.models.functions import TruncDate, TruncMonth
from django.utils import timezone

from . import queries


VIEWS = frozenset({"day", "week", "month", "agenda", "upcoming", "year"})


def _day_shift(value, days):
    try:
        return value + timedelta(days=days)
    except (OverflowError, ValueError):
        return None


def _year_shift(value, step):
    year = value.year + step
    return calendar_date(year, value.month, min(value.day, 28)) if 1 <= year <= 9999 else None


def _range(selected, view):
    """Return inclusive civil dates and original previous/next anchors."""
    if not isinstance(view, str) or view not in VIEWS:
        raise ValueError("La vista de agenda no es válida.")
    if view == "upcoming":
        start = max(selected, timezone.localdate(timezone=timezone.get_default_timezone()))
        end = _day_shift(start, 60)
        previous, following = _day_shift(start, -30), _day_shift(start, 30)
    elif view == "agenda":
        start, end = selected, _day_shift(selected, 30)
        previous, following = _day_shift(start, -30), _day_shift(start, 30)
    elif view == "year":
        start, end = calendar_date(selected.year, 1, 1), calendar_date(selected.year, 12, 31)
        previous, following = _year_shift(selected, -1), _year_shift(selected, 1)
    elif view == "month":
        start = selected.replace(day=1)
        following = (calendar_date(start.year + 1, 1, 1) if start.month == 12 and start.year < 9999
                     else calendar_date(start.year, start.month + 1, 1) if start.month < 12 else None)
        end = _day_shift(following, -1) if following else calendar_date(9999, 12, 31)
        prior_day = _day_shift(start, -1)
        previous = prior_day.replace(day=1) if prior_day else None
    elif view == "week":
        start = _day_shift(selected, -selected.weekday())
        end = _day_shift(start, 6) if start else None
        previous, following = (_day_shift(start, -7), _day_shift(start, 7)) if start else (None, None)
    else:
        start = end = selected
        previous, following = _day_shift(selected, -1), _day_shift(selected, 1)
    if start is None or end is None:
        raise ValueError("La fecha excede el rango del calendario.")
    return start, end, previous, following


def _bounds(start, end):
    following = _day_shift(end, 1)
    if following is None:
        raise ValueError("La fecha excede el rango del calendario.")
    zone = timezone.get_default_timezone()
    lower = timezone.make_aware(datetime.combine(start, time.min), zone)
    upper = timezone.make_aware(datetime.combine(following, time.min), zone)
    # Some valid civil dates overflow when adapted to database UTC instants.
    # Reject them as invalid input before any calendar queryset is evaluated.
    try:
        lower.utcoffset()
        upper.utcoffset()
        lower.astimezone(datetime_timezone.utc)
        upper.astimezone(datetime_timezone.utc)
    except (OverflowError, ValueError):
        raise ValueError("La fecha excede el rango horario permitido.") from None
    return lower, upper


def _calendar_shape(start, end, view, counts):
    if view == "year":
        return {"days": [], "months": [
            {"month": f"{start.year:04d}-{number:02d}", "count": counts.get(number, 0)}
            for number in range(1, 13)]}
    return {"days": [{"date": (start + timedelta(days=index)).isoformat(),
                      "count": counts.get(start + timedelta(days=index), 0)}
                     for index in range((end - start).days + 1)], "months": []}


def _database_calendar(queryset, start, end, view):
    zone = timezone.get_default_timezone()
    bucket = TruncMonth("fecha_hora", tzinfo=zone) if view == "year" else TruncDate("fecha_hora", tzinfo=zone)
    groups = queryset.order_by().annotate(_calendar_bucket=bucket).values("_calendar_bucket").annotate(
        _calendar_count=Count("pk")).order_by("_calendar_bucket")
    counts = {(row["_calendar_bucket"].month if view == "year" else row["_calendar_bucket"]): row["_calendar_count"]
              for row in groups}
    return _calendar_shape(start, end, view, counts)


def _mirror_page(queryset, company, page, page_size, serialize, *, start, end, view, searching):
    """One streamed pass, one result page, bounded civil-calendar counters.

    Exact Unicode mirror totals require inspecting candidates. The original
    Python predicate is NOT approximated by a substring or truncated ID set.
    Production PostgreSQL must retain server-side cursors for bounded driver
    memory, matching queries._mirror_page's existing deployment constraint.
    """
    offset, rows, count, counts = (page - 1) * page_size, [], 0, {}
    for appointment in queryset.iterator(chunk_size=200):
        if not queries._cita_pertenece_agenda_espejo(appointment, company):
            continue
        if offset <= count < offset + page_size + 1:
            rows.append(appointment)
        count += 1
        if not searching:
            day = timezone.localtime(appointment.fecha_hora, timezone.get_default_timezone()).date()
            key = day.month if view == "year" else day
            counts[key] = counts.get(key, 0) + 1
    return ({"items": [serialize(appointment) for appointment in rows[:page_size]],
             "calendar": {"days": [], "months": []} if searching else _calendar_shape(start, end, view, counts)},
            {"page": page, "page_size": page_size, "has_more": len(rows) > page_size,
             "next_page": page + 1 if len(rows) > page_size else None, "total": count})


def listing(request, company, date=None, q="", period="all", page=1, page_size=25, view="day"):
    source, readonly, clinical_details = queries._agenda_scope(request, company)
    q, page, page_size = queries._parameters(q, page, page_size)
    selected = queries._date(date)
    if not isinstance(period, str) or period not in {"all", "past", "future"}:
        raise ValueError("El período solicitado no es válido.")
    start, end, previous, following = _range(selected, view)
    lower, upper = _bounds(start, end)
    queryset = queries._appointments(source)
    q = " ".join(q.split())
    if q:
        for term in q.split():
            queryset = queryset.filter(Q(paciente__isnull=False, paciente__nombre__icontains=term)
                | Q(paciente__isnull=True, cliente__nombre__icontains=term))
    else:
        queryset = queryset.filter(fecha_hora__gte=lower, fecha_hora__lt=upper)
    now = timezone.now()
    if period == "past":
        queryset = queryset.filter(fecha_hora__lt=now)
    elif period == "future":
        queryset = queryset.filter(fecha_hora__gte=now)
    queryset = queryset.order_by(*(("fecha_hora", "pk") if period == "future" or not q else ("-fecha_hora", "-pk")))
    serialize = lambda appointment: queries._appointment(appointment, readonly=readonly, clinical_details=clinical_details)
    if queries._is_servicios_mirror(company, source):
        data, meta = _mirror_page(queryset, company, page, page_size, serialize,
            start=start, end=end, view=view, searching=bool(q))
    else:
        result = queries._page(queryset, page, page_size, "clinical" if clinical_details else "basic", serialize)
        data, meta = result["data"], result["meta"]
        data["calendar"] = {"days": [], "months": []} if q else _database_calendar(queryset, start, end, view)
    meta.update({"view": view, "range_start": start.isoformat(), "range_end": end.isoformat(),
        "previous_date": previous.isoformat() if previous else None, "next_date": following.isoformat() if following else None,
        "projection": "clinical" if clinical_details else "basic", "selected_date": selected.isoformat(),
        "source_company_slug": source.slug, "timezone": str(timezone.get_default_timezone()),
        "search_scope": "all_dates" if q else "date" if view == "day" else "range"})
    return {"data": data, "meta": meta}
