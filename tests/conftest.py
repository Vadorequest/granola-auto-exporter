from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from granola_exporter import state
from granola_exporter.config import Config
from granola_exporter.granola import Granola
from granola_exporter.sync import Report, Sync
from tests.fake_granola import NOW, FakeGranola


class Workspace:
    """Un poste de travail fictif : un faux Granola, un dossier d'export et une base locale."""

    def __init__(self, root: Path) -> None:
        self.folder = root / "2. Mes documents" / "Granola"
        self.folder.mkdir(parents=True)
        self.state_file = root / "state.json"
        self.config = Config(destination_dir=self.folder)
        self.granola = FakeGranola()
        self.now: datetime = NOW
        self.waits: list[float] = []

    def sync(self, *, dry_run: bool = False, **config: object) -> Report:
        """Un passage complet, comme dans un nouveau processus, 61 minutes après le précédent."""
        self.now += timedelta(minutes=61)
        current = state.load(self.state_file, read_only=dry_run)
        current.get_meetings_calls = [t - 3660 for t in current.get_meetings_calls]
        save: Callable[[], None] = lambda: None if dry_run else current.save(self.state_file)  # noqa: E731
        source = Granola(self.granola.connect, on_read=current.record_read, sleep=self.waits.append)
        report = Sync(replace(self.config, **config), current, source, save=save, clock=lambda: self.now).run(
            dry_run=dry_run
        )
        return report

    @property
    def state(self) -> state.State:
        return state.load(self.state_file, read_only=True)

    def files(self) -> list[str]:
        return sorted(p.name for p in self.folder.iterdir())

    def read(self, name: str) -> str:
        return (self.folder / name).read_text(encoding="utf-8")

    def snapshot(self) -> dict[str, tuple[int, bytes]]:
        """Date d'écriture et contenu de chaque fichier, pour prouver que rien n'a été réécrit."""
        return {p.name: (p.stat().st_mtime_ns, p.read_bytes()) for p in self.folder.iterdir()}


@pytest.fixture
def ws(tmp_path: Path) -> Workspace:
    return Workspace(tmp_path)
