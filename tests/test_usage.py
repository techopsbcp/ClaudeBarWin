import json
import os
import tempfile
import unittest
from unittest.mock import patch

import claudebar as app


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

    def test_provider_catalog_has_16_branded_entries_and_five_live_adapters(self):
        self.assertEqual(len(app.PROVIDER_CATALOG), 16)
        self.assertEqual(sum(1 for item in app.PROVIDER_CATALOG if item[4]), 5)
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

    def test_key_roundtrip_dpapi(self):
        self.assertEqual(app.unprotect(app.protect("sk-test-123")), "sk-test-123")

    def test_missing_and_rejected_key_errors(self):
        self.assertEqual(app.provider_error("deepseek", KeyError("deepseek"))[0], "err_key_missing")
        err = urllib_error(401)
        self.assertEqual(app.provider_error("openrouter", err), ("err_key_invalid", 401))

    def test_api_providers_start_disabled(self):
        for key in app.API_PROVIDERS:
            self.assertIn(key, app.state["providers"])


def urllib_error(code):
    import urllib.error
    return urllib.error.HTTPError("http://x", code, "x", {}, None)


if __name__ == "__main__":
    unittest.main()
