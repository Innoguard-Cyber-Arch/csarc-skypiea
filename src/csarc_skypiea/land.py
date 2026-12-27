"""Lay out the land of a workspace: its source cards as a stable town.

The land is the part of the picture that does not depend on any research
island (decisions 3a and 3b of the ``research-islands-as-reports`` ADR).
Its layout comes from three things only: the order in which the cards
arrived, their level, and the topic each one is in. No coordinate is
stored anywhere, so the same cards and the same ``topics.yaml`` always give
the same document, byte for byte.

The town hall is at the center. The cards that no topic holds fill rows
inside the ring road around it. Outside the ring road, the land is cut
into wedges, one for each top-level topic and one more for the unclassified
cards that do not fit inside the ring road. A topic with subtopics shares
its wedge into equal parts: its own part first, then one part for each
subtopic, in the order of ``topics.yaml``. The size of a wedge never
depends on how many cards it holds, so a card that arrives later takes the
next free place in its wedge and no house that stands there moves. A town
drawn from the first N cards is the same town with fewer houses.

Choosing another ``topics.yaml`` gives another layout, and each file is
stable on its own. The geometry of the roads grows with the cards, but a
road is not a place: no house moves when a road gets longer.

The document is not the island layout of :mod:`csarc_skypiea.layout`: it
has ``"schema": 2`` and ``"kind": "land"``, and its JSON Schema is
``schemas/land.schema.json``. Like that layout, it holds no title or other
text, only card and version IDs, topic IDs, level names, geometry, and
states. The units, the town hall, and the states of the houses are the
ones of the island layout. As there, the ring road and the idea of a town
come from this package's own design; no code, format, algorithm, or number
of bibliopolis-open is used.
"""

import itertools
import math
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from importlib.resources import files
from pathlib import Path
from typing import Any

from csarc_skypiea.cards import CardRepository, SourceCard
from csarc_skypiea.check import Report, check
from csarc_skypiea.config import Workspace
from csarc_skypiea.islands import IslandRepository, cited_work
from csarc_skypiea.layout import (
    _CARD_FILE,
    _SAME_WORK,
    CELL,
    HOUSE,
    ROAD,
    TOWN_HALL,
    _arc,
    _highest,
    _house,
    _off_road,
    _polar,
    _round,
    _row,
    _set_state,
    stored_lookup,
)
from csarc_skypiea.notes import Note, load_notes
from csarc_skypiea.store import ContentStore
from csarc_skypiea.topics import (
    Topic,
    TopicTree,
    UsesResolver,
    load_topics,
    resolve_topics,
)

SCHEMA = 2
KIND = "land"
SCHEMA_FILE = "land.schema.json"
COAST = 1.0  # land between the outermost house or road and the edge
# The rows inside the ring road, for the cards that no topic holds. The
# wedges of the topics start outside the ring road.
RING_ROWS = 10
FIRST_ROW = RING_ROWS + 2


def schema_text() -> str:
    """Return the land JSON Schema that ships in this package."""
    return (
        files("csarc_skypiea")
        .joinpath("schemas", SCHEMA_FILE)
        .read_text(encoding="utf-8")
    )


@dataclass
class _Node:
    """One topic: its place in the tree, its wedge, and its cards."""

    index: int
    topic: Topic
    parent: _Node | None
    children: list[_Node] = field(default_factory=list)
    begin: float = 0.0
    end: float = 0.0
    cards: list[str] = field(default_factory=list)
    reach: float = 0.0

    @property
    def mid(self) -> float:
        """The angle of the road: the middle of the own part."""
        return (self.begin + self.end) / 2


def land_marks(report: Report) -> Counter[str]:
    """Count the ``check`` problems about each card.

    A problem counts for a card when it is about the card file, or about
    two cards that may be the same work. Problems of the entries of
    ``island.yaml`` belong to the islands, not to the land.
    """
    marks: Counter[str] = Counter()
    for line in [*report.errors, *report.warnings]:
        if match := _CARD_FILE.match(line):
            marks[f"w:{match[1]}"] += 1
        elif match := _SAME_WORK.match(line):
            marks[match[1]] += 1
            marks[match[2]] += 1
    return marks


