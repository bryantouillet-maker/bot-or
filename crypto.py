"""Bot crypto automatique en DAY TRADING — compte démo Capital.com « other ».

Tourne toutes les heures (GitHub Actions), juste après la clôture d'une bougie 1 h. Rien ne reste ouvert la nuit. Sans intelligence artificielle :
les règles sont entièrement dans ce fichier (voir STRATEGIE_CRYPTO.md).

Garde-fous codés en dur :
- adresse DÉMO uniquement (BASE de bot.py) et compte « other » uniquement, vérifié avant toute action
- chaque ordre part AVEC son stop-loss et son objectif ; un stop ne fait que se resserrer
- 0,5 % de risque par trade, 3 positions maximum, arrêt total si le solde perd 20 % depuis le départ
- entrées de 6 h à 18 h UTC seulement ; à partir de 21 h UTC tout est fermé et annulé (pas de frais de nuit)
Usage : python crypto.py            (un passage complet)
        python crypto.py --essai    (calcule et affiche, ne pose et ne modifie aucun ordre)
"""
import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

from bot import Capital, notifier
from crypto_backtest import indicateurs, signal

COMPTE = "other"
# nom Yahoo -> mots-clés pour retrouver l'epic Capital.com
CRYPTOS = {"BTC": "BTCUSD", "ETH": "ETHUSD", "SOL": "SOLUSD", "XRP": "XRPUSD",
           "BNB": "BNBUSD", "ADA": "ADAUSD", "DOGE": "DOGEUSD", "LTC": "LTCUSD"}
RISQUE = 0.005
MAX_POS = 3
K_STOP = 2
OBJECTIF_R = 3
STRATEGIE = "cassure"
HEURE_PREMIERE_ENTREE = 6   # UTC, heure de la bougie d'entrée
HEURE_DERNIERE_ENTREE = 18
HEURE_FERMETURE = 21        # UTC : tout est fermé à ce passage et après
ARRET_TOTAL = 0.80         # solde < 80 % du départ -> plus aucune entrée
ETAT = Path(__file__).parent / "journal" / "crypto_etat.json"
RAPPORTS = Path(__file__).parent / "rapports" / "crypto"
journal = []


def note(texte):
    print(texte)
    journal.append(texte)


def charger_etat():
    if ETAT.exists():
        return json.loads(ETAT.read_text(encoding="utf-8"))
    return {"capital_depart": None, "suivi": {}}


def bougies(api, epic, n=300):
    p = api.get(f"/prices/{epic}", resolution="HOUR", max=n)["prices"]
    mid = lambda x: (x["bid"] + x["ask"]) / 2
    d = pd.DataFrame([{"date": x["snapshotTimeUTC"], "Open": mid(x["openPrice"]), "High": mid(x["highPrice"]),
                       "Low": mid(x["lowPrice"]), "Close": mid(x["closePrice"])} for x in p])
    d.index = pd.to_datetime(d.pop("date"))
    if d.index.tz is not None:
        d.index = d.index.tz_localize(None)
    maintenant = pd.Timestamp.now(tz="UTC").tz_localize(None)
    return d[d.index <= maintenant - pd.Timedelta(hours=1)]      # bougies clôturées seulement


def epic_existe(api, epic):
    try:
        api.get(f"/markets/{epic}")
        return True
    except Exception:
        return False


def envoyer_sur(api, methode, chemin, corps=None):
    """Une modification ou fermeture refusée est notée, sans arrêter le reste du passage."""
    try:
        return api.envoyer(methode, chemin, corps)
    except SystemExit as e:
        note(f"- ÉCHEC {methode} {chemin} : {e}")


def poser_ordre(api, epic, corps, entree, stop):
    """Pose l'ordre (stop-loss inclus). Si Capital.com exige un stop garanti, réessaie avec un stop garanti
    au MÊME niveau, à condition qu'il respecte la distance minimale ; sinon, pas de trade. Ne plante jamais le passage."""
    try:
        api.envoyer("POST", "/workingorders", corps)
        return True
    except SystemExit as e:
        if "guaranteed-stop-loss.required" not in str(e):
            note(f"- {epic} : ordre refusé ({e}).")
            return False
    regles = api.get(f"/markets/{epic}")["dealingRules"]
    mini = (regles.get("minGuaranteedStopDistance") or {})
    distance = abs(entree - stop)
    distance_mini = mini.get("value", 0) * (entree / 100 if mini.get("unit") == "PERCENTAGE" else 1)
    if distance < distance_mini:
        note(f"- {epic} : stop garanti obligatoire mais notre stop ({distance:.6g}) est plus proche que le minimum "
             f"({distance_mini:.6g}) : pas de trade.")
        return False
    try:
        api.envoyer("POST", "/workingorders", dict(corps, guaranteedStop=True))
        note(f"- {epic} : ordre posé avec STOP GARANTI (exigé par Capital.com, une petite prime est payée s'il est touché).")
        return True
    except SystemExit as e:
        note(f"- {epic} : ordre avec stop garanti refusé ({e}).")
        return False


