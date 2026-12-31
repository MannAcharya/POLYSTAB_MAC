; Inno Setup Script for StabiliserLab (Windows Desktop App)
; Compile with Inno Setup 6: https://jrsoftware.org/isinfo.php

#define MyAppName "StabiliserLab"
#define MyAppVersion "1.0.0"
#define MyAppPublisher "StabiliserLab"
#define MyAppExeName "StabiliserLab.exe"

[Setup]
AppId={{8D6B9E12-4F2A-4D7A-9E63-6A2F1D5F4B10}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={localappdata}\Programs\{#MyAppName}
DefaultGroupName={#MyAppName}
PrivilegesRequired=lowest
OutputDir=..\dist
OutputBaseFilename=StabiliserLab-Setup-{#MyAppVersion}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
UninstallDisplayIcon={app}\{#MyAppExeName}

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"
Name: "autostart"; Description: "Start StabiliserLab automatically when I sign in to Windows"; GroupDescription: "Additional options:"; Flags: unchecked

[Files]
Source: "..\dist\StabiliserLab\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "restore_backup.bat"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{group}\Restore Database Backup"; Filename: "{app}\restore_backup.bat"
Name: "{group}\Open Data Folder"; Filename: "{localappdata}\StabiliserLab"
Name: "{group}\{cm:UninstallProgram,{#MyAppName}}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon
Name: "{userstartup}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: autostart

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent
