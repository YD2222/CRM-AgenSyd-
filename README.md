# AgenSyd Radar Leads 🎯

Détection en temps réel des nouvelles entreprises françaises sans site web,
avec suivi commercial intégré.

## Installation

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env   # puis renseigne INSEE_API_KEY
.venv/bin/uvicorn server:app --reload
```

Interface sur **http://localhost:8000**

## Clé API INSEE

Une seule clé est nécessaire, à créer sur [portail-api.insee.fr](https://portail-api.insee.fr)
(API « Sirene 3.11 »), puis à placer dans `.env` :

```
INSEE_API_KEY=ta-clé
```

⚠️ L'ancien portail (`api.insee.fr/entreprises/sirene/V3.11` + OAuth `/token`)
est hors service. Le nouveau portail utilise une clé simple envoyée dans
l'en-tête `X-INSEE-Api-Key-Integration`.

## Sources

| Source | Clé | Rôle |
|---|---|---|
| **INSEE SIRENE** | ✅ | Source principale — filtrage par code NAF, ~3 800 leads/30 j |
| **BODACC** | ❌ | Complément — apporte l'adresse exacte, filtré par mots-clés |
| **data.gouv.fr** | ❌ | Désactivé par défaut (voir ci-dessous) |

`recherche-entreprises.api.gouv.fr` ignore silencieusement `date_creation_min` :
elle renvoie les mêmes résultats toutes dates confondues, majoritairement des
entreprises anciennes. Elle ne sait donc pas isoler les créations récentes et
n'est conservée que comme repli sans clé (`ENABLE_GOUV=true`).

## Détection de site web

Le checker teste des domaines construits depuis le nom du commerce, après
résolution DNS préalable (sans ce filtre, un lot de 4 000 leads prendrait
~50 minutes au lieu de ~4).

Une trouvaille est fiable : le domaine doit répondre, ne pas être une page de
parking, **et** mentionner la commune du commerce — sans quoi « T'OP MARKET »
serait rattaché à `topmarket.com`, sans lien. En revanche une absence ne prouve
rien : c'est pourquoi les leads sans site portent `site_confidence = "low"`.

## Pipeline commercial

Chaque lead porte un statut (`nouveau` → `contacte` → `rdv` → `client` / `perdu`),
des notes libres et une date de relance, modifiables depuis la fiche prospect et
persistés en SQLite. Un commerce déjà en base n'est jamais réinséré : son suivi
n'est donc jamais écrasé par un nouveau cycle de collecte.

## Configuration

Tout est surchargeable via `.env` (voir `.env.example`) :

| Variable | Défaut | Rôle |
|---|---|---|
| `INSEE_API_KEY` | — | Clé du portail INSEE |
| `POLL_INTERVAL_SECONDS` | `300` | Fréquence de collecte |
| `MAX_LEADS_HISTORY` | `1000` | Historique max renvoyé |
| `SITE_CHECK_CONCURRENCY` | `25` | Vérifications de site en parallèle |
| `ENABLE_GOUV` | `false` | Active le collecteur data.gouv.fr |
| `DB_PATH` | `radar.db` | Fichier SQLite |

Les codes NAF ciblés se règlent dans `CODES_NAF_CIBLES` (`config.py`).

## API

| Route | Description |
|---|---|
| `GET /api/leads` | Liste filtrable (`source`, `no_site`, `statut`, `secteur`, `q`, `limit`) |
| `PATCH /api/leads/{id}` | Met à jour `statut`, `notes`, `relance_le` |
| `GET /api/stats` | Compteurs globaux et répartition par statut |
| `GET /api/export` | Export CSV (séparateur `;`, BOM Excel) |
| `WS /ws` | Flux temps réel : `history`, `new_leads`, `site_updates`, `lead_updated` |

## Structure

```
agensyd-radar/
├── server.py          # FastAPI + WebSocket + boucle radar
├── collectors.py      # Collecteurs INSEE / BODACC / data.gouv
├── website_checker.py # Détection de site web
├── db.py              # Persistance SQLite + pipeline CRM
├── config.py          # Configuration (lit .env)
├── index.html         # Interface
└── requirements.txt
```
