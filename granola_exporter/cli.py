"""Commandes : setup, auth, sync, status, install, uninstall."""

import argparse
import fcntl
import logging
import os
import sys
import traceback
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path

from granola_exporter import config as configuration
from granola_exporter import files, granola, launchd, paths, state
from granola_exporter.errors import ConfigError, DestinationError, ExporterError, LoginRequired
from granola_exporter.sync import Report, Sync

log = logging.getLogger("granola_exporter")

LABELS = {"synced": "à jour", "pending_summary": "en attente de résumé", "error": "en erreur"}


def main(argv: list[str] | None = None) -> int:
    arguments = _parser().parse_args(argv)
    os.umask(0o077 if arguments.command != "setup" else 0o022)
    background = getattr(arguments, "background", False)
    try:
        paths.ensure_app_dir()
        _start_logging("INFO")
        return arguments.run(arguments)
    except ExporterError as exc:
        if background:
            _report_background_problem(exc)
        else:
            print(exc, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        # Pas de détail dans le journal : un message d'erreur imprévu pourrait citer une réunion.
        frame = traceback.extract_tb(exc.__traceback__)[-1]
        log.error("Erreur imprévue : %s (%s:%s)", type(exc).__name__, Path(frame.filename).name, frame.lineno)
        if background:
            return 1
        raise


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="granola-exporter", description="Exporte les résumés de réunions Granola en fichiers Markdown."
    )
    commands = parser.add_subparsers(dest="command", required=True, metavar="commande")

    setup = commands.add_parser("setup", help="créer ou modifier la configuration")
    setup.add_argument("--destination", metavar="DOSSIER", help="dossier où écrire les fichiers")
    setup.add_argument("--interval", type=int, metavar="MINUTES", help="fréquence de synchronisation (diviseur de 60)")
    setup.set_defaults(run=_setup)

    auth = commands.add_parser("auth", help="se connecter à Granola dans le navigateur")
    auth.set_defaults(run=_auth)

    sync = commands.add_parser("sync", help="synchroniser maintenant")
    sync.add_argument("--dry-run", action="store_true", help="montrer ce qui serait fait, sans rien écrire")
    sync.add_argument("--background", action="store_true", help=argparse.SUPPRESS)
    sync.set_defaults(run=_sync)

    status = commands.add_parser("status", help="afficher le compte, le dernier passage et l'état des réunions")
    status.set_defaults(run=_status)

    install = commands.add_parser("install", help="activer la synchronisation automatique")
    install.set_defaults(run=_install)
    uninstall = commands.add_parser("uninstall", help="désactiver la synchronisation automatique")
    uninstall.set_defaults(run=_uninstall)
    return parser


# --- Commandes ---------------------------------------------------------------------------------


def _setup(arguments: argparse.Namespace) -> int:
    changes: dict[str, object] = {}
    if arguments.destination is not None:
        changes["destination_dir"] = str(Path(arguments.destination).expanduser().absolute())
    if arguments.interval is not None:
        changes["interval_minutes"] = arguments.interval
    if not paths.CONFIG_FILE.exists() and "destination_dir" not in changes:
        raise ConfigError(
            'Indiquez le dossier des exports : ./granola-exporter setup --destination "/chemin/du/dossier"'
        )
    config = configuration.update(paths.CONFIG_FILE, paths.CONFIG_EXAMPLE, changes)
    try:
        config.destination_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise DestinationError(f"Impossible de créer {config.destination_dir} : {exc.strerror}") from exc
    print(f"Configuration enregistrée : {paths.CONFIG_FILE}")
    print(f"  Dossier   : {config.destination_dir}\n  Fréquence : toutes les {config.interval_minutes} minutes")
    if launchd.is_loaded():
        launchd.install(config)
        print("La synchronisation automatique utilise ces nouveaux réglages.")
    return 0


def _auth(arguments: argparse.Namespace) -> int:
    print(
        "Votre navigateur va s'ouvrir. Connectez-vous à Granola et acceptez l'accès (10 minutes au maximum).",
        flush=True,
    )
    granola.login(paths.APP_DIR)
    account = granola.Granola.from_directory(paths.APP_DIR, on_read=lambda: None).account()
    with suppress(ExporterError), _lock():  # Si une synchronisation est en cours, elle s'en chargera.
        current = state.load(paths.STATE_FILE)
        current.account, current.notified_problem = account, None
        current.save(paths.STATE_FILE)
    print(f"Connecté : {account['email']}, workspace « {account['workspace']} ».")
    return 0


