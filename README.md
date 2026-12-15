# QuotaBar

QuotaBar shows your AI usage quotas (Claude, ChatGPT, GitHub Copilot, OpenRouter and more) in the Windows system tray or the macOS menu bar. Click it to see each provider's usage, plan and when it resets.

> Formerly **ClaudeBar**. The first run moves your old settings, saved accounts and start-with-Windows entry to QuotaBar automatically; the old folder is left in place as a backup.

![Claude usage in English](assets/screenshot.png)

![ChatGPT usage in English](assets/screenshot-chatgpt.png)

![First-run provider catalogue](assets/provider-catalog.png)

## Platforms

| Platform | Status | Download |
|---|---|---|
| Windows 10/11 | Stable, tested on a real PC | `QuotaBar-Setup-<version>.exe` from [Releases](../../releases) |
| macOS 12+ (Apple silicon, M1 and newer) | **Experimental**: built and smoke-tested in CI, not yet confirmed on a real Mac | `QuotaBar-macOS-arm64.zip` from [Releases](../../releases) |

Both builds share the same core (`quotabar.py`) for polling, parsing and credentials; only the tray/menu-bar front end differs. Screenshots above are the Windows flyout. The macOS version is a native menu-bar item with a dropdown menu.

## Features

- Claude session and weekly usage, including Sonnet and Opus weekly windows when available.
- ChatGPT session and weekly usage, with labels derived from the API's window duration.
- Subscription labels such as Claude Max 5x and ChatGPT Plus.
- A 16-provider catalogue with brand marks. Twelve can be connected; the other four (Windsurf, Perplexity, Microsoft Copilot, Amazon Q) are marked **Coming soon** because they have no public usage API.
- **GitHub Copilot**: Chat, Completions and premium-request quota with the monthly reset. Uses the token already stored by Copilot's editor plugins or `gh auth login`; you can also paste a token. Verified against a real account.
- **Cursor**: included-request usage on request-based plans, read with Cursor's own local sign-in (read-only; nothing is stored). Usage-based plans show the plan only.
- **OpenRouter**: key spend against its limit (or total credits spent vs purchased), plus daily/weekly/monthly spend. DeepSeek models routed through OpenRouter are counted in that spend.
- **DeepSeek**: account balance (topped-up and granted) from the official balance endpoint.
- **NVIDIA Build**: key validity and available models. NVIDIA replaced credits with rate limits and exposes no usage endpoint, so no percentage is shown.
- **Gemini, Grok, Mistral, Cohere**: these have no public usage endpoint, so connecting verifies the API key and shows how many models it can reach.
- **Ollama**: installed and currently running models on the local server (`OLLAMA_HOST`, default `127.0.0.1:11434`).
- Not every adapter has been tested against a live account yet: Copilot, OpenRouter and NVIDIA have; Cursor, Gemini, Grok, Mistral, Cohere, DeepSeek and Ollama are covered by parsing tests only.
- Multiple accounts per provider. Select an account from the flyout, or choose **Sign in to another account...** to launch the provider's normal CLI login in an isolated credential directory. No file picker is used to add an account. Removing an entry only removes it from ClaudeBar; it does not delete the credential directory.
- English and Romanian UI. The first launch follows the Windows display language; change it from the tray context menu.
- First-run provider setup lets users enable Claude and/or ChatGPT and launch the supported CLI sign-in flow in a terminal.
- Choose which provider's quota is shown as the tray percentage.
- Refreshes both providers in parallel every 60 seconds.

## Requirements

- Windows 10 or 11.
- Python 3.10 or later (tested with Python 3.14).
- A signed-in Claude account with Claude Code credentials and/or a signed-in Codex CLI account.

Claude credentials are read from `~/.claude/.credentials.json` on Windows, or from the macOS Keychain item `Claude Code-credentials` on a Mac. When Claude rotates an OAuth token, QuotaBar writes it back to the same place so the Claude CLI keeps working.

ChatGPT credentials are read from `~/.codex/auth.json` (or `$CODEX_HOME/auth.json`). This file is read-only to QuotaBar; sign in or refresh it with `codex login`.

## Install

**Windows:** run `QuotaBar-Setup-<version>.exe`. The installer is unsigned, so SmartScreen will warn: choose *More info, Run anyway*. If ClaudeBar is installed it is replaced and its settings carried over.

**macOS (Apple silicon):** unzip `QuotaBar-macOS-arm64.zip`, drag `QuotaBar.app` to Applications, then right-click it and choose **Open** the first time (the app is ad-hoc signed, not notarised). If macOS still refuses, run `xattr -cr /Applications/QuotaBar.app`. The menu-bar item appears at the top right; there is no Dock icon.

## Run from source

