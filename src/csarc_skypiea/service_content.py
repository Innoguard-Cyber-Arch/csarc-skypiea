"""Keep the content the login service reads up to date, and say when it is not.

This is the fifth step of the second milestone of the
``hosted-service-and-public-demo`` ADR (Issue #234); the threat model is
``docs/threat-models/hosted-service.md`` (T14). The service reads a checkout
of the content repository. This module moves that checkout forward:

- Only the configured branch (``main`` by default) is fetched, and the
  checkout only ever fast-forwards to it. A remote history that was
  rewritten is not followed.
- Nothing from the content repository is run. Git is called with an
  argument list (no shell), with hooks switched off and without recursing
  into submodules, and it never asks for a credential. The credential is
  the host's read-only setting; this code never takes, stores or prints one.
- What goes into the status is a fixed reason code, never what git wrote:
  git's messages can hold a URL with a key in it.
- When an update fails, the old content stays in place and the status says
  it is stale. A later success clears the mark.
"""

import os
import re
import subprocess
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

DEFAULT_BRANCH = "main"
MIN_INTERVAL = 60
MAX_INTERVAL = 86400
# The interval the docs recommend; ``serve`` updates only when one is set.
RECOMMENDED_INTERVAL = 300
# The content counts as stale after this many intervals without a success.
STALE_AFTER_INTERVALS = 3
GIT_TIMEOUT = 120
REMOTE = "origin"

REASON_NOT_A_CHECKOUT = "not-a-checkout"
REASON_WRONG_BRANCH = "wrong-branch"
REASON_LOCAL_CHANGES = "local-changes"
REASON_FETCH_FAILED = "fetch-failed"
REASON_TIMEOUT = "timeout"
REASON_NOT_FAST_FORWARD = "not-fast-forward"
REASON_MERGE_FAILED = "merge-failed"
REASON_NO_GIT = "git-missing"
REASON_UNEXPECTED = "unexpected"
REASON_TEXT = {
    REASON_NOT_A_CHECKOUT: "the folder is not a git checkout",
    REASON_WRONG_BRANCH: "the checkout is not on the configured branch",
    REASON_LOCAL_CHANGES: "the checkout has changes that are not committed",
    REASON_FETCH_FAILED: "the branch could not be fetched",
    REASON_TIMEOUT: "git did not answer in time",
    REASON_NOT_FAST_FORWARD: (
        "the remote branch is not a fast-forward of the checkout; its "
        "history was rewritten or the checkout has other commits"
    ),
    REASON_MERGE_FAILED: "the fast-forward failed",
    REASON_NO_GIT: "git is not installed",
    REASON_UNEXPECTED: "an unexpected error stopped the update",
}

_BRANCH = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,99}")
_SHA = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")


class ContentError(Exception):
    """A setting of the content update is not allowed."""


class GitTimeoutError(Exception):
    """A git command did not finish in time."""


class GitMissingError(Exception):
    """The git program cannot be started."""


def check_branch(name: str) -> str:
    """Return ``name`` if it is a plain branch name.

    The name goes into a refspec and a git argument, so it is limited to
    letters, digits, ``.``, ``_``, ``-`` and ``/``, must not start with a
    dash, and must not hold ``..``, ``//``, ``@{`` or end in ``.lock`` or
    ``/``.

    Raises:
        ContentError: The name is not allowed.
    """
    bad = (
        not _BRANCH.fullmatch(name)
        or ".." in name
        or "//" in name
        or name.endswith(("/", ".lock", "."))
        or "/." in name
    )
    if bad:
        raise ContentError(
            f"'{name}' is not a branch name the content update accepts. "
            "Use letters, digits, '.', '_', '-' and '/'."
        )
    return name


def check_interval(seconds: int) -> int:
    """Return ``seconds`` if it is an allowed update interval.

    Raises:
        ContentError: It is not a whole number from 60 to 86400.
    """
    if (
        not isinstance(seconds, int)
        or isinstance(seconds, bool)
        or not MIN_INTERVAL <= seconds <= MAX_INTERVAL
    ):
        raise ContentError(
            f"The update interval must be from {MIN_INTERVAL} to "
            f"{MAX_INTERVAL} seconds."
        )
    return seconds


