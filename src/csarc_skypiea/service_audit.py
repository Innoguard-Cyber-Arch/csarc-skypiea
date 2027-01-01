"""The audit chain of the login service: written first, never edited.

This is the sixth step of the second milestone of the
``hosted-service-and-public-demo`` ADR (Issue #231); the threat model is
``docs/threat-models/hosted-service.md`` (T10). Every original the service
provides, and every attempt it refuses, is one record in a file that only
grows. Each record holds the hash of the record before it, so a change, a
deletion or a reorder breaks the chain from that point on.

- A record is one line of JSON with fixed fields. It never holds a link, a
  signature, a key or a query string; values that could carry one are
  refused.
- :func:`audit_first` writes the record and only then runs the function
  that provides the original. A record that cannot be written means the
  original is not provided (fail closed).
- The chain alone cannot show that its tail was cut off. Anchors can: the
  latest sequence number and hash, copied now and then to another place
  (the content repository), are checked by :func:`verify`.
- The file is opened for appending only. Taking the write permission away
  from everything but appending is a job of the host (Issue S9); this code
  never truncates, rewrites or reopens a record.
"""

import hashlib
import json
import os
import re
import stat
import threading
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path

try:
    import fcntl
except ImportError:  # pragma: no cover - not available on Windows
    fcntl = None

FIRST_PREVIOUS = "0" * 64
RESULT_SERVED = "served"
RESULT_REFUSED = "refused"
RESULTS = (RESULT_SERVED, RESULT_REFUSED)
FIELDS = (
    "seq",
    "time",
    "who",
    "action",
    "item",
    "level",
    "result",
    "reason",
    "prev",
    "hash",
)
MAX_VALUE = 256
# The longest line the tail reader looks at; a record is far shorter.
MAX_LINE = 4096
_TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
_WORD = re.compile(r"[a-z][a-z0-9-]{0,31}")
_REASON = re.compile(r"(?:[a-z][a-z0-9-]{0,63})?")
_HASH = re.compile(r"[0-9a-f]{64}")
_TIME = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")


class AuditError(Exception):
    """The audit chain cannot be written, read or understood."""


@dataclass(frozen=True)
class Entry:
    """What a caller says about one event.

    Attributes:
        who: The user name as the roster knows it.
        action: What was asked, as a lowercase word (``original``).
        item: The ID or digest of the item; never a link.
        level: The level of the item.
        result: ``served`` or ``refused``.
        reason: A short lowercase code for a refusal; empty when served.
    """

    who: str
    action: str
    item: str
    level: str
    result: str
    reason: str = ""


@dataclass(frozen=True)
class Record:
    """One line of the chain, as it is stored."""

    seq: int
    time: str
    who: str
    action: str
    item: str
    level: str
    result: str
    reason: str
    prev: str
    hash: str

    def body(self) -> dict[str, object]:
        """Return the fields that the hash covers."""
        return {name: getattr(self, name) for name in FIELDS if name != "hash"}


def _canonical(data: dict[str, object]) -> str:
    return json.dumps(
        data, sort_keys=True, separators=(",", ":"), ensure_ascii=True
    )


def _digest(body: dict[str, object]) -> str:
    return hashlib.sha256(_canonical(body).encode("ascii")).hexdigest()


def _line(record: Record) -> bytes:
    data = record.body() | {"hash": record.hash}
    return (_canonical(data) + "\n").encode("ascii")


def _value_problem(name: str, value: str, *, allow_empty: bool) -> str | None:
    if not isinstance(value, str):
        return f"'{name}' must be text"
    if not value and not allow_empty:
        return f"'{name}' must not be empty"
    if len(value) > MAX_VALUE:
        return f"'{name}' is longer than {MAX_VALUE} characters"
    if any(ord(c) < 32 or ord(c) == 127 for c in value):
        return f"'{name}' must not hold a control character"
    if "://" in value or "?" in value:
        return f"'{name}' must not hold a link or a query string"
    return None


def entry_problem(entry: Entry) -> str | None:
    """Return why ``entry`` may not be written, or None."""
    for name in ("who", "item", "level"):
        problem = _value_problem(name, getattr(entry, name), allow_empty=False)
        if problem:
            return problem
    if not isinstance(entry.action, str) or not _WORD.fullmatch(entry.action):
        return "'action' must be a lowercase word"
    if entry.result not in RESULTS:
        return f"'result' must be one of {', '.join(RESULTS)}"
    if not isinstance(entry.reason, str) or not _REASON.fullmatch(entry.reason):
        return "'reason' must be a short lowercase code or empty"
    if entry.result == RESULT_REFUSED and not entry.reason:
        return "a refusal needs a 'reason'"
    return None


def _now() -> datetime:
    return datetime.now(UTC)


