"""The topic tree of a workspace: ``topics.yaml`` in the notes repository.

The owner of a workspace classifies its source cards in a tree of topics
(decision 3b of the ``research-islands-as-reports`` ADR)::

    uses: team            # optional: read the tree of another workspace
    topics:
      - id: attacks
        name: Attacks
        children:
          - id: injection
            name: Injection
    assign:
      w:some-card: [injection]

``topics`` is the tree this workspace owns. ``assign`` maps card IDs to
topic IDs, from this tree or from the tree named in ``uses``. ``uses``
only reads the other tree: nothing here writes to it, and the
assignments of a workspace stay in its own file. A card with no topic is
unclassified. A workspace without ``topics.yaml`` has no tree, so every
card is unclassified.

This module does not touch the topics of an island (``island.yaml``).
"""

import re
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from csarc_skypiea.cards import write_atomic
from csarc_skypiea.islands import CARD_ID

TOPICS_FILE = "topics.yaml"
# The deepest tree: a top-level topic is level 1.
MAX_DEPTH = 6
_KEYS = ("topics", "assign", "uses")
_TOPIC_KEYS = ("id", "name", "children")

# Returns the tree of the named workspace, or None when it is not known.
UsesResolver = Callable[[str], "TopicTree | None"]


class TopicsError(Exception):
    """``topics.yaml`` cannot be read or is not valid."""

    def __init__(self, message: str, problems: tuple[str, ...] = ()) -> None:
        """Store the message and every problem as ``<file>: <message>``."""
        super().__init__(message)
        self.problems = problems


@dataclass(frozen=True)
class Topic:
    """One topic and its subtopics."""

    id: str
    name: str
    children: tuple[Topic, ...] = ()


@dataclass(frozen=True)
class TopicTree:
    """The content of one ``topics.yaml``.

    Attributes:
        topics: The top-level topics.
        assign: Card ID to topic IDs.
        uses: The workspace whose tree this one reads, or None.
    """

    topics: tuple[Topic, ...] = ()
    assign: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    uses: str | None = None


def topic_ids(topics: tuple[Topic, ...]) -> list[str]:
    """Return every topic ID of a tree, depth first."""
    found: list[str] = []
    for topic in topics:
        found.append(topic.id)
        found.extend(topic_ids(topic.children))
    return found


def load_topics(notes: Path) -> TopicTree | None:
    """Return the tree of the notes repository, or None without a file.

    Raises:
        TopicsError: The file is not valid.
    """
    path = notes / TOPICS_FILE
    if not path.is_file():
        return None
    return parse_topics(path.read_text(encoding="utf-8"))


def parse_topics(text: str) -> TopicTree:
    """Parse ``topics.yaml``: its shape, unique IDs, no cycle, depth.

    Raises:
        TopicsError: The text is not YAML or not a valid tree. The error
            lists every problem found.
    """
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as error:
        raise TopicsError(
            _invalid(), (f"{TOPICS_FILE}: not valid YAML: {error}",)
        ) from None
    reader = _Reader()
    tree = reader.read(data)
    if reader.problems:
        raise TopicsError(_invalid(), tuple(reader.problems))
    return tree


def _invalid() -> str:
    return f"'{TOPICS_FILE}' is not valid. Fix each listed problem."


