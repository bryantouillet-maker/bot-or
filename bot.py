"""Outil du bot or : lit le compte Capital.com DÉMO, calcule le signal, pose les ordres DÉMO.

Garde-fous codés en dur (le bot ne peut pas les contourner) :
- uniquement l'URL DÉMO de Capital.com : aucun ordre sur un compte réel n'est possible avec ce fichier
- aucun ordre sans stop-loss, stop du bon côté du prix, risque plafonné à 2,5 € par trade
- un stop ne peut que se resserrer (jamais s'élargir)
- 1 seule position or à la fois

Variables d'environnement : CAPITAL_API_KEY, CAPITAL_IDENTIFIER, CAPITAL_PASSWORD (+ NTFY_TOPIC, NOTIF_EMAIL).
Commandes :
  python bot.py etat                       compte, positions, ordres en attente
  python bot.py signal                     calcule le signal du jour (règles de backtest.py)
  python bot.py ordre --sens ACHAT|VENTE --entree X --stop Y --tp Z   pose l'ordre stop DÉMO (taille calculée)
  python bot.py stop --deal ID --niveau X  resserre le stop d'une position (monte en achat, descend en vente)
  python bot.py fermer --deal ID           ferme une position (sortie du vendredi, scénario invalidé)
  python bot.py annuler --ordre ID         annule un ordre en attente
  python bot.py notifier "texte"           envoie l'alerte
NB : les noms de champs de l'API viennent de la doc https://open-api.capital.com/ ; à vérifier au 1er lancement démo.
"""
import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import requests

from backtest import indicateurs, signal

BASE = "https://demo-api-capital.backend-capital.com/api/v1"   # DÉMO UNIQUEMENT, ne pas changer
# Marchés du compte « gold » (demande de Bryan, 04/12/2026 : or + cuivre + pétrole). Même stratégie (repli MM50).
# Sens autorisés d'après le backtest 2004-2026 : l'or en achat ET vente ; cuivre et pétrole en ACHAT SEUL
# (la vente y perdait le plus ; le pétrole reste négatif même en achat seul : la démo dira s'il faut le garder).
MARCHES = {
    "or": {"epic": "GOLD", "sens": ("ACHAT", "VENTE")},
    "cuivre": {"epic": "COPPER", "sens": ("ACHAT",)},
    "petrole": {"epic": "OIL_CRUDE", "sens": ("ACHAT",)},
}
MARCHE = "or"
EPIC = "GOLD"
RISQUE_PCT = 0.02
RISQUE_MAX_EUR = 2.5
JOURNAL = Path(__file__).parent / "journal"
PLAN_OR = JOURNAL / "plan_or.json"   # stop et objectif prévus du dernier ordre (un fichier par marché)


def choisir_marche(nom):
    """Fixe le marché de toutes les commandes (or, cuivre, petrole)."""
    global MARCHE, EPIC, PLAN_OR
    MARCHE, EPIC = nom, MARCHES[nom]["epic"]
    PLAN_OR = JOURNAL / ("plan_or.json" if nom == "or" else f"plan_{nom}.json")


