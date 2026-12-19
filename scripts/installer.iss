; Inno Setup 6 script for GAssetVault Windows Installer
#ifndef MyAppVersion
  #error MyAppVersion is required
#endif
#ifndef MyDistDir
  #define MyDistDir "..\dist\GAssetVault"
#endif

[Setup]
AppId={{8F5E3A2C-9B41-4D87-A1C6-6F2E9B7D4E10}
AppName=GAssetVault
AppVersion={#MyAppVersion}
AppPublisher=GAssetVault
DefaultDirName={localappdata}\Programs\GAssetVault
DefaultGroupName=GAssetVault
DisableProgramGroupPage=yes
OutputDir=..\dist
OutputBaseFilename=GAssetVault-Setup-{#MyAppVersion}
Compression=lzma2/normal
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=lowest
ArchitecturesInstallIn64BitMode=x64compatible

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Additional icons:"; Flags: unchecked
Name: "startup"; Description: "Start GAssetVault in system tray on Windows login"; GroupDescription: "Startup:"; Flags: unchecked

[Files]
Source: "{#MyDistDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\GAssetVault"; Filename: "{app}\GAssetVault.exe"
Name: "{group}\GAssetVault CLI"; Filename: "{app}\gasset-vault-cli.exe"
Name: "{autodesktop}\GAssetVault"; Filename: "{app}\GAssetVault.exe"; Tasks: desktopicon
Name: "{userstartup}\GAssetVault"; Filename: "{app}\GAssetVault.exe"; Parameters: "tray"; Tasks: startup

[Run]
Filename: "{app}\GAssetVault.exe"; Description: "Launch GAssetVault now"; Flags: nowait postinstall skipifsilent
