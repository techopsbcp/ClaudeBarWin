"""QuotaBar for macOS (Apple silicon and Intel): a menu-bar front end over the shared quotabar core.

The core (quotabar.py) does all polling, parsing and credential handling. This file only draws the
menu-bar item and its menu. It needs `rumps` (pip install rumps) and runs on macOS 12 or newer.
EXPERIMENTAL: written and CI-built without access to a Mac; see README for status.
"""
import os
import plistlib
import re
import subprocess
import sys
import threading
import time

import quotabar as core
from quotabar import PROVIDERS, PROVIDER_CATALOG, API_PROVIDERS, LOCAL_PROVIDERS, state, t

POLL_SECONDS = 60
LABEL = "com.blucp.quotabar"
AGENT = os.path.join(os.path.expanduser("~"), "Library", "LaunchAgents", LABEL + ".plist")

MAC_TEXT = {
    "en": {"autostart": "Start at login", "signin": "Sign in to %s...", "keys": "API keys",
           "setkey": "Set key for %s...", "rmkey": "Remove key for %s", "providers": "Providers",
           "show": "Show in menu bar", "nodata": "No data yet", "refreshing": "Refreshing...",
           "keytitle": "QuotaBar: %s API key", "keyprompt": "Paste your %s API key. It is stored in the macOS Keychain.",
           "needkey": "Enabled. Add its API key under API keys."},
    "ro": {"autostart": "Pornește la autentificare", "signin": "Autentifică-te la %s...", "keys": "Chei API",
           "setkey": "Setează cheia pentru %s...", "rmkey": "Șterge cheia pentru %s", "providers": "Provideri",
           "show": "Afișează în bara de meniu", "nodata": "Încă fără date", "refreshing": "Se actualizează...",
           "keytitle": "QuotaBar: cheie API %s", "keyprompt": "Lipește cheia API %s. Se păstrează în Keychain-ul macOS.",
           "needkey": "Activat. Adaugă cheia API la Chei API."},
}


def mt(key, *args):
    text = MAC_TEXT.get(state["lang"], MAC_TEXT["en"]).get(key) or MAC_TEXT["en"][key]
    return text % args if args else text


# ---------------- menu model (pure data: unit-testable without a Mac) ----------------
def row_text(r):
    label = core.row_label(r)
    if r.get("used") is None:
        extra = " ".join(x for x in (r.get("value", ""), r.get("detail", "")) if x)
        return ("%s  %s" % (label, extra)).strip()
    parts = ["%s  %.0f%%" % (label, r["used"])]
    left, _right = core.pace_text(r.get("pace"))
    if left:
        parts.append(left)
    if r.get("left") is not None and r["left"] > 0:
        parts.append(t("resets_in", core.fmt_td(r["left"])))
    return " · ".join(parts)


def title_text():
    """Menu-bar text: the chosen provider's first percentage, e.g. 'Claude 22%'."""
    with core.lock:
        key = core.tray_key()
        name = next((n for k, n, _c in PROVIDERS if k == key), "QuotaBar")
        rows = state["providers"][key]["rows"]
        r0 = rows[0] if rows else None
        if r0 and r0.get("used") is not None:
            return "%s %.0f%%" % (name, r0["used"])
        if state["providers"][key]["error"]:
            return "%s !" % name
    return "QuotaBar"


def menu_model():
    """[(kind, text)] with kind in header/row/error/info/sep. Enabled providers, alphabetical."""
    items = []
    with core.lock:
        for key, name, _c in sorted(PROVIDERS, key=lambda it: it[1].lower()):
            if not state["enabled"][key]:
                continue
            p = state["providers"][key]
            head = name + ((" · " + p["plan"]) if p["plan"] else "")
            items.append(("header", head))
            if p["account"]:
                items.append(("info", p["account"]))
            for r in p["rows"]:
                items.append(("row", row_text(r)))
            if p["error"]:
                items.append(("error", core.error_text(p["error"])))
            elif not p["rows"]:
                items.append(("info", mt("nodata")))
            items.append(("sep", ""))
        upd = state.get("updated")
    if upd:
        items.append(("info", t("updated", upd.strftime("%H:%M"))))
    return items


# ---------------- macOS helpers ----------------
def _as(s):
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def ask_secret(title, prompt):
    """Native dialog with a hidden text field; returns the text, or None if cancelled."""
    script = ("display dialog %s with title %s default answer \"\" with hidden answer "
              "buttons {\"Cancel\", \"Save\"} default button \"Save\"") % (_as(prompt), _as(title))
    out = subprocess.run(["osascript", "-e", script], capture_output=True, text=True)
    if out.returncode != 0:
        return None
    m = re.search(r"text returned:(.*)$", out.stdout.strip())
    return m.group(1).strip() if m else None


def terminal_login(key):
    cmd = "claude auth login --claudeai" if key == "claude" else "codex login"
    subprocess.Popen(["osascript", "-e", 'tell application "Terminal" to activate',
                      "-e", 'tell application "Terminal" to do script %s' % _as(cmd)])


def autostart_on():
    return os.path.exists(AGENT)


def toggle_autostart():
    uid = str(os.getuid())
    if autostart_on():
        subprocess.run(["launchctl", "bootout", "gui/" + uid, AGENT], capture_output=True)
        os.remove(AGENT)
        return
    args = [sys.executable] if getattr(sys, "frozen", False) else [sys.executable, os.path.abspath(__file__)]
    os.makedirs(os.path.dirname(AGENT), exist_ok=True)
    with open(AGENT, "wb") as f:
        plistlib.dump({"Label": LABEL, "ProgramArguments": args, "RunAtLoad": True, "KeepAlive": False}, f)


