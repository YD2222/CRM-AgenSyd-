"""
Persistance SQLite du radar.

Avant, tout vivait en mémoire : un redémarrage effaçait les leads et le même
commerce était re-notifié à chaque cycle. La table `leads` sert donc à la fois
de stockage durable et de mémoire de dédoublonnage (clé = SIRET/SIREN).

sqlite3 est synchrone : chaque appel public est enveloppé dans asyncio.to_thread
pour ne pas bloquer la boucle d'événements pendant les insertions en masse.
"""

import asyncio
import sqlite3
from datetime import datetime

from config import DB_PATH

# Statuts du pipeline commercial.
STATUTS = ("nouveau", "contacte", "rdv", "client", "perdu")

SCHEMA = """
CREATE TABLE IF NOT EXISTS leads (
    id              TEXT PRIMARY KEY,
    nom             TEXT NOT NULL,
    ville           TEXT DEFAULT '',
    code_postal     TEXT DEFAULT '',
    adresse         TEXT DEFAULT '',
    siret           TEXT DEFAULT '',
    siren           TEXT DEFAULT '',
    naf             TEXT DEFAULT '',
    secteur         TEXT DEFAULT 'Commerce',
    icon            TEXT DEFAULT '',
    source          TEXT DEFAULT '',
    date_creation   TEXT DEFAULT '',
    site_status     TEXT DEFAULT 'checking',
    has_site        INTEGER,
    site_url        TEXT,
    site_confidence TEXT,
    time            TEXT NOT NULL,
    statut          TEXT NOT NULL DEFAULT 'nouveau',
    notes           TEXT NOT NULL DEFAULT '',
    relance_le      TEXT,
    updated_at      TEXT
);
CREATE INDEX IF NOT EXISTS idx_leads_time    ON leads(time DESC);
CREATE INDEX IF NOT EXISTS idx_leads_statut  ON leads(statut);
CREATE INDEX IF NOT EXISTS idx_leads_site    ON leads(site_status);
CREATE INDEX IF NOT EXISTS idx_leads_secteur ON leads(secteur);
"""

COLUMNS = (
    "id", "nom", "ville", "code_postal", "adresse", "siret", "siren", "naf",
    "secteur", "icon", "source", "date_creation", "site_status", "has_site",
    "site_url", "site_confidence", "time",
)


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    # WAL : le thread d'écriture du radar ne bloque pas les lectures HTTP.
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def _lead_key(lead: dict) -> str:
    """Identité stable d'un lead, pour ne jamais l'insérer deux fois."""
    return (
        lead.get("siret")
        or lead.get("siren")
        or f"{lead.get('nom', '').lower()}|{lead.get('ville', '').lower()}"
    )


# ══════════════════════════════════════════
# INITIALISATION
# ══════════════════════════════════════════

def _init_sync():
    with _connect() as conn:
        conn.executescript(SCHEMA)


async def init():
    await asyncio.to_thread(_init_sync)


# ══════════════════════════════════════════
# ÉCRITURE
# ══════════════════════════════════════════

def _insert_new_sync(leads: list[dict]) -> list[dict]:
    """
    Insère les leads inconnus et renvoie uniquement ceux réellement ajoutés.

    INSERT OR IGNORE sur la clé primaire fait le dédoublonnage : un commerce
    déjà en base n'écrase pas son statut CRM ni ses notes.
    """
    if not leads:
        return []

    inserted = []
    with _connect() as conn:
        for lead in leads:
            lead["id"] = _lead_key(lead)
            row = [lead.get(c) for c in COLUMNS]
            cur = conn.execute(
                f"INSERT OR IGNORE INTO leads ({','.join(COLUMNS)}) "
                f"VALUES ({','.join('?' * len(COLUMNS))})",
                row,
            )
            if cur.rowcount:
                inserted.append(lead)
    return inserted


async def insert_new(leads: list[dict]) -> list[dict]:
    return await asyncio.to_thread(_insert_new_sync, leads)


def _update_site_sync(leads: list[dict]):
    with _connect() as conn:
        conn.executemany(
            "UPDATE leads SET site_status=?, has_site=?, site_url=?, "
            "site_confidence=? WHERE id=?",
            [
                (l.get("site_status"), l.get("has_site"), l.get("site_url"),
                 l.get("site_confidence"), l["id"])
                for l in leads
            ],
        )


