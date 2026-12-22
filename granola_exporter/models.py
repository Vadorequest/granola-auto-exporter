"""Données échangées entre la récupération (granola.py) et l'écriture (sync.py, files.py)."""

import hashlib
import json
import unicodedata
from dataclasses import dataclass, field
from datetime import UTC, datetime


@dataclass(frozen=True)
class MeetingInfo:
    """Une ligne de la liste des réunions, sans son contenu."""

    id: str
    title: str
    date: datetime
    updated_at: datetime | None
    is_empty: bool = False
    captured_by_me: bool = True


@dataclass(frozen=True)
class Meeting:
    """Une réunion complète. `summary` est vide si Granola n'a pas encore de résumé."""

    id: str
    title: str
    date: datetime
    updated_at: datetime | None
    attendees: tuple[str, ...]
    private_notes: str
    summary: str

    def fingerprint(self, *, include_private_notes: bool) -> str:
        """Empreinte SHA-256 du contenu exporté, insensible à la forme Unicode et aux fins de ligne."""
        content = [
            _normalize(self.title),
            self.date.astimezone(UTC).isoformat(),
            sorted(_normalize(a) for a in self.attendees),
            _normalize(self.private_notes) if include_private_notes else None,
            _normalize(self.summary),
        ]
        return hashlib.sha256(json.dumps(content, ensure_ascii=False).encode()).hexdigest()


@dataclass
class FetchResult:
    """Résultat d'une lecture. Une réunion absente de `meetings` et de `errors` n'a pas été renvoyée."""

    meetings: dict[str, Meeting] = field(default_factory=dict)
    errors: dict[str, str] = field(default_factory=dict)


def _normalize(text: str) -> str:
    lines = unicodedata.normalize("NFC", text).replace("\r\n", "\n").split("\n")
    return "\n".join(line.rstrip() for line in lines).strip()
