"""The ``store`` command: add, verify, and read blobs in workspace stores."""

import argparse
import time
from pathlib import Path

from csarc_skypiea.commands.base import Command, Context, common_options
from csarc_skypiea.store import (
    DIGEST_PREFIX,
    BlobCache,
    BlobNotFoundError,
    ContentStore,
    StoreError,
    StoreUnavailableError,
    local_copy,
    open_store,
    parse_digest,
)
from csarc_skypiea.store.linklog import default_link_log, record_link

DEFAULT_LINK_SECONDS = 900


def configure(parser: argparse.ArgumentParser) -> None:
    """Add the ``put``, ``verify``, ``get``, ``link``, and ``range`` actions."""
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
    get = actions.add_parser(
        "get",
        parents=[common_options()],
        help="make checked local copies of blobs, through the cache",
    )
    get.add_argument("digests", nargs="+", metavar="DIGEST", help="sha256")
    link = actions.add_parser(
        "link",
        parents=[common_options()],
        help="print a short-lived URL to read a blob from an S3 store",
    )
    link.add_argument("digest", help="sha256 digest of the blob")
    link.add_argument(
        "--expires",
        type=int,
        default=DEFAULT_LINK_SECONDS,
        help=f"lifetime in seconds; default {DEFAULT_LINK_SECONDS}",
    )
    link.add_argument("--store", help="store name; default: first S3 store")
    link.add_argument(
        "--to",
        metavar="RECIPIENT",
        help="who receives the link; recorded with the link",
    )
    part = actions.add_parser(
        "range",
        parents=[common_options()],
        help="read part of a blob with an HTTP Range request",
    )
    part.add_argument("digest", help="sha256 digest of the blob")
    part.add_argument("--start", type=int, default=0, help="first byte")
    part.add_argument(
        "--length", type=int, default=65536, help="number of bytes"
    )
    part.add_argument("--out", type=Path, help="file to write the bytes to")
    part.add_argument(
        "--store", help="store name; default: first store with the blob"
    )


def run(ctx: Context, args: argparse.Namespace) -> int:
    """Run the selected subcommand."""
    if args.action == "put":
        return put(ctx, args.file, args.level, args.sha256)
    if args.action == "get":
        return get_copies(ctx, args.digests)
    if args.action == "link":
        return link(ctx, args.digest, args.expires, args.store, args.to)
    if args.action == "range":
        return read_range(ctx, args)
    return verify(ctx, args.digest)


def put(ctx: Context, file: Path, level: str | None, sha256: str | None) -> int:
    """Add ``file`` to every primary store; refuse before any write fails."""
    stores = ctx.primary_stores()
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
        except StoreUnavailableError as error:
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


def _open(
    ctx: Context, name: str | None, kind: str | None
) -> list[ContentStore]:
    configs = [
        c
        for c in ctx.stores()
        if (name is None or c.name == name) and (kind is None or c.kind == kind)
    ]
    if not configs:
        wanted = f" '{name}'" if name else f" of kind '{kind}'" if kind else ""
        raise StoreError(
            f"Workspace '{ctx.workspace.name}' has no store{wanted}. "
            "Run 'csarc-skypiea workspace' to list its stores."
        )
    stores = []
    for config in configs:
        try:
            stores.append(open_store(config, ctx.workspace))
        except StoreUnavailableError as error:
            if name is not None:
                raise
            ctx.err(f"WARNING: {error}")
    return stores


def get_copies(ctx: Context, digests: list[str]) -> int:
    """Print a checked local path for each blob, in configuration order."""
    stores = _open(ctx, None, None)
    cache = BlobCache(ctx.config.cache.path, ctx.config.cache.max_bytes)
    for digest in digests:
        path, store = local_copy(stores, cache, digest)
        ctx.out(
            f"OK: '{DIGEST_PREFIX}{parse_digest(digest)}' from "
            f"'{store.name}' is at '{path}'."
        )
    return 0


def link(
    ctx: Context, digest: str, expires: int, name: str | None, to: str | None
) -> int:
    """Print a short-lived URL for one blob and record who receives it.

    The record holds no URL and no signature. If the record cannot be
    written, no URL is printed.
    """
    bare = parse_digest(digest)
    address = DIGEST_PREFIX + bare
    for store in _open(ctx, name, None if name else "s3"):
        if not store.has(bare):
            ctx.err(f"NOTICE: Store '{store.name}' has no '{address}'.")
            continue
        url = store.link(bare, expires)
        log = default_link_log()
        record_link(
            log,
            workspace=ctx.workspace.name,
            store=store.name,
            address=address,
            expires=expires,
            to=to or None,
        )
        if not to:
            ctx.err(
                f"WARNING: The record of the link to '{address}' names no "
                "recipient: '--to' was not given. Give '--to' for each link."
            )
        ctx.err(
            f"OK: Link to '{address}' in '{store.name}' works for "
            f"{expires} s; recorded in '{log}'."
        )
        ctx.out(url)
        return 0
    raise _missing(ctx, bare)


def read_range(ctx: Context, args: argparse.Namespace) -> int:
    """Read part of one blob and report how long it took."""
    bare = parse_digest(args.digest)
    for store in _open(ctx, args.store, None):
        began = time.monotonic()
        try:
            data = store.read_range(bare, args.start, args.length)
        except BlobNotFoundError:
            ctx.out(
                f"NOTICE: Store '{store.name}' has no '{DIGEST_PREFIX}{bare}'."
            )
            continue
        seconds = time.monotonic() - began
        if args.out:
            args.out.write_bytes(data)
        ctx.out(
            f"OK: Read {len(data)} bytes at offset {args.start} of "
            f"'{DIGEST_PREFIX}{bare}' from '{store.name}' in {seconds:.3f} s."
        )
        return 0
    raise _missing(ctx, bare)


def _missing(ctx: Context, bare: str) -> BlobNotFoundError:
    return BlobNotFoundError(
        f"Blob '{DIGEST_PREFIX}{bare}' is missing: no store of workspace "
        f"'{ctx.workspace.name}' that was searched has it. Run "
        "'csarc-skypiea store put' first."
    )


COMMAND = Command(
    name="store",
    help="add, verify, and read files in the content stores",
    configure=configure,
    run=run,
)