def taille(api, epic, entree, stop, solde, eurusd):
    regles = api.get(f"/markets/{epic}")["dealingRules"]
    mini = regles["minDealSize"]["value"]
    pas = (regles.get("minSizeIncrement") or {}).get("value") or mini
    risque_eur = solde * RISQUE
    t = risque_eur * eurusd / abs(entree - stop)
    t = int(t / pas) * pas
    if t < mini:
        return None, f"taille minimale {mini} trop grosse pour {risque_eur:.2f} € de risque"
    return round(t, 8), None


def gerer_positions(api, etat, positions, essai, soir):
    for p in positions:
        pos, epic = p["position"], p["market"]["epic"]
        suivi = etat["suivi"].get(epic)
        sens = 1 if pos["direction"] == "BUY" else -1
        entree, stop = pos["level"], pos.get("stopLevel")
        if suivi is None:       # position inconnue (posée à la main ?) : on la suit sans la toucher
            note(f"- {epic} : position sans suivi du bot, laissée telle quelle.")
            continue
        suivi.setdefault("entree", entree)
        d = indicateurs(bougies(api, epic))
        c = d.iloc[-1]
        risque = suivi["risque_init"]
        gain_r = sens * (c.Close - entree) / risque
        if soir:
            note(f"- {epic} : fermeture du soir, pas de position la nuit ({gain_r:+.2f} R).")
            if not essai:
                envoyer_sur(api, "DELETE", f"/positions/{pos['dealId']}")
                etat["suivi"].pop(epic, None)
            continue
        objectif = pos.get("profitLevel")
        if not objectif and not soir:
            # Capital.com n'a pas gardé l'objectif de l'ordre : on le remet (3R depuis le prix d'entrée réel)
            objectif = round(entree + sens * OBJECTIF_R * risque, 6)
            note(f"- {epic} : objectif absent sur la position, remis à {objectif}.")
            if not essai and stop is not None:
                envoyer_sur(api, "PUT", f"/positions/{pos['dealId']}",
                            {"stopLevel": stop, "profitLevel": objectif,
                             "guaranteedStop": bool(pos.get("guaranteedStop"))})
        nouveau = stop
        if gain_r >= 1:
            nouveau = entree if stop is None else (max(stop, entree) if sens == 1 else min(stop, entree))
            suiveur = c.Close - sens * K_STOP * c.atr
            nouveau = max(nouveau, suiveur) if sens == 1 else min(nouveau, suiveur)
        if stop is not None and nouveau is not None and ((sens == 1 and nouveau > stop) or (sens == -1 and nouveau < stop)):
            note(f"- {epic} : {gain_r:+.2f} R, stop resserré {stop} -> {round(nouveau, 6)}.")
            if not essai:
                corps = {"stopLevel": round(nouveau, 6), "guaranteedStop": bool(pos.get("guaranteedStop"))}
                if objectif:
                    corps["profitLevel"] = objectif
                envoyer_sur(api, "PUT", f"/positions/{pos['dealId']}", corps)
        else:
            note(f"- {epic} : {gain_r:+.2f} R, rien à changer.")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--essai", action="store_true")
    essai = ap.parse_args().essai
    api = Capital(COMPTE)
    if api.compte_nom.strip().lower() != COMPTE:
        sys.exit("Sécurité : mauvais compte.")
    etat = charger_etat()
    solde, devise = api.capital_eur()
    if etat["capital_depart"] is None:
        etat["capital_depart"] = solde
    eurusd = api.eurusd()
    maintenant = datetime.now(timezone.utc)
    note(f"## Passage du {maintenant:%Y-%m-%d %H:%M} UTC{' (ESSAI, aucun ordre)' if essai else ''}")
    note(f"Compte {api.compte_nom} : {solde:.2f} {devise} (départ {etat['capital_depart']:.2f}).")

    positions = [p for p in api.get("/positions")["positions"]]
    ordres = api.get("/workingorders")["workingOrders"]
    epics_pris = {p["market"]["epic"] for p in positions} | {o["workingOrderData"]["epic"] for o in ordres}
    # oublie le suivi des cryptos qui n'ont plus ni position ni ordre (stop ou objectif touché)
    for epic in list(etat["suivi"]):
        if epic not in epics_pris:
            note(f"- {epic} : position ou ordre terminé (stop, objectif ou expiration).")
            etat["suivi"].pop(epic)

    # la nuit entière compte comme « soir » : si GitHub saute le passage de 21 h, le suivant ferme quand même
    soir = maintenant.hour >= HEURE_FERMETURE or maintenant.hour < HEURE_PREMIERE_ENTREE
    gerer_positions(api, etat, positions, essai, soir)
    if soir:
        for o in ordres:
            note(f"- {o['workingOrderData']['epic']} : ordre en attente annulé (soir).")
            if not essai:
                envoyer_sur(api, "DELETE", f"/workingorders/{o['workingOrderData']['dealId']}")
                etat["suivi"].pop(o["workingOrderData"]["epic"], None)

    heure_entree = (maintenant.hour) % 24   # la bougie d'entrée est celle qui commence maintenant
    if soir or not (HEURE_PREMIERE_ENTREE <= heure_entree <= HEURE_DERNIERE_ENTREE):
        note(f"- Hors des heures d'entrée ({HEURE_PREMIERE_ENTREE} h-{HEURE_DERNIERE_ENTREE} h UTC) : aucun nouvel ordre.")
    elif solde < etat["capital_depart"] * ARRET_TOTAL:
        note(f"ARRÊT TOTAL : solde sous {ARRET_TOTAL:.0%} du départ. Aucune nouvelle entrée.")
    else:
        places = MAX_POS - len(epics_pris)
        for nom, epic in CRYPTOS.items():
            if places <= 0:
                break
            if epic in epics_pris or not epic_existe(api, epic):
                continue
            d = indicateurs(bougies(api, epic))
            if len(d) < 3:
                continue
            i = len(d) - 1
            s = signal(STRATEGIE, d, i)
            if not s:
                continue
            # deux passages par heure : une même bougie ne donne qu'un seul ordre
            if etat.setdefault("deja", {}).get(epic) == str(d.index[i]):
                continue
            sens, entree = s
            a = d.iloc[i].atr
            stop = entree - sens * K_STOP * a
            tp = entree + sens * OBJECTIF_R * abs(entree - stop)
            t, raison = taille(api, epic, entree, stop, solde, eurusd)
            libelle = "ACHAT" if sens == 1 else "VENTE"
            if t is None:
                note(f"- {epic} : signal {libelle} ignoré ({raison}).")
                continue
            note(f"- {epic} : ORDRE {libelle} stop {entree:.6g}, stop-loss {stop:.6g}, objectif {tp:.6g}, taille {t}.")
            if not essai:
                corps = {"epic": epic, "direction": "BUY" if sens == 1 else "SELL", "size": t,
                         "level": round(entree, 6), "type": "STOP",
                         "stopLevel": round(stop, 6), "profitLevel": round(tp, 6),
                         "goodTillDate": (maintenant + timedelta(minutes=55)).strftime("%Y-%m-%dT%H:%M:%S")}
                etat.setdefault("deja", {})[epic] = str(d.index[i])
                if not poser_ordre(api, epic, corps, entree, stop):
                    continue
                etat["suivi"][epic] = {"sens": sens, "risque_init": abs(entree - stop),
                                       "ouvert_le": str(d.index[i] + pd.Timedelta(hours=1))}
            places -= 1
        if places == MAX_POS - len(epics_pris):
            note("- Aucun nouveau signal.")

    if not essai:
        ETAT.write_text(json.dumps(etat, indent=1), encoding="utf-8")
        RAPPORTS.mkdir(parents=True, exist_ok=True)
        f = RAPPORTS / f"{maintenant:%Y-%m-%d}.md"
        with f.open("a", encoding="utf-8") as h:
            h.write("\n".join(journal) + "\n\n")
        actions = [l for l in journal if "ORDRE" in l or "objectif absent" in l or "fermeture" in l or "resserré" in l or "terminé" in l or "ARRÊT" in l]
        if actions:
            notifier("\n".join(journal)[:4000], sujet=f"Bot crypto (démo Other) : {len(actions)} action(s)")


if __name__ == "__main__":
    main()
