"""Stale islands: new cards under the topics an island cites.

An island keeps its ``question`` while new documents arrive. This module
lists the cards that arrived after the last revision of an island
(``as_of``) under the topics the island cites, so a person or another
tool can write the next revision. It changes no file and calls no
language model.
"""

from collections.abc import Sequence
from dataclasses import dataclass

from csarc_skypiea.cards import SourceCard
from csarc_skypiea.islands import Island, topic_paths
from csarc_skypiea.topics import Topic, TopicTree, topic_ids


@dataclass
class StaleCard:
    """One card that arrived after the last revision of an island.

    Attributes:
        id: The work ID.
        title: The title of the card.
        added: The day the card arrived.
        evidence: The version ID to start a new revision with.
    """

    id: str
    title: str
    added: str
    evidence: str | None


@dataclass
class IslandStaleness:
    """The new cards under the topics of one island.

    Attributes:
        code: The island code.
        title: The island name.
        revision: The number of revisions so far (``r<N>``).
        as_of: The date new cards are compared with.
        topics: The topic IDs the island cites, with their subtopics.
        cards: The new cards, by arrival and then ID.
    """

    code: str
    title: str
    revision: int
    as_of: str
    topics: list[str]
    cards: list[StaleCard]


@dataclass
class StaleList:
    """What ``island stale`` reports: one row per active island."""

    islands: list[IslandStaleness]


def _below(topics: Sequence[Topic], wanted: set[str]) -> set[str]:
    """Return ``wanted`` plus every subtopic of a topic in ``wanted``."""
    found: set[str] = set()

    def walk(items: Sequence[Topic], inside: bool) -> None:
        for topic in items:
            hit = inside or topic.id in wanted
            if hit:
                found.add(topic.id)
            walk(topic.children, hit)

    walk(topics, False)
    return found


def cited_topics(island: Island, tree: TopicTree) -> list[str]:
    """Return the topic IDs the island cites, with their subtopics.

    An island cites the topics of ``tree`` that its cards are assigned to,
    and the topics its own topic paths name by ID.
    """
    known = set(topic_ids(tree.topics))
    wanted = {
        ident
        for source in island.sources
        for ident in tree.assign.get(source.id, ())
        if ident in known
    }
    own = island.topics if island.topics is not None else []
    named = [*topic_paths(own), *(s.topic or "" for s in island.sources)]
    wanted |= {part for path in named for part in path.split("/")} & known
    return sorted(_below(tree.topics, wanted))


def island_staleness(
    island: Island, cards: Sequence[SourceCard], tree: TopicTree | None
) -> IslandStaleness:
    """Return the cards that arrived after the island's last revision.

    A card is new when it is not on the island, it is assigned to a topic
    the island cites (or a subtopic of it), and its ``added`` date is
    later than ``as_of``: the date of the last revision, or the day the
    island was created when it has none.
    """
    as_of = island.as_of or island.created
    topics = [] if tree is None else cited_topics(island, tree)
    on_island = {s.id for s in island.sources}
    new = [
        card
        for card in cards
        if tree is not None
        and card.id not in on_island
        and card.added > as_of
        and set(tree.assign.get(card.id, ())) & set(topics)
    ]
    new.sort(key=lambda c: (c.added, c.id))
    stale = [
        StaleCard(
            c.id,
            c.title,
            c.added,
            next((v.id for v in c.versions_by_priority()), None),
        )
        for c in new
    ]
    return IslandStaleness(
        island.code, island.title, len(island.revisions), as_of, topics, stale
    )


def stale_islands(
    islands: Sequence[Island],
    cards: Sequence[SourceCard],
    tree: TopicTree | None,
    code: str | None = None,
) -> StaleList:
    """Return the staleness of each active island, or of ``code`` if active."""
    rows = [
        island_staleness(island, cards, tree)
        for island in sorted(islands, key=lambda i: i.code)
        if island.status == "active" and code in (None, island.code)
    ]
    return StaleList(rows)
