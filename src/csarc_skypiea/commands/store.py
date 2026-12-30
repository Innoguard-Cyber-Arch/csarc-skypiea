"""The ``store`` command: add, verify, and read blobs in workspace stores."""

import argparse
import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from csarc_skypiea.commands.base import (
    Command,
    Context,
    add_json_option,
    common_options,
)
from csarc_skypiea.mirror import (
    CopiedBlob,
    FailedBlob,
    MirrorResult,
    listed_blobs,
    mirror,
)
from csarc_skypiea.rag import ManifestError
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
    """Add the store actions, from ``put`` to ``mirror``."""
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
    add_json_option(put)
    verify = actions.add_parser(
        "verify",
        parents=[common_options()],
        help="check a blob against its digest in every workspace store",
    )
    verify.add_argument("digest", help="sha256 digest of the blob")
    add_json_option(verify)
    get = actions.add_parser(
        "get",
        parents=[common_options()],
        help="make checked local copies of blobs, through the cache",
    )
    get.add_argument("digests", nargs="+", metavar="DIGEST", help="sha256")
    add_json_option(get)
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
    add_json_option(link)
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
    add_json_option(part)

    copy = actions.add_parser(
        "mirror",
        parents=[common_options()],
        help="copy the full-text blobs of a RAG manifest into a local folder",
    )
    copy.add_argument(
        "--manifest",
        type=Path,
        required=True,
        help="RAG sync manifest from 'rag-manifest'",
    )
    copy.add_argument(
        "folder",
        type=Path,
        help="folder to copy into, laid out like a local store",
    )
    copy.add_argument(
        "--store", help="store to read from; default: every workspace store"
    )
    add_json_option(copy)


def run(ctx: Context, args: argparse.Namespace) -> int:
    """Run the selected subcommand."""
    if args.action == "put":
        return run_put(ctx, args)
    if args.action == "get":
        return run_get(ctx, args)
    if args.action == "link":
        return run_link(ctx, args)
    if args.action == "range":
        return run_range(ctx, args)
    if args.action == "mirror":
        return run_mirror(ctx, args)
    return run_verify(ctx, args)


@dataclass(frozen=True)
class StoredBlob:
    """One write of ``store put``.

    Attributes:
        store: The store name.
        address: The ``sha256:<hex>`` address of the blob.
        created: False if the store already had a verified copy.
    """

    store: str
    address: str
    created: bool


@dataclass(frozen=True)
class PutReport:
    """The writes of ``store put``, one per primary store."""

    stored: list[StoredBlob]


def put(
    ctx: Context, file: Path, level: str | None, sha256: str | None
) -> PutReport:
    """Add ``file`` to every primary store that accepts its level.

    An unlabeled file counts as the highest level. The write is refused
    before any store is written when no primary store accepts the level, or
    when a store that accepts it cannot be opened.
    """
    resolved = ctx.workspace.classification[-1] if level is None else level
    stores = ctx.router().for_level(resolved)
    for store in stores:
        store.check_level(level)
    stored = []
    for store in stores:
        result = store.put_file(file, level=level, sha256=sha256)
        stored.append(StoredBlob(store.name, result.address, result.created))
    return PutReport(stored)


def run_put(ctx: Context, args: argparse.Namespace) -> int:
    """Print the writes of ``store put``."""
    result = put(ctx, args.file, args.level, args.sha256)
    if args.json:
        ctx.json(result)
        return 0
    for blob in result.stored:
        if blob.created:
            ctx.out(f"OK: Stored '{blob.address}' in '{blob.store}'.")
        else:
            ctx.out(
                f"NOTICE: Store '{blob.store}' already has "
                f"'{blob.address}'; its copy is verified."
            )
    return 0


@dataclass(frozen=True)
class StoreCheck:
    """One store that ``store verify`` searched.

    Attributes:
        store: The store name.
        found: Whether the store has the blob and it matches its digest.
        size: The size in bytes, or ``None`` when the blob is not there.
    """

    store: str
    found: bool
    size: int | None


@dataclass(frozen=True)
class VerifyResult:
    """The stores that ``store verify`` searched, in read order.

    Stores that could not be opened are left out; a warning names them.
    """

    address: str
    stores: list[StoreCheck]


