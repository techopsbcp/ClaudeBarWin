# Test ClaudeBar in a Windows VM

Use a Windows 10/11 VM. The setup screen and provider catalogue can be inspected without signing in; live quota values require the provider CLIs and accounts.

## 1. Get the source

After the private GitHub repository is created and you have access:

```powershell
git clone https://github.com/techopsbcp/ClaudeBarWin.git
cd ClaudeBarWin
```

## 2. Install the Python dependencies

Install Python 3.12 or newer, then run:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

## 3. Inspect the first-run setup

Launch the app:

```powershell
.\.venv\Scripts\pythonw.exe .\claudebar.py
```

The setup window shows the two working providers, their sign-in buttons, and the 13 planned providers. You can test the English/Romanian switch and provider toggles without authenticating. Without credentials, the flyout reports that sign-in is required rather than showing quota values.

## 4. Test live quota and account switching

Install the official Claude Code CLI and/or OpenAI Codex CLI in the VM, verify each with `claude --version` or `codex --version`, then use **Sign in** in setup. Complete the provider's normal authorization flow in the VM. When the login finishes, return to ClaudeBar and refresh.

To test another account, click the email/account row in the flyout and choose **Sign in to another account...**. That starts the provider CLI with a separate credentials directory, so the existing account is preserved. The new account is added to the picker after a successful login.

## 5. Run the checks

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe .\claudebar.py --once
```

The automated tests cover quota calculations, provider labels/catalogue, and plan detection. `--once` contacts enabled providers and prints current readings, so run it only after signing in if you want live values.

## VM security note

Use a disposable VM snapshot if desired. Provider credentials are stored in the VM's user profile and must not be copied into the repository or shared. Signing out or deleting the VM is separate from removing an account from ClaudeBar's picker.
