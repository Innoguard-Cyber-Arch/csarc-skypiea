"""How much one user, and all users together, may take from the service.

This is the eighth step of the second milestone of the
``hosted-service-and-public-demo`` ADR (Issue #237); the threat model is
``docs/threat-models/hosted-service.md`` (T3, T12). It holds no endpoint.
The endpoints that come later call :meth:`Limiter.admit` first and refuse
with the status of the :class:`LimitError` it raises.

- A request is admitted only when the user and the service as a whole are
  under every limit: requests per minute, requests in progress, and, for an
  original, the number taken in the last 24 hours. A refused request uses up
  nothing, so one user who is over a limit cannot use up what the others
  have.
- The number taken in the last 24 hours is a sliding window, not a calendar
  day, and a restart does not clear it: :meth:`Limiter.seed` reads the
  originals already served from the audit chain.
- A refusal is written to the audit chain at most once a minute for each
  user and reason, so a flood of refused requests cannot fill the file. When
  the audit cannot be written the request is still refused.
- The state of a user who is idle and has everything back is forgotten, so
  the tables do not grow with the number of names.
- The key of every limit is the user name only. Nothing here depends on how
  the user proved who they are.
"""

import math
import threading
import time
from collections import deque
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from types import TracebackType
from typing import Protocol

from csarc_skypiea.service_audit import (
    RESULT_REFUSED,
    RESULT_SERVED,
    AuditError,
    AuditLog,
    Entry,
    Record,
)

KIND_READ = "read"
KIND_ORIGINAL = "original"
KINDS = (KIND_READ, KIND_ORIGINAL)

DAY_SECONDS = 24 * 60 * 60
# A refusal of the same reason for the same user is written once a minute.
AUDIT_REFUSAL_SECONDS = 60.0
# Users who are under every limit again are forgotten at this pace.
PRUNE_SECONDS = 60.0
# The burst a user may make is this part of a minute of requests.
BURST_PART = 4

REASON_USER_RATE = "user-rate"
REASON_GLOBAL_RATE = "global-rate"
REASON_USER_BUSY = "user-busy"
REASON_GLOBAL_BUSY = "global-busy"
REASON_DAILY = "daily-limit"
REASON_TOO_LARGE = "too-large"
REASON_TOO_SLOW = "too-slow"

STATUS_TOO_MANY = 429
STATUS_TOO_LARGE = 413
STATUS_TOO_SLOW = 408

# What a client is told; it never names another user or a number.
PUBLIC_TEXT = {
    STATUS_TOO_MANY: "Too many requests. Try again later.",
    STATUS_TOO_LARGE: "The answer is larger than the service gives.",
    STATUS_TOO_SLOW: "The answer took too long to send.",
}

# name: (lowest, highest) allowed value of each limit.
BOUNDS: dict[str, tuple[int, int]] = {
    "user_per_minute": (1, 6_000),
    "global_per_minute": (1, 60_000),
    "user_concurrent": (1, 64),
    "global_concurrent": (1, 1_024),
    "max_bytes": (1, 10 * 1024**3),
    "stream_seconds": (1, 3_600),
    "original_daily": (1, 100_000),
}


@dataclass(frozen=True)
class Limits:
    """The numbers; the defaults are cautious starting values.

    Attributes:
        user_per_minute: Requests one user may make in a minute.
        global_per_minute: Requests all users together may make in a minute.
        user_concurrent: Requests one user may have in progress.
        global_concurrent: Requests all users may have in progress.
        max_bytes: The most bytes of one answer.
        stream_seconds: The most seconds one answer may take to send.
        original_daily: Originals one user may take in 24 hours.
    """

    user_per_minute: int = 120
    global_per_minute: int = 1_200
    user_concurrent: int = 6
    global_concurrent: int = 64
    max_bytes: int = 100 * 1024 * 1024
    stream_seconds: int = 300
    original_daily: int = 100


def check_limits(
    raw: Mapping[str, object],
) -> tuple[Limits, list[tuple[str, str]]]:
    """Read the limits from a table; return them and the problems.

    A value that is not allowed is left at its default and reported as
    ``(name, message)``; a name that is not a limit is reported as well.
    """
    problems: list[tuple[str, str]] = []
    values: dict[str, int] = {}
    for name, value in raw.items():
        if name not in BOUNDS:
            allowed = ", ".join(f"'{n}'" for n in BOUNDS)
            problems.append(
                (name, f"is not a limit; expected one of {allowed}")
            )
            continue
        low, high = BOUNDS[name]
        if (
            isinstance(value, int)
            and not isinstance(value, bool)
            and low <= value <= high
        ):
            values[name] = value
        else:
            problems.append(
                (name, f"must be a whole number from {low} to {high}")
            )
    limits = Limits(**values)
    for each, total in (
        ("user_per_minute", "global_per_minute"),
        ("user_concurrent", "global_concurrent"),
    ):
        if getattr(limits, each) > getattr(limits, total):
            problems.append((each, f"must not be above '{total}'"))
    return limits, problems


