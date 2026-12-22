"""Scénarios de synchronisation, du faux serveur MCP jusqu'aux fichiers."""

import json
import os
from datetime import timedelta

import pytest

from granola_exporter import files
from granola_exporter.errors import DestinationError, SourceError
from tests.fake_granola import NOW, Note, detailed

NAME = "Point hebdo équipe.md"


def test_new_meeting(ws):
    ws.granola.add("not_1", private_notes="Rappeler <Alice> & Bob")
    ws.sync()
    assert ws.files() == [NAME]
    header, body = ws.read(NAME).split("---\n\n", 1)
    assert 'granola_id: "not_1"' in header
    assert 'granola_url: "https://notes.granola.ai/d/not_1"' in header
    assert 'title: "Point hebdo équipe"' in header
    assert "date: 2026-01-19T12:00:00+01:00" in header
    assert '  - "Alice Exemple (note creator) from Acme (alice@example.com)"\n  - "Bob (bob@example.com)"' in header
    assert body == (
        "### Décisions\n\n- Livrer mardi\n  - Prévenir Bob\n\n## Mes notes privées\n\nRappeler <Alice> & Bob\n"
    )
    entry = ws.state.meetings["not_1"]
    assert entry.status == "synced"
    assert entry.first_exported_at == entry.last_exported_at == entry.last_checked_at == entry.content_changed_at


def test_private_notes_can_be_excluded(ws):
    ws.granola.add("not_1", private_notes="Secret")
    ws.sync(include_private_notes=False)
    assert "Secret" not in ws.read(NAME)


def test_no_change_rewrites_nothing(ws):
    for i in range(12):
        ws.granola.add(f"not_{i}", title=f"Réunion {i}", date=NOW - timedelta(days=i))
    ws.sync()
    before = ws.snapshot()
    report = ws.sync()
    assert ws.snapshot() == before
    assert not report.actions
    assert len(ws.granola.reads[-1]) == 10  # Seule la relecture tournante a eu lieu.


def test_changed_content_updates_only_that_file(ws):
    ws.granola.add("not_1")
    ws.granola.add("not_2", title="Autre")
    ws.sync()
    before = ws.snapshot()
    exported = ws.state.meetings["not_1"]
    ws.granola.edit("not_1", summary="Nouveau résumé")
    ws.sync()
    after = ws.snapshot()
    assert "Nouveau résumé" in ws.read(NAME)
    assert after["Autre.md"] == before["Autre.md"]
    assert ws.files() == ["Autre.md", NAME]
    entry = ws.state.meetings["not_1"]
    assert entry.first_exported_at == exported.first_exported_at
    assert entry.last_exported_at > exported.last_exported_at
    assert entry.content_changed_at > exported.content_changed_at


def test_change_not_dated_by_granola_is_caught_by_rotation(ws):
    ws.granola.add("not_1")
    ws.sync()
    ws.granola.edit("not_1", touch=False, summary="Modifié sans nouvelle date")
    ws.sync()
    assert "Modifié sans nouvelle date" in ws.read(NAME)


@pytest.mark.parametrize("touch", [True, False])
def test_changed_title_renames_file(ws, touch):
    ws.granola.add("not_1")
    ws.sync()
    ws.granola.edit("not_1", touch=touch, title="Budget / 2026 : revue")
    ws.sync()
    assert ws.files() == ["Budget - 2026 - revue.md"]
    assert 'title: "Budget / 2026 : revue"' in ws.read("Budget - 2026 - revue.md")


def test_case_only_title_change(ws):
    ws.granola.add("not_1", title="budget")
    ws.sync()
    ws.granola.edit("not_1", title="Budget")
    ws.sync()
    assert ws.files() == ["Budget.md"]


def test_rename_never_overwrites_another_file(ws):
    (ws.folder / "Budget.md").write_text("Fichier personnel")
    ws.granola.add("not_1")
    ws.sync()
    ws.granola.edit("not_1", title="Budget")
    ws.sync()
    assert ws.files() == ["2026-01-19 - Budget.md", "Budget.md"]
    assert ws.read("Budget.md") == "Fichier personnel"


