# AgenSyd Radar Leads 🎯

Dashboard temps réel de détection de nouvelles entreprises françaises sans site web.

## Installation

```bash
# 1. Installer les dépendances
pip install -r requirements.txt

# 2. Configurer les clés API dans config.py
# - INSEE_CONSUMER_KEY
# - INSEE_CONSUMER_SECRET

# 3. Lancer le serveur
python server.py
```

## Accès

Ouvre ton navigateur sur : **http://localhost:8000**

## Sources API

| Source | URL | Clé requise |
|---|---|---|
| INSEE SIRENE | api.insee.fr | ✅ Oui |
| BODACC | bodacc-datadila.opendatasoft.com | ❌ Non |
| data.gouv.fr | recherche-entreprises.api.gouv.fr | ❌ Non |

## Structure

```
agensyd-radar/
├── server.py          # Serveur FastAPI + WebSocket
├── collectors.py      # Collecteurs APIs (INSEE, BODACC, gouv)
├── website_checker.py # Vérification site web automatique
├── config.py          # Configuration clés API et paramètres
├── index.html         # Interface web
└── requirements.txt   # Dépendances Python
```
