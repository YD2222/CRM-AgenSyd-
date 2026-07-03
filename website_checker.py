import aiohttp
import asyncio
import re

# Timeout court pour ne pas ralentir le pipeline
TIMEOUT = aiohttp.ClientTimeout(total=5)

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"
}

async def check_website(nom: str, ville: str) -> dict:
    """
    Vérifie si un commerce a un site web.
    Stratégie : recherche Google + tentative d'accès direct.
    Retourne : { has_site: bool, url: str|None }
    """
    # Nettoyage du nom pour la recherche
    nom_clean = re.sub(r'[^a-zA-Z0-9\s]', '', nom).strip()
    
    # Tentative 1 : URL directe évidente
    slug = nom_clean.lower().replace(' ', '')
    urls_to_try = [
        f"https://www.{slug}.fr",
        f"https://{slug}.fr",
        f"https://www.{slug}.com",
    ]
    
    async with aiohttp.ClientSession(timeout=TIMEOUT, headers=HEADERS) as session:
        # Test des URLs directes
        for url in urls_to_try:
            try:
                async with session.head(url, allow_redirects=True) as resp:
                    if resp.status < 400:
                        return {"has_site": True, "url": url}
            except:
                continue
        
        # Tentative 2 : Recherche via DuckDuckGo
        try:
            query = f"{nom} {ville} site officiel"
            search_url = f"https://api.duckduckgo.com/?q={query}&format=json&no_redirect=1"
            async with session.get(search_url) as resp:
                if resp.status == 200:
                    data = await resp.json(content_type=None)
                    abstract_url = data.get("AbstractURL", "")
                    if abstract_url and "google" not in abstract_url and "facebook" not in abstract_url:
                        return {"has_site": True, "url": abstract_url}
        except:
            pass
    
    return {"has_site": False, "url": None}


async def check_websites_batch(leads: list) -> list:
    """Vérifie plusieurs commerces en parallèle"""
    tasks = [check_website(l["nom"], l["ville"]) for l in leads]
    results = await asyncio.gather(*tasks, return_exceptions=True)
    
    for lead, result in zip(leads, results):
        if isinstance(result, dict):
            lead["has_site"] = result["has_site"]
            lead["site_url"] = result["url"]
            lead["site_status"] = "has-site" if result["has_site"] else "no-site"
        else:
            lead["has_site"] = None
            lead["site_url"] = None
            lead["site_status"] = "checking"
    
    return leads
