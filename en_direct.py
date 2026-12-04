"""Suivi en direct, toutes les 5 minutes (lancé par la boucle de crypto.yml entre deux passages du bot).

Écrit EN_DIRECT.md à la racine du dépôt : solde et gain latent des deux comptes démo, positions crypto
avec prix actuel, gain en € et distance au stop et à l'objectif. Une fois par heure, note aussi l'écart
achat/vente (spread) réel des marchés suivis dans journal/spreads.csv.
LECTURE SEULE : ne pose, ne modifie et ne ferme aucun ordre. Reste sur le compte « other » (pas de bascule
vers le compte or, pour ne jamais gêner une routine or en cours).
"""
import csv
import json
from datetime import datetime, timezone
from pathlib import Path

from bot import Capital

ICI = Path(__file__).parent
SORTIE = ICI / "EN_DIRECT.md"
SPREADS = ICI / "journal" / "spreads.csv"
FRAIS = ICI / "journal" / "frais_nuit.csv"
MARCHES_JSON = ICI / "journal" / "marches.json"   # règles de chaque marché (taille mini, stop garanti, frais de nuit)
MARCHES_SPREAD = ["BTCUSD", "ETHUSD", "SOLUSD", "XRPUSD", "BNBUSD", "ADAUSD", "DOGEUSD", "LTCUSD",
                  "GOLD", "SILVER", "OIL_CRUDE", "OIL_BRENT", "COPPER", "NATURALGAS", "COTTON"]


def nombre(x, chiffres=2):
    return f"{x:,.{chiffres}f}".replace(",", " ") if isinstance(x, (int, float)) else "?"


def main():
    maintenant = datetime.now(timezone.utc)
    api = Capital("other")
    lignes = [f"# Suivi en direct des bots (démo)", "",
              f"Mis à jour le {maintenant:%d/%m/%Y à %H:%M} UTC (toutes les 5 minutes en semaine). "
              f"Pour le direct seconde par seconde : appli Capital.com, comptes démo « Gold » et « Other ».", "",
              "## Comptes", "", "| Compte | Solde | Gain latent | Disponible |", "|---|---|---|---|"]
    for a in api.get("/accounts")["accounts"]:
        b = a.get("balance", {})
        lignes.append(f"| {a.get('accountName')} | {nombre(b.get('balance'))} {a.get('currency', '')} | "
                      f"{nombre(b.get('profitLoss'))} | {nombre(b.get('available'))} |")

    lignes += ["", "## Positions crypto (compte Other)", ""]
    positions = api.get("/positions")["positions"]
    if not positions:
        lignes.append("Aucune position ouverte.")
    else:
        lignes += ["| Crypto | Sens | Entrée | Prix actuel | Gain (€) | Stop | Objectif |", "|---|---|---|---|---|---|---|"]
        for p in positions:
            x, m = p["position"], p["market"]
            achat = x["direction"] == "BUY"
            actuel = m.get("bid") if achat else m.get("offer")
            def ecart(niveau):
                if not niveau or not actuel:
                    return "AUCUN"
                return f"{niveau} ({(niveau - actuel) / actuel:+.2%})"
            lignes.append(f"| {m.get('instrumentName', m['epic'])} | {'achat' if achat else 'vente'} | {x.get('level')} | "
                          f"{actuel} | **{nombre(x.get('upl'))}** | {ecart(x.get('stopLevel'))} | {ecart(x.get('profitLevel'))} |")
    ordres = api.get("/workingorders")["workingOrders"]
    if ordres:
        lignes += ["", "Ordres en attente : " + ", ".join(
            f"{o['workingOrderData']['epic']} {o['workingOrderData']['direction']} à {o['workingOrderData'].get('orderLevel')}"
            for o in ordres)]
    lignes += ["", "La position or éventuelle se voit dans la ligne « Gold » (gain latent) ; son détail est dans les rapports or."]

    # écarts réels, une fois par heure (passage entre h+00 et h+04)
    if maintenant.minute < 5:
        nouveau = not SPREADS.exists()
        with SPREADS.open("a", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            if nouveau:
                w.writerow(["date_utc", "marche", "vente", "achat", "ecart_pct"])
            regles = {}
            for e in MARCHES_SPREAD:
                try:
                    m = api.get(f"/markets/{e}")
                    s = m["snapshot"]
                    w.writerow([f"{maintenant:%Y-%m-%d %H:%M}", e, s["bid"], s["offer"],
                                round((s["offer"] - s["bid"]) / ((s["offer"] + s["bid"]) / 2) * 100, 4)])
                    regles[e] = {"frais_nuit": (m.get("instrument") or {}).get("overnightFee"),
                                 "stop_garanti_permis": (m.get("instrument") or {}).get("guaranteedStopAllowed"),
                                 "regles": m.get("dealingRules"), "prix": (s["bid"] + s["offer"]) / 2}
                except Exception as ex:
                    print(f"Écart non lu pour {e} : {ex}")
        # frais de nuit officiels de chaque marché (taux achat / vente), une ligne par marché et par jour
        if maintenant.hour == 12 or not FRAIS.exists():
            nouveau = not FRAIS.exists()
            with FRAIS.open("a", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                if nouveau:
                    w.writerow(["date_utc", "marche", "taux_achat_pct", "taux_vente_pct", "heure_prelevement", "brut"])
                for e, r in regles.items():
                    fn = r["frais_nuit"] or {}
                    w.writerow([f"{maintenant:%Y-%m-%d}", e, fn.get("longRate"), fn.get("shortRate"),
                                fn.get("swapChargeTimestamp"), json.dumps(fn)])
        MARCHES_JSON.write_text(json.dumps(regles, indent=1, default=str), encoding="utf-8")
    SORTIE.write_text("\n".join(lignes) + "\n", encoding="utf-8")
    print("\n".join(lignes))


if __name__ == "__main__":
    main()