class AuditLog:
    """The append-only audit file."""

    def __init__(
        self, path: Path, clock: Callable[[], datetime] = _now
    ) -> None:
        """Bind the file; it is created by the first record.

        Args:
            path: The audit file.
            clock: The clock for the time of each record.
        """
        self.path = path
        self._clock = clock
        self._lock = threading.Lock()

    def record(self, entry: Entry) -> Record:
        """Append one record and return it, after it reached the disk.

        Raises:
            AuditError: The entry is not allowed, the file is not a
                regular file, the last record is damaged, or the write
                failed. Nothing is appended then.
        """
        problem = entry_problem(entry)
        if problem:
            raise AuditError(f"The audit entry is not written: {problem}.")
        with self._lock:
            try:
                return self._append(entry)
            except OSError as error:
                raise AuditError(
                    f"Cannot write the audit log '{self.path}': "
                    f"{error.strerror}."
                ) from error

    def _append(self, entry: Entry) -> Record:
        flags = os.O_RDWR | os.O_APPEND | os.O_CREAT
        flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
        descriptor = os.open(self.path, flags, 0o600)
        try:
            if not stat.S_ISREG(os.fstat(descriptor).st_mode):
                raise AuditError(
                    f"The audit log '{self.path}' is not a regular file."
                )
            if fcntl is not None:
                fcntl.flock(descriptor, fcntl.LOCK_EX)
            last = self._last(descriptor)
            seq = 1 if last is None else last.seq + 1
            prev = FIRST_PREVIOUS if last is None else last.hash
            moment = self._clock().astimezone(UTC).replace(microsecond=0)
            record = Record(
                seq,
                moment.strftime(_TIME_FORMAT),
                entry.who,
                entry.action,
                entry.item,
                entry.level,
                entry.result,
                entry.reason,
                prev,
                "",
            )
            record = replace(record, hash=_digest(record.body()))
            data = _line(record)
            if os.write(descriptor, data) != len(data):
                raise AuditError(
                    f"The audit log '{self.path}' took only part of a record."
                )
            os.fsync(descriptor)
            return record
        finally:
            os.close(descriptor)

    def _last(self, descriptor: int) -> Record | None:
        size = os.fstat(descriptor).st_size
        if size == 0:
            return None
        start = max(0, size - MAX_LINE)
        os.lseek(descriptor, start, os.SEEK_SET)
        tail = os.read(descriptor, size - start)
        if not tail.endswith(b"\n"):
            raise AuditError(
                f"The audit log '{self.path}' ends in a partial record. "
                "Run 'service-audit verify' and repair the file before the "
                "service writes again."
            )
        lines = tail.split(b"\n")
        text = lines[-2]
        if len(lines) == 2 and start > 0:
            raise AuditError(
                f"The last record of '{self.path}' is longer than "
                f"{MAX_LINE} bytes. Run 'service-audit verify'."
            )
        found = _parse(text)
        if isinstance(found, str):
            raise AuditError(
                f"The last record of '{self.path}' is damaged: {found}. "
                "Run 'service-audit verify' and repair the file before the "
                "service writes again."
            )
        return found


def audit_first[T](log: AuditLog, entry: Entry, provide: Callable[[], T]) -> T:
    """Write ``entry``, and only then run ``provide``.

    A refusal is written with :meth:`AuditLog.record` directly; this is for
    the path that provides something, so its entry must say ``served``.

    Raises:
        ValueError: ``entry`` is not a ``served`` entry.
        AuditError: The record could not be written; ``provide`` did not run.
    """
    if entry.result != RESULT_SERVED:
        raise ValueError("audit_first is for entries that say 'served'.")
    log.record(entry)
    return provide()


# Reading and checking.


def _parse(raw: bytes) -> Record | str:
    """Return the record of one line, or why the line is not a record."""
    try:
        text = raw.decode("ascii")
        data = json.loads(text)
    except ValueError:
        return "it is not JSON in the canonical form"
    if not isinstance(data, dict) or set(data) != set(FIELDS):
        return "its fields are not exactly the fixed fields"
    if _canonical(data) != text:
        return "it is not in the canonical form"
    problem = _record_problem(data)
    if problem:
        return problem
    record = Record(
        int(str(data["seq"])),
        *(str(data[name]) for name in FIELDS[1:]),
    )
    if _digest(record.body()) != record.hash:
        return "its hash does not match its content"
    return record


def _record_problem(data: dict[str, object]) -> str | None:
    seq = data["seq"]
    if not isinstance(seq, int) or isinstance(seq, bool) or seq < 1:
        return "'seq' must be a positive number"
    for name in FIELDS[1:]:
        if not isinstance(data[name], str):
            return f"'{name}' must be text"
    if not _TIME.fullmatch(str(data["time"])):
        return "'time' is not a UTC time"
    for name in ("prev", "hash"):
        if not _HASH.fullmatch(str(data[name])):
            return f"'{name}' is not a sha256 digest"
    entry = Entry(*(str(data[n]) for n in FIELDS[2:8]))
    return entry_problem(entry)


