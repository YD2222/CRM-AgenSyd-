import aiohttp
import asyncio
import json
import ssl
import time
import certifi
from datetime import datetime, timedelta
from config import (
    INSEE_API_KEY, INSEE_BASE_URL, BODACC_BASE_URL, GOUV_BASE_URL,
    CODES_NAF_CIBLES, ENABLE_GOUV,
)

# Les builds Python de python.org n'ont pas de CA bundle système utilisable :
# sans ça, toutes les requêtes HTTPS échouent en CERTIFICATE_VERIFY_FAILED.
SSL_CONTEXT = ssl.create_default_context(cafile=certifi.where())


def _connector() -> aiohttp.TCPConnector:
    return aiohttp.TCPConnector(ssl=SSL_CONTEXT)


# INSEE masque les données des entreprises non-diffusibles : tous les champs
# valent littéralement "[ND]". Ces leads sont inexploitables, on les jette.
ND = "[ND]"

# Fenêtre glissante : on considère "nouvelle" une entreprise créée depuis N jours.
# Le dédoublonnage persistant par SIRET évite de re-notifier les mêmes.
LOOKBACK_DAYS = 30

# Garde-fou pagination : 10 pages × 1000 = 10 000 établissements max par cycle.
MAX_PAGES = 10
PAGE_SIZE = 1000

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


def _clean(value) -> str:
    """Normalise une valeur INSEE : None et [ND] deviennent une chaîne vide."""
    if not value or value == ND:
        return ""
    return str(value).strip()


def _base_lead(**kwargs) -> dict:
    """Squelette commun à tous les leads, quelle que soit la source."""
    lead = {
        "id": "", "nom": "", "ville": "", "code_postal": "", "adresse": "",
        "siret": "", "siren": "", "naf": "", "secteur": "Commerce",
        "icon": "🏪", "source": "", "date_creation": "",
        "site_status": "checking", "has_site": None, "site_url": None,
        "site_confidence": None,
        "time": datetime.now().isoformat(),
    }
    lead.update(kwargs)
    return lead


# ══════════════════════════════════════════
# INSEE SIRENE — portail api.insee.fr/api-sirene/3.11
# ══════════════════════════════════════════
# Migration depuis l'ancien portail (OAuth /token + /entreprises/sirene/V3.11),
# désormais hors service. Le nouveau portail utilise une clé simple en header.

def _insee_query(since: str) -> str:
    """
    Construit la requête SIRENE.

    activitePrincipaleEtablissement et etatAdministratifEtablissement sont des
    variables *périodiques* : sans le wrapper periode(...), l'API renvoie
    « Erreur de syntaxe dans le paramètre q ».
    """
    naf_filter = " OR ".join(
        f"activitePrincipaleEtablissement:{naf}" for naf in CODES_NAF_CIBLES
    )
    return (
        f"periode({naf_filter})"
        f" AND dateCreationEtablissement:[{since} TO *]"
        f" AND periode(etatAdministratifEtablissement:A)"
    )


def _parse_insee_etab(etab: dict) -> dict | None:
    """Transforme un établissement SIRENE en lead, ou None s'il est inexploitable."""
    # Les champs périodiques vivent dans periodesEtablissement, pas à la racine.
    periodes = etab.get("periodesEtablissement") or [{}]
    periode = periodes[0]
    ul = etab.get("uniteLegale", {}) or {}
    adresse = etab.get("adresseEtablissement", {}) or {}

    nom = (
        _clean(periode.get("denominationUsuelleEtablissement"))
        or _clean(ul.get("denominationUniteLegale"))
        or " ".join(filter(None, [
            _clean(ul.get("prenomUsuelUniteLegale")),
            _clean(ul.get("nomUniteLegale")),
        ])).strip()
    )
    if not nom:
        return None  # non-diffusible ou incomplet

    naf = _clean(periode.get("activitePrincipaleEtablissement"))
    secteur = SECTEUR_MAP.get(naf, "Commerce")

    voie = " ".join(filter(None, [
        _clean(adresse.get("numeroVoieEtablissement")),
        _clean(adresse.get("typeVoieEtablissement")),
        _clean(adresse.get("libelleVoieEtablissement")),
    ])).strip()

    return _base_lead(
        id=etab.get("siret", ""),
        nom=nom,
        ville=_clean(adresse.get("libelleCommuneEtablissement")),
        code_postal=_clean(adresse.get("codePostalEtablissement")),
        adresse=voie,
        siret=_clean(etab.get("siret")),
        siren=_clean(etab.get("siren")),
        naf=naf,
        secteur=secteur,
        icon=ICON_MAP.get(secteur, "🏪"),
        source="insee",
        date_creation=_clean(etab.get("dateCreationEtablissement")),
    )


