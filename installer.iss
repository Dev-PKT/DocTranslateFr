; Script Inno Setup 6 pour DocTranslateFR (branche desktop)
; Compilez avec : build_installer.bat
; Pour inclure les modeles hors-ligne EN->FR (en_fr + opus_big_en_fr) :
;   build_installer.bat offline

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
VersionInfoVersion={#AppVersion}.0
AppPublisher=DocTranslateFR
DefaultDirName={localappdata}\Programs\DocTranslateFR
DefaultGroupName=DocTranslateFR
AllowNoIcons=yes
; Installation par utilisateur uniquement : aucun droit admin requis et dossier data/ toujours accessible en ecriture
PrivilegesRequired=lowest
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
; Les poids quantifies *.bin sont deja compresses : nocompression accelere fortement la compilation
Source: "data\models\en_fr\*"; DestDir: "{app}\data\models\en_fr"; Excludes: "*.bin"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "data\models\en_fr\*.bin"; DestDir: "{app}\data\models\en_fr"; Flags: ignoreversion nocompression recursesubdirs createallsubdirs
Source: "data\models\opus_big_en_fr\*"; DestDir: "{app}\data\models\opus_big_en_fr"; Excludes: "*.bin"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "data\models\opus_big_en_fr\*.bin"; DestDir: "{app}\data\models\opus_big_en_fr"; Flags: ignoreversion nocompression recursesubdirs createallsubdirs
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
Type: filesandordirs; Name: "{app}\__pycache__"

[Code]
function IsWebView2Installed: Boolean;
var
  Ver: string;
begin
  Result :=
    (RegQueryStringValue(HKLM, 'SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}', 'pv', Ver) and (Ver <> '') and (Ver <> '0.0.0.0')) or
    (RegQueryStringValue(HKCU, 'Software\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}', 'pv', Ver) and (Ver <> '') and (Ver <> '0.0.0.0')) or
    (RegQueryStringValue(HKLM, 'SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}', 'pv', Ver) and (Ver <> '') and (Ver <> '0.0.0.0'));
end;

function InitializeSetup: Boolean;
var
  ErrorCode: Integer;
begin
  Result := True;
  if not IsWebView2Installed then
  begin
    if MsgBox(
      'Microsoft Edge WebView2 Runtime ne semble pas installe sur ce PC.'#13#10 +
      'DocTranslateFR en a besoin pour afficher sa fenetre autonome.'#13#10#13#10 +
      'Ouvrir la page officielle de telechargement Microsoft maintenant ?',
      mbConfirmation, MB_YESNO) = IDYES then
    begin
      ShellExec('open', 'https://go.microsoft.com/fwlink/p/?LinkId=2124703', '', '', SW_SHOWNORMAL, ewNoWait, ErrorCode);
    end;
  end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usPostUninstall then
  begin
    if DirExists(ExpandConstant('{app}\data')) and not UninstallSilent then
    begin
      if MsgBox(
        'Voulez-vous aussi supprimer vos donnees locales (projets, modeles hors-ligne et cles API enregistrees) ?',
        mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
      begin
        DelTree(ExpandConstant('{app}\data'), True, True, True);
      end;
    end;
  end;
end;
