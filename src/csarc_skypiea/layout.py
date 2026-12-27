"""Lay out the research islands of a workspace as a layout JSON document.

The layout engine computes where everything goes; a front end only draws
the result (see the research-islands-and-local-gui ADR). The engine and the
layout format are designed for this package. The metaphor of a collection
as a town comes from the concept of bibliopolis-open (MIT, copper0722);
no code, format, algorithm, or number of that project is used.

The document has two levels:

- The archipelago: one island per research island, placed so that no two
  islands touch. An island grows with its number of cards. A card that two
  islands share makes a bridge between them.
- One island: the town hall is at the center. Each top-level topic gets a
  road that leaves the town hall, and each subtopic forks from the road of
  its parent. The houses of one topic fill a block of several rows along
  its road, so that a large island stays compact. Cards without a topic
  fill rows inside the ring road around the town hall.

A house is one source card; the rooms of a house are the versions of the
card. The document holds only card and version IDs, island codes, level
names, geometry, and states. It holds no title, question, topic name, or
other text. Topics are numbers: the index in the topic list that
``island show`` prints.

The same input gives a byte-identical document. Numbers are rounded to
three decimals, and lists have a fixed order.

The JSON Schema of the document is ``schemas/layout.schema.json`` in this
package.
"""

import json
import math
import re
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from importlib.resources import files
from pathlib import Path
from typing import Any

from csarc_skypiea.cards import CardRepository, SourceCard, Version
from csarc_skypiea.check import Report, check
from csarc_skypiea.collect import blocked_versions
from csarc_skypiea.config import Workspace
from csarc_skypiea.islands import (
    UNSPECIFIED,
    Island,
    IslandRepository,
    cited_work,
    island_notes,
    topic_paths,
)
from csarc_skypiea.notes import Note, load_notes
from csarc_skypiea.store import ContentStore

SCHEMA = 1
SCHEMA_FILE = "layout.schema.json"
HOUSE_STATES = ("stored", "empty", "queued", "warning")
ROOM_STATES = ("stored", "empty", "queued")

# Sizes in scene units. One unit is the plot of one house.
CELL = 1.0  # distance between neighbor houses and between rows
HOUSE = 0.7  # side of the square footprint of a house
ROAD = 0.5  # width of a road
TOWN_HALL = 2.0  # radius of the town hall
# A house keeps this distance from the center line of its road.
CORRIDOR = 0.75
# The widest angle that one top-level topic gets, so that a block stays
# along its road and does not become a ring around the town hall.
MAX_SECTOR = 2 * math.pi / 3
COAST = 1.0  # land between the outermost house or road and the edge
SKY = 6.0  # open sky between two islands
DIGITS = 3

# Problem lines of check, and the cards they are about.
_CARD_FILE = re.compile(r"sources/([^/]+)\.yaml: ")
_ISLAND_SOURCE = re.compile(r"islands/([^/]+)/island\.yaml: sources\[(\d+)\]")
_SAME_WORK = re.compile(r"'(w:[^']+)' and '(w:[^']+)' may be the same work")

type Point = tuple[float, float]


def schema_text() -> str:
    """Return the layout JSON Schema that ships in this package."""
    return (
        files("csarc_skypiea")
        .joinpath("schemas", SCHEMA_FILE)
        .read_text(encoding="utf-8")
    )


def dump_layout(document: Mapping[str, Any]) -> str:
    """Return the layout document as JSON text with sorted keys."""
    return (
        json.dumps(
            document,
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
            allow_nan=False,
        )
        + "\n"
    )


# Inputs.


def check_marks(
    report: Report, islands: Sequence[Island]
) -> dict[tuple[str, str], int]:
    """Count the ``check`` problems of each card on each island.

    A problem counts for a card when it is about the card file, about two
    cards that may be the same work, or about the entry of the card in
    ``island.yaml``. Problems about notes count for the notes only.

    Returns:
        The number of problems for each ``(island code, card ID)`` pair
        that has at least one.
    """
    by_card: Counter[str] = Counter()
    by_entry: Counter[tuple[str, str]] = Counter()
    codes = {island.code: island for island in islands}
    for line in [*report.errors, *report.warnings]:
        if match := _CARD_FILE.match(line):
            by_card[f"w:{match[1]}"] += 1
        elif match := _ISLAND_SOURCE.match(line):
            island = codes.get(match[1])
            index = int(match[2])
            if island is not None and index < len(island.sources):
                by_entry[island.code, island.sources[index].id] += 1
        elif match := _SAME_WORK.match(line):
            by_card[match[1]] += 1
            by_card[match[2]] += 1
    marks: dict[tuple[str, str], int] = {}
    for island in islands:
        for source in island.sources:
            count = by_card[source.id] + by_entry[island.code, source.id]
            if count:
                marks[island.code, source.id] = count
    return marks


