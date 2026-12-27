"""Float the research islands over the land, and replay them by revision.

The land (:mod:`csarc_skypiea.land`) is stable. An island is not: it floats
over the land and takes its place from what it cites (decision 3a of the
``research-islands-as-reports`` ADR). No coordinate is stored anywhere. The
position of an island is derived, at each revision, from

- the houses of the cards it cites, as the center of their positions on
  the land, where a card counts once, plus once for each note of the island
  that cites it, and
- the islands it builds on, each pulling the center towards it with a weight
  of half the weight of the cards, at least one.

The island is as big as the spread of the cards it cites. It floats higher
than every island it builds on, so a new island sits above the old one, and
a bridge joins them.

Evidence is replayed in the order of ``revisions`` of ``island.yaml``. State
0 is the island before any revision: the cards of ``sources``. State ``n``
adds and removes the evidence of revision ``n``. Notes carry no date, so a
note only adds weight to the cards it cites; it never adds a card. A card
that the land no longer has is listed as missing and does not pull; the
island is still drawn.

A small change does not shake the island: when the new center is closer than
``MIN_MOVE`` to the center of the previous revision, the island stays. The
rule runs through the revisions in order, so the position at any revision is
the same whether it is drawn alone or on its way to the latest state.

``as-of`` shows the whole sky at the date of one revision of one island: each
island is drawn at its last revision that is not later than that date, and
an island created later is left out. The land does not change, so a front
end draws the land document once and replaces only the sky.

The document is not the layout of the land or of the islands: it has
``"schema": 3`` and ``"kind": "sky"``, its JSON Schema is
``schemas/sky.schema.json``, and it holds no title or other text. A card is
named by its ID, and the front end finds its house in the land document. The
idea of islands in the sky is this package's own design;
no code, format, algorithm, or number of bibliopolis-open is used.

The same input gives a byte-identical document. Numbers are rounded to three
decimals, and lists have a fixed order.
"""

import math
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path
from typing import Any

from csarc_skypiea.config import Workspace
from csarc_skypiea.islands import (
    Island,
    IslandRepository,
    cited_work,
    island_notes,
)
from csarc_skypiea.land import workspace_land
from csarc_skypiea.layout import CELL, HOUSE, _round
from csarc_skypiea.notes import Note, load_notes
from csarc_skypiea.store import ContentStore

SCHEMA = 3
KIND = "sky"
SCHEMA_FILE = "sky.schema.json"
# The smallest island, and the least that a center moves between revisions.
MIN_RADIUS = 2.0
MIN_MOVE = CELL
# The height of an island with no older island, and the step between layers.
BASE_HEIGHT = 4.0
LAYER = 3.0

type Point = tuple[float, float]
_AS_OF = re.compile(r"(?P<island>[^@\s]+)@(?P<when>[^@\s]+)")
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def schema_text() -> str:
    """Return the sky JSON Schema that ships in this package."""
    return (
        files("csarc_skypiea")
        .joinpath("schemas", SCHEMA_FILE)
        .read_text(encoding="utf-8")
    )


@dataclass(frozen=True)
class AsOf:
    """The revision to look back at.

    Attributes:
        island: The island code.
        revision: The state number: 0 before any revision, ``n`` after
            the ``n``-th revision.
        date: The date of that state.
    """

    island: str
    revision: int
    date: str


def states(island: Island) -> list[str]:
    """Return the date of each state of ``island``: creation, then revisions."""
    return [island.created, *(r.date for r in island.revisions)]


def parse_as_of(text: str, islands: Sequence[Island]) -> AsOf:
    """Read ``<island>@<revision>``.

    The revision is a number (``0`` is the island before any revision) or a
    date, which means the last revision of that island on or before it.

    Raises:
        ValueError: The text is not of this form, the island does not exist,
            or the island has no such revision.
    """
    match = _AS_OF.fullmatch(text)
    if match is None:
        raise ValueError(
            f"'--as-of {text}' is not valid. Use '<island>@<revision>', for "
            "example 'prompt-injection@2' or 'prompt-injection@2026-12-20'."
        )
    code, when = match["island"], match["when"]
    island = next((i for i in islands if i.code == code), None)
    if island is None:
        raise ValueError(
            f"Island '{code}' was not found. Use the code of an island that "
            "exists."
        )
    dates = states(island)
    if when.isdigit():
        number = int(when)
        if number >= len(dates):
            raise ValueError(
                f"Island '{code}' has {len(dates) - 1} revisions, so "
                f"revision {number} does not exist. Use 0 to "
                f"{len(dates) - 1}."
            )
        return AsOf(code, number, dates[number])
    if not _DATE.fullmatch(when):
        raise ValueError(
            f"Revision '{when}' is not valid. Use a revision number or a "
            "date like 2026-12-20."
        )
    number = _state_at(dates, when)
    if number is None:
        raise ValueError(
            f"Island '{code}' did not exist on {when}: it was created on "
            f"{dates[0]}. Use a later date."
        )
    return AsOf(code, number, dates[number])


