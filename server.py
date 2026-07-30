import asyncio
import csv
import io
import os
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Set

from fastapi import (
    Cookie, Depends, FastAPI, HTTPException, Request, WebSocket,
    WebSocketDisconnect, status,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, RedirectResponse, Response
from pydantic import BaseModel

import auth
import db
from collectors import collect_all
from config import POLL_INTERVAL_SECONDS, SESSION_MAX_AGE
from website_checker import check_websites_batch


def _filtrer_bruit_dns(loop, context):
    """
    Le checker teste des domaines devinés : la plupart n'existent pas. aiohttp
    résout le DNS derrière un asyncio.shield, si bien que chaque NXDOMAIN est
    journalisé par la boucle en plus d'être remonté à notre code — qui l'attrape
    déjà. Sur un lot de plusieurs milliers de leads, cela noie le log utile.
    On ne masque que ce cas précis ; tout le reste passe normalement.
    """
    exc = context.get("exception")
    if isinstance(exc, OSError) and "shielded future" in context.get("message", ""):
        return
    loop.default_exception_handler(context)


@asynccontextmanager
async def lifespan(app: FastAPI):
    asyncio.get_running_loop().set_exception_handler(_filtrer_bruit_dns)
    await db.init()
    tache = asyncio.create_task(radar_loop())
    yield
    tache.cancel()
    # Sans dispose(), les connexions Postgres restent ouvertes côté serveur
    # à chaque redéploiement et finissent par saturer le pool.
    await db.close()


app = FastAPI(title="AgenSyd Radar Leads", lifespan=lifespan)

# CORS restreint aux origines déclarées : avec des cookies de session,
# allow_origins=["*"] laisserait n'importe quel site appeler l'API au nom
# d'un utilisateur connecté.
origines = [o for o in os.getenv("CORS_ORIGINS", "").split(",") if o]
if origines:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origines,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )


# ══════════════════════════════════════════
# AUTHENTIFICATION
# ══════════════════════════════════════════

COOKIE = "radar_session"


async def utilisateur_courant(session: str | None = Cookie(default=None, alias=COOKIE)) -> str:
    """Dépendance FastAPI : refuse la requête si la session est absente/invalide."""
    login = await auth.verify_token(session)
    if login is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Authentification requise")
    return login


class Identifiants(BaseModel):
    login: str
    password: str


@app.post("/api/login")
async def login(ids: Identifiants, response: Response):
    if not await auth.authenticate(ids.login, ids.password):
        # Message volontairement vague : ne pas révéler quels logins existent.
        raise HTTPException(401, "Identifiant ou mot de passe incorrect.")

    response.set_cookie(
        COOKIE, auth.create_token(ids.login),
        max_age=SESSION_MAX_AGE,
        httponly=True,      # inaccessible au JavaScript → limite le vol par XSS
        samesite="lax",     # bloque l'envoi depuis un site tiers (CSRF)
        secure=os.getenv("COOKIE_SECURE", "false").lower() == "true",
        path="/",
    )
    return {"login": ids.login}


@app.post("/api/logout")
async def logout(response: Response):
    response.delete_cookie(COOKIE, path="/")
    return {"ok": True}


@app.get("/api/me")
async def me(login: str = Depends(utilisateur_courant)):
    return {"login": login}

connected_clients: Set[WebSocket] = set()

# Nombre de leads vérifiés avant chaque écriture en base + diffusion.
TAILLE_TRANCHE = 250


# ══════════════════════════════════════════
# WEBSOCKET
# ══════════════════════════════════════════

@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    # Le cookie de session est envoyé automatiquement lors du handshake :
    # c'est ce qui permet d'authentifier le flux temps réel, là où un en-tête
    # Authorization serait impossible depuis l'API WebSocket du navigateur.
    login = await auth.verify_token(websocket.cookies.get(COOKIE))
    if login is None:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return

    await websocket.accept()
    connected_clients.add(websocket)
    print(f"[WS] {login} connecté. Total : {len(connected_clients)}")

    await websocket.send_json({
        "type": "history",
        "leads": await db.get_leads(limit=200),
        "stats": await db.get_stats(),
    })

    try:
        while True:
            await websocket.receive_text()  # keepalive
    except WebSocketDisconnect:
        pass
    finally:
        connected_clients.discard(websocket)
        print(f"[WS] Client déconnecté. Total : {len(connected_clients)}")


async def broadcast(message: dict):
    if not connected_clients:
        return
    morts = set()
    for client in connected_clients:
        try:
            await client.send_json(message)
        except Exception:
            morts.add(client)
    connected_clients.difference_update(morts)


# ══════════════════════════════════════════
# BOUCLE PRINCIPALE
# ══════════════════════════════════════════

