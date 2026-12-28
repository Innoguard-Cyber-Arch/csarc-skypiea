"""The document actions of the GUI: add, fetch, mark as manual, and scan.

Each action calls the function that the matching CLI command calls, and the
answer holds the ``--json`` document of that command in ``result``. The
answers are built like those of :mod:`csarc_skypiea.gui.write`, and every
request first passes the checks of the server (session cookie, ``Host``,
``Origin``, JSON body) and the target rule of that module.

==========================  =====================================
Endpoint                    Same function as
==========================  =====================================
``document-plan``           (no CLI command: names the hosts)
``document-add``            ``intake``
``document-fetch``          ``fetch`` (``missing``: ``--missing``)
``document-mark-manual``    ``mark-manual``
``document-scan``           ``scan``
``document-take-in``        (no CLI command: takes in a file)
``document-sync``           (no CLI command: fills stores)
``document-job``            (no CLI command: reads a job)
``document-cancel``         (no CLI command: stops a job)
==========================  =====================================

Only ``document-add`` and ``document-fetch`` use the network. They run
only after a request: the page first asks ``document-plan`` for the hosts
that the action will contact and shows them, and the action request must
repeat that list in ``confirm_hosts``. The action then runs in a
background thread and the answer is a job; the page reads the job until it
ends. A job stops at its timeout or when the user cancels it: the next
request that it would send fails. Every request goes through
:class:`~csarc_skypiea.gui.netguard.GuardedHttp`, which refuses loopback,
private, link-local and metadata addresses, also on a redirect.

The only files that an action changes are the source cards below
``sources/`` of the target notes repository, ``audit/intake.jsonl`` (for
``document-take-in`` and ``document-sync``, see :mod:`csarc_skypiea.gui.files`),
and store files, which the answer lists as addresses. ``scan`` reads PDFs
only from a folder below the notes repository. This module never runs git.
"""

import argparse
import hashlib
import io
import secrets
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from http import HTTPStatus
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from csarc_skypiea.cards import (
    MANUAL_REASONS,
    CardError,
    CardRepository,
    SourceCard,
)
from csarc_skypiea.collect import blocked_versions
from csarc_skypiea.commands.base import JSON_SCHEMA, Context, DataclassInstance
from csarc_skypiea.commands.sources import (
    DEFAULT_TLP,
    fetch,
    intake,
    restore,
    run_mark_manual,
    scan,
)
from csarc_skypiea.config import TLP_LABELS
from csarc_skypiea.gui.data import GuiData
from csarc_skypiea.gui.files import sync, take_in
from csarc_skypiea.gui.netguard import (
    GuardedHttp,
    PublicUrllibClient,
    Resolver,
    resolve,
)
from csarc_skypiea.gui.write import (
    WriteError,
    _check_keys,
    _target,
    _text,
    _texts,
    confined,
)
from csarc_skypiea.identifiers import (
    Identifier,
    IdentifierError,
    parse_identifier,
)
from csarc_skypiea.net import HttpClient, NetworkError
from csarc_skypiea.sources import SourceError, arxiv, openalex
from csarc_skypiea.store import ClassificationError, StoreError

Body = Mapping[str, Any]

# Seconds a network action may run before it is asked to stop.
JOB_TIMEOUT = 600.0
NETWORK_ENDPOINTS = ("document-add", "document-fetch")
LOCAL_ENDPOINTS = (
    "document-mark-manual",
    "document-scan",
    "document-take-in",
    "document-sync",
)
JOB_ENDPOINTS = ("document-plan", "document-job", "document-cancel")
ENDPOINTS = (*NETWORK_ENDPOINTS, *LOCAL_ENDPOINTS, *JOB_ENDPOINTS)
SOURCES_DIR = "sources"
ARXIV_HOST = urlsplit(arxiv.API).hostname or ""
OPENALEX_HOST = urlsplit(openalex.API).hostname or ""
RUNNING = ("running", "cancelling")


