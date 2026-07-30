import asyncio
import re
import socket
import ssl
import unicodedata

import aiohttp
import certifi

from config import SITE_CHECK_CONCURRENCY, SITE_CHECK_TIMEOUT

TIMEOUT = aiohttp.ClientTimeout(total=SITE_CHECK_TIMEOUT)
SSL_CONTEXT = ssl.create_default_context(cafile=certifi.where())

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
    )
}

# Formes juridiques et mots vides : ne font pas partie du nom commercial et
# polluent la construction du slug de domaine.
STOPWORDS = {
    "sarl", "sas", "sasu", "eurl", "sci", "snc", "scop", "eirl", "sa",
    "le", "la", "les", "l", "de", "du", "des", "d", "et", "au", "aux", "chez",
}

# Un 200 ne suffit pas : registrars et hébergeurs servent des pages de parking.
PARKING_MARKERS = (
    "domain is for sale", "ce domaine est à vendre", "domaine réservé",
    "parked domain", "domain parking", "acheter ce domaine",
    "this domain is parked", "en construction", "coming soon",
    "site en cours de création", "default web page", "apache2 ubuntu default",
    "welcome to nginx", "index of /",
)


def _slugs(nom: str) -> list[str]:
    """Construit les variantes de domaine plausibles pour un nom commercial."""
    # Retire les accents : les noms de domaine sont en ASCII.
    sans_accent = "".join(
        c for c in unicodedata.normalize("NFD", nom)
        if unicodedata.category(c) != "Mn"
    )
    mots = [
        m for m in re.split(r"[^a-zA-Z0-9]+", sans_accent.lower())
        if m and m not in STOPWORDS
    ]
    if not mots:
        return []

    complet = "".join(mots)
    variantes = [complet]
    if len(mots) > 1:
        variantes.append("-".join(mots))
    # Un nom très long donne rarement un domaine : on tente aussi le noyau.
    if len(mots) > 2:
        variantes.append("".join(mots[:2]))

    # Trop court (< 4) : trop de faux positifs sur des domaines génériques.
    return [v for v in dict.fromkeys(variantes) if 4 <= len(v) <= 40]


def _is_personne_physique(nom: str) -> bool:
    """« PIAGET, Nathan, Garett » : un nom de personne, pas une enseigne."""
    return "," in nom and len(nom.split(",")) >= 2


def _ascii_lower(texte: str) -> str:
    sans_accent = "".join(
        c for c in unicodedata.normalize("NFD", texte)
        if unicodedata.category(c) != "Mn"
    )
    return sans_accent.lower()


async def _domaine_existe(hote: str) -> bool:
    """
    Résout le DNS avant toute requête HTTP.

    C'est le garde-fou de performance du checker : la plupart des domaines
    devinés n'existent pas, et sans ce filtre chaque candidat coûterait le
    timeout HTTP complet. Un lot de 4 000 leads passait de ~50 minutes à
    quelques minutes une fois les NXDOMAIN écartés en amont.
    """
    loop = asyncio.get_running_loop()
    try:
        await loop.getaddrinfo(hote, 443, proto=socket.IPPROTO_TCP)
        return True
    except (socket.gaierror, OSError):
        return False


async def _try_url(
    session: aiohttp.ClientSession, url: str, attendus: list[str]
) -> bool:
    """
    True si l'URL sert une vraie page appartenant *bien* à ce commerce.

    Le simple fait qu'un domaine réponde ne prouve rien : « T'OP MARKET » tombe
    sur topmarket.com, une société sans rapport. On exige donc que la page
    mentionne le nom du commerce ou sa ville.
    """
    try:
        async with session.get(url, allow_redirects=True) as resp:
            if resp.status >= 400:
                return False
            # 64 Ko : assez pour le <head>, le menu et le pied de page.
            chunk = (await resp.content.read(65536)).decode("utf-8", "ignore")
            page = _ascii_lower(chunk)
            if any(marker in page for marker in PARKING_MARKERS):
                return False
            return any(terme in page for terme in attendus)
    except Exception:
        return False


async def check_website(session: aiohttp.ClientSession, nom: str, ville: str) -> dict:
    """
    Cherche un site web pour un commerce.

    Ne teste que des domaines devinés depuis le nom : une trouvaille est fiable
    (site réellement servi), mais une absence ne prouve rien — d'où le champ
    `confidence`. Le scraping de moteurs de recherche a été retiré : DuckDuckGo
    renvoie une page anti-bot vide, l'ancien appel ne servait donc à rien.
    """
    if _is_personne_physique(nom):
        return {"has_site": False, "url": None, "confidence": "low"}

    # Enseigne portant le nom de sa commune (« CHATILLON-SUR-CHER ») : le
    # domaine deviné tombe sur le site de la mairie, et le contrôle par ville
    # se valide tout seul. Aucun moyen de discriminer, on s'abstient.
    nom_norm = re.sub(r"[^a-z0-9]", "", _ascii_lower(nom))
    ville_norm = re.sub(r"[^a-z0-9]", "", _ascii_lower(ville))
    if ville_norm and nom_norm == ville_norm:
        return {"has_site": False, "url": None, "confidence": "low"}

    # La ville est le seul signal réellement discriminant : un token du nom
    # apparaît toujours sur la page, puisque c'est le domaine lui-même
    # (gourdes.fr contient « gourdes »). Seule la commune prouve qu'on est bien
    # sur le site du commerce local et pas sur un homonyme national.
    if ville:
        attendus = [_ascii_lower(ville)]
    else:
        # Sans ville, on exige le nom complet en une seule expression.
        nom_complet = _ascii_lower(nom).strip()
        if len(nom_complet.split()) < 2:
            return {"has_site": False, "url": None, "confidence": "low"}
        attendus = [nom_complet]

    for slug in _slugs(nom):
        for tld in (".fr", ".com"):
            hote = f"www.{slug}{tld}"
            if not await _domaine_existe(hote):
                continue
            url = f"https://{hote}"
            if await _try_url(session, url, attendus):
                return {"has_site": True, "url": url, "confidence": "high"}

    return {"has_site": False, "url": None, "confidence": "low"}


async def check_websites_batch(leads: list) -> list:
    """
    Vérifie les leads en parallèle, avec un plafond de connexions simultanées.

    Sans sémaphore, un cycle de 3 000 leads ouvrirait des milliers de sockets
    d'un coup et ferait tomber le process.
    """
    if not leads:
        return leads

    semaphore = asyncio.Semaphore(SITE_CHECK_CONCURRENCY)
    connector = aiohttp.TCPConnector(
        ssl=SSL_CONTEXT, limit=SITE_CHECK_CONCURRENCY, ttl_dns_cache=300
    )

    async with aiohttp.ClientSession(
        timeout=TIMEOUT, headers=HEADERS, connector=connector
    ) as session:

        async def guarded(lead):
            async with semaphore:
                return await check_website(session, lead["nom"], lead.get("ville", ""))

        results = await asyncio.gather(
            *(guarded(l) for l in leads), return_exceptions=True
        )

    for lead, result in zip(leads, results):
        if isinstance(result, dict):
            lead["has_site"] = result["has_site"]
            lead["site_url"] = result["url"]
            lead["site_confidence"] = result["confidence"]
            lead["site_status"] = "has-site" if result["has_site"] else "no-site"
        else:
            lead["has_site"] = None
            lead["site_url"] = None
            lead["site_confidence"] = None
            lead["site_status"] = "unknown"

    return leads
