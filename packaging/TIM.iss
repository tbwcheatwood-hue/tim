; Inno Setup 6 script for T.I.M. It installs the PyInstaller bundle in dist\TIM.
; Build the bundle first: powershell -ExecutionPolicy Bypass -File packaging\build_windows.ps1
; Then compile: "C:\Program Files (x86)\Inno Setup 6\ISCC.exe" packaging\TIM.iss

#define AppName "T.I.M."
#ifndef AppVersion
  ; build_windows.ps1 passes /DAppVersion from app/__init__.py.
  #define AppVersion "1.0.0"
#endif
#define AppExe "T.I.M..exe"

[Setup]
AppId={{8C2F5D4A-3B71-4E52-9F60-A1B2C3D4E5F6}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher=Telemetry and Interface Module
DefaultDirName={localappdata}\Programs\T.I.M.
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=..\dist
OutputBaseFilename=T.I.M.-Setup
SetupIconFile=..\app\static\icons\tim.ico
UninstallDisplayIcon={app}\{#AppExe}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Shortcuts:"

[Files]
Source: "..\dist\TIM\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExe}"; Description: "Start {#AppName}"; Flags: nowait postinstall skipifsilent
