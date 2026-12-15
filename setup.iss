[Setup]
AppName=ClaudeBar
AppVersion=0.2.0
AppPublisher=Blu Capital Partners
DefaultDirName={autopf}\ClaudeBar
DefaultGroupName=ClaudeBar
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
OutputDir=installer
OutputBaseFilename=ClaudeBar-Setup-0.2.0
SetupIconFile=assets\Tray-Win32.ico
UninstallDisplayIcon={app}\ClaudeBar.exe
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ArchitecturesInstallIn64BitMode=x64compatible

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; Flags: unchecked
Name: "startup"; Description: "Start ClaudeBar when I sign in to Windows"

[Files]
Source: "dist\ClaudeBar.exe"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\ClaudeBar"; Filename: "{app}\ClaudeBar.exe"
Name: "{autodesktop}\ClaudeBar"; Filename: "{app}\ClaudeBar.exe"; Tasks: desktopicon
Name: "{userstartup}\ClaudeBar"; Filename: "{app}\ClaudeBar.exe"; Tasks: startup

[Run]
Filename: "{app}\ClaudeBar.exe"; Description: "Launch ClaudeBar"; Flags: nowait postinstall skipifsilent