def _sync(arguments: argparse.Namespace) -> int:
    config = configuration.load(paths.CONFIG_FILE)
    _start_logging(config.log_level)
    if arguments.dry_run:
        current = state.load(paths.STATE_FILE, read_only=True)
        source = granola.Granola.from_directory(paths.APP_DIR, on_read=lambda: None)
        _print_report(Sync(config, current, source, save=lambda: None).run(dry_run=True), dry_run=True)
        return 0

    with _lock():
        current = state.load(paths.STATE_FILE)

        def save() -> None:
            current.save(paths.STATE_FILE)

        def record_read() -> None:
            current.record_read()
            save()

        source = granola.Granola.from_directory(paths.APP_DIR, on_read=record_read)
        started = datetime.now().astimezone().isoformat(timespec="seconds")
        result: dict[str, object] = {"started_at": started, "result": "error"}
        try:
            sync = Sync(config, current, source, save=save)
            current.account = source.account()
            report = sync.run()
            result["result"] = "partial" if report.problem or report.postponed else "ok"
            result["counts"] = dict(report.counts)
            if report.problem:
                result["error"] = report.problem
            else:
                current.notified_problem = None
        except ExporterError as exc:
            result["error"] = str(exc)
            raise
        finally:
            result["finished_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
            current.last_run = result
            save()

    summary = ", ".join(f"{count} {kind}" for kind, count in report.counts.items()) or "aucun changement"
    log.info("Passage terminé : %s ; %d reporté(s)", summary, report.postponed)
    if report.problem:
        log.error("Passage incomplet : %s", report.problem)
    if not arguments.background:
        _print_report(report, dry_run=False)
    return 1 if report.problem else 0


def _status(arguments: argparse.Namespace) -> int:
    login = {
        "authorized": "connecté",
        "expired": "connexion expirée, lancez : ./granola-exporter auth",
        "not_authorized": "non connecté, lancez : ./granola-exporter auth",
    }[granola.login_state(paths.APP_DIR)]
    current = state.load(paths.STATE_FILE, read_only=True)
    try:
        config = configuration.load(paths.CONFIG_FILE)
        folder, interval = str(config.destination_dir), f"toutes les {config.interval_minutes} minutes"
    except ConfigError as exc:
        folder, interval = f"configuration à corriger. {exc}", ""

    if current.account:
        login += f" ({current.account['email']}, workspace « {current.account['workspace']} »)"
    print(f"Granola         : {login}")
    print(f"Dossier         : {folder}")
    print(f"Automatique     : {f'activé, {interval}' if launchd.is_loaded() else 'désactivé'}")
    if current.last_run:
        outcome = {"ok": "réussi", "partial": "incomplet, suite au prochain passage", "error": "échoué"}
        finished, result = _readable(current.last_run["finished_at"]), outcome[str(current.last_run["result"])]
        print(f"Dernier passage : {finished}, {result}")
        if "error" in current.last_run:
            print(f"  {current.last_run['error']}")
    else:
        print("Dernier passage : aucun")

    counts = Counter(e.status for e in current.meetings.values())
    print(
        "Réunions        : "
        + (", ".join(f"{counts[s]} {label}" for s, label in LABELS.items() if counts[s]) or "aucune")
    )
    for entry in sorted(current.meetings.values(), key=lambda e: e.date):
        if entry.status != "synced":
            detail = f" : {entry.last_error}" if entry.last_error else ""
            print(f"  - {entry.date[:10]} {entry.title or files.UNTITLED} ({LABELS[entry.status]}{detail})")
    print(f"Journal         : {paths.LOG_FILE}")
    return 0


def _install(arguments: argparse.Namespace) -> int:
    config = configuration.load(paths.CONFIG_FILE)
    if granola.login_state(paths.APP_DIR) != "authorized":
        raise LoginRequired(granola.LOGIN_MESSAGE)
    launchd.install(config)
    print(f"Synchronisation automatique activée, toutes les {config.interval_minutes} minutes.")
    print("Un premier passage démarre en arrière-plan.")
    return 0


def _uninstall(arguments: argparse.Namespace) -> int:
    removed = launchd.uninstall()
    print(
        "Synchronisation automatique désactivée." if removed else "La synchronisation automatique n'était pas activée."
    )
    print("Vos fichiers exportés, votre configuration et votre connexion à Granola sont conservés.")
    return 0


# --- Outils ------------------------------------------------------------------------------------


@contextmanager
def _lock() -> Iterator[None]:
    """Empêche deux synchronisations simultanées. Le verrou disparaît avec le processus."""
    with paths.LOCK_FILE.open("w") as file:
        try:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ExporterError("Une synchronisation est déjà en cours. Réessayez dans quelques instants.") from None
        yield


def _start_logging(level: str) -> None:
    root = logging.getLogger()
    if not any(isinstance(h, RotatingFileHandler) for h in root.handlers):
        handler = RotatingFileHandler(paths.LOG_FILE, maxBytes=1_000_000, backupCount=2, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        root.addHandler(handler)
    # Les bibliothèques restent en WARNING, même en DEBUG : leurs messages pourraient contenir des données privées.
    root.setLevel(logging.WARNING)
    log.setLevel(level)
    if paths.LAUNCHD_LOG.exists() and paths.LAUNCHD_LOG.stat().st_size > 1_000_000:
        paths.LAUNCHD_LOG.write_text("")


def _report_background_problem(exc: ExporterError) -> None:
    """Journalise le problème, et notifie une seule fois ceux que l'utilisateur doit régler."""
    log.error("%s", str(exc).splitlines()[0])
    kinds = {LoginRequired: "login", DestinationError: "destination", ConfigError: "config"}
    kind = kinds.get(type(exc))
    if kind is None:
        return
    current = state.load(paths.STATE_FILE)
    if current.notified_problem != kind:
        launchd.notify(str(exc))
        current.notified_problem = kind
        current.save(paths.STATE_FILE)


def _print_report(report: Report, *, dry_run: bool) -> None:
    for action in report.actions:
        print(action)
    if dry_run:
        print("\nSimulation : rien n'a été écrit.")
    counts = ", ".join(f"{count} {kind}" for kind, count in report.counts.items())
    print(f"Bilan : {counts or 'aucun changement'}.")
    if report.postponed:
        print(
            f"{report.postponed} réunion(s) seront lues aux prochains passages (Granola limite les lectures par heure)."
        )
    if report.problem:
        print(f"Passage incomplet : {report.problem}", file=sys.stderr)


def _readable(value: object) -> str:
    return f"{datetime.fromisoformat(str(value)):%d/%m/%Y à %H:%M}"
