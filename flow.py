"""Workflow de l'agent de veille : état, nœuds, outils, agent et graphe LangGraph.

Ce module ne fait rien à l'import : les connexions (Supabase, OpenAI) sont créées
au premier besoin. On peut donc l'importer dans les tests sans clés d'API.
"""
import operator
import os
import re
import smtplib
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from functools import lru_cache
from typing import Annotated, Any, Dict, List, Optional, TypedDict

import feedparser
import numpy as np
import requests
from bs4 import BeautifulSoup
from langchain_core.tools import tool
from langgraph.graph import END, START, StateGraph

# Paramètres
JOURS_FRAICHEUR = 7            # on ne garde que les articles de moins de 7 jours
MAX_CARACTERES_ARTICLE = 3000  # limite du texte lu par lire_article (coût en tokens)
MODELE_LLM = "gpt-4o-mini"
RECURSION_LIMIT = 10           # nombre maximal d'étapes de l'agent par article
TENTATIVES_AGENT = 2           # nombre d'essais par article
SCORE_MIN_DIGEST = 4           # seuls les signaux de score 4 ou 5 vont dans le digest
MAX_POSTS_DIGEST = 5           # nombre maximal de brouillons de posts par e-mail
MODELE_EMBEDDINGS = "text-embedding-3-small"
SEUIL_DOUBLON = 0.85           # similarité cosinus à partir de laquelle deux titres sont des doublons

TYPES_AUTORISES = [
    "lancement_produit",
    "financement_ma",          # financement, fusions et acquisitions (M&A)
    "partenariat",
    "tarification",
    "recrutement_dirigeant",
    "incident_polemique",
    "decouverte",
    "autre",
]

EN_TETES = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/120.0 Safari/537.36"}


# L'état partagé
class VeilleState(TypedDict):
    sources: List[Dict[str, Any]]
    entreprises: List[Dict[str, Any]]
    articles: List[Dict[str, Any]]
    articles_retenus: List[Dict[str, Any]]
    resultats: List[Dict[str, Any]]
    erreurs: Annotated[List[str], operator.add]   # les erreurs s'accumulent au lieu de s'écraser


def etat_initial() -> VeilleState:
    return {"sources": [], "entreprises": [], "articles": [],
            "articles_retenus": [], "resultats": [], "erreurs": []}


# Connexions (créées une seule fois, au premier appel)
@lru_cache(maxsize=1)
def get_client():
    """Client Supabase partagé par les nœuds et les outils."""
    from supabase import create_client
    return create_client(os.environ["SUPABASE_URL"], os.environ["SUPABASE_API_KEY"])


# Nœuds déterministes (le workflow d'ingestion)
def charger_config(state: VeilleState):
    """Lit les sources et les entreprises actives dans Supabase."""
    try:
        client = get_client()
        sources = client.table("sources").select("*").eq("actif", True).execute().data
        entreprises = client.table("entreprises").select("*").eq("actif", True).execute().data
        return {"sources": sources, "entreprises": entreprises}
    except Exception as e:
        return {"erreurs": [f"Problème de connexion à la base de données : {e}"]}


def _date_iso(entree) -> Optional[str]:
    """Date d'un article RSS au format ISO, en UTC, ou None si le flux n'en donne pas."""
    if entree.get("published_parsed"):
        return datetime(*entree.published_parsed[:6], tzinfo=timezone.utc).isoformat()
    return None


def collecte(state: VeilleState):
    """Lit chaque flux RSS et renvoie les articles bruts."""
    articles, erreurs = [], []
    for source in state["sources"]:
        try:
            flux = feedparser.parse(source["url"])
            # feedparser ne lève pas d'erreur sur un flux refusé : il renvoie zéro entrée
            if not flux.entries:
                erreurs.append(f"Flux vide ou inaccessible : {source['nom']}")
                continue
            for entree in flux.entries:
                articles.append({
                    "titre": entree.get("title"),
                    "extrait": entree.get("summary"),
                    "lien": entree.get("link"),
                    "date": _date_iso(entree),
                    "source_nom": source["nom"],
                })
        except Exception as e:
            erreurs.append(f"Problème avec la source {source['nom']} : {e}")
    return {"articles": articles, "erreurs": erreurs}


