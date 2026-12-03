"""Surveillance des deux bots (GitHub Actions, toutes les heures).

Alerte Bryan sur son téléphone si :
- le bot crypto n'a écrit aucun passage depuis plus de 75 minutes ;
- une routine du bot or n'a pas publié son rapport 3 h après son heure prévue.
Une même panne n'est signalée qu'une fois (journal/surveillance.json). Ne touche à aucun ordre.
"""
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from bot import notifier

ICI = Path(__file__).parent
ETAT = ICI / "journal" / "surveillance.json"
RETARD_CRYPTO = timedelta(minutes=75)
DELAI_OR = timedelta(hours=3)
# routines or (heure UTC) -> suffixe du rapport attendu
ROUTINES_OR = [  # (jours de la semaine, heure, minute, suffixe) ; lundi = 0
    ((0, 1, 2, 3), 22, 30, "suivi"),
    ((4,), 20, 30, "vendredi"),
    ((5,), 9, 0, "bilan"),
    ((6,), 19, 0, "scan"),
]


def dernier_passage_crypto():
    fichiers = sorted((ICI / "rapports" / "crypto").glob("*.md"))
    for f in reversed(fichiers[-3:]):
        dates = re.findall(r"## Passage du (\d{4}-\d{2}-\d{2} \d{2}:\d{2}) UTC", f.read_text(encoding="utf-8"))
        if dates:
            return datetime.strptime(dates[-1], "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc)
    return None


def rapports_or_manquants(maintenant):
    manquants = []
    for jours_avant in range(0, 8):
        jour = (maintenant - timedelta(days=jours_avant)).date()
        for jours, h, m, suffixe in ROUTINES_OR:
            if jour.weekday() not in jours:
                continue
            prevu = datetime(jour.year, jour.month, jour.day, h, m, tzinfo=timezone.utc)
            if prevu + DELAI_OR > maintenant or prevu < datetime(2026, 12, 3, tzinfo=timezone.utc):
                continue
            # le rapport peut être daté du jour UTC ou du jour à Paris (identiques pour ces horaires)
            if not list((ICI / "rapports").glob(f"{jour:%Y-%m-%d}-{suffixe}*.md")):
                manquants.append(f"{jour:%Y-%m-%d}-{suffixe}")
    return manquants


def main():
    maintenant = datetime.now(timezone.utc)
    etat = json.loads(ETAT.read_text(encoding="utf-8")) if ETAT.exists() else {"signale": []}
    deja = set(etat["signale"])
    alertes = []

    d = dernier_passage_crypto()
    if d is None or maintenant - d > RETARD_CRYPTO:
        cle = f"crypto-{d:%Y-%m-%d %H:%M}" if d else "crypto-aucun"
        if cle not in deja:
            alertes.append(f"Bot crypto : aucun passage depuis {d:%d/%m %H:%M} UTC" if d else "Bot crypto : aucun passage trouvé")
            deja.add(cle)
    print(f"Dernier passage crypto : {d}")

    for m in rapports_or_manquants(maintenant):
        if f"or-{m}" not in deja:
            alertes.append(f"Bot or : le rapport {m} n'a pas été publié (routine Claude non lancée ou en échec).")
            deja.add(f"or-{m}")

    etat["signale"] = sorted(deja)[-200:]
    etat["derniere_verification"] = maintenant.isoformat(timespec="minutes")
    ETAT.write_text(json.dumps(etat, indent=1), encoding="utf-8")
    if alertes:
        texte = "\n".join(alertes) + "\n\nLes positions restent protégées par leurs stop-loss. Vérifie GitHub (Actions) ou les routines Claude."
        print(texte)
        notifier(texte, sujet="Surveillance des bots : PROBLÈME")
    else:
        print("Tout va bien.")


if __name__ == "__main__":
    main()
