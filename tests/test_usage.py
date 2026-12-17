import copy
import json
import os
import sys
import tempfile
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import quotabar as app

# Never let tests write to the real settings file of the person running them.
core_mod = app
core_mod.SETTINGS = os.path.join(tempfile.mkdtemp(), "settings.json")


class UsageLogicTests(unittest.TestCase):
    def test_five_hour_pace(self):
        pace = app.compute_pace(50, 150 * 60, 300)
        self.assertEqual(pace["expected"], 50)
        self.assertEqual(pace["stage"], "onTrack")

    def test_used_limit_projects_immediate_exhaustion(self):
        pace = app.compute_pace(100, 60, 300)
        self.assertEqual(pace["eta"], 0)

    def test_window_labels_follow_duration_and_language(self):
        with patch.dict(app.state, {"lang": "en"}):
            self.assertEqual(app.row_label({"label": app.window_label(18000, "primary_window")}), "Session")
            self.assertEqual(app.row_label({"label": app.window_label(604800, "secondary_window")}), "Week")
            self.assertEqual(app.row_label({"label": app.window_label(2592000, "primary_window")}), "30 days")
        with patch.dict(app.state, {"lang": "ro"}):
            self.assertEqual(app.row_label({"label": app.window_label(18000, "primary_window")}), "Sesiune")
            self.assertEqual(app.row_label({"label": app.window_label(604800, "secondary_window")}), "Săptămână")
            self.assertEqual(app.row_label({"label": app.window_label(2592000, "primary_window")}), "30 zile")

    def test_claude_plan_fallback_reads_subscription_and_tier(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "credentials.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"claudeAiOauth": {"subscriptionType": "max",
                                              "rateLimitTier": "default_claude_max_5x"}}, f)
            self.assertEqual(app.claude_plan(path), "Max 5x")

    def test_profile_plan_prefers_anthropic_profile(self):
        profile = {"account": {"has_claude_max": True},
                   "organization": {"organization_type": "claude_max",
                                    "rate_limit_tier": "default_claude_max_20x"}}
        self.assertEqual(app.plan_from_profile(profile), "Max 20x")

    def test_provider_account_paths_use_isolated_cli_home_files(self):
        home = os.path.join("profile", "provider-account")
        self.assertEqual(app.account_path_for_home("claude", home),
                         os.path.join(home, ".credentials.json"))
        self.assertEqual(app.account_path_for_home("codex", home),
                         os.path.join(home, "auth.json"))

    def test_provider_catalog_has_16_branded_entries_and_twelve_live_adapters(self):
        self.assertEqual(len(app.PROVIDER_CATALOG), 16)
        self.assertEqual(sum(1 for item in app.PROVIDER_CATALOG if item[4]), 12)
        self.assertEqual(len({item[0] for item in app.PROVIDER_CATALOG}), 16)
        logo_dir = os.path.join(os.path.dirname(app.__file__), "assets", "providers")
        for _key, _name, logo, _color, _supported in app.PROVIDER_CATALOG:
            with self.subTest(logo=logo):
                self.assertTrue(os.path.isfile(os.path.join(logo_dir, logo + ".png")))

    def test_new_unknown_plan_name_is_kept(self):
        plan = "future-plan"
        self.assertEqual(app.PLAN_NAMES.get(plan, plan.capitalize()), "Future-plan")


