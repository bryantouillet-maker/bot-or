"""Backtest des méthodes de swing sur l'or (bougies journalières).

Règles communes (issues du questionnaire de Bryan, 21/11/2026) :
- filtre de tendance MM50 / MM200 (achat si cours > MM200 et MM50 > MM200, vente si l'inverse)
- entrée par ordre stop en attente, valable 1 jour, stop-loss attaché AVANT l'entrée
- stop = le plus large entre (plus bas/haut des 5 derniers jours ± 0,1 ATR) et 1,5 ATR
- objectif 3R, stop au prix d'entrée à +1R, puis stop suiveur à 1,5 ATR
- 1 position à la fois, 5 jours maximum, jamais ouverte le week-end (sortie le vendredi soir)
- risque 2 % du capital par trade, frais estimés (écart + frais de nuit)
- pause d'une semaine après 3 pertes d'affilée, pause jusqu'au mois suivant à -10 % sur le mois
Usage : python backtest.py
"""
import os
import sys
import numpy as np
import pandas as pd

RISQUE = 0.02
SPREAD_PCT = 0.0003      # écart aller-retour estimé (0,03 % du prix)
NUIT_PCT = 0.00025       # frais de nuit estimés par nuit (0,025 %)
DEBUT_OOS = "2018-01-01"
MAX_JOURS = int(os.environ.get("MAX_JOURS", "5"))
WEEKEND = os.environ.get("WEEKEND", "0") == "1"


def charger():
    import yfinance as yf
    d = yf.download(os.environ.get("TICKER", "GC=F"), start="2004-01-01", progress=False, auto_adjust=False)
    if isinstance(d.columns, pd.MultiIndex):
        d.columns = d.columns.get_level_values(0)
    d = d[["Open", "High", "Low", "Close"]].dropna()
    d = d[(d.High >= d.Low) & (d.Close > 0)]
    return d


def indicateurs(d):
    d = d.copy()
    d["mm20"] = d.Close.rolling(20).mean()
    d["mm50"] = d.Close.rolling(50).mean()
    d["mm200"] = d.Close.rolling(200).mean()
    tr = pd.concat([d.High - d.Low, (d.High - d.Close.shift()).abs(), (d.Low - d.Close.shift()).abs()], axis=1).max(axis=1)
    d["atr"] = tr.rolling(14).mean()
    delta = d.Close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / 2, adjust=False).mean()
    perte = (-delta.clip(upper=0)).ewm(alpha=1 / 2, adjust=False).mean()
    d["rsi2"] = 100 - 100 / (1 + gain / perte.replace(0, np.nan))
    d["hh20"] = d.High.rolling(20).max()
    d["ll20"] = d.Low.rolling(20).min()
    d["ll5"] = d.Low.rolling(5).min()
    d["hh5"] = d.High.rolling(5).max()
    d["haussier"] = (d.Close > d.mm200) & (d.mm50 > d.mm200)
    d["baissier"] = (d.Close < d.mm200) & (d.mm50 < d.mm200)
    return d.dropna()


def signal(methode, d, i):
    """Retourne (sens, prix d'entrée de l'ordre stop) pour le jour i+1, ou None."""
    r = d.iloc[i]
    a = r.atr
    if methode == "repli_mm50":
        fen = d.iloc[i - 2:i + 1]
        if r.haussier and (fen.Low <= fen.mm50 + 0.5 * fen.atr).any() and r.Close > d.iloc[i - 1].High:
            return 1, r.High + 0.1 * a
        if r.baissier and (fen.High >= fen.mm50 - 0.5 * fen.atr).any() and r.Close < d.iloc[i - 1].Low:
            return -1, r.Low - 0.1 * a
    elif methode == "cassure_20j":
        if r.haussier and r.Close > r.hh20 - 0.5 * a:
            return 1, r.hh20 + 0.1 * a
        if r.baissier and r.Close < r.ll20 + 0.5 * a:
            return -1, r.ll20 - 0.1 * a
    elif methode == "rsi2_tendance":
        if r.haussier and r.rsi2 < 10:
            return 1, r.High + 0.1 * a
        if r.baissier and r.rsi2 > 90:
            return -1, r.Low - 0.1 * a
    return None


