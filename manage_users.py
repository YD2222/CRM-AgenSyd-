#!/usr/bin/env python
"""
Gestion des comptes de l'équipe.

    python manage_users.py list
    python manage_users.py add <login>       # mot de passe demandé, jamais affiché
    python manage_users.py passwd <login>
    python manage_users.py remove <login>

Les comptes sont stockés dans la base pointée par DATABASE_URL — donc dans
Postgres en production. Pour agir sur la base de prod :

    railway run python manage_users.py add marie

Le mot de passe est saisi masqué (getpass) et n'est jamais écrit en clair :
seule son empreinte scrypt est enregistrée.
"""

import asyncio
import sys
from getpass import getpass

import db
from auth import hash_password


def _demander_mot_de_passe() -> str | None:
    mdp = getpass("Mot de passe : ")
    if len(mdp) < 8:
        print("❌ 8 caractères minimum.")
        return None
    if mdp != getpass("Confirmer     : "):
        print("❌ Les mots de passe ne correspondent pas.")
        return None
    return mdp


async def executer(action: str, login: str | None) -> int:
    await db.init()
    try:
        comptes = await db.list_users()

        if action == "list":
            cible = "Postgres" if db.est_postgres() else "SQLite"
            print(f"Comptes ({cible}) :")
            if not comptes:
                print("  aucun — crée-en un avec : python manage_users.py add <login>")
            for nom in comptes:
                print(f"  • {nom}")
            return 0

        if action == "remove":
            if not await db.delete_user(login):
                print(f"❌ Compte « {login} » introuvable.")
                return 1
            print(f"✅ Compte « {login} » supprimé.")
            return 0

        if action in ("add", "passwd"):
            if action == "add" and login in comptes:
                print(f"❌ « {login} » existe déjà — utilise passwd pour le changer.")
                return 1
            if action == "passwd" and login not in comptes:
                print(f"❌ Compte « {login} » introuvable.")
                return 1

            mdp = _demander_mot_de_passe()
            if mdp is None:
                return 1

            await db.upsert_user(login, hash_password(mdp))
            print(f"✅ Compte « {login} » enregistré.")
            return 0

        print(f"Action inconnue : {action}")
        print(__doc__)
        return 1
    finally:
        await db.close()


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 1

    action = sys.argv[1]
    login = None
    if action != "list":
        if len(sys.argv) < 3:
            print(f"Login manquant : python manage_users.py {action} <login>")
            return 1
        login = sys.argv[2]

    return asyncio.run(executer(action, login))


if __name__ == "__main__":
    sys.exit(main())