class _Reader:
    def __init__(self) -> None:
        self.problems: list[str] = []
        self.seen: set[str] = set()

    def add(self, at: str, message: str) -> None:
        self.problems.append(f"{TOPICS_FILE}: {at}: {message}")

    def read(self, data: object) -> TopicTree:
        if data is None:
            return TopicTree()
        if not isinstance(data, dict):
            self.add("(file)", "must be a mapping")
            return TopicTree()
        for key in data:
            if key not in _KEYS:
                self.add(str(key), "is not a known key")
        uses = self._uses(data.get("uses"))
        topics = self._topics(data.get("topics"))
        assign = self._assign(data.get("assign"))
        return TopicTree(topics, assign, uses)

    def _uses(self, value: object) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str) or not value.strip():
            self.add("uses", "must be the name of a workspace")
            return None
        return value

    def _topics(self, value: object) -> tuple[Topic, ...]:
        if value is None:
            return ()
        if not isinstance(value, list):
            self.add("topics", "must be a list")
            return ()
        return self._level(value, "topics", 1, [])

    def _level(
        self, items: list[object], at: str, depth: int, path: list[int]
    ) -> tuple[Topic, ...]:
        if depth > MAX_DEPTH:
            self.add(at, f"is deeper than {MAX_DEPTH} levels")
            return ()
        found: list[Topic] = []
        for index, item in enumerate(items):
            where = f"{at}[{index}]"
            if not isinstance(item, dict):
                self.add(where, "must be a mapping with 'id' and 'name'")
                continue
            if id(item) in path:
                self.add(where, "is a cycle: a topic is its own ancestor")
                continue
            topic = self._topic(item, where, depth, path)
            if topic is not None:
                found.append(topic)
        return tuple(found)

    def _topic(
        self,
        item: dict[object, object],
        where: str,
        depth: int,
        path: list[int],
    ) -> Topic | None:
        for key in item:
            if key not in _TOPIC_KEYS:
                self.add(f"{where}.{key}", "is not a known key")
        ident, name = item.get("id"), item.get("name")
        if not isinstance(ident, str) or not ident.strip():
            self.add(f"{where}.id", "must be non-empty text")
            return None
        if not isinstance(name, str) or not name.strip():
            self.add(f"{where}.name", "must be non-empty text")
            name = ident
        if ident in self.seen:
            self.add(f"{where}.id", f"'{ident}' is used more than once")
        self.seen.add(ident)
        children = item.get("children")
        kids: tuple[Topic, ...] = ()
        if isinstance(children, list):
            kids = self._level(
                children, f"{where}.children", depth + 1, [*path, id(item)]
            )
        elif children is not None:
            self.add(f"{where}.children", "must be a list")
        return Topic(ident, name, kids)

    def _assign(self, value: object) -> dict[str, tuple[str, ...]]:
        if value is None:
            return {}
        if not isinstance(value, dict):
            self.add("assign", "must map card IDs to lists of topic IDs")
            return {}
        found: dict[str, tuple[str, ...]] = {}
        for card, ids in value.items():
            where = f"assign.{card}"
            if not (isinstance(card, str) and CARD_ID.fullmatch(card)):
                self.add(where, "the key must be a card ID like 'w:<code>'")
                continue
            if not (
                isinstance(ids, list)
                and all(isinstance(i, str) and i.strip() for i in ids)
            ):
                self.add(where, "must be a list of topic IDs")
                continue
            found[card] = tuple(dict.fromkeys(ids))
        return found


def resolve_topics(tree: TopicTree, resolver: UsesResolver | None) -> TopicTree:
    """Return the tree to show: the tree of ``uses`` plus this one.

    The tree of ``uses`` is read, never changed: the result is a new tree
    with its topics first and this workspace's topics after them. Only the
    ``assign`` of this workspace is kept; the other workspace's
    assignments are its own. Without a resolver, or when the workspace is
    not known, the result is this tree alone.
    """
    if tree.uses is None or resolver is None:
        return tree
    other = resolver(tree.uses)
    if other is None:
        return tree
    return TopicTree(
        (*other.topics, *tree.topics), dict(tree.assign), tree.uses
    )


def validate_topics(
    tree: TopicTree,
    card_ids: Collection[str],
    resolver: UsesResolver | None = None,
) -> list[str]:
    """Check a parsed tree against the cards and the tree of ``uses``.

    Reports a card in ``assign`` that has no source card, a topic ID that
    is in no tree, and, with a resolver, a ``uses`` workspace that is not
    available and topic IDs that both trees define. Without a resolver the
    ``uses`` tree cannot be read, so IDs that are not in this tree are not
    reported.
    """
    problems: list[str] = []
    own = set(topic_ids(tree.topics))
    known = set(own)
    open_world = False
    if tree.uses is not None:
        other = resolver(tree.uses) if resolver is not None else None
        if other is not None:
            theirs = set(topic_ids(other.topics))
            known |= theirs
            problems.extend(
                f"{TOPICS_FILE}: topics: '{ident}' is also a topic of "
                f"'{tree.uses}'; use another ID"
                for ident in sorted(own & theirs)
            )
        elif resolver is None:
            open_world = True
        else:
            problems.append(
                f"{TOPICS_FILE}: uses: workspace '{tree.uses}' is not available"
            )
            open_world = True
    for card in sorted(tree.assign):
        if card not in card_ids:
            problems.append(
                f"{TOPICS_FILE}: assign.{card}: there is no source card "
                f"'{card}'"
            )
        for ident in tree.assign[card]:
            if ident not in known and not open_world:
                problems.append(
                    f"{TOPICS_FILE}: assign.{card}: '{ident}' is not a "
                    "topic of any tree"
                )
    return problems


