#ifndef AppVersion
  #define AppVersion "dev"
#endif
#ifndef SourceDir
  #define SourceDir "..\..\dist\ClipQR"
#endif
#ifndef OutputDir
  #define OutputDir "..\..\dist"
#endif

[Setup]
AppId={{5B020E1B-4BB4-4DCA-A2BE-949694A8D5B7}
AppName=ClipQR
AppVersion={#AppVersion}
AppPublisher=ClipQR contributors
DefaultDirName={localappdata}\Programs\ClipQR
DefaultGroupName=ClipQR
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir={#OutputDir}
OutputBaseFilename=ClipQR-Setup-{#AppVersion}-x64
SetupIconFile=clipqr.ico
UninstallDisplayIcon={app}\ClipQR.exe
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ArchitecturesInstallIn64BitMode=x64
ArchitecturesAllowed=x64
LicenseFile=..\..\LICENSE

[Tasks]
Name: "startup"; Description: "Start ClipQR when I sign in"; GroupDescription: "Startup:"; Flags: unchecked

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\ClipQR"; Filename: "{app}\ClipQR.exe"
Name: "{autostartup}\ClipQR"; Filename: "{app}\ClipQR.exe"; Tasks: startup

[Run]
Filename: "{app}\ClipQR.exe"; Description: "Launch ClipQR"; Flags: nowait postinstall skipifsilent
