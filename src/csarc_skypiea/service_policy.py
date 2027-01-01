"""Who may see what in the login service: roles, ceilings, one rule.

This is the third step of the second milestone of the
``hosted-service-and-public-demo`` ADR (Issue #225); the threat model is
``docs/threat-models/hosted-service.md`` (T3, T4, T5, T7). It holds no
endpoint and verifies no credential; the endpoints that come later ask
:func:`visible` and nothing else, so one rule decides every response.

- A user is plain data: a name, the roles it holds, and what those roles
  grant. A role grants a ceiling level on a workspace. Nothing granted
  means nothing visible (default deny).
- The roster is read through :class:`RosterSource`, so the file can later be
  replaced by another source. :class:`Roster` asks the source again once the
  last read is older than the cache limit (at most 60 seconds). A source
  that cannot be read denies everything; the last result is not reused.
- The service computes the level of a note or an island itself, from the
  cards the item cites. A label the item gives itself can only raise the
  level, never lower it. An item that cites a card the user may not see is
  hidden as a whole, not shown with a part masked.
- A level that is not a level of the workspace, and a missing level, count
  as the highest level of that workspace.
- The organization sets one ceiling per role (:data:`DEFAULT_CEILINGS`).
  The roster may grant that much or less on a workspace, never more; a
  roster that tries is refused as a whole. A role without a default gets
  nothing.
- The ``personal`` level is visible to nobody. An item that depends on
  anything ``personal`` is ``personal`` too, whatever else it depends on.
"""

import threading
import time
import tomllib
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Protocol

from csarc_skypiea.cards import SourceCard
from csarc_skypiea.config import Config
from csarc_skypiea.islands import (
    Island,
    cited_work,
    island_notes,
    resolve_conclusion,
)
from csarc_skypiea.notes import Note

MAX_CACHE_SECONDS = 60.0

# The level names the organization's ceilings are written in, lowest first.
ORGANIZATION_LEVELS = ("public", "personal", "private", "secret")
PERSONAL = "personal"
# The highest level each role may be granted on any workspace.
DEFAULT_CEILINGS: Mapping[str, str] = MappingProxyType(
    {
        "admins": "secret",
        "developers": "private",
        "testers": "public",
        "users": "public",
    }
)

KIND_CARD = "card"
KIND_NOTE = "note"
KIND_ISLAND = "island"


class RosterError(Exception):
    """The roster cannot be read or has the wrong shape."""


@dataclass(frozen=True)
class Ceiling:
    """The highest level a user may see in one workspace.

    Attributes:
        levels: The ordered levels of the workspace, lowest first.
        level: The ceiling; one of ``levels``.
        excluded: Levels never allowed, wherever the workspace orders them.
    """

    levels: tuple[str, ...]
    level: str
    excluded: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        """Reject a ceiling that is not a level of the workspace."""
        if self.level not in self.levels:
            raise ValueError(
                f"Ceiling '{self.level}' is not a level of the workspace. "
                "Use one of its levels."
            )

    def allows(self, level: str) -> bool:
        """Return whether ``level`` is at or below the ceiling.

        A level the workspace does not have, an excluded level and
        ``personal`` are never allowed.
        """
        if level == PERSONAL or level in self.excluded:
            return False
        if level not in self.levels:
            return False
        return self.levels.index(level) <= self.levels.index(self.level)


@dataclass(frozen=True)
class User:
    """A signed-in user as plain data.

    Attributes:
        name: The name the roster knows the user by.
        roles: The roles the roster gives the user, as written.
        grants: The ceiling per workspace that those roles add up to.
    """

    name: str
    roles: tuple[str, ...]
    grants: Mapping[str, Ceiling] = field(default_factory=dict)


@dataclass(frozen=True)
class Item:
    """One card, note or island and the level the service computed for it.

    Attributes:
        kind: ``card``, ``note`` or ``island``.
        id: The work ID, the note path or the island code.
        workspace: The workspace the item belongs to.
        level: The effective level; always a level of the workspace.
    """

    kind: str
    id: str
    workspace: str
    level: str


def visible(user: User, item: Item) -> bool:
    """Return whether ``user`` may see ``item``.

    This is the only place that decides it. The answer is no unless the
    user holds a ceiling on the item's workspace and the item's level is at
    or below it.
    """
    ceiling = user.grants.get(item.workspace)
    return ceiling is not None and ceiling.allows(item.level)


# The level of an item.