@dataclass
class Job:
    """One network action that runs in a background thread."""

    id: str
    workspace: str
    action: str
    hosts: list[str]
    state: str = "running"
    result: dict[str, Any] | None = None
    files: list[str] = field(default_factory=list)
    blocked: list[dict[str, str]] = field(default_factory=list)
    error: str | None = None
    cancel: threading.Event = field(default_factory=threading.Event)
    timed_out: bool = False
    thread: threading.Thread | None = None

    def view(self) -> dict[str, Any]:
        """Return the job as the document that the page reads."""
        state = self.state
        if state == "running" and self.cancel.is_set():
            state = "cancelling"
        return {
            "schema": JSON_SCHEMA,
            "workspace": self.workspace,
            "job": self.id,
            "action": self.action,
            "state": state,
            "hosts": list(self.hosts),
            "files": list(self.files),
            "blocked": list(self.blocked),
            "result": self.result,
            "error": self.error,
        }


def _digests(root: Path) -> dict[str, str]:
    folder = root / SOURCES_DIR
    if not folder.is_dir():
        return {}
    return {
        f"{SOURCES_DIR}/{p.relative_to(folder).as_posix()}": hashlib.sha256(
            p.read_bytes()
        ).hexdigest()
        for p in sorted(folder.rglob("*"))
        if p.is_file()
    }


def _changed(before: Mapping[str, str], after: Mapping[str, str]) -> list[str]:
    return sorted(
        name
        for name in {*before, *after}
        if before.get(name) != after.get(name)
    )


def _host(url: str | None) -> str | None:
    return urlsplit(url).hostname if url else None


def _card_hosts(card: SourceCard, *, files: bool) -> set[str]:
    hosts: set[str] = set()
    for version in card.versions:
        if host := _host(version.pdf_url):
            hosts.add(host)
        if files:
            hosts.update(
                host for f in version.files if (host := _host(f.source))
            )
    return hosts


def _identifiers(body: Body) -> list[Identifier]:
    inputs = _texts(body, "inputs")
    if not inputs:
        raise WriteError(
            "Field 'inputs' is required: give at least one DOI, arXiv ID, "
            "or URL."
        )
    try:
        return [parse_identifier(text) for text in inputs]
    except IdentifierError as error:
        raise WriteError(str(error)) from None


def _add_hosts(identifiers: Sequence[Identifier]) -> list[str]:
    hosts: set[str] = set()
    for identifier in identifiers:
        # A URL is stored as it is; only a DOI or an arXiv ID is looked up.
        if identifier.kind != "url":
            hosts.update((OPENALEX_HOST, ARXIV_HOST))
    return sorted(hosts)


def _fetch_cards(
    target: GuiData, wanted: list[str], *, missing: bool
) -> list[SourceCard]:
    cards = CardRepository(target.notes).load_all()
    if wanted:
        known = {c.id: c for c in cards} | {c.short: c for c in cards}
        absent = [w for w in wanted if w not in known]
        if absent:
            names = ", ".join(f"'{w}'" for w in absent)
            raise WriteError(
                f"Cards {names} were not found: no card in 'sources/' has "
                "these IDs."
            )
        return [known[w] for w in wanted]
    status = "downloaded" if missing else "candidate"
    return [c for c in cards if c.status == status]


def _fetch_hosts(
    target: GuiData, wanted: list[str], *, missing: bool
) -> list[str]:
    hosts: set[str] = set()
    for card in _fetch_cards(target, wanted, missing=missing):
        hosts |= _card_hosts(card, files=missing)
    return sorted(hosts)


def _flag(body: Body, key: str) -> bool:
    value = body.get(key, False)
    if not isinstance(value, bool):
        raise WriteError(f"Field '{key}' must be true or false.")
    return value


def _level_tlp(body: Body) -> tuple[str | None, str]:
    level = _text(body, "level", required=False)
    tlp = _text(body, "tlp", required=False) or DEFAULT_TLP
    if tlp not in TLP_LABELS:
        known = ", ".join(f"'{label}'" for label in TLP_LABELS)
        raise WriteError(f"TLP label '{tlp}' is unknown: use one of {known}.")
    return level, tlp


