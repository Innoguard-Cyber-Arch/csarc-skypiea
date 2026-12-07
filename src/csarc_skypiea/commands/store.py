"""The ``store`` command: add and verify blobs in workspace stores."""

import argparse
from pathlib import Path

from csarc_skypiea.commands.base import Command, Context, common_options
from csarc_skypiea.store import (
    DIGEST_PREFIX,
    BlobNotFoundError,
    StoreError,
    UnsupportedStoreError,
    open_store,
    parse_digest,
)


def configure(parser: argparse.ArgumentParser) -> None:
    """Add the ``put`` and ``verify`` subcommands."""
    actions = parser.add_subparsers(dest="action", required=True)
    put = actions.add_parser(
        "put",
        parents=[common_options()],
        help="add a file to every primary store of the workspace",
    )
    put.add_argument("file", type=Path, help="file to add")
    put.add_argument(
        "--level",
        help="classification level; without it, the highest level",
    )
    put.add_argument(
        "--sha256", help="expected digest; refuse the file if it differs"
    )
    verify = actions.add_parser(
        "verify",
        parents=[common_options()],
        help="check a blob against its digest in every workspace store",
    )
    verify.add_argument("digest", help="sha256 digest of the blob")


def run(ctx: Context, args: argparse.Namespace) -> int:
    """Run the selected subcommand."""
    if args.action == "put":
        return put(ctx, args.file, args.level, args.sha256)
    return verify(ctx, args.digest)


def put(ctx: Context, file: Path, level: str | None, sha256: str | None) -> int:
    """Add ``file`` to every primary store; refuse before any write fails."""
    targets = [store for store in ctx.stores() if store.primary]
    if not targets:
        raise StoreError(
            f"Workspace '{ctx.workspace.name}' has no primary store: "
            "'store put' writes only to primary stores. Set "
            "'primary = true' on a store of this workspace."
        )
    stores = [open_store(config, ctx.workspace) for config in targets]
    for store in stores:
        store.check_level(level)
    for store in stores:
        result = store.put_file(file, level=level, sha256=sha256)
        if result.created:
            ctx.out(f"OK: Stored '{result.address}' in '{store.name}'.")
        else:
            ctx.out(
                f"NOTICE: Store '{store.name}' already has "
                f"'{result.address}'; its copy is verified."
            )
    return 0


def verify(ctx: Context, digest: str) -> int:
    """Check one blob in every store of the workspace that has it."""
    bare = parse_digest(digest)
    address = DIGEST_PREFIX + bare
    found = 0
    for config in ctx.stores():
        try:
            store = open_store(config, ctx.workspace)
        except UnsupportedStoreError as error:
            ctx.err(f"WARNING: {error}")
            continue
        try:
            size = store.verify(bare)
        except BlobNotFoundError:
            ctx.out(f"NOTICE: Store '{store.name}' has no '{address}'.")
            continue
        found += 1
        ctx.out(f"OK: Store '{store.name}' has '{address}' ({size} bytes).")
    if not found:
        raise BlobNotFoundError(
            f"Blob '{address}' is missing: no store of workspace "
            f"'{ctx.workspace.name}' has it. Run 'csarc-skypiea store put' "
            "first."
        )
    return 0


COMMAND = Command(
    name="store",
    help="add and verify files in the content stores",
    configure=configure,
    run=run,
)