def _rank(levels: Sequence[str], label: str | None) -> int:
    """Return the position of ``label``; unknown and missing are the top.

    ``personal`` ranks above the top, so that whatever depends on it stays
    ``personal`` and is hidden.
    """
    if label == PERSONAL:
        return len(levels)
    if label is not None and label in levels:
        return levels.index(label)
    return len(levels) - 1


def effective_level(levels: Sequence[str], labels: Iterable[str | None]) -> str:
    """Return the highest of ``labels``; the top level when there is none."""
    ranks = [_rank(levels, label) for label in labels]
    return _level(levels, max(ranks)) if ranks else levels[-1]


def _level(levels: Sequence[str], rank: int) -> str:
    """Return the level name of a rank that :func:`_rank` gave."""
    return PERSONAL if rank == len(levels) else levels[rank]


@dataclass(frozen=True)
class Content:
    """The cards, notes and islands of one workspace."""

    cards: Sequence[SourceCard] = ()
    notes: Sequence[Note] = ()
    islands: Sequence[Island] = ()


def items(
    workspace: str, levels: Sequence[str], content: Content
) -> list[Item]:
    """Return every item of ``content`` with its computed level.

    Args:
        workspace: The workspace name.
        levels: The ordered levels of the workspace.
        content: What the workspace holds.

    Raises:
        ValueError: ``levels`` is empty.
    """
    if not levels:
        raise ValueError("A workspace needs at least one level.")
    levels = tuple(levels)
    cards = _card_labels(content.cards)
    notes = _note_labels(content.notes, cards)
    ranks = _island_ranks(levels, content, cards, notes)
    result = [
        Item(KIND_CARD, card, workspace, effective_level(levels, labels))
        for card, labels in cards.items()
    ]
    result += [
        Item(KIND_NOTE, path, workspace, effective_level(levels, labels))
        for path, labels in notes.items()
    ]
    result += [
        Item(KIND_ISLAND, code, workspace, _level(levels, rank))
        for code, rank in ranks.items()
    ]
    return result


def _card_labels(cards: Sequence[SourceCard]) -> dict[str, list[str | None]]:
    """Return the labels of each card ID; a repeated ID keeps all of them."""
    labels: dict[str, list[str | None]] = defaultdict(list)
    for card in cards:
        labels[card.id].append(card.classification or None)
    return dict(labels)


def _cited(
    ids: Iterable[str], cards: Mapping[str, list[str | None]]
) -> list[str | None]:
    """Return the labels of the cards ``ids`` cite.

    A card that does not exist adds ``None``, which counts as the top.
    """
    labels: list[str | None] = []
    for cited in ids:
        labels += cards.get(cited_work(cited), [None])
    return labels


def _note_labels(
    notes: Sequence[Note], cards: Mapping[str, list[str | None]]
) -> dict[str, list[str | None]]:
    """Return the labels that decide each note.

    The label the note gives itself counts, so it can only raise the level;
    the cards it cites count too, so it cannot lower it.
    """
    labels: dict[str, list[str | None]] = defaultdict(list)
    for note in notes:
        labels[note.path].append(note.classification or None)
        if note.damaged:
            # What was not read may name a personal source: hide it whole.
            labels[note.path].append(PERSONAL)
        labels[note.path] += _cited((c.id for c in note.citations), cards)
    return dict(labels)


def _island_cites(island: Island) -> list[str]:
    ids = [s.id for s in island.sources]
    ids += [e.id for c in island.claims for e in c.evidence]
    for revision in island.revisions:
        ids += [e.id for e in (*revision.added, *revision.removed)]
    return ids


def _island_ranks(
    levels: tuple[str, ...],
    content: Content,
    cards: Mapping[str, list[str | None]],
    notes: Mapping[str, list[str | None]],
) -> dict[str, int]:
    """Return the rank of each island code.

    An island is as high as the cards it cites, the notes it lists, its
    conclusion and the islands it builds on. A listed note or a built-on
    island that does not exist, and a cycle of islands, count as the top.
    """
    top = len(levels) - 1
    by_code = {i.code: i for i in content.islands}
    known = set(notes)
    memo: dict[str, int] = {}

    def rank_of(code: str, path: tuple[str, ...]) -> int:
        if code in memo:
            return memo[code]
        island = by_code.get(code)
        if island is None or code in path:
            return top
        labels = _cited(_island_cites(island), cards)
        listed = [n.path for n in island_notes(island, content.notes)]
        listed += [p for p in island.notes if p not in known]
        if island.conclusion is not None:
            found = resolve_conclusion(island, known)
            # A conclusion that is no note is unknown, so it counts as top.
            listed.append(found[0] if found else island.conclusion)
        for note in listed:
            labels += notes.get(note, [None])
        ranks = [_rank(levels, label) for label in labels]
        for older in island.builds_on:
            ranks.append(rank_of(older, (*path, code)))
        memo[code] = max(ranks, default=top)
        return memo[code]

    return {code: rank_of(code, ()) for code in by_code}