async def collect_insee(last_check: datetime) -> list:
    """Récupère les entreprises récemment créées depuis INSEE SIRENE."""
    if not INSEE_API_KEY:
        print("[INSEE] Pas de clé API (INSEE_API_KEY vide) — collecteur ignoré")
        return []

    leads = []
    since = (datetime.now() - timedelta(days=LOOKBACK_DAYS)).strftime("%Y-%m-%d")
    query = _insee_query(since)
    headers = {
        "X-INSEE-Api-Key-Integration": INSEE_API_KEY,
        "Accept": "application/json",
    }
    champs = ",".join([
        "siren", "siret", "dateCreationEtablissement",
        "denominationUniteLegale", "nomUniteLegale", "prenomUsuelUniteLegale",
        "denominationUsuelleEtablissement", "activitePrincipaleEtablissement",
        "codePostalEtablissement", "libelleCommuneEtablissement",
        "numeroVoieEtablissement", "typeVoieEtablissement", "libelleVoieEtablissement",
    ])

    try:
        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=60), connector=_connector()
        ) as session:
            curseur = "*"
            for page in range(MAX_PAGES):
                params = {
                    "q": query,
                    "nombre": PAGE_SIZE,
                    "curseur": curseur,
                    "champs": champs,
                }
                async with session.get(
                    INSEE_BASE_URL, headers=headers, params=params
                ) as resp:
                    if resp.status == 404:
                        break  # aucun résultat : réponse normale côté INSEE
                    if resp.status != 200:
                        body = (await resp.text())[:200]
                        print(f"[INSEE] HTTP {resp.status} — {body}")
                        break

                    data = await resp.json()
                    etabs = data.get("etablissements", [])
                    if not etabs:
                        break

                    for etab in etabs:
                        lead = _parse_insee_etab(etab)
                        if lead:
                            leads.append(lead)

                    header = data.get("header", {})
                    suivant = header.get("curseurSuivant")
                    # INSEE renvoie le même curseur quand la fin est atteinte.
                    if not suivant or suivant == curseur:
                        break
                    curseur = suivant

    except Exception as e:
        print(f"[INSEE] Erreur : {e}")

    return leads


# ══════════════════════════════════════════
# BODACC
# ══════════════════════════════════════════
# BODACC ne porte pas de code NAF, seulement un libellé d'activité en texte
# libre. On le filtre par mots-clés pour rester sur les secteurs ciblés.
# En échange il apporte l'adresse exacte et la date de début d'activité.

BODACC_KEYWORDS = {
    "Restaurant": ["restaurant", "restauration", "brasserie", "pizzeria", "crêperie"],
    "Restauration rapide": ["restauration rapide", "snack", "sandwicherie", "kebab",
                            "food truck", "vente à emporter"],
    "Bar / Café": ["bar", "café", "brasserie", "débit de boissons", "salon de thé"],
    "Hôtel": ["hôtel", "hotel", "hébergement hôtelier"],
    "Hébergement": ["chambre d'hôtes", "gîte", "hébergement touristique", "location meublée"],
    "Coiffeur": ["coiffure", "coiffeur", "salon de coiffure", "barbier"],
    "Institut de beauté": ["institut de beauté", "esthétique", "soins de beauté",
                           "onglerie", "manucure"],
    "Spa / Bien-être": ["spa", "bien-être", "massage", "sauna", "hammam"],
    "Boulangerie": ["boulangerie", "pâtisserie", "patisserie", "viennoiserie"],
    "Fleuriste": ["fleuriste", "fleurs", "horticulture"],
    "Salle de sport": ["salle de sport", "fitness", "musculation", "coach sportif"],
    "Commerce alimentaire": ["épicerie", "alimentation générale", "supérette",
                             "primeur", "boucherie", "charcuterie", "poissonnerie",
                             "fromagerie", "caviste"],
    "Traiteur": ["traiteur"],
    "Camping": ["camping", "terrain de camping"],
    "Loisirs": ["loisirs", "escape game", "bowling", "parc de jeux"],
}