def attribution(state: VeilleState):
    """Rattache chaque article à l'entreprise suivie dont il parle."""
    articles = []
    for article in state["articles"]:
        texte = ((article["titre"] or "") + " " + (article["extrait"] or "")).lower()
        entreprise_trouvee = None
        for entreprise in state["entreprises"]:
            termes = [entreprise["nom"]] + (entreprise.get("aliases") or [])
            if any(terme.lower() in texte for terme in termes):
                entreprise_trouvee = entreprise["nom"]
                break
        articles.append({**article, "entreprise": entreprise_trouvee})
    return {"articles": articles}


def filtre(state: VeilleState):
    """Garde les articles liés à une entreprise suivie et publiés récemment."""
    date_limite = datetime.now(timezone.utc) - timedelta(days=JOURS_FRAICHEUR)
    retenus = []
    for article in state["articles"]:
        if article["entreprise"] is None:
            continue
        # Choix : un article sans date est gardé, pour ne pas perdre une actualité
        if article["date"] and datetime.fromisoformat(article["date"]) < date_limite:
            continue
        retenus.append(article)
    return {"articles_retenus": retenus}


def signature(titre: Optional[str]) -> str:
    """Nettoie un titre pour comparer deux articles malgré de petites différences."""
    texte = (titre or "").lower()
    texte = texte.split(" - ")[0]                  # retire le nom du journal ajouté à la fin
    texte = re.sub(r"[^a-z0-9 ]", " ", texte)      # garde lettres, chiffres et espaces
    return " ".join(texte.split())


def dedup(state: VeilleState):
    """Supprime le même article publié par plusieurs sources."""
    deja_vus, uniques = set(), []
    for article in state["articles_retenus"]:
        cle = (article["entreprise"], signature(article["titre"]))
        if cle in deja_vus:
            continue
        deja_vus.add(cle)
        uniques.append(article)
    return {"articles_retenus": uniques}


def exclure_deja_traites(state: VeilleState):
    """Retire les articles déjà enregistrés dans la table signaux lors d'un run précédent."""
    try:
        lignes = get_client().table("signaux").select("lien").execute().data
        liens_deja_traites = {ligne["lien"] for ligne in lignes}
    except Exception as e:
        # On garde tous les articles plutôt que de tout perdre
        return {"erreurs": [f"Lecture des signaux existants impossible : {e}"]}
    nouveaux = [a for a in state["articles_retenus"] if a["lien"] not in liens_deja_traites]
    return {"articles_retenus": nouveaux}


# Dédup sémantique
@lru_cache(maxsize=1)
def get_embeddings():
    from langchain_openai import OpenAIEmbeddings
    return OpenAIEmbeddings(model=MODELE_EMBEDDINGS)


def normaliser(vecteurs) -> np.ndarray:
    """Ramène chaque vecteur à une longueur de 1 : le produit scalaire devient la similarité cosinus."""
    matrice = np.array(vecteurs, dtype=float)
    if matrice.size == 0:
        return matrice.reshape(0, 0)
    return matrice / np.linalg.norm(matrice, axis=1, keepdims=True)


def indices_doublons(nouveaux, existants, seuil: float = SEUIL_DOUBLON) -> set:
    """Indices des nouveaux articles trop proches d'un article existant ou d'un nouvel article précédent.

    Fonction pure, testable sans appel à l'API : elle reçoit directement les vecteurs.
    """
    nouveaux, existants = normaliser(nouveaux), normaliser(existants)
    a_ecarter = set()
    for i, vecteur in enumerate(nouveaux):
        if len(existants) and (existants @ vecteur).max() >= seuil:
            a_ecarter.add(i)
            continue
        gardes_avant = [j for j in range(i) if j not in a_ecarter]
        if gardes_avant and (nouveaux[gardes_avant] @ vecteur).max() >= seuil:
            a_ecarter.add(i)
    return a_ecarter


def titres_recents() -> List[str]:
    """Titres des signaux enregistrés ces 7 derniers jours."""
    depuis = (datetime.now(timezone.utc) - timedelta(days=JOURS_FRAICHEUR)).isoformat()
    lignes = (get_client().table("signaux").select("titre")
              .gte("date_enregistrement", depuis).execute().data)
    return [ligne["titre"] for ligne in lignes]