# The organization's ceilings.


def _organization_rank(level: str) -> int | None:
    if level not in ORGANIZATION_LEVELS:
        return None
    return ORGANIZATION_LEVELS.index(level)


def _highest_grant(levels: Sequence[str], default: str) -> int:
    """Return the highest position of ``levels`` a role may be granted.

    That is the position of the highest level of the workspace that is known
    to be at or below ``default``; -1 when the workspace has none.
    """
    limit = ORGANIZATION_LEVELS.index(default)
    allowed = [
        position
        for position, level in enumerate(levels)
        if (rank := _organization_rank(level)) is not None and rank <= limit
    ]
    return max(allowed, default=-1)


def _above(default: str) -> frozenset[str]:
    """Return the organization levels above ``default``."""
    return frozenset(
        ORGANIZATION_LEVELS[ORGANIZATION_LEVELS.index(default) + 1 :]
    )


# The roster.


@dataclass(frozen=True)
class RosterData:
    """What a roster source returns: roles, their grants, and the users.

    Attributes:
        roles: For each role, the level it grants on each workspace.
        users: For each user name, the roles it holds.
    """

    roles: Mapping[str, Mapping[str, str]]
    users: Mapping[str, tuple[str, ...]]


class RosterSource(Protocol):
    """Where the roster comes from; it can be replaced later."""

    def read(self) -> RosterData:
        """Return the roster as it is now.

        Raises:
            RosterError: The roster cannot be read or is malformed.
        """
        ...


class FileRoster:
    """A roster in a TOML file.

    The file has ``[roles.<role>]`` tables, each key a workspace name and
    each value the level that role grants there, and ``[users.<name>]``
    tables with a ``roles`` list.
    """

    def __init__(self, path: Path) -> None:
        """Remember ``path``; the file is read by :meth:`read`."""
        self.path = path

    def read(self) -> RosterData:
        """Read and check the file.

        Raises:
            RosterError: The file cannot be read, is not TOML, or has
                keys or values of the wrong kind. The message names the
                file and the key; it never repeats a value.
        """
        try:
            with self.path.open("rb") as handle:
                raw = tomllib.load(handle)
        except OSError as error:
            raise RosterError(
                f"Cannot read the roster '{self.path}': {error.strerror}. "
                "Fix the file; until then nobody may see anything."
            ) from error
        except ValueError as error:
            raise RosterError(
                f"The roster '{self.path}' is not valid TOML: {error}. "
                "Fix the file; until then nobody may see anything."
            ) from error
        return self._check(raw)

    def _check(self, raw: Mapping[str, object]) -> RosterData:
        for key in raw:
            if key not in ("roles", "users"):
                raise self._bad(key, "only 'roles' and 'users' are allowed")
        return RosterData(
            self._roles(raw.get("roles", {})),
            self._users(raw.get("users", {})),
        )

    def _bad(self, where: str, rule: str) -> RosterError:
        return RosterError(
            f"The roster '{self.path}' is wrong at '{where}': {rule}. "
            "Fix the file; until then nobody may see anything."
        )

    def _table(self, value: object, where: str) -> dict[str, object]:
        if isinstance(value, dict):
            return value
        raise self._bad(where, "must be a table")

    def _roles(self, raw: object) -> dict[str, dict[str, str]]:
        roles: dict[str, dict[str, str]] = {}
        for role, grants in self._table(raw, "roles").items():
            where = f"roles.{role}"
            roles[role] = {}
            for workspace, level in self._table(grants, where).items():
                if not isinstance(level, str) or not level:
                    raise self._bad(
                        f"{where}.{workspace}", "must be a level name"
                    )
                roles[role][workspace] = level
        return roles

    def _users(self, raw: object) -> dict[str, tuple[str, ...]]:
        users: dict[str, tuple[str, ...]] = {}
        for name, entry in self._table(raw, "users").items():
            where = f"users.{name}"
            table = self._table(entry, where)
            for key in table:
                if key != "roles":
                    raise self._bad(f"{where}.{key}", "only 'roles' is allowed")
            held = table.get("roles", [])
            if not isinstance(held, list) or not all(
                isinstance(r, str) and r for r in held
            ):
                raise self._bad(
                    f"{where}.roles", "must be a list of role names"
                )
            users[name] = tuple(held)
        return users


