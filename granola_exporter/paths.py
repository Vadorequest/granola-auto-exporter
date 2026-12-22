"""Emplacements des fichiers. Tout ce qui est privé vit hors du dépôt."""

import os
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
CONFIG_FILE = PROJECT_DIR / "config.toml"
CONFIG_EXAMPLE = PROJECT_DIR / "config.example.toml"

APP_DIR = Path.home() / "Library/Application Support/granola-auto-exporter"
STATE_FILE = APP_DIR / "state.json"
LOCK_FILE = APP_DIR / "sync.lock"
LOG_DIR = APP_DIR / "logs"
LOG_FILE = LOG_DIR / "granola-auto-exporter.log"
LAUNCHD_LOG = LOG_DIR / "launchd.log"


def ensure_app_dir() -> None:
    """Crée le dossier privé, lisible par le seul utilisateur."""
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(APP_DIR, 0o700)
    os.chmod(LOG_DIR, 0o700)