def dedup_semantique(state: VeilleState):
    """Écarte les articles qui racontent le même événement qu'un autre, même avec un titre différent."""
    articles = state["articles_retenus"]
    if not articles:
        return {}
    try:
        modele = get_embeddings()
        vecteurs_nouveaux = modele.embed_documents([a["titre"] or "" for a in articles])
        recents = titres_recents()
        vecteurs_existants = modele.embed_documents(recents) if recents else []
    except Exception as e:
        # En cas de souci, on garde tous les articles : au pire, un doublon sera analysé
        return {"erreurs": [f"Dédup sémantique ignorée : {e}"]}

    a_ecarter = indices_doublons(vecteurs_nouveaux, vecteurs_existants)
    gardes = [a for i, a in enumerate(articles) if i not in a_ecarter]
    return {"articles_retenus": gardes}


# Outils de l'agent
@tool
def lire_article(lien: str) -> str:
    """Lit le texte complet d'un article à partir de son lien.

    À utiliser quand le titre et l'extrait ne suffisent pas pour comprendre
    de quoi parle l'article ou pour juger de son importance.

    Args:
        lien: l'adresse web (URL) de l'article.
    """
    try:
        reponse = requests.get(lien, headers=EN_TETES, timeout=15)
        if reponse.status_code != 200:
            return f"Impossible de lire l'article (code HTTP {reponse.status_code})."
        soup = BeautifulSoup(reponse.content, "html.parser")
        for balise in soup(["script", "style", "nav", "header", "footer"]):
            balise.decompose()
        texte = " ".join(soup.get_text(" ", strip=True).split())
        if not texte:
            return "La page ne contient aucun texte lisible."
        return texte[:MAX_CARACTERES_ARTICLE]
    except Exception as e:
        return f"Erreur lors de la lecture de l'article : {e}"


@tool
def historique_entreprise(entreprise: str) -> str:
    """Donne les 5 derniers signaux enregistrés pour une entreprise.

    À utiliser pour savoir si une actualité est nouvelle ou si elle prolonge
    un événement déjà connu (par exemple une deuxième annonce sur le même produit).

    Args:
        entreprise: le nom exact de l'entreprise, par exemple "OpenAI" ou "Anthropic".
    """
    try:
        signaux = (
            get_client().table("signaux")
            .select("date_publication, type_evenement, titre")
            .eq("entreprise", entreprise)
            .order("date_publication", desc=True)
            .limit(5)
            .execute()
            .data
        )
        if not signaux:
            return f"Aucun signal enregistré pour {entreprise}."
        lignes = [
            f"- {s['date_publication'][:10] if s['date_publication'] else 'date inconnue'}"
            f" | {s['type_evenement']} | {s['titre']}"
            for s in signaux
        ]
        return f"Derniers signaux pour {entreprise} :\n" + "\n".join(lignes)
    except Exception as e:
        return f"Erreur lors de la lecture de l'historique : {e}"


def valider_signal(type_evenement: str, score_importance: int) -> Optional[str]:
    """Renvoie un message d'erreur si le signal est invalide, sinon None."""
    if type_evenement not in TYPES_AUTORISES:
        return (f"Type d'événement invalide : '{type_evenement}'. "
                f"Valeurs acceptées : {', '.join(TYPES_AUTORISES)}.")
    if not 1 <= score_importance <= 5:
        return f"Score invalide : {score_importance}. Le score doit être un entier entre 1 et 5."
    return None


