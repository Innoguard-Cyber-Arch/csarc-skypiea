"""The guarded write endpoints of the GUI.

Each endpoint calls the function that the matching CLI command calls, and
the answer holds the same ``--json`` document as that command. A request
names its target workspace in ``workspace``; with several workspaces
mounted, a request without it is refused, and none is guessed.

======================  ==========================================
Endpoint                Same function as
======================  ==========================================
``topic-assign``        :func:`csarc_skypiea.topics.assign_card`
``topic-add``           :func:`csarc_skypiea.topics.add_topic`
``island-revise``       ``island revise``
``island-claim-add``    ``island claim add``
``island-claim-set``    ``island claim set``
``island-claim-retract``  ``island claim retract``
``island-build-on``     ``island build-on``
``island-cite``         ``island cite``
======================  ==========================================

The only files a write can change are ``topics.yaml`` and
``islands/<code>/island.yaml`` of the target notes repository. Before any
write, :func:`confined` refuses a path that is not exactly below the notes
folder: ``..`` and a symbolic link anywhere on the path both escape. A
write is validated in memory first, so an invalid request changes no file.
This module never runs git: the answer lists the changed files, and the
user commits them.
"""

import argparse
import hashlib
import io
from collections.abc import Callable, Mapping, Sequence
from http import HTTPStatus
from pathlib import Path
from typing import Any

from csarc_skypiea.cards import CardRepository
from csarc_skypiea.commands.base import JSON_SCHEMA, Context
from csarc_skypiea.commands.islands import run_report
from csarc_skypiea.gui.data import GuiData
from csarc_skypiea.islands import ISLAND_FILE, ISLANDS_DIR, IslandRepository
from csarc_skypiea.topics import TOPICS_FILE, add_topic, assign_card

Body = Mapping[str, Any]


class WriteError(Exception):
    """A write request that is refused; ``status`` is the HTTP status."""

    def __init__(
        self,
        message: str,
        status: HTTPStatus = HTTPStatus.BAD_REQUEST,
        problems: Sequence[str] = (),
    ) -> None:
        """Store the message, the status, and the listed problems."""
        super().__init__(message)
        self.status = status
        self.problems = tuple(problems)


def confined(root: Path, *parts: str) -> Path:
    """Return ``root/parts`` if it lies exactly below ``root``.

    Raises:
        WriteError: A part is empty, ``.``, ``..``, or holds a separator or
            a NUL, or the path passes a symbolic link: it would not stay in
            the notes folder.
    """
    for part in parts:
        if part in ("", ".", "..") or any(c in part for c in "/\\\0"):
            raise _escape()
    base = root.resolve()
    target = root.joinpath(*parts)
    if target.resolve() != base.joinpath(*parts):
        raise _escape()
    return target


def _escape() -> WriteError:
    return WriteError(
        "Refused: the path leaves the notes repository or passes a "
        "symbolic link. A write changes only files below the workspace "
        "folder.",
        HTTPStatus.FORBIDDEN,
    )


def _check_keys(body: Body, allowed: Sequence[str]) -> None:
    extra = sorted(set(body) - {"workspace", *allowed})
    if extra:
        raise WriteError(
            f"Unknown field '{extra[0]}': this request takes "
            + ", ".join(f"'{name}'" for name in ("workspace", *allowed))
            + "."
        )


def _text(body: Body, key: str, *, required: bool = True) -> str | None:
    value = body.get(key)
    if value is None and not required:
        return None
    if not isinstance(value, str) or not value:
        raise WriteError(f"Field '{key}' is required: give a non-empty text.")
    return value


def _texts(body: Body, key: str) -> list[str]:
    value = body.get(key, [])
    if not isinstance(value, list) or not all(
        isinstance(item, str) for item in value
    ):
        raise WriteError(f"Field '{key}' must be a list of texts.")
    return list(value)


def _target(mounted: Sequence[GuiData], body: Body) -> GuiData:
    names = ", ".join(f"'{d.workspace.name}'" for d in mounted)
    name = body.get("workspace")
    if name is None or name == "":
        if len(mounted) == 1:
            return mounted[0]
        raise WriteError(
            f"Several workspaces are mounted ({names}), and the request "
            "writes: give 'workspace' with one of them. None is guessed."
        )
    for data in mounted:
        if data.workspace.name == name:
            return data
    raise WriteError(f"Workspace '{name}' is not mounted: use one of {names}.")


def _digest(path: Path) -> str | None:
    if not path.is_file():
        return None
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _island_args(
    body: Body, action: str, **fields: object
) -> argparse.Namespace:
    return argparse.Namespace(
        action=action,
        code=_text(body, "code"),
        json=True,
        **fields,
    )


def _revise(body: Body) -> argparse.Namespace:
    _check_keys(body, ("code", "add", "remove"))
    return _island_args(
        body, "revise", add=_texts(body, "add"), remove=_texts(body, "remove")
    )