def stored_lookup(stores: Sequence[ContentStore]) -> Callable[[str], bool]:
    """Return a function that tells whether any store has a digest."""
    known: dict[str, bool] = {}

    def stored(digest: str) -> bool:
        if digest not in known:
            known[digest] = any(store.has(digest) for store in stores)
        return known[digest]

    return stored


def workspace_layout(
    root: Path,
    workspace: Workspace,
    stores: Sequence[ContentStore],
    *,
    island: str | None = None,
    include_archived: bool = False,
    max_level: str | None = None,
) -> dict[str, Any]:
    """Read the notes repository at ``root`` and return its layout.

    Args:
        root: The notes repository checkout.
        workspace: The current workspace.
        stores: The stores to look for files in.
        island: Lay out only this island, even if it is archived.
        include_archived: Also lay out archived islands.
        max_level: Leave out cards above this level of the workspace.

    Raises:
        IslandError: ``island`` is not a valid island code, or the island
            is missing or not valid.
    """
    repository = IslandRepository(root)
    cards, card_problems = CardRepository(root).load_valid()
    notes, note_problems = load_notes(root)
    islands, island_problems = repository.load_valid()
    report = check(
        cards,
        notes,
        workspace.classification,
        [],
        store_mode="skip",
        problems=[*card_problems, *note_problems, *island_problems],
        islands=islands,
    )
    if island is not None:
        chosen = [repository.load(island)]
    else:
        chosen = [
            i for i in islands if include_archived or i.status != "archived"
        ]
    return build_layout(
        chosen,
        cards,
        notes,
        workspace=workspace.name,
        levels=workspace.classification,
        stored=stored_lookup(stores),
        marks=check_marks(report, chosen),
        max_level=max_level,
    )


# The document.


def build_layout(
    islands: Sequence[Island],
    cards: Sequence[SourceCard],
    notes: Sequence[Note],
    *,
    workspace: str,
    levels: Sequence[str],
    stored: Callable[[str], bool],
    marks: Mapping[tuple[str, str], int],
    max_level: str | None = None,
) -> dict[str, Any]:
    """Return the layout document of ``islands``.

    Args:
        islands: The islands to lay out.
        cards: The valid source cards of the workspace.
        notes: The notes of the notes repository.
        workspace: The workspace name.
        levels: The workspace levels, lowest first.
        stored: Tells whether a store has the file with a digest.
        marks: The ``check`` problems of each ``(island code, card ID)``.
        max_level: Leave out cards above this level; default: the highest.

    Raises:
        ValueError: ``max_level`` is not a level of the workspace.
    """
    limit = levels[-1] if max_level is None else max_level
    if limit not in levels:
        raise ValueError(
            f"Level '{limit}' is unknown: the workspace levels are "
            f"{', '.join(repr(lv) for lv in levels)}. Use one of these levels."
        )
    by_id = {card.id: card for card in cards}
    laid: list[dict[str, Any]] = []
    for island in sorted(islands, key=lambda i: i.code):
        citing = _citing(island, notes)
        houses = [
            _house(source.id, by_id.get(source.id), citing, levels)
            for source in island.sources
        ]
        houses = [
            h for h in houses if levels.index(h["level"]) <= levels.index(limit)
        ]
        for house in houses:
            _set_state(
                house,
                by_id.get(house["id"]),
                stored,
                marks.get((island.code, house["id"]), 0),
            )
        laid.append(_island(island, houses, levels))
    _place_islands(laid)
    return {
        "schema": SCHEMA,
        "workspace": workspace,
        "max_level": limit,
        "level": _highest([i["level"] for i in laid], levels),
        "sizes": {
            "cell": CELL,
            "house": HOUSE,
            "road": ROAD,
            "town_hall": TOWN_HALL,
        },
        "islands": laid,
        "bridges": _bridges(laid),
    }


