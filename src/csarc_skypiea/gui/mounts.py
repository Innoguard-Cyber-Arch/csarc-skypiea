"""The mounted workspaces of the GUI and the topic tree it shows.

One GUI can mount several workspaces (decisions 3b, 14 and 15 of the
``research-islands-as-reports`` ADR). This module answers three questions
without writing a file:

- Which workspaces are mounted? Each read request may name one with
  ``workspace``; without it the first mounted one answers. Every document
  already carries its ``workspace`` name, so the data says where it comes
  from.
- Which topic trees can the user pick? Each mounted workspace with a
  ``topics.yaml`` offers one. A tree with ``uses`` also shows the tree of
  that other workspace, which only works when the policies of both sides
  allow the read, the same :meth:`Config.allows_manifest_read` that the
  command line asks, and when that workspace is mounted. Anything else is
  denied, and the reason is shown.
- Where would a write go? Alone, a workspace is its own target. With
  several mounted, the user must name one; none is guessed. This only
  reports the state: :mod:`csarc_skypiea.gui.write` enforces it.

Nothing here shows a local path of a workspace.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from csarc_skypiea.commands.base import JSON_SCHEMA
from csarc_skypiea.config import Config
from csarc_skypiea.gui.data import GuiData, NotFoundError
from csarc_skypiea.land import workspace_land
from csarc_skypiea.topics import (
    TopicsError,
    TopicTree,
    UsesResolver,
    load_topics,
)


class TreeDeniedError(Exception):
    """The topic tree cannot be shown; the message says why."""


@dataclass(frozen=True)
class TreeOption:
    """One topic tree that the user can pick.

    Attributes:
        id: The name of the workspace that owns ``topics.yaml``.
        uses: The workspace whose tree is shown with it, or None.
        reason: Why the tree is denied, or None when it is allowed.
    """

    id: str
    uses: str | None
    reason: str | None

    @property
    def allowed(self) -> bool:
        """Whether the tree may be shown."""
        return self.reason is None

    @property
    def name(self) -> str:
        """The name that the panel always shows."""
        return self.id if self.uses is None else f"{self.id} + {self.uses}"

    def document(self) -> dict[str, Any]:
        """Return the option as JSON."""
        return {
            "id": self.id,
            "workspace": self.id,
            "uses": self.uses,
            "name": self.name,
            "allowed": self.allowed,
            "reason": self.reason,
        }


class Mounts:
    """The mounted workspaces of one GUI server."""

    def __init__(self, config: Config, mounted: Sequence[GuiData]) -> None:
        """Keep the mounted workspaces in the order they were given."""
        self.config = config
        self.mounted = tuple(mounted)

    def data(self, name: str | None) -> GuiData:
        """Return the mounted workspace ``name``; none: the first one.

        Raises:
            NotFoundError: ``name`` is not mounted.
        """
        if name is None:
            return self.mounted[0]
        for data in self.mounted:
            if data.workspace.name == name:
                return data
        raise NotFoundError(name)

    def _option(self, data: GuiData) -> TreeOption | None:
        """Return the tree of one workspace, or None without one."""
        name = data.workspace.name
        try:
            tree = load_topics(data.notes)
        except TopicsError:
            return TreeOption(
                name,
                None,
                f"The 'topics.yaml' of workspace '{name}' is not valid. "
                "Run 'csarc-skypiea check' there and fix each problem.",
            )
        if tree is None:
            return None
        return TreeOption(name, tree.uses, self._denial(name, tree))

    def _denial(self, name: str, tree: TopicTree) -> str | None:
        """Return why the tree of ``name`` is denied, or None."""
        other = tree.uses
        if other is None:
            return None
        if not self.config.allows_manifest_read(name, other):
            return (
                f"Denied: workspace '{name}' may not read the topics of "
                f"workspace '{other}'. Both policies must allow it: "
                f"'{name}' lists '{other}' in 'read_manifest_from' and "
                f"'{other}' lists '{name}' in 'send_manifest_to'. "
                "Nothing is allowed by default."
            )
        if not any(d.workspace.name == other for d in self.mounted):
            return (
                f"Workspace '{other}' is not mounted: the tree of "
                f"'{name}' reads its topics. Mount it with "
                f"'--workspace {other}'."
            )
        return None

    def options(self) -> list[TreeOption]:
        """Return every tree that can be picked, in mount order."""
        found = (self._option(data) for data in self.mounted)
        return [option for option in found if option is not None]

    def choose(self, tree: str | None) -> TreeOption | None:
        """Return the tree to show, as the user picked it.

        Without ``tree`` it is the first allowed tree, or None if there is
        none.

        Raises:
            NotFoundError: ``tree`` is not a tree of a mounted workspace.
            TreeDeniedError: ``tree`` is denied; the message is the reason.
        """
        options = self.options()
        if tree is None:
            return next((o for o in options if o.allowed), None)
        option = next((o for o in options if o.id == tree), None)
        if option is None:
            raise NotFoundError(tree)
        if option.reason is not None:
            raise TreeDeniedError(option.reason)
        return option

    def write_state(self, target: str | None) -> dict[str, Any]:
        """Return who a write would go to, and why it cannot yet."""
        if len(self.mounted) == 1:
            only = self.mounted[0].workspace.name
            return {"target": only, "writable": True, "reason": None}
        names = ", ".join(f"'{d.workspace.name}'" for d in self.mounted)
        if target is None or all(
            d.workspace.name != target for d in self.mounted
        ):
            return {
                "target": None,
                "writable": False,
                "reason": (
                    f"Several workspaces are mounted ({names}): choose one "
                    "of them as the write target. None is guessed."
                ),
            }
        return {"target": target, "writable": True, "reason": None}

    def document(
        self, tree: str | None = None, write: str | None = None
    ) -> dict[str, Any]:
        """Return the document of ``/api/workspaces``.

        Raises:
            NotFoundError: ``tree`` is not a tree of a mounted workspace.
            TreeDeniedError: ``tree`` is denied.
        """
        active = self.choose(tree)
        options = self.options()
        trees = {o.id for o in options}
        mounted = [
            {
                "name": data.workspace.name,
                "classification": list(data.workspace.classification),
                "has_topics": data.workspace.name in trees,
            }
            for data in self.mounted
        ]
        return {
            "schema": JSON_SCHEMA,
            "mounted": mounted,
            "trees": [o.document() for o in options],
            "active_tree": None if active is None else active.document(),
            "write": self.write_state(write),
        }

    def land(self, tree: str | None) -> dict[str, Any]:
        """Return the land layout of the picked tree.

        It is ``layout --land`` of the workspace that owns the tree, with
        the tree of its ``uses`` workspace when that is allowed. Without
        any tree, the first workspace is laid out with no topics.

        Raises:
            NotFoundError: ``tree`` is not a tree of a mounted workspace.
            TreeDeniedError: ``tree`` is denied.
            TopicsError: A ``topics.yaml`` is not valid.
        """
        option = self.choose(tree)
        data = self.data(None if option is None else option.id)
        resolver: UsesResolver | None = None
        if option is not None and option.uses is not None:
            resolver = self._resolver
        return workspace_land(
            data.notes,
            data.workspace,
            data.stores,
            resolver=resolver,
        )

    def _resolver(self, name: str) -> TopicTree | None:
        """Read the tree of a mounted workspace for ``uses``."""
        for data in self.mounted:
            if data.workspace.name == name:
                return load_topics(data.notes)
        return None
