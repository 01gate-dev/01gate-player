; 01GATE Player — Inno Setup 6 Installer Script (Windows x64)
; Installs cleanly into %LOCALAPPDATA%\Programs\01GATE Player without requiring Admin rights.

[Setup]
AppId={{7D4E9A12-0101-4B8C-9F2A-016A7E000101}}
AppName=01GATE Player
AppVersion=1.01
AppVerName=01GATE Player 1.01
AppPublisher=01gate
AppPublisherURL=https://01gate.com
AppSupportURL=https://github.com/01gate-dev/01gate-player
AppUpdatesURL=https://github.com/01gate-dev/01gate-player/releases
DefaultDirName={localappdata}\Programs\01GATE Player
DefaultGroupName=01GATE Player
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
LicenseFile=LICENSE
SetupIconFile=assets\01gate_player.ico
UninstallDisplayIcon={app}\01GATE_Player.exe
UninstallDisplayName=01GATE Player
OutputDir=release_installer
OutputBaseFilename=01GATE_Player-Setup-x64
Compression=lzma2
SolidCompression=yes
WizardStyle=modern

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop shortcut"; GroupDescription: "Additional options:"
Name: "assocfiles"; Description: "Register video & audio file associations in Windows (Open With / Default Apps)"; GroupDescription: "Additional options:"

[Files]
Source: "dist\01GATE_Player\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\01GATE Player"; Filename: "{app}\01GATE_Player.exe"
Name: "{autodesktop}\01GATE Player"; Filename: "{app}\01GATE_Player.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\01GATE_Player.exe"; Parameters: "--register-all --no-settings"; StatusMsg: "Registering video & audio file associations..."; Flags: runhidden waituntilterminated; Tasks: assocfiles
Filename: "{app}\01GATE_Player.exe"; Description: "Launch 01GATE Player"; Flags: nowait postinstall skipifsilent

[UninstallRun]
Filename: "{app}\01GATE_Player.exe"; Parameters: "--unregister"; Flags: runhidden waituntilterminated; RunOnceId: "Unreg01GateAssoc"