def _claim(
    body: Body, claim_action: str, keys: Sequence[str]
) -> argparse.Namespace:
    _check_keys(body, ("code", "claim_id", *keys))
    return _island_args(
        body,
        "claim",
        claim_action=claim_action,
        claim_id=_text(body, "claim_id"),
        text=_text(body, "text", required=claim_action == "add"),
        status=body.get("status", "open" if claim_action == "add" else None),
        stance_for=_texts(body, "for"),
        stance_against=_texts(body, "against"),
    )


def _claim_add(body: Body) -> argparse.Namespace:
    return _claim(body, "add", ("text", "status", "for", "against"))


def _claim_set(body: Body) -> argparse.Namespace:
    return _claim(body, "set", ("text", "status", "for", "against"))


def _claim_retract(body: Body) -> argparse.Namespace:
    return _claim(body, "retract", ())


def _build_on(body: Body) -> argparse.Namespace:
    _check_keys(body, ("code", "older"))
    return _island_args(body, "build-on", older=_text(body, "older"))


def _cite(body: Body) -> argparse.Namespace:
    _check_keys(body, ("code", "note"))
    return _island_args(body, "cite", note=_text(body, "note"))


ISLAND_ENDPOINTS: Mapping[str, Callable[[Body], argparse.Namespace]] = {
    "island-revise": _revise,
    "island-claim-add": _claim_add,
    "island-claim-set": _claim_set,
    "island-claim-retract": _claim_retract,
    "island-build-on": _build_on,
    "island-cite": _cite,
}
TOPIC_ENDPOINTS = ("topic-assign", "topic-add")
ENDPOINTS = (*TOPIC_ENDPOINTS, *ISLAND_ENDPOINTS)


def write(
    mounted: Sequence[GuiData], endpoint: str, body: Body
) -> dict[str, Any]:
    """Run one write request and return the answer.

    The answer has ``schema``, ``workspace``, ``files`` (the paths, relative
    to the notes repository, of the files that changed), and ``result``
    (the ``--json`` document of the CLI command, if it has one).

    Raises:
        WriteError: The request is refused; nothing was written.
        IslandError: The island change would not be valid.
        TopicsError: The topic assignment would not be valid.
    """
    if endpoint not in ENDPOINTS:
        raise WriteError("Not found.", HTTPStatus.NOT_FOUND)
    target = _target(mounted, body)
    if endpoint in TOPIC_ENDPOINTS:
        relative = (TOPICS_FILE,)
        run = _topic_runner(endpoint, body)
    else:
        args = ISLAND_ENDPOINTS[endpoint](body)
        relative = (ISLANDS_DIR, args.code, ISLAND_FILE)
        run = _island_runner(args)
    path = confined(target.notes, *relative)
    before = _digest(path)
    result = run(target)
    changed = _digest(path) != before
    return {
        "schema": JSON_SCHEMA,
        "workspace": target.workspace.name,
        "files": ["/".join(relative)] if changed else [],
        "result": result,
    }


def _assign_args(body: Body) -> tuple[str, list[str]]:
    topics = body.get("topics")
    if not isinstance(topics, list) or not all(
        isinstance(item, str) for item in topics
    ):
        raise WriteError("Field 'topics' must be a list of topic IDs.")
    return str(_text(body, "card")), list(topics)


def _island_runner(
    args: argparse.Namespace,
) -> Callable[[GuiData], dict[str, Any] | None]:
    def run(target: GuiData) -> dict[str, Any] | None:
        if args.action == "cite":
            note = str(args.note)
            confined(target.notes, *note.split("/"))
        documents: list[dict[str, Any]] = []
        sink = io.StringIO()
        ctx = Context(
            target.config,
            target.workspace,
            sink,
            sink,
            notes=target.notes,
            documents=documents,
        )
        repository = IslandRepository(target.notes)
        run_report(ctx, repository, repository.load(args.code), args)
        return documents[0] if documents else None

    return run


def _topic_runner(
    endpoint: str, body: Body
) -> Callable[[GuiData], dict[str, Any] | None]:
    if endpoint == "topic-assign":
        _check_keys(body, ("card", "topics"))
        card, topics = _assign_args(body)

        def assign(target: GuiData) -> dict[str, Any] | None:
            assign_card(target.notes, card, topics, _card_ids(target))
            return None

        return assign
    _check_keys(body, ("parent", "id", "name"))
    parent = _text(body, "parent", required=False)
    ident, name = str(_text(body, "id")), str(_text(body, "name"))

    def add(target: GuiData) -> dict[str, Any] | None:
        add_topic(target.notes, parent, ident, name, _card_ids(target))
        return None

    return add


def _card_ids(target: GuiData) -> set[str]:
    return {c.id for c in CardRepository(target.notes).load_all()}