def workspace_land(
    root: Path,
    workspace: Workspace,
    stores: Sequence[ContentStore],
    *,
    max_level: str | None = None,
    upto: int | None = None,
    resolver: UsesResolver | None = None,
) -> dict[str, Any]:
    """Read the notes repository at ``root`` and return its land layout.

    Args:
        root: The notes repository checkout.
        workspace: The current workspace.
        stores: The stores to look for files in.
        max_level: Leave out cards above this level of the workspace.
        upto: Draw only the first ``upto`` cards by arrival.
        resolver: Reads the tree of the ``uses`` workspace; without it only
            this workspace's own tree is drawn.

    Raises:
        TopicsError: ``topics.yaml`` is not valid.
        ValueError: ``max_level`` is not a level of the workspace, or
            ``upto`` is negative.
    """
    tree = load_topics(root)
    cards, card_problems = CardRepository(root).load_valid()
    notes, note_problems = load_notes(root)
    islands, island_problems = IslandRepository(root).load_valid()
    report = check(
        cards,
        notes,
        workspace.classification,
        [],
        store_mode="skip",
        problems=[*card_problems, *note_problems, *island_problems],
        islands=islands,
    )
    return build_land(
        cards,
        notes,
        None if tree is None else resolve_topics(tree, resolver),
        workspace=workspace.name,
        levels=workspace.classification,
        stored=stored_lookup(stores),
        marks=land_marks(report),
        max_level=max_level,
        upto=upto,
    )


def arrival_order(cards: Sequence[SourceCard]) -> list[SourceCard]:
    """Return the cards in the order they arrived: date added, then ID."""
    return sorted(cards, key=lambda card: (card.added, card.id))


def build_land(
    cards: Sequence[SourceCard],
    notes: Sequence[Note],
    tree: TopicTree | None,
    *,
    workspace: str,
    levels: Sequence[str],
    stored: Callable[[str], bool],
    marks: Mapping[str, int],
    max_level: str | None = None,
    upto: int | None = None,
) -> dict[str, Any]:
    """Return the land layout document of ``cards``.

    Args:
        cards: The valid source cards of the workspace.
        notes: The notes of the notes repository.
        tree: The topic tree to show, or None without ``topics.yaml``.
        workspace: The workspace name.
        levels: The workspace levels, lowest first.
        stored: Tells whether a store has the file with a digest.
        marks: The ``check`` problems of each card ID.
        max_level: Leave out cards above this level; default: the highest.
            The houses of the other cards stay where they are.
        upto: Draw only the first ``upto`` cards by arrival; default: all.

    Raises:
        ValueError: ``max_level`` is not a level of the workspace, or
            ``upto`` is negative.
    """
    limit = levels[-1] if max_level is None else max_level
    if limit not in levels:
        raise ValueError(
            f"Level '{limit}' is unknown: the workspace levels are "
            f"{', '.join(repr(lv) for lv in levels)}. Use one of these levels."
        )
    if upto is not None and upto < 0:
        raise ValueError("The number of cards must not be negative.")
    ordered = arrival_order(cards)[:upto]
    nodes = _nodes(tree)
    where = _topic_of(ordered, tree, nodes)
    for card in ordered:
        topic = where[card.id]
        if topic is not None:
            nodes[topic].cards.append(card.id)
    spots = _place(nodes, [c.id for c in ordered if where[c.id] is None])
    citing = _citing(notes)
    houses: list[dict[str, Any]] = []
    for order, card in enumerate(ordered):
        house = _house(card.id, card, citing, levels)
        if levels.index(house["level"]) > levels.index(limit):
            continue
        _set_state(house, card, stored, marks.get(card.id, 0))
        x, z = spots[card.id]
        house |= {
            "order": order,
            "x": _round(x),
            "z": _round(z),
            "angle": _round(math.atan2(z, x)),
            "topic": where[card.id],
        }
        houses.append(house)
    ring = _row(RING_ROWS + 1)
    roads = _roads(nodes)
    reach = max(
        [ring + ROAD / 2]
        + [math.hypot(*spots[c.id]) + HOUSE / math.sqrt(2) for c in ordered]
        + [node.reach + ROAD / 2 for node in nodes]
    )
    return {
        "schema": SCHEMA,
        "kind": KIND,
        "workspace": workspace,
        "max_level": limit,
        "level": _highest([h["level"] for h in houses], levels),
        "sizes": {
            "cell": CELL,
            "house": HOUSE,
            "road": ROAD,
            "town_hall": TOWN_HALL,
        },
        "radius": _round(reach + COAST),
        "ring_road": _round(ring),
        "topics": [
            {
                "id": node.topic.id,
                "parent": None if node.parent is None else node.parent.index,
            }
            for node in nodes
        ],
        "roads": roads,
        "houses": houses,
    }


# The tree and the wedges.


