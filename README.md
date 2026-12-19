---
title: DocTranslateFR
emoji: 📄
colorFrom: blue
colorTo: indigo
sdk: docker
app_port: 7860
pinned: false
---

# DocTranslateFR

Studio de traduction de fichiers **PDF** et **Word (`.docx`)** vers le français en conservant exactement la mise en page, les images, les couleurs, les polices, le gras, l'italique et les logos écrits.

- **`/`** : page de présentation moderne
- **`/app`** : éditeur visuel interactif (déplacement en groupe, lasso, verrouillage *Original intact*, `Auto-fit`, `Ctrl+Z`, multi-IA à bascule automatique et moteurs neuronaux hors-ligne)

## Variables d'environnement optionnelles (recommandé)
Ajoutez vos clés API gratuites/payantes dans les secrets de votre hébergeur :
- `GEMINI_API_KEY` (Google Gemini)
- `GROQ_API_KEY` (Groq)
- `DEEPL_API_KEY` (DeepL Free / Pro)
- `OPENROUTER_API_KEY` (OpenRouter)
- `MISTRAL_API_KEY` (Mistral AI)
- `OPENAI_API_KEY` (OpenAI)
- `ANTHROPIC_API_KEY` (Anthropic Claude)

Consultez `DEPLOY.md` pour les instructions de déploiement sur **Hugging Face Spaces** et **Render.com**.
