import aiohttp
import asyncio
import base64
import time
from datetime import datetime, timedelta
from config import *

# ── Token INSEE en cache ──
_insee_token = None
_insee_token_expires = 0

SECTEUR_MAP = {
    "56.10A": "Restaurant", "56.10B": "Restauration rapide",
    "56.30Z": "Bar / Café", "55.10Z": "Hôtel",
    "55.20Z": "Hébergement", "96.02A": "Coiffeur",
    "96.02B": "Institut de beauté", "96.04Z": "Spa / Bien-être",
    "10.71C": "Boulangerie", "47.76Z": "Fleuriste",
    "93.13Z": "Salle de sport", "47.11B": "Commerce alimentaire",
    "56.21Z": "Traiteur", "55.30Z": "Camping", "93.29Z": "Loisirs",
}

ICON_MAP = {
    "Restaurant": "🍽", "Restauration rapide": "🍔", "Bar / Café": "🍺",
    "Hôtel": "🏨", "Hébergement": "🏡", "Coiffeur": "✂️",
    "Institut de beauté": "💆", "Spa / Bien-être": "🧖",
    "Boulangerie": "🥐", "Fleuriste": "🌸", "Salle de sport": "💪",
    "Commerce alimentaire": "🛒", "Traiteur": "🍱",
    "Camping": "⛺", "Loisirs": "🎡",
}


# ══════════════════════════════════════════
# INSEE SIRENE
# ══════════════════════════════════════════

async def get_insee_token() -> str:
    global _insee_token, _insee_token_expires
    
    if _insee_token and time.time() < _insee_token_expires:
        return _insee_token
    
    credentials = f"{INSEE_CONSUMER_KEY}:{INSEE_CONSUMER_SECRET}"
    encoded = base64.b64encode(credentials.encode()).decode()
    
    async with aiohttp.ClientSession() as session:
        async with session.post(
            "https://api.insee.fr/token",
            headers={
                "Authorization": f"Basic {encoded}",
                "Content-Type": "application/x-www-form-urlencoded"
            },
            data="grant_type=client_credentials"
        ) as resp:
            if resp.status == 200:
                data = await resp.json()
                _insee_token = data["access_token"]
                _insee_token_expires = time.time() + data.get("expires_in", 604800) - 60
                return _insee_token
            else:
                raise Exception(f"INSEE auth failed: {resp.status}")


async def collect_insee(last_check: datetime) -> list:
    """Récupère les nouvelles entreprises depuis INSEE SIRENE"""
    leads = []
    
    try:
        token = await get_insee_token()
        
        # Date de début formatée pour l'API
        date_str = last_check.strftime("%Y-%m-%dT%H:%M:%S")
        naf_filter = " OR ".join([f'activitePrincipaleEtablissement:"{n}"' for n in CODES_NAF_CIBLES])
        
        params = {
            "q": f"({naf_filter}) AND dateCreationEtablissement:[{date_str} TO *]",
            "nombre": 100,
            "champs": "siren,siret,denominationUniteLegale,denominationUsuelleEtablissement,activitePrincipaleEtablissement,codePostalEtablissement,libelleCommuneEtablissement,dateCreationEtablissement,trancheEffectifsEtablissement",
        }
        
        async with aiohttp.ClientSession() as session:
            async with session.get(
                "https://api.insee.fr/entreprises/sirene/V3.11/siret",
                headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                params=params
            ) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    etablissements = data.get("etablissements", [])
                    
                    for etab in etablissements:
                        ul = etab.get("uniteLegale", {})
                        ad = etab.get("adresseEtablissement", {})
                        naf = etab.get("activitePrincipaleEtablissement", "")
                        secteur = SECTEUR_MAP.get(naf, "Commerce")
                        nom = (
                            etab.get("denominationUsuelleEtablissement") or
                            ul.get("denominationUniteLegale") or
                            f"{ul.get('prenomUsuelUniteLegale', '')} {ul.get('nomUniteLegale', '')}".strip()
                        )
                        
                        if not nom:
                            continue
                        
                        leads.append({
                            "id": etab.get("siret", str(time.time())),
                            "nom": nom,
                            "ville": etab.get("libelleCommuneEtablissement", ""),
                            "code_postal": ad.get("codePostalEtablissement", ""),
                            "siret": etab.get("siret", ""),
                            "siren": etab.get("siren", ""),
                            "naf": naf,
                            "secteur": secteur,
                            "icon": ICON_MAP.get(secteur, "🏪"),
                            "source": "insee",
                            "site_status": "checking",
                            "has_site": None,
                            "site_url": None,
                            "time": datetime.now().isoformat(),
                        })
    
    except Exception as e:
        print(f"[INSEE] Erreur : {e}")
    
    return leads


# ══════════════════════════════════════════
# BODACC
# ══════════════════════════════════════════

