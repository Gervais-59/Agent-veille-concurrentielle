"""Aide à choisir SEUIL_DOUBLON : affiche la similarité entre les titres déjà enregistrés.

Usage : uv run calibrer_seuil.py
On lit les paires les plus proches : les vrais doublons doivent être au-dessus du seuil,
les articles différents en dessous.
"""
from dotenv import load_dotenv

load_dotenv()
import flow

titres = [l["titre"] for l in flow.get_client().table("signaux").select("titre").execute().data]
vecteurs = flow.normaliser(flow.get_embeddings().embed_documents(titres))
similarites = vecteurs @ vecteurs.T

paires = []
for i in range(len(titres)):
    for j in range(i + 1, len(titres)):
        paires.append((similarites[i, j], titres[i], titres[j]))

for score, a, b in sorted(paires, reverse=True)[:15]:
    print(f"{score:.2f}  {a}\n      {b}\n")