#!/usr/bin/env python
"""
Gestion des comptes de l'équipe.

    python manage_users.py list
    python manage_users.py add <login>       # mot de passe demandé, jamais affiché
    python manage_users.py passwd <login>
    python manage_users.py remove <login>

Le mot de passe est saisi masqué (getpass) et n'est jamais écrit sur disque en
clair : seule son empreinte scrypt est stockée dans users.json.
"""

import sys
from getpass import getpass

from auth import hash_password, load_users, save_users


def _demander_mot_de_passe() -> str | None:
    mdp = getpass("Mot de passe : ")
    if len(mdp) < 8:
        print("❌ 8 caractères minimum.")
        return None
    if mdp != getpass("Confirmer     : "):
        print("❌ Les mots de passe ne correspondent pas.")
        return None
    return mdp


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 1

    action = sys.argv[1]
    users = load_users()

    if action == "list":
        if not users:
            print("Aucun compte. Crée-en un avec : python manage_users.py add <login>")
        for login in sorted(users):
            print(f"  • {login}")
        return 0

    if len(sys.argv) < 3:
        print(f"Login manquant : python manage_users.py {action} <login>")
        return 1
    login = sys.argv[2]

    if action == "remove":
        if login not in users:
            print(f"❌ Compte « {login} » introuvable.")
            return 1
        del users[login]
        save_users(users)
        print(f"✅ Compte « {login} » supprimé.")
        return 0

    if action in ("add", "passwd"):
        if action == "add" and login in users:
            print(f"❌ « {login} » existe déjà — utilise passwd pour le changer.")
            return 1
        if action == "passwd" and login not in users:
            print(f"❌ Compte « {login} » introuvable.")
            return 1

        mdp = _demander_mot_de_passe()
        if mdp is None:
            return 1

        users[login] = hash_password(mdp)
        save_users(users)
        print(f"✅ Compte « {login} » enregistré.")
        return 0

    print(f"Action inconnue : {action}")
    print(__doc__)
    return 1


if __name__ == "__main__":
    sys.exit(main())
