"""CLI subcommands.

To add a subcommand, create a module that defines a
:class:`~csarc_skypiea.commands.base.Command` named ``COMMAND`` and add it
to :data:`COMMANDS`.
"""

from csarc_skypiea.commands import store, workspace
from csarc_skypiea.commands.base import Command, Context, common_options

COMMANDS: tuple[Command, ...] = (workspace.COMMAND, store.COMMAND)

__all__ = ["COMMANDS", "Command", "Context", "common_options"]
