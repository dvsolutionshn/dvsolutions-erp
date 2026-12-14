"""Read-only Meta message counters, scoped to one company's connected number.

Meta reference: https://developers.facebook.com/documentation/business-messaging/whatsapp/analytics
Messaging analytics uses HALF_HOUR/DAY/MONTH; product types 0 and 2 are outbound.
Half-hour buckets let us group local calendar periods without relabeling UTC days.
This module never enables insights, sends messages, or queries message contents.
"""
import copy
from datetime import datetime, time, timedelta
import hashlib
from http.client import HTTPException
import json
import re
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from django.core.cache import cache
from django.utils import timezone


_ZONE = ZoneInfo("America/Tegucigalpa")
_BUCKET_SECONDS = 1800
_MAX_RESPONSE_BYTES = 2 * 1024 * 1024
_MAX_COUNT = 2**63 - 1
_SUCCESS_TTL = 300
_FAILURE_TTL = 60
_UNAVAILABLE = "No se pudieron consultar las estadísticas de Meta. Inténtelo nuevamente más tarde."
_UNCONFIGURED = "Configure y active la conexión de WhatsApp para consultar sus estadísticas."


class _AnalyticsUnavailable(Exception):
    """Internal marker; upstream response bodies are deliberately not retained."""


def _number(value, *, display=False):
    if not isinstance(value, str):
        raise _AnalyticsUnavailable
    value = value.strip()
    if display:
        if not re.fullmatch(r"\+?[0-9 ()-]+", value):
            raise _AnalyticsUnavailable
        value = re.sub(r"[ ()-]", "", value)
    if not re.fullmatch(r"\+?[0-9]{7,15}", value):
        raise _AnalyticsUnavailable
    return value.lstrip("+")


def _get_json(version, asset_id, fields, token):
    # Assets and version are validated before interpolation; credentials stay in headers.
    request = Request(
        f"https://graph.facebook.com/{version}/{asset_id}?{urlencode({'fields': fields})}",
        headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
        method="GET",
    )
    try:
        with urlopen(request, timeout=10) as response:
            body = response.read(_MAX_RESPONSE_BYTES + 1)
        if len(body) > _MAX_RESPONSE_BYTES:
            raise _AnalyticsUnavailable
        value = json.loads(body.decode("utf-8"))
    except (HTTPError, URLError, HTTPException, TimeoutError, OSError, ValueError, RecursionError):
        raise _AnalyticsUnavailable from None
    if not isinstance(value, dict) or "error" in value:
        raise _AnalyticsUnavailable
    return value


def _empty(status, now):
    return {
        "status": status,
        "message": _UNCONFIGURED if status == "unconfigured" else _UNAVAILABLE,
        "source": "Meta",
        "timezone": str(_ZONE),
        "updated_at": now.isoformat(),
        "data_through": None,
        "periods": [],
        "days": [],
    }


def _cache_get(key):
    try:
        value = cache.get(key)
        return copy.deepcopy(value) if isinstance(value, dict) else None
    except Exception:
        # A cache outage must not break the CRM page or any outbound send path.
        return None


def _cache_set(key, value, timeout):
    try:
        cache.set(key, copy.deepcopy(value), timeout)
    except Exception:
        pass


def _checked_points(response, number, waba_id, start, end):
    if "id" in response and response["id"] != waba_id:
        raise _AnalyticsUnavailable
    analytics = response.get("analytics")
    if not isinstance(analytics, dict) or analytics.get("granularity") != "HALF_HOUR":
        raise _AnalyticsUnavailable
    numbers = analytics.get("phone_numbers")
    if not isinstance(numbers, list) or len(numbers) != 1 or _number(numbers[0]) != number:
        raise _AnalyticsUnavailable
    points = analytics.get("data_points")
    maximum_points = (end - start + _BUCKET_SECONDS - 1) // _BUCKET_SECONDS
    latest_bucket_end = (end + _BUCKET_SECONDS - 1) // _BUCKET_SECONDS * _BUCKET_SECONDS
    if not isinstance(points, list) or len(points) > maximum_points:
        raise _AnalyticsUnavailable
    checked = []
    for point in points:
        if not isinstance(point, dict):
            raise _AnalyticsUnavailable
        values = [point.get(field) for field in ("start", "end", "sent", "delivered")]
        if any(type(value) is not int or value < 0 for value in values):
            raise _AnalyticsUnavailable
        first, last, sent, delivered = values
        if (
            first < start or first >= end or last > latest_bucket_end
            or first % _BUCKET_SECONDS or last - first != _BUCKET_SECONDS
            or sent > _MAX_COUNT or delivered > _MAX_COUNT
        ):
            raise _AnalyticsUnavailable
        checked.append((first, last, sent, delivered))
    checked.sort()
    if any(current[0] < previous[1] for previous, current in zip(checked, checked[1:])):
        raise _AnalyticsUnavailable
    return checked


