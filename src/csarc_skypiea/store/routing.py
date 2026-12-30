"""Choose the primary stores that accept a level.

A file goes to every primary store whose ``max_level`` is at or above its
level, and to no other store. When no primary store accepts the level, the
write is refused and the message lists each primary store with its limit.

A store that accepts the level but cannot be opened fails the whole write,
and the error names the store: a write never quietly makes one copy fewer.
Stores that are not primary never receive a write or a backfill.
"""

from collections.abc import Callable, Sequence

from csarc_skypiea.config import StoreConfig, Workspace
from csarc_skypiea.store.content import ContentStore
from csarc_skypiea.store.errors import ClassificationError, StoreError

type Opener = Callable[[StoreConfig], ContentStore]


def accepts_level(
    config: StoreConfig, levels: Sequence[str], level: str
) -> bool:
    """Return whether the store of ``config`` accepts ``level``.

    Raises:
        ClassificationError: ``level`` is not a level of the workspace.
    """
    if level not in levels:
        raise ClassificationError(
            f"Level '{level}' is unknown: the workspace levels are "
            f"{', '.join(repr(name) for name in levels)}."
        )
    return levels.index(level) <= levels.index(config.max_level)


def _refusal(
    workspace: Workspace, primary: Sequence[StoreConfig], level: str
) -> ClassificationError:
    limits = ", ".join(f"'{c.name}' (up to '{c.max_level}')" for c in primary)
    return ClassificationError(
        f"No primary store of workspace '{workspace.name}' accepts level "
        f"'{level}': the limits are {limits}. Raise the 'max_level' of a "
        "primary store by a data-classification decision, or set "
        "'primary = true' on a store that accepts this level."
    )


def accepting_configs(
    workspace: Workspace, configs: Sequence[StoreConfig], level: str
) -> list[StoreConfig]:
    """Return the primary stores of ``configs`` that accept ``level``.

    Raises:
        ClassificationError: No primary store accepts ``level``, or the level
            is unknown.
        StoreError: The workspace has no primary store.
    """
    primary = [c for c in configs if c.primary]
    if not primary:
        raise StoreError(
            f"Workspace '{workspace.name}' has no primary store: "
            "new files go only to primary stores. Set 'primary = true' "
            "on a store of this workspace."
        )
    levels = workspace.classification
    chosen = [c for c in primary if accepts_level(c, levels, level)]
    if not chosen:
        raise _refusal(workspace, primary, level)
    return chosen


class StoreRouter:
    """Open, on demand, the primary stores that accept a level.

    Only the stores that accept the level are opened, so a store that is
    out of reach but does not accept the level cannot block the write. Each
    store is opened once.
    """

    def __init__(
        self,
        workspace: Workspace,
        configs: Sequence[StoreConfig],
        opener: Opener,
    ) -> None:
        """Route over ``configs``; ``opener`` builds one store."""
        self.workspace = workspace
        self.configs = tuple(configs)
        self._opener = opener
        self._opened: dict[str, ContentStore] = {}

    def for_level(self, level: str) -> list[ContentStore]:
        """Return the opened primary stores that accept ``level``.

        Raises:
            ClassificationError: No primary store accepts ``level``.
            StoreError: No primary store exists, or a store that accepts the
                level cannot be opened; the message names it.
        """
        chosen = accepting_configs(self.workspace, self.configs, level)
        stores = []
        for config in chosen:
            if config.name not in self._opened:
                self._opened[config.name] = self._opener(config)
            stores.append(self._opened[config.name])
        return stores