class Capital:
    def __init__(self, compte=None):
        """compte = nom du compte démo Capital.com à utiliser (« gold » pour l'or, « other » pour les cryptos)."""
        self.s = requests.Session()
        r = self.s.post(f"{BASE}/session",
                        headers={"X-CAP-API-KEY": os.environ["CAPITAL_API_KEY"]},
                        json={"identifier": os.environ["CAPITAL_IDENTIFIER"],
                              "password": os.environ["CAPITAL_PASSWORD"], "encryptedPassword": False},
                        timeout=30)
        r.raise_for_status()
        self.s.headers.update({"CST": r.headers["CST"], "X-SECURITY-TOKEN": r.headers["X-SECURITY-TOKEN"]})
        self.choisir_compte(compte or os.environ.get("CAPITAL_COMPTE", "gold"))

    def choisir_compte(self, nom):
        """Bascule la session sur le compte qui porte ce nom ; s'arrête net si on ne le trouve pas."""
        comptes = self.get("/accounts")["accounts"]
        c = next((a for a in comptes if str(a.get("accountName", "")).strip().lower() == nom.lower()), None)
        if c is None:
            noms = [a.get("accountName") for a in comptes]
            sys.exit(f"Compte « {nom} » introuvable. Comptes disponibles : {noms}")
        self.compte_id, self.compte_nom = c["accountId"], c.get("accountName")
        if not c.get("preferred"):
            r = self.s.put(f"{BASE}/session", json={"accountId": self.compte_id}, timeout=30)
            if r.status_code >= 400 and "same" not in r.text.lower():
                sys.exit(f"Impossible de basculer sur le compte « {nom} » : {r.status_code} {r.text}")
        actif = next((a for a in self.get("/accounts")["accounts"] if a.get("preferred")), None)
        if not actif or actif["accountId"] != self.compte_id:
            sys.exit(f"Sécurité : la session n'est pas sur le compte « {nom} », rien n'est fait.")

    def get(self, chemin, **params):
        r = self.s.get(f"{BASE}{chemin}", params=params, timeout=30)
        r.raise_for_status()
        return r.json()

    def envoyer(self, methode, chemin, corps=None):
        r = self.s.request(methode, f"{BASE}{chemin}", json=corps, timeout=30)
        if r.status_code >= 400:
            sys.exit(f"Refus API {r.status_code} : {r.text}")
        return r.json() if r.text else {}

    def bougies_jour(self, n=320):
        p = self.get(f"/prices/{EPIC}", resolution="DAY", max=n)["prices"]
        mid = lambda x: (x["bid"] + x["ask"]) / 2
        d = pd.DataFrame([{"date": x["snapshotTimeUTC"], "Open": mid(x["openPrice"]), "High": mid(x["highPrice"]),
                           "Low": mid(x["lowPrice"]), "Close": mid(x["closePrice"])} for x in p])
        d.index = pd.to_datetime(d.pop("date"))
        # on ne garde que des bougies clôturées : une bougie ouverte il y a moins de 20 h est encore en cours
        maintenant = pd.Timestamp.now(tz="UTC").tz_localize(None)
        idx = d.index.tz_localize(None) if d.index.tz is not None else d.index
        return d[idx <= maintenant - pd.Timedelta(hours=20)]

    def eurusd(self):
        s = self.get("/markets/EURUSD")["snapshot"]
        return (s["bid"] + s["offer"]) / 2

    def capital_eur(self):
        comptes = self.get("/accounts")["accounts"]
        c = next(a for a in comptes if a["accountId"] == self.compte_id)
        return c["balance"]["balance"], c["currency"]

    def positions_or(self):
        return [p for p in self.get("/positions")["positions"] if p["market"]["epic"] == EPIC]

    def ordres_or(self):
        return [o for o in self.get("/workingorders")["workingOrders"] if o["workingOrderData"]["epic"] == EPIC]


def cmd_etat(api, _):
    solde, dev = api.capital_eur()
    marche = api.get(f"/markets/{EPIC}")
    print(json.dumps({"compte": api.compte_nom, "solde": solde, "devise": dev,
                      "positions_or": api.positions_or(), "ordres_or": api.ordres_or(),
                      "regles_marche": marche.get("dealingRules"), "frais_nuit": marche.get("instrument", {}).get("overnightFee"),
                      "prix": marche.get("snapshot")}, indent=1, default=str))


def cmd_signal(api, _):
    d = indicateurs(api.bougies_jour())
    i = len(d) - 1
    r = d.iloc[i]
    s = signal("repli_mm50", d, i)
    sortie = {"date_bougie": str(d.index[i].date()), "cloture": round(r.Close, 2), "mm50": round(r.mm50, 2),
              "mm200": round(r.mm200, 2), "atr14": round(r.atr, 2), "tendance_haussiere": bool(r.haussier)}
    sortie["tendance_baissiere"] = bool(r.baissier)
    if s and s[0] == 1:
        entree = round(s[1], 2)
        stop = round(min(r.ll5 - 0.1 * r.atr, entree - 1.5 * r.atr), 2)
        sortie.update(signal="ACHAT", entree=entree, stop=stop, tp=round(entree + 3 * (entree - stop), 2),
                      stop_suiveur_atr=round(1.5 * r.atr, 2))
    elif s and s[0] == -1:
        entree = round(s[1], 2)
        stop = round(max(r.hh5 + 0.1 * r.atr, entree + 1.5 * r.atr), 2)
        sortie.update(signal="VENTE", entree=entree, stop=stop, tp=round(entree - 3 * (stop - entree), 2),
                      stop_suiveur_atr=round(1.5 * r.atr, 2))
    else:
        sortie["signal"] = "AUCUN"
    if sortie["signal"] != "AUCUN" and sortie["signal"] not in MARCHES[MARCHE]["sens"]:
        sortie["signal_ignore"] = sortie["signal"]
        sortie["signal"] = "AUCUN"
        sortie["raison"] = f"{MARCHE} : seulement {', '.join(MARCHES[MARCHE]['sens'])} (règle de la stratégie)"
    sortie = {"marche": MARCHE, "epic": EPIC, **sortie}
    print(json.dumps(sortie, indent=1))


