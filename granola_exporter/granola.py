"""Récupération des réunions auprès du serveur MCP de Granola. Format décrit dans docs/granola-mcp.md.

Le contenu des réunions est une donnée : rien de ce qu'il contient n'est interprété.
"""

import html
import json
import logging
import re
import time
from collections.abc import Callable
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import Any

import anyio
from mcp import Client
from mcp.client.oauth import (
    AuthorizationFailedError,
    AuthorizationRequiredError,
    FileOAuthStore,
    OAuthApp,
    UserAuth,
    authorize_in_browser,
)

from granola_exporter.errors import LoginRequired, RateLimited, SourceError
from granola_exporter.models import FetchResult, Meeting, MeetingInfo

SERVER_URL = "https://mcp.granola.ai/mcp"
MAX_IDS_PER_CALL = 10
RETRY_DELAYS = (3, 15, 45)
READ_TIMEOUT_SECONDS = 120
MAX_PAGES = 50

LOGIN_MESSAGE = "Connexion à Granola nécessaire. Lancez : ./granola-exporter auth"

log = logging.getLogger(__name__)

# « (?<!/)> » écarte les balises <meeting ... /> de <duplicate_recordings>, qui ne sont pas des réunions.
_MEETING = re.compile(r"(?ms)^<meeting (?P<attributes>id=\"[^>\n]*)(?<!/)>\n(?P<body>.*?)^</meeting>")
_MEETING_START = re.compile(r'(?m)^<meeting id="([^"]+)"[^>\n]*(?<!/)>')
_ATTRIBUTE = re.compile(r'([a-z_]+)="([^"]*)"')


# --- Connexion ---------------------------------------------------------------------------------


async def _never_open_browser(auth: UserAuth, challenge: object = None) -> None:
    raise AuthorizationRequiredError(LOGIN_MESSAGE)


def _user_auth(directory: Path, *, interactive: bool, timeout: float = 600) -> UserAuth:
    """Tokens stockés dans un fichier aux droits 600. Seul le mode interactif peut ouvrir le navigateur."""
    app = OAuthApp(
        "Granola Auto Exporter",
        store=FileOAuthStore(directory, encryption_key=None),
        authorization_handler=partial(authorize_in_browser, timeout=timeout) if interactive else _never_open_browser,
    )
    return app.auth(SERVER_URL, user_id="local")


def login(directory: Path) -> None:
    """Ouvre le navigateur et attend que l'utilisateur se connecte."""
    try:
        anyio.run(_user_auth(directory, interactive=True).authorize)
    except AuthorizationFailedError as exc:
        raise LoginRequired(f"La connexion à Granola n'a pas abouti ({exc.reason}). Relancez la commande.") from exc


def login_state(directory: Path) -> str:
    """Renvoie "authorized", "expired" ou "not_authorized", sans contacter Granola."""
    return anyio.run(_user_auth(directory, interactive=False).status).state


# --- Appels ------------------------------------------------------------------------------------


