# DocTranslate FR

**Traduisez vos documents PDF et Word sans casser leur mise en page.**

DocTranslate FR est une application de traduction automatique qui préserve la structure originale de vos documents : titres, paragraphes, tableaux, zones de texte et visuels restent à leur place, seul le texte est traduit. Les logos sont détectés et conservés intacts.

🌐 **Version web :** https://doctranslatefr.onrender.com/
💻 **Version desktop Windows :** https://doctranslatefr.onrender.com/ ou disponible dans les [Releases GitHub](../../releases)

![Comparaison côte à côte d'un document original et de sa traduction](assets/comparaison-cote-a-cote.png)

---

## Deux versions, deux usages

| | 🌐 Version web | 💻 Version desktop (Windows) |
|---|---|---|
| **Accès** | Directement dans le navigateur, rien à installer | Installeur `.exe`, installation simple et rapide |
| **Moteur de traduction** | Votre propre clé API (IA de votre choix), ou LM Studio / Ollama en local | Moteurs de traduction préinstallés, plus votre clé API si vous le souhaitez |
| **Connexion** | Nécessite une connexion pour l'API choisie | **100 % local et hors ligne** possible |
| **Gros documents** | Adaptée aux documents courants | Support renforcé des gros documents |
| **Prix** | Gratuit | Gratuit |

> ⏳ La version web est hébergée sur un plan gratuit : le premier chargement peut prendre un peu de temps, c'est normal, aucune inquiétude.

---

## Fonctionnalités

### Traduction fidèle à la mise en page
- Préservation de la structure originale du document (PDF et Word)
- Détection et conservation des logos et visuels, laissés intacts
- **Auto-fit** : les textes traduits sont automatiquement ajustés à leurs zones d'origine sur le document

### Édition manuelle après traduction
- Comparaison côte à côte entre l'original et la traduction
- Déplacer ou réécrire les zones de texte traduites
- Remettre un bloc de texte dans sa version originale en un clic
- Sélection et édition de plusieurs blocs de texte à la fois

### Pensé pour les vrais documents
- **Mémoire de traduction** : les passages répétés dans le document ne sont traduits qu'une seule fois, puis réutilisés — gain de temps et cohérence des termes
- **Sauvegarde automatique tous les 10 blocs traduits** : en cas de problème, vous ne perdez pas tout votre travail
- **Bascule automatique** (version desktop) : si votre clé API atteint sa limite, le moteur de traduction préinstallé prend le relais automatiquement

### Flexibilité des moteurs
- Votre propre clé API pour l'IA de traduction de votre choix
- LM Studio et Ollama en local
- Moteurs préinstallés dans la version desktop, pour rester entièrement hors ligne

---

## Confidentialité et sécurité

- **Vos clés API ne transitent par aucun serveur** : elles restent dans votre navigateur (version web) ou dans votre application (version desktop).
- Avec la version desktop et les moteurs préinstallés, vos documents peuvent être traduits **entièrement en local, sans connexion**.

---

## Utilisation

### Version web
1. Ouvrez https://doctranslatefr.onrender.com/
2. Renseignez votre clé API, ou connectez votre instance locale LM Studio / Ollama.
3. Importez votre document PDF ou Word.
4. Vérifiez le résultat en comparaison côte à côte, ajustez les blocs si besoin, puis exportez votre document traduit.

### Version desktop (Windows)
1. Téléchargez l'installeur depuis le site ou les [Releases GitHub](../../releases).
2. Installez l'application.
3. Importez votre document, choisissez le moteur (préinstallé, clé API, LM Studio ou Ollama), et lancez la traduction.
4. Éditez les blocs si nécessaire, puis exportez.

---

## À propos du projet

Bonjour ! J'ai créé cette application avec l'aide de l'IA. Le projet est tout frais et sûrement pas parfait, mais déjà très pratique et sécurisé.

Mon but était de proposer un outil pratique et **100 % gratuit**. C'est pourquoi le site est hébergé sur un plan gratuit, avec parfois un petit temps de démarrage.

N'hésitez pas à le tester et à me fournir des retours : bugs, idées, documents qui passent mal… tout retour est bienvenu ! 😁

---

## Licence

Ce projet est distribué sous licence **GNU Affero General Public License v3.0 (AGPL-3.0)** : voir le fichier [LICENSE](LICENSE).

Vous pouvez l'utiliser, le modifier et le redistribuer librement, y compris commercialement, à condition que toute version modifiée distribuée ou proposée en ligne comme service reste open source sous la même licence, avec son code source accessible.

Les bibliothèques et modèles tiers utilisés restent soumis à leurs licences respectives : voir le fichier [NOTICE](NOTICE).
