"""Un passage de synchronisation : lister, lire ce qui a changé, puis écrire.

Granola n'autorise que 10 lectures de contenu par heure en plan gratuit. On ne lit donc que les réunions
nouvelles ou modifiées, plus celles vérifiées il y a le plus longtemps, au cas où une modification n'aurait
pas fait avancer la date fournie par Granola.
"""

import logging
import os
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from granola_exporter import files
from granola_exporter.config import Config
from granola_exporter.errors import DestinationError, RateLimited, SourceError
from granola_exporter.granola import MAX_IDS_PER_CALL, Granola
from granola_exporter.models import FetchResult, Meeting, MeetingInfo
from granola_exporter.state import Entry, State

MAX_READS_PER_HOUR = 8  # Sur les 10 permises : le reste est laissé à vos autres outils connectés à Granola.
MAX_ROTATION_READS_PER_HOUR = 4

log = logging.getLogger(__name__)


@dataclass
class Report:
    """Ce qu'un passage a fait, ou ferait avec --dry-run. Contient des titres : ne pas journaliser."""

    actions: list[str] = field(default_factory=list)
    counts: Counter[str] = field(default_factory=Counter)
    postponed: int = 0
    problem: str | None = None

    def add(self, kind: str, detail: str) -> None:
        self.counts[kind] += 1
        self.actions.append(f"{kind:<11} {detail}")