class DocumentService:
    """The state of the document actions of one GUI server: its jobs."""

    def __init__(
        self,
        http: HttpClient | None = None,
        *,
        lookup: Resolver = resolve,
        timeout: float = JOB_TIMEOUT,
    ) -> None:
        """Use ``http`` for requests; the default is the public client.

        ``lookup`` resolves host names for the address checks, and
        ``timeout`` is the seconds that a network action may run.
        """
        self.http = http if http is not None else PublicUrllibClient()
        self.lookup = lookup
        self.timeout = timeout
        self.jobs: dict[str, Job] = {}
        self._lock = threading.Lock()

    def handle(
        self, mounted: Sequence[GuiData], endpoint: str, body: Body
    ) -> dict[str, Any]:
        """Run one document request and return the answer.

        Raises:
            WriteError: The request is refused; nothing was changed.
        """
        target = _target(mounted, body)
        try:
            return self._dispatch(target, endpoint, body)
        except (SourceError, IdentifierError, ClassificationError) as error:
            raise WriteError(str(error)) from None
        except NetworkError as error:
            raise WriteError(str(error), HTTPStatus.BAD_GATEWAY) from None

    def _dispatch(
        self, target: GuiData, endpoint: str, body: Body
    ) -> dict[str, Any]:
        if endpoint == "document-plan":
            return self._plan(target, body)
        if endpoint == "document-job":
            return self._job(target, body).view()
        if endpoint == "document-cancel":
            return self._cancel(target, body)
        if endpoint == "document-mark-manual":
            return self._mark_manual(target, body)
        if endpoint == "document-scan":
            return self._scan(target, body)
        if endpoint in ("document-take-in", "document-sync"):
            return self._files(target, endpoint, body)
        return self._start(target, endpoint, body)

    # Plan: the hosts that an action will contact.

    def _plan(self, target: GuiData, body: Body) -> dict[str, Any]:
        _check_keys(body, ("action", "inputs", "cards", "missing"))
        action = _text(body, "action")
        if action == "add":
            hosts = _add_hosts(_identifiers(body))
        elif action == "fetch":
            hosts = _fetch_hosts(
                target,
                _texts(body, "cards"),
                missing=_flag(body, "missing"),
            )
        else:
            raise WriteError("Field 'action' must be 'add' or 'fetch'.")
        return {
            "schema": JSON_SCHEMA,
            "workspace": target.workspace.name,
            "action": action,
            "hosts": hosts,
        }

    # Jobs.

    def _job(self, target: GuiData, body: Body) -> Job:
        _check_keys(body, ("job",))
        job = self.jobs.get(str(_text(body, "job")))
        if job is None or job.workspace != target.workspace.name:
            raise WriteError("Job not found.", HTTPStatus.NOT_FOUND)
        return job

    def _cancel(self, target: GuiData, body: Body) -> dict[str, Any]:
        job = self._job(target, body)
        job.cancel.set()
        return job.view()

    def _start(
        self, target: GuiData, endpoint: str, body: Body
    ) -> dict[str, Any]:
        work: Callable[[Context], DataclassInstance]
        if endpoint == "document-add":
            _check_keys(body, ("inputs", "level", "tlp", "confirm_hosts"))
            identifiers = _identifiers(body)
            level, tlp = _level_tlp(body)
            hosts = _add_hosts(identifiers)

            def work(ctx: Context) -> DataclassInstance:
                return intake(ctx, identifiers, level, tlp)

        else:
            _check_keys(body, ("cards", "missing", "confirm_hosts"))
            cards = _texts(body, "cards")
            missing = _flag(body, "missing")
            hosts = _fetch_hosts(target, cards, missing=missing)

            def work(ctx: Context) -> DataclassInstance:
                return restore(ctx, cards) if missing else fetch(ctx, cards)

        confirmed = body.get("confirm_hosts")
        if confirmed != hosts:
            raise WriteError(
                "Confirm the hosts first: send 'confirm_hosts' with the "
                "hosts that 'document-plan' listed "
                f"({', '.join(hosts) or 'none'}).",
                HTTPStatus.CONFLICT,
            )
        with self._lock:
            for other in self.jobs.values():
                busy = other.state == "running"
                if busy and other.workspace == target.workspace.name:
                    raise WriteError(
                        "Another network action of this workspace is still "
                        "running: wait for it, or cancel it.",
                        HTTPStatus.CONFLICT,
                    )
            job = Job(
                secrets.token_urlsafe(8),
                target.workspace.name,
                endpoint.removeprefix("document-"),
                hosts,
            )
            self.jobs[job.id] = job
            job.thread = threading.Thread(
                target=self._run, args=(job, target, work), daemon=True
            )
            job.thread.start()
        return job.view()

    def _run(
        self,
        job: Job,
        target: GuiData,
        work: Callable[[Context], DataclassInstance],
    ) -> None:
        timer = threading.Timer(self.timeout, self._expire, args=(job,))
        timer.daemon = True
        timer.start()
        before = _digests(target.notes)
        state = "done"
        try:
            guarded = GuardedHttp(
                self.http, lookup=self.lookup, cancelled=job.cancel.is_set
            )
            documents: list[dict[str, Any]] = []
            ctx = _context(target, io.StringIO(), documents, guarded)
            ctx.json(work(ctx))
            job.result = documents[0]
        except (SourceError, IdentifierError, NetworkError, StoreError) as e:
            job.error = str(e)
            state = "failed"
        except (OSError, ValueError) as error:
            job.error = (
                "The action failed: read the terminal that runs "
                f"'csarc-skypiea gui'. ({type(error).__name__})"
            )
            state = "failed"
        finally:
            timer.cancel()
            job.files = _changed(before, _digests(target.notes))
            job.blocked = _blocked(target, job.files, job.result)
            if job.cancel.is_set():
                state = "timeout" if job.timed_out else "cancelled"
            # The state changes last: a reader that sees an end state sees
            # the result, the files, and the error too.
            job.state = state

    def _expire(self, job: Job) -> None:
        job.timed_out = True
        job.cancel.set()

    # Local actions.

    def _mark_manual(self, target: GuiData, body: Body) -> dict[str, Any]:
        _check_keys(body, ("card", "reason", "note"))
        reason = _text(body, "reason", required=False)
        if reason is not None and reason not in MANUAL_REASONS:
            known = ", ".join(f"'{name}'" for name in MANUAL_REASONS)
            raise WriteError(
                f"Reason '{reason}' is unknown: use one of {known}."
            )
        args = argparse.Namespace(
            card=_text(body, "card"),
            reason=reason,
            note=_text(body, "note", required=False),
        )
        return self._local(target, lambda ctx: run_mark_manual(ctx, args))

    def _files(
        self, target: GuiData, endpoint: str, body: Body
    ) -> dict[str, Any]:
        """Take in or sync a file; a store failure is shown with its reason.

        The message of a store error names the store and what to do, and
        never holds a credential, so the page can show it.
        """
        action = take_in if endpoint == "document-take-in" else sync
        try:
            return action(target, body)
        except ClassificationError:
            raise
        except (StoreError, NetworkError) as error:
            raise WriteError(str(error), HTTPStatus.BAD_GATEWAY) from None

    def _scan(self, target: GuiData, body: Body) -> dict[str, Any]:
        _check_keys(body, ("folder",))
        folder = confined(target.notes, *str(_text(body, "folder")).split("/"))
        return self._local(target, lambda ctx: scan(ctx, folder))

    def _local(
        self,
        target: GuiData,
        work: Callable[[Context], DataclassInstance | int],
    ) -> dict[str, Any]:
        before = _digests(target.notes)
        documents: list[dict[str, Any]] = []
        ctx = _context(target, io.StringIO(), documents, None)
        report = work(ctx)
        result = None
        if report is not None and not isinstance(report, int):
            ctx.json(report)
            result = documents[0]
        files = _changed(before, _digests(target.notes))
        return {
            "schema": JSON_SCHEMA,
            "workspace": target.workspace.name,
            "files": files,
            "blocked": _blocked(target, files, result),
            "result": result,
        }


