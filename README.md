# DocTranslateFR — Version Desktop Windows (branche `desktop`)

Version **complète prête à compiler en `.exe`** :
- **Aucune landing page** : l'ouverture du `.exe` lance une **vraie fenêtre Windows standalone** (via Microsoft Edge WebView2, sans navigateur ni console noire) directement sur l'éditeur, prêt à importer un fichier PDF ou Word.
- **Tous les moteurs de traduction inclus** :
  - **⚡ Rapide** — Argos / CTranslate2 (~80 Mo/langue)
  - **⚖️ Équilibré** — NLLB-200 (~600 Mo, 200 langues → français)
  - **✨ Qualité max** — OPUS-MT Big EN→FR (~223 Mo, très rapide)
  - **LM Studio / Ollama** (serveurs LLM locaux)
  - **☁️ IA Cloud** (optionnel — vos clés API chiffrées localement via Windows DPAPI, bascule automatique)

> Pour la version **web allégée** destinée à l'hébergement gratuit (landing page + clés API `localStorage`), consultez la branche **`web`**.

## Confidentialité & sécurité
- Avec les **moteurs hors-ligne intégrés** (ou LM Studio / Ollama), **aucune donnée ne quitte votre ordinateur**.
- En mode **IA Cloud**, vos clés sont chiffrées localement via **Windows DPAPI** (`data\ai_config.json`) et transmises directement en HTTPS vers le fournisseur API choisi.
- Le serveur local `127.0.0.1` est verrouillé par un jeton aléatoire généré à chaque lancement (cookie `HttpOnly; SameSite=Strict`).

## Lancer en mode développement
Installez les dépendances dans `.venv` (`pip install -r requirements-desktop.txt`), puis lancez :
```powershell
.\.venv\Scripts\python.exe desktop_app.py
```

## Compiler l'exécutable & l'installateur Windows
1. **`build_exe.bat`** → génère `dist\DocTranslateFR\DocTranslateFR.exe`.
2. **`build_installer.bat`** → génère `release\DocTranslateFR_Setup_1.1.0.exe` (assistant en français, installation par utilisateur sans droits admin dans `%LOCALAPPDATA%\Programs\DocTranslateFR`, **aucune donnée personnelle ni clé API incluse**).
   - Astuce : lancez `build_installer.bat offline` pour embarquer les modèles hors-ligne `en_fr` et `opus_big_en_fr` directement dans l'installateur.

**Prérequis utilisateur** : Windows 10 / 11 (64 bits) · Microsoft Edge WebView2 Runtime.

## Intégration continue & Signature de code (SignPath)
Le workflow [`.github/workflows/release-windows.yml`](.github/workflows/release-windows.yml) compile automatiquement `DocTranslateFR.exe`, l'installateur Inno Setup et le fichier `SHA256SUMS.txt` à chaque tag `v*` (ou manuellement via *Actions*).

Une fois le projet approuvé sur SignPath Foundation, activez la signature automatique en configurant dans GitHub (*Settings → Secrets and variables → Actions*) :
- **Secret** : `SIGNPATH_API_TOKEN`
- **Variables** : `SIGNPATH_ENABLED=true`, `SIGNPATH_ORGANIZATION_ID`, `SIGNPATH_PROJECT_SLUG`, `SIGNPATH_SIGNING_POLICY_SLUG`

### Politique de signature de code
Free code signing provided by [SignPath.io](https://about.signpath.io/), certificate by [SignPath Foundation](https://signpath.org/).

## Licence
Ce projet est distribué sous licence **AGPL-3.0** — voir [LICENSE](LICENSE) et [NOTICE](NOTICE).