class Sync:
    def __init__(
        self,
        config: Config,
        state: State,
        source: Granola,
        *,
        save: Callable[[], None],
        clock: Callable[[], datetime] = lambda: datetime.now().astimezone(),
    ) -> None:
        self.config = config
        self.state = state
        self.source = source
        self.save = save
        self.clock = clock
        self.report = Report()

    def run(self, *, dry_run: bool = False) -> Report:
        folder = self.config.destination_dir
        check_destination(folder, writable=not dry_run)
        self._reconcile(dry_run=dry_run)

        since = self.clock() - timedelta(days=self.config.lookback_days)
        listed = [
            m
            for m in self.source.list_meetings(since)
            if (m.date >= since or m.id in self.state.meetings)
            and (m.captured_by_me or self.config.include_shared_notes)
        ]
        listed.sort(key=lambda m: (m.date, m.id))  # La plus ancienne d'abord : elle garde le nom sans date.
        self.names = files.Names([p.name for p in folder.iterdir()] + self._known_filenames())

        to_read = [m for m in listed if self._needs_reading(m)]
        if dry_run:
            self._plan(listed, to_read)
            return self.report

        for info in listed:
            if info.is_empty:
                self._no_summary(info)
        self.save()
        result = self._read(to_read, self._rotation(listed, to_read))
        for info in listed:
            if info.id in result.meetings:
                self._apply_safely(result.meetings[info.id])
            elif info.id in result.errors:
                self._error(info, result.errors[info.id])
        self.save()
        return self.report

    # --- Choix des réunions à lire ---

    def _needs_reading(self, info: MeetingInfo) -> bool:
        if info.is_empty:
            return False
        entry = self.state.meetings.get(info.id)
        if entry is None or entry.status != "synced" or entry.remote_updated_at is None:
            return True
        changed = info.updated_at is None or info.updated_at != datetime.fromisoformat(entry.remote_updated_at)
        return changed or info.title != entry.title or (self.config.restore_missing and self._is_missing(entry))

    def _is_missing(self, entry: Entry) -> bool:
        return entry.filename is not None and not (self.config.destination_dir / entry.filename).exists()

    def _rotation(self, listed: list[MeetingInfo], to_read: list[MeetingInfo]) -> list[MeetingInfo]:
        """Réunions à revérifier par sécurité : de quoi compléter le dernier lot, ou un lot à elles seules."""
        excluded = {m.id for m in to_read}
        candidates = [m for m in listed if m.id not in excluded and not m.is_empty]
        never = "1970-01-01T00:00:00+00:00"
        candidates.sort(key=lambda m: datetime.fromisoformat(self.state.meetings[m.id].last_checked_at or never))
        if to_read:
            return candidates[: -len(to_read) % MAX_IDS_PER_CALL]
        if self.state.reads_last_hour() >= MAX_ROTATION_READS_PER_HOUR:
            return []
        return candidates[:MAX_IDS_PER_CALL]

    def _read(self, required: list[MeetingInfo], optional: list[MeetingInfo]) -> FetchResult:
        """Lit les réunions par lots. S'arrête proprement au quota ou en cas de panne : le reste attendra."""
        total = FetchResult()
        waiting = [m.id for m in required]
        extra = [m.id for m in optional]
        while waiting or extra:
            if self.state.reads_last_hour() >= MAX_READS_PER_HOUR:
                log.info("Quota horaire de lecture atteint")
                break
            batch = waiting[:MAX_IDS_PER_CALL]
            if len(batch) < MAX_IDS_PER_CALL:
                batch, extra = batch + extra[: MAX_IDS_PER_CALL - len(batch)], []
            try:
                result = self.source.get_meetings(batch)
            except RateLimited as exc:
                log.warning("%s : suite au prochain passage", exc)
                break
            except SourceError as exc:
                self.report.problem = str(exc)
                break
            total.meetings.update(result.meetings)
            total.errors.update(result.errors)
            answered = set(result.meetings) | set(result.errors)
            if not answered:
                total.errors.update({i: "Granola n'a pas renvoyé cette réunion" for i in batch if i in waiting})
                answered = set(batch)
            # Granola omet des réunions quand la réponse est trop longue : elles repartent dans le lot suivant.
            waiting = [i for i in waiting if i not in answered]
        self.report.postponed = len(waiting)
        return total

    # --- Application ---

    def _apply_safely(self, meeting: Meeting) -> None:
        try:
            self._apply(meeting)
        except OSError as exc:
            # Pas de str(exc), qui contient le nom du fichier.
            self._error(meeting, f"écriture impossible ({exc.strerror or type(exc).__name__})")
            if isinstance(exc, PermissionError):
                self.report.problem = "écriture refusée dans le dossier de destination"
        self.save()

    def _apply(self, meeting: Meeting) -> None:
        if not meeting.summary:
            self._no_summary(meeting)
            return
        now = self.clock().isoformat(timespec="seconds")
        entry = self.state.meetings.get(meeting.id) or Entry(title=meeting.title, date=meeting.date.isoformat())
        fingerprint = meeting.fingerprint(include_private_notes=self.config.include_private_notes)
        changed = fingerprint != entry.content_sha256
        missing = self._is_missing(entry)

        if entry.filename is None or (missing and self.config.restore_missing) or (changed and not missing):
            changed = self._write(meeting, entry, now) and changed
        if changed:
            entry.content_changed_at = now
        entry.title = meeting.title
        entry.date = meeting.date.isoformat()
        entry.content_sha256 = fingerprint
        entry.remote_updated_at = meeting.updated_at.isoformat() if meeting.updated_at else None
        entry.last_checked_at = now
        entry.status, entry.last_error = "synced", None
        self.state.meetings[meeting.id] = entry

    def _write(self, meeting: Meeting, entry: Entry, now: str) -> bool:
        """Écrit le fichier, et renvoie False s'il était déjà à jour."""
        folder = self.config.destination_dir
        old = folder / entry.filename if entry.filename else None
        include_notes = self.config.include_private_notes

        filename = entry.filename
        if filename is None or files.safe_title(meeting.title) != files.safe_title(entry.title):
            filename = self.names.choose(meeting.title, meeting.date, meeting.id, current=entry.filename)
        path = folder / filename

        exists = old is not None and old.exists()
        if exists:
            content = old.read_bytes()
            # Le fichier peut déjà être à jour, par exemple après la reconstruction de la base.
            if entry.last_exported_at and filename == entry.filename:
                same = files.render(meeting, exported_at=entry.last_exported_at, include_private_notes=include_notes)
                if content == same.encode():
                    entry.file_sha256 = files.sha256(content)
                    return False
            if files.sha256(content) != entry.file_sha256:
                copy = files.back_up(old, self.clock())
                self.report.add("sauvegardé", f"{copy.name}")
                log.info("Copie de sauvegarde d'un fichier modifié localement (%s)", meeting.id)
            if filename != entry.filename:
                os.rename(old, path)
                self.report.add("renommé", f"{entry.filename} → {filename}")

        text = files.render(meeting, exported_at=now, include_private_notes=include_notes)
        entry.file_sha256 = files.write_atomic(path, text)
        entry.filename = filename
        entry.first_exported_at = entry.first_exported_at or now
        entry.last_exported_at = now
        self.report.add("mis à jour" if exists else "créé", filename)
        log.info("Fichier %s (%s)", "mis à jour" if exists else "créé", meeting.id)
        return True

    def _no_summary(self, meeting: MeetingInfo | Meeting) -> None:
        entry = self.state.meetings.get(meeting.id)
        if entry and entry.filename:
            self._error(meeting, "Granola renvoie un résumé vide : le fichier existant est conservé")
            return
        entry = entry or Entry(title=meeting.title, date=meeting.date.isoformat())
        entry.title, entry.date = meeting.title, meeting.date.isoformat()
        entry.status, entry.last_error = "pending_summary", None
        entry.last_checked_at = self.clock().isoformat(timespec="seconds")
        self.state.meetings[meeting.id] = entry
        self.report.add("en attente", meeting.title or files.UNTITLED)

    def _error(self, meeting: MeetingInfo | Meeting, message: str) -> None:
        entry = self.state.meetings.setdefault(meeting.id, Entry(title=meeting.title, date=meeting.date.isoformat()))
        entry.status, entry.last_error = "error", message
        entry.last_checked_at = self.clock().isoformat(timespec="seconds")
        self.report.add("erreur", f"{entry.filename or meeting.title or files.UNTITLED} : {message}")
        log.warning("Réunion %s : %s", meeting.id, message)

    # --- Divers ---

    def _known_filenames(self) -> list[str]:
        return [e.filename for e in self.state.meetings.values() if e.filename]

    def _reconcile(self, *, dry_run: bool) -> None:
        """Rattache à la base les fichiers déjà exportés, grâce à leur identifiant, pour ne pas créer de doublon.

        Utile si la base a été perdue, ou si l'utilisateur a renommé un fichier.
        """
        for meeting_id, exported in files.scan(self.config.destination_dir).items():
            entry = self.state.meetings.get(meeting_id)
            if entry is None or entry.filename is None:
                self.state.meetings[meeting_id] = Entry(
                    title=exported.title,
                    date=exported.date,
                    filename=exported.filename,
                    status="synced",
                    first_exported_at=exported.exported_at,
                    last_exported_at=exported.exported_at,
                )
            elif self._is_missing(entry):
                entry.filename = exported.filename
            if not exported.has_url:
                self._add_url(meeting_id, exported.filename, dry_run=dry_run)

    def _add_url(self, meeting_id: str, filename: str, *, dry_run: bool) -> None:
        """Complète un fichier exporté avant l'ajout du lien Granola, même sorti de la fenêtre de 30 jours."""
        if not dry_run:
            try:
                before, after = files.add_url(self.config.destination_dir / filename, meeting_id)
            except (OSError, UnicodeDecodeError) as exc:
                log.warning("Lien Granola non ajouté (%s) : %s", meeting_id, type(exc).__name__)
                return
            entry = self.state.meetings[meeting_id]
            if entry.file_sha256 == before:  # Sinon, le fichier reste considéré comme modifié localement.
                entry.file_sha256 = after
        self.report.add("lien ajouté" if not dry_run else "lien à ajouter", filename)

    def _plan(self, listed: list[MeetingInfo], to_read: list[MeetingInfo]) -> None:
        """Prévoit les écritures sans lire le contenu, pour ne pas entamer le quota."""
        reading = {m.id for m in to_read}
        for info in listed:
            entry = self.state.meetings.get(info.id)
            if info.is_empty:
                self.report.add("en attente", info.title or files.UNTITLED)
            elif info.id not in reading:
                self.report.counts["à jour"] += 1
            elif entry is None or entry.filename is None:
                self.report.add("à créer", self.names.choose(info.title, info.date, info.id))
            elif files.safe_title(info.title) != files.safe_title(entry.title):
                name = self.names.choose(info.title, info.date, info.id, current=entry.filename)
                self.report.add("à renommer", f"{entry.filename} → {name}")
            elif self._is_missing(entry):
                self.report.add("à recréer", entry.filename)
            else:
                self.report.add("à vérifier", entry.filename)


def check_destination(folder: Path, *, writable: bool = True) -> None:
    """Refuse un dossier absent (disque débranché, par exemple) plutôt que d'y recréer tous les exports."""
    try:
        if not folder.is_dir():
            raise DestinationError(
                f"Le dossier de destination n'existe pas : {folder}\n"
                "Créez-le, rebranchez le disque, ou choisissez-en un autre avec la commande setup."
            )
        os.listdir(folder)
    except PermissionError as exc:
        raise DestinationError(permission_help(folder)) from exc
    if writable and not os.access(folder, os.W_OK):
        raise DestinationError(permission_help(folder))


def permission_help(folder: Path) -> str:
    return (
        f"macOS refuse l'accès au dossier de destination : {folder}\n"
        "Voir « macOS bloque l'accès au dossier » dans la partie Dépannage du README."
    )
