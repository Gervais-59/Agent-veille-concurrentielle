"""Évalue les décisions de l'agent face aux annotations humaines.

Usage : python evaluate.py
"""
import pandas as pd
from dotenv import load_dotenv

load_dotenv()
from flow import get_client   # on réutilise le client partagé


def charger_annotations() -> pd.DataFrame:
    """Lit les signaux annotés à la main (type_vrai renseigné)."""
    lignes = (
        get_client().table("signaux")
        .select("titre, entreprise, type_evenement, type_vrai, score_importance, score_vrai")
        .not_.is_("type_vrai", "null")       # SQL : WHERE type_vrai IS NOT NULL
        .execute()
        .data
    )
    return pd.DataFrame(lignes)              # liste de dictionnaires -> tableau pandas


def evaluer(df: pd.DataFrame):
    print(f"Signaux annotés : {len(df)}\n")

    # Exactitude du type : la moyenne de True/False donne le taux de bonnes réponses
    exactitude = (df["type_evenement"] == df["type_vrai"]).mean()
    print(f"Exactitude du type       : {exactitude:.0%}")

    # Écart moyen du score
    ecart = (df["score_importance"] - df["score_vrai"]).abs().mean()
    print(f"Écart moyen du score     : {ecart:.2f} point")

    # Détection des simples mentions : parmi les articles notés 1 par l'humain,
    #    part que l'agent a aussi notés 1
    mentions = df[df["score_vrai"] == 1]
    if len(mentions):
        detection = (mentions["score_importance"] == 1).mean()
        print(f"Détection des mentions   : {detection:.0%} ({len(mentions)} articles)")

    # Les désaccords, à lire pour comprendre les erreurs
    desaccords = df[(df["type_evenement"] != df["type_vrai"]) | (df["score_importance"] != df["score_vrai"])]
    print(f"\n{len(desaccords)} désaccord(s) :")
    print(desaccords[["titre", "type_evenement", "type_vrai", "score_importance", "score_vrai"]].to_string(index=False))

    df.to_csv("evaluation.csv", index=False)
    print("\nDétail complet enregistré dans evaluation.csv")


if __name__ == "__main__":
    evaluer(charger_annotations())