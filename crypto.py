"""Bot crypto automatique, H24 du lundi au vendredi — compte démo Capital.com « other ».

Tourne deux fois par heure (GitHub Actions). Les positions peuvent rester ouvertes la nuit en semaine, rien le week-end. Sans intelligence artificielle :
les règles sont entièrement dans ce fichier (voir STRATEGIE_CRYPTO.md).

Garde-fous codés en dur :
- adresse DÉMO uniquement (BASE de bot.py) et compte « other » uniquement, vérifié avant toute action
- chaque ordre part AVEC son stop-loss et son objectif ; un stop ne fait que se resserrer
- 0,5 % de risque par trade, 3 positions maximum, arrêt total si le solde perd 20 % depuis le départ
- limite du jour : plus aucune entrée si le solde perd 2 % depuis le premier passage du jour (UTC)
- entrées du lundi 0 h au vendredi 19 h UTC ; le vendredi à 21 h UTC tout est fermé et annulé jusqu'au lundi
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
# H24 du lundi au vendredi (demande de Bryan, 03/12) : entrées du lundi 0 h au vendredi 19 h (bougie d'entrée, UTC),
# positions gardées la nuit en semaine, tout fermé et annulé le vendredi à 21 h UTC, rien le samedi ni le dimanche.
HEURE_DERNIERE_ENTREE_VENDREDI = 19
HEURE_FERMETURE_VENDREDI = 21


def ferme(t):
    """Vrai du vendredi 21 h UTC au lundi 0 h UTC."""
    return t.weekday() >= 5 or (t.weekday() == 4 and t.hour >= HEURE_FERMETURE_VENDREDI)


def entree_permise(t):
    return t.weekday() < 4 or (t.weekday() == 4 and t.hour <= HEURE_DERNIERE_ENTREE_VENDREDI)

ARRET_TOTAL = 0.80         # solde < 80 % du départ -> plus aucune entrée
LIMITE_JOUR = 0.02         # -2 % depuis le premier passage du jour UTC -> plus aucune entrée ce jour-là
MAX_RETARD_ATR = 0.5       # prix déjà au-delà de l'entrée : entrée au marché si l'écart est < 0,5 ATR, sinon rien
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


def prix(api, epic):
    s = api.get(f"/markets/{epic}")["snapshot"]
    return s["bid"], s["offer"]


def confirmer(api, epic, rep):
    """Demande à Capital.com si l'ordre a vraiment été accepté (un 200 ne suffit pas toujours)."""
    ref = (rep or {}).get("dealReference")
    if not ref:
        return True
    try:
        c = api.get(f"/confirms/{ref}")
    except Exception as e:
        note(f"- {epic} : confirmation illisible ({e}), à vérifier.")
        return True
    if str(c.get("dealStatus", "")).upper() == "REJECTED":
        note(f"- {epic} : ordre REFUSÉ par Capital.com ({c.get('reason') or c.get('rejectReason') or c}).")
        return False
    return True


def poser_ordre(api, epic, corps, entree, stop, chemin="/workingorders"):
    """Pose l'ordre (stop-loss inclus). Si Capital.com exige un stop garanti, réessaie avec un stop garanti
    au MÊME niveau, à condition qu'il respecte la distance minimale ; sinon, pas de trade. Ne plante jamais le passage."""
    try:
        return confirmer(api, epic, api.envoyer("POST", chemin, corps))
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
        ok = confirmer(api, epic, api.envoyer("POST", chemin, dict(corps, guaranteedStop=True)))
        if ok:
            note(f"- {epic} : posé avec STOP GARANTI (exigé par Capital.com, une petite prime est payée s'il est touché).")
        return ok
    except SystemExit as e:
        note(f"- {epic} : ordre avec stop garanti refusé ({e}).")
        return False