def test_identical_titles(ws):
    day = NOW - timedelta(days=5)
    decomposed = "Point hebdo e\u0301quipe"
    ws.granola.add("not_a", date=day)
    ws.granola.add("not_b", date=day + timedelta(days=1), title=decomposed)
    ws.granola.add("not_c", date=day + timedelta(days=1, hours=2), title="POINT hebdo équipe")
    ws.granola.add("not_d", date=day + timedelta(days=1, hours=2))
    planned = ws.sync(dry_run=True)
    ws.sync()
    names = {i: e.filename for i, e in ws.state.meetings.items()}
    assert names == {
        "not_a": NAME,
        "not_b": f"2026-01-16 - {NAME}",
        "not_c": "2026-01-16 14h00 - POINT hebdo équipe.md",
        "not_d": "2026-01-16 14h00 - Point hebdo équipe (not_d).md",
    }
    assert len(ws.files()) == 4
    assert all(any(name in action for action in planned.actions) for name in names.values())
    before = ws.snapshot()
    ws.sync()
    assert ws.snapshot() == before


def test_pending_summary_then_ready(ws):
    ws.granola.add("not_1", summary="")
    ws.granola.add("not_2", title="Notes seules", summary="", private_notes="Mes notes")
    ws.sync()
    assert ws.files() == []
    assert {e.status for e in ws.state.meetings.values()} == {"pending_summary"}
    ws.granola.edit("not_1", summary="Prêt")
    ws.granola.edit("not_2", touch=False, summary="Prêt aussi")
    ws.sync()
    assert ws.files() == ["Notes seules.md", NAME]


@pytest.mark.parametrize("listed", [True, False])
def test_meeting_in_progress_is_pending(ws, listed):
    ws.granola.add("not_1", in_progress=True, listed_in_progress=listed)
    ws.sync()
    assert ws.files() == []
    assert ws.state.meetings["not_1"].status == "pending_summary"
    ws.granola.edit("not_1", in_progress=False)
    ws.sync()
    assert ws.files() == [NAME]


@pytest.mark.parametrize("private_notes", ["", "Mes notes"])
def test_empty_summary_never_overwrites(ws, private_notes):
    ws.granola.add("not_1", private_notes=private_notes)
    ws.sync()
    before = ws.snapshot()
    ws.granola.edit("not_1", summary="")
    ws.sync()
    assert ws.snapshot() == before
    entry = ws.state.meetings["not_1"]
    assert (entry.status, bool(entry.last_error)) == ("error", True)
    ws.granola.edit("not_1", summary="De retour")
    ws.sync()
    assert "De retour" in ws.read(NAME)
    assert ws.state.meetings["not_1"].status == "synced"


@pytest.mark.parametrize(
    "response",
    [
        "Bonjour",
        "<meetings_data>",
        '<meetings_data>\n<meeting id="not_1" title="T" meeting_at="2026-01-19T12:00:00+01:00">\n<summary>\nCoupé',
        '<meetings_data>\n<meeting id="not_1" title="T" meeting_at="hier">\n<private_notes status="empty" />\n'
        "<summary>\nX\n</summary>\n</meeting>\n</meetings_data>",
        '<meetings_data>\n<meeting id="not_1" title="T" meeting_at="2026-01-19T12:00:00+01:00">\n</meeting>',
        '<meetings_data>\n<meeting id="not_1" title="T" meeting_at="2026-01-19T12:00:00+01:00">\n'
        '<private_notes status="empty" />\n<summary status="truncated">\nX\n</summary>\n</meeting>',
    ],
)
def test_unreadable_response_never_overwrites(ws, response):
    ws.granola.add("not_1")
    ws.sync()
    before = ws.snapshot()
    ws.granola.edit("not_1", summary="Nouveau")
    ws.granola.raw_response = response
    report = ws.sync()
    assert ws.snapshot() == before
    assert report.problem or ws.state.meetings["not_1"].status == "error"
    ws.granola.raw_response = None
    ws.sync()
    assert "Nouveau" in ws.read(NAME)


