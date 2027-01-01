; TouchUI for SharpCap per-user installer (Inno Setup 7)
; Installs for the current Windows user only; no administrator rights required.
; Internal compatibility identifiers (AppId, default install directory, icon asset path)
; intentionally retain their PocketHC names for existing installs and tokens.
#ifndef AppVersion
  #define AppVersion "0.2.0-finder.alpha.1"
#endif
#ifndef VersionInfoVersion
  #define VersionInfoVersion "0.2.0.0"
#endif
#ifndef SourceDir
  #define SourceDir "..\..\dist\TouchUI-for-SharpCap"
#endif
#ifndef OutputDir
  #define OutputDir "..\..\dist"
#endif

[Setup]
AppId={{9D3C4F1A-7E52-4B6A-8C71-2F0B5E6D4A93}
AppName=TouchUI for SharpCap
AppVersion={#AppVersion}
AppVerName=TouchUI for SharpCap {#AppVersion}
AppPublisher=Chu Hongming
AppPublisherURL=https://github.com/hongming/TouchUI-for-SharpCap
AppSupportURL=https://github.com/hongming/TouchUI-for-SharpCap/issues
AppUpdatesURL=https://github.com/hongming/TouchUI-for-SharpCap/releases
AppCopyright=Copyright (c) 2026 Chu Hongming (褚红明)
VersionInfoVersion={#VersionInfoVersion}
VersionInfoProductName=TouchUI for SharpCap
VersionInfoDescription=TouchUI for SharpCap per-user installer
DefaultDirName={localappdata}\Programs\PocketHC
DefaultGroupName=TouchUI for SharpCap
DisableProgramGroupPage=yes
DisableDirPage=no
UsePreviousAppDir=yes
UsePreviousGroup=no
PrivilegesRequired=lowest
OutputDir={#OutputDir}
OutputBaseFilename=TouchUI-for-SharpCap-Setup-{#AppVersion}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=no
RestartApplications=no
ChangesEnvironment=no
ChangesAssociations=no
LicenseFile={#SourceDir}\LICENSE
SetupIconFile={#SourceDir}\assets\pockethc.ico
UninstallDisplayName=TouchUI for SharpCap
UninstallDisplayIcon={uninstallexe}

[Languages]
Name: "chinesesimplified"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{userprograms}\TouchUI for SharpCap\TouchUI for SharpCap"; Filename: "{app}\scripts\windows_launcher.cmd"; WorkingDir: "{app}"; Comment: "TouchUI for SharpCap Launcher"; IconFilename: "{app}\assets\pockethc.ico"
Name: "{userprograms}\TouchUI for SharpCap\一键启动 TouchUI for SharpCap"; Filename: "{app}\scripts\windows_one_click.cmd"; WorkingDir: "{app}"; Comment: "TouchUI for SharpCap One-click start"; IconFilename: "{app}\assets\pockethc.ico"
Name: "{userprograms}\TouchUI for SharpCap\卸载 TouchUI for SharpCap"; Filename: "{uninstallexe}"; Comment: "Uninstall TouchUI for SharpCap"; IconFilename: "{uninstallexe}"
Name: "{userdesktop}\TouchUI for SharpCap"; Filename: "{app}\scripts\windows_one_click.cmd"; WorkingDir: "{app}"; Comment: "TouchUI for SharpCap One-click start"; IconFilename: "{app}\assets\pockethc.ico"; Tasks: desktopicon

[Run]
Filename: "{app}\runtime\python\python.exe"; Parameters: "-B ""{app}\scripts\windows_prepare.py"""; WorkingDir: "{app}"; StatusMsg: "正在初始化当前用户的 TouchUI for SharpCap 凭证..."; Flags: runhidden waituntilterminated
Filename: "{app}\scripts\windows_launcher.cmd"; Description: "{cm:LaunchProgram,TouchUI for SharpCap}"; Flags: nowait postinstall skipifsilent shellexec

[UninstallRun]
; Remove only the per-user Startup shortcut created by this product (the
; launcher checks its own marker and never removes a foreign same-name entry).
Filename: "{app}\runtime\python\python.exe"; Parameters: "-B ""{app}\scripts\windows_launcher.py"" --uninstall-cleanup"; WorkingDir: "{app}"; Flags: runhidden waituntilterminated skipifdoesntexist; RunOnceId: "TouchUIStandaloneStartupCleanup"

[UninstallDelete]
Type: filesandordirs; Name: "{app}"
