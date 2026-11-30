# Récupère un jeton d'accès LinkedIn (valable 60 jours) et ton identifiant de membre.
# À lancer en local, une fois au départ puis à chaque expiration du jeton :
#   python linkedin_token.py
# Le jeton et l'identifiant sont écrits dans le .env.

import os
import secrets
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlencode, urlparse, parse_qs

import requests
from dotenv import load_dotenv, set_key

load_dotenv()

CLIENT_ID = os.getenv("LINKEDIN_CLIENT_ID")
CLIENT_SECRET = os.getenv("LINKEDIN_CLIENT_SECRET")
REDIRECT_URI = "http://localhost:8000/callback"
SCOPES = "openid profile w_member_social"

# Valeur aléatoire pour vérifier que la réponse vient bien de notre demande
ETAT = secrets.token_urlsafe(16)

# Le serveur local range ici ce que LinkedIn lui renvoie
reponse = {}


class Callback(BaseHTTPRequestHandler):
    def do_GET(self):
        url = urlparse(self.path)
        if url.path != "/callback":
            self.send_response(404)
            self.end_headers()
            return

        params = parse_qs(url.query)
        reponse["code"] = params.get("code", [None])[0]
        reponse["state"] = params.get("state", [None])[0]
        reponse["erreur"] = params.get("error_description", [None])[0]

        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write("<h2>C'est bon, tu peux fermer cet onglet.</h2>".encode("utf-8"))

    def log_message(self, *args):
        # Pas besoin des logs du serveur dans le terminal
        pass


def demander_code():
    lien = "https://www.linkedin.com/oauth/v2/authorization?" + urlencode({
        "response_type": "code",
        "client_id": CLIENT_ID,
        "redirect_uri": REDIRECT_URI,
        "state": ETAT,
        "scope": SCOPES,
    })
    print("Ouverture de LinkedIn dans le navigateur...")
    print("Si rien ne s'ouvre, copie ce lien :\n" + lien + "\n")
    webbrowser.open(lien)

    # On attend une seule requête : celle du retour de LinkedIn
    serveur = HTTPServer(("localhost", 8000), Callback)
    serveur.handle_request()
    serveur.server_close()

    if reponse.get("erreur"):
        raise SystemExit("LinkedIn a refusé : " + reponse["erreur"])
    if reponse.get("state") != ETAT:
        raise SystemExit("La réponse ne correspond pas à notre demande, on arrête.")
    return reponse["code"]


def echanger_code(code):
    r = requests.post(
        "https://www.linkedin.com/oauth/v2/accessToken",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": REDIRECT_URI,
            "client_id": CLIENT_ID,
            "client_secret": CLIENT_SECRET,
        },
        timeout=15,
    )
    r.raise_for_status()
    donnees = r.json()
    return donnees["access_token"], donnees.get("expires_in", 0)


def mon_identifiant(jeton):
    r = requests.get(
        "https://api.linkedin.com/v2/userinfo",
        headers={"Authorization": f"Bearer {jeton}"},
        timeout=15,
    )
    r.raise_for_status()
    infos = r.json()
    return infos["sub"], infos.get("name", "")


if __name__ == "__main__":
    if not CLIENT_ID or not CLIENT_SECRET:
        raise SystemExit("Il manque LINKEDIN_CLIENT_ID ou LINKEDIN_CLIENT_SECRET dans le .env")

    code = demander_code()
    jeton, duree = echanger_code(code)
    identifiant, nom = mon_identifiant(jeton)

    set_key(".env", "LINKEDIN_ACCESS_TOKEN", jeton)
    set_key(".env", "LINKEDIN_PERSON_ID", identifiant)

    jours = duree // 86400
    print(f"Connecté en tant que {nom}.")
    print(f"Jeton et identifiant enregistrés dans le .env (valables {jours} jours).")