@tool
def enregistrer_signal(
    lien: str,
    titre: str,
    entreprise: str,
    type_evenement: str,
    score_importance: int,
    resume: str,
    justification: str,
    date_publication: Optional[str] = None,
) -> str:
    """Enregistre le résultat de l'analyse d'un article dans la base.

    À appeler une seule fois par article, à la fin de l'analyse.

    Args:
        lien: l'adresse de l'article, telle qu'elle a été fournie.
        titre: le titre de l'article.
        entreprise: le nom de l'entreprise concernée, par exemple "OpenAI".
        type_evenement: une seule valeur parmi :
            - lancement_produit : nouveau produit, modèle ou fonctionnalité mis à disposition
            - financement_ma : levée de fonds, introduction en Bourse, fusion ou acquisition
            - partenariat : accord ou collaboration avec une autre organisation
            - tarification : changement de prix ou d'offre commerciale
            - recrutement_dirigeant : arrivée ou départ d'un dirigeant
            - incident_polemique : panne, faille, procès, controverse
            - decouverte : résultat scientifique ou technique nouveau (problème résolu,
              record sur un benchmark, publication de recherche marquante)
            - autre : tout le reste
        score_importance: entier de 1 (actualité anecdotique) à 5 (événement majeur).
        resume: deux phrases maximum, en français, fidèles à l'article.
        justification: une phrase qui explique le score donné.
        date_publication: la date de l'article telle qu'elle a été fournie, si elle est connue.
    """
    erreur = valider_signal(type_evenement, score_importance)
    if erreur:
        return erreur
    try:
        get_client().table("signaux").upsert(
            {
                "lien": lien,
                "titre": titre,
                "entreprise": entreprise,
                "type_evenement": type_evenement,
                "score_importance": score_importance,
                "resume": resume,
                "justification": justification,
                "date_publication": date_publication,
            },
            on_conflict="lien",
        ).execute()
        return f"Signal enregistré pour {entreprise} : {titre} (score {score_importance})."
    except Exception as e:
        return f"Erreur lors de l'enregistrement du signal : {e}"


OUTILS = [lire_article, historique_entreprise, enregistrer_signal]


# L'agent analyste
PROMPT_SYSTEME = """Tu es analyste en veille concurrentielle sur le secteur de l'intelligence artificielle.

On te donne un article concernant une entreprise suivie. Ta mission : qualifier cet article
et enregistrer ton analyse.

Démarche :
1. Consulte l'historique de l'entreprise avec historique_entreprise, pour savoir si l'actualité
   est nouvelle ou prolonge un événement déjà connu.
2. Si le titre et l'extrait ne suffisent pas pour juger, lis l'article complet avec lire_article.
3. Vérifie que l'entreprise est bien le sujet principal de l'article. Si elle n'est que citée,
   donne un score de 1.
4. Termine obligatoirement par un seul appel à enregistrer_signal.
5. Après l'appel à enregistrer_signal, réponds uniquement : Terminé

Barème du score d'importance :
- 5 : événement majeur (levée de fonds ou acquisition importante, lancement d'un modèle phare, grande découverte)
- 4 : annonce importante (nouveau produit, partenariat stratégique, changement de dirigeant)
- 3 : actualité notable (nouvelle fonctionnalité, changement de tarif, partenariat secondaire)
- 2 : actualité mineure (mise à jour, déclaration, événement interne)
- 1 : l'entreprise est seulement citée, ou l'article n'apporte rien de nouveau

Règles :
- Le résumé tient en deux phrases maximum, en français, et décrit uniquement les faits présents
  dans l'article. N'invente rien.
- La justification explique le score en une phrase, en citant le niveau du barème.
- Reprends le lien et la date de publication exactement tels qu'ils te sont fournis.
"""


@lru_cache(maxsize=1)
def get_llm():
    """Modèle de langage partagé par l'agent et le digest."""
    from langchain_openai import ChatOpenAI
    return ChatOpenAI(model=MODELE_LLM, temperature=0.2)


@lru_cache(maxsize=1)
def get_agent():
    """Crée l'agent analyste une seule fois (boucle raisonner -> agir -> observer)."""
    from langchain.agents import create_agent
    return create_agent(model=get_llm(), tools=OUTILS, system_prompt=PROMPT_SYSTEME)


def formater_article(article: Dict[str, Any]) -> str:
    """Présente un article sous forme de texte lisible pour l'agent."""
    return (
        f"Entreprise : {article['entreprise']}\n"
        f"Titre : {article['titre']}\n"
        f"Extrait : {article['extrait'] or 'aucun extrait'}\n"
        f"Lien : {article['lien']}\n"
        f"Date de publication : {article['date'] or 'inconnue'}"
    )