def _state_at(dates: Sequence[str], when: str) -> int | None:
    """Return the last state that is not later than ``when``, or None."""
    found = [n for n, d in enumerate(dates) if d <= when]
    return found[-1] if found else None


class _Sky:
    """The derivation of positions; keeps what it has worked out."""

    def __init__(
        self,
        islands: Sequence[Island],
        notes: Sequence[Note],
        land: Mapping[str, Point],
    ) -> None:
        self.islands = {island.code: island for island in islands}
        self.land = land
        self.dates = {code: states(i) for code, i in self.islands.items()}
        self.citing = {
            code: _note_weights(island, notes)
            for code, island in self.islands.items()
        }
        self.note_count = {
            code: len(island_notes(island, notes))
            for code, island in self.islands.items()
        }
        self.memo: dict[tuple[str, int], dict[str, Any]] = {}

    def cards(self, code: str, state: int) -> list[str]:
        """Return the cards cited at ``state``, in order of first citation."""
        island = self.islands[code]
        cited = dict.fromkeys(s.id for s in island.sources)
        for revision in island.revisions[:state]:
            for item in revision.added:
                cited[cited_work(item.id)] = None
            for item in revision.removed:
                cited.pop(cited_work(item.id), None)
        return list(cited)

    def state_at(self, code: str, when: str) -> int | None:
        """Return the state of ``code`` on ``when``, or None if too early."""
        return _state_at(self.dates[code], when)

    def draw(
        self, code: str, state: int, stack: tuple[str, ...] = ()
    ) -> dict[str, Any]:
        """Return the island at ``state``, with the island floating over it."""
        key = (code, state)
        if key in self.memo:
            return self.memo[key]
        island = self.islands[code]
        when = self.dates[code][state]
        weights = self.citing[code]
        cards = []
        pulls: list[tuple[float, Point]] = []
        placed: list[Point] = []
        for card in sorted(self.cards(code, state)):
            weight = 1 + weights[card]
            found = self.land.get(card)
            cards.append(
                {"id": card, "weight": weight, "missing": found is None}
            )
            if found is not None:
                pulls.append((float(weight), found))
                placed.append(found)
        base = sum(w for w, _ in pulls)
        older: list[dict[str, Any]] = []
        for parent in island.builds_on:
            if parent not in self.islands or parent in (*stack, code):
                continue
            at = self.state_at(parent, when)
            if at is not None:
                older.append(self.draw(parent, at, (*stack, code)))
        for other in older:
            pulls.append((max(1.0, base / 2), tuple(other["center"])))
        center = _mean(pulls)
        if state > 0 and center is not None:
            before = self.draw(code, state - 1, stack)
            if (
                before["anchored"]
                and math.dist(center, tuple(before["center"])) < MIN_MOVE
            ):
                center = tuple(before["center"])
        spread = _spread(center, placed)
        height = BASE_HEIGHT + LAYER * max(
            (o["layer"] + 1 for o in older), default=0
        )
        drawn = {
            "code": code,
            "kind": island.kind,
            "status": island.status,
            "revision": state,
            "revisions": len(island.revisions),
            "date": when,
            "anchored": center is not None,
            "center": [_round(c) for c in center or (0.0, 0.0)],
            "radius": _round(max(MIN_RADIUS, spread + HOUSE)),
            "height": _round(height),
            "layer": max((o["layer"] + 1 for o in older), default=0),
            "builds_on": [o["code"] for o in older],
            "notes": self.note_count[code],
            "cards": cards,
        }
        self.memo[key] = drawn
        return drawn


def _note_weights(island: Island, notes: Sequence[Note]) -> Counter[str]:
    """Count the notes of ``island`` that cite each work."""
    cited = {
        (note.path, cited_work(citation.id))
        for note in island_notes(island, notes)
        for citation in note.citations
    }
    return Counter(work for _, work in cited)


def _mean(pulls: Sequence[tuple[float, Point]]) -> Point | None:
    """Return the weighted center of ``pulls``, or None when there is none."""
    total = sum(w for w, _ in pulls)
    if not pulls or total <= 0:
        return None
    return (
        sum(w * p[0] for w, p in pulls) / total,
        sum(w * p[1] for w, p in pulls) / total,
    )


