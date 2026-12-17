"""QuotaBar for Windows: Claude and ChatGPT usage in the system tray, Windows 11 flyout style.

Left-click the tray icon for the flyout; right-click for the menu. The flyout has a tab per
provider, the tray digits follow the provider picked in the menu (persisted), and each provider
can keep multiple CLI-authenticated accounts selected from the account row in the flyout.
UI language is Romanian or English (persisted, defaults to the Windows display language).
Pace logic mirrors CodexBar's UsagePace.swift (steipete/CodexBar): expected = elapsed/window,
delta = actual - expected, stage thresholds 2/6/12, ETA = remaining / (actual/elapsed).
Credentials: ~/.claude/.credentials.json (own login, refreshed here and written back atomically)
and ~/.codex/auth.json (read-only: the Codex CLI owns that file and refreshes it itself).
Network: api.anthropic.com, platform.claude.com (token refresh), status.claude.com,
chatgpt.com/backend-api/wham/usage.
"""
import ctypes
import ctypes.wintypes
import getpass
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone

IS_WIN = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"
# The Windows tray UI needs these; the macOS menu-bar app and the --once CLI do not.
try:
    import tkinter as tk
except Exception:  # pragma: no cover - headless Python without Tk
    tk = None
try:
    import winreg
except ImportError:
    winreg = None
try:
    import pystray
except Exception:  # pragma: no cover - no tray backend available
    pystray = None
RES_DIR = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
APP_DIR = os.path.dirname(sys.executable) if getattr(sys, "frozen", False) else os.path.dirname(os.path.abspath(__file__))
from PIL import Image, ImageDraw, ImageFont

CRED = os.path.join(os.path.expanduser("~"), ".claude", ".credentials.json")
USAGE_URL = "https://api.anthropic.com/api/oauth/usage"
TOKEN_URL = "https://platform.claude.com/v1/oauth/token"
CLIENT_ID = "9d1c250a-e61b-44d9-88ed-5944d1962f5e"
SUMMARY_URL = "https://status.claude.com/api/v2/summary.json"
POLL_SECONDS = 60
RATE_LIMIT_BACKOFF = 2.0  # extra seconds on top of Retry-After before a throttled provider is polled again
_cooldown = {}  # provider key -> time.monotonic() deadline while its API said 429
_RATE_LIMITED = object()  # refresh() marker: the provider was throttled, not failed
WINDOWS = [  # key, label key, window minutes (CodexBar: 300 session, 10080 weekly)
    ("five_hour", "session", 300),
    ("seven_day", "week", 10080),
    ("seven_day_sonnet", "week_sonnet", 10080),
    ("seven_day_opus", "week_opus", 10080),
]
CLAUDE_PROFILE_URL = "https://api.anthropic.com/api/oauth/profile"
CODEX_AUTH = os.path.join(os.environ.get("CODEX_HOME") or os.path.join(os.path.expanduser("~"), ".codex"),
                          "auth.json")
CODEX_USAGE_URL = "https://chatgpt.com/backend-api/wham/usage"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
APP_NAME = "QuotaBar"
LEGACY_NAMES = ("ClaudeBarWin", "ClaudeBar")
LANGS = ("ro", "en")

# Windows 11 Fluent palettes. Flyout colours follow the system light/dark setting and accent colour
# (see apply_theme); ACCENT stays the Claude brand orange, used for the tray digits only.
ACCENT = "#d97757"
GPT = "#10a37f"
PALETTES = {
    "dark": dict(PANEL="#202020", CARD="#2b2b2b", BORDER="#383838", FG="#ffffff", SEC="#c5c5c5",
                 MUTED="#9d9d9d", TRACK="#404040", HOVER="#2f2f2f", OK="#6ccb5f", WARN="#fce100",
                 ORANGE="#fcb040", BAD="#ff7b7b", WINBORDER="#3b3b3b", FILL_BAD="#e5484d"),
    "light": dict(PANEL="#f3f3f3", CARD="#fbfbfb", BORDER="#e0e0e0", FG="#1a1a1a", SEC="#5d5d5d",
                  MUTED="#707070", TRACK="#d6d6d6", HOVER="#e8e8e8", OK="#0f7b0f", WARN="#9d5d00",
                  ORANGE="#b05a00", BAD="#c42b1c", WINBORDER="#d4d4d4", FILL_BAD="#c42b1c"),
}
THEME_LIGHT = False
SYS_ACCENT = "#60cdff"
PERSONALIZE_KEY = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
ACCENT_KEY = r"Software\Microsoft\Windows\CurrentVersion\Explorer\Accent"


def _reg_value(path, name):
    if not winreg:
        return None
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as k:
            return winreg.QueryValueEx(k, name)[0]
    except OSError:
        return None


def system_is_light(scope="system"):
    """True when Windows is set to the light theme. scope 'system' = taskbar and flyouts, 'apps' = app windows."""
    forced = os.environ.get("QUOTABAR_THEME", "").lower()
    if forced in ("light", "dark"):
        return forced == "light"
    v = _reg_value(PERSONALIZE_KEY, "SystemUsesLightTheme" if scope == "system" else "AppsUseLightTheme")
    return bool(v) if v is not None else False


def system_accent(light):
    """The user's Windows accent colour, in the shade Fluent uses for filled controls."""
    forced = os.environ.get("QUOTABAR_ACCENT", "")
    if re.fullmatch(r"#[0-9a-fA-F]{6}", forced):
        return forced.lower()
    pal = _reg_value(ACCENT_KEY, "AccentPalette")
    if isinstance(pal, (bytes, bytearray)) and len(pal) >= 20:
        i = 4 if light else 1  # Dark1 on a light theme, Light2 on a dark one (AccentFillColorDefault)
        return "#%02x%02x%02x" % tuple(pal[i * 4:i * 4 + 3])
    return "#0067c0" if light else "#60cdff"


def apply_theme(scope="system"):
    """Load the light or dark palette and the accent colour into the module colour names."""
    global PANEL, CARD, BORDER, FG, SEC, MUTED, TRACK, HOVER, OK, WARN, ORANGE, BAD, WINBORDER, FILL_BAD
    global STAGE_COLOR, STAGE_TEXT, THEME_LIGHT, SYS_ACCENT
    THEME_LIGHT = system_is_light(scope)
    c = PALETTES["light" if THEME_LIGHT else "dark"]
    PANEL, CARD, BORDER, FG, SEC = c["PANEL"], c["CARD"], c["BORDER"], c["FG"], c["SEC"]
    MUTED, TRACK, HOVER, OK, WARN = c["MUTED"], c["TRACK"], c["HOVER"], c["OK"], c["WARN"]
    ORANGE, BAD, WINBORDER, FILL_BAD = c["ORANGE"], c["BAD"], c["WINBORDER"], c["FILL_BAD"]
    SYS_ACCENT = system_accent(THEME_LIGHT)
    STAGE_COLOR = {"onTrack": OK, "slightlyBehind": OK, "behind": OK, "farBehind": OK,
                   "slightlyAhead": WARN, "ahead": ORANGE, "farAhead": BAD}
    STAGE_TEXT = {"onTrack": SEC, "slightlyBehind": OK, "behind": OK, "farBehind": OK,
                  "slightlyAhead": WARN, "ahead": BAD, "farAhead": BAD}
    return THEME_LIGHT


apply_theme()
PROVIDERS = [("claude", "Claude", ACCENT), ("codex", "ChatGPT", GPT),
             ("openrouter", "OpenRouter", "#c8ff00"), ("deepseek", "DeepSeek", "#4d6bfe"),
             ("nvidia", "NVIDIA Build", "#76b900"),
             ("github-copilot", "GitHub Copilot", "#ffffff"), ("cursor", "Cursor", "#ffffff"),
             ("gemini", "Gemini", "#8ab4f8"), ("grok", "Grok", "#ffffff"),
             ("mistral", "Mistral", "#fa520f"), ("cohere", "Cohere", "#39594d"),
             ("ollama", "Ollama", "#ffffff")]
# API-key providers: no CLI login; the key is stored per Windows user (DPAPI) or read from an env var.
TAB_NAMES = {"nvidia": "NVIDIA"}  # shorter names on the flyout tabs
API_PROVIDERS = {"openrouter": "OPENROUTER_API_KEY", "deepseek": "DEEPSEEK_API_KEY",
                 "nvidia": "NVIDIA_API_KEY", "gemini": "GEMINI_API_KEY", "grok": "XAI_API_KEY",
                 "mistral": "MISTRAL_API_KEY", "cohere": "COHERE_API_KEY",
                 "github-copilot": "GH_TOKEN"}
# Providers that need no key typed in: they use a local sign-in or a local server.
LOCAL_PROVIDERS = ("cursor", "ollama")
OPT_IN = set(API_PROVIDERS) | set(LOCAL_PROVIDERS)  # off until the user enables them
KEY_CHECK_URLS = {  # providers with no public usage API: connecting verifies the key and lists models
    "gemini": "https://generativelanguage.googleapis.com/v1beta/models?pageSize=1000",
    "grok": "https://api.x.ai/v1/models",
    "mistral": "https://api.mistral.ai/v1/models",
    "cohere": "https://api.cohere.com/v1/models",
}
COPILOT_URL = "https://api.github.com/copilot_internal/user"
CURSOR_USAGE_URL = "https://cursor.com/api/usage"
CURSOR_SUMMARY_URL = "https://cursor.com/api/usage-summary"
OPENROUTER_KEY_URL = "https://openrouter.ai/api/v1/key"
OPENROUTER_CREDITS_URL = "https://openrouter.ai/api/v1/credits"
DEEPSEEK_BALANCE_URL = "https://api.deepseek.com/user/balance"
NVIDIA_MODELS_URL = "https://integrate.api.nvidia.com/v1/models"
PROVIDER_CATALOG = [
    ("codex", "ChatGPT", "chatgpt", GPT, True),
    ("claude", "Claude", "claude", ACCENT, True),
    ("gemini", "Gemini", "gemini", "#8ab4f8", True),
    ("github-copilot", "GitHub Copilot", "github-copilot", "#ffffff", True),
    ("cursor", "Cursor", "cursor", "#ffffff", True),
    ("windsurf", "Windsurf", "windsurf", "#53d6a5", False),
    ("perplexity", "Perplexity", "perplexity", "#20b8a9", False),
    ("grok", "Grok", "grok", "#ffffff", True),
    ("deepseek", "DeepSeek", "deepseek", "#4d6bfe", True),
    ("mistral", "Mistral", "mistral", "#fa520f", True),
    ("openrouter", "OpenRouter", "openrouter", "#c8ff00", True),
    ("nvidia", "NVIDIA Build", "nvidia", "#76b900", True),
    ("microsoft-copilot", "Microsoft Copilot", "microsoft-copilot", "#35a8f4", False),
    ("amazon-q", "Amazon Q", "amazon-q", "#ff9900", False),
    ("cohere", "Cohere", "cohere", "#39594d", True),
    ("ollama", "Ollama", "ollama", "#ffffff", True),
]
PROVIDER_LOGOS = {key: logo for key, _name, logo, _color, _supported in PROVIDER_CATALOG}
FONT = "Segoe UI Variable Text"
DISPLAY = "Segoe UI Variable Display"
ICONFONT = "Segoe Fluent Icons"

# tray digits: colour = pace stage
# STAGE_COLOR / STAGE_TEXT are rebuilt by apply_theme (flyout: only the delta text carries colour).

def default_lang():
    try:
        if IS_WIN:
            if (ctypes.windll.kernel32.GetUserDefaultUILanguage() & 0x3FF) == 0x18:
                return "ro"
        else:
            import locale
            loc = (os.environ.get("LC_ALL") or os.environ.get("LANG") or (locale.getlocale()[0] or "")).lower()
            if loc.startswith("ro"):
                return "ro"
            if IS_MAC:
                out = subprocess.run(["defaults", "read", "-g", "AppleLanguages"], capture_output=True,
                                     text=True, timeout=3).stdout
                import re
                m = re.search(r'"([^"]+)"', out or "")
                if m and m.group(1).lower().startswith("ro"):
                    return "ro"
    except Exception:
        pass
    return "en"


state = {
    "providers": {key: {"rows": [], "error": None, "plan": "", "account": "", "path": ""}
                  for key, _n, _c in PROVIDERS},
    "enabled": {key: key not in OPT_IN for key, _n, _c in PROVIDERS},
    "keys": {},
    "accounts": {key: [] for key, _n, _c in PROVIDERS},
    "selected": {key: "" for key, _n, _c in PROVIDERS},
    "labels": {key: {} for key, _n, _c in PROVIDERS},
    "updated": None, "tray": "claude", "lang": default_lang(),
}
lock = threading.RLock()
ui_queue = queue.Queue()
def data_dir():
    """Per-user app data root: %APPDATA% on Windows, ~/Library/Application Support on macOS."""
    if IS_MAC:
        return os.path.join(os.path.expanduser("~"), "Library", "Application Support")
    return os.environ.get("APPDATA") or os.path.join(os.path.expanduser("~"), ".config")


SETTINGS = os.path.join(data_dir(), APP_NAME, "settings.json")