def verify(
    ctx: Context,
    digest: str,
    report: Callable[[str, StoreCheck], None] | None = None,
) -> VerifyResult:
    """Check one blob in every store of the workspace that has it.

    ``report`` gets the address and each store check as soon as the
    store is searched.

    Raises:
        BlobNotFoundError: No store of the workspace has the blob.
    """
    bare = parse_digest(digest)
    address = DIGEST_PREFIX + bare
    checks = []
    for config in ctx.stores():
        try:
            store = open_store(config, ctx.workspace)
        except StoreUnavailableError as error:
            ctx.err(f"WARNING: {error}")
            continue
        try:
            check = StoreCheck(store.name, found=True, size=store.verify(bare))
        except BlobNotFoundError:
            check = StoreCheck(store.name, found=False, size=None)
        checks.append(check)
        if report is not None:
            report(address, check)
    if not any(check.found for check in checks):
        raise BlobNotFoundError(
            f"Blob '{address}' is missing: no store of workspace "
            f"'{ctx.workspace.name}' has it. Run 'csarc-skypiea store put' "
            "first."
        )
    return VerifyResult(address, checks)


def _say_check(ctx: Context, address: str, check: StoreCheck) -> None:
    if check.found:
        ctx.out(
            f"OK: Store '{check.store}' has '{address}' ({check.size} bytes)."
        )
    else:
        _say_missing(ctx, check.store, address)


def run_verify(ctx: Context, args: argparse.Namespace) -> int:
    """Print each store that has the blob and each that does not."""
    if args.json:
        ctx.json(verify(ctx, args.digest))
    else:
        verify(ctx, args.digest, partial(_say_check, ctx))
    return 0


def _say_missing(ctx: Context, store: str, address: str) -> None:
    ctx.out(f"NOTICE: Store '{store}' has no '{address}'.")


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


@dataclass(frozen=True)
class LocalCopy:
    """One checked local copy that ``store get`` made.

    Attributes:
        address: The ``sha256:<hex>`` address of the blob.
        store: The store the blob came from.
        path: The checked local copy.
    """

    address: str
    store: str
    path: str


@dataclass(frozen=True)
class GetResult:
    """The local copies of ``store get``, in the order asked for."""

    copies: list[LocalCopy]


def get_copies(ctx: Context, digests: list[str]) -> GetResult:
    """Make a checked local copy of each blob, in configuration order."""
    stores = _open(ctx, None, None)
    cache = BlobCache(ctx.config.cache.path, ctx.config.cache.max_bytes)
    copies = []
    for digest in digests:
        path, store = local_copy(stores, cache, digest)
        address = DIGEST_PREFIX + parse_digest(digest)
        copies.append(LocalCopy(address, store.name, str(path)))
    return GetResult(copies)


def run_get(ctx: Context, args: argparse.Namespace) -> int:
    """Print a checked local path for each blob."""
    result = get_copies(ctx, args.digests)
    if args.json:
        ctx.json(result)
        return 0
    for copy in result.copies:
        ctx.out(
            f"OK: '{copy.address}' from '{copy.store}' is at '{copy.path}'."
        )
    return 0


@dataclass(frozen=True)
class LinkResult:
    """A short-lived URL that ``store link`` made, and its record.

    Attributes:
        address: The ``sha256:<hex>`` address of the blob.
        store: The store the URL reads from.
        url: The short-lived URL; anyone who has it can read the blob.
        expires: The lifetime in seconds.
        recipient: Who receives the link, or ``None`` without ``--to``.
        log: The file that records the link.
    """

    address: str
    store: str
    url: str
    expires: int
    recipient: str | None
    log: str


