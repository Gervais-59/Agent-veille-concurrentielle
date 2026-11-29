# Agent de veille concurrentielle

Un agent IA qui suit chaque jour l'actualité de sept entreprises de l'intelligence artificielle (OpenAI, Anthropic, Mistral AI, Google DeepMind, Meta AI, Hugging Face, Cohere), qualifie chaque information et m'envoie chaque matin un e-mail avec les actualités importantes et des propositions de posts LinkedIn.

Le projet est construit avec LangGraph. Il associe un workflow classique pour la partie prévisible (collecter, filtrer, dédoublonner) et un agent pour la partie qui demande du jugement (comprendre un article et décider de son importance).

## Fonctionnement

```mermaid
flowchart TD
    A[charger_config] --> B[collecte]
    B --> C[attribution]
    C --> D[filtre]
    D --> E[dedup]
    E --> F[exclure_deja_traites]
    F --> G[dedup_semantique]
    G -->|nouveaux articles| H[analyser]
    G -->|rien de nouveau| I[digest]
    H --> I
    I --> J((fin))
```

1. **charger_config** lit dans Supabase la liste des entreprises suivies et des flux RSS à lire. Changer de secteur revient à changer des lignes en base, sans toucher au code.
2. **collecte** télécharge les flux RSS. Un flux en panne n'empêche pas la lecture des autres.
3. **attribution** rattache chaque article à une entreprise, en cherchant son nom ou ses alias (« Claude » pour Anthropic, « Gemini » pour Google DeepMind…).
4. **filtre** ne garde que les articles liés à une entreprise suivie et publiés depuis moins de 7 jours.
5. **dedup** supprime le même article publié par deux sources (titres identiques une fois nettoyés).
6. **exclure_deja_traites** retire les articles déjà analysés lors d'un run précédent, pour ne pas payer deux fois le même article.
7. **dedup_semantique** compare les titres par embeddings, pour repérer le même événement raconté par plusieurs journaux avec des titres différents.
8. **analyser** confie chaque article restant à l'agent analyste (voir plus bas).
9. **digest** envoie un e-mail récapitulatif avec les actualités de score 4 ou 5 et un brouillon de post pour chacune.

Après la dédup sémantique, un routeur choisit la suite : s'il n'y a aucun article nouveau, le graphe passe directement au digest, sans réveiller l'agent.

## L'agent analyste

L'agent reçoit un article à la fois et dispose de trois outils :

| Outil | Rôle |
|---|---|
| `historique_entreprise` | Lire les derniers signaux de l'entreprise, pour savoir si l'actualité est nouvelle ou prolonge un événement connu |
| `lire_article` | Lire le texte complet quand le titre et l'extrait ne suffisent pas |
| `enregistrer_signal` | Enregistrer l'analyse finale : type d'événement, score d'importance de 1 à 5, résumé, justification |

C'est l'agent qui décide quels outils appeler et dans quel ordre. Deux articles ne suivent donc pas le même chemin : pour un titre clair (« OpenAI lève 10 milliards »), il enregistre directement ; pour un article ambigu, il va lire la page et peut constater que l'entreprise n'est que citée, ce qu'une recherche par mots-clés ne peut pas voir.

Quelques choix de robustesse :
- un outil ne lève jamais d'exception, il renvoie un message d'erreur que l'agent lit et prend en compte ;
- `enregistrer_signal` vérifie le type d'événement et le score avant d'écrire, et explique à l'agent ce qu'il doit corriger ;
- chaque article a droit à une seconde tentative, et l'agent est limité à 10 étapes pour ne jamais boucler indéfiniment.

## Résultats

### Évaluation de l'agent

J'ai comparé les décisions de l'agent à mon propre jugement, sur 23 articles annotés à la main sans regarder ses réponses :

| Mesure | Résultat |
|---|---|
| Type d'événement correct | 77 % |
| Écart moyen sur le score d'importance (échelle de 1 à 5) | 0,61 point |
| Articles où l'entreprise n'est que citée, correctement repérés | 88 % (7 sur 8) |

L'échantillon est petit : un article de plus ou de moins fait varier l'exactitude de plusieurs points. Une partie des erreurs de type vient aussi de l'ajout de la catégorie `decouverte` après l'analyse de certains articles.

### Calibration de la dédup sémantique

Le seuil de similarité a été choisi sur les signaux enregistrés. À 0,75, les doublons les plus nets sont éliminés (scores de 0,76 à 0,84) sans fusionner d'articles différents (le premier faux doublon est à 0,74). Un vrai doublon reste à 0,70 : comparer les titres seuls ne suffit pas toujours, et comparer aussi les extraits est la prochaine piste.

## Stack

Python, LangGraph, LangChain, OpenAI (gpt-4o-mini et text-embedding-3-small), Supabase (PostgreSQL), feedparser, pytest, GitHub Actions.

## Installation

1. Créer un projet Supabase et exécuter `setup.sql` dans l'éditeur SQL : il crée les tables et y insère la configuration (entreprises et flux RSS).
2. Installer les dépendances :
   ```bash
   uv sync            # ou : pip install -r requirements.txt
   ```
3. Copier `.env.example` en `.env` et renseigner les clés : OpenAI, Supabase, et un mot de passe d'application Gmail pour le digest.

## Utilisation

```bash
uv run main.py                  # lance la veille complète
uv run main.py --graphe         # enregistre aussi le schéma du graphe dans graphe.png
uv run -m pytest test.py -q     # tests rapides, sans réseau ni clé d'API
uv run evaluate.py              # évalue l'agent sur les signaux annotés
uv run calibrer_seuil.py        # affiche les paires de titres les plus proches
```

## Déploiement

La veille tourne chaque matin avec GitHub Actions (`.github/workflows/veille.yml`). Le workflow installe le projet, lance les tests, puis la veille. Les clés sont stockées dans les secrets du dépôt : `OPENAI_API_KEY`, `SUPABASE_URL`, `SUPABASE_API_KEY`, `GMAIL_USER`, `GMAIL_APP_PASSWORD`.

Un Dockerfile est fourni pour un déploiement sur une autre plateforme.

## Organisation du code

| Fichier | Contenu |
|---|---|
| `flow.py` | L'état, les nœuds, les outils, l'agent et le graphe |
| `main.py` | Le point d'entrée : charge la configuration, lance le graphe et affiche un bilan |
| `test.py` | Les tests des nœuds, avec de fausses données |
| `evaluate.py` | L'évaluation de l'agent face aux annotations humaines |
| `calibrer_seuil.py` | L'aide au choix du seuil de la dédup sémantique |
| `setup.sql` | La création et le remplissage de la base |

## Limites et pistes

- L'attribution par mots-clés rattache parfois un article à une entreprise seulement citée. L'agent corrige la plupart de ces cas en donnant un score de 1, mais l'analyse est quand même payée.
- Un article qui cite deux entreprises n'est rattaché qu'à la première trouvée.
- La dédup sémantique compare les titres ; ajouter l'extrait devrait mieux séparer les vrais doublons des articles voisins.
- Les flux Google News sont désactivés : ils renvoient des erreurs 429 dès qu'on les interroge plusieurs fois de suite.
- Prochaine étape envisagée : un bouton de validation dans le digest pour publier un post sur LinkedIn sans copier-coller, en gardant une validation humaine.