STRINGS = {
    "ro": {
        "session": "Sesiune", "week": "Săptămână",
        "week_sonnet": "Săptămână · Sonnet", "week_opus": "Săptămână · Opus",
        "day": "zi", "days": "zile",
        "days_short": ["Lun", "Mar", "Mie", "Joi", "Vin", "Sâm", "Dum"],
        "on_pace": "În ritm", "deficit": "%d%% deficit", "spare": "%d%% rezervă",
        "lasts": "Ajunge până la reset", "runs_now": "Se epuizează acum",
        "runs_in": "Se epuizează în %s", "resets_in": "reset în %s", "resets_at": "reset %s",
        "expected": "ritm așteptat %d%%", "no_data": "Fără date încă",
        "updated": "Actualizat %s", "error": "eroare",
        "err_api": "Eroare API %s",
        "err_rate_limit": "Limitat temporar · se reîncearcă",
        "err_claude_auth": "Autentificare lipsă. Rulează: claude auth login --claudeai",
        "err_claude_token": "Autentificare expirată. Rulează: claude auth login --claudeai",
        "err_codex_auth": "Autentificare ChatGPT lipsă. Rulează: codex login",
        "err_codex_token": "Token ChatGPT expirat. Rulează: codex login",
        "err_conn": "Fără conexiune (%s)", "err_no_response": "Fără răspuns",
        "menu.open": "Deschide", "menu.refresh": "Reîmprospătează",
        "menu.tray": "În bară: %s", "menu.pin": "Fixează în bara de activități",
        "menu.autostart": "Pornește cu Windows", "menu.quit": "Ieșire",
        "menu.lang": "Limbă", "menu.add_account": "Autentifică alt cont...",
        "menu.remove_account": "Elimină contul",
        "menu.set_key": "Setează cheia API...", "menu.remove_key": "Șterge cheia API",
        "setup.set_key": "Cheie API...", "setup.key_title": "Cheie API %s",
        "setup.key_prompt": "Lipește cheia API %s. Se stochează criptat pentru acest utilizator Windows.",
        "setup.key_saved": "Cheie salvată. Se verifică...",
        "err_key_missing": "Cheie API lipsă. Setează-o din Provideri sau variabila %s.",
        "err_key_invalid": "Cheie API respinsă (HTTP %s). Verifică cheia.",
        "key_none": "Fără cheie API", "key_label": "Cheie API · …%s",
        "row.credits": "Credite", "row.key_limit": "Limită cheie", "row.today": "Azi",
        "row.week_spend": "Săptămâna aceasta", "row.month_spend": "Luna aceasta",
        "row.balance": "Sold", "row.topped_up": "Alimentat", "row.granted": "Acordat",
        "row.key": "Cheie API", "row.valid": "Validă", "row.models": "Modele disponibile",
        "row.rate": "Limită", "row.rate_value": "pe cont, fără credit",
        "row.insufficient": "Sold insuficient", "plan.free_tier": "Nivel gratuit",
        "plan.left": "%s rămași",
        "err_local_missing": "Nu am găsit autentificarea %s. Autentifică-te în aplicația %s.",
        "err_ollama": "Ollama nu răspunde la %s. Pornește Ollama.",
        "err_copilot_token": "Token GitHub lipsă sau respins. Rulează `gh auth login` sau setează tokenul.",
        "label_local": "Autentificare locală", "label_ollama": "Server local",
        "setup.connect": "Conectează", "setup.connecting": "Se verifică conexiunea...",
        "row.premium": "Cereri premium", "row.chat": "Chat", "row.completions": "Completări",
        "row.unlimited": "Nelimitat", "row.installed": "Modele instalate", "row.running": "Rulează acum",
        "row.connection": "Conexiune", "row.connected": "Conectat",
        "row.requests": "Cereri incluse", "plan.usage_based": "Plată la consum",
        "setup.coming_soon_note": "Fără API public de consum: Windsurf, Perplexity, Microsoft Copilot, Amazon Q.",
        "menu.providers": "Provideri și autentificare...",
        "setup.title": "Configurare QuotaBar", "setup.heading": "Bine ai venit la QuotaBar",
        "setup.description": "Activează un provider disponibil și autentifică-te. Urmează și alte integrări.",
        "setup.providers": "Provideri", "setup.language": "Limbă",
        "setup.signin_claude": "Autentificare Claude...", "setup.signin_codex": "Autentificare ChatGPT...",
        "setup.refresh": "Verifică autentificarea", "setup.done": "Gata",
        "setup.cancel": "Anulează", "setup.launching": "Se deschide terminalul de autentificare...",
        "setup.cli_missing": "Nu am găsit %s. Instalează CLI-ul și repornește aplicația.",
        "setup.enabled": "Activ", "setup.initial_note": "Cotele ChatGPT sunt citite prin Codex CLI; login-ul în browser/cookies nu este folosit.",
        "setup.enable_one": "Activează cel puțin un provider.", "setup.checking": "Se verifică autentificarea...",
        "setup.account_added": "Contul %s a fost adăugat și selectat.",
        "setup.login_cancelled": "Autentificarea a fost anulată sau nu a creat un cont.",
        "setup.coming_soon": "În pregătire · %d provideri",
    },
    "en": {
        "session": "Session", "week": "Week",
        "week_sonnet": "Week · Sonnet", "week_opus": "Week · Opus",
        "day": "day", "days": "days",
        "days_short": ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"],
        "on_pace": "On pace", "deficit": "%d%% over", "spare": "%d%% spare",
        "lasts": "Lasts until reset", "runs_now": "Runs out now",
        "runs_in": "Runs out in %s", "resets_in": "resets in %s", "resets_at": "reset %s",
        "expected": "expected pace %d%%", "no_data": "No data yet",
        "updated": "Updated %s", "error": "error",
        "err_api": "API error %s",
        "err_rate_limit": "Rate limited · retrying shortly",
        "err_claude_auth": "Not signed in. Run: claude auth login --claudeai",
        "err_claude_token": "Session expired. Run: claude auth login --claudeai",
        "err_codex_auth": "ChatGPT not signed in. Run: codex login",
        "err_codex_token": "ChatGPT token expired. Run: codex login",
        "err_conn": "No connection (%s)", "err_no_response": "No response",
        "menu.open": "Open", "menu.refresh": "Refresh",
        "menu.tray": "Tray: %s", "menu.pin": "Pin to taskbar",
        "menu.autostart": "Start with Windows", "menu.quit": "Quit",
        "menu.lang": "Language", "menu.add_account": "Sign in to another account...",
        "menu.remove_account": "Remove account",
        "menu.set_key": "Set API key...", "menu.remove_key": "Remove API key",
        "setup.set_key": "API key...", "setup.key_title": "%s API key",
        "setup.key_prompt": "Paste your %s API key. It is stored encrypted for this Windows user.",
        "setup.key_saved": "Key saved. Checking...",
        "err_key_missing": "No API key. Set it in Providers or the %s variable.",
        "err_key_invalid": "API key rejected (HTTP %s). Check the key.",
        "key_none": "No API key", "key_label": "API key · …%s",
        "row.credits": "Credits", "row.key_limit": "Key limit", "row.today": "Today",
        "row.week_spend": "This week", "row.month_spend": "This month",
        "row.balance": "Balance", "row.topped_up": "Topped up", "row.granted": "Granted",
        "row.key": "API key", "row.valid": "Valid", "row.models": "Models available",
        "row.rate": "Limit", "row.rate_value": "per account, no credits",
        "row.insufficient": "Insufficient balance", "plan.free_tier": "Free tier",
        "plan.left": "%s left",
        "err_local_missing": "Could not find the %s sign-in. Sign in to the %s app first.",
        "err_ollama": "Ollama is not responding at %s. Start Ollama.",
        "err_copilot_token": "GitHub token missing or rejected. Run `gh auth login` or set the token.",
        "label_local": "Local sign-in", "label_ollama": "Local server",
        "setup.connect": "Connect", "setup.connecting": "Checking the connection...",
        "row.premium": "Premium requests", "row.chat": "Chat", "row.completions": "Completions",
        "row.unlimited": "Unlimited", "row.installed": "Models installed", "row.running": "Running now",
        "row.connection": "Connection", "row.connected": "Connected",
        "row.requests": "Included requests", "plan.usage_based": "Usage-based",
        "setup.coming_soon_note": "No public usage API yet: Windsurf, Perplexity, Microsoft Copilot, Amazon Q.",
        "menu.providers": "Providers & sign-in...",
        "setup.title": "QuotaBar setup", "setup.heading": "Welcome to QuotaBar",
        "setup.description": "Enable a provider and connect it: sign in, add an API key, or connect a local app.",
        "setup.providers": "Providers", "setup.language": "Language",
        "setup.signin_claude": "Sign in to Claude...", "setup.signin_codex": "Sign in to ChatGPT...",
        "setup.refresh": "Check sign-in", "setup.done": "Done",
        "setup.cancel": "Cancel", "setup.launching": "Opening the sign-in terminal...",
        "setup.cli_missing": "Could not find %s. Install the CLI and restart the app.",
        "setup.enabled": "Enabled", "setup.initial_note": "ChatGPT quota uses Codex CLI sign-in; browser cookies are not used.",
        "setup.enable_one": "Enable at least one provider.", "setup.checking": "Checking sign-in...",
        "setup.account_added": "Signed in and selected %s.",
        "setup.login_cancelled": "Sign-in was cancelled or did not create an account.",
        "setup.coming_soon": "Coming soon · %d providers",
    },
}


def t(key, *args):
    table = STRINGS.get(state.get("lang"), STRINGS["en"])
    s = table.get(key, STRINGS["en"].get(key, key))
    return s % args if args else s


def default_path(key):
    if key in API_PROVIDERS:
        return "apikey:" + key
    if key in LOCAL_PROVIDERS:
        return "local:" + key
    return CRED if key == "claude" else CODEX_AUTH


def new_account_home(key):
    root = os.path.join(data_dir(), APP_NAME, "accounts", key, uuid.uuid4().hex[:12])
    os.makedirs(root, exist_ok=False)
    return root


def account_path_for_home(key, home):
    return os.path.join(home, ".credentials.json" if key == "claude" else "auth.json")


def load_settings():
    try:
        with open(SETTINGS, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def save_settings():
    try:
        with lock:
            data = {"tray": state["tray"], "lang": state["lang"], "enabled": state["enabled"],
                    "accounts": state["accounts"], "selected": state["selected"],
                    "labels": state["labels"], "setup_complete": state.get("setup_complete", False),
                    "keys": state["keys"]}
            os.makedirs(os.path.dirname(SETTINGS), exist_ok=True)
            tmp = SETTINGS + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False)
            os.replace(tmp, SETTINGS)
    except Exception:
        pass


def init_settings():
    s = load_settings()
    if s.get("lang") in LANGS:
        state["lang"] = s["lang"]
    if s.get("tray") in state["providers"]:
        state["tray"] = s["tray"]
    enabled = s.get("enabled") if isinstance(s.get("enabled"), dict) else {}
    for key in state["providers"]:
        if isinstance(enabled.get(key), bool):
            state["enabled"][key] = enabled[key]
    if not any(state["enabled"].values()):
        state["enabled"]["claude"] = True
    if not state["enabled"].get(state["tray"]):
        state["tray"] = next(k for k in state["providers"] if state["enabled"][k])
    state["setup_complete"] = s.get("setup_complete", False) is True
    keys = s.get("keys") if isinstance(s.get("keys"), dict) else {}
    state["keys"] = {k: v for k, v in keys.items() if k in API_PROVIDERS and isinstance(v, str) and v}
    accounts = s.get("accounts") if isinstance(s.get("accounts"), dict) else {}
    selected = s.get("selected") if isinstance(s.get("selected"), dict) else {}
    labels = s.get("labels") if isinstance(s.get("labels"), dict) else {}
    for key in state["providers"]:
        paths = accounts.get(key)
        paths = [p for p in paths if isinstance(p, str) and p] if isinstance(paths, list) else []
        if not paths:
            paths = [default_path(key)]
        state["accounts"][key] = list(dict.fromkeys(paths))
        choice = selected.get(key)
        state["selected"][key] = choice if choice in state["accounts"][key] else state["accounts"][key][0]
        lab = labels.get(key) if isinstance(labels.get(key), dict) else {}
        state["labels"][key] = {k: v for k, v in lab.items() if isinstance(k, str) and isinstance(v, str)}


def migrate_legacy():
    """Carry settings, saved accounts and the start-with-Windows entry over from QuotaBar(Win)."""
    new = os.path.join(data_dir(), APP_NAME)
    if os.path.exists(new):
        return
    for old_name in LEGACY_NAMES:
        old = os.path.join(data_dir(), old_name)
        if not os.path.isdir(old):
            continue
        try:
            shutil.copytree(old, new)  # copy, never move: the old folder stays as a backup
            sp = os.path.join(new, "settings.json")
            with open(sp, encoding="utf-8") as f:
                text = f.read()
            # account paths inside settings.json point into the old folder (also in JSON-escaped form)
            for a, b in ((old, new), (old.replace("\\", "\\\\"), new.replace("\\", "\\\\"))):
                text = text.replace(a, b)
            with open(sp, "w", encoding="utf-8") as f:
                f.write(text)
        except Exception:
            pass
        break


def migrate_autostart():
    """Windows: re-point the old start-with-Windows entry at this app."""
    if not (IS_WIN and winreg):
        return
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_READ | winreg.KEY_WRITE) as k:
            for old_name in LEGACY_NAMES:
                try:
                    winreg.QueryValueEx(k, old_name)
                except OSError:
                    continue
                winreg.DeleteValue(k, old_name)
                winreg.SetValueEx(k, APP_NAME, 0, winreg.REG_SZ, autostart_cmd())
    except OSError:
        pass


migrate_legacy()
init_settings()


# ---------------- API ----------------
_SSL_CTX = None


def ssl_context():
    """TLS context with real root certificates. A PyInstaller-built Python on macOS ships none, so
    every HTTPS call would fail with URLError; use certifi's bundle, else the system one."""
    global _SSL_CTX
    if _SSL_CTX is None:
        import ssl
        cafile = None
        try:
            import certifi
            cafile = certifi.where()
        except Exception:
            for cand in ("/etc/ssl/cert.pem", "/private/etc/ssl/cert.pem"):
                if os.path.isfile(cand):
                    cafile = cand
                    break
        _SSL_CTX = ssl.create_default_context(cafile=cafile)
    return _SSL_CTX


