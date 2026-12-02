# Stratégie crypto « Repli sur l'EMA 50 » — compte démo « other »

Créée le 02/12/2026 à la demande de Bryan : trader le plus souvent possible, avec une règle claire.
Le bot (`crypto.py`) tourne seul toutes les 4 h via GitHub Actions, sans intelligence artificielle : les règles sont dans le code.

## Marchés
8 cryptos en CFD : BTC, ETH, SOL, XRP, BNB, ADA, DOGE, LTC (contre dollar). Achat ET vente.

## Entrée (bougies de 4 h clôturées)
- Tendance : achat si clôture > EMA200 et EMA50 > EMA200 ; vente si l'inverse.
- Repli : sur les 3 dernières bougies, le prix est revenu à moins d'une demi-ATR de l'EMA50.
- Reprise : la clôture dépasse le plus haut de la bougie précédente (achat) ou casse son plus bas (vente).
- Ordre stop au plus haut + 0,1 ATR (achat) ou au plus bas − 0,1 ATR (vente), valable 4 h,
  **stop-loss et objectif attachés à l'ordre avant l'entrée**.

## Sortie
- Stop-loss : 1,5 ATR de l'entrée. Objectif : 2 fois le risque.
- À +1R : stop au prix d'entrée, puis stop suiveur à 1,5 ATR de la clôture (il ne fait que se resserrer).
- Sortie forcée après 5 jours (30 bougies).

## Argent
- Risque 0,5 % du solde par trade, 3 positions maximum en même temps (1,5 % de risque total au pire).
- Arrêt total des nouvelles entrées si le solde perd 20 % depuis le départ.

## Backtest (8 cryptos, bougies 4 h, janvier 2025 → décembre 2026, frais estimés 0,15 % + 0,07 %/jour)
| Variante | 1re moitié | 2e moitié |
|---|---|---|
| **Repli EMA, stop 1,5 ATR, objectif 2R (retenue)** | 7,4 trades/semaine, R moyen +0,04, 100 → 112 | 6,3/semaine, +0,03, 100 → 108 |
| Repli EMA, stop 2 ATR, objectif 3R | 5,2/semaine, +0,19, 100 → 158 | 5,0/semaine, 0,00, 100 → 98 |
| Cassure 20 bougies, stop 1,5 ATR, 2R | 5,2/semaine, +0,16, 100 → 147 | 4,5/semaine, −0,08, 100 → 83 |
| RSI 2 en tendance, stop 2 ATR, 3R | 3,7/semaine, +0,03, 100 → 104 | 3,1/semaine, +0,08, 100 → 111 |

Les chiffres « 100 → » sont calculés avec 1 % de risque par trade ; pire baisse 26-28 % à ce niveau, d'où le choix de 0,5 %.
La variante retenue est la seule qui gagne un peu sur les deux moitiés, avec le plus de trades. Son avantage est mince
(+0,03 R par trade) : les frais réels de Capital.com peuvent l'effacer. La démo sert à le vérifier.

Limites : 2 ans de données seulement (Yahoo, prix au comptant, pas les CFD Capital.com), frais estimés, exécution simplifiée.
