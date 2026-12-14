"""Synthetic, database-free checks for the company-scoped Meta analytics reader."""
import copy
from datetime import datetime, timedelta, timezone as datetime_timezone
from http.client import RemoteDisconnected
import io
import json
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

from django.core.cache import cache
from django.test import SimpleTestCase, override_settings

from .whatsapp_analytics import obtener_resumen_whatsapp


HN = ZoneInfo("America/Tegucigalpa")


@override_settings(CACHES={"default": {
    "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
    "LOCATION": "whatsapp-analytics-synthetic-tests",
}})
class WhatsAppAnalyticsTests(SimpleTestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.config = SimpleNamespace(empresa_id=11, whatsapp_activo=True,
            whatsapp_api_version="v25.0", whatsapp_business_account_id="1111111",
            whatsapp_phone_number_id="2222222", whatsapp_token="SYNTHETIC-PRIVATE-TOKEN")
        self.now = datetime(2026, 12, 14, 15, 47, tzinfo=HN)
        self.phone = {"id": "2222222", "display_phone_number": "+504 9999-1111"}

    def point(self, day, hour, minute=0, sent=1, delivered=1):
        moment = datetime(2026, 12, day, hour, minute, tzinfo=HN)
        return {"start": int(moment.timestamp()), "end": int(moment.timestamp()) + 1800,
                "sent": sent, "delivered": delivered}

    def response(self, points, **updates):
        result = {"id": "1111111", "analytics": {"granularity": "HALF_HOUR",
            "phone_numbers": ["50499991111"], "data_points": points}}
        result.update(updates)
        return result

    def transport(self, *bodies):
        responses = [io.BytesIO(body if isinstance(body, bytes) else json.dumps(body).encode())
                     for body in bodies]
        mock = patch("crm.whatsapp_analytics.urlopen", side_effect=responses)
        opened = mock.start()
        self.addCleanup(mock.stop)
        return opened

    def fetch(self, response, *, config=None, now=None, phone=None):
        opened = self.transport(self.phone if phone is None else phone, response)
        result = obtener_resumen_whatsapp(config or self.config, ahora=now or self.now)
        return result, opened

    def unavailable(self, result):
        self.assertEqual(result["status"], "unavailable")
        self.assertEqual(result["periods"], [])
        self.assertEqual(result["days"], [])
        self.assertIsNone(result["data_through"])
        serialized = json.dumps(result)
        for secret in (self.config.whatsapp_token, "1111111", "2222222", "50499991111",
                       "REMOTE-PRIVATE-DETAIL", "password"):
            self.assertNotIn(secret, serialized)

    def test_calendar_totals_include_whole_month_and_current_monday_week(self):
        response = self.response([
            self.point(14, 12, sent=11, delivered=7),
            self.point(1, 8, sent=5, delivered=4),
            self.point(13, 23, 30, sent=3, delivered=2),
        ])
        result, _ = self.fetch(response)
        self.assertEqual(result["status"], "ok")
        totals = {item["key"]: (item["sent"], item["delivered"]) for item in result["periods"]}
        self.assertEqual(totals, {"today": (11, 7), "week": (11, 7), "month": (19, 13)})
        self.assertEqual(result["periods"][1]["start"], "2026-12-14")
        self.assertEqual(result["periods"][2]["start"], "2026-12-01")
        self.assertEqual(len(result["days"]), 14)
        self.assertEqual(result["days"][1], {"date": "2026-12-02", "sent": 0, "delivered": 0})
        self.assertEqual(result["data_through"], "2026-12-14T12:30:00-06:00")
        self.assertEqual(result["updated_at"], self.now.isoformat())

    def test_utc_bucket_is_assigned_to_honduras_day_not_utc_day(self):
        # Local Dec 13 23:30 is Dec 14 05:30 UTC, before the Monday boundary.
        result, _ = self.fetch(self.response([self.point(13, 23, 30, sent=9)]))
        self.assertEqual(result["periods"][0]["sent"], 0)
        self.assertEqual(result["periods"][1]["sent"], 0)
        self.assertEqual(result["days"][12]["sent"], 9)

    def test_week_can_include_previous_month_without_changing_month_totals(self):
        now = datetime(2026, 12, 1, 15, 0, tzinfo=HN)
        old = datetime(2026, 11, 30, 12, tzinfo=HN)
        previous_month = {"start": int(old.timestamp()), "end": int(old.timestamp()) + 1800,
                          "sent": 10, "delivered": 8}
        result, opened = self.fetch(self.response([previous_month, self.point(1, 8, sent=2)]), now=now)
        self.assertEqual([period["sent"] for period in result["periods"]], [2, 12, 2])
        self.assertEqual(len(result["days"]), 1)
        fields = parse_qs(urlsplit(opened.call_args_list[1].args[0].full_url).query)["fields"][0]
        self.assertIn(f".start({int(datetime(2026, 11, 30, tzinfo=HN).timestamp())})", fields)

    def test_requests_are_read_only_scoped_to_resolved_number_and_outbound_types(self):
        result, opened = self.fetch(self.response([]))
        self.assertEqual(result["status"], "ok")
        self.assertEqual(opened.call_count, 2)
        first, second = [call.args[0] for call in opened.call_args_list]
        self.assertEqual(urlsplit(first.full_url).path, "/v25.0/2222222")
        self.assertEqual(parse_qs(urlsplit(first.full_url).query), {"fields": ["display_phone_number"]})
        self.assertEqual(urlsplit(second.full_url).path, "/v25.0/1111111")
        fields = parse_qs(urlsplit(second.full_url).query)["fields"][0]
        self.assertIn('.phone_numbers(["50499991111"]).product_types([0,2])', fields)
        self.assertIn(".granularity(HALF_HOUR)", fields)
        self.assertIn(f".end({int(self.now.timestamp())})", fields)
        for request, call in zip((first, second), opened.call_args_list):
            self.assertEqual(request.get_method(), "GET")
            self.assertIsNone(request.data)
            self.assertEqual(request.get_header("Authorization"), "Bearer SYNTHETIC-PRIVATE-TOKEN")
            self.assertNotIn(self.config.whatsapp_token, request.full_url)
            self.assertEqual(call.kwargs, {"timeout": 10})
        self.assertNotIn(self.config.whatsapp_token, json.dumps(result))

    def test_verified_empty_points_are_true_zero_not_unavailable(self):
        result, _ = self.fetch(self.response([]))
        self.assertEqual(result["status"], "ok")
        self.assertTrue(all(row["sent"] == row["delivered"] == 0 for row in result["periods"]))
        self.assertEqual(len(result["days"]), 14)
        self.assertIsNone(result["data_through"])

    def test_current_partial_bucket_is_included_without_future_data_through(self):
        result, _ = self.fetch(self.response([
            self.point(14, 15, sent=6, delivered=5),
            self.point(14, 15, 30, sent=1, delivered=0),
        ]))
        self.assertEqual(result["status"], "ok")
        self.assertEqual([period["sent"] for period in result["periods"]], [7, 7, 7])
        self.assertEqual(result["periods"][0]["delivered"], 5)
        self.assertEqual(result["data_through"], self.now.isoformat())
        self.assertEqual(result["days"][-1]["sent"], 7)

    def test_exact_boundary_excludes_bucket_starting_at_or_after_query_end(self):
        now = self.now.replace(minute=30)
        result, _ = self.fetch(self.response([self.point(14, 15, 30)]), now=now)
        self.unavailable(result)

    def test_partial_bucket_cache_is_reused_within_five_minutes(self):
        opened = self.transport(self.phone, self.response([self.point(14, 15, 30, sent=3)]))
        original = obtener_resumen_whatsapp(self.config, ahora=self.now)
        cached = obtener_resumen_whatsapp(self.config, ahora=self.now + timedelta(minutes=1))
        self.assertEqual(cached, original)
        self.assertEqual(cached["data_through"], self.now.isoformat())
        self.assertEqual(opened.call_count, 2)

    def test_delivered_may_exceed_sent_in_a_bucket_for_earlier_messages(self):
        result, _ = self.fetch(self.response([self.point(14, 12, sent=1, delivered=4)]))
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["periods"][0]["delivered"], 4)

    def test_company_number_and_token_each_isolate_success_cache(self):
        bodies = []
        for _ in range(4):
            bodies.extend([self.phone, self.response([self.point(14, 12)])])
        opened = self.transport(*bodies)
        original = obtener_resumen_whatsapp(self.config, ahora=self.now)
        # Caller mutations must not poison a subsequent dashboard request.
        original["periods"][0]["sent"] = 999
        cached = obtener_resumen_whatsapp(self.config, ahora=self.now)
        self.assertEqual(cached["periods"][0]["sent"], 1)
        self.assertEqual(opened.call_count, 2)
        for field, value in (("empresa_id", 12), ("whatsapp_token", "SYNTHETIC-ROTATED-TOKEN"),
                             ("whatsapp_api_version", "v26.0")):
            config = copy.copy(self.config)
            setattr(config, field, value)
            obtener_resumen_whatsapp(config, ahora=self.now)
        self.assertEqual(opened.call_count, 8)

    def test_success_cache_uses_five_minutes_and_contains_no_credentials(self):
        self.transport(self.phone, self.response([]))
        with patch("crm.whatsapp_analytics.cache.set") as save:
            obtener_resumen_whatsapp(self.config, ahora=self.now)
        args = save.call_args.args
        self.assertEqual(args[2], 300)
        self.assertNotIn(self.config.whatsapp_token, json.dumps(args))
        self.assertNotIn("1111111", args[0])

    def test_failed_calls_are_cached_for_one_minute_without_zero_counters(self):
        with patch("crm.whatsapp_analytics.urlopen", side_effect=URLError("REMOTE-PRIVATE-DETAIL")) as opened:
            with patch("crm.whatsapp_analytics.cache.set", wraps=cache.set) as save:
                result = obtener_resumen_whatsapp(self.config, ahora=self.now)
                repeated = obtener_resumen_whatsapp(self.config, ahora=self.now)
        self.unavailable(result)
        self.assertEqual(repeated, result)
        self.assertEqual(opened.call_count, 1)
        self.assertEqual(save.call_args.args[2], 60)

    def test_changed_phone_and_waba_do_not_reuse_old_tenant_cache(self):
        self.transport(self.phone, self.response([]),
            {"id": "3333333", "display_phone_number": "+50488882222"},
            {"id": "4444444", "analytics": {"granularity": "HALF_HOUR",
                "phone_numbers": ["50488882222"], "data_points": [self.point(14, 12, sent=8)]}})
        obtener_resumen_whatsapp(self.config, ahora=self.now)
        other = copy.copy(self.config)
        other.whatsapp_phone_number_id, other.whatsapp_business_account_id = "3333333", "4444444"
        result = obtener_resumen_whatsapp(other, ahora=self.now)
        self.assertEqual(result["periods"][0]["sent"], 8)

    def test_date_and_completed_bucket_changes_do_not_reuse_wrong_range_cache(self):
        opened = self.transport(self.phone, self.response([]), self.phone, self.response([]),
                                self.phone, self.response([]))
        obtener_resumen_whatsapp(self.config, ahora=self.now)
        obtener_resumen_whatsapp(self.config, ahora=self.now + timedelta(minutes=30))
        obtener_resumen_whatsapp(self.config, ahora=self.now + timedelta(days=1))
        self.assertEqual(opened.call_count, 6)

    def test_missing_or_disabled_configuration_does_not_contact_meta(self):
        with patch("crm.whatsapp_analytics.urlopen") as opened:
            for config in (None, SimpleNamespace(),
                           SimpleNamespace(**{**vars(self.config), "whatsapp_activo": False}),
                           SimpleNamespace(**{**vars(self.config), "empresa_id": None}),
                           SimpleNamespace(**{**vars(self.config), "whatsapp_token": ""})):
                with self.subTest(configured=bool(config)):
                    result = obtener_resumen_whatsapp(config, ahora=self.now)
                    self.assertEqual(result["status"], "unconfigured")
                    self.assertEqual(result["periods"], [])
        opened.assert_not_called()

    def test_invalid_asset_version_or_header_is_rejected_before_network(self):
        with patch("crm.whatsapp_analytics.urlopen") as opened:
            for field, value in (("whatsapp_api_version", "v25.0/../../evil"),
                                 ("whatsapp_phone_number_id", "phone?token=password"),
                                 ("whatsapp_business_account_id", "../REMOTE-PRIVATE-DETAIL"),
                                 ("whatsapp_token", "secret\r\nInjected: password")):
                config = copy.copy(self.config)
                setattr(config, field, value)
                with self.subTest(field=field):
                    self.unavailable(obtener_resumen_whatsapp(config, ahora=self.now))
        opened.assert_not_called()

    def test_meta_errors_and_network_errors_never_expose_raw_bodies(self):
        for error in (URLError("password REMOTE-PRIVATE-DETAIL"), TimeoutError("password"),
                      RemoteDisconnected("password"),
                      HTTPError("https://graph.facebook.com/?token=password", 403, "password", {},
                                io.BytesIO(b'{"error":"REMOTE-PRIVATE-DETAIL"}'))):
            cache.clear()
            with self.subTest(error=type(error).__name__):
                with patch("crm.whatsapp_analytics.urlopen", side_effect=error):
                    self.unavailable(obtener_resumen_whatsapp(self.config, ahora=self.now))
        cache.clear()
        result, _ = self.fetch({"error": {"message": "REMOTE-PRIVATE-DETAIL password"}})
        self.unavailable(result)

    def test_oversized_invalid_json_and_missing_analytics_are_unavailable(self):
        for body in (b"x" * (2 * 1024 * 1024 + 1), b"not json password", b"\xff", [], {},
                     {"analytics": None}, self.response(None)):
            cache.clear()
            with self.subTest(body_type=type(body).__name__):
                result, _ = self.fetch(body)
                self.unavailable(result)

    def test_foreign_or_mixed_analytics_numbers_are_not_displayed(self):
        for numbers in (["50488882222"], ["50499991111", "50488882222"], [], "50499991111"):
            cache.clear()
            response = self.response([])
            response["analytics"]["phone_numbers"] = numbers
            with self.subTest(numbers=numbers):
                result, _ = self.fetch(response)
                self.unavailable(result)

    def test_optional_plus_in_analytics_number_is_normalized(self):
        response = self.response([])
        response["analytics"]["phone_numbers"] = ["+50499991111"]
        result, _ = self.fetch(response)
        self.assertEqual(result["status"], "ok")

    def test_foreign_asset_ids_and_invalid_resolved_number_are_rejected(self):
        for phone, response in (({"id": "3333333", "display_phone_number": "+50499991111"}, self.response([])),
                                ({"id": "2222222", "display_phone_number": "password"}, self.response([])),
                                (self.phone, self.response([], id="4444444"))):
            cache.clear()
            with self.subTest(phone_id=phone.get("id"), waba_id=response.get("id")):
                result, _ = self.fetch(response, phone=phone)
                self.unavailable(result)

    def test_malformed_negative_boolean_or_huge_counters_are_not_zeroed(self):
        for field, value in (("sent", -1), ("sent", True), ("delivered", "1"),
                             ("delivered", None), ("sent", 2**63), ("start", True)):
            cache.clear()
            point = self.point(14, 12)
            point[field] = value
            with self.subTest(field=field, value=value):
                result, _ = self.fetch(self.response([point]))
                self.unavailable(result)

    def test_duplicate_overlap_short_long_and_out_of_range_buckets_are_rejected(self):
        valid = self.point(14, 12)
        for points in ([valid, valid], [valid, {**valid, "start": valid["start"] + 600,
                                                "end": valid["end"] + 600}],
                       [{**valid, "end": valid["end"] + 1800}],
                       [{**valid, "end": valid["end"] - 1}],
                       [self.point(14, 16)], [self.point(1, 0),
                           {**valid, "start": int(datetime(2026, 11, 30, tzinfo=HN).timestamp()),
                            "end": int(datetime(2026, 11, 30, 0, 30, tzinfo=HN).timestamp())}]):
            cache.clear()
            with self.subTest(points=len(points)):
                result, _ = self.fetch(self.response(points))
                self.unavailable(result)

    def test_wrong_granularity_or_excessive_bucket_list_is_unavailable(self):
        for granularity, points in (("DAY", []), (None, []), ("HALF_HOUR", [self.point(14, 12)] * 2000)):
            cache.clear()
            response = self.response(points)
            response["analytics"]["granularity"] = granularity
            result, _ = self.fetch(response)
            self.unavailable(result)

    def test_cache_backend_outage_does_not_break_read_only_stats(self):
        self.transport(self.phone, self.response([self.point(14, 12, sent=7)]))
        with patch("crm.whatsapp_analytics.cache.get", side_effect=OSError("cache offline")), \
             patch("crm.whatsapp_analytics.cache.set", side_effect=OSError("cache offline")):
            result = obtener_resumen_whatsapp(self.config, ahora=self.now)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["periods"][0]["sent"], 7)

    def test_injected_utc_and_naive_local_clocks_have_same_local_periods(self):
        opened = self.transport(self.phone, self.response([]))
        utc = obtener_resumen_whatsapp(self.config, ahora=self.now.astimezone(datetime_timezone.utc))
        naive = obtener_resumen_whatsapp(self.config, ahora=self.now.replace(tzinfo=None))
        self.assertEqual(utc, naive)
        self.assertEqual(utc["updated_at"], self.now.isoformat())
        self.assertEqual(opened.call_count, 2)