def _match_secteur(activite: str) -> str | None:
    """Devine le secteur ciblé depuis le libellé d'activité BODACC."""
    if not activite:
        return None
    texte = activite.lower()
    for secteur, mots in BODACC_KEYWORDS.items():
        if any(mot in texte for mot in mots):
            return secteur
    return None


def _json_field(item: dict, key: str):
    """
    BODACC sérialise ses champs imbriqués en chaînes JSON, pas en objets.
    Sans ce json.loads, listeetablissements/listepersonnes/acte sont illisibles.
    """
    value = item.get(key)
    if isinstance(value, str):
        try:
            return json.loads(value)
        except (ValueError, TypeError):
            return None
    return value


def _bodacc_etablissement(item: dict) -> dict:
    """listeetablissements peut contenir un dict ou une liste selon l'annonce."""
    le = _json_field(item, "listeetablissements")
    if isinstance(le, dict):
        etab = le.get("etablissement")
        if isinstance(etab, list):
            return etab[0] if etab else {}
        return etab or {}
    if isinstance(le, list) and le:
        first = le[0]
        return (first.get("etablissement") or {}) if isinstance(first, dict) else {}
    return {}


async def collect_bodacc(last_check: datetime) -> list:
    """Récupère les annonces de création depuis BODACC, filtrées par secteur."""
    leads = []
    since = (datetime.now() - timedelta(days=LOOKBACK_DAYS)).strftime("%Y-%m-%d")

    params = {
        "where": f"familleavis_lib='Créations' AND dateparution>='{since}'",
        "select": "commercant,ville,cp,registre,listepersonnes,listeetablissements,acte,dateparution",
        "order_by": "dateparution DESC",
        "limit": 100,
    }

    try:
        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=30), connector=_connector()
        ) as session:
            async with session.get(BODACC_BASE_URL, params=params) as resp:
                if resp.status != 200:
                    print(f"[BODACC] HTTP {resp.status}")
                    return leads

                data = await resp.json()
                for item in data.get("results", []):
                    etab = _bodacc_etablissement(item)
                    secteur = _match_secteur(etab.get("activite") or "")
                    if not secteur:
                        continue  # hors secteurs ciblés

                    nom = item.get("commercant") or ""
                    if not nom:
                        lp = _json_field(item, "listepersonnes")
                        p = {}
                        if isinstance(lp, dict):
                            personne = lp.get("personne")
                            p = (personne[0] if isinstance(personne, list) and personne
                                 else personne) or {}
                        elif isinstance(lp, list) and lp:
                            p = lp[0].get("personne") or {}
                        nom = p.get("denomination") or " ".join(filter(None, [
                            p.get("prenom"), p.get("nom")
                        ])).strip()
                    if not nom:
                        continue

                    # registre = ["107459299", "107 459 299"] : compact + espacé
                    registre = item.get("registre") or []
                    siren = ""
                    for r in registre:
                        candidat = str(r).replace(" ", "")
                        if candidat.isdigit() and len(candidat) == 9:
                            siren = candidat
                            break

                    ad = etab.get("adresse") or {}
                    voie = " ".join(filter(None, [
                        ad.get("numeroVoie"), ad.get("typeVoie"), ad.get("nomVoie"),
                    ])).strip()

                    acte = _json_field(item, "acte") or {}
                    creation = acte.get("dateCommencementActivite") or item.get("dateparution") or ""

                    leads.append(_base_lead(
                        id=f"bodacc_{siren}" if siren else f"bodacc_{item.get('id', time.time())}",
                        nom=nom,
                        ville=item.get("ville") or ad.get("ville") or "",
                        code_postal=str(item.get("cp") or ad.get("codePostal") or ""),
                        adresse=voie,
                        siren=siren,
                        secteur=secteur,
                        icon=ICON_MAP.get(secteur, "🏪"),
                        source="bodacc",
                        date_creation=creation,
                    ))

    except Exception as e:
        print(f"[BODACC] Erreur : {e}")

    return leads


