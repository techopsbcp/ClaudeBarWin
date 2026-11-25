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

    def test_provider_catalog_has_15_branded_entries_but_only_two_live_adapters(self):
        self.assertEqual(len(app.PROVIDER_CATALOG), 15)
        self.assertEqual(sum(1 for item in app.PROVIDER_CATALOG if item[4]), 2)
        self.assertEqual(len({item[0] for item in app.PROVIDER_CATALOG}), 15)
        logo_dir = os.path.join(os.path.dirname(app.__file__), "assets", "providers")
        for _key, _name, logo, _color, _supported in app.PROVIDER_CATALOG:
            with self.subTest(logo=logo):
                self.assertTrue(os.path.isfile(os.path.join(logo_dir, logo + ".png")))

    def test_new_unknown_plan_name_is_kept(self):
        plan = "future-plan"
        self.assertEqual(app.PLAN_NAMES.get(plan, plan.capitalize()), "Future-plan")


if __name__ == "__main__":
    unittest.main()