@dataclass(frozen=True)
class TopicNode:
    """A topic with the cards assigned to it, for ``topics``."""

    id: str
    name: str
    cards: list[str]
    children: list[TopicNode]


@dataclass(frozen=True)
class TopicsView:
    """What ``topics`` prints.

    Attributes:
        uses: The workspace whose tree is read, or None.
        topics: The tree with each topic's cards.
        unclassified: The cards that are in no topic.
    """

    uses: str | None
    topics: list[TopicNode]
    unclassified: list[str]


def topics_view(
    tree: TopicTree | None, card_ids: Collection[str]
) -> TopicsView:
    """Return the tree with each topic's cards, and the unclassified cards.

    Args:
        tree: The tree to show, after :func:`resolve_topics`; None when
            the workspace has no ``topics.yaml``.
        card_ids: Every source card of the workspace.
    """
    cards = sorted(card_ids)
    if tree is None:
        return TopicsView(None, [], cards)
    by_topic: dict[str, list[str]] = {}
    for card in cards:
        for ident in tree.assign.get(card, ()):
            by_topic.setdefault(ident, []).append(card)
    known = set(topic_ids(tree.topics))

    def node(topic: Topic) -> TopicNode:
        return TopicNode(
            topic.id,
            topic.name,
            by_topic.get(topic.id, []),
            [node(child) for child in topic.children],
        )

    unclassified = [
        card
        for card in cards
        if not any(i in known for i in tree.assign.get(card, ()))
    ]
    return TopicsView(tree.uses, [node(t) for t in tree.topics], unclassified)


def dump_topics(tree: TopicTree) -> str:
    """Return the text of ``topics.yaml`` for ``tree``.

    The keys come in the order ``uses``, ``topics``, ``assign``. YAML
    comments of an earlier file are not kept; :func:`assign_card` and
    :func:`add_topic` do not call this for a file that has comments.
    """

    def node(topic: Topic) -> dict[str, object]:
        data: dict[str, object] = {"id": topic.id, "name": topic.name}
        if topic.children:
            data["children"] = [node(child) for child in topic.children]
        return data

    data: dict[str, object] = {}
    if tree.uses is not None:
        data["uses"] = tree.uses
    data["topics"] = [node(topic) for topic in tree.topics]
    if tree.assign:
        data["assign"] = {card: list(ids) for card, ids in tree.assign.items()}
    return yaml.safe_dump(data, sort_keys=False, allow_unicode=True)


def assign_card(
    notes: Path,
    card: str,
    topics: Sequence[str],
    card_ids: Collection[str],
    resolver: UsesResolver | None = None,
) -> Path | None:
    """Set the topics of ``card`` in ``topics.yaml``; write only if valid.

    An empty ``topics`` removes the assignment. Only the ``assign`` of this
    workspace changes; a tree named in ``uses`` is never written. The
    comments of the file stay: only the lines of ``card`` change.

    Returns:
        The path that was written, or None when nothing changed.

    Raises:
        TopicsError: The file is not valid, or the new assignment is not:
            the card or a topic is unknown. Nothing is written. Also when
            the file has comments and its ``assign`` is written in a style
            that cannot be changed in place.
    """
    tree = load_topics(notes) or TopicTree()
    assign = dict(tree.assign)
    wanted = tuple(dict.fromkeys(topics))
    if wanted:
        assign[card] = wanted
    else:
        assign.pop(card, None)
    if assign == dict(tree.assign):
        return None
    changed = TopicTree(tree.topics, assign, tree.uses)
    problems = validate_topics(changed, card_ids, resolver)
    if problems:
        raise TopicsError(
            f"Card '{card}' was not assigned: the new '{TOPICS_FILE}' would "
            "not be valid. Fix each listed problem.",
            tuple(problems),
        )
    return _store(
        notes,
        changed,
        lambda lines: _edit_assign(lines, card, wanted),
    )