def taille_pour_risque(api, entree, stop):
    solde, _ = api.capital_eur()
    # en démo, le solde fictif peut être de 1 000 € ou plus : on raisonne sur CAPITAL_PLAFOND (100 € par défaut)
    solde = min(solde, float(os.environ.get("CAPITAL_PLAFOND", "100")))
    risque_eur = min(solde * RISQUE_PCT, RISQUE_MAX_EUR)
    perte_usd_par_once = abs(entree - stop)
    taille = risque_eur * api.eurusd() / perte_usd_par_once
    regles = api.get(f"/markets/{EPIC}")["dealingRules"]
    mini = regles["minDealSize"]["value"]
    pas = regles.get("minSizeIncrement", {}).get("value", mini) or mini
    taille = int(taille / pas) * pas
    if taille < mini:
        sys.exit(f"PAS DE TRADE : la taille minimale ({mini}) ferait risquer plus que {risque_eur:.2f} €.")
    risque_reel = taille * perte_usd_par_once / api.eurusd()
    if risque_reel > RISQUE_MAX_EUR:
        sys.exit(f"PAS DE TRADE : risque {risque_reel:.2f} € > {RISQUE_MAX_EUR} €.")
    return round(taille, 4), risque_reel


def cmd_ordre(api, a):
    if a.sens == "ACHAT" and not (a.stop < a.entree < a.tp):
        sys.exit("Refusé : en achat il faut stop < entrée < objectif.")
    if a.sens == "VENTE" and not (a.tp < a.entree < a.stop):
        sys.exit("Refusé : en vente il faut objectif < entrée < stop.")
    if abs(a.tp - a.entree) < 3 * abs(a.entree - a.stop) * 0.99:
        sys.exit("Refusé : l'objectif doit valoir au moins 3 fois le risque.")
    if a.sens not in MARCHES[MARCHE]["sens"]:
        sys.exit(f"Refusé : {MARCHE} se trade seulement en {', '.join(MARCHES[MARCHE]['sens'])}.")
    if api.positions_or() or api.ordres_or():
        sys.exit(f"Refusé : une position ou un ordre {MARCHE} existe déjà (1 à la fois par marché).")
    taille, risque = taille_pour_risque(api, a.entree, a.stop)
    expire = (datetime.now(timezone.utc) + timedelta(hours=23)).strftime("%Y-%m-%dT%H:%M:%S")
    # STOP GARANTI posé AVEC l'ordre, avant l'entrée (comme le préconise Capital.com), au niveau de stop de la stratégie.
    # S'il est plus proche que la distance minimale d'un stop garanti, on ne l'élargit pas : pas de trade.
    mini = api.get(f"/markets/{EPIC}")["dealingRules"].get("minGuaranteedStopDistance") or {}
    dist_mini = mini.get("value", 0) * (a.entree / 100 if mini.get("unit") == "PERCENTAGE" else 1)
    if abs(a.entree - a.stop) < dist_mini:
        sys.exit(f"PAS DE TRADE : le stop de la stratégie ({abs(a.entree - a.stop):.2f}) est plus proche que la distance "
                 f"minimale d'un stop garanti ({dist_mini:.2f}).")
    corps = {"epic": EPIC, "direction": "BUY" if a.sens == "ACHAT" else "SELL", "size": taille, "level": a.entree, "type": "STOP",
             "stopLevel": a.stop, "profitLevel": a.tp, "goodTillDate": expire, "guaranteedStop": True}
    try:
        rep = api.envoyer("POST", "/workingorders", corps)
    except SystemExit as e:
        if "guarantee" not in str(e).lower():
            raise
        print(f"ATTENTION : Capital.com refuse le stop garanti sur {EPIC} ({e}). Ordre posé avec un stop normal au même niveau.")
        corps["guaranteedStop"] = False
        rep = api.envoyer("POST", "/workingorders", corps)
    confirmation = api.get(f"/confirms/{rep['dealReference']}") if rep.get("dealReference") else {}
    if str(confirmation.get("dealStatus", "")).upper() == "REJECTED":
        sys.exit(f"ORDRE REFUSÉ par Capital.com : {confirmation}")
    PLAN_OR.write_text(json.dumps({"marche": MARCHE, "stop": a.stop, "tp": a.tp, "sens": a.sens, "entree": a.entree}),
                       encoding="utf-8")
    print(json.dumps({"ordre_pose": corps, "risque_eur": round(risque, 2), "reponse": rep, "confirmation": confirmation}, indent=1))
    cmd_verifier(api, a)