def test_one_bad_meeting_does_not_block_others(ws):
    ws.granola.add("not_1")
    ws.granola.add("not_2", title="Autre")
    good = detailed(ws.granola.notes["not_2"])
    bad = detailed(Note("not_1")).replace("</summary>", "")
    ws.granola.raw_response = f"<meetings_data>\n{bad}\n\n{good}\n</meetings_data>"
    ws.sync()
    assert ws.files() == ["Autre.md"]
    assert ws.state.meetings["not_1"].status == "error"


def test_omitted_meetings_are_requested_again(ws):
    for i in range(3):
        ws.granola.add(f"not_{i}", title=f"Réunion {i}")
    ws.granola.hidden = {"not_1"}
    ws.sync()
    assert ws.granola.reads == [["not_0", "not_1", "not_2"], ["not_1"]]
    assert ws.state.meetings["not_1"].status == "error"


def test_local_edit_is_kept_until_granola_changes_then_backed_up(ws):
    ws.granola.add("not_1")
    ws.sync()
    path = ws.folder / NAME
    path.write_text(ws.read(NAME) + "\nMon ajout\n", encoding="utf-8")
    ws.sync()
    assert "Mon ajout" in ws.read(NAME)
    ws.granola.edit("not_1", summary="Version Granola", title="Nouveau titre")
    ws.sync()
    backup = next(n for n in ws.files() if "modifié localement" in n)
    assert ws.files() == ["Nouveau titre.md", backup]
    assert backup.startswith("Point hebdo équipe (modifié localement ")
    assert "Mon ajout" in ws.read(backup)
    assert "Version Granola" in ws.read("Nouveau titre.md") and "Mon ajout" not in ws.read("Nouveau titre.md")


def test_corrupted_state_is_rebuilt_without_duplicates(ws):
    ws.granola.add("not_1")
    ws.granola.add("not_2", date=NOW - timedelta(days=2))
    ws.sync()
    before = ws.snapshot()
    ws.state_file.write_text('{"schema_version": 1, "meetings": {"not_1"')
    ws.sync()
    assert ws.snapshot() == before
    assert len(list(ws.state_file.parent.glob("state.json.corrompue-*"))) == 1
    assert {e.status for e in ws.state.meetings.values()} == {"synced"}


def test_lost_state_and_changed_content_keeps_a_backup(ws):
    ws.granola.add("not_1")
    ws.sync()
    ws.state_file.unlink()
    ws.granola.edit("not_1", summary="Nouveau")
    ws.sync()
    assert "Nouveau" in ws.read(NAME)
    assert len(ws.files()) == 2  # Impossible de savoir si l'ancien fichier avait été modifié à la main.


def test_meeting_leaving_the_window_is_kept(ws):
    ws.granola.add("not_1")
    ws.sync()
    before, entry = ws.snapshot(), ws.state.meetings["not_1"]
    del ws.granola.notes["not_1"]
    ws.sync()
    ws.now += timedelta(days=40)
    ws.sync()
    assert ws.snapshot() == before
    assert ws.state.meetings["not_1"] == entry


def test_deleted_file(ws):
    ws.granola.add("not_1")
    ws.sync()
    (ws.folder / NAME).unlink()
    ws.sync(restore_missing=False)
    ws.granola.edit("not_1", summary="Nouveau")
    ws.sync(restore_missing=False)
    assert ws.files() == []
    ws.sync()
    assert "Nouveau" in ws.read(NAME)


def test_file_renamed_by_user_is_followed(ws):
    ws.granola.add("not_1")
    ws.sync()
    os.rename(ws.folder / NAME, ws.folder / "Mon nom.md")
    ws.granola.edit("not_1", summary="Nouveau")
    ws.sync()
    assert ws.files() == ["Mon nom.md"]
    assert "Nouveau" in ws.read("Mon nom.md")