def http_json(url, headers=None, data=None):
    req = urllib.request.Request(url, headers=headers or {}, data=data)
    with urllib.request.urlopen(req, timeout=15, context=ssl_context()) as r:
        return json.loads(r.read().decode())


CLAUDE_KEYCHAIN_SERVICE = "Claude Code-credentials"


def _keychain_claude(path):
    """On macOS Claude Code stores its login in the Keychain; use it when the default file is absent."""
    return IS_MAC and path == CRED and not os.path.exists(path)


def load_creds(path):
    if _keychain_claude(path):
        out = subprocess.run(["security", "find-generic-password", "-s", CLAUDE_KEYCHAIN_SERVICE, "-w"],
                             capture_output=True, text=True, timeout=10)
        if out.returncode != 0 or not out.stdout.strip():
            raise FileNotFoundError(CLAUDE_KEYCHAIN_SERVICE)
        return json.loads(out.stdout)
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def save_creds(full, path):
    if _keychain_claude(path):  # a rotated refresh token must be written back or the CLI login breaks
        subprocess.run(["security", "add-generic-password", "-U", "-s", CLAUDE_KEYCHAIN_SERVICE,
                        "-a", getpass.getuser(), "-w", json.dumps(full)], capture_output=True, timeout=10,
                       check=True)
        return
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(full, f)
    os.replace(tmp, path)


def refresh_token(full, path):
    c = full["claudeAiOauth"]
    body = json.dumps({"grant_type": "refresh_token", "refresh_token": c["refreshToken"],
                       "client_id": CLIENT_ID}).encode()
    r = http_json(TOKEN_URL, {"Content-Type": "application/json", "User-Agent": "claude-code/2.0"}, body)
    c["accessToken"] = r["access_token"]
    if r.get("refresh_token"):
        c["refreshToken"] = r["refresh_token"]
    c["expiresAt"] = int((time.time() + int(r.get("expires_in", 28800))) * 1000)
    save_creds(full, path)
    return c["accessToken"]


def get_token(path, force=False):
    full = load_creds(path)
    c = full["claudeAiOauth"]
    if force or c.get("expiresAt", 0) / 1000 < time.time() + 300:
        return refresh_token(full, path)
    return c["accessToken"]


class RateLimited(Exception):
    """The provider answered HTTP 429; wait retry_after seconds before asking again."""

    def __init__(self, retry_after=60.0):
        super().__init__("HTTP 429")
        self.retry_after = retry_after


def retry_after_seconds(value, default=60.0):
    """Seconds from a Retry-After header (delta-seconds or HTTP-date), or the default."""
    try:
        return max(1.0, float(str(value).strip()))
    except (TypeError, ValueError):
        pass
    try:
        from email.utils import parsedate_to_datetime
        when = parsedate_to_datetime(str(value))
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        return max(1.0, (when - datetime.now(timezone.utc)).total_seconds())
    except Exception:
        return default


def fetch_usage(path):
    for attempt in (0, 1):
        token = get_token(path, force=attempt == 1)
        try:
            return http_json(USAGE_URL, {"Authorization": "Bearer " + token,
                                         "anthropic-beta": "oauth-2025-04-20",
                                         "User-Agent": "claude-code/2.0"})
        except urllib.error.HTTPError as e:
            if e.code == 429:  # rate limited: the caller backs off for Retry-After seconds
                hdr = e.headers.get("Retry-After") if e.headers else None
                raise RateLimited(retry_after_seconds(hdr))
            if e.code != 401 or attempt == 1:
                raise


def fetch_claude_profile(path):
    token = get_token(path)
    return http_json(CLAUDE_PROFILE_URL, {"Authorization": "Bearer " + token,
                                          "anthropic-beta": "oauth-2025-04-20",
                                          "User-Agent": "claude-code/2.0"})


_PROFILE_CACHE = {}  # credentials path -> (fetched_at, profile)
PROFILE_TTL = 12 * 3600


def cached_claude_profile(path):
    """The profile (email, plan) rarely changes: cache it so periodic polls only ask for usage."""
    hit = _PROFILE_CACHE.get(path)
    if hit is not None and time.time() - hit[0] < PROFILE_TTL:
        return hit[1]
    try:
        profile = fetch_claude_profile(path)
        _PROFILE_CACHE[path] = (time.time(), profile)
        return profile
    except Exception:
        return hit[1] if hit else None


def fetch_codex_usage(path):
    """ChatGPT plan limits, as the Codex client reads them. auth.json stays read-only (the CLI owns it)."""
    with open(path, encoding="utf-8") as f:
        auth = json.load(f)
    tokens = auth.get("tokens") or {}
    token = tokens.get("access_token")
    if not token:
        raise KeyError("access_token")
    headers = {"Authorization": "Bearer " + token, "Accept": "application/json",
               "User-Agent": "codex-cli/0.0.0"}
    if tokens.get("account_id"):
        headers["ChatGPT-Account-Id"] = tokens["account_id"]
    return http_json(CODEX_USAGE_URL, headers)


