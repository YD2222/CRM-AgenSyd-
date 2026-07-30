#!/usr/bin/env python
"""
Copie les leads de la base SQLite locale vers Postgres.

    DATABASE_URL="postgresql://..." .venv/bin/python migrate_to_postgres.py [radar.db]

Le suivi commercial (statut, notes, relance) est préservé. Le script est
réexécutable sans risque : les leads déjà présents dans Postgres sont ignorés,
jamais écrasés — on ne perd donc pas le travail fait côté production si la
migration est relancée.
"""

import asyncio
import os
import sqlite3
import sys

import db


LOT = 500  # insertions par paquet : un INSERT de 4 000 lignes sature les paramètres


async def main() -> int:
    source = sys.argv[1] if len(sys.argv) > 1 else "radar.db"

    if not os.path.exists(source):
        print(f"❌ Base SQLite introuvable : {source}")
        return 1

    url = os.getenv("DATABASE_URL", "")
    if "postgres" not in url:
        print("❌ DATABASE_URL doit pointer vers Postgres.")
        print('   Exemple : DATABASE_URL="postgresql://user:pass@host:5432/railway" \\')
        print("             .venv/bin/python migrate_to_postgres.py")
        return 1

    conn = sqlite3.connect(source)
    conn.row_factory = sqlite3.Row
    lignes = [dict(r) for r in conn.execute("SELECT * FROM leads")]
    conn.close()

    if not lignes:
        print(f"⚠️  {source} ne contient aucun lead.")
        return 0

    print(f"{len(lignes)} leads à migrer depuis {source}")

    await db.init()
    avant = (await db.get_stats())["total"]

    # On passe par un INSERT direct plutôt que insert_new() : ce dernier
    # recalcule les identifiants et ne transporte pas les champs CRM.
    from sqlalchemy.dialects.postgresql import insert as pg_insert

    migres = 0
    async with db._session() as session:
        for debut in range(0, len(lignes), LOT):
            paquet = lignes[debut:debut + LOT]
            resultat = await session.execute(
                pg_insert(db.leads).values(paquet)
                .on_conflict_do_nothing(index_elements=["id"])
                .returning(db.leads.c.id)
            )
            migres += len(resultat.all())
            await session.commit()
            print(f"  {min(debut + LOT, len(lignes))}/{len(lignes)}")

    apres = await db.get_stats()
    await db.close()

    print(f"\n✅ {migres} leads ajoutés ({len(lignes) - migres} déjà présents)")
    print(f"   Postgres : {avant} → {apres['total']} leads, "
          f"{apres['no_site']} sans site")
    print(f"   Suivi CRM : {apres['statuts']}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