@dataclass(frozen=True)
class Anchor:
    """The sequence number and hash of one record, kept somewhere else."""

    seq: int
    hash: str


def anchor_line(record: Record) -> str:
    """Return the line to keep elsewhere for ``record``."""
    return f"{record.seq} {record.hash} {record.time}"


def parse_anchors(text: str) -> list[Anchor]:
    """Read anchor lines; blank lines and ``#`` comments are skipped.

    Raises:
        AuditError: A line is not ``<seq> <sha256> [time]``.
    """
    anchors: list[Anchor] = []
    for number, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        parts = stripped.split()
        if (
            len(parts) not in (2, 3)
            or not parts[0].isascii()
            or not parts[0].isdecimal()
            or int(parts[0]) < 1
            or not _HASH.fullmatch(parts[1])
        ):
            raise AuditError(
                f"Anchor line {number} is not '<number> <sha256> [time]'."
            )
        anchors.append(Anchor(int(parts[0]), parts[1]))
    return anchors


@dataclass(frozen=True)
class Verified:
    """The result of checking a chain.

    Attributes:
        records: How many records were read before a problem, or in all.
        last: The last good record, or None when there is none.
        problem: What is wrong, with its line; None when the chain is
            intact and every anchor is in it.
        anchors: How many anchors were found in the chain.
    """

    records: int
    last: Record | None
    problem: str | None
    anchors: int = 0


def verify(path: Path, anchors: Iterable[Anchor] = ()) -> Verified:
    """Check every record of the chain at ``path`` and the anchors.

    The chain is checked line by line; the first bad line ends the check,
    because nothing after it can be trusted.
    """
    wanted = {a.seq: a.hash for a in anchors}
    found: dict[int, str] = {}
    last: Record | None = None
    count = 0
    try:
        with path.open("rb") as handle:
            for number, raw in enumerate(handle, 1):
                problem = _line_problem(raw, last, number)
                if isinstance(problem, str):
                    return Verified(count, last, problem)
                last = problem
                count += 1
                if last.seq in wanted:
                    found[last.seq] = last.hash
    except OSError as error:
        return Verified(0, None, f"cannot read '{path}': {error.strerror}", 0)
    for seq, digest in sorted(wanted.items()):
        if found.get(seq) != digest:
            return Verified(
                count,
                last,
                f"anchor {seq} is not in the chain; the chain may be cut "
                "or rewritten",
                len(found),
            )
    return Verified(count, last, None, len(found))


def _line_problem(raw: bytes, last: Record | None, number: int) -> Record | str:
    where = f"line {number}"
    if not raw.endswith(b"\n"):
        return f"{where}: the file ends in a partial record"
    record = _parse(raw[:-1])
    if isinstance(record, str):
        return f"{where}: {record}"
    expected_seq = 1 if last is None else last.seq + 1
    if record.seq != expected_seq:
        return (
            f"{where}: the number is {record.seq}, expected {expected_seq}; "
            "a record was removed, added or moved"
        )
    expected_prev = FIRST_PREVIOUS if last is None else last.hash
    if record.prev != expected_prev:
        return f"{where}: it does not follow the record before it"
    return record


def iter_records(path: Path) -> Iterator[Record]:
    """Yield the records of the file in order, for counting.

    A file that does not exist has no records. The links between records
    are not checked here; :func:`verify` does that. A line that is not a
    record, or a file that ends in a partial record, is an error, so a
    damaged file never gives a smaller count than the real one.

    Raises:
        AuditError: The file cannot be read or holds a line that is not a
            record.
    """
    try:
        handle = path.open("rb")
    except FileNotFoundError:
        return
    except OSError as error:
        raise AuditError(
            f"Cannot read the audit log '{path}': {error.strerror}."
        ) from error
    with handle:
        number = 0
        while raw := handle.readline(MAX_LINE + 2):
            number += 1
            parsed = (
                _parse(raw[:-1])
                if raw.endswith(b"\n")
                else "the line is partial or too long"
            )
            if isinstance(parsed, str):
                raise AuditError(
                    f"Line {number} of the audit log '{path}' is not a "
                    f"record: {parsed}."
                )
            yield parsed


def latest(path: Path) -> Record:
    """Return the last record of an intact chain.

    Raises:
        AuditError: The chain is empty or not intact.
    """
    result = verify(path)
    if result.problem:
        raise AuditError(f"The audit chain is not intact: {result.problem}.")
    if result.last is None:
        raise AuditError(f"The audit log '{path}' has no record yet.")
    return result.last
