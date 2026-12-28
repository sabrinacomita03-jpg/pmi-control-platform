from __future__ import annotations

import os
import secrets
from pathlib import Path

from cryptography.fernet import Fernet

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("PMI_DATA_DIR", str(BASE_DIR / "data")))
UPLOADS_DIR = DATA_DIR / "uploads"
BACKUPS_DIR = DATA_DIR / "backups"
FRONTEND_DIR = BASE_DIR / "frontend"

_LOCAL_VAULT = Path("/Users/sabrinacomita/.gemini/antigravity/scratch/posella-world-vault")
DEFAULT_VAULT_PATH = os.environ.get(
    "PMI_DEFAULT_VAULT_PATH",
    str(_LOCAL_VAULT) if _LOCAL_VAULT.exists() else None,
)

_RAW_DATABASE_URL = os.environ.get(
    "DATABASE_URL",
    f"sqlite:///{DATA_DIR / 'pmi_control.db'}",
)
DATABASE_URL = (
    _RAW_DATABASE_URL.replace("postgres://", "postgresql://", 1)
    if _RAW_DATABASE_URL.startswith("postgres://")
    else _RAW_DATABASE_URL
)

SECRET_KEY_PATH = DATA_DIR / ".secret_key"
FERNET_KEY_PATH = DATA_DIR / ".fernet_key"
TOKEN_TTL_SECONDS = int(os.environ.get("PMI_TOKEN_TTL_SECONDS", str(60 * 60 * 24 * 7)))
SESSION_COOKIE_NAME = "pmi_session"

DATA_DIR.mkdir(parents=True, exist_ok=True)
UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
BACKUPS_DIR.mkdir(parents=True, exist_ok=True)


def _load_or_create_secret_key() -> str:
    env_key = os.environ.get("PMI_SECRET_KEY", "").strip()
    if env_key:
        return env_key
    if SECRET_KEY_PATH.exists():
        return SECRET_KEY_PATH.read_text(encoding="utf-8").strip()
    new_key = secrets.token_hex(32)
    SECRET_KEY_PATH.write_text(new_key, encoding="utf-8")
    try:
        os.chmod(SECRET_KEY_PATH, 0o600)
    except OSError:
        pass
    return new_key


def _load_or_create_fernet_key() -> bytes:
    env_key = os.environ.get("PMI_FERNET_KEY", "").strip()
    if env_key:
        return env_key.encode("utf-8")
    if FERNET_KEY_PATH.exists():
        return FERNET_KEY_PATH.read_bytes().strip()
    new_key = Fernet.generate_key()
    FERNET_KEY_PATH.write_bytes(new_key)
    try:
        os.chmod(FERNET_KEY_PATH, 0o600)
    except OSError:
        pass
    return new_key


SECRET_KEY = _load_or_create_secret_key()
FERNET_KEY = _load_or_create_fernet_key()
