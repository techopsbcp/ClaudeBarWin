# ClaudeBar for Windows

A lightweight Windows system-tray quota viewer for Claude and ChatGPT. Click the tray icon to open the flyout; choose a provider tab to see its usage and plan.

![Claude usage in English](assets/screenshot.png)

![ChatGPT usage in English](assets/screenshot-chatgpt.png)

![First-run provider catalogue](assets/provider-catalog.png)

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

ClaudeBar reads Claude Code credentials from `%USERPROFILE%\.claude\.credentials.json`. When Claude rotates an OAuth token, ClaudeBar updates that selected credentials file atomically.

ChatGPT credentials are read from `%USERPROFILE%\.codex\auth.json` (or `%CODEX_HOME%\auth.json`). This file is read-only to ClaudeBar; sign in or refresh it with `codex login`.

## Run from source

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python .\claudebar.py
```

Use the tray context menu to enable **Start with Windows**. For a quick connectivity check, run `python .\claudebar.py --once` in a terminal.

On first launch, choose Claude and/or ChatGPT and use **Sign in** to open the Claude Code or Codex CLI login flow in a separate terminal. Install the relevant CLI first and complete its normal browser/device authorization. Reopen **Providers & sign-in...** from the tray menu to change providers later. The catalogue also lists Gemini, GitHub Copilot, Cursor, Windsurf, Perplexity, Grok, DeepSeek, Mistral, OpenRouter, Microsoft Copilot, Amazon Q, Cohere, and Ollama as **Coming soon**. They will only become selectable after a real login and usage adapter is implemented. ClaudeBar does not import browser cookies. API keys are entered by you or read from the environment variables above. The only other credentials it reads are Cursor's and GitHub Copilot's own local sign-in, read-only and never copied into settings.

## API-key providers

OpenRouter, DeepSeek, NVIDIA Build, Gemini, Grok, Mistral, Cohere and GitHub Copilot use a key or token instead of a CLI login. They are off by default. In **Providers & sign-in...**, tick the provider and choose **API key...**; the key is encrypted with Windows DPAPI (tied to your Windows user) in `%APPDATA%\ClaudeBarWin\settings.json`. Alternatively set `OPENROUTER_API_KEY`, `DEEPSEEK_API_KEY`, `NVIDIA_API_KEY`, `GEMINI_API_KEY`, `XAI_API_KEY`, `MISTRAL_API_KEY`, `COHERE_API_KEY` or `GH_TOKEN` in the environment. Cursor and Ollama need no key: choose **Connect**. Use the account row in the flyout to change or remove a key. A provider with only a balance (DeepSeek, NVIDIA) shows values instead of a bar and does not drive the tray percentage.

## Account selection

The account row below the provider tabs shows the detected email address when available. Click it to switch accounts or choose **Sign in to another account...**. ClaudeBar starts the provider's regular CLI login in a separate credential home, so adding an account does not overwrite the currently selected account. ClaudeBar stores account paths and detected email labels in `%APPDATA%\ClaudeBarWin\settings.json`; it does **not** copy tokens into settings or send credentials to a third party. Account credential files stay under the current Windows user's profile. Removing an account from the list does not delete its credential directory.

To sign into another account, use the account picker; ClaudeBar opens `claude auth login --claudeai` or `codex login` with an isolated credential directory and selects the account once login finishes. Do not share or commit credential files.

## Data and privacy

- Claude quota is fetched from Anthropic's OAuth usage/profile endpoints.
- ChatGPT quota is fetched from `chatgpt.com/backend-api/wham/usage`, using the local Codex OAuth token.
- OpenRouter, DeepSeek and NVIDIA keys are sent only to `openrouter.ai`, `api.deepseek.com` and `integrate.api.nvidia.com` respectively.
- Credentials and usage remain on the local machine apart from requests to those providers.
- No analytics, telemetry, or cloud sync is included.
- `.gitignore` excludes local virtual environments, logs, and scratch artifacts. Never commit account credentials, access tokens, or private usage exports.

## Notes

The provider quota endpoints and local CLI credential formats are not public stable APIs and may change. ClaudeBar does not change a subscription or quota. Usage pacing is a projection from the current snapshot, not a provider guarantee.

## Development checks

```powershell
python -m py_compile .\claudebar.py
python .\claudebar.py --once
```

For a walkthrough in a clean Windows 10/11 virtual machine, see [VM-TEST.md](VM-TEST.md).

## License

No license has been selected yet. All rights reserved until the project owner chooses one.

---

# ClaudeBar pentru Windows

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
python .\claudebar.py
```

ClaudeBar citește autentificarea Claude din `%USERPROFILE%\.claude\.credentials.json` și autentificarea ChatGPT din `%USERPROFILE%\.codex\auth.json` (sau `%CODEX_HOME%\auth.json`). La adăugarea altui cont, autentificarea CLI rulează într-un director separat, astfel încât contul existent să nu fie suprascris. Aplicația salvează local căile conturilor și adresele de e-mail detectate, dar nu salvează tokenurile în setări și nu trimite date către terți. Eliminarea din listă nu șterge directorul de autentificare.

La prima pornire, alege Claude și/sau ChatGPT și folosește butoanele de autentificare pentru a deschide login-ul Claude Code sau Codex într-o fereastră de terminal. Instalează CLI-ul necesar și finalizează autorizarea normală în browser/dispozitiv. Setările providerilor pot fi redeschise ulterior din meniul iconiței. Catalogul include și Gemini, GitHub Copilot, Cursor, Windsurf, Perplexity, Grok, DeepSeek, Mistral, OpenRouter, Microsoft Copilot, Amazon Q, Cohere și Ollama, marcate „În pregătire” până când există integrări reale pentru login și cote.

Serviciile de cotă folosite nu sunt API-uri publice stabile și se pot modifica. Proiecția ritmului este estimativă, nu o garanție.
