"""Fichiers Markdown : noms, contenu, écriture atomique, copies de sauvegarde."""

import hashlib
import json
import os
import re
import shutil
import tempfile
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from granola_exporter.models import Meeting

UNTITLED = "Réunion sans titre"
PRIVATE_NOTES_HEADING = "## Mes notes privées"
MAX_TITLE_BYTES = 160  # Un nom de fichier est limité à 255 octets ; le reste sert à la date et aux suffixes.

_BACKUP = re.compile(r" \(modifié localement \d{4}-\d{2}-\d{2} \d{2}h\d{2}(?: \d+)?\)\.md$")


# --- Noms --------------------------------------------------------------------------------------


def safe_title(title: str) -> str:
    """Rend un titre utilisable comme nom de fichier, en gardant accents, espaces et ponctuation."""
    name = unicodedata.normalize("NFC", title)
    name = "".join(" " if unicodedata.category(c) in ("Cc", "Zl", "Zp") else c for c in name)
    name = re.sub(r"[/:]", "-", name).strip().lstrip(".").strip()
    while len(name.encode()) > MAX_TITLE_BYTES:
        name = name[:-1]
    return name.strip() or UNTITLED


def name_key(filename: str) -> str:
    """Deux noms de même clé désignent le même fichier pour macOS (casse et formes Unicode ignorées)."""
    return unicodedata.normalize("NFC", unicodedata.normalize("NFD", filename).casefold())


class Names:
    """Attribue des noms sans jamais réutiliser celui d'un fichier existant ou d'une autre réunion."""

    def __init__(self, used: Iterable[str]) -> None:
        self._used = {name_key(name) for name in used}

    def choose(self, title: str, date: datetime, meeting_id: str, *, current: str | None = None) -> str:
        if current:
            self._used.discard(name_key(current))
        base = safe_title(title)
        candidates = (
            f"{base}.md",
            f"{date:%Y-%m-%d} - {base}.md",
            f"{date:%Y-%m-%d %Hh%M} - {base}.md",
            f"{date:%Y-%m-%d %Hh%M} - {base} ({meeting_id[-6:]}).md",
            f"{date:%Y-%m-%d %Hh%M} - {base} ({meeting_id}).md",
        )
        name = next((c for c in candidates if name_key(c) not in self._used), candidates[-1])
        self._used.add(name_key(name))
        return name


# --- Contenu -----------------------------------------------------------------------------------


def meeting_url(meeting_id: str) -> str:
    """Page web de la réunion, selon le modèle donné par Granola (voir docs/granola-mcp.md)."""
    return f"https://notes.granola.ai/d/{meeting_id}"


def render(meeting: Meeting, *, exported_at: str, include_private_notes: bool) -> str:
    # Une chaîne JSON est aussi une chaîne YAML valide : pas besoin de dépendance supplémentaire.
    def quote(text: str) -> str:
        return json.dumps(text, ensure_ascii=False)

    lines = ["---", f"granola_id: {quote(meeting.id)}", f"granola_url: {quote(meeting_url(meeting.id))}"]
    lines.append(f"title: {quote(meeting.title)}")
    lines.append(f"date: {meeting.date.isoformat()}")
    lines.append("attendees:" if meeting.attendees else "attendees: []")
    lines += [f"  - {quote(attendee)}" for attendee in meeting.attendees]
    lines += [f"exported_at: {exported_at}", "---", "", meeting.summary]
    if include_private_notes and meeting.private_notes:
        lines += ["", PRIVATE_NOTES_HEADING, "", meeting.private_notes]
    return "\n".join(lines) + "\n"


@dataclass(frozen=True)
class ExportedFile:
    filename: str
    title: str
    date: str
    exported_at: str
    has_url: bool = True


def scan(directory: Path) -> dict[str, ExportedFile]:
    """Retrouve les fichiers exportés grâce à leur frontmatter. Ignore les copies de sauvegarde."""
    found: dict[str, ExportedFile] = {}
    if not directory.is_dir():
        return found
    for path in sorted(directory.glob("*.md")):
        if _BACKUP.search(unicodedata.normalize("NFC", path.name)):
            continue
        try:
            header = _read_header(path)
            exported = ExportedFile(
                filename=path.name,
                title=json.loads(header["title"]),
                date=datetime.fromisoformat(header["date"]).isoformat(),
                exported_at=datetime.fromisoformat(header["exported_at"]).isoformat(),
                has_url="granola_url" in header,
            )
            found.setdefault(json.loads(header["granola_id"]), exported)
        except (OSError, ValueError, KeyError):
            continue  # Un fichier de l'utilisateur, pas un export.
    return found


def add_url(path: Path, meeting_id: str) -> tuple[str, str]:
    """Ajoute le lien Granola à un ancien export, sans toucher au reste. Renvoie les empreintes avant et après."""
    before = path.read_bytes()
    line = f'granola_url: "{meeting_url(meeting_id)}"'.encode()
    after = re.sub(rb"(?m)^(granola_id: [^\r\n]*)(\r?\n)", lambda m: m[1] + m[2] + line + m[2], before, count=1)
    return sha256(before), write_atomic(path, after.decode("utf-8"))


def _read_header(path: Path) -> dict[str, str]:
    header: dict[str, str] = {}
    with path.open(encoding="utf-8") as file:
        if file.readline().rstrip() != "---":
            return header
        for line in file:
            if line.rstrip() == "---":
                return header
            name, separator, value = line.partition(": ")
            if separator and not line.startswith(" "):
                header[name] = value.strip()
    return {}


# --- Disque ------------------------------------------------------------------------------------


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def write_atomic(path: Path, text: str, *, private: bool = False) -> str:
    """Écrit un fichier complet ou rien du tout, et renvoie son empreinte."""
    data = text.encode("utf-8")
    descriptor, temporary = tempfile.mkstemp(prefix=".granola-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        os.chmod(temporary, 0o600 if private else 0o644)
        os.replace(temporary, path)
    except BaseException:
        os.unlink(temporary)
        raise
    return sha256(data)


def back_up(path: Path, now: datetime) -> Path:
    """Copie un fichier modifié localement à côté de l'original."""
    for number in range(1, 1000):
        suffix = "" if number == 1 else f" {number}"
        copy = path.with_name(f"{path.stem} (modifié localement {now:%Y-%m-%d %Hh%M}{suffix}).md")
        if not copy.exists():
            shutil.copy2(path, copy)
            return copy
    raise OSError("trop de copies de sauvegarde")