def _nodes(tree: TopicTree | None) -> list[_Node]:
    """Return a node for each topic, depth first, with its wedge set."""
    nodes: list[_Node] = []

    def add(topic: Topic, parent: _Node | None) -> _Node:
        node = _Node(len(nodes), topic, parent)
        nodes.append(node)
        node.children = [add(child, node) for child in topic.children]
        return node

    roots = [add(topic, None) for topic in (tree.topics if tree else ())]
    # One more sector for the cards that no topic holds.
    width = 2 * math.pi / (len(roots) + 1)
    for n, root in enumerate(roots):
        _share(root, n * width, (n + 1) * width)
    return nodes


def _share(node: _Node, begin: float, end: float) -> None:
    """Share a wedge: the own part first, then one part for each child."""
    width = (end - begin) / (1 + len(node.children))
    node.begin, node.end = begin, begin + width
    for n, child in enumerate(node.children, start=1):
        _share(child, begin + n * width, begin + (n + 1) * width)


def _topic_of(
    cards: Sequence[SourceCard],
    tree: TopicTree | None,
    nodes: Sequence[_Node],
) -> dict[str, int | None]:
    """Return the topic of each card: its first topic that is in the tree."""
    index = {node.topic.id: node.index for node in nodes}
    assign = tree.assign if tree is not None else {}
    found: dict[str, int | None] = {}
    for card in cards:
        known = [index[i] for i in assign.get(card.id, ()) if i in index]
        found[card.id] = known[0] if known else None
    return found


def _citing(notes: Sequence[Note]) -> Counter[str]:
    """Count the notes that cite each work."""
    cited = {
        (note.path, cited_work(citation.id))
        for note in notes
        for citation in note.citations
    }
    return Counter(work for _, work in cited)


# Places.


def _band(
    begin: float,
    end: float,
    mid: float,
    rows: Iterator[int],
    avoid: Sequence[float],
) -> Iterator[tuple[float, float]]:
    """Yield the free places of a wedge: ``(radius, angle)``, row by row.

    A row has as many places as fit one cell apart along it. The places
    nearest to ``mid`` come first. A place keeps ``CORRIDOR`` from every
    road angle in ``avoid``.
    """
    for row in rows:
        radius = _row(row)
        count = math.floor((end - begin) * radius / CELL + 1e-9)
        if count < 1:
            continue
        step = (end - begin) / count
        angles = [
            a
            for a in (begin + (n + 0.5) * step for n in range(count))
            if all(_off_road(a, road, radius) for road in avoid)
        ]
        angles.sort(key=lambda a: (abs(a - mid), a))
        for angle in angles:
            yield radius, angle


def _place(
    nodes: Sequence[_Node], unclassified: Sequence[str]
) -> dict[str, tuple[float, float]]:
    """Give every card its place; the cards of a topic take places in order."""
    spots: dict[str, tuple[float, float]] = {}
    roots = [node for node in nodes if node.parent is None]
    mains = [node.mid for node in roots]
    for node in nodes:
        places = _band(
            node.begin,
            node.end,
            node.mid,
            itertools.count(FIRST_ROW),
            [node.mid],
        )
        for card in node.cards:
            radius, angle = next(places)
            spots[card] = _polar(radius, angle)
            node.reach = max(node.reach, radius + CELL / 2)
    # The sector that no topic holds is the last one: the rows inside the
    # ring road, then its own wedge outside it.
    width = 2 * math.pi / (len(roots) + 1)
    begin = len(roots) * width
    inside = _band(
        0.0, 2 * math.pi, math.pi, iter(range(1, RING_ROWS + 1)), mains
    )
    outside = _band(
        begin, begin + width, begin + width / 2, itertools.count(FIRST_ROW), []
    )
    places = itertools.chain(inside, outside)
    for card in unclassified:
        radius, angle = next(places)
        spots[card] = _polar(radius, angle)
    return spots


def _roads(nodes: Sequence[_Node]) -> list[dict[str, Any]]:
    """Return one road for each topic, from its parent road or the hall."""
    fork = _row(FIRST_ROW) - CELL / 2
    roads = []
    for node in nodes:
        reach = max(node.reach, fork + CELL)
        node.reach = reach
        if node.parent is None:
            points = [_polar(TOWN_HALL, node.mid), _polar(reach, node.mid)]
        else:
            points = [
                *_arc(fork, node.parent.mid, node.mid),
                _polar(reach, node.mid),
            ]
        roads.append(
            {
                "topic": node.index,
                "parent": None if node.parent is None else node.parent.index,
                "points": [[_round(x), _round(z)] for x, z in points],
            }
        )
    return roads