def _house(
    card_id: str,
    card: SourceCard | None,
    citing: Counter[str],
    levels: Sequence[str],
) -> dict[str, Any]:
    """Return a house without geometry and state."""
    # A missing card, or a level the workspace does not know, counts as the
    # highest level, like a note without a label.
    level = levels[-1]
    if card is not None and card.classification in levels:
        level = card.classification
    return {
        "id": card_id,
        "level": level,
        "missing": card is None,
        "citing_notes": citing[card_id],
    }


def _citing(island: Island, notes: Sequence[Note]) -> Counter[str]:
    """Count the notes of ``island`` that cite each work."""
    cited = {
        (note.path, cited_work(citation.id))
        for note in island_notes(island, notes)
        for citation in note.citations
    }
    return Counter(work for _, work in cited)


def _set_state(
    house: dict[str, Any],
    card: SourceCard | None,
    stored: Callable[[str], bool],
    warnings: int,
) -> None:
    """Add the files, rooms, queue reason, warnings, and state."""
    rooms: list[dict[str, Any]] = []
    total = in_store = 0
    queue = None
    if card is not None:
        blocked = {v.id for v in blocked_versions(card)}
        for version in card.versions:
            rooms.append(_room(version, version.id in blocked, stored))
            total += len(version.files)
            in_store += sum(1 for f in version.files if stored(f.sha256))
        if card.status == "manual-download":
            queue = card.manual_reason or UNSPECIFIED
    if house["missing"] or warnings:
        state = "warning"
    elif queue is not None:
        state = "queued"
    elif in_store:
        state = "stored"
    else:
        state = "empty"
    house |= {
        "state": state,
        "files": total,
        "stored": in_store,
        "queue": queue,
        "warnings": warnings,
        "rooms": rooms,
    }


def _room(
    version: Version, blocked: bool, stored: Callable[[str], bool]
) -> dict[str, Any]:
    """Return one room: a version and whether its file is stored."""
    if any(stored(f.sha256) for f in version.files):
        return {"id": version.id, "state": "stored", "reason": None}
    if blocked:
        return {
            "id": version.id,
            "state": "queued",
            "reason": version.fetch_status,
        }
    return {"id": version.id, "state": "empty", "reason": None}


def _highest(found: Sequence[str | None], levels: Sequence[str]) -> str | None:
    known = [levels.index(level) for level in found if level is not None]
    return levels[max(known)] if known else None


# One island.


@dataclass
class _Topic:
    """One topic of an island and the cards on its road."""

    index: int
    parent: int | None
    children: list[_Topic] = field(default_factory=list)
    cards: list[str] = field(default_factory=list)
    weight: int = 0


@dataclass
class _Plan:
    """The geometry of one island, relative to its town hall."""

    places: dict[str, tuple[float, float, int | None]] = field(
        default_factory=dict
    )
    roads: list[dict[str, Any]] = field(default_factory=list)
    ring_road: float = 0.0


def island_topics(island: Island) -> list[str]:
    """Return the topic paths of ``island`` in the order of ``island show``.

    A path that the tree lists twice keeps its first place.
    """
    if island.topics is not None:
        return list(dict.fromkeys(topic_paths(island.topics)))
    grown: set[str] = set()
    for source in island.sources:
        if source.topic is None:
            continue
        parts = source.topic.split("/")
        grown |= {"/".join(parts[: n + 1]) for n in range(len(parts))}
    return sorted(grown)