def obtener_resumen_whatsapp(config, ahora=None):
    """Return safe sent/delivered totals for today, this week, and this month.

    Include the current half-hour as reported by Meta, even while it is partial.
    Empty verified Meta data is zero; unavailable, malformed, or mismatched data
    has no numeric counters. The data-through time never extends into the future.
    No database writes, outbound messages, contacts, or raw Meta errors are used.
    """
    now = ahora if ahora is not None else timezone.now()
    if timezone.is_naive(now):
        now = timezone.make_aware(now, _ZONE)
    now = now.astimezone(_ZONE)
    company_id = getattr(config, "empresa_id", None)
    version = str(getattr(config, "whatsapp_api_version", "") or "v25.0").strip()
    waba_id = str(getattr(config, "whatsapp_business_account_id", "") or "").strip()
    phone_id = str(getattr(config, "whatsapp_phone_number_id", "") or "").strip()
    token = str(getattr(config, "whatsapp_token", "") or "").strip()
    if (
        not getattr(config, "whatsapp_activo", False) or not token or not waba_id or not phone_id
        or type(company_id) is not int or company_id <= 0
    ):
        return _empty("unconfigured", now)
    if (
        not re.fullmatch(r"v[0-9]+\.[0-9]+", version) or len(version) > 20
        or not re.fullmatch(r"[0-9]{1,100}", waba_id)
        or not re.fullmatch(r"[0-9]{1,100}", phone_id)
        or any(ord(char) < 33 or ord(char) > 126 for char in token)
    ):
        return _empty("unavailable", now)

    today = now.date()
    week = today - timedelta(days=today.weekday())
    month = today.replace(day=1)
    start = int(datetime.combine(min(week, month), time.min, _ZONE).timestamp())
    end = int(now.timestamp())
    cache_end = end // _BUCKET_SECONDS * _BUCKET_SECONDS
    identity = [company_id, version, waba_id, phone_id, hashlib.sha256(token.encode()).hexdigest(),
                today.isoformat(), start, cache_end]
    key = "crm:whatsapp-analytics:v1:" + hashlib.sha256(json.dumps(identity).encode()).hexdigest()
    cached = _cache_get(key)
    if cached is not None:
        return cached

    try:
        if end > start:
            phone = _get_json(version, phone_id, "display_phone_number", token)
            if "id" in phone and phone["id"] != phone_id:
                raise _AnalyticsUnavailable
            number = _number(phone.get("display_phone_number"), display=True)
            fields = (
                f"analytics.start({start}).end({end}).granularity(HALF_HOUR)"
                f".phone_numbers({json.dumps([number], separators=(',', ':'))}).product_types([0,2])"
            )
            response = _get_json(version, waba_id, fields, token)
            points = _checked_points(response, number, waba_id, start, end)
        else:
            # At the exact start of a new month/week no local interval exists yet.
            points = []
    except _AnalyticsUnavailable:
        result = _empty("unavailable", now)
        _cache_set(key, result, _FAILURE_TTL)
        return result

    periods = [
        {"key": key, "label": label, "start": date.isoformat(), "sent": 0, "delivered": 0}
        for key, label, date in (("today", "Hoy", today), ("week", "Esta semana", week),
                                 ("month", "Este mes", month))
    ]
    days = { (month + timedelta(days=offset)).isoformat(): {"sent": 0, "delivered": 0}
             for offset in range((today - month).days + 1) }
    for first, last, sent, delivered in points:
        day = datetime.fromtimestamp(first, _ZONE).date().isoformat()
        for period in periods:
            if day >= period["start"]:
                period["sent"] += sent
                period["delivered"] += delivered
        if day in days:
            days[day]["sent"] += sent
            days[day]["delivered"] += delivered
    result = {
        "status": "ok",
        "message": "Mensajes enviados y entregados según Meta. Sus estadísticas pueden actualizarse con demora.",
        "source": "Meta",
        "timezone": str(_ZONE),
        "updated_at": now.isoformat(),
        "data_through": datetime.fromtimestamp(min(points[-1][1], end), _ZONE).isoformat() if points else None,
        "periods": periods,
        "days": [{"date": day, **counts} for day, counts in days.items()],
    }
    _cache_set(key, result, _SUCCESS_TTL)
    return result
