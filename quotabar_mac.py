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


STAGE_SEM = {"onTrack": "secondary", "slightlyBehind": "green", "behind": "green", "farBehind": "green",
             "slightlyAhead": "yellow", "ahead": "red", "farAhead": "red"}


def flyout_model(view=None):
    """Everything the popover draws, as plain data (same content as the Windows flyout)."""
    with core.lock:
        keys = sorted((k for k, _n, _c in PROVIDERS if state["enabled"][k]),
                      key=lambda k: next(n for kk, n, _c in PROVIDERS if kk == k).lower())
        if not keys:
            keys = [PROVIDERS[0][0]]
        view = view if view in keys else keys[0]
        names = {k: n for k, n, _c in PROVIDERS}
        p = state["providers"][view]
        rows = []
        for i, r in enumerate(p["rows"]):
            primary = i == 0
            lab = t(r["label"][1]) if r["used"] is None and isinstance(r["label"], tuple) else core.row_label(r)
            if r["used"] is None:
                rows.append({"kind": "value", "primary": primary, "label": lab, "value": r.get("value", ""),
                             "detail": r.get("detail", "")})
                continue
            pace = r["pace"]
            left_txt, right_txt = core.pace_text(pace)
            local = r["resets_at"].astimezone() if r["resets_at"] else None
            when = ""
            if local:
                when = t("resets_at", "%s %s" % (t("days_short")[local.weekday()], local.strftime("%H:%M")))
            rows.append({
                "kind": "bar", "primary": primary, "label": lab, "used": r["used"],
                "frac": min(r["used"], 100) / 100.0, "bad": r["used"] >= 90, "value": r.get("value", ""),
                "resets": t("resets_in", core.fmt_td(r["left"])) if r["left"] is not None else "",
                "left_txt": left_txt, "right_txt": right_txt,
                "left_sem": STAGE_SEM[pace["stage"]] if pace else "secondary",
                "expected": pace["expected"] if pace else None,
                "expected_txt": t("expected", round(pace["expected"])) if pace else "", "when": when})
        upd = state.get("updated")
        return {
            "view": view,
            "tabs": [{"key": k, "name": core.TAB_NAMES.get(k, names[k]), "selected": k == view} for k in keys],
            "account": core.shorten(core.account_label(view, p["path"] or state["selected"][view])),
            "plan": p["plan"] or "", "rows": rows,
            "error": core.error_text(p["error"]) if p["error"] else "", "nodata": mt("nodata"),
            "updated": t("updated", upd.strftime("%H:%M") if upd else "--:--"),
        }


def load_demo():
    """Fill the shared state with sample data (screenshots and CI); never touches saved settings."""
    from datetime import datetime, timedelta
    now = datetime.now().astimezone()

    def bar(label, used, hours, window):
        left = hours * 3600.0
        return {"label": label, "used": used, "left": left, "resets_at": now + timedelta(seconds=left),
                "pace": core.compute_pace(used, left, window), "value": ""}
    for k in ("claude", "openrouter", "codex"):
        state["enabled"][k] = True
    with core.lock:
        state["updated"] = now
        state["providers"]["claude"].update(
            plan="Max 5x", account="demo@example.com", error=None, path="demo",
            rows=[bar(("key", "Session"), 38.0, 3.4, 18000.0), bar(("key", "Week"), 21.0, 90.0, 604800.0),
                  bar(("key", "Sonnet"), 64.0, 90.0, 604800.0)])
        state["providers"]["codex"].update(
            plan="Plus", account="demo@example.com", error=None, path="demo",
            rows=[bar(("key", "Session"), 91.0, 1.2, 18000.0)])
        state["providers"]["openrouter"].update(
            plan="", account="API key", error=None, path="demo",
            rows=[{"label": ("key", "Key limit"), "used": 7.0, "left": None, "resets_at": None, "pace": None,
                   "value": "$0.71 of $10.00"}])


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
    import objc
    import rumps  # imported here so the pure functions above work without it

    from Foundation import NSObject

    class ClickHandler(NSObject):
        def initWithApp_(self, app):
            self = objc.super(ClickHandler, self).init()
            self.app = app
            return self

        def click_(self, sender):
            self.app.on_click(sender)

    class QuotaBarApp(rumps.App):
        def __init__(self):
            super().__init__("QuotaBar", title="QuotaBar", quit_button=None)
            self.busy = False
            self.dirty = True
            self.last = 0.0
            self.rebuild()
            self.flyout = None
            rumps.Timer(self.tick, 2).start()
            self._hook = rumps.Timer(self.attach_flyout, 1)
            self._hook.start()

        # ---- flyout: left click opens the popover, right click (or ctrl-click) the menu
        def attach_flyout(self, _timer):
            self._hook.stop()
            try:
                import quotabar_mac_ui as ui
                from AppKit import NSEventMaskLeftMouseUp, NSEventMaskRightMouseUp
                item = self._nsapp.nsstatusitem
                button = item.button()
                self.flyout = ui.FlyoutController(flyout_model, self.kick, self.show_menu)
                self.handler = ClickHandler.alloc().initWithApp_(self)
                item.setMenu_(None)                       # no menu attached: clicks reach our action
                button.setTarget_(self.handler)
                button.setAction_(b"click:")
                button.sendActionOn_(NSEventMaskLeftMouseUp | NSEventMaskRightMouseUp)
            except Exception as e:  # keep the plain menu if the popover cannot be set up
                with open(os.path.join(core.APP_DIR, "quotabar.log"), "a") as lf:
                    lf.write("flyout setup failed: %r\n" % (e,))

        def on_click(self, button):
            from AppKit import NSApp, NSEventTypeRightMouseUp, NSEventModifierFlagControl
            ev = NSApp.currentEvent()
            if ev is not None and (ev.type() == NSEventTypeRightMouseUp or ev.modifierFlags() & NSEventModifierFlagControl):
                self.show_menu(button)
            elif self.flyout:
                self.flyout.toggle(button)

        def show_menu(self, sender):
            from AppKit import NSEvent
            menu = self.menu._menu
            if sender.__class__.__name__ == "NSStatusBarButton":
                self._nsapp.nsstatusitem.popUpStatusItemMenu_(menu)
            else:
                loc = NSEvent.mouseLocation()
                menu.popUpMenuPositioningItem_atLocation_inView_(None, sender.convertPoint_toView_((0, 0), None), sender)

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
            if getattr(self, "flyout", None):
                self.flyout.redraw()
            else:  # popover unavailable: the menu carries the data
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
        load_demo()
        m = flyout_model("claude")
        print("flyout |", [t["name"] for t in m["tabs"]], m["account"], m["plan"], [(r["label"], r["kind"]) for r in m["rows"]])
        return
    if "--shot" in sys.argv:  # CI/dev: render the flyout to a PNG (needs a Mac), e.g. --demo --shot out.png --dark
        if "--demo" in sys.argv:
            load_demo()
        else:
            core.refresh()
        from AppKit import NSApplication
        NSApplication.sharedApplication()
        import quotabar_mac_ui as ui
        out = sys.argv[sys.argv.index("--shot") + 1]
        view = sys.argv[sys.argv.index("--view") + 1] if "--view" in sys.argv else None
        print(ui.render_png(flyout_model(view), out, dark="--dark" in sys.argv))
        return
    if "--once" in sys.argv:
        core.main()
        return
    run()


if __name__ == "__main__":
    main()
