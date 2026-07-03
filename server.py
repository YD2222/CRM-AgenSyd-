import asyncio
import json
import os
from datetime import datetime, timedelta
from typing import Set
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.staticfiles import StaticFiles
from fastapi.responses import HTMLResponse, FileResponse
from fastapi.middleware.cors import CORSMiddleware

from collectors import collect_all
from website_checker import check_websites_batch
from config import POLL_INTERVAL_SECONDS, MAX_LEADS_HISTORY

app = FastAPI(title="AgenSyd Radar Leads")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# ── État global ──
leads_store: list = []
connected_clients: Set[WebSocket] = set()
last_check: datetime = datetime.now() - timedelta(hours=1)
stats = {
    "total": 0,
    "no_site": 0,
    "today": 0,
    "rate": 0,
    "sources": {"insee": 0, "bodacc": 0, "gouv": 0}
}


# ══════════════════════════════════════════
# WEBSOCKET
# ══════════════════════════════════════════

@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    await websocket.accept()
    connected_clients.add(websocket)
    print(f"[WS] Client connecté. Total : {len(connected_clients)}")
    
    # Envoyer l'historique immédiatement
    await websocket.send_json({
        "type": "history",
        "leads": leads_store[-50:],
        "stats": stats
    })
    
    try:
        while True:
            await websocket.receive_text()  # Keepalive
    except WebSocketDisconnect:
        connected_clients.discard(websocket)
        print(f"[WS] Client déconnecté. Total : {len(connected_clients)}")


async def broadcast(message: dict):
    """Envoie un message à tous les clients connectés"""
    if not connected_clients:
        return
    
    disconnected = set()
    for client in connected_clients:
        try:
            await client.send_json(message)
        except:
            disconnected.add(client)
    
    connected_clients -= disconnected


# ══════════════════════════════════════════
# BOUCLE PRINCIPALE
# ══════════════════════════════════════════

async def radar_loop():
    global last_check, leads_store, stats
    
    print(f"[RADAR] Démarrage — polling toutes les {POLL_INTERVAL_SECONDS}s")
    
    while True:
        try:
            now = datetime.now()
            
            # 1. Collecte depuis les APIs
            new_leads = await collect_all(last_check)
            last_check = now
            
            if new_leads:
                # 2. Vérification site web en batch
                new_leads = await check_websites_batch(new_leads)
                
                # 3. Ajout au store
                leads_store = new_leads + leads_store
                if len(leads_store) > MAX_LEADS_HISTORY:
                    leads_store = leads_store[:MAX_LEADS_HISTORY]
                
                # 4. Mise à jour stats
                today = datetime.now().date()
                no_site = [l for l in leads_store if l.get("site_status") == "no-site"]
                today_leads = [l for l in leads_store if datetime.fromisoformat(l["time"]).date() == today]
                
                stats = {
                    "total": len(leads_store),
                    "no_site": len(no_site),
                    "today": len(today_leads),
                    "rate": round(len(no_site) / len(leads_store) * 100) if leads_store else 0,
                    "sources": {
                        "insee": len([l for l in leads_store if l["source"] == "insee"]),
                        "bodacc": len([l for l in leads_store if l["source"] == "bodacc"]),
                        "gouv": len([l for l in leads_store if l["source"] == "gouv"]),
                    }
                }
                
                # 5. Broadcast aux clients
                await broadcast({
                    "type": "new_leads",
                    "leads": new_leads,
                    "stats": stats
                })
                
                print(f"[RADAR] {len(new_leads)} leads diffusés à {len(connected_clients)} clients")
        
        except Exception as e:
            print(f"[RADAR] Erreur boucle : {e}")
        
        await asyncio.sleep(POLL_INTERVAL_SECONDS)


@app.on_event("startup")
async def startup():
    asyncio.create_task(radar_loop())


# ══════════════════════════════════════════
# ROUTES HTTP
# ══════════════════════════════════════════

@app.get("/api/leads")
async def get_leads(limit: int = 100, source: str = None, no_site: bool = False):
    result = leads_store
    if source:
        result = [l for l in result if l["source"] == source]
    if no_site:
        result = [l for l in result if l.get("site_status") == "no-site"]
    return {"leads": result[:limit], "total": len(result), "stats": stats}


@app.get("/api/stats")
async def get_stats():
    return stats


@app.get("/api/export")
async def export_csv():
    """Exporte tous les leads sans site en CSV"""
    import csv
    import io
    
    no_site_leads = [l for l in leads_store if l.get("site_status") == "no-site"]
    
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["Nom", "Ville", "Code Postal", "SIRET", "Secteur", "NAF", "Source", "Reçu le"])
    
    for lead in no_site_leads:
        writer.writerow([
            lead.get("nom", ""),
            lead.get("ville", ""),
            lead.get("code_postal", ""),
            lead.get("siret", ""),
            lead.get("secteur", ""),
            lead.get("naf", ""),
            lead.get("source", ""),
            lead.get("time", ""),
        ])
    
    from fastapi.responses import Response
    return Response(
        content="\ufeff" + output.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=agensyd_leads.csv"}
    )


@app.get("/")
async def root():
    return FileResponse("index.html")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("server:app", host="0.0.0.0", port=8000, reload=True)