def decrire(positions, ordres):
    """Écrit ce que Capital.com a VRAIMENT enregistré : stop, objectif, stop garanti."""
    for p in positions:
        x = p["position"]
        note(f"  · position {p['market']['epic']} {x['direction']} {x.get('size')} à {x.get('level')} : "
             f"stop {x.get('stopLevel')}, objectif {x.get('profitLevel') or 'AUCUN'}, "
             f"garanti {'oui' if x.get('guaranteedStop') else 'non'}, résultat {x.get('upl', '?')}")
    for o in ordres:
        x = o["workingOrderData"]
        note(f"  · ordre {x['epic']} {x['direction']} {x.get('orderSize') or x.get('size')} à {x.get('orderLevel') or x.get('level')} : "
             f"stop {x.get('stopLevel')}, objectif {x.get('profitLevel') or 'AUCUN'}, "
             f"garanti {'oui' if x.get('guaranteedStop') else 'non'}, expire {x.get('goodTillDate')}")


TRADES = Path(__file__).parent / "journal" / "trades_crypto.md"
NOMS = {"BTCUSD": "bitcoin", "ETHUSD": "ethereum", "SOLUSD": "solana", "XRPUSD": "xrp", "BNBUSD": "bnb",
        "ADAUSD": "cardano", "DOGEUSD": "dogecoin", "LTCUSD": "litecoin"}


