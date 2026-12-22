"""Base locale : un fichier JSON lisible, écrit de manière atomique."""

import json
import logging
import os
import time
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime
from pathlib import Path

from granola_exporter import files
from granola_exporter.errors import ExporterError

SCHEMA_VERSION = 1

log = logging.getLogger(__name__)


@dataclass
class Entry:
    """Ce que l'on sait d'une réunion. Toutes les dates sont au format ISO 8601."""

    title: str
    date: str
    filename: str | None = None
    status: str = "pending_summary"  # synced, pending_summary ou error
    last_error: str | None = None
    first_exported_at: str | None = None
    last_checked_at: str | None = None
    last_exported_at: str | None = None
    content_changed_at: str | None = None
    remote_updated_at: str | None = None
    content_sha256: str | None = None  # Contenu Granola
    file_sha256: str | None = None  # Fichier tel que le script l'a écrit


@dataclass
class State:
    meetings: dict[str, Entry] = field(default_factory=dict)
    account: dict[str, str] | None = None
    last_run: dict[str, object] | None = None
    notified_problem: str | None = None
    get_meetings_calls: list[float] = field(default_factory=list)

    def record_read(self) -> None:
        self.get_meetings_calls = [t for t in self.get_meetings_calls if t > time.time() - 3600] + [time.time()]

    def reads_last_hour(self) -> int:
        return sum(t > time.time() - 3600 for t in self.get_meetings_calls)

    def save(self, path: Path) -> None:
        text = json.dumps({"schema_version": SCHEMA_VERSION, **asdict(self)}, ensure_ascii=False, indent=2)
        files.write_atomic(path, text + "\n", private=True)


def _parse(text: str) -> State:
    data = json.loads(text)
    version = data.pop("schema_version")
    if isinstance(version, int) and version > SCHEMA_VERSION:
        raise ExporterError(
            f"La base locale vient d'une version plus récente du programme (schéma {version}). Mettez le projet à jour."
        )
    known = {f.name for f in fields(Entry)}
    meetings = {}
    for meeting_id, raw in data.pop("meetings").items():
        entry = Entry(**{k: v for k, v in raw.items() if k in known})
        datetime.fromisoformat(entry.date)
        meetings[meeting_id] = entry
    known = {f.name for f in fields(State)}
    return State(meetings=meetings, **{k: v for k, v in data.items() if k in known})


def load(path: Path, *, read_only: bool = False) -> State:
    """Charge la base. Absente ou corrompue, elle repart de zéro : Sync y remet les fichiers déjà exportés."""
    try:
        return _parse(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        pass
    except (ValueError, KeyError, TypeError, AttributeError):
        log.warning("Base locale corrompue : reconstruction depuis les fichiers exportés")
        if not read_only:
            os.replace(path, path.with_name(f"{path.name}.corrompue-{datetime.now():%Y%m%d-%H%M%S}"))
    return State()