# ══════════════════════════════════════════
# DATA.GOUV.FR — Recherche Entreprises
# ══════════════════════════════════════════

async def collect_gouv(last_check: datetime) -> list:
    """
    Récupère les entreprises via recherche-entreprises.api.gouv.fr.

    ⚠️ Désactivé par défaut (ENABLE_GOUV). Le paramètre date_creation_min est
    silencieusement ignoré par l'API : elle renvoie les mêmes 10 000 résultats
    toutes dates confondues, majoritairement des entreprises anciennes
    (Buffalo Grill 2017, etc.). Inexploitable pour un radar de créations.
    On filtre donc côté client, ce qui ne remonte quasiment rien — la source
    est conservée uniquement comme repli sans clé si INSEE tombe.
    """
    if not ENABLE_GOUV:
        return []

    leads = []
    since = (datetime.now() - timedelta(days=LOOKBACK_DAYS)).strftime("%Y-%m-%d")

    try:
        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=30), connector=_connector()
        ) as session:
            for naf in CODES_NAF_CIBLES:
                params = {
                    "activite_principale": naf,
                    "date_creation_min": since,
                    "per_page": 25,
                    "page": 1,
                }
                try:
                    async with session.get(GOUV_BASE_URL, params=params) as resp:
                        if resp.status != 200:
                            print(f"[GOUV] NAF {naf} — HTTP {resp.status}")
                            continue

                        data = await resp.json()
                        secteur = SECTEUR_MAP.get(naf, "Commerce")

                        for item in data.get("results", []):
                            nom = item.get("nom_complet") or item.get("nom_raison_sociale") or ""
                            if not nom:
                                continue

                            etabs = item.get("matching_etablissements") or []
                            etab = etabs[0] if etabs else (item.get("siege") or {})

                            # L'API ignore date_creation_min : on refiltre ici.
                            date_creation = etab.get("date_creation") or ""
                            if not date_creation or date_creation < since:
                                continue

                            leads.append(_base_lead(
                                id=etab.get("siret") or f"gouv_{item.get('siren', '')}",
                                nom=nom,
                                ville=etab.get("libelle_commune") or "",
                                code_postal=etab.get("code_postal") or "",
                                adresse=etab.get("adresse") or "",
                                siret=etab.get("siret") or "",
                                siren=item.get("siren") or "",
                                naf=naf,
                                secteur=secteur,
                                icon=ICON_MAP.get(secteur, "🏪"),
                                source="gouv",
                                date_creation=date_creation,
                            ))

                except Exception as e:
                    print(f"[GOUV] Erreur NAF {naf}: {e}")

                await asyncio.sleep(0.15)  # rate limit ~7 req/s

    except Exception as e:
        print(f"[GOUV] Erreur générale : {e}")

    return leads


# ══════════════════════════════════════════
# COLLECTEUR PRINCIPAL
# ══════════════════════════════════════════

async def collect_all(last_check: datetime) -> list:
    """Lance tous les collecteurs en parallèle et dédoublonne."""
    print(f"\n[RADAR] Collecte — fenêtre {LOOKBACK_DAYS} jours...")

    results = await asyncio.gather(
        collect_insee(last_check),
        collect_bodacc(last_check),
        collect_gouv(last_check),
        return_exceptions=True,
    )

    all_leads = []
    sources = ["INSEE", "BODACC", "data.gouv"]

    for name, result in zip(sources, results):
        if isinstance(result, list):
            print(f"[{name}] {len(result)} leads")
            all_leads.extend(result)
        else:
            print(f"[{name}] Erreur : {result}")

    # Dédoublonnage intra-cycle : SIRET si disponible, sinon SIREN, sinon nom+ville.
    seen = set()
    unique = []
    for lead in all_leads:
        key = (
            lead.get("siret")
            or lead.get("siren")
            or f"{lead.get('nom', '').lower()}|{lead.get('ville', '').lower()}"
        )
        if key in seen:
            continue
        seen.add(key)
        unique.append(lead)

    print(f"[RADAR] {len(unique)} leads uniques")
    return unique