def add_topic(
    notes: Path,
    parent: str | None,
    ident: str,
    name: str,
    card_ids: Collection[str],
    resolver: UsesResolver | None = None,
) -> Path | None:
    """Add topic ``ident`` under ``parent`` (top level if None).

    The comments of the file stay. The tree of ``uses`` is never written,
    so ``parent`` must be a topic of this workspace's own tree.

    Returns:
        The path that was written.

    Raises:
        TopicsError: The new tree would not be valid (an ID in use, no such
            parent, too deep, an empty name), or the file has comments and
            cannot be changed in place. Nothing is written.
    """
    tree = load_topics(notes) or TopicTree()
    ident, name = ident.strip(), name.strip()
    problems: list[str] = []
    if not ident or not name:
        problems.append(f"{TOPICS_FILE}: topics: give an ID and a name")
    if parent is not None and parent not in topic_ids(tree.topics):
        problems.append(
            f"{TOPICS_FILE}: topics: '{parent}' is not a topic of this "
            "workspace's own tree"
        )
    if problems:
        raise TopicsError(
            f"Topic '{ident}' was not added: fix each listed problem.",
            tuple(problems),
        )
    changed = TopicTree(
        _with_child(tree.topics, parent, Topic(ident, name)),
        tree.assign,
        tree.uses,
    )
    try:
        parse_topics(dump_topics(changed))
    except TopicsError as error:
        raise TopicsError(
            f"Topic '{ident}' was not added: the new '{TOPICS_FILE}' would "
            "not be valid. Fix each listed problem.",
            error.problems,
        ) from None
    problems = validate_topics(changed, card_ids, resolver)
    if problems:
        raise TopicsError(
            f"Topic '{ident}' was not added: the new '{TOPICS_FILE}' would "
            "not be valid. Fix each listed problem.",
            tuple(problems),
        )
    return _store(
        notes,
        changed,
        lambda lines: _edit_topics(lines, parent, ident, name),
    )


def _with_child(
    topics: tuple[Topic, ...], parent: str | None, child: Topic
) -> tuple[Topic, ...]:
    if parent is None:
        return (*topics, child)
    return tuple(
        Topic(t.id, t.name, (*t.children, child))
        if t.id == parent
        else Topic(t.id, t.name, _with_child(t.children, parent, child))
        for t in topics
    )


_COMMENT = re.compile(r"(^|\s)#")


def _store(
    notes: Path,
    changed: TopicTree,
    edit: Callable[[list[str]], list[str] | None],
) -> Path:
    """Write ``changed``; keep the comments of the file as they are.

    ``edit`` changes the lines of the old file in place and returns None if
    it cannot. The result is used only if it reads back as ``changed``. A
    file without comments may be dumped anew; one with comments is refused.
    """
    path = notes / TOPICS_FILE
    old = path.read_text(encoding="utf-8") if path.is_file() else ""
    lines = old.splitlines()
    edited = edit(lines) if old.strip() else None
    if edited is not None:
        text = "\n".join(edited) + "\n"
        try:
            if parse_topics(text) == changed:
                return write_atomic(path, text)
        except TopicsError:
            pass
    if any(_COMMENT.search(line) for line in lines):
        raise TopicsError(
            f"'{TOPICS_FILE}' was not changed: it has comments, and this "
            "change cannot be made without losing them. Edit the file by "
            "hand.",
        )
    return write_atomic(path, dump_topics(changed))


def _scalar(value: str) -> str:
    dumped = yaml.safe_dump(
        value, allow_unicode=True, default_flow_style=True, width=10_000
    )
    return dumped.removesuffix("\n...\n").removesuffix("\n")


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _block_end(lines: list[str], start: int, indent: int) -> int:
    """Return the index after the last content line indented past ``indent``."""
    end = start + 1
    for index in range(start + 1, len(lines)):
        stripped = lines[index].strip()
        if not stripped or stripped.startswith("#"):
            continue
        if _indent(lines[index]) <= indent:
            break
        end = index + 1
    return end