def simuler(d, methode, sens_autorises=(1, -1)):
    trades = []
    i = 200
    n = len(d)
    pause_jusqua = d.index[0]
    while i < n - 2:
        jour = d.index[i + 1]
        if jour < pause_jusqua or (jour.weekday() == 4 and not WEEKEND):   # pas d'entrée un vendredi (pas de week-end)
            i += 1
            continue
        s = signal(methode, d, i)
        if not s or s[0] not in sens_autorises:
            i += 1
            continue
        sens, niveau = s
        r = d.iloc[i]
        b = d.iloc[i + 1]
        declenche = (b.High >= niveau) if sens == 1 else (b.Low <= niveau)
        if not declenche:
            i += 1
            continue
        entree = max(niveau, b.Open) if sens == 1 else min(niveau, b.Open)
        if sens == 1:
            stop = min(r.ll5 - 0.1 * r.atr, entree - 1.5 * r.atr)
        else:
            stop = max(r.hh5 + 0.1 * r.atr, entree + 1.5 * r.atr)
        risque = abs(entree - stop)
        tp = entree + sens * 3 * risque
        be_fait = False
        sortie, j = None, i + 1
        nuits = 0
        while sortie is None:
            c = d.iloc[j]
            # stop touché (hypothèse prudente : le stop passe avant l'objectif le même jour)
            if (sens == 1 and c.Low <= stop) or (sens == -1 and c.High >= stop):
                px = stop
                if j > i + 1 and ((sens == 1 and c.Open < stop) or (sens == -1 and c.Open > stop)):
                    px = c.Open   # écart d'ouverture : exécuté plus mal
                sortie = px
                break
            if (sens == 1 and c.High >= tp) or (sens == -1 and c.Low <= tp):
                sortie = tp
                break
            gain_r = sens * (c.Close - entree) / risque
            if gain_r >= 1 and not be_fait:
                stop, be_fait = entree, True
            if be_fait:
                suiv = c.Close - sens * 1.5 * c.atr
                stop = max(stop, suiv) if sens == 1 else min(stop, suiv)
            fin_semaine = c.name.weekday() == 4 or (j + 1 < n and (d.index[j + 1] - c.name).days > 1 and d.index[j + 1].weekday() < c.name.weekday())
            if j - i >= MAX_JOURS or (fin_semaine and not WEEKEND) or j >= n - 1:
                sortie = c.Close
                break
            j += 1
            nuits += 1
        frais = entree * SPREAD_PCT + entree * NUIT_PCT * nuits
        res_r = (sens * (sortie - entree) - frais) / risque
        trades.append(dict(entree_date=d.index[i + 1], sortie_date=d.index[j], sens=sens, r=res_r,
                           risque_pct=risque / entree * 100))
        # pauses
        recents = [t["r"] for t in trades[-3:]]
        if len(recents) == 3 and all(x < 0 for x in recents):
            pause_jusqua = d.index[j] + pd.Timedelta(days=7)
        i = j + 1
    return pd.DataFrame(trades)


def stats(t, titre):
    if t.empty:
        return f"{titre}: aucun trade"
    eq, pic, dd_max = 100.0, 100.0, 0.0
    mois_debut, mois_cle, bloque = 100.0, None, False
    for _, x in t.iterrows():
        cle = (x.entree_date.year, x.entree_date.month)
        if cle != mois_cle:
            mois_cle, mois_debut, bloque = cle, eq, False
        if bloque:
            continue
        eq += eq * RISQUE * x.r
        if eq <= mois_debut * 0.90:
            bloque = True
        pic = max(pic, eq)
        dd_max = max(dd_max, 1 - eq / pic)
    ans = (t.sortie_date.iloc[-1] - t.entree_date.iloc[0]).days / 365.25
    cagr = (eq / 100) ** (1 / ans) - 1 if ans > 0 and eq > 0 else float("nan")
    gagnants = (t.r > 0).mean()
    return (f"{titre}: {len(t)} trades ({len(t)/ans:.0f}/an), gagnants {gagnants:.0%}, R moyen {t.r.mean():+.2f}, "
            f"100 € -> {eq:.0f} €, {cagr:+.1%}/an, pire baisse {dd_max:.0%}, stop moyen {t.risque_pct.mean():.1f} % du prix")


def main():
    d = indicateurs(charger())
    print(f"Données GC=F : {d.index[0].date()} -> {d.index[-1].date()}, {len(d)} jours\n")
    for m in ["repli_mm50", "cassure_20j", "rsi2_tendance"]:
        for sens, nom in [((1, -1), "achat+vente"), ((1,), "achat seul")]:
            t = simuler(d, m, sens)
            if t.empty:
                print(f"{m} {nom}: aucun trade"); continue
            ins = t[t.entree_date < DEBUT_OOS]
            oos = t[t.entree_date >= DEBUT_OOS]
            print(stats(ins, f"{m:14s} {nom:11s} 2004-2017"))
            print(stats(oos, f"{m:14s} {nom:11s} 2018-2026"))
        print()


if __name__ == "__main__":
    main()
