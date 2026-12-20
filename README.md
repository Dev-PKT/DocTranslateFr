---
title: DocTranslateFR (Web)
emoji: 📄
colorFrom: blue
colorTo: indigo
sdk: docker
app_port: 7860
pinned: false
---

# DocTranslateFR — Version Web (branche `web`)

Version **allégée pour l'hébergement cloud gratuit** (Render.com / Hugging Face Spaces / Docker) :
- **`/`** : page de présentation moderne avec comparatif Web vs Bureau (`static/landing.html`)
- **`/app`** : éditeur visuel complet PDF & Word (`static/index.html`)
- **Clés API IA dans le navigateur uniquement (`localStorage`)** : aucune clé API enregistrée côté serveur, bascule automatique multi-IA (Google Gemini, Groq, DeepL Free/Pro, OpenRouter, Mistral, OpenAI, Claude ou API compatible OpenAI)
- **Projets isolés par session privée** (`dtfr_session`, cookie `HttpOnly` / `SameSite=Lax` / `Secure` en HTTPS), nettoyés automatiquement après **24 h d'inactivité**
- **Zéro modèle local embarqué** : image Docker légère non-root, démarrage rapide, compatible Render Free (512 Mo RAM).

> Aucune variable d'environnement ni clé secrète n'est requise sur le serveur.  
> Pour la version **Windows `.exe`** avec tous les moteurs hors-ligne intégrés (Argos, NLLB-200, OPUS-MT Big) et sans landing page, consultez la branche **`desktop`**.

Consultez [DEPLOY.md](DEPLOY.md) pour déployer sur Render ou Hugging Face Spaces.

## Signature de code & Licence
- **Licence** : **AGPL-3.0** — voir [LICENSE](LICENSE) et [NOTICE](NOTICE).
- Free code signing provided by [SignPath.io](https://about.signpath.io/), certificate by [SignPath Foundation](https://signpath.org/).