async def update_site_results(leads: list[dict]):
    await asyncio.to_thread(_update_site_sync, leads)


def _update_crm_sync(lead_id: str, champs: dict) -> dict | None:
    autorises = {"statut", "notes", "relance_le"}
    maj = {k: v for k, v in champs.items() if k in autorises}
    if not maj:
        return None
    if "statut" in maj and maj["statut"] not in STATUTS:
        raise ValueError(f"statut invalide : {maj['statut']}")

    maj["updated_at"] = datetime.now().isoformat()
    assignations = ", ".join(f"{k}=?" for k in maj)

    with _connect() as conn:
        cur = conn.execute(
            f"UPDATE leads SET {assignations} WHERE id=?",
            [*maj.values(), lead_id],
        )
        if not cur.rowcount:
            return None
        row = conn.execute("SELECT * FROM leads WHERE id=?", (lead_id,)).fetchone()
        return dict(row) if row else None


async def update_crm(lead_id: str, champs: dict) -> dict | None:
    return await asyncio.to_thread(_update_crm_sync, lead_id, champs)


# ══════════════════════════════════════════
# LECTURE
# ══════════════════════════════════════════

def _get_leads_sync(limit, source, no_site, statut, secteur, recherche) -> list[dict]:
    clauses, params = [], []
    if source:
        clauses.append("source = ?")
        params.append(source)
    if no_site:
        clauses.append("site_status = 'no-site'")
    if statut:
        clauses.append("statut = ?")
        params.append(statut)
    if secteur:
        clauses.append("secteur = ?")
        params.append(secteur)
    if recherche:
        clauses.append("(nom LIKE ? OR ville LIKE ?)")
        params += [f"%{recherche}%", f"%{recherche}%"]

    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with _connect() as conn:
        rows = conn.execute(
            f"SELECT * FROM leads {where} ORDER BY time DESC LIMIT ?",
            [*params, limit],
        ).fetchall()
    return [dict(r) for r in rows]


async def get_leads(limit=100, source=None, no_site=False, statut=None,
                    secteur=None, recherche=None) -> list[dict]:
    return await asyncio.to_thread(
        _get_leads_sync, limit, source, no_site, statut, secteur, recherche
    )


def _get_pending_checks_sync(limit: int) -> list[dict]:
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM leads WHERE site_status IN ('checking','unknown') "
            "ORDER BY time DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [dict(r) for r in rows]


async def get_pending_checks(limit: int = 5000) -> list[dict]:
    """
    Leads dont le site n'a jamais été vérifié.

    Permet de reprendre après un redémarrage ou un crash survenu en pleine
    vérification : sans ça, ces leads resteraient bloqués en « checking »,
    puisqu'ils sont déjà en base et ne ressortent plus de insert_new.
    """
    return await asyncio.to_thread(_get_pending_checks_sync, limit)


def _get_stats_sync() -> dict:
    with _connect() as conn:
        total = conn.execute("SELECT COUNT(*) FROM leads").fetchone()[0]
        no_site = conn.execute(
            "SELECT COUNT(*) FROM leads WHERE site_status='no-site'"
        ).fetchone()[0]
        today = conn.execute(
            "SELECT COUNT(*) FROM leads WHERE date(time) = date('now','localtime')"
        ).fetchone()[0]
        par_source = {
            r["source"]: r["n"] for r in conn.execute(
                "SELECT source, COUNT(*) n FROM leads GROUP BY source"
            )
        }
        par_statut = {
            r["statut"]: r["n"] for r in conn.execute(
                "SELECT statut, COUNT(*) n FROM leads GROUP BY statut"
            )
        }

    return {
        "total": total,
        "no_site": no_site,
        "today": today,
        "rate": round(no_site / total * 100) if total else 0,
        "sources": {
            "insee": par_source.get("insee", 0),
            "bodacc": par_source.get("bodacc", 0),
            "gouv": par_source.get("gouv", 0),
        },
        "statuts": {s: par_statut.get(s, 0) for s in STATUTS},
    }


async def get_stats() -> dict:
    return await asyncio.to_thread(_get_stats_sync)