async def radar_loop():
    print(f"[RADAR] Démarrage — polling toutes les {POLL_INTERVAL_SECONDS}s")

    while True:
        try:
            collectes = await collect_all(datetime.now())

            # La base fait le dédoublonnage : seuls les leads jamais vus
            # ressortent, ce qui évite de re-notifier à chaque cycle.
            nouveaux = await db.insert_new(collectes)

            if nouveaux:
                # Premier broadcast immédiat : l'UI affiche les leads en
                # « checking » sans attendre la vérification des sites, qui
                # peut prendre plusieurs minutes sur un gros lot.
                await broadcast({
                    "type": "new_leads",
                    "leads": nouveaux,
                    "stats": await db.get_stats(),
                })
                print(f"[RADAR] {len(nouveaux)} nouveaux leads diffusés")
            else:
                print("[RADAR] Aucun nouveau lead")

            # On repart de la base plutôt que du retour d'insert_new : ça
            # rattrape aussi les leads laissés en « checking » par un
            # redémarrage ou un crash survenu en pleine vérification.
            a_verifier = await db.get_pending_checks()

            if a_verifier:
                # Vérification par tranches : sur un premier lot de plusieurs
                # milliers de leads, tout traiter d'un bloc n'écrivait rien en
                # base pendant plus de 10 minutes et l'UI restait à 0.
                total = len(a_verifier)
                for debut in range(0, total, TAILLE_TRANCHE):
                    tranche = a_verifier[debut:debut + TAILLE_TRANCHE]
                    await check_websites_batch(tranche)
                    await db.update_site_results(tranche)

                    await broadcast({
                        "type": "site_updates",
                        "leads": tranche,
                        "stats": await db.get_stats(),
                    })
                    fait = min(debut + TAILLE_TRANCHE, total)
                    sans_site = sum(1 for l in tranche if l["site_status"] == "no-site")
                    print(f"[RADAR] Sites vérifiés {fait}/{total} — {sans_site} sans site sur cette tranche")

                print("[RADAR] Vérification des sites terminée")

        except asyncio.CancelledError:
            raise
        except Exception as e:
            print(f"[RADAR] Erreur boucle : {e}")

        await asyncio.sleep(POLL_INTERVAL_SECONDS)


# ══════════════════════════════════════════
# ROUTES HTTP
# ══════════════════════════════════════════

class MajCRM(BaseModel):
    statut: str | None = None
    notes: str | None = None
    relance_le: str | None = None


@app.get("/api/leads")
async def get_leads(limit: int = 100, source: str = None, no_site: bool = False,
                    statut: str = None, secteur: str = None, q: str = None,
                    _: str = Depends(utilisateur_courant)):
    leads = await db.get_leads(
        limit=limit, source=source, no_site=no_site,
        statut=statut, secteur=secteur, recherche=q,
    )
    return {"leads": leads, "total": len(leads), "stats": await db.get_stats()}


@app.patch("/api/leads/{lead_id}")
async def patch_lead(lead_id: str, maj: MajCRM,
                     _: str = Depends(utilisateur_courant)):
    """Met à jour le suivi commercial d'un lead (statut, notes, relance)."""
    champs = maj.model_dump(exclude_none=True)
    if not champs:
        raise HTTPException(400, "Aucun champ à mettre à jour")

    try:
        lead = await db.update_crm(lead_id, champs)
    except ValueError as e:
        raise HTTPException(400, str(e))

    if lead is None:
        raise HTTPException(404, "Lead introuvable")

    await broadcast({"type": "lead_updated", "lead": lead,
                     "stats": await db.get_stats()})
    return lead


@app.get("/api/stats")
async def get_stats(_: str = Depends(utilisateur_courant)):
    return await db.get_stats()


@app.get("/api/export")
async def export_csv(no_site: bool = True, statut: str = None,
                     _: str = Depends(utilisateur_courant)):
    """Exporte les leads en CSV (par défaut, ceux sans site web)."""
    leads = await db.get_leads(limit=100000, no_site=no_site, statut=statut)

    output = io.StringIO()
    writer = csv.writer(output, delimiter=";")
    writer.writerow(["Nom", "Adresse", "Ville", "Code Postal", "SIRET", "SIREN",
                     "Secteur", "NAF", "Créé le", "Source", "Site", "Statut",
                     "Relance", "Notes", "Détecté le"])

    for l in leads:
        writer.writerow([
            l.get("nom", ""), l.get("adresse", ""), l.get("ville", ""),
            l.get("code_postal", ""), l.get("siret", ""), l.get("siren", ""),
            l.get("secteur", ""), l.get("naf", ""), l.get("date_creation", ""),
            l.get("source", ""), l.get("site_url") or "", l.get("statut", ""),
            l.get("relance_le") or "", l.get("notes", ""), l.get("time", ""),
        ])

    horodatage = datetime.now().strftime("%Y%m%d_%H%M")
    return Response(
        content="﻿" + output.getvalue(),  # BOM : Excel FR lit l'UTF-8
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition":
                f'attachment; filename="agensyd_leads_{horodatage}.csv"'
        },
    )


@app.get("/login")
async def page_login():
    return FileResponse("login.html")


@app.get("/")
async def root(session: str | None = Cookie(default=None, alias=COOKIE)):
    if await auth.verify_token(session) is None:
        return RedirectResponse("/login", status_code=302)
    return FileResponse("index.html")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("server:app", host="0.0.0.0", port=8000, reload=True)
