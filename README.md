# DocTranslateFR — Version Desktop Windows (branche `desktop`)

Version **complète prête à compiler en `.exe`** :
- **Aucune landing page** : l'ouverture du `.exe` lance une **vraie fenêtre Windows standalone** (sans navigateur ni console noire) directement sur l'éditeur, prêt à importer un fichier PDF ou Word.
- **Tous les moteurs de traduction inclus** :
  - **⚡ Rapide** — Argos / CTranslate2 (~80 Mo/langue)
  - **⚖️ Équilibré** — NLLB-200 (~600 Mo, 200 langues → français)
  - **✨ Qualité max** — OPUS-MT Big EN→FR (~223 Mo, très rapide)
  - **LM Studio / Ollama** (serveurs LLM locaux)
  - **☁️ IA Cloud** (optionnel — vos clés API avec bascule automatique)

> Pour la version **web allégée** destinée à l'hébergement gratuit (landing page + clés API uniquement), consultez la branche **`web`**.

## Lancer en mode développement
Double-cliquez sur `start.bat` (après installation dans `.venv` via `pip install -r requirements.txt`).

## Compiler l'exécutable Windows (`.exe`)
Double-cliquez sur **`build_exe.bat`** :
1. Installe les dépendances + PyInstaller dans `.venv`.
2. Génère **`dist\DocTranslateFR\DocTranslateFR.exe`**.
3. Copiez éventuellement votre dossier `data\models\` dans `dist\DocTranslateFR\data\models\` pour embarquer vos modèles hors-ligne déjà téléchargés !
