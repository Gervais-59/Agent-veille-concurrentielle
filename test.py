"""Tests de l'agent de veille.

    python -m pytest test.py -v              # tests rapides, sans réseau ni clé d'API
    python -m pytest test.py -v -m reseau    # tests qui appellent Internet, Supabase ou OpenAI

Les tests rapides utilisent de fausses données : ils vérifient la logique de chaque nœud
sans dépendre des flux RSS du jour.
"""
from datetime import datetime, timedelta, timezone

import pytest
from langgraph.graph import END

import flow


def article(**champs):
    """Fabrique un faux article avec des valeurs par défaut."""
    base = {"titre": "Titre", "extrait": None, "lien": "https://exemple.com/a",
            "date": None, "source_nom": "Test", "entreprise": None}
    return {**base, **champs}


ENTREPRISES = [
    {"nom": "OpenAI", "aliases": ["ChatGPT", "GPT-5"]},
    {"nom": "Anthropic", "aliases": ["Claude"]},
]


# attribution
def test_attribution_par_nom():
    etat = {"articles": [article(titre="OpenAI lève 10 milliards")], "entreprises": ENTREPRISES}
    assert flow.attribution(etat)["articles"][0]["entreprise"] == "OpenAI"


def test_attribution_par_alias_dans_extrait():
    etat = {"articles": [article(titre="Nouveau modèle", extrait="Claude devient plus rapide")],
            "entreprises": ENTREPRISES}
    assert flow.attribution(etat)["articles"][0]["entreprise"] == "Anthropic"


def test_attribution_sans_entreprise():
    etat = {"articles": [article(titre="La météo de demain")], "entreprises": ENTREPRISES}
    assert flow.attribution(etat)["articles"][0]["entreprise"] is None


def test_attribution_ne_modifie_pas_l_original():
    original = article(titre="OpenAI annonce")
    flow.attribution({"articles": [original], "entreprises": ENTREPRISES})
    assert original["entreprise"] is None


# filtre
def test_filtre():
    maintenant = datetime.now(timezone.utc)
    etat = {"articles": [
        article(lien="recent", entreprise="OpenAI", date=(maintenant - timedelta(days=1)).isoformat()),
        article(lien="ancien", entreprise="OpenAI", date=(maintenant - timedelta(days=30)).isoformat()),
        article(lien="sans_date", entreprise="OpenAI", date=None),
        article(lien="hors_sujet", entreprise=None, date=maintenant.isoformat()),
    ]}
    liens = [a["lien"] for a in flow.filtre(etat)["articles_retenus"]]
    assert liens == ["recent", "sans_date"]


# dédup
def test_signature_ignore_journal_et_ponctuation():
    assert flow.signature("OpenAI lance GPT-5") == flow.signature("OpenAI lance GPT-5 ! - Le Monde")


def test_signature_titre_vide():
    assert flow.signature(None) == ""


def test_dedup():
    etat = {"articles_retenus": [
        article(lien="a", entreprise="OpenAI", titre="OpenAI lance GPT-5"),
        article(lien="b", entreprise="OpenAI", titre="OpenAI lance GPT-5 - Le Monde"),
        article(lien="c", entreprise="Anthropic", titre="OpenAI lance GPT-5"),
    ]}
    liens = [a["lien"] for a in flow.dedup(etat)["articles_retenus"]]
    assert liens == ["a", "c"]   # même titre mais autre entreprise : gardé


# dédup sémantique (vecteurs fabriqués à la main, sans appel à l'API)
def test_doublon_avec_un_signal_existant():
    nouveaux = [[1.0, 0.0], [0.0, 1.0]]
    existants = [[0.99, 0.05]]                 # presque identique au premier nouvel article
    assert flow.indices_doublons(nouveaux, existants, seuil=0.9) == {0}


def test_doublon_entre_nouveaux_articles():
    nouveaux = [[1.0, 0.0], [0.98, 0.1], [0.0, 1.0]]
    assert flow.indices_doublons(nouveaux, [], seuil=0.9) == {1}   # on garde le premier des deux


def test_aucun_doublon():
    assert flow.indices_doublons([[1.0, 0.0], [0.0, 1.0]], [], seuil=0.9) == set()


def test_dedup_semantique_sans_article_n_appelle_pas_l_api():
    assert flow.dedup_semantique({"articles_retenus": []}) == {}