def link(
    ctx: Context, digest: str, expires: int, name: str | None, to: str | None
) -> LinkResult:
    """Make a short-lived URL for one blob and record who receives it.

    The record holds no URL and no signature. If the record cannot be
    written, no URL is returned.

    Raises:
        BlobNotFoundError: No searched store has the blob.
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
        return LinkResult(
            address, store.name, url, expires, to or None, str(log)
        )
    raise _missing(ctx, bare)


def run_link(ctx: Context, args: argparse.Namespace) -> int:
    """Print a short-lived URL for one blob."""
    result = link(ctx, args.digest, args.expires, args.store, args.to)
    if args.json:
        ctx.json(result)
        return 0
    ctx.err(
        f"OK: Link to '{result.address}' in '{result.store}' works for "
        f"{result.expires} s; recorded in '{result.log}'."
    )
    ctx.out(result.url)
    return 0


@dataclass(frozen=True)
class RangeResult:
    """The part of a blob that ``store range`` read.

    Attributes:
        address: The ``sha256:<hex>`` address of the blob.
        store: The store the bytes came from.
        missing: The stores searched first that do not have the blob.
        start: The offset of the first byte.
        length: The number of bytes read.
        seconds: How long the read took.
        out: The file the bytes were written to, or ``None``.
    """

    address: str
    store: str
    missing: list[str]
    start: int
    length: int
    seconds: float
    out: str | None


def read_range(
    ctx: Context,
    args: argparse.Namespace,
    on_missing: Callable[[str, str], None] | None = None,
) -> RangeResult:
    """Read part of one blob, time it, and write it to ``--out``.

    ``on_missing`` gets the store name and the address of each store
    without the blob, as soon as it is searched.

    Raises:
        BlobNotFoundError: No searched store has the blob.
    """
    bare = parse_digest(args.digest)
    missing = []
    for store in _open(ctx, args.store, None):
        began = time.monotonic()
        try:
            data = store.read_range(bare, args.start, args.length)
        except BlobNotFoundError:
            missing.append(store.name)
            if on_missing is not None:
                on_missing(store.name, DIGEST_PREFIX + bare)
            continue
        seconds = time.monotonic() - began
        if args.out:
            args.out.write_bytes(data)
        return RangeResult(
            address=DIGEST_PREFIX + bare,
            store=store.name,
            missing=missing,
            start=args.start,
            length=len(data),
            seconds=seconds,
            out=None if args.out is None else str(args.out),
        )
    raise _missing(ctx, bare)


def run_range(ctx: Context, args: argparse.Namespace) -> int:
    """Print how many bytes were read, from where, and how long it took."""
    if args.json:
        ctx.json(read_range(ctx, args))
        return 0
    result = read_range(ctx, args, partial(_say_missing, ctx))
    ctx.out(
        f"OK: Read {result.length} bytes at offset {result.start} of "
        f"'{result.address}' from '{result.store}' in {result.seconds:.3f} s."
    )
    return 0


def mirror_blobs(
    ctx: Context,
    manifest: Path,
    folder: Path,
    name: str | None,
    report: Callable[[CopiedBlob | FailedBlob], None] | None = None,
) -> MirrorResult:
    """Copy the full-text blobs that ``manifest`` lists into ``folder``.

    Raises:
        ManifestError: The manifest is not a manifest of the workspace.
    """
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise ManifestError(
            [f"manifest '{manifest}': not JSON: {error.msg}"]
        ) from None
    blobs = listed_blobs(data, ctx.workspace.name)
    stores = _open(ctx, name, None)
    cache = BlobCache(ctx.config.cache.path, ctx.config.cache.max_bytes)
    return mirror(ctx.workspace, blobs, stores, cache, folder, report)


def _say_blob(ctx: Context, blob: CopiedBlob | FailedBlob) -> None:
    if isinstance(blob, CopiedBlob):
        ctx.out(f"OK: Copied '{blob.address}' from '{blob.store}'.")
    else:
        ctx.err(f"ERROR: {blob.error}")


def run_mirror(ctx: Context, args: argparse.Namespace) -> int:
    """Copy the blobs, then print what was copied, kept, and missed."""
    report = None if args.json else partial(_say_blob, ctx)
    try:
        result = mirror_blobs(
            ctx, args.manifest, args.folder, args.store, report
        )
    except ManifestError as error:
        ctx.err(f"ERROR: {error}")
        for problem in error.problems:
            # message-pattern: allow X5 one line of the manifest report
            ctx.err(f"  {problem}")
        return 1
    status = 1 if result.failed else 0
    if args.json:
        ctx.json(result)
        return status
    ctx.out(
        f"OK: The manifest lists {result.listed} full-text blobs: "
        f"{len(result.copied)} copied, {result.present} already in "
        f"'{result.folder}', {len(result.failed)} failed."
    )
    if result.unlisted:
        ctx.out(
            f"NOTICE: Folder '{result.folder}' has {result.unlisted} blobs "
            "that the manifest does not list; they were kept."
        )
    if result.failed:
        ctx.err(
            f"ERROR: {len(result.failed)} blobs were not copied: each is "
            "listed above. Fix the cause, then run 'csarc-skypiea store "
            "mirror' again; it copies only the missing blobs."
        )
    return status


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
    writes=lambda args: args.action in ("put", "mirror"),
)
