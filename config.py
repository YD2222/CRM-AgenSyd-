# ==========================================
# ⚙️ CONFIGURATION — AgenSyd Radar Leads
# ==========================================
# Les secrets vivent dans .env (non commité). Voir .env.example.

import os
from dotenv import load_dotenv

load_dotenv()

# ── INSEE SIRENE ──
# Nouveau portail : clé simple en header, plus d'OAuth.
INSEE_API_KEY = os.getenv("INSEE_API_KEY", "")
INSEE_BASE_URL = "https://api.insee.fr/api-sirene/3.11/siret"

# ── BODACC — Pas de clé requise ──
BODACC_BASE_URL = "https://bodacc-datadila.opendatasoft.com/api/explore/v2.1/catalog/datasets/annonces-commerciales/records"

# ── data.gouv.fr — Pas de clé requise ──
# Désactivé par défaut : l'API ignore date_creation_min, elle ne sait donc pas
# isoler les créations récentes. Conservée comme repli sans clé si INSEE tombe.
GOUV_BASE_URL = "https://recherche-entreprises.api.gouv.fr/search"
ENABLE_GOUV = os.getenv("ENABLE_GOUV", "false").lower() == "true"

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
# 30s était trop agressif : quota INSEE brûlé pour rien, les créations
# d'entreprises n'arrivent pas à cette fréquence. 5 min suffit largement.
POLL_INTERVAL_SECONDS = int(os.getenv("POLL_INTERVAL_SECONDS", "300"))
MAX_LEADS_HISTORY = int(os.getenv("MAX_LEADS_HISTORY", "1000"))

# ── BASE DE DONNÉES ──
# Railway injecte DATABASE_URL automatiquement quand un Postgres est rattaché.
# En local, SQLite par défaut : aucun serveur à installer pour développer.
DB_PATH = os.getenv("DB_PATH", "radar.db")
DATABASE_URL = os.getenv("DATABASE_URL", f"sqlite:///{DB_PATH}")

# ── AUTHENTIFICATION ──
# Sans SECRET_KEY fixe, une clé aléatoire est tirée au démarrage : l'app
# fonctionne, mais tout le monde est déconnecté à chaque redéploiement.
# En production, définis-la dans les variables d'environnement.
SECRET_KEY = os.getenv("SECRET_KEY", "")
if not SECRET_KEY:
    import secrets as _secrets
    SECRET_KEY = _secrets.token_urlsafe(32)
    print("[CONFIG] ⚠️  SECRET_KEY absente — clé éphémère générée. "
          "Les sessions seront perdues au redémarrage.")

USERS_FILE = os.getenv("USERS_FILE", "users.json")
SESSION_MAX_AGE = int(os.getenv("SESSION_MAX_AGE", str(30 * 24 * 3600)))  # 30 j

# ── DÉTECTION DE SITE WEB ──
SITE_CHECK_CONCURRENCY = int(os.getenv("SITE_CHECK_CONCURRENCY", "25"))
SITE_CHECK_TIMEOUT = int(os.getenv("SITE_CHECK_TIMEOUT", "5"))
