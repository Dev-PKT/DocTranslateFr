# Héberger DocTranslateFR Web gratuitement

La branche **`web`** contient :
- **`/`** : la page de présentation moderne avec comparatif Web vs Bureau (`static/landing.html`)
- **`/app`** : l'éditeur complet PDF & Word (`static/index.html`)

> 🔒 **Sécurité & confidentialité** :
> - Les **clés API IA** de chaque visiteur sont stockées **uniquement dans son navigateur (`localStorage`)** — jamais enregistrées sur le serveur.
> - Chaque visiteur dispose d'une **session isolée** (`dtfr_session`, cookie `HttpOnly` / `SameSite=Lax` / `Secure` en HTTPS) : les projets importés sont séparés par session (`data/sessions/<id>/projects/`) et nettoyés automatiquement après **24 h d'inactivité**.
> - Protection SSRF sur les URLs API personnalisées (`https://` public obligatoire), limite d'import de **50 Mo**, en-têtes de sécurité (`nosniff`, `DENY`, `no-store`).

---

## Option 1 — Render.com *(Déploiement GitHub en 2 minutes)*

1. Poussez la branche `web` sur GitHub : `git push origin web`.
2. Créez un compte gratuit sur [render.com](https://render.com).
3. Cliquez sur **New + → Web Service**, choisissez `Dev-PKT/DocTranslateFr`.
4. Vérifiez :
   - **Branch** : **`web`**
   - **Runtime** : **Docker**
   - **Instance Type** : **Free** (512 Mo RAM — parfait pour la version `web` allégée)
5. Cliquez sur **Create Web Service** (pas besoin de variables d'environnement : chaque utilisateur renseigne ses propres clés dans son navigateur).

> Sur Render gratuit, le serveur s'endort après 15 min d'inactivité (~30 s au premier réveil).

---

## Option 2 — Hugging Face Spaces *(2 vCPU & 16 Go RAM gratuits)*

1. Créez un compte gratuit sur [huggingface.co](https://huggingface.co).
2. Allez dans **Spaces → Create new Space** : `doctranslatefr`, **SDK : Docker** (Blank), **Hardware : CPU basic (Free)**.
3. Poussez la branche `web` vers le Space (`README.md` contient déjà l'en-tête YAML `sdk: docker` / `app_port: 7860`) :
   ```powershell
   git remote add hf https://huggingface.co/spaces/<VOTRE_PSEUDO>/doctranslatefr
   git push hf web:main
   ```
4. Votre site est en ligne sur `https://<votre-pseudo>-doctranslatefr.hf.space`.