def cmd_verifier(api, _):
    """Contrôle que l'ordre ou la position or a bien chez Capital.com son stop-loss ET son objectif ; remet l'objectif
    s'il manque (valeur du plan, journal/plan_or.json). N'élargit jamais un stop. Écrit un compte rendu clair."""
    plan = json.loads(PLAN_OR.read_text(encoding="utf-8")) if PLAN_OR.exists() else {}
    lignes = []
    for o in api.ordres_or():
        x = o["workingOrderData"]
        lignes.append(f"Ordre {x['direction']} à {x.get('orderLevel')} : stop {x.get('stopLevel')}, objectif {x.get('profitLevel')}, "
                      f"garanti {bool(x.get('guaranteedStop'))}")
        if not x.get("stopLevel"):
            lignes.append("ALERTE : ordre SANS stop-loss -> annulé.")
            api.envoyer("DELETE", f"/workingorders/{x['dealId']}")
        elif not x.get("profitLevel") and plan.get("tp"):
            api.envoyer("PUT", f"/workingorders/{x['dealId']}",
                        {"level": x.get("orderLevel"), "stopLevel": x.get("stopLevel"), "profitLevel": plan["tp"],
                         "goodTillDate": x.get("goodTillDate"), "guaranteedStop": bool(x.get("guaranteedStop"))})
            lignes.append(f"Objectif absent : remis à {plan['tp']}.")
    for p in api.positions_or():
        x = p["position"]
        lignes.append(f"Position {x['direction']} {x.get('size')} à {x.get('level')} : stop {x.get('stopLevel')}, "
                      f"objectif {x.get('profitLevel')}, garanti {bool(x.get('guaranteedStop'))}, résultat {x.get('upl')}")
        if not x.get("stopLevel") and plan.get("stop"):
            api.envoyer("PUT", f"/positions/{x['dealId']}", {"stopLevel": plan["stop"],
                        **({"profitLevel": x["profitLevel"]} if x.get("profitLevel") else {})})
            lignes.append(f"ALERTE : position SANS stop-loss : stop remis à {plan['stop']}.")
        elif not x.get("profitLevel") and plan.get("tp"):
            api.envoyer("PUT", f"/positions/{x['dealId']}", {"stopLevel": x["stopLevel"], "profitLevel": plan["tp"],
                                                             "guaranteedStop": bool(x.get("guaranteedStop"))})
            lignes.append(f"Objectif absent : remis à {plan['tp']}.")
    print(f"[{MARCHE}] " + ("\n".join(lignes) or f"Aucun ordre ni position {MARCHE}."))


def cmd_stop(api, a):
    pos = next((p for p in api.positions_or() if p["position"]["dealId"] == a.deal), None)
    if not pos:
        sys.exit("Position introuvable.")
    actuel = pos["position"].get("stopLevel")
    vente = pos["position"].get("direction") == "SELL"
    if actuel is None:
        sys.exit("Refusé : position sans stop trouvé.")
    if (not vente and a.niveau <= actuel) or (vente and a.niveau >= actuel):
        sys.exit(f"Refusé : on ne fait que resserrer le stop (actuel {actuel}, demandé {a.niveau}).")
    corps = {"stopLevel": a.niveau, "guaranteedStop": bool(pos["position"].get("guaranteedStop"))}
    if pos["position"].get("profitLevel"):
        corps["profitLevel"] = pos["position"]["profitLevel"]
    print(json.dumps(api.envoyer("PUT", f"/positions/{a.deal}", corps), indent=1))


