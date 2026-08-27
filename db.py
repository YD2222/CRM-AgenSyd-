"""
Persistance des leads et du suivi commercial.

Un seul jeu de requêtes (SQLAlchemy Core) tourne sur **SQLite** en local et sur
**Postgres** en production : c'est DATABASE_URL qui décide. Maintenir deux
implémentations divergentes aurait fini par produire des bugs visibles
uniquement en production.

Les horodatages sont stockés en chaînes ISO 8601. Elles se comparent
lexicographiquement dans le bon ordre, ce qui permet des filtres de date
portables sans fonction SQL propre à un moteur (`date('now')` n'existe pas
en Postgres), et évite les soucis de sérialisation JSON du WebSocket.
"""

import asyncio
from datetime import datetime, timedelta

from sqlalchemy import (
    Column, Index, Integer, MetaData, String, Table, Text,
    func, select, update,
)
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from config import DATABASE_URL

# Statuts du pipeline commercial.
STATUTS = ("nouveau", "contacte", "rdv", "client", "perdu")

metadata = MetaData()

leads = Table(
    "leads", metadata,
    Column("id", String(64), primary_key=True),
    Column("nom", String(300), nullable=False),
    Column("ville", String(150), server_default=""),
    Column("code_postal", String(10), server_default=""),
    Column("adresse", String(300), server_default=""),
    Column("siret", String(20), server_default=""),
    Column("siren", String(15), server_default=""),
    Column("naf", String(10), server_default=""),
    Column("secteur", String(80), server_default="Commerce"),
    Column("icon", String(10), server_default=""),
    Column("source", String(20), server_default=""),
    Column("date_creation", String(30), server_default=""),
    Column("site_status", String(20), server_default="checking"),
    Column("has_site", Integer),
    Column("site_url", Text),
    Column("site_confidence", String(10)),
    Column("time", String(40), nullable=False),
    Column("statut", String(20), nullable=False, server_default="nouveau"),
    Column("notes", Text, nullable=False, server_default=""),
    Column("relance_le", String(20)),
    Column("updated_at", String(40)),
    Index("idx_leads_time", "time"),
    Index("idx_leads_statut", "statut"),
    Index("idx_leads_site", "site_status"),
    Index("idx_leads_secteur", "secteur"),
)

COLUMNS = (
    "id", "nom", "ville", "code_postal", "adresse", "siret", "siren", "naf",
    "secteur", "icon", "source", "date_creation", "site_status", "has_site",
    "site_url", "site_confidence", "time",
)

# Les comptes vivent en base, pas dans un fichier : le disque d'un conteneur
# Railway est éphémère, un users.json y serait perdu à chaque redéploiement.
users = Table(
    "users", metadata,
    Column("login", String(64), primary_key=True),
    Column("password_hash", String(200), nullable=False),
    Column("created_at", String(40)),
)

_engine = None
_session = None


def _normaliser_url(url: str) -> str:
    """
    Railway fournit DATABASE_URL en `postgres://` ou `postgresql://`, formes
    que SQLAlchemy route vers psycopg (synchrone). On force le driver asyncpg.
    """
    if url.startswith("postgres://"):
        url = url.replace("postgres://", "postgresql+asyncpg://", 1)
    elif url.startswith("postgresql://"):
        url = url.replace("postgresql://", "postgresql+asyncpg://", 1)
    elif url.startswith("sqlite:///"):
        url = url.replace("sqlite:///", "sqlite+aiosqlite:///", 1)
    return url


def est_postgres() -> bool:
    return "postgresql" in _normaliser_url(DATABASE_URL)


async def init():
    global _engine, _session
    url = _normaliser_url(DATABASE_URL)

    # pool_pre_ping : Railway coupe les connexions Postgres inactives, et sans
    # ce test la première requête après une accalmie échouerait.
    _engine = create_async_engine(url, pool_pre_ping=True, future=True)
    _session = async_sessionmaker(_engine, expire_on_commit=False)

    async with _engine.begin() as conn:
        await conn.run_sync(metadata.create_all)

    print(f"[DB] {'Postgres' if est_postgres() else 'SQLite'} prêt")


async def close():
    if _engine is not None:
        await _engine.dispose()


# ══════════════════════════════════════════
# COMPTES
# ══════════════════════════════════════════

async def get_user_hash(login: str) -> str | None:
    async with _session() as session:
        return (await session.execute(
            select(users.c.password_hash).where(users.c.login == login)
        )).scalar_one_or_none()


async def list_users() -> list[str]:
    async with _session() as session:
        return [r[0] for r in (await session.execute(
            select(users.c.login).order_by(users.c.login)
        )).all()]


async def upsert_user(login: str, password_hash: str):
    insert = pg_insert if est_postgres() else sqlite_insert
    async with _session() as session:
        await session.execute(
            insert(users)
            .values(login=login, password_hash=password_hash,
                    created_at=datetime.now().isoformat())
            .on_conflict_do_update(
                index_elements=["login"],
                set_={"password_hash": password_hash},
            )
        )
        await session.commit()


async def delete_user(login: str) -> bool:
    from sqlalchemy import delete as sql_delete
    async with _session() as session:
        resultat = await session.execute(
            sql_delete(users).where(users.c.login == login)
        )
        await session.commit()
        return bool(resultat.rowcount)


def _lead_key(lead: dict) -> str:
    """Identité stable d'un lead, pour ne jamais l'insérer deux fois."""
    return (
        lead.get("siret")
        or lead.get("siren")
        or f"{lead.get('nom', '').lower()}|{lead.get('ville', '').lower()}"
    )


# ══════════════════════════════════════════
# ÉCRITURE
# ══════════════════════════════════════════