def _island(
    island: Island, houses: list[dict[str, Any]], levels: Sequence[str]
) -> dict[str, Any]:
    """Return one island with its roads and houses, before placement."""
    paths = island_topics(island)
    index = {path: n for n, path in enumerate(paths)}
    on_island = {house["id"] for house in houses}
    topics = [
        _Topic(n, index.get(path.rpartition("/")[0]))
        for n, path in enumerate(paths)
    ]
    for topic in topics:
        if topic.parent is not None:
            topics[topic.parent].children.append(topic)
    unplaced: list[str] = []
    for source in island.sources:
        if source.id not in on_island:
            continue
        # A topic that is not in the tree goes to the ring road; check
        # warns about it.
        where = index.get(source.topic) if source.topic is not None else None
        if where is None:
            unplaced.append(source.id)
        else:
            topics[where].cards.append(source.id)
    roots = [topic for topic in topics if topic.parent is None]
    for root in roots:
        _weigh(root)
    plan = _plan(roots, unplaced)
    for house in houses:
        x, z, topic = plan.places[house["id"]]
        house |= {
            "x": _round(x),
            "z": _round(z),
            "angle": _round(math.atan2(z, x)),
            "topic": topic,
        }
    reach = max(
        [plan.ring_road + ROAD / 2]
        + [
            math.hypot(x, z) + HOUSE / math.sqrt(2)
            for x, z, _ in plan.places.values()
        ]
        + [
            math.hypot(x, z) + ROAD / 2
            for road in plan.roads
            for x, z in road["points"]
        ]
    )
    for road in plan.roads:
        road["points"] = [[_round(x), _round(z)] for x, z in road["points"]]
    return {
        "code": island.code,
        "kind": island.kind,
        "status": island.status,
        "cards": len(houses),
        "level": _highest([h["level"] for h in houses], levels),
        "radius": _round(reach + COAST),
        "ring_road": _round(plan.ring_road),
        "roads": sorted(plan.roads, key=lambda road: road["topic"]),
        "houses": sorted(houses, key=lambda house: house["id"]),
    }


def _weigh(topic: _Topic) -> int:
    """Set the weight of a topic: its cards, its subtopics, and one."""
    topic.weight = len(topic.cards) + 1 + sum(_weigh(c) for c in topic.children)
    return topic.weight


def _row(number: int) -> float:
    """Return the radius of row ``number``; row 0 is the town hall edge."""
    return TOWN_HALL + number * CELL


def _polar(radius: float, angle: float) -> Point:
    return radius * math.cos(angle), radius * math.sin(angle)


def _slots(
    start: float, end: float, radius: float, roads: Sequence[float]
) -> list[float]:
    """Return the house angles of one row between ``start`` and ``end``.

    Neighbor houses are at least one cell apart along the row, and each
    house keeps ``CORRIDOR`` from the center line of every road in
    ``roads``. The angles closest to the first road come first.
    """
    count = math.floor((end - start) * radius / CELL + 1e-9)
    if count < 1:
        return []
    step = (end - start) / count
    angles = []
    for n in range(count):
        angle = start + (n + 0.5) * step
        if all(_off_road(angle, road, radius) for road in roads):
            angles.append(angle)
    if roads:
        first = roads[0]
        angles.sort(key=lambda a: (abs(a - first), a))
    return angles


def _off_road(angle: float, road: float, radius: float) -> bool:
    turn = min(abs(math.remainder(angle - road, 2 * math.pi)), math.pi / 2)
    return radius * math.sin(turn) >= CORRIDOR


def _sector_widths(weights: Sequence[int]) -> list[float]:
    """Share the full circle by weight; no share is wider than MAX_SECTOR."""
    widths = [0.0] * len(weights)
    free = list(range(len(weights)))
    budget = 2 * math.pi
    while free:
        total = sum(weights[n] for n in free)
        wide = [n for n in free if budget * weights[n] / total > MAX_SECTOR]
        if not wide:
            for n in free:
                widths[n] = budget * weights[n] / total
            break
        for n in wide:
            widths[n] = MAX_SECTOR
            budget -= MAX_SECTOR
        free = [n for n in free if n not in wide]
    return widths


def _plan(roots: Sequence[_Topic], unplaced: Sequence[str]) -> _Plan:
    """Place the ring road, the roads, and every house of one island."""
    plan = _Plan()
    widths = _sector_widths([root.weight for root in roots])
    gap = (2 * math.pi - sum(widths)) / len(roots) if roots else 0.0
    sectors: list[tuple[float, float]] = []
    start = -(widths[0] + gap) / 2 if roots else 0.0
    for width in widths:
        begin = start + gap / 2
        sectors.append((begin, begin + width))
        start = begin + width + gap / 2
    mains = [(a + b) / 2 for a, b in sectors]
    # Cards without a topic fill rows inside the ring road; the roads of
    # the top-level topics cross these rows.
    row = 1
    waiting = list(unplaced)
    while waiting:
        radius = _row(row)
        angles = _slots(0.0, 2 * math.pi, radius, mains)
        angles.sort()
        for angle in angles[: len(waiting)]:
            x, z = _polar(radius, angle)
            plan.places[waiting.pop(0)] = (x, z, None)
        row += 1
    plan.ring_road = _row(row)
    for root, (begin, end) in zip(roots, sectors, strict=True):
        middle = (begin + end) / 2
        entry = [_polar(TOWN_HALL, middle)]
        _place_topic(plan, root, begin, end, row + 1, entry)
    return plan