def cmd_frais(api, a):
    """Frais réellement prélevés sur le compte ces N derniers jours (frais de nuit, primes de stop garanti...),
    d'après l'historique des transactions Capital.com, totalisés par type et par marché."""
    fin = datetime.now(timezone.utc)
    debut = fin - timedelta(days=a.jours)
    f = lambda t: t.strftime("%Y-%m-%dT%H:%M:%S")
    tr = api.get("/history/transactions", **{"from": f(debut), "to": f(fin)}).get("transactions", [])
    totaux = {}
    for t in tr:
        if t.get("transactionType") in ("TRADE", "DEPOSIT", "WITHDRAWAL"):
            continue
        cle = f"{t.get('transactionType')} {t.get('instrumentName', '')}".strip()
        try:
            totaux[cle] = totaux.get(cle, 0.0) + float(t.get("size", 0))
        except (TypeError, ValueError):
            pass
    print(json.dumps({"compte": api.compte_nom, "jours": a.jours, "frais_par_type": {k: round(v, 2) for k, v in totaux.items()},
                      "total": round(sum(totaux.values()), 2), "lignes_brutes": [t for t in tr if t.get("transactionType") != "TRADE"][:50]},
                     indent=1, default=str))


def cmd_fermer(api, a):
    print(json.dumps(api.envoyer("DELETE", f"/positions/{a.deal}"), indent=1))


def cmd_annuler(api, a):
    print(json.dumps(api.envoyer("DELETE", f"/workingorders/{a.ordre}"), indent=1))


def envoyer_email(sujet, texte):
    """E-mail via Gmail (mot de passe d'application). Variables : GMAIL_ADRESSE, GMAIL_MOT_DE_PASSE_APP, NOTIF_EMAIL."""
    import smtplib
    from email.message import EmailMessage
    adresse = (os.environ.get("GMAIL_ADRESSE") or "").strip()
    mdp = "".join((os.environ.get("GMAIL_MOT_DE_PASSE_APP") or "").split())   # enlève espaces et retours à la ligne
    if not (adresse and mdp):
        print("E-mail non envoyé : GMAIL_ADRESSE ou GMAIL_MOT_DE_PASSE_APP manquant.")
        return False
    if "@" not in adresse:
        print("E-mail non envoyé : GMAIL_ADRESSE ne ressemble pas à une adresse e-mail.")
        return False
    if len(mdp) != 16:
        print(f"Attention : le mot de passe d'application fait {len(mdp)} caractères au lieu de 16.")
    m = EmailMessage()
    m["Subject"], m["From"] = sujet, adresse
    m["To"] = (os.environ.get("NOTIF_EMAIL") or "").strip() or adresse
    m.set_content(texte)
    erreurs = []
    for port in (465, 587):
        etape = "connexion"
        try:
            s = smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30) if port == 465 else smtplib.SMTP("smtp.gmail.com", 587, timeout=30)
            with s:
                s.ehlo()
                if port == 587:
                    s.starttls(); s.ehlo()
                etape = "identification Gmail"
                s.login(adresse, mdp)
                etape = "envoi"
                s.send_message(m)
            print(f"E-mail envoyé (port {port}).")
            return True
        except smtplib.SMTPAuthenticationError as e:
            print(f"E-mail non envoyé : Gmail refuse l'adresse ou le mot de passe d'application ({e.smtp_code}).")
            return False
        except Exception as e:
            erreurs.append(f"port {port}, étape {etape} : {type(e).__name__} {e}")
    print("E-mail non envoyé : " + " | ".join(erreurs))
    return False


def alerte_github(sujet, texte):
    """Crée puis ferme une « issue » GitHub qui mentionne Bryan : GitHub lui envoie un e-mail (et une notification
    sur l'appli GitHub). Ne marche que dans GitHub Actions (GITHUB_TOKEN, GITHUB_REPOSITORY, ALERTE_MENTION)."""
    jeton, depot = os.environ.get("GITHUB_TOKEN"), os.environ.get("GITHUB_REPOSITORY")
    if not (jeton and depot):
        return False
    mention = os.environ.get("ALERTE_MENTION", "")
    corps = (f"@{mention}\n\n" if mention else "") + texte
    h = {"Authorization": f"Bearer {jeton}", "Accept": "application/vnd.github+json"}
    try:
        r = requests.post(f"https://api.github.com/repos/{depot}/issues", headers=h,
                          json={"title": sujet[:200], "body": corps[:60000]}, timeout=30)
        if r.status_code >= 300:
            print(f"Alerte GitHub non envoyée : {r.status_code} {r.text[:200]}")
            return False
        requests.patch(r.json()["url"], headers=h, json={"state": "closed"}, timeout=30)
        print("Alerte GitHub envoyée (e-mail de GitHub).")
        return True
    except Exception as e:
        print(f"Alerte GitHub non envoyée : {e}")
        return False


