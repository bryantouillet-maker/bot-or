"""Envoie par e-mail les rapports de l'or ajoutés ou modifiés par un push (appelé par .github/workflows/email.yml).

Usage : python email_rapports.py <commit_avant> <commit_apres>
Les rapports crypto (rapports/crypto/) ne passent pas par ici : crypto.py envoie lui-même ses e-mails.
"""
import subprocess
import sys
from pathlib import Path

from bot import alerte_github, envoyer_email, envoyer_ntfy


def main():
    avant, apres = sys.argv[1], sys.argv[2]
    if set(avant) == {"0"}:          # premier push d'une branche : on prend le dernier commit seul
        avant = f"{apres}~1"
    fichiers = subprocess.run(["git", "diff", "--name-only", "--diff-filter=AM", avant, apres, "--", "rapports/"],
                              capture_output=True, text=True, check=True).stdout.split()
    fichiers = [f for f in fichiers if f.endswith(".md") and not f.startswith("rapports/crypto/")]
    if not fichiers:
        print("Aucun rapport or à envoyer.")
        return
    for f in fichiers:
        nom = Path(f).stem                      # ex. 2026-12-02-suivi
        mode = nom.split("-")[-1].upper()
        sujet, texte = f"Bot or : {mode} du {nom[:10]}", Path(f).read_text(encoding="utf-8")
        if not envoyer_email(sujet, texte) and not alerte_github(sujet, texte):
            print("ÉCHEC : rapport non envoyé")
        envoyer_ntfy(sujet, texte)


if __name__ == "__main__":
    main()