def historique(api, etat, maintenant):
    """Lit l'historique Capital.com : chaque trade terminé va dans journal/trades_crypto.md avec son résultat en €,
    et la raison de sortie quand Capital.com la donne. Ne plante jamais le passage."""
    debut = etat.get("historique_depuis")
    debut = max(datetime.fromisoformat(debut) if debut else maintenant - timedelta(days=1), maintenant - timedelta(days=1))
    f = lambda t: t.strftime("%Y-%m-%dT%H:%M:%S")
    vus = etat.setdefault("vus", [])
    resultats = []
    try:
        tr = api.get("/history/transactions", **{"from": f(debut), "to": f(maintenant)}).get("transactions", [])
        act = api.get("/history/activity", **{"from": f(debut), "to": f(maintenant), "detailed": "true"}).get("activities", [])
    except Exception as e:
        note(f"- Historique Capital.com illisible ({e}).")
        return
    raisons = {}
    for a in act:
        acts = " ".join(x.get("actionType", "") for x in (a.get("details") or {}).get("actions", []))
        if "CLOSED" in acts or "DELETED" in acts:
            raisons[a.get("epic")] = f"{a.get('source', '?')} {acts}".strip()
    if not TRADES.exists():
        TRADES.write_text("# Journal des trades crypto (compte démo other)\n\n"
                          "| Date (UTC) | Crypto | Opération | Montant | Raison (source Capital.com) |\n|---|---|---|---|---|\n",
                          encoding="utf-8")
    for t in tr:
        ref = t.get("reference") or f"{t.get('dateUtc')}-{t.get('instrumentName')}-{t.get('size')}"
        if ref in vus:
            continue
        vus.append(ref)
        nom, montant = t.get("instrumentName", "?"), t.get("size", "?")
        raison = next((v for k, v in raisons.items() if k and (k[:-3] in str(nom).upper().replace(" ", "")
                                                                or NOMS.get(k, "?") in str(nom).lower())), "")
        with TRADES.open("a", encoding="utf-8") as h:
            h.write(f"| {t.get('dateUtc') or t.get('date')} | {nom} | {t.get('transactionType')} {t.get('note', '')} | "
                    f"{montant} {t.get('currency', '')} | {raison} |\n")
        if t.get("transactionType") == "TRADE":
            resultats.append(f"{nom} : {montant} {t.get('currency', '€')} {('(' + raison + ')') if raison else ''}")
    del vus[:-300]
    etat["historique_depuis"] = maintenant.isoformat()
    for r in resultats:
        note(f"- Trade terminé : {r}")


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
            note(f"- {epic} : fermeture du week-end, rien d'ouvert le samedi et le dimanche ({gain_r:+.2f} R).")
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
    decrire(positions, ordres)
    # oublie le suivi des cryptos qui n'ont plus ni position ni ordre (stop ou objectif touché)
    for epic in list(etat["suivi"]):
        if epic not in epics_pris:
            note(f"- {epic} : position ou ordre terminé (stop, objectif ou expiration).")
            etat["suivi"].pop(epic)
    if not essai:
        historique(api, etat, maintenant)
    # un ordre en attente sans objectif : on le remet
    for o in ordres:
        x = o["workingOrderData"]
        tp = (etat["suivi"].get(x["epic"]) or {}).get("objectif")
        if tp and not x.get("profitLevel") and not essai:
            note(f"- {x['epic']} : objectif absent sur l'ordre, remis à {tp}.")
            envoyer_sur(api, "PUT", f"/workingorders/{x['dealId']}",
                        {"level": x.get("orderLevel") or x.get("level"), "stopLevel": x.get("stopLevel"),
                         "profitLevel": tp, "goodTillDate": x.get("goodTillDate"),
                         "guaranteedStop": bool(x.get("guaranteedStop"))})

    # H24 du lundi au vendredi : tout le week-end (du vendredi 21 h UTC au lundi 0 h) compte comme fermé.
    # Si GitHub saute le passage de vendredi 21 h, le suivant ferme quand même.
    soir = ferme(maintenant)
    gerer_positions(api, etat, positions, essai, soir)
    if soir:
        for o in ordres:
            note(f"- {o['workingOrderData']['epic']} : ordre en attente annulé (week-end).")
            if not essai:
                envoyer_sur(api, "DELETE", f"/workingorders/{o['workingOrderData']['dealId']}")
                etat["suivi"].pop(o["workingOrderData"]["epic"], None)

    # limite de perte du jour : le solde de référence est celui du premier passage du jour UTC
    # (il peut contenir le gain ou la perte latente d'une position gardée la nuit)
    jour = etat.get("jour") or {}
    if jour.get("date") != f"{maintenant:%Y-%m-%d}":
        jour = {"date": f"{maintenant:%Y-%m-%d}", "solde_debut": solde, "arret_signale": False}
        etat["jour"] = jour
    perte_jour = (solde - jour["solde_debut"]) / jour["solde_debut"]
    limite_jour = perte_jour <= -LIMITE_JOUR
    if limite_jour and not soir:
        if not jour["arret_signale"]:
            note(f"ARRÊT DU JOUR : {perte_jour:+.1%} depuis ce matin ({jour['solde_debut']:.2f} -> {solde:.2f}). "
                 f"Plus aucune entrée jusqu'à demain ; les positions ouvertes gardent leurs stops.")
            if not essai:
                jour["arret_signale"] = True
        else:
            note(f"- Limite du jour déjà atteinte ({perte_jour:+.1%}) : aucune nouvelle entrée.")
        for o in ordres:
            note(f"- {o['workingOrderData']['epic']} : ordre en attente annulé (limite du jour).")
            if not essai:
                envoyer_sur(api, "DELETE", f"/workingorders/{o['workingOrderData']['dealId']}")
                etat["suivi"].pop(o["workingOrderData"]["epic"], None)

    # la bougie d'entrée est celle qui commence maintenant
    if soir or not entree_permise(maintenant):
        note(f"- Hors des heures d'entrée (lundi 0 h - vendredi {HEURE_DERNIERE_ENTREE_VENDREDI} h UTC) : aucun nouvel ordre.")
    elif limite_jour:
        pass
    elif solde < etat["capital_depart"] * ARRET_TOTAL:
        note(f"ARRÊT TOTAL : solde sous {ARRET_TOTAL:.0%} du départ. Aucune nouvelle entrée.")
    else:
        places = MAX_POS - len(epics_pris)
        signaux = 0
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
            signaux += 1
            sens, entree = s
            a = d.iloc[i].atr
            stop = entree - sens * K_STOP * a
            libelle = "ACHAT" if sens == 1 else "VENTE"
            if not essai:
                etat.setdefault("deja", {})[epic] = str(d.index[i])
            # le prix a-t-il déjà dépassé le niveau d'entrée ? (sinon Capital.com refuse l'ordre stop)
            bid, ask = prix(api, epic)
            actuel = ask if sens == 1 else bid
            depasse = sens * (actuel - entree)
            au_marche = depasse >= 0
            if au_marche:
                if depasse > MAX_RETARD_ATR * a:
                    note(f"- {epic} : signal {libelle} trop tard, le prix ({actuel:.6g}) est déjà à {depasse / a:.2f} ATR "
                         f"de l'entrée ({entree:.6g}) : pas de trade.")
                    continue
                entree = actuel
                if sens * (entree - stop) <= 0:
                    continue
            tp = entree + sens * OBJECTIF_R * abs(entree - stop)
            t, raison = taille(api, epic, entree, stop, solde, eurusd)
            if t is None:
                note(f"- {epic} : signal {libelle} ignoré ({raison}).")
                continue
            genre = "AU MARCHÉ" if au_marche else "stop"
            note(f"- {epic} : ORDRE {libelle} {genre} {entree:.6g}, stop-loss {stop:.6g}, objectif {tp:.6g}, taille {t}.")
            if not essai:
                corps = {"epic": epic, "direction": "BUY" if sens == 1 else "SELL", "size": t,
                         "stopLevel": round(stop, 6), "profitLevel": round(tp, 6)}
                if not au_marche:
                    corps.update(level=round(entree, 6), type="STOP",
                                 goodTillDate=(maintenant + timedelta(minutes=55)).strftime("%Y-%m-%dT%H:%M:%S"))
                if not poser_ordre(api, epic, corps, entree, stop, "/positions" if au_marche else "/workingorders"):
                    continue
                etat["suivi"][epic] = {"sens": sens, "risque_init": abs(entree - stop), "objectif": round(tp, 6),
                                       "ouvert_le": str(d.index[i] + pd.Timedelta(hours=1))}
            places -= 1
        if signaux == 0:
            note("- Aucun nouveau signal.")

    if not essai:
        ETAT.write_text(json.dumps(etat, indent=1), encoding="utf-8")
        RAPPORTS.mkdir(parents=True, exist_ok=True)
        f = RAPPORTS / f"{maintenant:%Y-%m-%d}.md"
        with f.open("a", encoding="utf-8") as h:
            h.write("\n".join(journal) + "\n\n")
        mots = ("ORDRE", "objectif absent", "fermeture", "resserré", "terminé", "ARRÊT", "REFUSÉ", "refusé", "ÉCHEC",
                "illisible", "trop tard")
        actions = [l for l in journal if any(m in l for m in mots)]
        if actions:
            alerte = any(m in l for l in actions for m in ("REFUSÉ", "refusé", "ÉCHEC", "illisible"))
            cr = notifier("\n".join(actions)[:3500] + "\n\n" + "\n".join(l for l in journal if l.startswith("  ·"))[:500],
                          sujet=f"Bot crypto (démo Other) : {len(actions)} action(s){' - PROBLÈME' if alerte else ''}")
            with f.open("a", encoding="utf-8") as h:
                h.write(f"Notification : {cr}\n\n")


if __name__ == "__main__":
    try:
        main()
    except BaseException as e:      # y compris sys.exit : un passage qui plante prévient Bryan
        if isinstance(e, SystemExit) and not e.code:
            raise
        import traceback
        texte = f"Le passage du bot crypto a planté : {type(e).__name__} {e}\n\n" + traceback.format_exc()[-2500:]
        print(texte)
        try:
            notifier(texte, sujet="Bot crypto (démo Other) : ERREUR")
        except Exception as e2:
            print(f"Alerte impossible : {e2}")
        sys.exit(1)
