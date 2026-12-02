# Choisir un brouillon de post préparé par l'agent, le retoucher, puis le publier sur LinkedIn.
#   python publier.py
#
# Rien ne part sans ta confirmation. Le texte est copié dans brouillon.txt :
# tu le modifies dans ton éditeur, tu enregistres, et c'est cette version qui est publiée.

import os
from datetime import datetime, timedelta, timezone

from dotenv import load_dotenv

load_dotenv()

from flow import get_client          # noqa: E402  (le .env doit être chargé avant)
from linkedin import publier, lien_du_post   # noqa: E402

FICHIER_EDITION = "brouillon.txt"
JOURS_A_AFFICHER = 7


def brouillons_en_attente():
    depuis = (datetime.now(timezone.utc) - timedelta(days=JOURS_A_AFFICHER)).isoformat()
    return (
        get_client().table("posts")
        .select("id, date_creation, entreprise, titre, texte, lien_signal")
        .eq("statut", "brouillon")
        .gte("date_creation", depuis)
        .order("date_creation", desc=True)
        .execute()
        .data
    )


def changer_statut(id_post, statut, urn=None):
    valeurs = {"statut": statut}
    if urn:
        valeurs["urn_linkedin"] = urn
        valeurs["date_publication"] = datetime.now(timezone.utc).isoformat()
    get_client().table("posts").update(valeurs).eq("id", id_post).execute()


def choisir(brouillons):
    print()
    for numero, b in enumerate(brouillons, start=1):
        jour = b["date_creation"][:10]
        print(f"{numero}. [{jour}] {b['entreprise']} : {b['titre']}")
    print()
    while True:
        reponse = input(f"Quel brouillon ? Tape un numéro de 1 à {len(brouillons)} (Entrée seule pour quitter) : ").strip()
        if not reponse:
            return None
        if reponse.isdigit() and 1 <= int(reponse) <= len(brouillons):
            return brouillons[int(reponse) - 1]
        print("Ce n'est pas un numéro de la liste, réessaie.")


def retoucher(texte):
    with open(FICHIER_EDITION, "w", encoding="utf-8") as f:
        f.write(texte)
    print(f"\nLe texte est dans {FICHIER_EDITION}. Modifie-le, enregistre, puis reviens ici.")
    input("Entrée quand c'est prêt...")
    with open(FICHIER_EDITION, encoding="utf-8") as f:
        texte = f.read().strip()
    os.remove(FICHIER_EDITION)
    return texte


def traiter(brouillon):
    print("\n" + brouillon["texte"])
    print(f"\nSource : {brouillon['lien_signal']}")
    action = input("\n(p) publier tel quel, (m) modifier avant, (i) ignorer, (Entrée) retour : ").strip().lower()

    if action == "i":
        changer_statut(brouillon["id"], "ignore")
        print("Brouillon écarté.")
        return
    if action not in ("p", "m"):
        return

    texte = retoucher(brouillon["texte"]) if action == "m" else brouillon["texte"]
    if not texte:
        print("Texte vide, rien n'est publié.")
        return

    print("\nVersion finale :\n\n" + texte)
    if input("\nPublier sur LinkedIn en public ? (o/n) ").strip().lower() != "o":
        print("Rien n'a été publié.")
        return

    urn = publier(texte, visibilite="PUBLIC")
    changer_statut(brouillon["id"], "publie", urn)
    print("Publié :", lien_du_post(urn))
    print("Pense à mettre le lien de l'article en premier commentaire.")


if __name__ == "__main__":
    brouillons = brouillons_en_attente()
    if not brouillons:
        print(f"Aucun brouillon en attente sur les {JOURS_A_AFFICHER} derniers jours.")
    else:
        brouillon = choisir(brouillons)
        if brouillon:
            traiter(brouillon)