async def collect_bodacc(last_check: datetime) -> list:
    """Récupère les nouvelles annonces de création depuis BODACC"""
    leads = []
    
    try:
        date_str = last_check.strftime("%Y-%m-%d")
        
        params = {
            "where": f"familleavis_lib='Créations' AND dateparution>='{date_str}'",
            "select": "commercant,ville,cp,registre,listepersonnes,dateparution,typeavis_lib",
            "order_by": "dateparution DESC",
            "limit": 100,
        }
        
        async with aiohttp.ClientSession() as session:
            async with session.get(BODACC_BASE_URL, params=params) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    results = data.get("results", [])
                    
                    for item in results:
                        nom = item.get("commercant", "")
                        if not nom:
                            # Essai via listepersonnes
                            lp = item.get("listepersonnes")
                            if lp and isinstance(lp, list) and len(lp) > 0:
                                p = lp[0].get("personne", {})
                                nom = p.get("denomination", "") or f"{p.get('prenomUsuel', '')} {p.get('nom', '')}".strip()
                        
                        if not nom:
                            continue
                        
                        registre = item.get("registre", [])
                        siret = registre[0] if registre else ""
                        
                        leads.append({
                            "id": f"bodacc_{siret}_{time.time()}",
                            "nom": nom,
                            "ville": item.get("ville", ""),
                            "code_postal": item.get("cp", ""),
                            "siret": str(siret).replace(" ", ""),
                            "siren": str(siret).replace(" ", "")[:9] if siret else "",
                            "naf": "",
                            "secteur": "Commerce",
                            "icon": "🏪",
                            "source": "bodacc",
                            "site_status": "checking",
                            "has_site": None,
                            "site_url": None,
                            "time": datetime.now().isoformat(),
                        })
    
    except Exception as e:
        print(f"[BODACC] Erreur : {e}")
    
    return leads


# ══════════════════════════════════════════
# DATA.GOUV.FR — Recherche Entreprises
# ══════════════════════════════════════════

async def collect_gouv(last_check: datetime) -> list:
    """Récupère les nouvelles entreprises via l'API data.gouv.fr"""
    leads = []
    
    try:
        # On cherche par codes NAF en plusieurs requêtes
        naf_sample = CODES_NAF_CIBLES[:5]  # 5 NAF par cycle pour rester dans les limites
        
        async with aiohttp.ClientSession() as session:
            for naf in naf_sample:
                params = {
                    "activite_principale": naf,
                    "date_creation_min": last_check.strftime("%Y-%m-%d"),
                    "per_page": 25,
                    "page": 1,
                }
                
                try:
                    async with session.get(GOUV_BASE_URL, params=params) as resp:
                        if resp.status == 200:
                            data = await resp.json()
                            results = data.get("results", [])
                            secteur = SECTEUR_MAP.get(naf, "Commerce")
                            
                            for item in results:
                                nom = item.get("nom_complet", "") or item.get("nom_raison_sociale", "")
                                if not nom:
                                    continue
                                
                                # Récupérer le premier établissement
                                etabs = item.get("matching_etablissements", [])
                                etab = etabs[0] if etabs else {}
                                
                                leads.append({
                                    "id": f"gouv_{item.get('siren', '')}_{time.time()}",
                                    "nom": nom,
                                    "ville": etab.get("libelle_commune", ""),
                                    "code_postal": etab.get("code_postal", ""),
                                    "siret": etab.get("siret", ""),
                                    "siren": item.get("siren", ""),
                                    "naf": naf,
                                    "secteur": secteur,
                                    "icon": ICON_MAP.get(secteur, "🏪"),
                                    "source": "gouv",
                                    "site_status": "checking",
                                    "has_site": None,
                                    "site_url": None,
                                    "time": datetime.now().isoformat(),
                                })
                        
                        await asyncio.sleep(0.15)  # Respect rate limit 7 req/sec
                
                except Exception as e:
                    print(f"[GOUV] Erreur NAF {naf}: {e}")
                    continue
    
    except Exception as e:
        print(f"[GOUV] Erreur générale : {e}")
    
    return leads


# ══════════════════════════════════════════
# COLLECTEUR PRINCIPAL
# ══════════════════════════════════════════

async def collect_all(last_check: datetime) -> list:
    """Lance tous les collecteurs en parallèle"""
    print(f"\n[RADAR] Collecte depuis {last_check.strftime('%H:%M:%S')}...")
    
    results = await asyncio.gather(
        collect_insee(last_check),
        collect_bodacc(last_check),
        collect_gouv(last_check),
        return_exceptions=True
    )
    
    all_leads = []
    sources = ["INSEE", "BODACC", "data.gouv"]
    
    for i, result in enumerate(results):
        if isinstance(result, list):
            print(f"[{sources[i]}] {len(result)} nouveaux leads")
            all_leads.extend(result)
        else:
            print(f"[{sources[i]}] Erreur : {result}")
    
    # Dédoublonnage par SIRET
    seen_sirets = set()
    unique_leads = []
    for lead in all_leads:
        siret = lead.get("siret", "")
        if siret and siret in seen_sirets:
            continue
        if siret:
            seen_sirets.add(siret)
        unique_leads.append(lead)
    
    print(f"[RADAR] {len(unique_leads)} leads uniques après dédoublonnage")
    return unique_leads
