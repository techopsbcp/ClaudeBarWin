#define AppVer "0.3.0"

[Setup]
AppName=QuotaBar
AppVersion={#AppVer}
AppPublisher=Blu Capital Partners
DefaultDirName={autopf}\QuotaBar
DefaultGroupName=QuotaBar
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
OutputDir=installer
OutputBaseFilename=QuotaBar-Setup-{#AppVer}
SetupIconFile=assets\Tray-Win32.ico
UninstallDisplayIcon={app}\QuotaBar.exe
CloseApplications=yes
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ArchitecturesInstallIn64BitMode=x64compatible

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; Flags: unchecked
Name: "startup"; Description: "Start QuotaBar when I sign in to Windows"

[Files]
Source: "dist\QuotaBar.exe"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\QuotaBar"; Filename: "{app}\QuotaBar.exe"
Name: "{autodesktop}\QuotaBar"; Filename: "{app}\QuotaBar.exe"; Tasks: desktopicon
Name: "{userstartup}\QuotaBar"; Filename: "{app}\QuotaBar.exe"; Tasks: startup

[Run]
Filename: "{app}\QuotaBar.exe"; Description: "Launch QuotaBar"; Flags: nowait postinstall skipifsilent

[Code]
// QuotaBar replaces ClaudeBar: stop it and uninstall it, leaving its settings folder for the migration.
procedure RemoveOldClaudeBar();
var
  Key, Cmd: String;
  Code: Integer;
begin
  Key := 'Software\Microsoft\Windows\CurrentVersion\Uninstall\ClaudeBar_is1';
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/IM ClaudeBar.exe /F', '', SW_HIDE, ewWaitUntilTerminated, Code);
  if RegQueryStringValue(HKCU, Key, 'UninstallString', Cmd) or RegQueryStringValue(HKLM, Key, 'UninstallString', Cmd) then
  begin
    Cmd := RemoveQuotes(Cmd);
    Exec(Cmd, '/VERYSILENT /NORESTART', '', SW_HIDE, ewWaitUntilTerminated, Code);
  end;
  DeleteFile(ExpandConstant('{userstartup}\ClaudeBar.lnk'));
  DeleteFile(ExpandConstant('{autodesktop}\ClaudeBar.lnk'));
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssInstall then
    RemoveOldClaudeBar();
end;
