# Stratégie « Repli sur la MM50 » — or, swing, achat et vente

> Mise à jour du 04/12/2026 (choix de Bryan) :
> - **Cuivre (COPPER) et pétrole (OIL_CRUDE)** ajoutés sur le compte « gold », mêmes règles, **ACHAT SEUL**,
>   1 position maximum par marché. Backtest 2004-2017 / 2018-2026 en achat seul : cuivre +0,9 / +1,6 %/an (pire baisse 8-9 %),
>   pétrole WTI −1,3 / −0,6 %/an (pire baisse 10-15 %). Le pétrole perdait dans le backtest : il est gardé en démo pour voir.
> - **Stop garanti** sur chaque ordre (or, cuivre, pétrole, cryptos), posé avec l'ordre avant l'entrée, au niveau de stop
>   de la stratégie. S'il est plus proche que la distance minimale d'un stop garanti : pas de trade (on n'élargit jamais).
>   Une prime est payée seulement si le stop est touché.
> - Frais réels mesurés : taux de nuit officiels chaque jour (`journal/frais_nuit.csv`), écarts chaque heure
>   (`journal/spreads.csv`), frais prélevés chaque semaine (`bot.py frais`, dans le BILAN).

> Mise à jour du 02/12/2026 : Bryan ajoute la VENTE (parier sur la baisse) en tendance baissière, règles en miroir.
> Backtest de la vente seule : 2004-2017 −0,5 %/an, 2018-2026 0,0 %/an (16 trades). Achat + vente : +0,5 %/an puis +1,6 %/an,
> pire baisse 7 à 16 %. La vente n'a pas rapporté sur l'historique (l'or a surtout monté) ; la démo dira si elle vaut le coup.
>
> **Vente, en miroir de l'achat** : tendance baissière (clôture < MM200 et MM50 < MM200), rebond jusqu'à moins d'une
> demi-ATR de la MM50 sur 3 jours, clôture sous le plus bas de la veille → vente stop au plus bas du jour − 0,1 ATR.
> Stop : le plus haut entre (plus haut des 5 derniers jours + 0,1 ATR) et (entrée + 1,5 ATR). Objectif entrée − 3 × risque.
> Stop au prix d'entrée à +1R, puis stop suiveur à clôture + 1,5 ATR (il ne fait que descendre).

Construite le 21/11/2026 à partir du questionnaire de Bryan et d'un backtest sur 22 ans (2004-2026).

## Le principe en une phrase
On n'achète l'or que lorsqu'il est en tendance haussière, au moment où il revient toucher sa moyenne mobile 50 jours
puis repart, avec un stop-loss déjà posé et un objectif de 3 fois le risque.

## Conditions d'entrée (bougies journalières, clôture de 23 h)
1. Tendance : clôture > MM200 et MM50 > MM200.
2. Repli : sur les 3 derniers jours, le plus bas est descendu à moins d'une demi-ATR de la MM50.
3. Reprise : la clôture du jour dépasse le plus haut de la veille.
4. Ordre : achat stop au plus haut du jour + 0,1 ATR, valable jusqu'à la clôture suivante. Pas d'ordre le vendredi.
5. Filtres : pas d'annonce majeure (Fed, CPI, NFP, BCE) avant l'expiration de l'ordre ou dans les 2 jours suivants ;
   pas de pause en cours ; le contexte (dollar, taux réels, géopolitique) ne contredit pas l'achat.

## Sortie
- Stop-loss (posé avec l'ordre) : le plus bas entre (plus bas des 5 derniers jours − 0,1 ATR) et (entrée − 1,5 ATR).
  En moyenne 3 % sous l'entrée.
- Objectif : entrée + 3 × risque.
- À +1R en clôture : stop au prix d'entrée. Ensuite stop suiveur à clôture − 1,5 ATR (il ne fait que monter).
- Sortie forcée : 5e jour, vendredi soir (rien le week-end), ou news qui casse le scénario.

## Argent
- Risque 2 % du solde par trade (2 € sur 100 €). Taille = 2 € ÷ distance du stop.
  Exemple : or à 3 539 $, stop 3 % plus bas (≈ 106 $) → environ 0,02 once, soit environ 70 € d'exposition.
  L'exposition reste inférieure au capital : aucun vrai levier n'est utilisé.
- 1 position à la fois. 3 pertes d'affilée → 7 jours de pause. −10 % sur le mois → pause jusqu'au mois suivant.
  Solde ≤ 90 € → arrêt total et remise à plat.

## Ce que dit le backtest (bougies journalières, frais estimés)
| Méthode testée | 2004-2017 | 2018-2026 | Pire baisse |
|---|---|---|---|
| **Repli MM50, achat seul (retenue)** | +0,9 %/an | +1,6 %/an | 5 à 9 % |
| Repli MM50, achat + vente | +0,5 %/an | +1,6 %/an | 7 à 16 % |
| Cassure 20 jours, achat seul | +0,5 %/an | −1,5 %/an | 5 à 19 % |
| RSI 2 en tendance, achat seul | +0,4 %/an | +1,1 %/an | 3 à 11 % |

Environ 9 trades par an, 53 % de gagnants, gain moyen +0,10 R par trade sur 2018-2026.
En autorisant 15 jours et le week-end, la même méthode fait +2,1 %/an (2018-2026).
L'argent (métal) testé avec les mêmes règles fait moins bien (+0,2 %/an) : non retenu.

Limites : backtest sur le contrat à terme GC=F en dollars (pas le CFD Capital.com en euros), frais estimés,
pas de filtre d'annonces ni de fondamental dans le test, unité 4 h non testée (pas d'historique assez long).

## Plan de route
1. Au moins 1 mois en compte démo, ordres posés automatiquement par le bot (avec stop).
2. Bilan chaque samedi. Après 10 trades démo, comparaison avec le backtest.
3. Bryan décide seul du passage en réel. En réel, le bot ne pose plus d'ordre : il envoie l'ordre complet à recopier.