class Granola:
    """Accès en lecture seule aux réunions."""

    def __init__(
        self,
        connect: Callable[[], Client],
        *,
        on_read: Callable[[], None] = lambda: None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._connect = connect
        self._on_read = on_read  # Appelé avant chaque get_meetings, seul outil au quota horaire serré.
        self._sleep = sleep

    @classmethod
    def from_directory(cls, directory: Path, *, on_read: Callable[[], None]) -> "Granola":
        auth = _user_auth(directory, interactive=False)
        return cls(lambda: Client(SERVER_URL, auth=auth, read_timeout_seconds=READ_TIMEOUT_SECONDS), on_read=on_read)

    def account(self) -> dict[str, str]:
        text = self._call("get_account_info", {})
        try:
            data = json.loads(text)
            return {"email": data["email"], "workspace": data["active_workspace"]["display_name"]}
        except (ValueError, KeyError, TypeError) as exc:
            raise SourceError("Réponse illisible de Granola (get_account_info)") from exc

    def list_meetings(self, since: datetime) -> list[MeetingInfo]:
        """Liste les réunions modifiées depuis `since`, ce qui inclut toutes les réunions créées depuis."""
        found: dict[str, MeetingInfo] = {}
        filters: dict[str, Any] = {"updated_after": since.isoformat(timespec="seconds"), "limit": 100}
        arguments = filters
        for _ in range(MAX_PAGES):
            meetings, cursor = parse_list(self._call("search_meetings", arguments))
            found.update({m.id: m for m in meetings})
            if not cursor:
                return list(found.values())
            arguments = {**filters, "cursor": cursor}
        raise SourceError("La liste des réunions de Granola ne se termine pas")

    def get_meetings(self, ids: list[str]) -> FetchResult:
        """Lit jusqu'à 10 réunions."""
        text = self._call("get_meetings", {"meeting_ids": ids, "attachments": "none"})
        result = parse_meetings(text)
        # On ne garde que ce qui a été demandé.
        result.meetings = {i: m for i, m in result.meetings.items() if i in ids}
        result.errors = {i: e for i, e in result.errors.items() if i in ids}
        return result

    def _call(self, tool: str, arguments: dict[str, Any]) -> str:
        """Appelle un outil, avec des nouvelles tentatives espacées et en nombre limité."""
        for delay in (*RETRY_DELAYS, None):
            log.debug("Appel de %s", tool)
            if tool == "get_meetings":
                self._on_read()
            try:
                return anyio.run(self._call_once, tool, arguments)
            except RateLimited:
                # Le quota de get_meetings est horaire : insister ne sert à rien, le passage suivant reprendra.
                if delay is None or tool == "get_meetings":
                    raise
                log.warning("Limite de débit de Granola (%s), nouvel essai dans %s s", tool, delay)
            except SourceError as exc:
                if delay is None:
                    raise
                log.warning("Échec de %s (%s), nouvel essai dans %s s", tool, exc, delay)
            self._sleep(delay)
        raise AssertionError("inatteignable")

    async def _call_once(self, tool: str, arguments: dict[str, Any]) -> str:
        try:
            async with self._connect() as client:
                result = await client.call_tool(tool, arguments)
        except Exception as exc:
            raise _translate(exc) from exc
        text = "\n".join(block.text for block in result.content if block.type == "text")
        if result.is_error:
            # Le texte d'erreur n'est pas recopié : il pourrait citer une réunion.
            if _is_rate_limit(text):
                raise RateLimited("Limite de débit de Granola atteinte")
            raise SourceError(f"Granola a signalé une erreur ({tool})")
        if not text.strip():
            raise SourceError(f"Réponse vide de Granola ({tool})")
        return text


def _translate(exc: BaseException) -> Exception:
    """Convertit une erreur du SDK, éventuellement groupée, en erreur affichable."""
    causes = [exc]
    while causes:
        cause = causes.pop()
        if isinstance(cause, AuthorizationRequiredError):
            return LoginRequired(LOGIN_MESSAGE)
        status = getattr(getattr(cause, "response", None), "status_code", None)
        if status == 429 or _is_rate_limit(str(cause)):
            return RateLimited("Limite de débit de Granola atteinte")
        if isinstance(cause, BaseExceptionGroup):
            causes.extend(cause.exceptions)
    return SourceError(f"Granola est injoignable ({type(exc).__name__})")


def _is_rate_limit(text: str) -> bool:
    return bool(re.search(r"rate.?limit|too many requests", text, re.IGNORECASE))


# --- Analyse des réponses ----------------------------------------------------------------------


def parse_list(text: str) -> tuple[list[MeetingInfo], str | None]:
    """Renvoie les réunions d'une page de search_meetings, et le curseur de la page suivante."""
    pagination = re.search(r"<pagination ([^>]*)/>", text)
    if not pagination or "<meetings_data" not in text:
        raise SourceError("Réponse illisible de Granola (search_meetings)")
    page = _attributes(pagination[1])
    if page.get("completion_status") == "incomplete":
        log.warning("Granola n'a pas pu lister toutes les réunions")

    meetings = []
    for match in _MEETING.finditer(text):
        data = _attributes(match["attributes"])
        try:
            meetings.append(
                MeetingInfo(
                    id=data["id"],
                    title=data.get("title", "").strip(),
                    date=datetime.fromisoformat(data["meeting_at"]),
                    updated_at=_optional_date(data.get("updated_at")),
                    is_empty=data.get("status") == "empty" or _is_pending(data),
                    captured_by_me=data.get("captured_by_me") != "false",
                )
            )
        except (KeyError, ValueError):
            log.warning("Réunion ignorée : entrée illisible dans la liste de Granola")
    if not meetings and page.get("total_count") != "0" and page.get("next_cursor") is None:
        raise SourceError("Réponse illisible de Granola (search_meetings : aucune réunion reconnue)")
    return meetings, page.get("next_cursor") or None


def parse_meetings(text: str) -> FetchResult:
    """Analyse une réponse de get_meetings. Une réunion douteuse devient une erreur, jamais un contenu partiel."""
    result = FetchResult()
    not_found = re.search(r"(?ms)^<not_found>(.*?)</not_found>", text)
    if not_found:
        for meeting_id in re.findall(r"\bnot_\w+", not_found[1]):
            result.errors[meeting_id] = "réunion introuvable ou inaccessible dans Granola"
    if "<meetings_data" not in text and not not_found:
        raise SourceError("Réponse illisible de Granola (get_meetings)")

    for match in _MEETING.finditer(text):
        data = _attributes(match["attributes"])
        try:
            result.meetings[data["id"]] = _parse_meeting(data, match["body"])
        except (KeyError, ValueError) as exc:
            reason = str(exc) if isinstance(exc, _IncompleteMeeting) else "données illisibles"
            result.errors[data["id"]] = f"réponse incomplète de Granola ({reason})"
    # Une réunion ouverte mais jamais refermée signale une réponse tronquée.
    for meeting_id in _MEETING_START.findall(text):
        if meeting_id not in result.meetings:
            result.errors.setdefault(meeting_id, "réponse incomplète de Granola (réponse tronquée)")
    return result


class _IncompleteMeeting(ValueError):
    pass


def _parse_meeting(data: dict[str, str], body: str) -> Meeting:
    if _MEETING_START.search(body):
        raise _IncompleteMeeting("réponse tronquée")
    # Tant que la réunion est en cours, Granola omet le résumé et parfois les notes. Ailleurs, c'est une réponse incomplète.
    required = not _is_pending(data)
    summary_status, summary = _section(body, "summary", required=required)
    notes_status, notes = _section(body, "private_notes", required=required)
    if summary_status not in (None, "empty", "pending"):
        raise _IncompleteMeeting("résumé partiel")
    if notes_status not in (None, "empty", "not_included"):
        raise _IncompleteMeeting("notes privées partielles")
    _, attendees = _section(body, "known_participants", required=False)
    return Meeting(
        id=data["id"],
        title=data["title"].strip(),
        date=datetime.fromisoformat(data["meeting_at"]),
        updated_at=_optional_date(data.get("updated_at")),
        attendees=_split_attendees(attendees),
        private_notes="" if notes_status else notes,
        summary="" if summary_status else summary,
    )


def _section(body: str, name: str, *, required: bool = True) -> tuple[str | None, str]:
    """Renvoie l'attribut `status` et le texte d'une section, sans autre modification que le décodage."""
    match = re.search(rf"(?ms)^<{name}(?P<attributes>[^>]*?)(?:/>|>\n?(?P<text>.*?)\n?</{name}>)", body)
    if not match:
        if required:
            raise _IncompleteMeeting(f"section {name} absente")
        return None, ""
    text = html.unescape(match["text"] or "")
    return _attributes(match["attributes"]).get("status"), text if text.strip() else ""


def _split_attendees(text: str) -> tuple[str, ...]:
    """Sépare « Alice (a@example.com), Bob (b@example.com) » aux virgules hors parenthèses."""
    return tuple(part.strip() for part in re.split(r",\s+(?![^()]*\))", text.strip()) if part.strip())


def _is_pending(data: dict[str, str]) -> bool:
    """Réunion en cours, ou dont le résumé n'est pas encore généré."""
    return data.get("in_progress") == "true" or data.get("summary_status") == "pending"


def _attributes(text: str) -> dict[str, str]:
    return {name: html.unescape(value) for name, value in _ATTRIBUTE.findall(text)}


def _optional_date(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None