def notifier(texte, sujet="Bot or"):
    """Alerte : notification ntfy (appli téléphone) + e-mail (Gmail si possible, sinon via GitHub).
    Renvoie un compte rendu court (« ntfy OK, GitHub OK ») pour l'écrire dans le rapport."""
    ntfy = envoyer_ntfy(sujet, texte)
    mail = "Gmail OK" if envoyer_email(sujet, texte) else ("GitHub OK" if alerte_github(sujet, texte) else "e-mail ÉCHEC")
    return f"{ntfy}, {mail}"


def envoyer_ntfy(sujet, texte):
    """Notification sur l'appli ntfy du téléphone (canal NTFY_TOPIC).
    Avec NTFY_TOKEN (jeton d'un compte ntfy.sh gratuit), les limites sont celles du compte et non de l'adresse IP
    partagée des serveurs GitHub (cause des refus 429). Un refus 429 est réessayé une fois."""
    import base64
    import time
    topic = os.environ.get("NTFY_TOPIC")
    if not topic:
        print("Alerte ntfy non envoyée : NTFY_TOPIC manquant.")
        return "ntfy ÉCHEC (canal manquant)"
    titre = "=?UTF-8?B?" + base64.b64encode(sujet.encode("utf-8")).decode() + "?="   # garde les accents
    h = {"Title": titre, "Tags": "chart_with_upwards_trend"}
    if any(m in sujet for m in ("PROBLÈME", "ERREUR")):
        h.update({"Priority": "high", "Tags": "warning"})
    if os.environ.get("NTFY_TOKEN"):
        h["Authorization"] = f"Bearer {os.environ['NTFY_TOKEN']}"
    for essai in (1, 2):
        try:
            r = requests.post(f"https://ntfy.sh/{topic}", data=texte[:3500].encode("utf-8"), headers=h, timeout=30)
        except Exception as e:
            print(f"Alerte ntfy non envoyée : {e}")
            return "ntfy ÉCHEC (réseau)"
        if r.ok:
            print("Alerte ntfy envoyée.")
            return "ntfy OK"
        if r.status_code == 429 and essai == 1:
            time.sleep(min(int(r.headers.get("Retry-After", "20") or 20), 60))
            continue
        print(f"Alerte ntfy non envoyée : {r.status_code} {r.text[:200]}")
        return f"ntfy ÉCHEC ({r.status_code})"


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--marche", choices=list(MARCHES), default="or", help="or (défaut), cuivre ou petrole")
    sp = p.add_subparsers(dest="cmd", required=True)
    sp.add_parser("etat"); sp.add_parser("signal"); sp.add_parser("verifier")
    o = sp.add_parser("ordre"); o.add_argument("--sens", choices=["ACHAT", "VENTE"], required=True)
    o.add_argument("--entree", type=float, required=True)
    o.add_argument("--stop", type=float, required=True); o.add_argument("--tp", type=float, required=True)
    s = sp.add_parser("stop"); s.add_argument("--deal", required=True); s.add_argument("--niveau", type=float, required=True)
    f = sp.add_parser("fermer"); f.add_argument("--deal", required=True)
    c = sp.add_parser("annuler"); c.add_argument("--ordre", required=True)
    n = sp.add_parser("notifier"); n.add_argument("texte")
    fr = sp.add_parser("frais"); fr.add_argument("--jours", type=int, default=7)
    a = p.parse_args()
    choisir_marche(a.marche)
    if a.cmd == "notifier":
        return notifier(a.texte)
    api = Capital()
    {"etat": cmd_etat, "signal": cmd_signal, "ordre": cmd_ordre, "stop": cmd_stop,
     "fermer": cmd_fermer, "annuler": cmd_annuler, "verifier": cmd_verifier, "frais": cmd_frais}[a.cmd](api, a)


if __name__ == "__main__":
    main()