def test_url_is_added_to_older_exports_without_losing_anything(ws):
    for i, title in enumerate(["Intacte", "Modifiée", "Ancienne"]):
        ws.granola.add(f"not_{i}", title=title)
    ws.sync()
    expected = {name: ws.read(name) for name in ws.files()}
    current = ws.state
    for entry in current.meetings.values():  # Remet les fichiers dans leur format d'origine, sans lien.
        path = ws.folder / entry.filename
        text = "".join(x for x in path.read_text().splitlines(True) if not x.startswith("granola_url:"))
        entry.file_sha256 = files.write_atomic(path, text)
    current.save(ws.state_file)
    with (ws.folder / "Modifiée.md").open("a") as file:
        file.write("Mon ajout\n")
    del ws.granola.notes["not_2"]  # Sortie de la fenêtre de 30 jours

    before = ws.snapshot()
    assert ws.sync(dry_run=True).counts["lien à ajouter"] == 3
    assert ws.snapshot() == before
    ws.sync()
    expected["Modifiée.md"] += "Mon ajout\n"
    assert {name: ws.read(name) for name in ws.files()} == expected
    before = ws.snapshot()
    ws.sync()
    assert ws.snapshot() == before

    ws.granola.edit("not_0", summary="Nouveau")
    ws.granola.edit("not_1", summary="Nouveau")
    ws.sync()
    assert [n for n in ws.files() if "modifié localement" in n] == [n for n in ws.files() if n.startswith("Modifiée (")]
    assert len(ws.files()) == 4  # Seul le fichier retouché à la main a une copie de sauvegarde.


def test_shared_notes_can_be_excluded(ws):
    ws.granola.add("not_1", captured_by_me=False)
    ws.sync(include_shared_notes=False)
    assert ws.files() == []
    ws.sync()
    assert ws.files() == [NAME]


def test_dry_run_writes_nothing_and_reads_no_content(ws):
    ws.granola.add("not_1")
    report = ws.sync(dry_run=True)
    assert report.actions == [f"{'à créer':<11} {NAME}"]
    assert ws.files() == [] and not ws.state_file.exists() and not ws.granola.reads


def test_reads_are_batched_and_capped(ws):
    for i in range(95):
        ws.granola.add(f"not_{i}", title=f"Réunion {i}", date=NOW - timedelta(hours=i))
    ws.granola.page_size = 40
    report = ws.sync()
    assert ws.granola.list_calls == 3
    assert [len(r) for r in ws.granola.reads] == [10] * 8
    assert (len(ws.files()), report.postponed) == (80, 15)
    ws.sync()
    assert len(ws.files()) == 95


def test_rate_limit_stops_without_insisting(ws):
    ws.granola.add("not_1")
    ws.granola.error = "Rate limit exceeded"
    report = ws.sync()
    assert (len(ws.granola.reads), ws.waits, report.postponed) == (1, [], 1)
    ws.granola.error = None
    ws.sync()
    assert ws.files() == [NAME]


def test_other_errors_are_retried_a_limited_number_of_times(ws):
    ws.granola.add("not_1")
    ws.granola.error = "Internal error"
    report = ws.sync()
    assert (len(ws.granola.reads), ws.waits) == (4, [3, 15, 45])
    assert report.problem


def test_unreachable_granola_changes_nothing(ws, monkeypatch):
    ws.granola.add("not_1")
    ws.sync()
    before = ws.snapshot()

    def refuse():
        raise ConnectionError("panne")

    monkeypatch.setattr(ws.granola, "connect", refuse)
    with pytest.raises(SourceError):
        ws.sync()
    assert ws.snapshot() == before


def test_missing_destination_is_not_recreated(ws):
    ws.folder.rmdir()
    with pytest.raises(DestinationError, match="n'existe pas"):
        ws.sync()
    assert not ws.folder.exists()


def test_state_file_is_private_and_versioned(ws):
    ws.granola.add("not_1")
    ws.sync()
    assert json.loads(ws.state_file.read_text())["schema_version"] == 1
    assert ws.state_file.stat().st_mode & 0o777 == 0o600