def _content_end(lines: list[str], start: int, end: int) -> int:
    """Return ``end`` moved up past trailing blank and comment lines."""
    where = end
    while where > start + 1 and (
        not lines[where - 1].strip()
        or lines[where - 1].lstrip().startswith("#")
    ):
        where -= 1
    return where


def _top_key(lines: list[str], key: str) -> int | None:
    for index, line in enumerate(lines):
        if re.fullmatch(rf"{key}:\s*(#.*)?", line):
            return index
    return None


def _edit_assign(
    lines: list[str], card: str, wanted: tuple[str, ...]
) -> list[str] | None:
    value = "[" + ", ".join(_scalar(i) for i in wanted) + "]"
    start = _top_key(lines, "assign")
    if start is None:
        if not wanted or _top_key_any(lines, "assign"):
            return None
        return [*lines, "assign:", f"  {card}: {value}"]
    end = _block_end(lines, start, 0)
    entry = re.compile(
        rf"(\s+)([\"']?){re.escape(card)}\2:\s*(\[[^\]#]*\])?(\s*)(#.*)?"
    )
    for index in range(start + 1, end):
        found = entry.fullmatch(lines[index])
        if found is None:
            continue
        if found.group(3) is None:
            return None
        if not wanted:
            return [*lines[:index], *lines[index + 1 :]]
        tail = f"{found.group(4)}{found.group(5)}" if found.group(5) else ""
        key = f"{found.group(1)}{found.group(2)}{card}{found.group(2)}"
        return [*lines[:index], f"{key}: {value}{tail}", *lines[index + 1 :]]
    if not wanted:
        return None
    pad = next(
        (
            " " * _indent(line)
            for line in lines[start + 1 : end]
            if line.strip() and not line.strip().startswith("#")
        ),
        "  ",
    )
    where = _content_end(lines, start, end)
    return [*lines[:where], f"{pad}{card}: {value}", *lines[where:]]


def _top_key_any(lines: list[str], key: str) -> bool:
    return any(line.startswith(f"{key}:") for line in lines)


def _edit_topics(
    lines: list[str], parent: str | None, ident: str, name: str
) -> list[str] | None:
    if parent is None:
        start = _top_key(lines, "topics")
        if start is None:
            if _top_key_any(lines, "topics"):
                return None
            return [*lines, "topics:", *_item(2, ident, name)]
        end = _block_end(lines, start, 0)
        dashes = [
            _indent(line)
            for line in lines[start + 1 : end]
            if line.lstrip().startswith("- ")
        ]
        pad = min(dashes) if dashes else 2
        return _insert(lines, start, end, _item(pad, ident, name))
    start = _topic_line(lines, parent)
    if start is None:
        return None
    dash = _indent(lines[start])
    end = _block_end(lines, start, dash)
    key = " " * (dash + 2)
    for index in range(start + 1, end):
        if re.fullmatch(rf"{key}children:\s*(#.*)?", lines[index]):
            kids_end = _block_end(lines, index, dash + 2)
            if kids_end == index + 1:
                return None
            kids = [
                _indent(line)
                for line in lines[index + 1 : kids_end]
                if line.lstrip().startswith("- ")
            ]
            pad = min(kids) if kids else dash + 4
            return _insert(lines, index, kids_end, _item(pad, ident, name))
        if lines[index].startswith(f"{key}children:"):
            return None
    return _insert(
        lines,
        start,
        end,
        [f"{key}children:", *_item(dash + 4, ident, name)],
    )


def _topic_line(lines: list[str], ident: str) -> int | None:
    match = re.compile(rf"(\s*)-\s+id:\s*([\"']?){re.escape(ident)}\2\s*(#.*)?")
    for index, line in enumerate(lines):
        if match.fullmatch(line):
            return index
    return None


def _item(pad: int, ident: str, name: str) -> list[str]:
    space = " " * pad
    return [f"{space}- id: {_scalar(ident)}", f"{space}  name: {_scalar(name)}"]


def _insert(
    lines: list[str], start: int, end: int, new: list[str]
) -> list[str]:
    where = _content_end(lines, start, end)
    return [*lines[:where], *new, *lines[where:]]