def signal_enregistre(messages) -> bool:
    """Vrai si l'outil enregistrer_signal a confirmé l'enregistrement."""
    return any(
        getattr(m, "name", None) == "enregistrer_signal"
        and str(m.content).startswith("Signal enregistré")
        for m in messages
    )


def analyser(state: VeilleState):
    """Fait analyser chaque article retenu par l'agent, avec une seconde tentative si besoin."""
    agent = get_agent()
    resultats, erreurs = [], []

    for article in state["articles_retenus"]:
        derniere_erreur = "l'agent s'est arrêté sans enregistrer"
        for tentative in range(TENTATIVES_AGENT):
            try:
                reponse = agent.invoke(
                    {"messages": [("user", formater_article(article))]},
                    {"recursion_limit": RECURSION_LIMIT},
                )
                if signal_enregistre(reponse["messages"]):
                    resultats.append({"titre": article["titre"], "entreprise": article["entreprise"],
                                      "statut": "enregistré", "tentatives": tentative + 1})
                    break
            except Exception as e:
                derniere_erreur = str(e)
        else:
            # Exécuté seulement si aucune tentative n'a fait de 'break'
            erreurs.append(f"Échec de l'analyse de '{article['titre']}' : {derniere_erreur}")

    return {"resultats": resultats, "erreurs": erreurs}


# Le digest quotidien (e-mail)
PROMPT_POST = """Tu rédiges un brouillon de post LinkedIn en français, à partir d'une actualité de l'IA.

Contraintes :
- 4 à 6 lignes, ton professionnel et naturel, à la première personne
- une première phrase qui accroche, puis les faits, puis une courte réflexion personnelle
- uniquement les faits fournis ci-dessous, reformulés avec tes mots : ne recopie pas l'article
- termine par le lien de l'article, puis au plus 3 hashtags

Actualité :
Entreprise : {entreprise}
Titre : {titre}
Résumé : {resume}
Lien : {lien}
"""


def selectionner_signaux_du_jour() -> List[Dict[str, Any]]:
    """Lit les signaux importants enregistrés depuis 24 heures, du plus au moins important."""
    depuis = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat()
    return (
        get_client().table("signaux")
        .select("titre, entreprise, type_evenement, score_importance, resume, lien")
        .gte("date_enregistrement", depuis)            # SQL : WHERE date_enregistrement >= depuis
        .gte("score_importance", SCORE_MIN_DIGEST)
        .order("score_importance", desc=True)
        .limit(MAX_POSTS_DIGEST)
        .execute()
        .data
    )


def rediger_post(signal: Dict[str, Any]) -> str:
    """Demande au LLM un brouillon de post LinkedIn pour un signal."""
    return get_llm().invoke(PROMPT_POST.format(**signal)).content


def construire_email(signaux: List[Dict[str, Any]], posts: List[str],
                     bilan: Dict[str, int], erreurs: List[str]) -> tuple:
    """Assemble le sujet et le corps de l'e-mail (fonction pure, testable sans réseau)."""
    date = datetime.now(timezone.utc).strftime("%d/%m/%Y")
    if signaux:
        sujet = f"Veille IA du {date} : {len(signaux)} actualité(s) importante(s)"
    else:
        sujet = f"Veille IA du {date} : rien de majeur aujourd'hui"

    lignes = ["Bonjour,", ""]
    for numero, (signal, post) in enumerate(zip(signaux, posts), start=1):
        lignes += [
            f"{numero}. {signal['entreprise']} : {signal['titre']} (score {signal['score_importance']}/5)",
            signal["lien"],
            "",
            "Proposition de post :",
            post,
            "",
            "",
        ]
    if not signaux:
        lignes += ["Aucune actualité de score 4 ou 5 dans les dernières 24 heures.", ""]

    lignes += ["Bilan du run :",
               f"Articles collectés : {bilan['collectes']}",
               f"Nouveaux articles analysés : {bilan['analyses']}"]
    if erreurs:
        lignes.append(f"Erreurs ({len(erreurs)}) :")
        lignes += [f"  - {e}" for e in erreurs]
    return sujet, "\n".join(lignes)


