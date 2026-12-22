"""Configuration, noms de fichiers, connexion et lancement automatique."""

import fcntl
import logging
import os
import plistlib
from pathlib import Path

import pytest
from mcp.client.oauth import AuthorizationRequiredError

from granola_exporter import cli, config, files, granola, launchd, paths, state
from granola_exporter.errors import ConfigError, ExporterError, LoginRequired
from tests.fake_granola import NOW

EXAMPLE = paths.CONFIG_EXAMPLE.read_text(encoding="utf-8")


def test_example_config_is_valid():
    parsed = config.parse(EXAMPLE)
    assert parsed == config.Config(destination_dir=Path.home() / "Documents/Granola")


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("destination_dir = ", "TOML valide"),
        ("", "destination_dir doit être"),
        ('destination_dir = "relatif"', "chemin complet"),
        ('destination_dir = "/x"\ninterval_minutes = 45', "diviseur de 60"),
        ('destination_dir = "/x"\nlookback_days = 0', "lookback_days"),
        ('destination_dir = "/x"\nrestore_missing = "oui"', "restore_missing doit être true ou false"),
        ('destination_dir = "/x"\nlog_level = "BAVARD"', "log_level"),
        ('destination_dir = "/x"\nintervale = 5', "option inconnue « intervale »"),
    ],
)
def test_invalid_config_is_explained(text, message):
    with pytest.raises(ConfigError, match=message):
        config.parse(text)


def test_setup_keeps_comments_and_other_settings(tmp_path):
    path = tmp_path / "config.toml"
    folder = r'/Volumes/Disque "A"/2. Été\Granola'
    config.update(path, paths.CONFIG_EXAMPLE, {"destination_dir": folder, "interval_minutes": 15})
    updated = config.update(path, paths.CONFIG_EXAMPLE, {"interval_minutes": 30})
    assert (str(updated.destination_dir), updated.interval_minutes) == (folder, 30)
    assert "# Recréer un fichier" in path.read_text(encoding="utf-8")
    with pytest.raises(ConfigError):
        config.update(path, paths.CONFIG_EXAMPLE, {"interval_minutes": 7})
    assert config.load(path) == updated


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Point hebdo équipe", "Point hebdo équipe"),
        ("A/B : bilan\n2026", "A-B - bilan 2026"),
        ("  ", files.UNTITLED),
        ("..", files.UNTITLED),
        ("../../etc/passwd", "-..-etc-passwd"),
        (".caché", "caché"),
        ("Quoi ? « oui » & 100 % *ok*", "Quoi ? « oui » & 100 % *ok*"),
    ],
)
def test_safe_title(title, expected):
    assert files.safe_title(title) == expected


def test_long_titles_fit_on_disk(tmp_path):
    names = files.Names([])
    chosen = {names.choose("é🎉" * 200, NOW, f"not_{i}23456789") for i in range(4)}
    assert len(chosen) == 4
    for name in chosen:
        (tmp_path / name).write_text("x")
        files.back_up(tmp_path / name, NOW)


def test_newer_state_schema_is_not_treated_as_corruption(tmp_path):
    path = tmp_path / "state.json"
    path.write_text('{"schema_version": 99, "meetings": {}}')
    with pytest.raises(ExporterError, match="plus récente"):
        state.load(path)
    assert path.exists()


def test_sync_never_opens_the_browser(tmp_path, monkeypatch):
    monkeypatch.setattr("webbrowser.open", lambda *_: pytest.fail("navigateur ouvert"))
    auth = granola._user_auth(tmp_path, interactive=False)
    with pytest.raises(AuthorizationRequiredError):
        granola.anyio.run(auth.authorize)
    assert granola.login_state(tmp_path) == "not_authorized"


def test_login_error_is_found_inside_a_group():
    group = ExceptionGroup("x", [ValueError(), ExceptionGroup("y", [AuthorizationRequiredError()])])
    assert isinstance(granola._translate(group), LoginRequired)


def test_launch_agent(tmp_path):
    plist = launchd.build_plist(config.Config(destination_dir=tmp_path, interval_minutes=20))
    assert plist["StartCalendarInterval"] == [{"Minute": 0}, {"Minute": 20}, {"Minute": 40}]
    assert Path(plist["ProgramArguments"][0]).is_absolute()
    assert "StartInterval" not in plist
    plistlib.dumps(plist)


@pytest.fixture
def app(tmp_path, monkeypatch):
    """Détourne tous les chemins vers un dossier temporaire et capture les notifications."""
    for name, relative in {
        "APP_DIR": ".",
        "LOG_DIR": "logs",
        "LOG_FILE": "logs/app.log",
        "LAUNCHD_LOG": "logs/launchd.log",
        "STATE_FILE": "state.json",
        "LOCK_FILE": "sync.lock",
        "CONFIG_FILE": "config.toml",
    }.items():
        monkeypatch.setattr(paths, name, tmp_path / "app" / relative)
    (tmp_path / "exports").mkdir()
    (tmp_path / "app").mkdir()
    monkeypatch.setattr(launchd, "PLIST", tmp_path / "agent.plist")
    notifications = []
    monkeypatch.setattr(launchd, "notify", notifications.append)
    root = logging.getLogger()
    handlers = root.handlers[:]
    umask = os.umask(0o022)
    config.update(paths.CONFIG_FILE, paths.CONFIG_EXAMPLE, {"destination_dir": str(tmp_path / "exports")})
    yield notifications
    os.umask(umask)
    root.handlers = handlers


def test_background_login_problem_notifies_once(app, monkeypatch):
    def refuse(self):
        raise LoginRequired(granola.LOGIN_MESSAGE)

    monkeypatch.setattr(granola.Granola, "account", refuse)
    assert cli.main(["sync", "--background"]) == 1
    assert cli.main(["sync", "--background"]) == 1
    assert app == [granola.LOGIN_MESSAGE]
    assert "auth" in paths.LOG_FILE.read_text(encoding="utf-8")


def test_second_simultaneous_sync_is_refused(app, capsys):
    paths.ensure_app_dir()
    with paths.LOCK_FILE.open("w") as file:
        fcntl.flock(file, fcntl.LOCK_EX)
        assert cli.main(["sync"]) == 1
    assert "déjà en cours" in capsys.readouterr().err


def test_logs_contain_no_meeting_content(app, ws, monkeypatch, capsys):
    ws.granola.add("not_1", title="Titre confidentiel", summary="Résumé confidentiel")
    source = granola.Granola(ws.granola.connect)
    monkeypatch.setattr(source, "account", lambda: {"email": "alice@example.com", "workspace": "Acme"})
    monkeypatch.setattr(granola.Granola, "from_directory", lambda *_, **__: source)
    monkeypatch.setattr("granola_exporter.sync.datetime", _FrozenDatetime)
    assert cli.main(["sync"]) == 0
    assert "Titre confidentiel.md" in capsys.readouterr().out
    text = paths.LOG_FILE.read_text(encoding="utf-8")
    assert "not_1" in text and "confidentiel" not in text


class _FrozenDatetime(type(NOW)):
    @classmethod
    def now(cls, tz=None):
        return NOW