class Clock(Protocol):
    """Two clocks: one that only moves forward, and the time of day."""

    def monotonic(self) -> float:
        """Return seconds that never go back; for rates and streams."""
        ...

    def wall(self) -> float:
        """Return seconds since the epoch; for the 24-hour window."""
        ...


class SystemClock:
    """The real clocks."""

    def monotonic(self) -> float:
        """Return the monotonic clock."""
        return time.monotonic()

    def wall(self) -> float:
        """Return the time of day."""
        return time.time()


class LimitError(Exception):
    """A request is refused because a limit is reached.

    Attributes:
        status: The HTTP status to answer with.
        reason: A short lowercase code, as written to the audit chain.
        retry_after: Whole seconds after which asking again can work; at
            least 1.
    """

    def __init__(self, status: int, reason: str, retry_after: int = 1) -> None:
        """Keep the status, the reason code and the wait."""
        super().__init__(PUBLIC_TEXT[status])
        self.status = status
        self.reason = reason
        self.retry_after = max(1, retry_after)


class _Bucket:
    """Requests that may still be made now; they come back at a steady pace."""

    def __init__(self, per_minute: int, now: float) -> None:
        self.rate = per_minute / 60.0
        self.capacity = float(max(1, per_minute // BURST_PART))
        self.tokens = self.capacity
        self.stamp = now

    def refill(self, now: float) -> None:
        elapsed = max(0.0, now - self.stamp)
        self.tokens = min(self.capacity, self.tokens + elapsed * self.rate)
        self.stamp = now

    def wait(self) -> int:
        """Return the seconds until one request may be made."""
        return math.ceil((1.0 - self.tokens) / self.rate)

    def full(self) -> bool:
        return self.tokens >= self.capacity


class _User:
    def __init__(self, limits: Limits, now: float) -> None:
        self.bucket = _Bucket(limits.user_per_minute, now)
        self.active = 0
        self.originals: deque[float] = deque()

    def idle(self) -> bool:
        return self.active == 0 and not self.originals and self.bucket.full()


@dataclass(frozen=True)
class Usage:
    """What one user has taken from the daily allowance.

    Attributes:
        used: Originals taken in the last 24 hours.
        left: Originals still allowed; never below zero.
    """

    used: int
    left: int


class Permit:
    """A request that was admitted; use it as a context manager.

    Leaving the ``with`` block gives back the place of the request. While
    the answer is sent, call :meth:`send` with the size of every piece.
    """

    def __init__(self, limiter: Limiter, who: str, started: float) -> None:
        """Hold the place of one request."""
        self._limiter = limiter
        self._who = who
        self._started = started
        self._sent = 0
        self._open = True

    def __enter__(self) -> Permit:
        """Return the permit."""
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        """Give back the place of the request."""
        self.release()

    def release(self) -> None:
        """Give back the place of the request; calling it again does nothing."""
        if self._open:
            self._open = False
            self._limiter.finish(self._who)

    def check_size(self, total: int) -> None:
        """Refuse before sending when the whole answer is known to be too big.

        Raises:
            LimitError: ``total`` is above ``max_bytes``.
        """
        if total > self._limiter.limits.max_bytes:
            raise LimitError(STATUS_TOO_LARGE, REASON_TOO_LARGE)

    def send(self, size: int) -> None:
        """Count ``size`` more bytes of the answer.

        Raises:
            LimitError: The answer is above ``max_bytes`` or has taken longer
                than ``stream_seconds``; the caller stops sending.
        """
        self._sent += size
        self.check_size(self._sent)
        elapsed = self._limiter.clock.monotonic() - self._started
        if elapsed > self._limiter.limits.stream_seconds:
            raise LimitError(STATUS_TOO_SLOW, REASON_TOO_SLOW)


class Limiter:
    """The limits of the service, shared by every request."""

    def __init__(
        self,
        limits: Limits | None = None,
        *,
        log: AuditLog | None = None,
        clock: Clock | None = None,
    ) -> None:
        """Start with nobody having taken anything.

        Args:
            limits: The numbers; the defaults when not given.
            log: Where refusals are written; without it they are not written.
            clock: The clocks; the real ones when not given.
        """
        self.limits = limits or Limits()
        self.clock: Clock = clock or SystemClock()
        self._log = log
        self._lock = threading.Lock()
        now = self.clock.monotonic()
        self._users: dict[str, _User] = {}
        self._global = _Bucket(self.limits.global_per_minute, now)
        self._active = 0
        self._noted: dict[tuple[str, str], float] = {}
        self._pruned = now

    def seed(self, records: Iterable[Record]) -> int:
        """Count the originals already served in the last 24 hours.

        Call it once at start with the records of the audit chain, so a
        restart does not give everyone a fresh allowance. Returns how many
        records counted.
        """
        wall = self.clock.wall()
        counted = 0
        with self._lock:
            for record in records:
                if not _is_served_original(record):
                    continue
                moment = _seconds(record.time)
                if moment <= wall - DAY_SECONDS:
                    continue
                self._user(record.who).originals.append(moment)
                counted += 1
        return counted

    def admit(
        self,
        who: str,
        kind: str = KIND_READ,
        *,
        item: str = "-",
        level: str = "-",
    ) -> Permit:
        """Admit one request, or refuse it.

        Args:
            who: The user name as the roster knows it.
            kind: ``read`` or ``original``; only an original counts against
                the daily allowance.
            item: The ID of the item, for the audit record of a refusal.
            level: The level of the item, for the same record.

        Raises:
            LimitError: A limit is reached; nothing was used up.
            ValueError: ``who`` is empty or ``kind`` is not known.
        """
        if not who or kind not in KINDS:
            raise ValueError("A request needs a user name and a known kind.")
        try:
            return self._decide(who, kind)
        except LimitError as error:
            self._note(who, kind, item, level, error)
            raise

    def usage(self, who: str) -> Usage:
        """Return what ``who`` has taken in the last 24 hours."""
        wall = self.clock.wall()
        with self._lock:
            user = self._users.get(who)
            used = 0
            if user is not None:
                self._drop_old(user, wall)
                used = len(user.originals)
        return Usage(used, max(0, self.limits.original_daily - used))

    def users(self) -> int:
        """Return how many users are remembered."""
        with self._lock:
            return len(self._users)

    def finish(self, who: str) -> None:
        """Give back the place of one request; :class:`Permit` calls it."""
        with self._lock:
            user = self._users.get(who)
            if user is not None and user.active > 0:
                user.active -= 1
                self._active = max(0, self._active - 1)

    def _decide(self, who: str, kind: str) -> Permit:
        now = self.clock.monotonic()
        wall = self.clock.wall()
        with self._lock:
            self._prune(now, wall)
            user = self._user(who)
            user.bucket.refill(now)
            self._global.refill(now)
            self._drop_old(user, wall)
            self._check(user, kind, wall)
            user.bucket.tokens -= 1.0
            self._global.tokens -= 1.0
            user.active += 1
            self._active += 1
            if kind == KIND_ORIGINAL:
                user.originals.append(wall)
        return Permit(self, who, now)

    def _check(self, user: _User, kind: str, wall: float) -> None:
        """Raise when any limit is reached; change nothing."""
        limits = self.limits
        if (
            kind == KIND_ORIGINAL
            and len(user.originals) >= limits.original_daily
        ):
            wait = math.ceil(user.originals[0] + DAY_SECONDS - wall)
            raise LimitError(STATUS_TOO_MANY, REASON_DAILY, wait)
        if user.bucket.tokens < 1.0:
            raise LimitError(
                STATUS_TOO_MANY, REASON_USER_RATE, user.bucket.wait()
            )
        if user.active >= limits.user_concurrent:
            raise LimitError(STATUS_TOO_MANY, REASON_USER_BUSY)
        if self._global.tokens < 1.0:
            raise LimitError(
                STATUS_TOO_MANY, REASON_GLOBAL_RATE, self._global.wait()
            )
        if self._active >= limits.global_concurrent:
            raise LimitError(STATUS_TOO_MANY, REASON_GLOBAL_BUSY)

    def _user(self, who: str) -> _User:
        user = self._users.get(who)
        if user is None:
            user = _User(self.limits, self.clock.monotonic())
            self._users[who] = user
        return user

    @staticmethod
    def _drop_old(user: _User, wall: float) -> None:
        while user.originals and user.originals[0] <= wall - DAY_SECONDS:
            user.originals.popleft()

    def _prune(self, now: float, wall: float) -> None:
        if now - self._pruned < PRUNE_SECONDS:
            return
        self._pruned = now
        for who in list(self._users):
            user = self._users[who]
            user.bucket.refill(now)
            self._drop_old(user, wall)
            if user.idle():
                del self._users[who]
        for key in list(self._noted):
            if now - self._noted[key] >= AUDIT_REFUSAL_SECONDS:
                del self._noted[key]

    def _note(
        self, who: str, kind: str, item: str, level: str, error: LimitError
    ) -> None:
        """Write a refusal to the audit chain, at most once a minute each."""
        if self._log is None:
            return
        now = self.clock.monotonic()
        key = (who, error.reason)
        with self._lock:
            last = self._noted.get(key)
            if last is not None and now - last < AUDIT_REFUSAL_SECONDS:
                return
            self._noted[key] = now
        try:
            self._log.record(
                Entry(who, kind, item, level, RESULT_REFUSED, error.reason)
            )
        except AuditError:
            # The request is refused anyway; a refusal never needs the audit.
            return


def _is_served_original(record: Record) -> bool:
    return record.result == RESULT_SERVED and record.action == KIND_ORIGINAL


def _seconds(text: str) -> float:
    """Return the epoch seconds of an audit time (``...T08:15:30Z``)."""
    return (
        datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ")
        .replace(tzinfo=UTC)
        .timestamp()
    )


def daily_counts(records: Iterable[Record], wall: float) -> dict[str, int]:
    """Return the originals each user took in the 24 hours before ``wall``."""
    counts: dict[str, int] = {}
    for record in records:
        if _is_served_original(record) and _seconds(record.time) > (
            wall - DAY_SECONDS
        ):
            counts[record.who] = counts.get(record.who, 0) + 1
    return counts
