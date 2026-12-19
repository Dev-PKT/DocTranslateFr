# Héberger DocTranslateFR gratuitement

Votre site contient maintenant :
- **`/`** : la page de présentation moderne (`static/landing.html`)
- **`/app`** : l'éditeur complet PDF & Word (`static/index.html`)

> 🔒 **Sécurité garantie** : le `.gitignore` et `.dockerignore` excluent automatiquement `data/ai_config.json` (vos clés API personnelles), `data/projects/` (vos PDF/Word) et les gros modèles locaux. Rien de privé n'est jamais envoyé sur GitHub ni dans Docker.

---

## Option 1 — Hugging Face Spaces *(Recommandé : 2 vCPU & **16 Go RAM gratuits** !)*

Idéal pour faire tourner aussi les modèles hors-ligne (**OPUS-MT Big** & **NLLB-200**) sans limite de mémoire.

1. Créez un compte gratuit sur [huggingface.co](https://huggingface.co).
2. Allez dans **Spaces → Create new Space**.
3. Nommez-le `doctranslatefr`, choisissez **SDK : Docker** (Blank), **Hardware : CPU basic (Free)**, puis **Create Space**.
4. Importez le contenu du dossier `DocTranslateFR/` (sans `.venv/` ni `data/`) via Git ou l'interface web.
5. Ajoutez un bloc d'en-tête YAML dans `README.md` du Space :
   ```yaml
   ---
   title: DocTranslateFR
   sdk: docker
   app_port: 7860
   ---
   ```
6. Votre site est en ligne gratuitement sur `https://<votre-pseudo>-doctranslatefr.hf.space` !
   *(Ajoutez vos clés gratuites Gemini / Groq / DeepL en toute sécurité dans **Settings → Variables and secrets** du Space : `GEMINI_API_KEY`, `GROQ_API_KEY`, `DEEPL_API_KEY`, etc.)*

---

## Option 2 — Render.com *(Déploiement GitHub en 2 minutes)*

1. Créez un dépôt GitHub et poussez le dossier `DocTranslateFR/`.
2. Créez un compte gratuit sur [render.com](https://render.com).
3. Cliquez sur **New → Blueprint** (il détecte automatiquement `render.yaml` !) ou **New → Web Service → Docker**.
4. *(Optionnel)* Ajoutez vos variables d'environnement secrètes (`GEMINI_API_KEY`, `GROQ_API_KEY`, `DEEPL_API_KEY`).
5. Cliquez sur **Deploy** : votre site sera accessible gratuitement sur `https://doctranslatefr.onrender.com` !

> ⚠️ Sur Render gratuit, le serveur s'endort après 15 min d'inactivité (~30 s au premier réveil) et dispose de 512 Mo de RAM : utilisez plutôt le mode **☁️ IA Cloud** (Gemini / Groq / DeepL) sur Render, et préférez **Hugging Face Spaces (16 Go RAM)** si vous voulez aussi les moteurs hors-ligne intégrés.
