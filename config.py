# ==========================================
# ⚙️ CONFIGURATION — AgenSyd Radar Leads
# ==========================================
# Remplace les valeurs par tes vraies clés

# ── INSEE SIRENE ──
INSEE_CONSUMER_KEY = 5e55399f-6cb1-4b7d-9539-9f6cb1ab7d69
INSEE_CONSUMER_SECRET = 5e55399f-6cb1-4b7d-9539-9f6cb1ab7d69

# ── BODACC — Pas de clé requise ──
BODACC_BASE_URL = "https://bodacc-datadila.opendatasoft.com/api/explore/v2.1/catalog/datasets/annonces-commerciales/records"

# ── data.gouv.fr — Pas de clé requise ──
GOUV_BASE_URL = "https://recherche-entreprises.api.gouv.fr/search"

# ── CODES NAF CIBLÉS (secteurs commerce) ──
CODES_NAF_CIBLES = [
    "56.10A",  # Restauration traditionnelle
    "56.10B",  # Restauration rapide
    "56.30Z",  # Bar / Café
    "55.10Z",  # Hôtel
    "55.20Z",  # Hébergement touristique
    "96.02A",  # Coiffeur
    "96.02B",  # Institut de beauté
    "96.04Z",  # Spa / Bien-être
    "10.71C",  # Boulangerie / Pâtisserie
    "47.76Z",  # Fleuriste
    "93.13Z",  # Salle de sport
    "47.11B",  # Commerce alimentaire
    "56.21Z",  # Traiteur
    "55.30Z",  # Camping
    "93.29Z",  # Loisirs
]

# ── PARAMÈTRES POLLING ──
POLL_INTERVAL_SECONDS = 30   # Interroge les APIs toutes les 30 secondes
MAX_LEADS_HISTORY = 1000     # Nombre max de leads en mémoire