async def insert_new(nouveaux: list[dict]) -> list[dict]:
    """
    Insère les leads inconnus et renvoie uniquement ceux réellement ajoutés.

    ON CONFLICT DO NOTHING fait le dédoublonnage : un commerce déjà en base
    conserve son statut CRM et ses notes, jamais écrasés par une collecte.
    """
    if not nouveaux:
        return []

    par_cle: dict[str, dict] = {}
    for lead in nouveaux:
        lead["id"] = _lead_key(lead)
        # Un même cycle peut contenir deux fois la même entité : ON CONFLICT
        # ne dédoublonne pas *à l'intérieur* d'un seul INSERT.
        par_cle[lead["id"]] = lead

    lignes = [{c: lead.get(c) for c in COLUMNS} for lead in par_cle.values()]
    insert = pg_insert if est_postgres() else sqlite_insert

    # Postgres plafonne à 32 767 paramètres par requête : au-delà, l'insertion
    # échoue en bloc (un cycle de 3 000 leads × 17 colonnes dépasse largement).
    # On découpe donc en paquets calibrés sur le nombre de colonnes.
    par_paquet = max(1, 30000 // len(COLUMNS))

    ajoutes = set()
    async with _session() as session:
        for debut in range(0, len(lignes), par_paquet):
            resultat = await session.execute(
                insert(leads).values(lignes[debut:debut + par_paquet])
                .on_conflict_do_nothing(index_elements=["id"])
                .returning(leads.c.id)
            )
            ajoutes.update(r[0] for r in resultat)
        await session.commit()

    return [lead for cle, lead in par_cle.items() if cle in ajoutes]


async def update_site_results(resultats: list[dict]):
    if not resultats:
        return
    async with _session() as session:
        for lead in resultats:
            await session.execute(
                update(leads).where(leads.c.id == lead["id"]).values(
                    site_status=lead.get("site_status"),
                    has_site=lead.get("has_site"),
                    site_url=lead.get("site_url"),
                    site_confidence=lead.get("site_confidence"),
                )
            )
        await session.commit()


async def update_crm(lead_id: str, champs: dict) -> dict | None:
    autorises = {"statut", "notes", "relance_le"}
    maj = {k: v for k, v in champs.items() if k in autorises}
    if not maj:
        return None
    if "statut" in maj and maj["statut"] not in STATUTS:
        raise ValueError(f"statut invalide : {maj['statut']}")

    maj["updated_at"] = datetime.now().isoformat()

    async with _session() as session:
        resultat = await session.execute(
            update(leads).where(leads.c.id == lead_id).values(**maj)
        )
        if not resultat.rowcount:
            return None
        await session.commit()
        ligne = (await session.execute(
            select(leads).where(leads.c.id == lead_id)
        )).mappings().first()

    return dict(ligne) if ligne else None


# ══════════════════════════════════════════
# LECTURE
# ══════════════════════════════════════════

async def get_leads(limit=100, source=None, no_site=False, statut=None,
                    secteur=None, recherche=None) -> list[dict]:
    requete = select(leads)
    if source:
        requete = requete.where(leads.c.source == source)
    if no_site:
        requete = requete.where(leads.c.site_status == "no-site")
    if statut:
        requete = requete.where(leads.c.statut == statut)
    if secteur:
        requete = requete.where(leads.c.secteur == secteur)
    if recherche:
        motif = f"%{recherche}%"
        requete = requete.where(
            leads.c.nom.ilike(motif) | leads.c.ville.ilike(motif)
        )

    requete = requete.order_by(leads.c.time.desc()).limit(limit)
    async with _session() as session:
        lignes = (await session.execute(requete)).mappings().all()
    return [dict(r) for r in lignes]


async def get_pending_checks(limit: int = 5000) -> list[dict]:
    """
    Leads dont le site n'a jamais été vérifié.

    Permet de reprendre après un redémarrage ou un crash survenu en pleine
    vérification : sans ça, ces leads resteraient bloqués en « checking »,
    puisqu'ils sont déjà en base et ne ressortent plus de insert_new.
    """
    async with _session() as session:
        lignes = (await session.execute(
            select(leads)
            .where(leads.c.site_status.in_(["checking", "unknown"]))
            .order_by(leads.c.time.desc())
            .limit(limit)
        )).mappings().all()
    return [dict(r) for r in lignes]


async def get_stats() -> dict:
    # Comparaison lexicographique sur ISO 8601 : portable SQLite/Postgres,
    # là où date('now','localtime') est propre à SQLite.
    debut_jour = datetime.now().replace(
        hour=0, minute=0, second=0, microsecond=0
    ).isoformat()

    async with _session() as session:
        total = (await session.execute(
            select(func.count()).select_from(leads)
        )).scalar_one()

        sans_site = (await session.execute(
            select(func.count()).select_from(leads)
            .where(leads.c.site_status == "no-site")
        )).scalar_one()

        aujourdhui = (await session.execute(
            select(func.count()).select_from(leads)
            .where(leads.c.time >= debut_jour)
        )).scalar_one()

        par_source = dict((await session.execute(
            select(leads.c.source, func.count()).group_by(leads.c.source)
        )).all())

        par_statut = dict((await session.execute(
            select(leads.c.statut, func.count()).group_by(leads.c.statut)
        )).all())

    return {
        "total": total,
        "no_site": sans_site,
        "today": aujourdhui,
        "rate": round(sans_site / total * 100) if total else 0,
        "sources": {
            "insee": par_source.get("insee", 0),
            "bodacc": par_source.get("bodacc", 0),
            "gouv": par_source.get("gouv", 0),
        },
        "statuts": {s: par_statut.get(s, 0) for s in STATUTS},
    }