class Roster:
    """The roster, asked at most once in the cache limit.

    Every request asks :meth:`user`; the source is read again once the last
    read is as old as the limit. A failed read clears what was kept and
    raises, so a stale answer is never used to allow anything.
    """

    def __init__(
        self,
        source: RosterSource,
        levels: Mapping[str, Sequence[str]],
        *,
        cache_seconds: float = MAX_CACHE_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Bind a source and the levels of each workspace.

        Args:
            source: Where the roster is read from.
            levels: The ordered levels of each workspace by name.
            cache_seconds: How long one read may be reused, 0 to 60.
            clock: A monotonic clock in seconds.

        Raises:
            ValueError: ``cache_seconds`` is not from 0 to 60.
        """
        if not 0 <= cache_seconds <= MAX_CACHE_SECONDS:
            raise ValueError(
                f"The roster cache may last 0 to {MAX_CACHE_SECONDS:g} "
                f"seconds, not {cache_seconds:g}."
            )
        self._source = source
        self._levels = {name: tuple(v) for name, v in levels.items()}
        self._limit = cache_seconds
        self._clock = clock
        self._lock = threading.Lock()
        self._data: RosterData | None = None
        self._read_at = 0.0

    def user(self, name: str) -> User | None:
        """Return the user ``name`` as the roster says now, or None.

        None means the roster does not know the name; the caller denies.

        Raises:
            RosterError: The roster cannot be read; the caller denies.
        """
        data = self._current()
        roles = data.users.get(name)
        if roles is None:
            return None
        return User(name, roles, self._grants(data, roles))

    def asserted(self, email: str, role: str) -> User:
        """Return the user a verified header pair names, as the roster says.

        The email is only asserted by the gateway, and this does not look it
        up (see :meth:`holds`). Only the role decides, and a role the roster
        does not list gives no grant, so the user sees nothing.

        Raises:
            RosterError: The roster cannot be read; the caller denies.
        """
        return User(email, (role,), self._grants(self._current(), (role,)))

    def holds(self, email: str, role: str) -> bool:
        """Return whether ``[users]`` gives ``email`` the role ``role``.

        The email is compared without case. Two entries that differ only in
        case are ambiguous and give nothing.

        Raises:
            RosterError: The roster cannot be read; the caller denies.
        """
        wanted = email.lower()
        found = [
            roles
            for name, roles in self._current().users.items()
            if name.lower() == wanted
        ]
        return len(found) == 1 and role in found[0]

    def _grants(
        self, data: RosterData, roles: Sequence[str]
    ) -> dict[str, Ceiling]:
        grants: dict[str, Ceiling] = {}
        for role in roles:
            default = DEFAULT_CEILINGS.get(role)
            if default is None:
                continue
            for workspace, level in data.roles.get(role, {}).items():
                levels = self._levels.get(workspace)
                # A grant on an unknown workspace or level gives nothing.
                if levels is None or level not in levels:
                    continue
                held = grants.get(workspace)
                if held is None or levels.index(level) > levels.index(
                    held.level
                ):
                    grants[workspace] = Ceiling(levels, level, _above(default))
        return grants

    def _refuse_loosening(self, data: RosterData) -> None:
        """Refuse a roster that grants a role more than its default.

        A grant on an unknown workspace or level, and one to a role without a
        default, gives nothing, so it is not checked.

        Raises:
            RosterError: A grant is above the organization's ceiling.
        """
        for role, default in DEFAULT_CEILINGS.items():
            for workspace, level in data.roles.get(role, {}).items():
                levels = self._levels.get(workspace, ())
                if level not in levels:
                    continue
                if levels.index(level) > _highest_grant(levels, default):
                    raise RosterError(
                        f"The roster is wrong at 'roles.{role}.{workspace}': "
                        f"the role '{role}' may be granted '{default}' at "
                        "most. A workspace may only lower it. Fix the file; "
                        "until then nobody may see anything."
                    )

    def _current(self) -> RosterData:
        with self._lock:
            age = self._clock() - self._read_at
            if self._data is not None and 0 <= age < self._limit:
                return self._data
            self._data = None
            data = self._source.read()
            self._refuse_loosening(data)
            self._data = data
            self._read_at = self._clock()
            return data


def roster_from_config(config: Config) -> Roster:
    """Build the roster the configuration names.

    Raises:
        RosterError: ``[service] roster`` is not set.
    """
    path = config.service.roster
    if path is None:
        raise RosterError(
            "No roster is set. Set 'roster' in [service] to a file that "
            "lists the users and their roles."
        )
    levels = {name: w.classification for name, w in config.workspaces.items()}
    return Roster(FileRoster(path), levels)