@dataclass(frozen=True)
class GitResult:
    """What a git command returned: its exit code and its standard output."""

    code: int
    out: str


class Git(Protocol):
    """Runs one git command in a folder; replaceable in tests."""

    def __call__(self, folder: Path, args: Sequence[str]) -> GitResult:
        """Run ``git <args>`` in ``folder``.

        Raises:
            GitTimeoutError: git did not finish in time.
            GitMissingError: git cannot be started.
        """
        ...


# Switches that apply to every command: no hooks, no recursion into
# submodules, no external transport helpers, objects are checked.
_SAFE = (
    "-c",
    f"core.hooksPath={os.devnull}",
    "-c",
    "core.fsmonitor=false",
    "-c",
    "submodule.recurse=false",
    "-c",
    "protocol.ext.allow=never",
    "-c",
    "transfer.fsckObjects=true",
)


def run_git(folder: Path, args: Sequence[str]) -> GitResult:
    """Run ``git`` in ``folder`` with the safe switches and a time limit."""
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["LC_ALL"] = "C"
    try:
        done = subprocess.run(  # noqa: S603
            ["git", "-C", str(folder), *_SAFE, *args],  # noqa: S607
            capture_output=True,
            text=True,
            timeout=GIT_TIMEOUT,
            env=env,
            check=False,
            stdin=subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired as error:
        raise GitTimeoutError from error
    except FileNotFoundError as error:
        raise GitMissingError from error
    return GitResult(done.returncode, done.stdout)


@dataclass(frozen=True)
class WorkspaceUpdate:
    """The result of updating one workspace folder.

    Attributes:
        workspace: The workspace name.
        ok: Whether the folder is now at the configured branch.
        changed: Whether the update moved the folder forward.
        head: The first 12 characters of the commit the folder is at, or
            empty when that is not known.
        reason: A reason code from ``REASON_TEXT`` when ``ok`` is false.
    """

    workspace: str
    ok: bool
    changed: bool = False
    head: str = ""
    reason: str = ""


def _failed(workspace: str, reason: str, head: str = "") -> WorkspaceUpdate:
    return WorkspaceUpdate(workspace, False, False, head, reason)


def _sha(result: GitResult) -> str | None:
    text = result.out.strip()
    return text if result.code == 0 and _SHA.fullmatch(text) else None


def update_checkout(
    workspace: str, folder: Path, branch: str, git: Git = run_git
) -> WorkspaceUpdate:
    """Fast-forward the checkout in ``folder`` to ``branch`` of ``origin``.

    The folder is left as it was when any step fails. Nothing git wrote is
    kept; only a reason code is.
    """
    branch = check_branch(branch)
    try:
        return _update(workspace, folder, branch, git)
    except GitTimeoutError:
        return _failed(workspace, REASON_TIMEOUT)
    except GitMissingError:
        return _failed(workspace, REASON_NO_GIT)
    except OSError:
        return _failed(workspace, REASON_NOT_A_CHECKOUT)


def _update(
    workspace: str, folder: Path, branch: str, git: Git
) -> WorkspaceUpdate:
    if not (folder / ".git").exists():
        return _failed(workspace, REASON_NOT_A_CHECKOUT)
    on = git(folder, ["symbolic-ref", "--short", "-q", "HEAD"])
    if on.code != 0 or on.out.strip() != branch:
        return _failed(workspace, REASON_WRONG_BRANCH)
    dirty = git(folder, ["status", "--porcelain", "--untracked-files=no"])
    if dirty.code != 0 or dirty.out.strip():
        return _failed(workspace, REASON_LOCAL_CHANGES)
    tracking = f"refs/remotes/{REMOTE}/{branch}"
    fetched = git(
        folder,
        [
            "fetch",
            "--no-tags",
            "--no-recurse-submodules",
            REMOTE,
            f"+refs/heads/{branch}:{tracking}",
        ],
    )
    if fetched.code != 0:
        return _failed(workspace, REASON_FETCH_FAILED)
    old = _sha(git(folder, ["rev-parse", "--verify", "HEAD"]))
    new = _sha(git(folder, ["rev-parse", "--verify", tracking]))
    if old is None or new is None:
        return _failed(workspace, REASON_FETCH_FAILED)
    if old == new:
        return WorkspaceUpdate(workspace, True, False, new[:12])
    ancestor = git(folder, ["merge-base", "--is-ancestor", old, new])
    if ancestor.code != 0:
        return _failed(workspace, REASON_NOT_FAST_FORWARD, old[:12])
    merged = git(folder, ["merge", "--ff-only", "--quiet", tracking])
    if merged.code != 0:
        return _failed(workspace, REASON_MERGE_FAILED, old[:12])
    now = _sha(git(folder, ["rev-parse", "--verify", "HEAD"]))
    if now != new:
        return _failed(workspace, REASON_MERGE_FAILED, old[:12])
    return WorkspaceUpdate(workspace, True, True, new[:12])


@dataclass(frozen=True)
class ContentStatus:
    """How fresh the content is.

    Attributes:
        stale: True when the content may be older than the branch: it was
            never checked, the last check failed, or no check succeeded for
            three intervals.
        checked: The UTC time of the last check, or None.
        updated: The UTC time of the last check that succeeded in every
            workspace, or None.
        updates: The result of each workspace in the last check.
    """

    stale: bool
    checked: str | None
    updated: str | None
    updates: tuple[WorkspaceUpdate, ...]


def _time(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _now() -> datetime:
    return datetime.now(UTC)


class ContentUpdater:
    """Updates the workspace folders now and then and keeps the status."""

    def __init__(
        self,
        targets: Sequence[tuple[str, Path]],
        branch: str = DEFAULT_BRANCH,
        interval: float = RECOMMENDED_INTERVAL,
        *,
        git: Git = run_git,
        clock: Callable[[], datetime] = _now,
        on_result: Callable[[WorkspaceUpdate, WorkspaceUpdate | None], None]
        | None = None,
    ) -> None:
        """Bind the folders and the branch.

        Args:
            targets: The workspace name and the checkout folder of each.
            branch: The branch to follow.
            interval: Seconds between updates; counts for the stale mark.
            git: Runs git; replaceable in tests.
            clock: The UTC clock.
            on_result: Called with each workspace's new result and its
                previous one (None the first time).

        Raises:
            ContentError: ``branch`` is not allowed.
        """
        self._targets = tuple(targets)
        self._branch = check_branch(branch)
        self._interval = interval
        self._git = git
        self._clock = clock
        self._on_result = on_result
        self._lock = threading.Lock()
        self._updates: tuple[WorkspaceUpdate, ...] = ()
        self._checked: datetime | None = None
        self._updated: datetime | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def refresh(self) -> ContentStatus:
        """Update every folder once and return the new status."""
        with self._lock:
            previous = {u.workspace: u for u in self._updates}
            results = []
            for name, folder in self._targets:
                try:
                    result = update_checkout(
                        name, folder, self._branch, self._git
                    )
                except Exception:
                    result = _failed(name, REASON_UNEXPECTED)
                results.append(result)
                if self._on_result is not None:
                    self._on_result(result, previous.get(name))
            self._updates = tuple(results)
            self._checked = self._clock()
            if all(r.ok for r in results):
                self._updated = self._checked
        return self.status()

    def status(self) -> ContentStatus:
        """Return how fresh the content is now."""
        now = self._clock()
        failed = any(not u.ok for u in self._updates)
        old = (
            self._updated is not None
            and (now - self._updated).total_seconds()
            > STALE_AFTER_INTERVALS * self._interval
        )
        stale = self._updated is None or failed or old
        return ContentStatus(
            stale,
            None if self._checked is None else _time(self._checked),
            None if self._updated is None else _time(self._updated),
            self._updates,
        )

    def start(self) -> None:
        """Update now, then every interval, in a background thread."""
        if self._thread is not None:
            raise RuntimeError("The content updater is already running.")
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._loop, name="content-update", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        """Stop the background thread and wait for it."""
        self._stop.set()
        if self._thread is not None:
            self._thread.join()
            self._thread = None

    def _loop(self) -> None:
        while True:
            self.refresh()
            if self._stop.wait(self._interval):
                return