Windows:

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python .\quotabar.py
```

macOS:

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements-mac.txt
python quotabar_mac.py
```

`python quotabar.py --once` (any platform) prints every enabled provider once, for a quick connectivity check. Build locally with `scripts/build-mac.sh` (macOS) or the PyInstaller command in `.github/workflows/`.

## Providers and sign-in

On first launch, choose the providers you use. Claude and ChatGPT sign in through the Claude Code or Codex CLI login flow (install the CLI first). Reopen **Providers & sign-in...** from the tray menu (Windows) or the **Providers** submenu (macOS) to change them later. QuotaBar does not import browser cookies. The only credentials it reads besides your own API keys are the local sign-ins of Claude Code, Codex, Cursor and GitHub Copilot, read-only except for the Claude token rotation described above.

### API-key providers

OpenRouter, DeepSeek, NVIDIA Build, Gemini, Grok, Mistral, Cohere and GitHub Copilot use a key or token instead of a CLI login. They are off by default. Enter the key in the providers dialog (Windows) or **API keys** submenu (macOS). On Windows the key is encrypted with DPAPI inside `%APPDATA%\QuotaBar\settings.json`; on macOS it is stored in the Keychain (service `QuotaBar`). Alternatively set `OPENROUTER_API_KEY`, `DEEPSEEK_API_KEY`, `NVIDIA_API_KEY`, `GEMINI_API_KEY`, `XAI_API_KEY`, `MISTRAL_API_KEY`, `COHERE_API_KEY` or `GH_TOKEN` in the environment (on macOS, apps started from Finder do not see shell variables, so prefer the menu). Cursor and Ollama need no key. A provider with only a balance (DeepSeek, NVIDIA) shows values instead of a bar and does not drive the tray percentage.

For a walkthrough in a clean Windows 10/11 virtual machine, see [VM-TEST.md](VM-TEST.md).

## License

Released under the [MIT License](LICENSE). Copyright (c) 2026 Blu Capital Partners.

---

# QuotaBar

Un vizualizator de cote pentru Claude și ChatGPT, în zona de notificări Windows. Apasă pe iconița aplicației pentru a deschide panoul și selectează furnizorul dorit.

## Funcționalități

- Utilizare Claude pe sesiune și săptămână, inclusiv ferestrele Sonnet și Opus dacă sunt disponibile.
- Utilizare ChatGPT pe sesiune și săptămână; etichetele respectă durata ferestrei returnate de API.
- Afișarea planului, de exemplu Claude Max 5x sau ChatGPT Plus.
- Catalog cu 15 provideri și logo-uri. Claude și ChatGPT au autentificare și cote funcționale; ceilalți 13 sunt marcați clar „În pregătire”.
- Mai multe conturi pentru fiecare furnizor activ. Din rândul contului poți selecta un cont sau porni autentificarea CLI pentru alt cont. Nu se adaugă conturi prin selectarea unui fișier. Eliminarea din listă nu șterge directorul de autentificare.
- Interfață în română și engleză. La prima pornire se folosește limba Windows; limba se poate schimba din meniul iconiței.
- Alegerea furnizorului care afișează procentul în zona de notificări.
- La prima pornire poți activa Claude și/sau ChatGPT și porni fluxul de autentificare CLI într-un terminal separat.

## Instalare rapidă

Necesită Windows 10/11 și Python 3.10 sau mai nou.

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python .\quotabar.py
```

QuotaBar citește autentificarea Claude din `%USERPROFILE%\.claude\.credentials.json` și autentificarea ChatGPT din `%USERPROFILE%\.codex\auth.json` (sau `%CODEX_HOME%\auth.json`). La adăugarea altui cont, autentificarea CLI rulează într-un director separat, astfel încât contul existent să nu fie suprascris. Aplicația salvează local căile conturilor și adresele de e-mail detectate, dar nu salvează tokenurile în setări și nu trimite date către terți. Eliminarea din listă nu șterge directorul de autentificare.

La prima pornire, alege Claude și/sau ChatGPT și folosește butoanele de autentificare pentru a deschide login-ul Claude Code sau Codex într-o fereastră de terminal. Instalează CLI-ul necesar și finalizează autorizarea normală în browser/dispozitiv. Setările providerilor pot fi redeschise ulterior din meniul iconiței. Catalogul include și Gemini, GitHub Copilot, Cursor, Windsurf, Perplexity, Grok, DeepSeek, Mistral, OpenRouter, Microsoft Copilot, Amazon Q, Cohere și Ollama, marcate „În pregătire” până când există integrări reale pentru login și cote.

Serviciile de cotă folosite nu sunt API-uri publice stabile și se pot modifica. Proiecția ritmului este estimativă, nu o garanție.
