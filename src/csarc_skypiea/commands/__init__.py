"""CLI subcommands.

To add a subcommand, define a :class:`~csarc_skypiea.commands.base.Command`
in a module of this package and add it to :data:`COMMANDS`.
"""

from csarc_skypiea.commands import (
    demo,
    gui,
    islands,
    layout,
    notes,
    public,
    rag,
    serve,
    service_audit,
    service_content,
    service_limits,
    sources,
    store,
    text,
    topics,
    workspace,
)
from csarc_skypiea.commands.base import Command, Context, common_options

COMMANDS: tuple[Command, ...] = (
    workspace.COMMAND,
    store.COMMAND,
    sources.SEARCH,
    sources.INTAKE,
    sources.FETCH,
    sources.QUEUE,
    sources.MARK_MANUAL,
    sources.SCAN,
    sources.SOURCE,
    notes.CHECK,
    notes.INVENTORY,
    notes.EXTRACT,
    text.COMMAND,
    islands.COMMAND,
    layout.COMMAND,
    topics.COMMAND,
    rag.COMMAND,
    public.COMMAND,
    demo.COMMAND,
    serve.COMMAND,
    service_audit.COMMAND,
    service_content.COMMAND,
    service_limits.COMMAND,
    gui.COMMAND,
)

__all__ = ["COMMANDS", "Command", "Context", "common_options"]