def _context(
    target: GuiData,
    sink: io.StringIO,
    documents: list[dict[str, Any]],
    http: HttpClient | None,
) -> Context:
    if http is None:
        return Context(
            target.config,
            target.workspace,
            sink,
            sink,
            notes=target.notes,
            documents=documents,
        )
    return Context(
        target.config,
        target.workspace,
        sink,
        sink,
        notes=target.notes,
        http=http,
        documents=documents,
    )


def _blocked(
    target: GuiData, files: Sequence[str], result: Mapping[str, Any] | None
) -> list[dict[str, str]]:
    """List the versions that the site refused, on the cards this touched.

    The refusal is kept in the local state file, not on the card, so the
    cards are found from the changed files and from the result items.
    """
    names = {Path(f).stem for f in files}
    for key in ("cards", "files"):
        for item in (result or {}).get(key) or []:
            for field_name in ("id", "card"):
                if isinstance(item.get(field_name), str):
                    names.add(item[field_name].removeprefix("w:"))
    try:
        cards = CardRepository(target.notes).load_all()
    except CardError:
        return []
    found = []
    for card in cards:
        if card.short not in names:
            continue
        found += [
            {
                "card": card.id,
                "version": v.id,
                "fetch_status": v.fetch_status or "",
            }
            for v in blocked_versions(card)
        ]
    return found
