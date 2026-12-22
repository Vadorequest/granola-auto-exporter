"""Lecture, validation et création de config.toml."""

import json
import os
import re
import tomllib
from dataclasses import dataclass, fields
from pathlib import Path

from granola_exporter.errors import ConfigError

INTERVALS = [n for n in range(1, 61) if 60 % n == 0]
LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR")


@dataclass(frozen=True)
class Config:
    destination_dir: Path
    lookback_days: int = 30
    interval_minutes: int = 60
    include_private_notes: bool = True
    include_shared_notes: bool = True
    restore_missing: bool = True
    log_level: str = "INFO"


def parse(text: str) -> Config:
    """Valide le contenu de config.toml et signale toutes les erreurs à la fois."""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"config.toml n'est pas un fichier TOML valide : {exc}") from exc

    errors = []
    known = {f.name for f in fields(Config)}
    for name in sorted(set(data) - known):
        errors.append(f"option inconnue « {name} »")

    destination = data.get("destination_dir")
    if not isinstance(destination, str) or not destination.strip():
        errors.append("destination_dir doit être un chemin entre guillemets")
    elif not Path(destination).expanduser().is_absolute():
        errors.append("destination_dir doit être un chemin complet, commençant par « / » ou « ~ »")

    def is_int(value: object) -> bool:
        return isinstance(value, int) and not isinstance(value, bool)

    lookback = data.get("lookback_days", 30)
    if not is_int(lookback) or lookback < 1:
        errors.append("lookback_days doit être un nombre entier positif (30 au maximum en plan gratuit)")
    interval = data.get("interval_minutes", 60)
    if not is_int(interval) or interval not in INTERVALS:
        errors.append(f"interval_minutes doit être un diviseur de 60 : {', '.join(map(str, INTERVALS))}")
    for name in ("include_private_notes", "include_shared_notes", "restore_missing"):
        if not isinstance(data.get(name, True), bool):
            errors.append(f"{name} doit être true ou false, sans guillemets")
    if data.get("log_level", "INFO") not in LOG_LEVELS:
        errors.append(f"log_level doit être l'une de ces valeurs : {', '.join(LOG_LEVELS)}")

    if errors:
        raise ConfigError("Configuration invalide (config.toml) :\n" + "\n".join(f"  - {e}" for e in errors))
    return Config(**{**data, "destination_dir": Path(destination).expanduser()})


def load(path: Path) -> Config:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise ConfigError(
            f"Aucune configuration trouvée ({path}).\n"
            'Créez-la avec : ./granola-exporter setup --destination "/chemin/du/dossier" --interval 60'
        ) from None
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(f"Impossible de lire {path} : {exc}") from exc
    return parse(text)


def update(path: Path, example: Path, changes: dict[str, object]) -> Config:
    """Applique `changes` à config.toml, créé au besoin depuis l'exemple. Garde commentaires et autres réglages."""
    text = (path if path.exists() else example).read_text(encoding="utf-8")
    for name, value in changes.items():
        # Une chaîne JSON est aussi une chaîne TOML valide.
        line = f"{name} = {json.dumps(value, ensure_ascii=False)}"
        text, count = re.subn(rf"(?m)^{name}\s*=.*$", lambda _, line=line: line, text)
        if not count:
            text = f"{text.rstrip()}\n\n{line}\n"
    config = parse(text)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)
    return config