def _place_topic(
    plan: _Plan,
    topic: _Topic,
    begin: float,
    end: float,
    first_row: int,
    entry: list[Point],
) -> None:
    """Place the block of ``topic`` and its subtopics in a sector.

    The houses of the topic fill whole rows of the sector, outward from
    ``first_row``, nearest to the road first. The subtopics share the
    sector beyond the block; their roads fork from the end of this road
    along the next row, which stays free of houses.
    """
    middle = (begin + end) / 2
    row = first_row
    waiting = list(topic.cards)
    last = first_row - 1
    while waiting:
        radius = _row(row)
        for angle in _slots(begin, end, radius, [middle])[: len(waiting)]:
            x, z = _polar(radius, angle)
            plan.places[waiting.pop(0)] = (x, z, topic.index)
            last = row
        row += 1
    if not topic.children:
        reach = _row(max(last, first_row)) + CELL / 2
        plan.roads.append(_road(topic, [*entry, _polar(reach, middle)]))
        return
    fork = last + 1
    fork_radius = _row(fork)
    plan.roads.append(_road(topic, [*entry, _polar(fork_radius, middle)]))
    total = sum(child.weight for child in topic.children)
    start = begin
    for child in topic.children:
        stop = start + (end - begin) * child.weight / total
        _place_topic(
            plan,
            child,
            start,
            stop,
            fork + 1,
            _arc(fork_radius, middle, (start + stop) / 2),
        )
        start = stop


def _arc(radius: float, start: float, end: float) -> list[Point]:
    """Return points along a circle, at most one cell apart."""
    steps = math.ceil(abs(end - start) * radius / CELL)
    if steps == 0:
        return [_polar(radius, start)]
    return [
        _polar(radius, start + (end - start) * n / steps)
        for n in range(steps + 1)
    ]


def _road(topic: _Topic, points: list[Point]) -> dict[str, Any]:
    return {"topic": topic.index, "parent": topic.parent, "points": points}


def _round(value: float) -> float:
    """Round to DIGITS decimals and drop the sign of zero."""
    return round(value, DIGITS) + 0.0


# The archipelago.


def _place_islands(islands: list[dict[str, Any]]) -> None:
    """Set the center of each island so that no two islands touch.

    The first island is at the origin. Each next island takes the first
    free place on circles around the origin, which grow by half of SKY.
    """
    placed: list[tuple[float, float, float]] = []
    for island in islands:
        radius = island["radius"]
        center = _free_place(radius, placed)
        island["center"] = [_round(center[0]), _round(center[1])]
        placed.append((island["center"][0], island["center"][1], radius))


def _free_place(
    radius: float, placed: Sequence[tuple[float, float, float]]
) -> Point:
    if not placed:
        return 0.0, 0.0
    step = SKY / 2
    distance = 0.0
    while True:
        distance += step
        count = max(6, math.ceil(2 * math.pi * distance / step))
        for n in range(count):
            x, z = _polar(distance, 2 * math.pi * n / count)
            if all(
                math.hypot(x - px, z - pz) >= radius + pr + SKY
                for px, pz, pr in placed
            ):
                return x, z


def _bridges(islands: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return one bridge for each pair of islands that share cards."""
    bridges = []
    for n, first in enumerate(islands):
        mine = {house["id"] for house in first["houses"]}
        for second in islands[n + 1 :]:
            shared = sorted(mine & {h["id"] for h in second["houses"]})
            if not shared:
                continue
            (ax, az), (bx, bz) = first["center"], second["center"]
            length = math.hypot(bx - ax, bz - az)
            ux, uz = (bx - ax) / length, (bz - az) / length
            ra, rb = first["radius"], second["radius"]
            bridges.append(
                {
                    "islands": [first["code"], second["code"]],
                    "cards": shared,
                    "from": [_round(ax + ux * ra), _round(az + uz * ra)],
                    "to": [_round(bx - ux * rb), _round(bz - uz * rb)],
                }
            )
    return bridges
