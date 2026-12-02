"""Backtest des stratégies crypto (bougies 4 h reconstruites depuis l'heure, ~2 ans de données Yahoo).

Usage : python crypto_backtest.py
Coûts estimés CFD crypto : écart 0,15 % aller-retour + frais de nuit 0,07 % par jour.
"""
import numpy as np
import pandas as pd

CRYPTOS = ["BTC-USD", "ETH-USD", "SOL-USD", "XRP-USD", "BNB-USD", "ADA-USD", "DOGE-USD", "LTC-USD"]
SPREAD = 0.0015
NUIT = 0.0007
RISQUE = 0.01
MAX_POS = 3


def charger(t, tf="4h"):
    import yfinance as yf
    d = yf.download(t, period="729d", interval="1h", progress=False, auto_adjust=False)
    if isinstance(d.columns, pd.MultiIndex):
        d.columns = d.columns.get_level_values(0)
    d = d[["Open", "High", "Low", "Close"]].dropna()
    d.index = d.index.tz_localize(None) if d.index.tz is not None else d.index
    return d.resample(tf, label="left", closed="left").agg(
        {"Open": "first", "High": "max", "Low": "min", "Close": "last"}).dropna()


def indicateurs(d):
    d = d.copy()
    for n in (20, 50, 200):
        d[f"ema{n}"] = d.Close.ewm(span=n, adjust=False).mean()
    tr = pd.concat([d.High - d.Low, (d.High - d.Close.shift()).abs(), (d.Low - d.Close.shift()).abs()], axis=1).max(axis=1)
    d["atr"] = tr.rolling(14).mean()
    delta = d.Close.diff()
    g = delta.clip(lower=0).ewm(alpha=1 / 2, adjust=False).mean()
    p = (-delta.clip(upper=0)).ewm(alpha=1 / 2, adjust=False).mean()
    d["rsi2"] = 100 - 100 / (1 + g / p.replace(0, np.nan))
    d["hh20"] = d.High.rolling(20).max().shift(1)
    d["ll20"] = d.Low.rolling(20).min().shift(1)
    d["haussier"] = (d.Close > d.ema200) & (d.ema50 > d.ema200)
    d["baissier"] = (d.Close < d.ema200) & (d.ema50 < d.ema200)
    return d.dropna()


def signal(m, d, i):
    """(sens, niveau d'entrée stop) pour la bougie suivante, ou None."""
    r, v = d.iloc[i], d.iloc[i - 1]
    a = r.atr
    if m == "repli_ema":
        f = d.iloc[i - 2:i + 1]
        if r.haussier and (f.Low <= f.ema50 + 0.5 * f.atr).any() and r.Close > v.High:
            return 1, r.High + 0.1 * a
        if r.baissier and (f.High >= f.ema50 - 0.5 * f.atr).any() and r.Close < v.Low:
            return -1, r.Low - 0.1 * a
    elif m == "cassure":
        if r.haussier and r.Close > r.hh20:
            return 1, r.High + 0.1 * a
        if r.baissier and r.Close < r.ll20:
            return -1, r.Low - 0.1 * a
    elif m == "rsi2":
        if r.haussier and r.rsi2 < 10:
            return 1, r.High + 0.1 * a
        if r.baissier and r.rsi2 > 90:
            return -1, r.Low - 0.1 * a
    return None


def trades_actif(d, m, k_stop, r_tp, max_barres, bpj):
    out, i, n = [], 210, len(d)
    while i < n - 2:
        s = signal(m, d, i)
        if not s:
            i += 1; continue
        sens, niv = s
        b = d.iloc[i + 1]
        if not ((b.High >= niv) if sens == 1 else (b.Low <= niv)):
            i += 1; continue
        e = max(niv, b.Open) if sens == 1 else min(niv, b.Open)
        a = d.iloc[i].atr
        stop = e - sens * k_stop * a
        risque = abs(e - stop)
        tp = e + sens * r_tp * risque
        be, j, sortie = False, i + 1, None
        while True:
            c = d.iloc[j]
            if (sens == 1 and c.Low <= stop) or (sens == -1 and c.High >= stop):
                sortie = stop if j == i + 1 else (min(stop, c.Open) if sens == 1 else max(stop, c.Open)); break
            if (sens == 1 and c.High >= tp) or (sens == -1 and c.Low <= tp):
                sortie = tp; break
            if sens * (c.Close - e) / risque >= 1 and not be:
                stop, be = e, True
            if be:
                s2 = c.Close - sens * k_stop * c.atr
                stop = max(stop, s2) if sens == 1 else min(stop, s2)
            if j - i >= max_barres or j >= n - 1:
                sortie = c.Close; break
            j += 1
        jours = (j - i) / bpj
        frais = e * (SPREAD + NUIT * jours)
        out.append(dict(debut=d.index[i + 1], fin=d.index[j], sens=sens, r=(sens * (sortie - e) - frais) / risque))
        i = j + 1
    return out


def portefeuille(tous, debut, fin):
    """Rejoue tous les trades dans l'ordre avec 3 positions max et 1 % de risque (capital au moment de l'entrée)."""
    t = sorted([x for x in tous if debut <= x["debut"] < fin], key=lambda x: x["debut"])
    eq, pic, dd, ouverts, pris = 100.0, 100.0, 0.0, [], []
    for x in t:
        ouverts = [o for o in ouverts if o["fin"] > x["debut"]]
        if len(ouverts) >= MAX_POS:
            continue
        ouverts.append(x); pris.append(x)
        eq += eq * RISQUE * x["r"]
        pic = max(pic, eq); dd = max(dd, 1 - eq / pic)
    if not pris:
        return "aucun trade"
    r = np.array([x["r"] for x in pris])
    jours = (fin - debut).days
    return (f"{len(pris)} trades ({len(pris)/jours*7:.1f}/semaine), gagnants {np.mean(r>0):.0%}, R moyen {r.mean():+.2f}, "
            f"100 -> {eq:.0f}, pire baisse {dd:.0%}")


def main():
    donnees = {}
    for t in CRYPTOS:
        try:
            donnees[t] = indicateurs(charger(t))
        except Exception as e:
            print("échec", t, e)
    debut = max(d.index[210] for d in donnees.values())
    fin = min(d.index[-1] for d in donnees.values())
    milieu = debut + (fin - debut) / 2
    print(f"{len(donnees)} cryptos, période {debut.date()} -> {fin.date()}, coupure {milieu.date()}\n")
    for m in ["repli_ema", "cassure", "rsi2"]:
        for k_stop, r_tp in [(1.5, 2), (2, 3)]:
            tous = []
            for t, d in donnees.items():
                tous += [dict(x, actif=t) for x in trades_actif(d, m, k_stop, r_tp, max_barres=30, bpj=6)]
            print(f"{m:9s} stop {k_stop} ATR, objectif {r_tp}R | 1re moitié : {portefeuille(tous, debut, milieu)}")
            print(f"{'':9s} {'':22s} | 2e moitié  : {portefeuille(tous, milieu, fin)}")
        print()


if __name__ == "__main__":
    main()