# routeur
def test_routeur_avec_articles():
    assert flow.suite_apres_exclusion({"articles_retenus": [article()]}) == "analyser"


def test_routeur_sans_article_va_au_digest():
    assert flow.suite_apres_exclusion({"articles_retenus": []}) == "digest"


# validation et formatage
def test_validation_signal_valide():
    assert flow.valider_signal("partenariat", 3) is None


@pytest.mark.parametrize("type_evenement, score", [("rumeur", 3), ("partenariat", 7), ("partenariat", 0)])
def test_validation_signal_invalide(type_evenement, score):
    assert flow.valider_signal(type_evenement, score) is not None


def test_enregistrer_refuse_sans_toucher_la_base():
    # La validation a lieu avant tout accès à Supabase : ce test tourne sans connexion
    message = flow.enregistrer_signal.invoke({
        "lien": "x", "titre": "x", "entreprise": "OpenAI", "type_evenement": "rumeur",
        "score_importance": 3, "resume": "x", "justification": "x",
    })
    assert message.startswith("Type d'événement invalide")


def test_formater_article_remplace_les_valeurs_vides():
    texte = flow.formater_article(article(entreprise="OpenAI"))
    assert "aucun extrait" in texte and "inconnue" in texte


def test_signal_enregistre():
    class FauxMessage:
        def __init__(self, name, content):
            self.name, self.content = name, content
    assert flow.signal_enregistre([FauxMessage("enregistrer_signal", "Signal enregistré pour X")])
    assert not flow.signal_enregistre([FauxMessage("enregistrer_signal", "Score invalide : 7")])


# digest
BILAN = {"collectes": 120, "analyses": 3}


def test_email_avec_signaux():
    signal = {"titre": "OpenAI lance GPT-6", "entreprise": "OpenAI", "type_evenement": "lancement_produit",
              "score_importance": 5, "resume": "x", "lien": "https://exemple.com/gpt6"}
    sujet, corps = flow.construire_email([signal], ["Mon brouillon"], BILAN, [])
    assert "1 actualité" in sujet
    assert "https://exemple.com/gpt6" in corps and "Mon brouillon" in corps


def test_email_sans_signal_et_avec_erreurs():
    sujet, corps = flow.construire_email([], [], BILAN, ["Flux vide : X"])
    assert "rien de majeur" in sujet
    assert "Flux vide : X" in corps


def test_digest_sans_identifiants_ne_plante_pas(monkeypatch):
    # On remplace les accès à la base pour rester hors ligne
    monkeypatch.setattr(flow, "selectionner_signaux_du_jour", lambda: [])
    monkeypatch.setattr(flow, "enregistrer_brouillons", lambda lignes: None)
    monkeypatch.delenv("GMAIL_USER", raising=False)
    resultat = flow.digest(flow.etat_initial())
    assert resultat["erreurs"][0].startswith("Digest non envoyé")


def test_lignes_brouillons_ignore_les_echecs():
    signaux = [
        {"titre": "A", "entreprise": "OpenAI", "lien": "https://exemple.com/a"},
        {"titre": "B", "entreprise": "Mistral AI", "lien": "https://exemple.com/b"},
    ]
    posts = ["Brouillon A", "(brouillon indisponible : timeout)"]
    lignes = flow.lignes_brouillons(signaux, posts)
    assert lignes == [{"lien_signal": "https://exemple.com/a", "entreprise": "OpenAI",
                       "titre": "A", "texte": "Brouillon A"}]


# graphe
def test_graphe_compile():
    noeuds = set(flow.construire_graphe().get_graph().nodes)
    assert {"charger_config", "collecte", "attribution", "filtre",
            "dedup", "exclure_deja_traites", "dedup_semantique", "analyser", "digest"} <= noeuds


# tests avec réseau (lancés seulement avec -m reseau)
@pytest.mark.reseau
def test_lire_article_adresse_inexistante():
    message = flow.lire_article.invoke({"lien": "https://site-qui-n-existe-pas-12345.com"})
    assert message.startswith("Erreur")


@pytest.mark.reseau
def test_charger_config_supabase():
    from dotenv import load_dotenv
    load_dotenv()
    resultat = flow.charger_config(flow.etat_initial())
    assert "erreurs" not in resultat, resultat.get("erreurs")
    assert resultat["entreprises"], "aucune entreprise active en base"