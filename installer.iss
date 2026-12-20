; Script Inno Setup 6 pour DocTranslateFR (branche desktop)
; Compilez avec : build_installer.bat
; Pour inclure les modeles hors-ligne EN->FR (en_fr + opus_big_en_fr) :
;   ISCC.exe /DBundleModels=1 installer.iss

#ifndef AppVersion
  #define AppVersion "1.0.0"
#endif

#ifndef BundleModels
  #define BundleModels 0
#endif

[Setup]
AppId={{9B4E7C12-4F8A-4D2B-A8E1-7C3F6D5A1B90}
AppName=DocTranslateFR
AppVersion={#AppVersion}
AppVerName=DocTranslateFR {#AppVersion}
AppPublisher=DocTranslateFR
DefaultDirName={localappdata}\Programs\DocTranslateFR
DefaultGroupName=DocTranslateFR
AllowNoIcons=yes
; Installation par utilisateur : aucun pop-up administrateur requis et dossier data/ 100 % accessible en ecriture
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
OutputDir=release
OutputBaseFilename=DocTranslateFR_Setup_{#AppVersion}
SetupIconFile=static\logo.ico
UninstallDisplayIcon={app}\DocTranslateFR.exe
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=yes
RestartApplications=no
DisableProgramGroupPage=yes

[Languages]
Name: "french"; MessagesFile: "compiler:Languages\French.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
; Executable + runtime Python/WebView2/PyMuPDF/CTranslate2 (aucune donnee personnelle ni cle API !)
Source: "dist\DocTranslateFR\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

#if Str(BundleModels) == "1"
Source: "data\models\en_fr\*"; DestDir: "{app}\data\models\en_fr"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "data\models\opus_big_en_fr\*"; DestDir: "{app}\data\models\opus_big_en_fr"; Flags: ignoreversion recursesubdirs createallsubdirs
#endif

[Dirs]
Name: "{app}\data\projects"
Name: "{app}\data\models"

[Icons]
Name: "{autoprograms}\DocTranslateFR"; Filename: "{app}\DocTranslateFR.exe"; IconFilename: "{app}\DocTranslateFR.exe"
Name: "{autodesktop}\DocTranslateFR"; Filename: "{app}\DocTranslateFR.exe"; IconFilename: "{app}\DocTranslateFR.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\DocTranslateFR.exe"; Description: "Lancer DocTranslateFR maintenant"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
; Nettoie les fichiers temporaires sans supprimer les modeles/projets sauf choix utilisateur
Type: filesandordirs; Name: "{app}\__pycache__"

