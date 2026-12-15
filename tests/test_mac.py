import os
import sys
import tempfile
import unittest
from datetime import datetime
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import quotabar as core
import quotabar_mac as mac

# Never let tests write to the real settings file of the person running them.
core_mod = core
core_mod.SETTINGS = os.path.join(tempfile.mkdtemp(), "settings.json")


def fake_row(used, label="Session", left=3600, pace=None):
    return {"label": label, "used": used, "left": left, "pace": pace, "resets_at": None}


class MacMenuTests(unittest.TestCase):
    def setUp(self):
        self.saved = {k: (dict(v) if isinstance(v, dict) else v) for k, v in core.state.items()}
        for k in core.state["providers"]:
            core.state["enabled"][k] = False
            core.reset_provider(k, core.state["selected"][k])
        core.state["enabled"]["claude"] = True
        core.state["enabled"]["openrouter"] = True
        core.state["tray"] = "claude"
        core.state["lang"] = "en"

    def test_row_with_percentage_and_reset(self):
        txt = mac.row_text(fake_row(22.0, left=3 * 3600 + 120))
        self.assertIn("Session  22%", txt)
        self.assertIn("resets in 3h 2m", txt)

    def test_value_row_has_no_percentage(self):
        r = {"label": ("key", "row.key"), "used": None, "value": "Valid", "left": None, "pace": None}
        self.assertEqual(mac.row_text(r), "API key  Valid")

    def test_title_shows_tray_provider_percentage(self):
        core.state["providers"]["claude"]["rows"] = [fake_row(37.4)]
        self.assertEqual(mac.title_text(), "Claude 37%")

    def test_title_marks_error_and_default(self):
        self.assertEqual(mac.title_text(), "QuotaBar")
        core.state["providers"]["claude"]["error"] = ("err_no_response",)
        self.assertEqual(mac.title_text(), "Claude !")

    def test_menu_lists_only_enabled_providers_alphabetically(self):
        core.state["providers"]["claude"]["rows"] = [fake_row(10)]
        core.state["providers"]["openrouter"]["rows"] = [fake_row(2, "Key limit")]
        core.state["updated"] = datetime(2026, 1, 1, 12, 9)
        headers = [t for k, t in mac.menu_model() if k == "header"]
        self.assertEqual([h.split(" · ")[0] for h in headers], ["Claude", "OpenRouter"])
        self.assertEqual(mac.menu_model()[-1], ("info", "Updated 12:09"))

    def test_error_is_shown_under_its_provider(self):
        core.state["providers"]["claude"]["error"] = ("err_no_response",)
        kinds = [k for k, _t in mac.menu_model()]
        self.assertIn("error", kinds)

    def test_applescript_string_is_escaped(self):
        self.assertEqual(mac._as('a"b\\c'), '"a\\"b\\\\c"')

    def test_keychain_is_used_for_keys_off_windows(self):
        calls = []

        def fake_run(cmd, **kw):
            calls.append(cmd)
            class R:
                returncode = 0
                stdout = "sekret\n"
            return R()
        with patch.object(core, "IS_WIN", False), patch.object(core.subprocess, "run", fake_run):
            core.set_api_key("openrouter", "sekret")
            self.assertEqual(core.state["keys"]["openrouter"], "keychain")
            self.assertEqual(core.get_api_key("openrouter"), "sekret")
        self.assertEqual(calls[0][:2], ["security", "add-generic-password"])
        self.assertEqual(calls[1][:2], ["security", "find-generic-password"])

    def tearDown(self):
        core.state.clear()
        core.state.update(self.saved)


class LegacyMigrationTests(unittest.TestCase):
    def test_settings_and_account_paths_move_to_new_folder(self):
        import json
        import tempfile
        with tempfile.TemporaryDirectory() as root:
            old = os.path.join(root, "ClaudeBarWin")
            os.makedirs(os.path.join(old, "accounts"))
            with open(os.path.join(old, "settings.json"), "w", encoding="utf-8") as f:
                json.dump({"lang": "ro", "accounts": {"claude": [os.path.join(old, "accounts", "x")]}}, f)
            with patch.object(core, "data_dir", lambda: root):
                core.migrate_legacy()
            with open(os.path.join(root, "QuotaBar", "settings.json"), encoding="utf-8") as f:
                data = json.load(f)
            self.assertEqual(data["lang"], "ro")
            self.assertTrue(data["accounts"]["claude"][0].startswith(os.path.join(root, "QuotaBar")))
            self.assertTrue(os.path.isdir(old))  # old folder kept as a backup


class TlsTests(unittest.TestCase):
    def test_ssl_context_verifies_certificates(self):
        import ssl
        ctx = core.ssl_context()
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(ctx.check_hostname)

    def test_urlerror_is_reported_by_its_cause(self):
        import ssl
        import urllib.error
        e = urllib.error.URLError(ssl.SSLCertVerificationError("bad"))
        self.assertEqual(core.provider_error("claude", e), ("err_conn", "SSLCertVerificationError"))


class FlyoutModelTests(unittest.TestCase):
    def setUp(self):
        import quotabar_mac as mac
        self.mac = mac
        mac.load_demo()

    def test_tabs_are_alphabetical_and_one_is_selected(self):
        m = self.mac.flyout_model("claude")
        names = [t["name"] for t in m["tabs"]]
        self.assertEqual(names, sorted(names, key=str.lower))
        self.assertEqual([t["key"] for t in m["tabs"] if t["selected"]], ["claude"])

    def test_primary_row_has_pace_marker_and_text(self):
        r = self.mac.flyout_model("claude")["rows"][0]
        self.assertTrue(r["primary"])
        self.assertEqual(r["kind"], "bar")
        self.assertIsNotNone(r["expected"])
        self.assertTrue(r["left_txt"])

    def test_value_row_for_api_providers(self):
        r = self.mac.flyout_model("openrouter")["rows"][0]
        self.assertEqual(r["kind"], "bar")
        self.assertEqual(r["value"], "$0.71 of $10.00")

    def test_high_usage_is_flagged(self):
        self.assertTrue(self.mac.flyout_model("codex")["rows"][0]["bad"])


if __name__ == "__main__":
    unittest.main()