def _spread(center: Point | None, points: Sequence[Point]) -> float:
    """Return the distance from ``center`` to the farthest of ``points``."""
    if center is None or not points:
        return 0.0
    return max(math.dist(center, p) for p in points)


def workspace_sky(
    root: Path,
    workspace: Workspace,
    stores: Sequence[ContentStore],
    *,
    as_of: str | None = None,
    island: str | None = None,
) -> dict[str, Any]:
    """Read the notes repository at ``root`` and return its sky layout.

    Args:
        root: The notes repository checkout.
        workspace: The current workspace.
        stores: The stores to look for files in.
        as_of: ``<island>@<revision>``; see :func:`parse_as_of`.
        island: Draw only this island, and the islands it builds on.

    Raises:
        TopicsError: ``topics.yaml`` is not valid.
        ValueError: ``as_of`` is not valid, or ``island`` does not exist.
    """
    islands, _ = IslandRepository(root).load_valid()
    notes, _ = load_notes(root)
    when = None if as_of is None else parse_as_of(as_of, islands)
    land = workspace_land(root, workspace, stores)
    places = {h["id"]: (h["x"], h["z"]) for h in land["houses"]}
    document = build_sky(
        islands, notes, places, workspace=workspace.name, as_of=when
    )
    if island is not None:
        document = _only(document, island)
    return document


def _only(document: dict[str, Any], code: str) -> dict[str, Any]:
    """Keep one island and the islands it builds on, directly or not."""
    drawn = {d["code"]: d for d in document["islands"]}
    if code not in drawn:
        raise ValueError(
            f"Island '{code}' was not found, or did not exist at that "
            "revision. Use the code of an island that exists."
        )
    keep: set[str] = set()
    todo = [code]
    while todo:
        current = todo.pop()
        if current not in keep and current in drawn:
            keep.add(current)
            todo.extend(drawn[current]["builds_on"])
    return {
        **document,
        "islands": [d for d in document["islands"] if d["code"] in keep],
        "bridges": [
            b
            for b in document["bridges"]
            if b["newer"] in keep and b["older"] in keep
        ],
    }


def build_sky(
    islands: Sequence[Island],
    notes: Sequence[Note],
    land: Mapping[str, Point],
    *,
    workspace: str,
    as_of: AsOf | None = None,
) -> dict[str, Any]:
    """Return the sky document of ``islands`` over the land.

    Args:
        islands: The islands to draw.
        notes: The notes of the notes repository.
        land: The place ``(x, z)`` of each card on the land, from the
            land layout. A cited card that is not here is listed as missing.
        workspace: The workspace name.
        as_of: Look back at this revision of one island. Every island is
            drawn at the state it had on that date; None draws the latest.
    """
    sky = _Sky(islands, notes, land)
    drawn: list[dict[str, Any]] = []
    for code in sorted(sky.islands):
        if as_of is None:
            state: int | None = len(sky.dates[code]) - 1
        else:
            state = sky.state_at(code, as_of.date)
        if state is not None:
            drawn.append(sky.draw(code, state))
    by_code = {d["code"]: d for d in drawn}
    return {
        "schema": SCHEMA,
        "kind": KIND,
        "workspace": workspace,
        "as_of": None
        if as_of is None
        else {
            "island": as_of.island,
            "revision": as_of.revision,
            "date": as_of.date,
        },
        "islands": [
            {k: v for k, v in d.items() if k != "layer"} for d in drawn
        ],
        "bridges": _bridges(drawn, by_code),
    }


def _bridges(
    drawn: Sequence[dict[str, Any]], by_code: Mapping[str, dict[str, Any]]
) -> list[dict[str, Any]]:
    """Return one bridge from each island to each island it builds on."""
    bridges = []
    for newer in drawn:
        for code in newer["builds_on"]:
            older = by_code.get(code)
            if older is None:
                continue
            (ax, az), (bx, bz) = newer["center"], older["center"]
            length = math.hypot(bx - ax, bz - az)
            ux, uz = (
                ((bx - ax) / length, (bz - az) / length)
                if length
                else (0.0, 0.0)
            )
            bridges.append(
                {
                    "newer": newer["code"],
                    "older": older["code"],
                    "from": [
                        _round(ax + ux * newer["radius"]),
                        _round(az + uz * newer["radius"]),
                    ],
                    "to": [
                        _round(bx - ux * older["radius"]),
                        _round(bz - uz * older["radius"]),
                    ],
                }
            )
    return bridges