def envoyer_email(sujet: str, corps: str) -> None:
    """Envoie l'e-mail via Gmail (mot de passe d'application obligatoire)."""
    expediteur = os.environ["GMAIL_USER"]
    message = EmailMessage()
    message["Subject"] = sujet
    message["From"] = expediteur
    message["To"] = os.environ.get("DIGEST_TO") or expediteur   # par défaut : à soi-même
    message.set_content(corps)

    with smtplib.SMTP_SSL("smtp.gmail.com", 465) as serveur:
        serveur.login(expediteur, os.environ["GMAIL_APP_PASSWORD"])
        serveur.send_message(message)


def lignes_brouillons(signaux: List[Dict[str, Any]], posts: List[str]) -> List[Dict[str, Any]]:
    """Prépare les lignes à insérer dans la table posts (fonction pure, testable sans réseau).
    Les brouillons qui ont échoué ne sont pas gardés."""
    return [
        {
            "lien_signal": signal["lien"],
            "entreprise": signal["entreprise"],
            "titre": signal["titre"],
            "texte": post,
        }
        for signal, post in zip(signaux, posts)
        if not post.startswith("(brouillon indisponible")
    ]


def enregistrer_brouillons(lignes: List[Dict[str, Any]]) -> None:
    """Range les brouillons dans Supabase pour pouvoir les publier ensuite avec publier.py."""
    if lignes:
        get_client().table("posts").insert(lignes).execute()


def digest(state: VeilleState):
    """Envoie chaque matin un e-mail avec les actualités importantes et des brouillons de posts,
    et garde ces brouillons en base pour la publication."""
    erreurs = []
    try:
        signaux = selectionner_signaux_du_jour()
    except Exception as e:
        return {"erreurs": [f"Impossible de lire les signaux du jour : {e}"]}

    posts = []
    for signal in signaux:
        try:
            posts.append(rediger_post(signal))
        except Exception as e:
            posts.append(f"(brouillon indisponible : {e})")

    # Un souci d'enregistrement ne doit pas empêcher l'e-mail de partir
    try:
        enregistrer_brouillons(lignes_brouillons(signaux, posts))
    except Exception as e:
        erreurs.append(f"Brouillons non enregistrés : {e}")

    if not os.environ.get("GMAIL_USER") or not os.environ.get("GMAIL_APP_PASSWORD"):
        erreurs.append("Digest non envoyé : GMAIL_USER ou GMAIL_APP_PASSWORD manquant.")
        return {"erreurs": erreurs}
    try:
        bilan = {"collectes": len(state["articles"]), "analyses": len(state["resultats"])}
        sujet, corps = construire_email(signaux, posts, bilan, state["erreurs"] + erreurs)
        envoyer_email(sujet, corps)
    except Exception as e:
        erreurs.append(f"Échec de l'envoi du digest : {e}")
    return {"erreurs": erreurs}


# Le graphe
def suite_apres_exclusion(state: VeilleState):
    """Routeur : analyse s'il reste des articles nouveaux, sinon passe directement au digest."""
    return "analyser" if state["articles_retenus"] else "digest"


def construire_graphe():
    """Assemble les nœuds en un graphe LangGraph et le compile."""
    workflow = StateGraph(VeilleState)

    workflow.add_node("charger_config", charger_config)
    workflow.add_node("collecte", collecte)
    workflow.add_node("attribution", attribution)
    workflow.add_node("filtre", filtre)
    workflow.add_node("dedup", dedup)
    workflow.add_node("exclure_deja_traites", exclure_deja_traites)
    workflow.add_node("dedup_semantique", dedup_semantique)
    workflow.add_node("analyser", analyser)
    workflow.add_node("digest", digest)

    workflow.add_edge(START, "charger_config")
    workflow.add_edge("charger_config", "collecte")
    workflow.add_edge("collecte", "attribution")
    workflow.add_edge("attribution", "filtre")
    workflow.add_edge("filtre", "dedup")
    workflow.add_edge("dedup", "exclure_deja_traites")
    workflow.add_edge("exclure_deja_traites", "dedup_semantique")
    workflow.add_conditional_edges("dedup_semantique", suite_apres_exclusion, ["analyser", "digest"])
    workflow.add_edge("analyser", "digest")
    workflow.add_edge("digest", END)

    return workflow.compile()