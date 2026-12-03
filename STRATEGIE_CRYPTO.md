# Stratégie crypto DAY TRADING « Cassure en tendance » — compte démo « other »

Mise à jour le 02/12/2026 à la demande de Bryan : day trading, le plus de trades possible avec une règle claire.
Le bot (`crypto.py`) tourne seul **toutes les heures** via GitHub Actions, sans intelligence artificielle : les règles sont dans le code.

## Cryptos tradées (CFD contre dollar, achat ET vente)
Bitcoin (BTCUSD), Ethereum (ETHUSD), Solana (SOLUSD), XRP (XRPUSD), BNB (BNBUSD), Cardano (ADAUSD),
Dogecoin (DOGEUSD), Litecoin (LTCUSD). Une crypto absente chez Capital.com est simplement ignorée.

## Entrée (bougies de 1 h clôturées)
- Tendance : achat si clôture > EMA200 et EMA50 > EMA200 ; vente si l'inverse.
- Cassure : la clôture dépasse le plus haut des 20 dernières heures (achat) ou casse leur plus bas (vente).
- Ordre stop au plus haut + 0,1 ATR (achat) ou au plus bas − 0,1 ATR (vente), valable 55 minutes,
  **stop-loss et objectif attachés à l'ordre avant l'entrée**.
- **H24 du lundi au vendredi** (demande de Bryan, 03/12) : entrées à toute heure du lundi 0 h UTC au vendredi 19 h UTC
  (lundi 1 h - vendredi 20 h à Paris l'hiver). Rien le samedi ni le dimanche.
  Backtest 2 ans, 8 cryptos, frais de nuit estimés à 0,06 % par nuit : 100 -> 212 (pire baisse 29 %),
  contre 100 -> 146 (pire baisse 32 %) avec les anciens horaires 6 h-18 h et fermeture chaque soir.

## Sortie
- Stop-loss : 2 ATR de l'entrée. Objectif : 3 fois le risque.
- À +1R : stop au prix d'entrée, puis stop suiveur à 2 ATR de la clôture (il ne fait que se resserrer).
- En semaine, les positions peuvent rester ouvertes la nuit (Capital.com prend des frais de nuit).
- **Le vendredi à 21 h UTC (22 h à Paris l'hiver), tout est fermé et les ordres en attente annulés** jusqu'au lundi.
  Tout passage du week-end refait cette fermeture (si GitHub saute celui du vendredi).
- Le bot passe deux fois par heure (h+5 et h+35) car GitHub saute souvent des passages ; une même bougie ne donne qu'un seul ordre.

## Argent
- Risque 0,5 % du solde par trade, 3 positions maximum en même temps.
- Arrêt total des nouvelles entrées si le solde perd 20 % depuis le départ.
- Limite du jour (ajoutée le 03/12 à la demande de Bryan) : si le solde perd 2 % depuis le premier passage du jour (UTC),
  plus aucune entrée ce jour-là et les ordres en attente sont annulés ; les positions ouvertes gardent leurs stops.
  Une notification « ARRÊT DU JOUR » est envoyée une fois. Le backtest ne l'incluait pas.

## Backtest day trading (8 cryptos, bougies 1 h, déc. 2024 → déc. 2026, écart estimé 0,15 % par trade)
| Variante | 1re année | 2e année |
|---|---|---|
| **Cassure, stop 2 ATR, objectif 3R (retenue)** | 14 trades/semaine, R moyen +0,05, 100 → 138, pire baisse 27 % | 11/semaine, +0,13, 100 → 203, pire baisse 30 % |
| Cassure, stop 1,5 ATR, 2R | 16/semaine, +0,02, 100 → 114 | 14/semaine, +0,06, 100 → 141 |
| Repli EMA, stop 2 ATR, 3R | 21/semaine, +0,04, 100 → 141 | 20/semaine, −0,06, 100 → 49 |
| RSI 2, stop 2 ATR, 3R | 10/semaine, +0,05, 100 → 122 | 9/semaine, −0,11, 100 → 58 |
| Stops serrés (1 ATR) : toutes les méthodes | perdantes | très perdantes (jusqu'à −99 %) |

Les chiffres « 100 → » sont calculés avec 1 % de risque par trade ; le bot prend 0,5 % pour diviser les baisses par deux environ.
Seule la cassure avec stop large gagne sur les deux années. Les stops serrés, typiques du « scalping », perdent tous à cause de l'écart.
L'avantage reste petit (+0,05 à +0,13 R par trade) : les frais réels de Capital.com peuvent l'effacer. La démo sert à le vérifier.

Limites : 2 ans de données Yahoo (prix au comptant, pas les CFD Capital.com), écart estimé, GitHub peut décaler un passage de quelques minutes.
