# Publication sur LinkedIn via l'API officielle (produit "Share on LinkedIn").
# Le jeton vient de linkedin_token.py et dure 60 jours.
#
# Test rapide en local :
#   python linkedin.py
# publie un post de test visible par tes relations, puis propose de le supprimer.

import os
from urllib.parse import quote

import requests
from dotenv import load_dotenv

load_dotenv()

API = "https://api.linkedin.com/rest/posts"

# LinkedIn date ses versions d'API (AAAAMM) et coupe les plus anciennes au bout d'un an environ.
# Si l'API répond que la version n'est plus supportée, mets un mois plus récent ici.
VERSION_API = "202606"

# Caractères qui ont un sens spécial dans le texte d'un post LinkedIn :
# non échappés, ils peuvent couper le post ou être mal affichés.
CARACTERES_SPECIAUX = "\\|{}@[]()<>#*_~"


def _en_tetes():
    jeton = os.getenv("LINKEDIN_ACCESS_TOKEN")
    if not jeton:
        raise RuntimeError("LINKEDIN_ACCESS_TOKEN manquant : lance d'abord linkedin_token.py")
    return {
        "Authorization": f"Bearer {jeton}",
        "LinkedIn-Version": VERSION_API,
        "X-Restli-Protocol-Version": "2.0.0",
        "Content-Type": "application/json",
    }


def echapper(texte):
    return "".join("\\" + c if c in CARACTERES_SPECIAUX else c for c in texte)


def publier(texte, visibilite="PUBLIC"):
    """Publie un post texte. visibilite : "PUBLIC" ou "CONNECTIONS".
    Renvoie l'identifiant du post (urn:li:share:... ou urn:li:ugcPost:...)."""
    personne = os.getenv("LINKEDIN_PERSON_ID")
    if not personne:
        raise RuntimeError("LINKEDIN_PERSON_ID manquant : lance d'abord linkedin_token.py")

    corps = {
        "author": f"urn:li:person:{personne}",
        "commentary": echapper(texte),
        "visibility": visibilite,
        "distribution": {
            "feedDistribution": "MAIN_FEED",
            "targetEntities": [],
            "thirdPartyDistributionChannels": [],
        },
        "lifecycleState": "PUBLISHED",
        "isReshareDisabledByAuthor": False,
    }
    r = requests.post(API, headers=_en_tetes(), json=corps, timeout=20)
    if r.status_code != 201:
        raise RuntimeError(f"Publication refusée ({r.status_code}) : {r.text}")

    # LinkedIn ne renvoie pas de corps, l'identifiant du post est dans cet en-tête
    return r.headers.get("x-restli-id")


def supprimer(urn):
    r = requests.delete(f"{API}/{quote(urn, safe='')}", headers=_en_tetes(), timeout=20)
    if r.status_code not in (204, 200):
        raise RuntimeError(f"Suppression refusée ({r.status_code}) : {r.text}")


def lien_du_post(urn):
    return f"https://www.linkedin.com/feed/update/{urn}/"


if __name__ == "__main__":
    texte = "Test technique de mon agent de veille (publication via l'API LinkedIn). Ce post va être supprimé."
    urn = publier(texte, visibilite="CONNECTIONS")
    print("Post publié :", lien_du_post(urn))

    if input("Supprimer le post de test ? (o/n) ").strip().lower() == "o":
        supprimer(urn)
        print("Post supprimé.")