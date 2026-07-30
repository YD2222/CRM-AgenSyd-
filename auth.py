"""
Authentification de l'équipe AgenSyd.

Choix techniques :

- **scrypt** (bibliothèque standard) pour hacher les mots de passe. Évite une
  dépendance à bcrypt/passlib tout en restant résistant au force brute.
- **Cookie de session signé en HMAC** plutôt qu'un en-tête Authorization :
  l'API WebSocket du navigateur ne permet pas d'ajouter d'en-tête personnalisé,
  alors que les cookies sont envoyés automatiquement lors du handshake `/ws`.
  C'est ce qui permet de protéger le flux temps réel.
- Les mots de passe ne sont jamais stockés en clair, ni journalisés.
"""

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from pathlib import Path

from config import SECRET_KEY, USERS_FILE, SESSION_MAX_AGE

# Paramètres scrypt — coût volontairement élevé, on authentifie 4 personnes.
_SCRYPT_N = 2 ** 14
_SCRYPT_R = 8
_SCRYPT_P = 1
_DKLEN = 32


# ══════════════════════════════════════════
# MOTS DE PASSE
# ══════════════════════════════════════════

def hash_password(password: str, salt: bytes | None = None) -> str:
    """Renvoie « sel$empreinte » en hexadécimal."""
    if salt is None:
        salt = secrets.token_bytes(16)
    derive = hashlib.scrypt(
        password.encode(), salt=salt,
        n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P, dklen=_DKLEN,
    )
    return f"{salt.hex()}${derive.hex()}"


def verify_password(password: str, stocke: str) -> bool:
    """Compare en temps constant pour ne pas fuiter d'information par timing."""
    try:
        sel_hex, _ = stocke.split("$", 1)
        salt = bytes.fromhex(sel_hex)
    except (ValueError, AttributeError):
        return False
    return hmac.compare_digest(hash_password(password, salt), stocke)


# ══════════════════════════════════════════
# UTILISATEURS
# ══════════════════════════════════════════

def load_users() -> dict[str, str]:
    """Charge {login: empreinte}. Fichier absent = aucun accès possible."""
    chemin = Path(USERS_FILE)
    if not chemin.exists():
        return {}
    try:
        return json.loads(chemin.read_text(encoding="utf-8"))
    except (ValueError, OSError) as e:
        print(f"[AUTH] {USERS_FILE} illisible : {e}")
        return {}


def save_users(users: dict[str, str]):
    chemin = Path(USERS_FILE)
    chemin.write_text(json.dumps(users, indent=2), encoding="utf-8")
    # Lisible uniquement par le propriétaire : le fichier contient des empreintes.
    os.chmod(chemin, 0o600)


def authenticate(login: str, password: str) -> bool:
    users = load_users()
    empreinte = users.get(login)
    if empreinte is None:
        # On hache quand même : sinon le temps de réponse révélerait
        # quels logins existent.
        hash_password(password)
        return False
    return verify_password(password, empreinte)


# ══════════════════════════════════════════
# SESSIONS
# ══════════════════════════════════════════

def _sign(charge: bytes) -> str:
    signature = hmac.new(SECRET_KEY.encode(), charge, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(signature).decode().rstrip("=")


def create_token(login: str) -> str:
    """Jeton auto-porteur : « charge.signature », sans stockage serveur."""
    charge = json.dumps({"u": login, "t": int(time.time())}).encode()
    charge_b64 = base64.urlsafe_b64encode(charge).decode().rstrip("=")
    return f"{charge_b64}.{_sign(charge)}"


def verify_token(token: str | None) -> str | None:
    """Renvoie le login si le jeton est valide et non expiré, sinon None."""
    if not token or "." not in token:
        return None
    charge_b64, signature = token.rsplit(".", 1)
    try:
        rembourrage = "=" * (-len(charge_b64) % 4)
        charge = base64.urlsafe_b64decode(charge_b64 + rembourrage)
    except Exception:
        return None

    if not hmac.compare_digest(_sign(charge), signature):
        return None

    try:
        donnees = json.loads(charge)
    except ValueError:
        return None

    if time.time() - donnees.get("t", 0) > SESSION_MAX_AGE:
        return None

    # Un compte supprimé doit perdre l'accès même si son jeton est encore signé.
    return donnees["u"] if donnees.get("u") in load_users() else None