class ApiProviderTests(unittest.TestCase):
    def test_openrouter_key_limit_percent(self):
        key = {"data": {"usage": 2.5, "limit": 10, "usage_daily": 0.5, "usage_weekly": 1.0, "usage_monthly": 2.5}}
        rows, plan = app.parse_openrouter(key, None)
        self.assertAlmostEqual(rows[0]["used"], 25.0)
        self.assertEqual(plan, "$7.50 left")
        self.assertEqual([r["value"] for r in rows[1:]], ["$0.50", "$1.00", "$2.50"])

    def test_openrouter_unlimited_key_uses_credits(self):
        key = {"data": {"usage": 3, "limit": None}}
        credits = {"data": {"total_credits": 20, "total_usage": 5}}
        rows, plan = app.parse_openrouter(key, credits)
        self.assertAlmostEqual(rows[0]["used"], 25.0)
        self.assertEqual(plan, "$15.00 left")

    def test_openrouter_free_tier_has_no_percent(self):
        rows, plan = app.parse_openrouter({"data": {"usage": 0, "limit": None, "is_free_tier": True}}, None)
        self.assertIsNone(rows[0]["used"])

    def test_openrouter_all_time_limit_has_no_pace(self):
        key = {"data": {"usage": 5.0, "limit": 10, "limit_reset": None, "limit_remaining": 5.0}}
        rows, _plan = app.parse_openrouter(key, None)
        self.assertIsNone(rows[0]["pace"])
        self.assertIsNone(rows[0]["resets_at"])
        self.assertIsNone(rows[0]["left"])

    def test_openrouter_reset_windows_are_utc(self):
        now = datetime(2026, 12, 17, 9, 0, tzinfo=timezone.utc)  # a Thursday
        self.assertEqual(app.openrouter_reset({"limit_reset": "daily"}, now),
                         (datetime(2026, 12, 18, 0, 0, tzinfo=timezone.utc), 1440.0))
        self.assertEqual(app.openrouter_reset({"limit_reset": "weekly"}, now),
                         (datetime(2026, 12, 21, 0, 0, tzinfo=timezone.utc), 10080.0))
        self.assertEqual(app.openrouter_reset({"limit_reset": "monthly"}, now),
                         (datetime(2027, 1, 1, 0, 0, tzinfo=timezone.utc), 31 * 1440.0))

    def test_openrouter_windowed_limit_uses_window_spend_for_pace(self):
        now = datetime.now(timezone.utc)
        reset = now + timedelta(days=15)
        key = {"data": {"usage": 80.0, "limit": 100.0, "limit_reset": "monthly", "limit_remaining": 74.5,
                        "budgets": [{"scope": "key_limit", "limit_usd": 100.0, "spend_usd": 25.5,
                                     "remaining_usd": 74.5, "reset_interval": "monthly",
                                     "resets_at": reset.isoformat()}]}}
        rows, plan = app.parse_openrouter(key, None)
        self.assertAlmostEqual(rows[0]["used"], 25.5)
        self.assertEqual(rows[0]["value"], "$25.50 / $100.00")
        self.assertEqual(plan, "$74.50 left")
        self.assertIsNotNone(rows[0]["pace"])
        self.assertEqual(rows[0]["resets_at"], reset)

    def test_deepseek_balance(self):
        data = {"is_available": True, "balance_infos": [
            {"currency": "USD", "total_balance": "12.50", "granted_balance": "2.50", "topped_up_balance": "10.00"}]}
        rows = app.parse_deepseek(data)
        self.assertIsNone(rows[0]["used"])
        self.assertEqual(rows[0]["value"], "$12.50")
        rows = app.parse_deepseek({"is_available": False, "balance_infos": []})
        self.assertEqual(rows[-1]["label"], ("key", "row.insufficient"))

    def test_nvidia_models(self):
        rows = app.parse_nvidia({"data": [{"id": "a"}, {"id": "b"}]})
        self.assertEqual([r["value"] for r in rows][:2], ["Valid", "2"])

    @unittest.skipUnless(sys.platform == "win32", "DPAPI is Windows-only")
    def test_key_roundtrip_dpapi(self):
        self.assertEqual(app.unprotect(app.protect("sk-test-123")), "sk-test-123")

    def test_missing_and_rejected_key_errors(self):
        self.assertEqual(app.provider_error("deepseek", KeyError("deepseek"))[0], "err_key_missing")
        err = urllib_error(401)
        self.assertEqual(app.provider_error("openrouter", err), ("err_key_invalid", 401))

    def test_api_providers_start_disabled(self):
        for key in app.API_PROVIDERS:
            self.assertIn(key, app.state["providers"])


def urllib_error(code, headers=None):
    return urllib.error.HTTPError("http://x", code, "x", headers or {}, None)