def single_instance():
    import fcntl  # POSIX-only, so imported here (the module also loads on Windows for tests)
    path = os.path.join(core.data_dir(), core.APP_NAME)
    os.makedirs(path, exist_ok=True)
    fh = open(os.path.join(path, "lock"), "w")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return None
    return fh


# ---------------- the app ----------------
def run():
    import rumps  # imported here so the pure functions above work without it

    class QuotaBarApp(rumps.App):
        def __init__(self):
            super().__init__("QuotaBar", title="QuotaBar", quit_button=None)
            self.busy = False
            self.dirty = True
            self.last = 0.0
            self.rebuild()
            rumps.Timer(self.tick, 2).start()

        # ---- refresh loop (network work off the main thread, UI work on it)
        def tick(self, _timer):
            if not self.busy and time.time() - self.last >= POLL_SECONDS:
                self.kick()
            if self.dirty:
                self.dirty = False
                self.rebuild()

        def kick(self):
            if self.busy:
                return
            self.busy = True

            def work():
                try:
                    core.refresh()
                finally:
                    self.busy = False
                    self.last = time.time()
                    self.dirty = True
            threading.Thread(target=work, daemon=True).start()

        # ---- menu
        def rebuild(self):
            self.title = title_text()
            self.menu.clear()
            noop = lambda _s: None
            for kind, text in menu_model():
                if kind == "sep":
                    self.menu.add(None)
                elif kind == "header":
                    self.menu.add(rumps.MenuItem(text, callback=noop))
                else:
                    self.menu.add(rumps.MenuItem(("    " if kind != "error" else "    ⚠ ") + text, callback=noop))
            self.menu.add(rumps.MenuItem(mt("refreshing") if self.busy else t("menu.refresh"),
                                         callback=lambda _s: self.kick()))
            self.menu.add(self.tray_menu())
            self.menu.add(self.providers_menu())
            self.menu.add(self.keys_menu())
            for key, name in (("claude", "Claude"), ("codex", "ChatGPT")):
                if state["enabled"][key]:
                    self.menu.add(rumps.MenuItem(mt("signin", name), callback=lambda _s, k=key: terminal_login(k)))
            self.menu.add(None)
            auto = rumps.MenuItem(mt("autostart"), callback=self.on_autostart)
            auto.state = 1 if autostart_on() else 0
            self.menu.add(auto)
            self.menu.add(self.lang_menu())
            self.menu.add(rumps.MenuItem(t("menu.quit"), callback=lambda _s: rumps.quit_application()))

        def tray_menu(self):
            sub = rumps.MenuItem(mt("show"))
            for key, name, _c in sorted(PROVIDERS, key=lambda it: it[1].lower()):
                if state["enabled"][key]:
                    it = rumps.MenuItem(name, callback=lambda _s, k=key: self.set_tray(k))
                    it.state = 1 if core.tray_key() == key else 0
                    sub.add(it)
            return sub

        def providers_menu(self):
            sub = rumps.MenuItem(mt("providers"))
            for key, name, _logo, _color, live in sorted(PROVIDER_CATALOG, key=lambda it: it[1].lower()):
                if not live:
                    continue
                it = rumps.MenuItem(name, callback=lambda _s, k=key: self.toggle_provider(k))
                it.state = 1 if state["enabled"][key] else 0
                sub.add(it)
            return sub

        def keys_menu(self):
            sub = rumps.MenuItem(mt("keys"))
            names = {k: n for k, n, _c in PROVIDERS}
            for key in sorted(API_PROVIDERS, key=lambda k: names[k].lower()):
                sub.add(rumps.MenuItem(mt("setkey", names[key]), callback=lambda _s, k=key: self.set_key(k)))
                if state["keys"].get(key):
                    sub.add(rumps.MenuItem(mt("rmkey", names[key]), callback=lambda _s, k=key: self.remove_key(k)))
            return sub

        def lang_menu(self):
            sub = rumps.MenuItem(t("menu.lang"))
            for code, label in (("en", "English"), ("ro", "Română")):
                it = rumps.MenuItem(label, callback=lambda _s, c=code: self.set_lang(c))
                it.state = 1 if state["lang"] == code else 0
                sub.add(it)
            return sub

        # ---- actions
        def poke(self):
            core.save_settings()
            self.last = 0.0  # refresh on the next tick
            self.dirty = True

        def set_tray(self, key):
            state["tray"] = key
            self.poke()

        def set_lang(self, code):
            state["lang"] = code
            self.poke()

        def toggle_provider(self, key):
            on = not state["enabled"][key]
            if not on and sum(state["enabled"].values()) <= 1:
                return  # keep at least one provider
            state["enabled"][key] = on
            if on and key in API_PROVIDERS and not state["keys"].get(key) and not os.environ.get(API_PROVIDERS[key]):
                if key != "github-copilot":
                    self.set_key(key)
            if not state["enabled"].get(state["tray"]):
                state["tray"] = next(k for k, _n, _c in PROVIDERS if state["enabled"][k])
            self.poke()

        def set_key(self, key):
            name = next(n for k, n, _c in PROVIDERS if k == key)
            value = ask_secret(mt("keytitle", name), mt("keyprompt", name))
            if value:
                core.set_api_key(key, value)
                state["enabled"][key] = True
                self.poke()

        def remove_key(self, key):
            core.set_api_key(key, "")
            self.poke()

        def on_autostart(self, _s):
            toggle_autostart()
            self.dirty = True

    lock = single_instance()
    if lock is None:
        return
    QuotaBarApp().run()


def main():
    if "--self-test" in sys.argv:  # CI smoke test: build the menu from live state, no GUI
        core.refresh()
        for kind, text in menu_model():
            print(kind, "|", text)
        print("title |", title_text())
        return
    if "--once" in sys.argv:
        core.main()
        return
    run()


if __name__ == "__main__":
    main()