# ---------------- API-key providers (OpenRouter, DeepSeek, NVIDIA Build) ----------------
class _Blob(ctypes.Structure):
    _fields_ = [("cbData", ctypes.wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _dpapi(fn, data):
    buf = ctypes.create_string_buffer(data, len(data))
    src = _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    out = _Blob()
    if not fn(ctypes.byref(src), None, None, None, None, 0, ctypes.byref(out)):
        raise OSError("DPAPI failed")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(out.pbData)


def protect(text):
    import base64
    return base64.b64encode(_dpapi(ctypes.windll.crypt32.CryptProtectData, text.encode("utf-8"))).decode()


def unprotect(blob):
    import base64
    return _dpapi(ctypes.windll.crypt32.CryptUnprotectData, base64.b64decode(blob)).decode("utf-8")


def keychain_get(service, account):
    try:
        out = subprocess.run(["security", "find-generic-password", "-s", service, "-a", account, "-w"],
                             capture_output=True, text=True, timeout=10)
        return out.stdout.strip() if out.returncode == 0 else ""
    except Exception:
        return ""


def keychain_set(service, account, value):
    subprocess.run(["security", "add-generic-password", "-U", "-s", service, "-a", account, "-w", value],
                   capture_output=True, timeout=10, check=True)


def keychain_delete(service, account):
    try:
        subprocess.run(["security", "delete-generic-password", "-s", service, "-a", account],
                       capture_output=True, timeout=10)
    except Exception:
        pass


def get_api_key(key):
    """Stored (DPAPI-encrypted) key first, then the provider's environment variable."""
    blob = state["keys"].get(key)
    if blob and not IS_WIN:
        val = keychain_get(APP_NAME, key)
        if val:
            return val
    elif blob:
        try:
            return unprotect(blob)
        except Exception:
            pass
    val = (os.environ.get(API_PROVIDERS[key]) or "").strip()
    if not val and key == "github-copilot":
        val = detect_copilot_token()
    if not val:
        raise KeyError(key)
    return val


def extend_path():
    """Finder-launched apps get a minimal PATH; add the usual CLI locations."""
    extra = ["/opt/homebrew/bin", "/usr/local/bin", os.path.expanduser("~/.local/bin"),
             os.path.expanduser("~/.npm-global/bin"), os.path.expanduser("~/.claude/local")]
    cur = os.environ.get("PATH", "").split(os.pathsep)
    os.environ["PATH"] = os.pathsep.join(cur + [d for d in extra if d not in cur and os.path.isdir(d)])


def detect_copilot_token():
    """Token the Copilot plugins already stored (apps.json / hosts.json), else `gh auth token`."""
    if IS_WIN:
        base = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Local")
    else:
        base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    for name in ("apps.json", "hosts.json"):
        try:
            with open(os.path.join(base, "github-copilot", name), encoding="utf-8") as f:
                for v in (json.load(f) or {}).values():
                    if isinstance(v, dict) and v.get("oauth_token"):
                        return v["oauth_token"]
        except Exception:
            pass
    gh = shutil.which("gh")
    if gh:
        try:
            out = subprocess.run([gh, "auth", "token"], capture_output=True, text=True, timeout=8,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            return out.stdout.strip() if out.returncode == 0 else ""
        except Exception:
            pass
    return ""


def set_api_key(key, value):
    value = (value or "").strip()
    with lock:
        if value:
            if IS_WIN:
                state["keys"][key] = protect(value)
            else:
                keychain_set(APP_NAME, key, value)
                state["keys"][key] = "keychain"  # marker only; the secret lives in the macOS Keychain
        else:
            state["keys"].pop(key, None)
            if not IS_WIN:
                keychain_delete(APP_NAME, key)
        reset_provider(key, state["selected"][key])
    save_settings()


def api_headers(key):
    return {"Authorization": "Bearer " + get_api_key(key), "Accept": "application/json",
            "User-Agent": "QuotaBar"}


def money(v, cur="$"):
    return "%s%.2f" % (cur, float(v))


def text_row(label, value, detail=""):
    """A row without a percentage bar (balances, status)."""
    return {"label": ("key", label), "used": None, "left": None, "pace": None, "resets_at": None,
            "value": value, "detail": detail}


OPENROUTER_RESETS = {"daily": 1440.0, "weekly": 10080.0}


def openrouter_reset(data, now=None):
    """(resets_at, window_minutes) for an OpenRouter key limit that resets, else (None, None).
    Windows are UTC: daily 00:00, weekly Monday 00:00, monthly on the 1st (docs: /api/v1/key)."""
    interval = (data.get("limit_reset") or "").strip().lower()
    if interval not in ("daily", "weekly", "monthly"):
        return None, None
    now = now or datetime.now(timezone.utc)
    resets_at = None
    for b in [data.get("effective_budget")] + list(data.get("budgets") or []):
        if not isinstance(b, dict) or b.get("scope") != "key_limit" or not b.get("resets_at"):
            continue
        try:
            resets_at = parse_ts(b["resets_at"])
            break
        except Exception:
            pass
    if resets_at is None:
        day = now.replace(hour=0, minute=0, second=0, microsecond=0)
        if interval == "daily":
            resets_at = day + timedelta(days=1)
        elif interval == "weekly":
            resets_at = day + timedelta(days=(7 - day.weekday()) or 7)
        else:
            y, m = (day.year + (day.month // 12), day.month % 12 + 1)
            resets_at = day.replace(year=y, month=m, day=1)
    if interval == "monthly":
        start = resets_at.replace(year=resets_at.year - (1 if resets_at.month == 1 else 0),
                                  month=12 if resets_at.month == 1 else resets_at.month - 1)
        minutes = (resets_at - start).total_seconds() / 60.0
    else:
        minutes = OPENROUTER_RESETS[interval]
    return resets_at, minutes


def parse_openrouter(key_data, credits_data):
    """OpenRouter /key (+ optional /credits) -> (rows, plan). Percent rows first so rows[0] drives the tray."""
    d = (key_data or {}).get("data") or {}
    rows = []
    usage = float(d.get("usage") or 0)
    limit = d.get("limit")
    credits = ((credits_data or {}).get("data") or {})
    total, spent = credits.get("total_credits"), credits.get("total_usage")
    plan = ""
    if limit:
        limit = float(limit)
        now = datetime.now(timezone.utc)
        resets_at, window_minutes = openrouter_reset(d, now)
        remaining_amount = max(limit - usage, 0.0)
        spent_amount = min(usage, limit)
        if resets_at is not None and d.get("limit_remaining") is not None:
            # With a reset window, `usage` is all-time; the cap counts only this window's spend.
            remaining_amount = max(float(d["limit_remaining"]), 0.0)
            spent_amount = max(limit - remaining_amount, 0.0)
        used = min(spent_amount / limit * 100, 100.0)
        left = max((resets_at - now).total_seconds(), 0.0) if resets_at else None
        pace = compute_pace(used, left, window_minutes) if left else None
        rows.append({"label": ("key", "row.key_limit"), "used": used, "left": left, "pace": pace,
                     "resets_at": resets_at,
                     "value": "%s / %s" % (money(spent_amount), money(limit))})
        plan = t("plan.left", money(remaining_amount))
    elif total:
        rows.append({"label": ("key", "row.credits"), "used": min(float(spent or 0) / float(total) * 100, 100.0),
                     "left": None, "pace": None, "resets_at": None,
                     "value": "%s / %s" % (money(spent or 0), money(total))})
        plan = t("plan.left", money(max(float(total) - float(spent or 0), 0)))
    elif d.get("is_free_tier"):
        plan = t("plan.free_tier")
    for field, lab in (("usage_daily", "row.today"), ("usage_weekly", "row.week_spend"),
                       ("usage_monthly", "row.month_spend")):
        if d.get(field) is not None:
            rows.append(text_row(lab, money(d[field])))
    if not rows:
        rows.append(text_row("row.credits", money(usage)))
    return rows, plan


def parse_deepseek(data):
    rows = []
    for info in (data or {}).get("balance_infos") or []:
        cur = info.get("currency") or ""
        sym = {"USD": "$", "CNY": "¥"}.get(cur, cur + " ")
        rows.append(text_row("row.balance", money(info.get("total_balance") or 0, sym),
                             "%s %s · %s %s" % (t("row.topped_up"), money(info.get("topped_up_balance") or 0, sym),
                                                t("row.granted"), money(info.get("granted_balance") or 0, sym))))
    if not rows:
        rows.append(text_row("row.balance", "—"))
    if data and data.get("is_available") is False:
        rows.append(text_row("row.insufficient", "!"))
    return rows


def parse_nvidia(data):
    models = (data or {}).get("data")
    rows = [text_row("row.key", t("row.valid"))]
    if isinstance(models, list):
        rows.append(text_row("row.models", str(len(models))))
    rows.append(text_row("row.rate", "~40 / min", t("row.rate_value")))
    return rows


def month_end_left(now, start_iso=None):
    """Seconds until the next monthly reset: a given cycle start + 1 month, else the 1st of next month."""
    base = parse_ts(start_iso) if start_iso else now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    y, m = (base.year + (base.month // 12), base.month % 12 + 1)
    reset = base.replace(year=y, month=m)
    return reset, (reset - now).total_seconds()


def parse_copilot(data):
    now = datetime.now(timezone.utc)
    snaps = (data or {}).get("quota_snapshots") or {}
    reset_iso = (data or {}).get("quota_reset_date_utc") or (data or {}).get("quota_reset_date")
    resets_at = left = None
    if reset_iso:
        try:
            resets_at = parse_ts(reset_iso if "T" in reset_iso else reset_iso + "T00:00:00+00:00")
            left = (resets_at - now).total_seconds()
        except Exception:
            resets_at = left = None
    rows, unlimited = [], []
    for slot, lab in (("premium_interactions", "row.premium"), ("chat", "row.chat"),
                      ("completions", "row.completions")):
        sn = snaps.get(slot)
        if not isinstance(sn, dict):
            continue
        if sn.get("unlimited"):
            unlimited.append(lab)
            continue
        rem = sn.get("percent_remaining")
        if rem is None or (sn.get("has_quota") is False and not sn.get("entitlement")):
            continue
        rem = float(rem) * (100.0 if 0.0 < float(rem) < 1.0 else 1.0)
        used = max(0.0, min(100.0, 100.0 - rem))
        ent = sn.get("entitlement")
        value = "%d / %d" % (round(ent - (sn.get("remaining") or 0)), ent) if ent else ""
        pace = compute_pace(used, left, 43200.0) if left is not None and left > 0 else None
        rows.append({"label": ("key", lab), "used": used, "left": left, "pace": pace,
                     "resets_at": resets_at, "value": value})
    for lab in unlimited:
        rows.append(text_row(lab, t("row.unlimited")))
    if not rows:
        rows.append(text_row("row.connection", t("row.connected")))
    plan = ((data or {}).get("copilot_plan") or "").replace("_", " ").title()
    return rows, plan, (data or {}).get("login") or ""


def poll_github_copilot(path):
    token = get_api_key("github-copilot")
    headers = {"Authorization": "token " + token, "Accept": "application/json",
               "Editor-Version": "vscode/1.99.0", "Editor-Plugin-Version": "copilot-chat/0.26.0",
               "User-Agent": "GitHubCopilotChat/0.26.0"}
    return parse_copilot(http_json(COPILOT_URL, headers))


def cursor_session():
    """(cookie value, user id) built from Cursor's own local sign-in (read-only); nothing is stored."""
    import base64, sqlite3
    if IS_MAC:
        base = os.path.join(os.path.expanduser("~"), "Library", "Application Support")
    else:
        base = os.environ.get("APPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Roaming")
    db = os.path.join(base, "Cursor", "User", "globalStorage", "state.vscdb")
    if not os.path.isfile(db):
        raise FileNotFoundError(db)
    con = sqlite3.connect("file:%s?mode=ro" % db.replace("\\", "/"), uri=True, timeout=3)
    try:
        row = con.execute("SELECT value FROM ItemTable WHERE key='cursorAuth/accessToken'").fetchone()
    finally:
        con.close()
    if not row or not row[0]:
        raise FileNotFoundError(db)
    jwt = row[0]
    payload = jwt.split(".")[1]
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    uid = str(claims.get("sub", "")).split("|")[-1]
    return "%s%%3A%%3A%s" % (uid, jwt), uid


def parse_cursor(usage, summary):
    now = datetime.now(timezone.utc)
    rows, plan = [], ""
    plan = ((summary or {}).get("membershipType") or "").replace("_", " ").title()
    g = (usage or {}).get("gpt-4") or {}
    limit = g.get("maxRequestUsage")
    if limit:
        reset, left = month_end_left(now, (usage or {}).get("startOfMonth"))
        used = min(float(g.get("numRequests") or 0) / float(limit) * 100.0, 100.0)
        rows.append({"label": ("key", "row.requests"), "used": used, "left": left,
                     "pace": compute_pace(used, left, 43200.0) if left > 0 else None, "resets_at": reset,
                     "value": "%d / %d" % (g.get("numRequests") or 0, limit)})
    else:
        rows.append(text_row("row.connection", t("row.connected"), t("plan.usage_based")))
    return rows, plan or t("plan.usage_based"), ""


def poll_cursor(path):
    cookie, uid = cursor_session()
    headers = {"Cookie": "WorkosCursorSessionToken=" + cookie, "Accept": "application/json",
               "User-Agent": "QuotaBar"}
    usage = http_json(CURSOR_USAGE_URL + "?user=" + urllib.parse.quote(uid), headers)
    try:
        summary = http_json(CURSOR_SUMMARY_URL, headers)
    except Exception:
        summary = None
    return parse_cursor(usage, summary)


def ollama_host():
    host = (os.environ.get("OLLAMA_HOST") or "127.0.0.1:11434").strip()
    if "://" not in host:
        host = "http://" + host
    return host.rstrip("/")


def parse_ollama(tags, running):
    rows = [text_row("row.installed", str(len((tags or {}).get("models") or [])))]
    if running is not None:
        rows.append(text_row("row.running", str(len((running or {}).get("models") or []))))
    return rows


def poll_ollama(path):
    host = ollama_host()
    tags = http_json(host + "/api/tags", {"Accept": "application/json"})
    try:
        running = http_json(host + "/api/ps", {"Accept": "application/json"})
    except Exception:
        running = None
    return parse_ollama(tags, running), t("label_ollama"), ""


def parse_models(data):
    items = (data or {}).get("data")
    if items is None:
        items = (data or {}).get("models")
    rows = [text_row("row.key", t("row.valid"))]
    if isinstance(items, list):
        rows.append(text_row("row.models", str(len(items))))
    return rows


def make_key_check(key):
    def poll(path):
        hdr = api_headers(key)
        if key == "gemini":  # Google takes the key in a header, not a bearer token
            hdr = {"x-goog-api-key": get_api_key(key), "Accept": "application/json", "User-Agent": "QuotaBar"}
        return parse_models(http_json(KEY_CHECK_URLS[key], hdr)), t("setup.connect"), ""
    return poll


def poll_openrouter(path):
    key_data = http_json(OPENROUTER_KEY_URL, api_headers("openrouter"))
    try:
        credits = http_json(OPENROUTER_CREDITS_URL, api_headers("openrouter"))
    except Exception:
        credits = None  # /credits can need a management key; /key alone still works
    rows, plan = parse_openrouter(key_data, credits)
    label = ((key_data.get("data") or {}).get("label") or "")
    return rows, plan, label


def poll_deepseek(path):
    return parse_deepseek(http_json(DEEPSEEK_BALANCE_URL, api_headers("deepseek"))), "", ""


def poll_nvidia(path):
    return parse_nvidia(http_json(NVIDIA_MODELS_URL, api_headers("nvidia"))), t("plan.free_tier"), ""


# ---------------- pace (port of CodexBar UsagePace.weekly) ----------------
def stage_for(delta):
    a = abs(delta)
    if a <= 2:
        return "onTrack"
    if a <= 6:
        return "slightlyAhead" if delta >= 0 else "slightlyBehind"
    if a <= 12:
        return "ahead" if delta >= 0 else "behind"
    return "farAhead" if delta >= 0 else "farBehind"


def compute_pace(used, time_until_reset, minutes):
    duration = minutes * 60.0
    if time_until_reset <= 0 or time_until_reset > duration:
        return None
    elapsed = min(max(duration - time_until_reset, 0.0), duration)
    expected = min(max(elapsed / duration * 100, 0.0), 100.0)
    actual = min(max(used, 0.0), 100.0)
    if elapsed == 0 and actual > 0:
        return None
    delta = actual - expected
    eta, lasts = None, False
    if actual >= 100:
        eta = 0.0
    elif elapsed > 0 and actual > 0:
        candidate = (100 - actual) / (actual / elapsed)
        if candidate >= time_until_reset:
            lasts = True
        else:
            eta = candidate
    elif elapsed > 0 and actual == 0:
        lasts = True
    return {"expected": expected, "delta": delta, "stage": stage_for(delta), "eta": eta, "lasts": lasts}


def parse_ts(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def fmt_td(sec):
    sec = max(0, int(sec))
    d, r = divmod(sec, 86400)
    h, r = divmod(r, 3600)
    m = r // 60
    if d:
        return "%d %s %dh" % (d, t("day") if d == 1 else t("days"), h)
    if h:
        return "%dh %dm" % (h, m)
    return "%dm" % m


def pace_text(p):
    if p is None:
        return "", None
    n = int(round(abs(p["delta"])))
    if n == 0 or p["stage"] == "onTrack":
        left = t("on_pace")
    elif p["delta"] > 0:
        left = t("deficit", n)
    else:
        left = t("spare", n)
    if p["lasts"]:
        right = t("lasts")
    elif p["eta"] is not None:
        right = t("runs_now") if p["eta"] < 60 else t("runs_in", fmt_td(p["eta"]))
    else:
        right = None
    return left, right


def window_label(seconds, slot):
    """Language-independent label descriptor from limit_window_seconds (18000 = 5h, 604800 = week)."""
    if not seconds:
        return ("key", "session" if slot == "primary_window" else "week")
    if abs(seconds - 18000) < 60:
        return ("key", "session")
    if abs(seconds - 604800) < 60:
        return ("key", "week")
    return ("dur", seconds)


def duration_label(seconds):
    if seconds >= 86400 and seconds % 86400 == 0:
        n = seconds // 86400
        return "%d %s" % (n, t("day") if n == 1 else t("days"))
    if seconds >= 3600 and seconds % 3600 == 0:
        return "%dh" % (seconds // 3600)
    return "%dm" % max(1, seconds // 60)


def row_label(r):
    lab = r.get("label")
    if isinstance(lab, tuple):
        return t(lab[1]) if lab[0] == "key" else duration_label(lab[1])
    return lab or ""


PLAN_NAMES = {"free": "Free", "go": "Go", "plus": "Plus", "pro": "Pro", "prolite": "Pro Lite",
              "team": "Team", "business": "Business", "enterprise": "Enterprise",
              "education": "Education", "edu": "Edu", "guest": "Guest", "k12": "K12",
              "quorum": "Quorum"}


def tier_multiplier(tier):
    tier = (tier or "").lower()
    if "max_" in tier:
        mult = tier.split("max_", 1)[1].split("x", 1)[0]
        if mult.isdigit():
            return mult
    return ""


def claude_plan(path):
    """Fallback plan from the OAuth credentials, e.g. Max 5x (rateLimitTier default_claude_max_5x)."""
    try:
        c = load_creds(path)["claudeAiOauth"]
    except Exception:
        return ""
    sub = (c.get("subscriptionType") or "").lower()
    name = {"free": "Free", "pro": "Pro", "max": "Max", "team": "Team",
            "enterprise": "Enterprise"}.get(sub, sub.capitalize())
    mult = tier_multiplier(c.get("rateLimitTier"))
    return name + (" " + mult + "x" if mult else "")


_provider_logo_cache = {}


def provider_logo(key, size):
    """Load a bundled provider brand mark, scaled once for the dark tray UI."""
    logo = PROVIDER_LOGOS.get(key, key)
    cache_key = (logo, size, THEME_LIGHT)
    if cache_key not in _provider_logo_cache:
        path = os.path.join(RES_DIR, "assets", "providers", logo + ".png")
        try:
            image = Image.open(path).convert("RGBA")
            image.thumbnail((size, size), Image.Resampling.LANCZOS)
            canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
            canvas.alpha_composite(image, ((size - image.width) // 2, (size - image.height) // 2))
        except Exception:
            canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        if THEME_LIGHT:  # the bundled marks are white; recolour them to the light theme's text colour
            tint = Image.new("RGBA", canvas.size, tuple(int(FG[i:i + 2], 16) for i in (1, 3, 5)) + (0,))
            tint.putalpha(canvas.getchannel("A"))
            canvas = tint
        _provider_logo_cache[cache_key] = canvas
    return _provider_logo_cache[cache_key].copy()


def plan_from_profile(profile, fallback=""):
    account = profile.get("account") or {}
    org = profile.get("organization") or {}
    tier = org.get("rate_limit_tier") or ""
    if account.get("has_claude_max") or "max" in tier or org.get("organization_type") == "claude_max":
        name = "Max"
    elif account.get("has_claude_pro") or org.get("organization_type") == "claude_pro":
        name = "Pro"
    else:
        name = fallback
    mult = tier_multiplier(tier)
    if name == "Max" and mult:
        name += " " + mult + "x"
    return name


def poll_claude(path):
    data = fetch_usage(path)
    now = datetime.now(timezone.utc)
    rows = []
    for key, label, minutes in WINDOWS:
        w = data.get(key)
        if not isinstance(w, dict) or w.get("utilization") is None:
            continue
        used = float(w["utilization"])
        left = pace = None
        if w.get("resets_at"):
            left = (parse_ts(w["resets_at"]) - now).total_seconds()
            pace = compute_pace(used, left, minutes)
            if key == "five_hour" and pace and pace["expected"] < 3:
                pace = None  # CodexBar: session pace hidden in the first 3%
        rows.append({"label": ("key", label), "used": used, "left": left, "pace": pace,
                     "resets_at": parse_ts(w["resets_at"]) if w.get("resets_at") else None})
    email, plan = state["labels"]["claude"].get(path, ""), claude_plan(path)
    profile = cached_claude_profile(path)
    if profile:
        email = (profile.get("account") or {}).get("email") or email
        plan = plan_from_profile(profile, plan)
    return rows, plan, email


def poll_codex(path):
    data = fetch_codex_usage(path)
    now = datetime.now(timezone.utc)
    rows = []
    rate = data.get("rate_limit") or {}
    for slot in ("primary_window", "secondary_window"):
        w = rate.get(slot)
        if not isinstance(w, dict) or w.get("used_percent") is None:
            continue
        used = float(w["used_percent"])
        seconds = int(w.get("limit_window_seconds") or 0)
        minutes = seconds / 60.0 if seconds else (300.0 if slot == "primary_window" else 10080.0)
        left = pace = None
        resets_at = None
        if w.get("reset_at"):
            resets_at = datetime.fromtimestamp(float(w["reset_at"]), timezone.utc)
            left = (resets_at - now).total_seconds()
            pace = compute_pace(used, left, minutes)
        rows.append({"label": window_label(seconds, slot), "used": used, "left": left, "pace": pace,
                     "resets_at": resets_at})
    plan = (data.get("plan_type") or "").lower()
    return rows, PLAN_NAMES.get(plan, plan.capitalize()), data.get("email") or ""


def conn_name(e):
    """Name the real cause of a URLError (e.g. SSLCertVerificationError) instead of just 'URLError'."""
    reason = getattr(e, "reason", None)
    return type(reason).__name__ if isinstance(e, urllib.error.URLError) and reason is not None \
        else type(e).__name__


def provider_error(key, e):
    if isinstance(e, RateLimited):
        return ("err_rate_limit",)
    if key == "github-copilot":
        if isinstance(e, KeyError) or (isinstance(e, urllib.error.HTTPError) and e.code in (401, 403, 404)):
            return ("err_copilot_token",)
    if key == "cursor":
        if isinstance(e, (FileNotFoundError, KeyError, IndexError, ValueError)):
            return ("err_local_missing", "Cursor", "Cursor")
        if isinstance(e, urllib.error.HTTPError) and e.code in (401, 403):
            return ("err_local_missing", "Cursor", "Cursor")
    if key == "ollama":
        return ("err_ollama", ollama_host())
    if key in API_PROVIDERS:
        if isinstance(e, urllib.error.HTTPError):
            return ("err_key_invalid", e.code) if e.code in (401, 403) else ("err_api", e.code)
        if isinstance(e, KeyError):
            return ("err_key_missing", API_PROVIDERS[key])
        return ("err_conn", conn_name(e))
    if isinstance(e, urllib.error.HTTPError):
        if key == "codex" and e.code in (401, 403):
            return ("err_codex_token",)
        if key == "claude" and e.code == 401:
            return ("err_claude_token",)
        return ("err_api", e.code)
    if isinstance(e, (KeyError, FileNotFoundError)):
        return ("err_codex_auth",) if key == "codex" else ("err_claude_auth",)
    return ("err_conn", conn_name(e))


def error_text(err):
    if not err:
        return ""
    if isinstance(err, str):
        return err
    return t(err[0], *err[1:])


def refresh():
    """Poll both selected accounts in parallel so one slow API does not hold up the other."""
    result = {}
    paths = {key: state["selected"][key] for key in state["providers"] if state["enabled"][key]}

    def work(key, fn, path):
        try:
            result[key] = (fn(path), None, path)
        except RateLimited as e:  # HTTP 429: wait out Retry-After instead of hammering the endpoint
            _cooldown[key] = time.monotonic() + e.retry_after + RATE_LIMIT_BACKOFF
            result[key] = (None, _RATE_LIMITED, path)
        except Exception as e:
            result[key] = (None, provider_error(key, e), path)

    now_mono = time.monotonic()
    threads = {key: threading.Thread(target=work, args=(key, fn, paths[key]), daemon=True)
               for key, fn in (("claude", poll_claude), ("codex", poll_codex), ("openrouter", poll_openrouter),
                               ("deepseek", poll_deepseek), ("nvidia", poll_nvidia),
                               ("github-copilot", poll_github_copilot), ("cursor", poll_cursor),
                               ("ollama", poll_ollama), ("gemini", make_key_check("gemini")),
                               ("grok", make_key_check("grok")), ("mistral", make_key_check("mistral")),
                               ("cohere", make_key_check("cohere")))
               if key in paths and _cooldown.get(key, 0) <= now_mono}
    for th in threads.values():
        th.start()
    for th in threads.values():
        th.join(25)
    relabel = False
    with lock:
        for key in threads:
            payload, err, path = result.get(key, (None, ("err_no_response",), paths[key]))
            p = state["providers"][key]
            if path != state["selected"][key]:
                continue  # account changed while this request was in flight
            if err is _RATE_LIMITED:
                # Cached rows are still the last real numbers: keep them and stay quiet; only a
                # provider with nothing to show says it is throttled.
                p["error"] = None if p["rows"] else ("err_rate_limit",)
                continue
            if err is None:
                _cooldown.pop(key, None)
                p["rows"], p["plan"], p["account"] = payload
                p["path"] = path
                email = payload[2]
                if email and state["labels"][key].get(path) != email:
                    state["labels"][key][path] = email
                    relabel = True
            p["error"] = err
        for key in state["providers"]:
            if not state["enabled"][key]:
                reset_provider(key, state["selected"][key])
        if threads:  # a fully throttled tick did not actually update anything
            state["updated"] = datetime.now()
    if relabel:
        save_settings()


def tray_key():
    """Provider shown in the tray; falls back to any provider that has data."""
    key = state["tray"]
    def has_pct(k):
        rows = state["providers"][k]["rows"]
        return bool(rows) and rows[0]["used"] is not None
    if state["enabled"][key] and has_pct(key):
        return key
    for k, _n, _c in PROVIDERS:
        if state["enabled"][k] and has_pct(k):
            return k
    if state["enabled"][key] and state["providers"][key]["rows"]:
        return key
    for k, _n, _c in PROVIDERS:
        if state["enabled"][k] and state["providers"][k]["rows"]:
            return k
    return next((k for k, _n, _c in PROVIDERS if state["enabled"][k]), key)


def make_icon():
    with lock:
        p = state["providers"][tray_key()]
        r0 = p["rows"][0] if p["rows"] else None
        pct = r0["used"] if r0 else None
        stage = r0["pace"]["stage"] if r0 and r0["pace"] else None
        if r0 and pct is None:
            pct = None  # balance-only provider: no percentage to show
    # digits only, as large as the tray allows; colour = pace stage
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    if pct is None:
        col, txt = "#9a9a9a", "?"
    else:
        col = BAD if pct >= 90 else STAGE_COLOR.get(stage, ACCENT)
        txt = "%d" % round(pct)
    size = {1: 64, 2: 58, 3: 44}.get(len(txt), 44)
    try:
        font = ImageFont.truetype("segoeuib.ttf", size)
    except Exception:
        font = ImageFont.truetype("arialbd.ttf", size)
    d.text((32, 34), txt, fill=col, font=font, anchor="mm", stroke_width=1, stroke_fill="#101010")
    return img


def tooltip():
    with lock:
        parts = []
        for key, name, _c in PROVIDERS:
            p = state["providers"][key]
            if p["rows"]:
                r0 = p["rows"][0]
                parts.append("%s %.0f%%" % (name, r0["used"]) if r0["used"] is not None
                             else "%s %s" % (name, r0.get("value", "")))
            elif p["error"]:
                parts.append("%s: %s" % (name, t("error")))
        rows = state["providers"][tray_key()]["rows"]
        left = rows[0]["left"] if rows else None
    text = " · ".join(parts) if parts else "QuotaBar"
    if left is not None:
        text += " · reset %s" % fmt_td(left)
    full = "QuotaBar — " + text
    return full if len(full) <= 120 else full[:119] + "…"


# ---------------- Windows 11 flyout ----------------
def colorref(hex_color):
    r, g, b = (int(hex_color[i:i + 2], 16) for i in (1, 3, 5))
    return r | (g << 8) | (b << 16)


def dwm_style(hwnd, border=True):
    """Windows 11 window chrome: rounded corners, immersive dark/light mode and a theme-coloured border."""
    try:
        dwm = ctypes.windll.dwmapi
        v = ctypes.c_int(2)  # DWMWCP_ROUND
        dwm.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(v), 4)
        dark = ctypes.c_int(0 if THEME_LIGHT else 1)
        dwm.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(dark), 4)
        if border:
            col = ctypes.c_int(colorref(WINBORDER))
            dwm.DwmSetWindowAttribute(hwnd, 34, ctypes.byref(col), 4)
    except Exception:
        pass


def enable_themed_menus():
    """Let native menus (tray menu, gear menu) follow the system light/dark setting, as in Windows 11."""
    try:
        ux = ctypes.windll.uxtheme
        ux[135](1)  # SetPreferredAppMode(AllowDark): follow the system setting
        ux[136]()   # FlushMenuThemes
    except Exception:
        pass


_img_cache = {}


def rr_image(w, h, r, fill):
    """Anti-aliased rounded rectangle (drawn at 4x and scaled down) for canvas backgrounds and pills."""
    key = ("rr", w, h, r, fill)
    if key not in _img_cache:
        k = 4
        img = Image.new("RGBA", (max(1, w) * k, max(1, h) * k), (0, 0, 0, 0))
        ImageDraw.Draw(img).rounded_rectangle((0, 0, max(1, w) * k - 1, max(1, h) * k - 1), radius=r * k, fill=fill)
        _img_cache[key] = img.resize((max(1, w), max(1, h)), Image.Resampling.LANCZOS)
    return _img_cache[key].copy()


def pill_image(w, h, track, fill, frac):
    """Fluent progress bar: a rounded track with a rounded indicator covering frac (0..1)."""
    key = ("pill", w, h, track, fill, round(frac, 3))
    if key not in _img_cache:
        k = 4
        img = Image.new("RGBA", (w * k, h * k), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.rounded_rectangle((0, 0, w * k - 1, h * k - 1), radius=h * k // 2, fill=track)
        if frac > 0:
            fw = max(h, round(w * min(frac, 1.0)))
            d.rounded_rectangle((0, 0, fw * k - 1, h * k - 1), radius=h * k // 2, fill=fill)
        _img_cache[key] = img.resize((w, h), Image.Resampling.LANCZOS)
    return _img_cache[key].copy()


def rounded_bar(cv, w, h, frac, fill):
    cv.create_rectangle(0, 0, w, h, fill=TRACK, outline="")
    if frac > 0:
        cv.create_rectangle(0, 0, max(2, w * min(frac, 1)), h, fill=fill, outline="")


def _grab_foreground(w):
    u = ctypes.windll.user32
    hwnd = u.GetParent(w.winfo_id()) or w.winfo_id()
    fg = u.GetForegroundWindow()
    me = ctypes.windll.kernel32.GetCurrentThreadId()
    other = u.GetWindowThreadProcessId(fg, None) if fg else 0
    if other and other != me:
        u.AttachThreadInput(other, me, True)
    u.SetForegroundWindow(hwnd)
    if other and other != me:
        u.AttachThreadInput(other, me, False)
    w.focus_force()


def _dismiss_overflow():
    """Close the tray overflow panel (the ^ popup) if it is open, as native flyouts do."""
    u = ctypes.windll.user32
    h = u.FindWindowW("TopLevelWindowForOverflowXamlIsland", None)
    if h and (u.GetForegroundWindow() == h or u.IsWindowVisible(h)):
        if u.GetForegroundWindow() == h:
            u.keybd_event(0x1B, 0, 0, 0)
            u.keybd_event(0x1B, 0, 2, 0)
            time.sleep(0.15)


class _GTI(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint32), ("flags", ctypes.c_uint32),
                ("hwndActive", ctypes.c_void_p), ("hwndFocus", ctypes.c_void_p),
                ("hwndCapture", ctypes.c_void_p), ("hwndMenuOwner", ctypes.c_void_p),
                ("hwndMoveSize", ctypes.c_void_p), ("hwndCaret", ctypes.c_void_p),
                ("rcCaret", ctypes.c_int32 * 4)]


class Popup:
    W = 360

    def __init__(self, root, ctx_menu):
        self.root, self.win, self.hidden_at, self.ctx_menu = root, None, 0.0, ctx_menu
        self._shown_at = 0.0
        self.pinned = False
        self.view = state["tray"]

    def toggle(self):
        if self.win is not None:
            self.hide()
        elif time.time() - self.hidden_at > 0.35:
            self.show()

    def hide(self, force=True):
        w = self.win
        if w is None or (self.pinned and not force):
            return
        self.win = None  # state flips at once; the window fades out on its own
        self.hidden_at = time.time()
        self._anim(w, closing=True)

    def _anim(self, w, closing, step=0, steps=None):
        # Windows 11 flyout motion: a decelerating slide up with a fade in; a quick fade out on close
        steps = steps or (6 if closing else 15)
        try:
            k = (step + 1) / steps
            k = 1 - (1 - k) ** (3 if closing else 4)  # ease-out
            a = (1 - k) if closing else k
            off = int(10 * k) if closing else int(32 * (1 - k))
            w.attributes("-alpha", max(0.0, min(1.0, a)))
            w.geometry("+%d+%d" % (self.pos[0], self.pos[1] + off))
            if step + 1 < steps:
                w.after(16, lambda: self._anim(w, closing, step + 1, steps))
            elif closing:
                w.destroy()
        except tk.TclError:
            pass

    def show(self):
        _dismiss_overflow()
        apply_theme("system")
        w = tk.Toplevel(self.root)
        self.win = w
        w.overrideredirect(True)
        w.attributes("-topmost", True)
        w.attributes("-alpha", 0.0)
        w.configure(bg=PANEL)
        w.bind("<FocusOut>", lambda e: self.root.after(200, self._maybe_hide))
        w.bind("<Escape>", lambda e: self.hide(force=False))
        self.mount()
        w.update_idletasks()
        dwm_style(ctypes.windll.user32.GetParent(w.winfo_id()) or w.winfo_id())
        _grab_foreground(w)
        self._had_fg = False
        self._shown_at = time.time()
        self._was_down = bool(ctypes.windll.user32.GetAsyncKeyState(0x01) & 0x8000)
        self._anim(w, closing=False)
        self.root.after(40, self._watch_click)

    def _watch_click(self):
        """Close when focus leaves, a native menu opens, or a click lands outside. Pinned: never."""
        w = self.win
        if w is None:
            return
        try:
            if not self.pinned and not getattr(self, "menu_open", False) \
                    and time.time() - self._shown_at > 0.6 \
                    and time.time() > getattr(self, "_guard_until", 0.0) and self._should_close(w):
                self.hide()
                return
            u = ctypes.windll.user32
            self._was_down = bool(u.GetAsyncKeyState(0x01) & 0x8000) or bool(u.GetAsyncKeyState(0x02) & 0x8000)
        except tk.TclError:
            return
        except Exception:
            import traceback
            with open(os.path.join(APP_DIR, "quotabar.log"), "a") as lf:
                lf.write(traceback.format_exc() + "\n")
        self.root.after(30, self._watch_click)

    def _should_close(self, w):
        u = ctypes.windll.user32
        hwnd = u.GetParent(w.winfo_id()) or w.winfo_id()
        fg = u.GetForegroundWindow()
        if fg != hwnd:
            return True  # taskbar, tray, another app or a menu owns the foreground
        gi = _GTI()
        gi.cbSize = ctypes.sizeof(_GTI)
        tid = u.GetWindowThreadProcessId(fg, None)
        if tid and u.GetGUIThreadInfo(tid, ctypes.byref(gi)) and (gi.flags & 0x4):
            return True
        down = bool(u.GetAsyncKeyState(0x01) & 0x8000) or bool(u.GetAsyncKeyState(0x02) & 0x8000)
        if down and not self._was_down:
            pt = ctypes.wintypes.POINT()
            u.GetCursorPos(ctypes.byref(pt))
            rc = ctypes.wintypes.RECT()
            u.GetWindowRect(hwnd, ctypes.byref(rc))
            return not (rc.left <= pt.x <= rc.right and rc.top <= pt.y <= rc.bottom)
        return False

    def _maybe_hide(self):
        if self.win is not None and self.win.focus_displayof() is None and not getattr(self, "menu_open", False):
            self.hide(force=False)

    def _apply_size(self, h):
        w = self.win
        rect = ctypes.wintypes.RECT()
        ctypes.windll.user32.SystemParametersInfoW(48, 0, ctypes.byref(rect), 0)
        self.h = h
        self.pos = (rect.right - self.W - 12, rect.bottom - h - 12)
        w.geometry("%dx%d+%d+%d" % (self.W, h, self.pos[0], self.pos[1]))

    # The flyout is drawn on ONE canvas. Switching tab or refreshing data clears and redraws canvas items
    # in a single event-loop step; Tk paints a canvas through an off-screen buffer, so no half-built or
    # blank frame is ever shown (separate child widgets cannot be painted atomically on Windows).
    def _font(self, name):
        import tkinter.font as tkfont
        cache = self.__dict__.setdefault("_fonts", {})
        if name not in cache:
            fam, size, weight = {
                "9": (FONT, 9, "normal"), "10": (FONT, 10, "normal"), "10b": (FONT, 10, "bold"),
                "d22": (DISPLAY, 22, "normal"), "d18": (DISPLAY, 18, "normal"), "ic": (ICONFONT, 11, "normal"),
            }[name]
            cache[name] = tkfont.Font(family=fam, size=size, weight=weight)
        return cache[name]

    def _snapshot(self):
        with lock:
            enabled = [k for k, _n, _c in PROVIDERS if state["enabled"][k]]
            if self.view not in enabled and enabled:
                self.view = enabled[0]
            provs = {k: {"rows": list(p["rows"]), "error": p["error"], "plan": p["plan"],
                         "account": p["account"], "path": p["path"] or state["selected"][k]}
                     for k, p in state["providers"].items()}
            return state["updated"], provs

    def _draw(self, c, view, up, provs, total=None):
        """Draw one provider view on canvas c; returns the total height in pixels."""
        from PIL import ImageTk
        W, x0 = self.W, 20
        inner = W - 2 * x0
        f9, f10, f10b = self._font("9"), self._font("10"), self._font("10b")
        keep = self._img_keep

        def hand(tag, hov=None):
            """Hand cursor plus, when given, a Fluent hover background (a hidden canvas item) on hover."""
            def enter(_e):
                c.configure(cursor="hand2")
                if hov is not None:
                    c.itemconfigure(hov, state="normal")

            def leave(_e):
                c.configure(cursor="")
                if hov is not None:
                    c.itemconfigure(hov, state="hidden")
            c.tag_bind(tag, "<Enter>", enter)
            c.tag_bind(tag, "<Leave>", leave)

        # --- tabs
        y = 16
        keys = sorted(((k, n, col) for k, n, col in PROVIDERS if state["enabled"][k]),
                      key=lambda it: it[1].lower())  # tabs are alphabetical
        compact = len(keys) > 2
        rh = max(18, f10.metrics("linespace"))
        tabs = []
        for key, name, brand in keys:
            sel = key == view
            show_name = sel or not compact
            label = TAB_NAMES.get(key, name) if show_name else ""
            pct = ""  # one percentage per view: the big figure in the body; tabs carry logo/name only
            tabs.append([key, brand, sel, label, pct])

        def widths(drop):
            out = []
            for key, brand, sel, label, pct in tabs:
                nm = (f10b if sel else f10).measure(label) + 6 if label else 0
                pc = 0 if (drop and not sel) else f9.measure(pct)
                out.append(18 + (nm and nm) + pc)
            return out
        gap = 12 if compact else 18
        drop = sum(widths(False)) + gap * (len(tabs) - 1) > inner
        ws = widths(drop)
        x = x0
        for (key, brand, sel, label, pct), bw in zip(tabs, ws):
            if x > x0 and x + bw > x0 + inner:  # wrap: many providers enabled
                x = x0
                y += rh + 14
            tag = "tab_" + key
            c.create_rectangle(x - 6, y - 4, x + bw + 6, y + rh + 10, fill=PANEL, outline="", tags=(tag,))
            himg = ImageTk.PhotoImage(rr_image(int(bw) + 12, rh + 14, 6, HOVER))
            keep.append(himg)
            hov = c.create_image(x - 6, y - 4, image=himg, anchor="nw", state="hidden", tags=(tag,))
            logo = ImageTk.PhotoImage(provider_logo(key, 18))
            keep.append(logo)
            c.create_image(x, y + rh / 2, image=logo, anchor="w", tags=(tag,))
            tx = x + 18
            if label:
                c.create_text(tx + 6, y + rh / 2, text=label, anchor="w", fill=FG if sel else SEC,
                              font=f10b if sel else f10, tags=(tag,))
                tx += 6 + (f10b if sel else f10).measure(label)
            if pct and not (drop and not sel):
                c.create_text(tx, y + rh / 2 + 1, text=pct, anchor="w", fill=SEC if sel else MUTED,
                              font=f9, tags=(tag,))
            if sel:  # Fluent selection indicator: a short rounded accent bar
                uimg = ImageTk.PhotoImage(rr_image(max(16, int(bw)), 3, 1, SYS_ACCENT))
                keep.append(uimg)
                c.create_image(x, y + rh + 5, image=uimg, anchor="nw")
            c.tag_bind(tag, "<Button-1>", lambda e, k=key: self.set_view(k))
            hand(tag, hov)
            x += bw + gap
        color = SYS_ACCENT  # bars follow the Windows accent colour, as native Fluent progress bars do
        y += rh + 7

        # --- account row
        p = provs[view]
        y += 7
        ah = f9.metrics("linespace")
        c.create_text(x0, y, text=shorten(account_label(view, p["path"])) + "  \u25be", anchor="nw", fill=SEC,
                      font=f9, tags=("acct",))
        c.tag_bind("acct", "<Button-1>", lambda e, k=view: self.open_account_menu(e, k))
        hand("acct")
        if p["plan"]:
            c.create_text(W - x0, y, text=p["plan"], anchor="ne", fill=MUTED, font=f9)
        y += ah

        # --- usage rows
        def rtl(items, yy, font):
            """Right-aligned texts laid out from the right edge: items = [(text, fill)] rightmost first."""
            xr = W - x0
            for text, fill in items:
                if text:
                    c.create_text(xr, yy, text=text, anchor="ne", fill=fill, font=font)
                    xr -= font.measure(text) + 8
        for i, r in enumerate(p["rows"]):
            primary = i == 0
            lab = t(r["label"][1]) if r["used"] is None and isinstance(r["label"], tuple) else row_label(r)
            if r["used"] is None:
                y += 24 if primary else 12
                vf = self._font("d18") if primary else f10
                c.create_text(x0, y + (vf.metrics("linespace") - f9.metrics("linespace")) / 2, text=lab, anchor="nw",
                              fill=SEC, font=f9)
                c.create_text(W - x0, y, text=r.get("value", ""), anchor="ne", fill=FG, font=vf)
                y += vf.metrics("linespace")
                if r.get("detail"):
                    y += 2
                    c.create_text(x0, y, text=r["detail"], anchor="nw", fill=MUTED, font=f9)
                    y += f9.metrics("linespace")
                continue
            pace = r["pace"]
            fill = FILL_BAD if r["used"] >= 90 else color
            left_txt, right_txt = pace_text(pace)
            dcol = STAGE_TEXT[pace["stage"]] if pace else SEC
            local = r["resets_at"].astimezone() if r["resets_at"] else None
            zi = t("days_short")[local.weekday()] if local else ""
            when = "%s %s" % (zi, local.strftime("%H:%M")) if local else ""
            y += 24 if primary else 16
            c.create_text(x0, y, text=lab, anchor="nw", fill=SEC, font=f9)
            if primary:
                resets = t("resets_in", fmt_td(r["left"])) if r["left"] is not None else ""
                rtl([(r.get("value", ""), MUTED), (resets, MUTED)], y, f9)
                y += f9.metrics("linespace") + 4
                big = self._font("d22")
                c.create_text(x0, y, text="%.0f%%" % r["used"], anchor="nw", fill=FG, font=big)
                if left_txt:
                    c.create_text(W - x0, y + 10, text=left_txt, anchor="ne", fill=dcol, font=f10)
                y += big.metrics("linespace") + 8
                bar_h = 8
            else:
                rtl([(r.get("value", ""), MUTED), ("%.0f%%" % r["used"], FG)], y, f10 if not r.get("value") else f9)
                y += f10.metrics("linespace") + 8
                bar_h = 4
            bimg = ImageTk.PhotoImage(pill_image(inner, bar_h, TRACK, fill, min(r["used"], 100) / 100))
            keep.append(bimg)
            c.create_image(x0, y + 4, image=bimg, anchor="nw")
            if pace:
                mx = x0 + min(max(inner * pace["expected"] / 100, 1), inner - 1)
                c.create_line(mx, y, mx, y + bar_h + 8, fill=FG, width=2)
            y += bar_h + 8 + 4
            if primary:
                if right_txt:
                    c.create_text(x0, y, text=right_txt, anchor="nw", fill=MUTED, font=f9)
                if pace:
                    c.create_text(W - x0, y, text=t("expected", round(pace["expected"])), anchor="ne",
                                  fill=MUTED, font=f9)
            else:
                if left_txt:
                    c.create_text(x0, y, text=left_txt, anchor="nw", fill=dcol, font=f9)
                if r["left"] is not None:
                    c.create_text(W - x0, y, text=t("resets_at", when), anchor="ne", fill=MUTED, font=f9)
            y += f9.metrics("linespace")
        if not p["rows"] and not p["error"]:
            c.create_text(x0, y + 20, text=t("no_data"), anchor="nw", fill=MUTED, font=f9)
            y += 20 + f9.metrics("linespace")
        if p["error"]:
            item = c.create_text(x0, y + 16, text=error_text(p["error"]), anchor="nw", fill=WARN, font=f9,
                                 width=inner)
            y = c.bbox(item)[3]
        y += 20

        # --- footer (pinned to the bottom when a fixed window height is given)
        icon = self._font("ic")
        foot_h = 1 + 12 + max(f9.metrics("linespace"), icon.metrics("linespace")) + 12
        if total:
            y = max(y, total - foot_h)
        c.create_rectangle(0, y, W, y + 1, fill=BORDER, outline="")
        y += 1 + 12
        c.create_text(x0, y, text=t("updated", up.strftime("%H:%M") if up else "--:--"), anchor="nw", fill=MUTED,
                      font=f9)
        iw, ih = icon.measure("\ue713"), icon.metrics("linespace")
        btn_w, btn_h = iw + 14, ih + 8
        himg = ImageTk.PhotoImage(rr_image(btn_w, btn_h, 4, HOVER))
        keep.append(himg)
        hovers = {}
        for tag, cx in (("gear", W - x0 - iw / 2), ("refresh", W - x0 - iw - 16 - iw / 2)):
            hovers[tag] = c.create_image(cx, y - 2 + ih / 2, image=himg, anchor="center", state="hidden",
                                         tags=(tag,))
        c.create_text(W - x0, y - 2, text="\ue713", anchor="ne", fill=SEC, font=icon, tags=("gear",))
        c.create_text(W - x0 - iw - 16, y - 2, text="\ue72c", anchor="ne", fill=SEC, font=icon,
                      tags=("refresh",))
        c.tag_bind("gear", "<Button-1>", self.open_menu)
        c.tag_bind("refresh", "<Button-1>", lambda e: threading.Thread(target=do_refresh, daemon=True).start())
        hand("gear", hovers["gear"])
        hand("refresh", hovers["refresh"])
        return y + max(f9.metrics("linespace"), icon.metrics("linespace")) + 12

    def _measure(self, up, provs):
        scratch = tk.Canvas(self.win, width=self.W, height=10)
        try:
            return max((self._draw(scratch, k, up, provs) for k, _n, _c in PROVIDERS if state["enabled"][k]),
                       default=200)
        finally:
            scratch.destroy()

    def mount(self):
        self._img_keep = []
        up, provs = self._snapshot()
        h = self._measure(up, provs)
        self.canvas = tk.Canvas(self.win, width=self.W, height=h, bg=PANEL, highlightthickness=0, bd=0)
        self.canvas.pack(fill="both", expand=True)
        self._apply_size(h)
        self._paint()

    def _paint(self):
        up, provs = self._snapshot()
        self._img_keep = []
        c = self.canvas
        c.delete("all")
        c.configure(cursor="")
        self._draw(c, self.view, up, provs, total=getattr(self, "h", None))

    def redraw(self):
        """Data, language or account changed: recompute the (stable) height and repaint the canvas."""
        if self.win is None or getattr(self, "canvas", None) is None:
            return
        self._guard_until = time.time() + 0.5
        try:
            up, provs = self._snapshot()
            self._img_keep = []
            h = self._measure(up, provs)
            if h != getattr(self, "h", None):
                self.canvas.configure(height=h)
                self._apply_size(h)
            self._paint()
        except tk.TclError:
            return

    def set_view(self, key):
        if self.win is not None and self.view != key:
            self.view = key
            self._guard_until = time.time() + 0.5
            try:
                self._paint()
            except tk.TclError:
                pass

    def toggle_pin(self, event=None):
        self.pinned = not self.pinned
        self._had_fg = False
        self.redraw()

    def open_menu(self, event):
        self.menu_open = True
        fill_ctx(self.ctx_menu)
        try:
            self.ctx_menu.tk_popup(event.x_root, event.y_root - 70)
        finally:
            self.ctx_menu.grab_release()
            self.menu_open = False

    def open_account_menu(self, event, key):
        if key in LOCAL_PROVIDERS:
            return
        self.menu_open = True
        menu = tk.Menu(self.win, tearoff=0)
        if key in API_PROVIDERS:
            menu.add_command(label="    " + t("menu.set_key"), command=lambda k=key: prompt_api_key(k))
            menu.add_command(label="    " + t("menu.remove_key"), command=lambda k=key: remove_api_key(k))
            try:
                menu.tk_popup(event.x_root, event.y_root + 6)
            finally:
                menu.grab_release()
                self.menu_open = False
            return
        with lock:
            paths = list(state["accounts"][key])
            selected = state["selected"][key]
        for path in paths:
            menu.add_command(label=("● " if path == selected else "    ") + shorten(account_label(key, path)),
                             command=lambda p=path, k=key: select_account(k, p))
        menu.add_separator()
        menu.add_command(label="    " + t("menu.add_account"), command=lambda k=key: add_account(k))
        if len(paths) > 1:
            menu.add_command(label="    " + t("menu.remove_account"), command=lambda k=key: remove_account(k))
        try:
            menu.tk_popup(event.x_root, event.y_root + 6)
        finally:
            menu.grab_release()
            self.menu_open = False

# ---------------- autostart / tray ----------------
def autostart_cmd():
    if getattr(sys, "frozen", False):
        return '"%s"' % sys.executable
    exe = sys.executable.replace("python.exe", "pythonw.exe")
    return '"%s" "%s"' % (exe, os.path.abspath(__file__))


def autostart_on():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, APP_NAME)
            return True
    except OSError:
        return False


def toggle_autostart(*_):
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if autostart_on():
            winreg.DeleteValue(k, APP_NAME)
        else:
            winreg.SetValueEx(k, APP_NAME, 0, winreg.REG_SZ, autostart_cmd())
    refresh_menu()


icon_ref = {}
popup_ref = {}
setup_ref = {}


def do_refresh():
    refresh()
    ic = icon_ref.get("icon")
    if ic:
        ic.icon = make_icon()
        ic.title = tooltip()
    ui_queue.put("redraw")


def refresh_menu():
    ic = icon_ref.get("icon")
    if ic:
        try:
            ic.update_menu()
        except Exception:
            pass


def set_tray(key):
    """Pick the provider whose percent drives the tray digits (persisted)."""
    if key not in state["providers"] or not state["enabled"][key]:
        return
    state["tray"] = key
    save_settings()
    ic = icon_ref.get("icon")
    if ic:
        ic.icon = make_icon()
        ic.title = tooltip()
    refresh_menu()
    p = popup_ref.get("popup")
    if p:
        p.view = key
        ui_queue.put("redraw")


def set_lang(lang):
    if lang not in LANGS:
        return
    state["lang"] = lang
    save_settings()
    ic = icon_ref.get("icon")
    if ic:
        ic.icon = make_icon()
        ic.title = tooltip()
    refresh_menu()
    ui_queue.put("redraw")


def shorten(s, n=38):
    return s if len(s) <= n else s[:n - 1] + "…"


def account_label(key, path):
    if key in LOCAL_PROVIDERS:
        return t("label_ollama") if key == "ollama" else t("label_local")
    if key in API_PROVIDERS:
        p = state["providers"][key]
        if key == "github-copilot" and p["account"]:
            return p["account"]
        try:
            return t("key_label", get_api_key(key)[-4:])
        except Exception:
            return t("key_none")
    if not path:
        return ""
    p = state["providers"][key]
    if p["path"] == path and p["account"]:
        return p["account"]
    email = state["labels"][key].get(path)
    if email:
        return email
    home = os.path.expanduser("~")
    return path.replace(home, "~", 1) if path.startswith(home) else path


def reset_provider(key, path):
    p = state["providers"][key]
    p.update({"rows": [], "plan": "", "account": "", "error": None, "path": path})


def select_account(key, path):
    if path not in state["accounts"][key]:
        return
    with lock:
        state["selected"][key] = path
        reset_provider(key, path)
    save_settings()
    threading.Thread(target=do_refresh, daemon=True).start()
    ui_queue.put("redraw")


def add_account(key):
    pop = popup_ref.get("popup")
    if pop:
        pop.hide()
    launch_provider_login(key, add_account=True)


def remove_account(key):
    with lock:
        paths = state["accounts"][key]
        if len(paths) <= 1:
            return
        path = state["selected"][key]
        paths.remove(path)
        state["labels"][key].pop(path, None)
        state["selected"][key] = paths[0]
        reset_provider(key, paths[0])
    save_settings()
    threading.Thread(target=do_refresh, daemon=True).start()
    ui_queue.put("redraw")


def connect_local(key, var=None):
    """Providers that sign in locally (Cursor app, Ollama server): enable and check right away."""
    state["enabled"][key] = True
    if var is not None:
        var.set(True)
    save_settings()
    ui_queue.put(("status", t("setup.connecting")))
    threading.Thread(target=do_refresh, daemon=True).start()
    ui_queue.put("redraw")


def fluent_theme(root):
    """Apply the Sun Valley (Windows 11 Fluent) ttk theme in the app's light/dark mode; returns its bg."""
    apply_theme("apps")
    try:
        import sv_ttk
        sv_ttk.set_theme("light" if THEME_LIGHT else "dark", root)
    except Exception:
        pass
    return "#fafafa" if THEME_LIGHT else "#1c1c1c"


def fluent_window(win, bg):
    """Dark/light title bar, rounded corners and theme background for one of our dialogs."""
    win.configure(bg=bg)
    try:
        win.update_idletasks()
        dwm_style(ctypes.windll.user32.GetParent(win.winfo_id()) or win.winfo_id(), border=False)
    except Exception:
        pass


def _ttk_card(parent, **kw):
    from tkinter import ttk
    try:
        return ttk.Frame(parent, style="Card.TFrame", **kw)
    except tk.TclError:
        return ttk.Frame(parent, **kw)


def ask_api_key(parent, name):
    """Modal Fluent dialog asking for an API key; returns the text or None."""
    from tkinter import ttk
    bg = fluent_theme(parent)
    win = tk.Toplevel(parent)
    win.title(t("setup.key_title", name))
    win.resizable(False, False)
    win.attributes("-topmost", True)
    fluent_window(win, bg)
    body = ttk.Frame(win, padding=(24, 20))
    body.pack(fill="both", expand=True)
    ttk.Label(body, text=t("setup.key_title", name), font=(DISPLAY, 15)).pack(anchor="w")
    ttk.Label(body, text=t("setup.key_prompt", name), foreground=SEC, wraplength=380,
              justify="left").pack(anchor="w", pady=(6, 12))
    entry = ttk.Entry(body, show="\u2022", width=48)
    entry.pack(fill="x")
    result = {"v": None}

    def ok(_e=None):
        result["v"] = entry.get().strip() or None
        win.destroy()
    row = ttk.Frame(body)
    row.pack(fill="x", pady=(16, 0))
    try:
        ttk.Button(row, text=t("setup.done"), style="Accent.TButton", command=ok).pack(side="right")
    except tk.TclError:
        ttk.Button(row, text=t("setup.done"), command=ok).pack(side="right")
    ttk.Button(row, text=t("setup.cancel"), command=win.destroy).pack(side="right", padx=(0, 8))
    win.bind("<Return>", ok)
    win.bind("<Escape>", lambda _e: win.destroy())
    win.update_idletasks()
    sw, sh = win.winfo_screenwidth(), win.winfo_screenheight()
    win.geometry("+%d+%d" % ((sw - win.winfo_reqwidth()) // 2, (sh - win.winfo_reqheight()) // 3))
    win.grab_set()
    entry.focus_force()
    win.wait_window()
    return result["v"]


def prompt_api_key(key, parent=None):
    name = next(n for k, n, _c in PROVIDERS if k == key)
    parent = parent or popup_ref["popup"].root
    value = ask_api_key(parent, name)
    if value is None or not value.strip():
        return
    set_api_key(key, value)
    state["enabled"][key] = True
    save_settings()
    ui_queue.put(("status", t("setup.key_saved")))
    threading.Thread(target=do_refresh, daemon=True).start()
    ui_queue.put("redraw")


def remove_api_key(key):
    set_api_key(key, "")
    threading.Thread(target=do_refresh, daemon=True).start()
    ui_queue.put("redraw")


def show_provider_settings(root, initial=False):
    """First-run provider setup and the reusable provider/language settings dialog (Windows 11 style)."""
    from PIL import ImageTk
    from tkinter import ttk
    bg = fluent_theme(root)
    win = tk.Toplevel(root)
    win.title(t("setup.title"))
    win.resizable(False, False)
    win.attributes("-topmost", True)
    fluent_window(win, bg)
    win.grab_set()

    def accent_button(parent, **kw):
        try:
            return ttk.Button(parent, style="Accent.TButton", **kw)
        except tk.TclError:
            return ttk.Button(parent, **kw)

    body = ttk.Frame(win, padding=(28, 22))
    body.pack(fill="both", expand=True)
    ttk.Label(body, text=t("setup.heading"), font=(DISPLAY, 18)).pack(anchor="w")
    ttk.Label(body, text=t("setup.description"), foreground=SEC, wraplength=600,
              justify="left").pack(anchor="w", pady=(4, 16))
    ttk.Label(body, text=t("setup.providers"), font=(FONT, 10, "bold")).pack(anchor="w", pady=(0, 8))
    vars_by_key = {}
    win._provider_images = []
    grid = ttk.Frame(body)
    grid.pack(fill="x")
    # enabled providers first, then the rest; each group alphabetical (order fixed when the dialog opens)
    live = sorted((item for item in PROVIDER_CATALOG if item[4]),
                  key=lambda it: (not state["enabled"][it[0]], it[1].lower()))
    for i, (key, name, _logo, _color, _supported) in enumerate(live):
        card = _ttk_card(grid, padding=(10, 6))
        card.grid(row=i // 2, column=i % 2, sticky="ew", padx=(0 if i % 2 == 0 else 8, 0), pady=(0, 8))
        var = tk.BooleanVar(value=state["enabled"][key])
        vars_by_key[key] = var
        logo = ImageTk.PhotoImage(provider_logo(key, 20))
        win._provider_images.append(logo)
        ttk.Label(card, image=logo).pack(side="left", padx=(0, 8))
        try:
            ttk.Checkbutton(card, text=name, variable=var, style="Switch.TCheckbutton").pack(side="left")
        except tk.TclError:
            ttk.Checkbutton(card, text=name, variable=var).pack(side="left")
        if key in API_PROVIDERS:
            button_text, action = t("setup.set_key"), (lambda k=key, w=win, v=var: (v.set(True), prompt_api_key(k, w)))
        elif key in LOCAL_PROVIDERS:
            button_text, action = t("setup.connect"), (lambda k=key, v=var: connect_local(k, v))
        else:
            button_text = t("setup.signin_claude") if key == "claude" else t("setup.signin_codex")
            action = (lambda k=key: launch_provider_login(k))
        ttk.Button(card, text=button_text, command=action).pack(side="right", padx=(10, 0))
    grid.grid_columnconfigure(0, weight=1, uniform="col")
    grid.grid_columnconfigure(1, weight=1, uniform="col")

    planned = [item for item in PROVIDER_CATALOG if not item[4]]
    ttk.Label(body, text=t("setup.coming_soon", len(planned)), foreground=MUTED,
              font=(FONT, 9, "bold")).pack(anchor="w", pady=(10, 2))
    ttk.Label(body, text=t("setup.coming_soon_note"), foreground=MUTED, font=(FONT, 8),
              wraplength=600, justify="left").pack(anchor="w", pady=(0, 6))
    catalog_grid = ttk.Frame(body)
    catalog_grid.pack(fill="x")
    for i, (key, name, _logo, _color, _supported) in enumerate(planned):
        card = _ttk_card(catalog_grid, padding=(10, 6))
        card.grid(row=i // 4, column=i % 4, sticky="ew", padx=(0 if i % 4 == 0 else 6, 0), pady=(0, 6))
        logo = ImageTk.PhotoImage(provider_logo(key, 18))
        win._provider_images.append(logo)
        ttk.Label(card, image=logo).pack(side="left", padx=(0, 6))
        ttk.Label(card, text=name, foreground=MUTED, font=(FONT, 8)).pack(side="left")
    for column in range(4):
        catalog_grid.grid_columnconfigure(column, weight=1, uniform="cc")

    ttk.Label(body, text=t("setup.language"), font=(FONT, 10, "bold")).pack(anchor="w", pady=(12, 4))
    lang_var = tk.StringVar(value=state["lang"])
    lang_row = ttk.Frame(body)
    lang_row.pack(anchor="w")
    for code, title in (("en", "English"), ("ro", "Rom\u00e2n\u0103")):
        ttk.Radiobutton(lang_row, text=title, variable=lang_var, value=code).pack(side="left", padx=(0, 16))

    ttk.Label(body, text=t("setup.initial_note"), foreground=MUTED, font=(FONT, 8),
              wraplength=600, justify="left").pack(anchor="w", pady=(12, 0))
    status = ttk.Label(body, text="", foreground=WARN, wraplength=600, justify="left")
    status.pack(anchor="w", pady=(8, 0))
    setup_ref["status"] = status

    def apply(close=False):
        if not any(v.get() for v in vars_by_key.values()):
            status.configure(text=t("setup.enable_one"))
            return
        for key, var in vars_by_key.items():
            state["enabled"][key] = bool(var.get())
            if not var.get():
                reset_provider(key, state["selected"][key])
        if not state["enabled"].get(state["tray"]):
            state["tray"] = next(k for k in state["providers"] if state["enabled"][k])
        state["lang"] = lang_var.get() if lang_var.get() in LANGS else "en"
        if initial or state.get("setup_complete"):
            state["setup_complete"] = True
        save_settings()
        threading.Thread(target=do_refresh, daemon=True).start()
        p = popup_ref.get("popup")
        if p:
            if not state["enabled"].get(p.view):
                p.view = next(k for k in state["providers"] if state["enabled"][k])
            ui_queue.put("redraw")
        refresh_menu()
        if close:
            setup_ref.pop("status", None)
            win.destroy()
        else:
            status.configure(text=t("setup.checking"))

    def close_dialog():
        if initial and not state.get("setup_complete"):
            state["setup_complete"] = True
            save_settings()
        win.grab_release()
        win.destroy()
        setup_ref.pop("status", None)

    actions = ttk.Frame(body)
    actions.pack(fill="x", pady=(18, 0))
    ttk.Button(actions, text=t("setup.refresh"), command=lambda: apply(False)).pack(side="left")
    accent_button(actions, text=t("setup.done"), command=lambda: apply(True)).pack(side="right")
    if not initial:
        ttk.Button(actions, text=t("setup.cancel"), command=close_dialog).pack(side="right", padx=(0, 8))
    win.protocol("WM_DELETE_WINDOW", close_dialog)
    win.update_idletasks()
    sw, sh = win.winfo_screenwidth(), win.winfo_screenheight()
    ww, wh = win.winfo_reqwidth(), win.winfo_reqheight()
    win.geometry("%dx%d+%d+%d" % (ww, wh, (sw - ww) // 2, (sh - wh) // 2))
    win.lift()
    return win


def launch_provider_login(key, add_account=False):
    """Start provider CLI login; additional accounts get isolated CLI credential homes."""
    exe, args = (("claude", ["auth", "login", "--claudeai"]) if key == "claude"
                 else ("codex", ["login"]))
    if not shutil.which(exe):
        item = ("notice", t("setup.cli_missing", exe)) if add_account else ("status", t("setup.cli_missing", exe))
        ui_queue.put(item)
        return
    try:
        credential_home = None
        if add_account:
            credential_home = new_account_home(key)
        env = os.environ.copy()
        if add_account:
            env["CLAUDE_CONFIG_DIR" if key == "claude" else "CODEX_HOME"] = credential_home
        command = subprocess.list2cmdline([exe] + args)
        process = subprocess.Popen(command, shell=True, env=env,
                                   creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0))
        item = ("notice", t("setup.launching")) if add_account else ("status", t("setup.launching"))
        ui_queue.put(item)

        if add_account:
            path = account_path_for_home(key, credential_home)

            def finish_login():
                process.wait()
                try:
                    if key == "claude":
                        creds = load_creds(path).get("claudeAiOauth", {})
                        valid = bool(creds.get("accessToken"))
                    else:
                        auth = load_creds(path)
                        valid = bool((auth.get("tokens") or {}).get("access_token"))
                except Exception:
                    valid = False
                if not valid:
                    try:
                        os.rmdir(credential_home)  # only remove the empty folder we created
                    except OSError:
                        pass
                    ui_queue.put(("notice", t("setup.login_cancelled")))
                    return
                with lock:
                    if path not in state["accounts"][key]:
                        state["accounts"][key].append(path)
                select_account(key, path)
                ui_queue.put(("notice", t("setup.account_added", account_label(key, path))))

            threading.Thread(target=finish_login, daemon=True).start()
    except Exception as e:
        item = ("notice", t("err_conn", type(e).__name__)) if add_account else ("status", t("err_conn", type(e).__name__))
        ui_queue.put(item)


def poll_loop():
    while True:
        try:
            do_refresh()
        except Exception:
            pass
        time.sleep(POLL_SECONDS)


def _tray_key():
    """Registry subkey name of our icon in Windows' notification-area settings."""
    base = r"Control Panel\NotifyIconSettings"
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, base) as k:
            for i in range(winreg.QueryInfoKey(k)[0]):
                name = winreg.EnumKey(k, i)
                with winreg.OpenKey(k, name) as sk:
                    try:
                        if winreg.QueryValueEx(sk, "InitialTooltip")[0] == "QuotaBar":
                            return base + "\\" + name
                    except OSError:
                        pass
    except OSError:
        pass
    return None


def tray_pinned():
    key = _tray_key()
    if not key:
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as sk:
            return bool(winreg.QueryValueEx(sk, "IsPromoted")[0])
    except OSError:
        return False


def toggle_tray_pin():
    key = _tray_key()
    if key:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key, 0, winreg.KEY_SET_VALUE) as sk:
            winreg.SetValueEx(sk, "IsPromoted", 0, winreg.REG_DWORD, 0 if tray_pinned() else 1)
    refresh_menu()


def promote_tray_icon():
    """Show the icon on the taskbar itself, not in the ^ overflow (only if the user never chose)."""
    base = r"Control Panel\NotifyIconSettings"
    for _ in range(10):
        time.sleep(2)
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, base) as k:
                for i in range(winreg.QueryInfoKey(k)[0]):
                    name = winreg.EnumKey(k, i)
                    with winreg.OpenKey(k, name, 0, winreg.KEY_READ | winreg.KEY_SET_VALUE) as sk:
                        try:
                            tip = winreg.QueryValueEx(sk, "InitialTooltip")[0]
                        except OSError:
                            continue
                        if tip != "QuotaBar":
                            continue
                        try:
                            winreg.QueryValueEx(sk, "IsPromoted")
                        except OSError:
                            winreg.SetValueEx(sk, "IsPromoted", 0, winreg.REG_DWORD, 1)
                        return
        except OSError:
            pass


def mt(key, *args):
    """pystray menu text callable, so a language switch updates an already built menu."""
    return lambda _item: t(key, *args)


def fill_ctx(ctx):
    """Gear menu, built from native check and radio items so Windows draws the real indicators."""
    ctx.delete(0, "end")
    keep = ctx._keep = []  # Tk variables must outlive this call

    def check(label, value, command):
        v = tk.BooleanVar(value=value)
        keep.append(v)
        ctx.add_checkbutton(label=label, variable=v, onvalue=True, offvalue=False, command=command)
    check(t("menu.pin"), tray_pinned(), toggle_tray_pin)
    check(t("menu.autostart"), autostart_on(), toggle_autostart)
    ctx.add_separator()
    tv = tk.StringVar(value=state["tray"])
    keep.append(tv)
    for key, name, _c in sorted(PROVIDERS, key=lambda it: it[1].lower()):
        if not state["enabled"][key]:
            continue  # only enabled (connected) providers can drive the tray
        ctx.add_radiobutton(label=t("menu.tray", name), variable=tv, value=key,
                            command=lambda k=key: set_tray(k))
    ctx.add_separator()
    lang = tk.Menu(ctx, tearoff=0)
    lv = tk.StringVar(value=state["lang"])
    keep.append(lv)
    lang.add_radiobutton(label="Română", variable=lv, value="ro", command=lambda: set_lang("ro"))
    lang.add_radiobutton(label="English", variable=lv, value="en", command=lambda: set_lang("en"))
    ctx.add_cascade(label=t("menu.lang"), menu=lang)
    ctx.add_command(label=t("menu.providers"), command=lambda: ui_queue.put("settings"))
    ctx.add_separator()
    ctx.add_command(label=t("menu.quit"), command=lambda: ui_queue.put("quit"))


def main():
    migrate_autostart()
    if "--once" in sys.argv:
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
        refresh()
        for key, name, _c in PROVIDERS:
            p = state["providers"][key]
            print("[%s%s]" % (name, " · " + p["plan"] if p["plan"] else ""))
            for r in p["rows"]:
                if r["used"] is None:
                    print(" ", row_label(r), r.get("value", ""), r.get("detail", ""))
                else:
                    print(" ", row_label(r), "%.0f%%" % r["used"], r["pace"], pace_text(r["pace"]))
            print(" ", error_text(p["error"]) or "ok")
        return
    enable_themed_menus()
    shot = "--shot" in sys.argv
    if not shot:
        ctypes.windll.kernel32.CreateMutexW(None, False, "QuotaBarSingleton")
        if ctypes.windll.kernel32.GetLastError() == 183:
            return
    root = tk.Tk()
    root.withdraw()
    ctx = tk.Menu(root, tearoff=0)
    fill_ctx(ctx)
    popup = Popup(root, ctx)
    popup_ref["popup"] = popup
    if shot:
        popup.pinned = True  # dev aid: never auto-close while the screenshot is taken
        refresh()
        if "--view" in sys.argv:  # dev aid: render a specific provider tab
            popup.view = sys.argv[sys.argv.index("--view") + 1]
        popup.show()
        out = sys.argv[sys.argv.index("--shot") + 1]

        def grab():
            from PIL import ImageGrab
            w = popup.win
            x, y, wd, ht = w.winfo_rootx(), w.winfo_rooty(), w.winfo_width(), w.winfo_height()
            ImageGrab.grab(bbox=(x - 6, y - 6, x + wd + 6, y + ht + 60), all_screens=True).save(out)
            root.destroy()
        root.after(1500, grab)
        root.mainloop()
        return

    def tray_action(k):  # pystray accepts only plain (icon, item) callables, so no default-arg lambdas
        return lambda i, _: set_tray(k)

    def tray_checked(k):
        return lambda _: state["tray"] == k

    def tray_items():
        yield pystray.MenuItem(mt("menu.open"), lambda i, _: ui_queue.put("toggle"), default=True, visible=False)
        yield pystray.MenuItem(mt("menu.refresh"),
                               lambda i, _: threading.Thread(target=do_refresh, daemon=True).start())
        yield pystray.Menu.SEPARATOR
        for key, name, _c in sorted(PROVIDERS, key=lambda it: it[1].lower()):
            if state["enabled"][key]:  # only connected providers can drive the tray number
                yield pystray.MenuItem(mt("menu.tray", name), tray_action(key), radio=True,
                                       checked=tray_checked(key))
        yield pystray.Menu.SEPARATOR
        yield pystray.MenuItem(mt("menu.pin"), lambda i, _: toggle_tray_pin(), checked=lambda _: tray_pinned())
        yield pystray.MenuItem(mt("menu.autostart"), lambda i, _: toggle_autostart(),
                               checked=lambda _: autostart_on())
        yield pystray.MenuItem(mt("menu.lang"), pystray.Menu(
            pystray.MenuItem("Română", lambda i, _: set_lang("ro"), radio=True,
                             checked=lambda _: state["lang"] == "ro"),
            pystray.MenuItem("English", lambda i, _: set_lang("en"), radio=True,
                             checked=lambda _: state["lang"] == "en"),
        ))
        yield pystray.MenuItem(mt("menu.providers"), lambda i, _: ui_queue.put("settings"))
        yield pystray.Menu.SEPARATOR
        yield pystray.MenuItem(mt("menu.quit"), lambda i, _: (i.stop(), ui_queue.put("quit")))
    menu = pystray.Menu(tray_items)
    icon = pystray.Icon(APP_NAME, make_icon(), "QuotaBar", menu)
    icon_ref["icon"] = icon
    icon.run_detached()
    threading.Thread(target=poll_loop, daemon=True).start()
    threading.Thread(target=promote_tray_icon, daemon=True).start()

    def pump():
        try:
            while True:
                m = ui_queue.get_nowait()
                if m == "toggle":
                    popup.toggle()
                elif m == "redraw":
                    popup.redraw()
                elif m == "settings":
                    show_provider_settings(root, initial=False)
                elif isinstance(m, tuple) and m[0] == "status":
                    label = setup_ref.get("status")
                    if label:
                        try:
                            label.configure(text=m[1])
                        except tk.TclError:
                            pass
                elif isinstance(m, tuple) and m[0] == "notice":
                    from tkinter import messagebox
                    messagebox.showinfo(t("menu.providers"), m[1], parent=root)
                elif m == "quit":
                    icon.stop()
                    root.destroy()
                    return
        except queue.Empty:
            pass
        root.after(150, pump)

    pump()
    if not state.get("setup_complete"):
        root.after(500, lambda: show_provider_settings(root, initial=True))
    root.mainloop()


if __name__ == "__main__":
    main()
