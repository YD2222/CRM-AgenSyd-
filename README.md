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
| `DB_PATH` | `radar.db` | Fichier SQLite (ignoré si `DATABASE_URL` est défini) |
| `DATABASE_URL` | SQLite local | Postgres en production — injecté par Railway |
| `SECRET_KEY` | aléatoire | **Obligatoire en prod** — signe les sessions |
| `COOKIE_SECURE` | `false` | `true` dès que le site est en HTTPS |
| `CORS_ORIGINS` | vide | Origines autorisées, séparées par des virgules |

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
├── db.py              # Persistance SQLAlchemy (SQLite/Postgres) + CRM
├── auth.py            # Hachage scrypt + sessions signées
├── manage_users.py    # Gestion des comptes équipe
├── config.py          # Configuration (lit .env)
├── index.html         # Interface
└── requirements.txt
```

## Comptes équipe

```bash
.venv/bin/python manage_users.py list
.venv/bin/python manage_users.py add <login>      # mot de passe saisi masqué
.venv/bin/python manage_users.py passwd <login>
.venv/bin/python manage_users.py remove <login>
```

Les comptes vivent **en base** (table `users`), pas dans un fichier : le disque
d'un conteneur Railway est éphémère, un fichier y serait perdu à chaque
redéploiement. Les mots de passe sont hachés en scrypt.

La session tient dans un cookie signé HMAC plutôt qu'un en-tête
`Authorization` : c'est le seul moyen d'authentifier le handshake WebSocket
depuis un navigateur. Supprimer un compte lui coupe l'accès immédiatement,
même si son jeton n'a pas expiré.

## Déploiement Railway

Le même code tourne sur SQLite en local et sur Postgres en production —
c'est `DATABASE_URL` qui décide.

1. Crée un projet Railway depuis ce dépôt, puis ajoute un service **Postgres**.
   Railway injecte `DATABASE_URL` automatiquement.
2. Renseigne les variables d'environnement du service web :

   | Variable | Valeur |
   |---|---|
   | `INSEE_API_KEY` | ta clé du portail INSEE |
   | `SECRET_KEY` | `python -c "import secrets; print(secrets.token_urlsafe(32))"` |
   | `COOKIE_SECURE` | `true` |

3. Migre les données locales (optionnel) :

   ```bash
   DATABASE_URL="postgresql://..." .venv/bin/python migrate_to_postgres.py
   ```

4. Crée les comptes directement dans Postgres :

   ```bash
   railway run python manage_users.py add <login>
   ```

   Sans cette étape, la base de prod n'a aucun compte et personne ne peut se
   connecter.

⚠️ Sans `SECRET_KEY` fixe, une clé aléatoire est tirée à chaque démarrage et
toute l'équipe est déconnectée à chaque redéploiement.