class RateLimitTests(unittest.TestCase):
    def setUp(self):
        app._cooldown.clear()
        app._PROFILE_CACHE.clear()

    def tearDown(self):
        app._cooldown.clear()
        app._PROFILE_CACHE.clear()

    def test_retry_after_parses_seconds_and_http_date(self):
        self.assertEqual(app.retry_after_seconds("108"), 108.0)
        self.assertEqual(app.retry_after_seconds(None, 60), 60.0)
        self.assertEqual(app.retry_after_seconds("garbage", 60), 60.0)
        future = datetime.now(timezone.utc) + timedelta(seconds=90)
        date = future.strftime("%a, %d %b %Y %H:%M:%S GMT")
        self.assertGreater(app.retry_after_seconds(date), 60.0)

    def test_fetch_usage_429_becomes_rate_limited_with_retry_after(self):
        err = urllib_error(429, {"Retry-After": "108"})
        with patch.object(app, "get_token", return_value="t"), \
             patch.object(app, "http_json", side_effect=err):
            with self.assertRaises(app.RateLimited) as ctx:
                app.fetch_usage("p")
        self.assertEqual(ctx.exception.retry_after, 108.0)
        self.assertEqual(app.provider_error("claude", ctx.exception), ("err_rate_limit",))

    def test_other_http_errors_still_surface(self):
        err = urllib_error(500, {})
        with patch.object(app, "get_token", return_value="t"), \
             patch.object(app, "http_json", side_effect=err):
            with self.assertRaises(urllib.error.HTTPError):
                app.fetch_usage("p")

    def _only_claude(self, rows):
        for k in app.state["enabled"]:
            app.state["enabled"][k] = False
        app.state["enabled"]["claude"] = True
        app.state["selected"]["claude"] = "p"
        app.state["providers"]["claude"].update(
            {"rows": rows, "plan": "", "account": "", "path": "p", "error": None})

    def test_refresh_honours_cooldown_and_keeps_cached_rows(self):
        rows = [{"label": ("key", "session"), "used": 14.0, "left": 3000, "pace": None, "resets_at": None}]
        saved = copy.deepcopy(app.state)
        try:
            self._only_claude(rows)
            calls = []

            def limited(path):
                calls.append(path)
                raise app.RateLimited(30)

            with patch.object(app, "poll_claude", side_effect=limited):
                app.refresh()
                p = app.state["providers"]["claude"]
                self.assertEqual(p["rows"], rows)  # stale numbers kept, no scary error
                self.assertIsNone(p["error"])
                self.assertEqual(len(calls), 1)
                app.refresh()  # within Retry-After: no request at all
                self.assertEqual(len(calls), 1)

            app._cooldown.clear()
            new_rows = [dict(rows[0], used=20.0)]
            with patch.object(app, "poll_claude", return_value=(new_rows, "Max 5x", "a@b")):
                app.refresh()
                p = app.state["providers"]["claude"]
                self.assertEqual(p["rows"][0]["used"], 20.0)
                self.assertEqual(p["plan"], "Max 5x")
        finally:
            app.state.clear()
            app.state.update(saved)
            app._cooldown.clear()

    def test_rate_limit_without_any_rows_says_so(self):
        saved = copy.deepcopy(app.state)
        try:
            self._only_claude([])
            with patch.object(app, "poll_claude", side_effect=app.RateLimited(30)):
                app.refresh()
            self.assertEqual(app.state["providers"]["claude"]["error"], ("err_rate_limit",))
        finally:
            app.state.clear()
            app.state.update(saved)
            app._cooldown.clear()

    def test_claude_profile_is_cached_between_polls(self):
        profile = {"account": {"email": "a@b", "has_claude_max": True},
                   "organization": {"rate_limit_tier": "default_claude_max_5x"}}
        usage = {"five_hour": {"utilization": 10, "resets_at": None}}
        with patch.object(app, "fetch_usage", return_value=usage), \
             patch.object(app, "fetch_claude_profile", return_value=profile) as fp, \
             patch.object(app, "claude_plan", return_value=""):
            app.poll_claude("p")
            rows, plan, email = app.poll_claude("p")
        self.assertEqual(fp.call_count, 1)
        self.assertAlmostEqual(rows[0]["used"], 10.0)
        self.assertEqual(plan, "Max 5x")
        self.assertEqual(email, "a@b")


class MoreProviderTests(unittest.TestCase):
    def test_copilot_premium_percent_and_unlimited_rows(self):
        data = {"copilot_plan": "individual_pro", "login": "octo", "quota_reset_date": "2099-01-01",
                "quota_snapshots": {
                    "premium_interactions": {"entitlement": 300, "remaining": 93, "percent_remaining": 31.0, "unlimited": False},
                    "chat": {"unlimited": True}, "completions": {"unlimited": True}}}
        rows, plan, login = app.parse_copilot(data)
        self.assertAlmostEqual(rows[0]["used"], 69.0)
        self.assertEqual(rows[0]["value"], "207 / 300")
        self.assertEqual(plan, "Individual Pro")
        self.assertEqual(login, "octo")
        self.assertEqual([r["value"] for r in rows[1:]], ["Unlimited", "Unlimited"])

    def test_copilot_skips_quota_the_account_does_not_have(self):
        data = {"quota_snapshots": {"premium_interactions": {"has_quota": False, "entitlement": 0, "percent_remaining": 0}}}
        rows, _plan, _login = app.parse_copilot(data)
        self.assertIsNone(rows[0]["used"])  # connection row, not a fake 100% bar

    def test_cursor_request_based_plan(self):
        usage = {"gpt-4": {"numRequests": 150, "maxRequestUsage": 500}, "startOfMonth": "2026-12-01T00:00:00.000Z"}
        rows, plan, _ = app.parse_cursor(usage, {"membershipType": "pro"})
        self.assertAlmostEqual(rows[0]["used"], 30.0)
        self.assertEqual(plan, "Pro")

    def test_cursor_usage_based_plan_has_no_percentage(self):
        rows, plan, _ = app.parse_cursor({"gpt-4": {"numRequests": 0, "maxRequestUsage": None}}, None)
        self.assertIsNone(rows[0]["used"])

    def test_ollama_counts(self):
        rows = app.parse_ollama({"models": [{}, {}, {}]}, {"models": [{}]})
        self.assertEqual([r["value"] for r in rows], ["3", "1"])

    def test_key_check_parses_both_list_shapes(self):
        self.assertEqual(app.parse_models({"data": [{}, {}]})[1]["value"], "2")
        self.assertEqual(app.parse_models({"models": [{}]})[1]["value"], "1")

    def test_every_live_provider_has_a_poller_and_a_logo(self):
        live = {item[0] for item in app.PROVIDER_CATALOG if item[4]}
        self.assertEqual(live, {k for k, _n, _c in app.PROVIDERS})
        self.assertTrue(set(app.API_PROVIDERS) | set(app.LOCAL_PROVIDERS) <= live)

    def test_local_providers_are_off_by_default(self):
        for key in app.LOCAL_PROVIDERS:
            self.assertIn(key, app.OPT_IN)


if __name__ == "__main__":
    unittest.main()
