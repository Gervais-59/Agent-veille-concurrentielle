"""Point d'entrée : charge la configuration, lance la veille et affiche un bilan.

Usage :
    python main.py               # lance la veille complète
    python main.py --graphe      # enregistre aussi le schéma du graphe dans graphe.png
"""
import sys
import time
import os
from dotenv import load_dotenv
from flow import construire_graphe, etat_initial  
from supabase import create_client
def verifier_variables():
    """Arrête le programme tout de suite si une clé manque, avec un message clair."""
    
    manquantes = [v for v in ("OPENAI_API_KEY", "SUPABASE_URL", "SUPABASE_API_KEY") if not os.getenv(v)]
    if manquantes:
        sys.exit(f"Variables d'environnement manquantes : {', '.join(manquantes)} (voir .env.example)")


def main():
    load_dotenv()
    verifier_variables()

     # importé après le chargement du .env

    app = construire_graphe()

    if "--graphe" in sys.argv:
        with open("graphe.png", "wb") as f:
            f.write(app.get_graph().draw_mermaid_png())
        print("Schéma du graphe enregistré dans graphe.png")

    debut = time.time()
    etat_final = app.invoke(etat_initial())
    duree = time.time() - debut

    print(f"Articles collectés       : {len(etat_final['articles'])}")
    print(f"Articles à analyser      : {len(etat_final['articles_retenus'])}")
    print(f"Articles analysés        : {len(etat_final['resultats'])}")
    print(f"Durée                    : {duree:.1f} s")

    if etat_final["erreurs"]:
        print(f"\n{len(etat_final['erreurs'])} erreur(s) :")
        for erreur in etat_final["erreurs"]:
            print(f"  - {erreur}")


if __name__ == "__main__":
    main()
