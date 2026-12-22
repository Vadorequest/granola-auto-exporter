"""Lancement automatique par launchd, et notifications macOS."""

import os
import plistlib
import subprocess
import sys
from pathlib import Path

from granola_exporter import paths
from granola_exporter.config import Config
from granola_exporter.errors import ExporterError

LABEL = "com.github.granola-auto-exporter"
PLIST = Path.home() / "Library/LaunchAgents" / f"{LABEL}.plist"


def build_plist(config: Config) -> dict[str, object]:
    python = paths.PROJECT_DIR / ".venv/bin/python"
    return {
        "Label": LABEL,
        "ProgramArguments": [str(python), "-m", "granola_exporter", "sync", "--background"],
        "WorkingDirectory": str(paths.PROJECT_DIR),
        # Contrairement à StartInterval, un passage manqué pendant la veille est rattrapé au réveil.
        "StartCalendarInterval": [{"Minute": m} for m in range(0, 60, config.interval_minutes)],
        "RunAtLoad": True,
        "ProcessType": "Background",
        # Le programme tient son propre journal ; ceci ne reçoit que les erreurs de démarrage.
        "StandardOutPath": str(paths.LAUNCHD_LOG),
        "StandardErrorPath": str(paths.LAUNCHD_LOG),
    }


def install(config: Config) -> None:
    if sys.platform != "darwin":
        raise ExporterError("Le lancement automatique n'existe que sur macOS.")
    PLIST.parent.mkdir(parents=True, exist_ok=True)
    _launchctl("bootout", f"{_domain()}/{LABEL}")  # Échoue sans conséquence s'il n'est pas chargé.
    PLIST.write_bytes(plistlib.dumps(build_plist(config)))
    result = _launchctl("bootstrap", _domain(), str(PLIST))
    if result.returncode:
        raise ExporterError(f"launchd a refusé l'installation : {result.stderr.strip() or result.returncode}")


def uninstall() -> bool:
    """Renvoie False si rien n'était installé."""
    _launchctl("bootout", f"{_domain()}/{LABEL}")
    if not PLIST.exists():
        return False
    PLIST.unlink()
    return True


def is_loaded() -> bool:
    return PLIST.exists() and _launchctl("print", f"{_domain()}/{LABEL}").returncode == 0


def notify(message: str) -> None:
    # Le message est passé en argument, jamais inséré dans le script.
    script = 'on run argv\ndisplay notification (item 1 of argv) with title "Granola Auto Exporter"\nend run'
    subprocess.run(["/usr/bin/osascript", "-e", script, message], capture_output=True, timeout=30, check=False)


def _domain() -> str:
    return f"gui/{os.getuid()}"


def _launchctl(*arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["/bin/launchctl", *arguments], capture_output=True, text=True, check=False)
