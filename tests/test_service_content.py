"""Tests for the content update of the login service (Issue #234).

The service reads a checkout of the content repository; this keeps it at the
configured branch. Threat T14 of ``docs/threat-models/hosted-service.md``:
only that branch, only fast-forwards, nothing from the repository is run, and
a failed update leaves the old content in place and marks it stale. Most
tests use real git in temporary folders; the rest use a fake git.
"""

import io
import os
import shutil
import subprocess
import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from test_service import config_with

from csarc_skypiea.cli import main
from csarc_skypiea.config import ConfigError, load_config
from csarc_skypiea.service import ServiceServer
from csarc_skypiea.service_content import (
    GIT_TIMEOUT,
    MAX_INTERVAL,
    MIN_INTERVAL,
    REASON_FETCH_FAILED,
    REASON_LOCAL_CHANGES,
    REASON_NO_GIT,
    REASON_NOT_A_CHECKOUT,
    REASON_NOT_FAST_FORWARD,
    REASON_TEXT,
    REASON_TIMEOUT,
    REASON_UNEXPECTED,
    REASON_WRONG_BRANCH,
    ContentError,
    ContentUpdater,
    GitMissingError,
    GitResult,
    GitTimeoutError,
    WorkspaceUpdate,
    check_branch,
    check_interval,
    run_git,
    update_checkout,
)


@pytest.fixture(autouse=True)
def git_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make git ignore the user's own configuration and name a committer."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for who in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{who}_NAME", "Test Person")
        monkeypatch.setenv(f"GIT_{who}_EMAIL", "test@example.invalid")


def git(folder: Path, *args: str) -> str:
    done = subprocess.run(  # noqa: S603
        ["git", "-C", str(folder), *args],  # noqa: S607
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout.strip()


@dataclass
class Repos:
    origin: Path
    work: Path
    checkout: Path

    def push(self, name: str, text: str, branch: str = "main") -> None:
        """Commit ``name`` in the working clone and push it to ``branch``."""
        (self.work / name).write_text(text, encoding="utf-8")
        git(self.work, "add", name)
        git(self.work, "commit", "-q", "-m", f"change {name}")
        git(self.work, "push", "-q", "origin", f"HEAD:refs/heads/{branch}")

    def head(self, folder: Path | None = None) -> str:
        return git(folder or self.checkout, "rev-parse", "HEAD")


@pytest.fixture
def repos(tmp_path: Path) -> Repos:
    origin = tmp_path / "origin.git"
    work = tmp_path / "work"
    checkout = tmp_path / "checkout"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    git(tmp_path, "init", "-q", "-b", "main", str(work))
    git(work, "remote", "add", "origin", str(origin))
    created = Repos(origin, work, checkout)
    created.push("a.md", "first\n")
    git(tmp_path, "clone", "-q", str(origin), str(checkout))
    return created


def update(repos: Repos, branch: str = "main") -> WorkspaceUpdate:
    return update_checkout("team", repos.checkout, branch)


# The update.


def test_a_new_commit_on_main_is_pulled(repos: Repos) -> None:
    repos.push("b.md", "second\n")
    result = update(repos)
    assert result == WorkspaceUpdate("team", True, True, repos.head()[:12], "")
    assert (repos.checkout / "b.md").read_text() == "second\n"
    assert repos.head() == repos.head(repos.work)


def test_nothing_new_changes_nothing(repos: Repos) -> None:
    before = repos.head()
    result = update(repos)
    assert result.ok
    assert not result.changed
    assert result.head == before[:12]
    assert repos.head() == before


def test_only_the_configured_branch_is_fetched(repos: Repos) -> None:
    git(repos.work, "checkout", "-q", "-b", "other")
    repos.push("other.md", "elsewhere\n", branch="other")
    git(repos.work, "tag", "v1")
    git(repos.work, "checkout", "-q", "main")
    git(repos.work, "push", "-q", "origin", "v1")
    repos.push("b.md", "second\n")
    assert update(repos).ok
    refs = git(repos.checkout, "for-each-ref", "--format=%(refname)").split()
    assert "refs/remotes/origin/main" in refs
    assert not any(ref.endswith("/other") for ref in refs)
    assert git(repos.checkout, "tag") == ""
    assert not (repos.checkout / "other.md").exists()


def test_a_checkout_on_another_branch_is_left_alone(repos: Repos) -> None:
    git(repos.checkout, "checkout", "-q", "-b", "side")
    repos.push("b.md", "second\n")
    before = repos.head()
    result = update(repos)
    assert (result.ok, result.reason) == (False, REASON_WRONG_BRANCH)
    assert repos.head() == before
    assert not (repos.checkout / "b.md").exists()


def test_a_detached_checkout_is_left_alone(repos: Repos) -> None:
    git(repos.checkout, "checkout", "-q", "--detach")
    result = update(repos)
    assert (result.ok, result.reason) == (False, REASON_WRONG_BRANCH)


def test_local_changes_stop_the_update(repos: Repos) -> None:
    (repos.checkout / "a.md").write_text("edited here\n")
    repos.push("b.md", "second\n")
    result = update(repos)
    assert (result.ok, result.reason) == (False, REASON_LOCAL_CHANGES)
    assert (repos.checkout / "a.md").read_text() == "edited here\n"
    assert not (repos.checkout / "b.md").exists()


def test_a_rewritten_history_is_not_followed(repos: Repos) -> None:
    repos.push("b.md", "second\n")
    assert update(repos).ok
    served = repos.head()
    git(repos.work, "reset", "-q", "--hard", "HEAD~1")
    (repos.work / "evil.md").write_text("rewritten\n")
    git(repos.work, "add", "evil.md")
    git(repos.work, "commit", "-q", "-m", "rewrite")
    git(repos.work, "push", "-q", "--force", "origin", "HEAD:refs/heads/main")
    result = update(repos)
    assert (result.ok, result.reason) == (False, REASON_NOT_FAST_FORWARD)
    assert repos.head() == served
    assert not (repos.checkout / "evil.md").exists()
    assert (repos.checkout / "b.md").exists()


def test_a_checkout_with_commits_of_its_own_is_not_moved(
    repos: Repos,
) -> None:
    (repos.checkout / "mine.md").write_text("mine\n")
    git(repos.checkout, "add", "mine.md")
    git(repos.checkout, "commit", "-q", "-m", "mine")
    mine = repos.head()
    repos.push("b.md", "second\n")
    result = update(repos)
    assert (result.ok, result.reason) == (False, REASON_NOT_FAST_FORWARD)
    assert repos.head() == mine


def test_a_folder_that_is_not_a_checkout_is_refused(tmp_path: Path) -> None:
    folder = tmp_path / "plain"
    folder.mkdir()
    result = update_checkout("team", folder, "main")
    assert (result.ok, result.reason) == (False, REASON_NOT_A_CHECKOUT)
    assert not (folder / ".git").exists()
    missing = update_checkout("team", tmp_path / "gone", "main")
    assert missing.reason == REASON_NOT_A_CHECKOUT


def test_a_branch_the_remote_does_not_have_fails_the_fetch(
    repos: Repos,
) -> None:
    git(repos.checkout, "checkout", "-q", "-b", "release")
    result = update(repos, "release")
    assert (result.ok, result.reason) == (False, REASON_FETCH_FAILED)


def test_a_hook_in_the_checkout_is_not_run(
    repos: Repos, tmp_path: Path
) -> None:
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    marker = tmp_path / "hook-ran"
    for name in ("post-merge", "post-checkout", "reference-transaction"):
        hook = hooks / name
        hook.write_text(f"#!/bin/sh\ntouch '{marker}'\n")
        hook.chmod(0o755)
    git(repos.checkout, "config", "core.hooksPath", str(hooks))
    repos.push("b.md", "second\n")
    # The same hooks do run when git is called without the safe switches.
    control = tmp_path / "control"
    git(tmp_path, "clone", "-q", str(repos.origin), str(control))
    git(control, "reset", "-q", "--hard", "HEAD~1")
    git(control, "config", "core.hooksPath", str(hooks))
    git(control, "merge", "--ff-only", "-q", "origin/main")
    assert marker.exists()
    marker.unlink()
    assert update(repos).ok
    assert (repos.checkout / "b.md").exists()
    assert not marker.exists()


def test_a_submodule_in_the_content_is_not_fetched(
    repos: Repos, tmp_path: Path
) -> None:
    other = tmp_path / "other.git"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(other))
    (repos.work / ".gitmodules").write_text(
        f'[submodule "x"]\n\tpath = x\n\turl = {other}\n'
    )
    git(repos.work, "add", ".gitmodules")
    git(repos.work, "commit", "-q", "-m", "modules")
    git(repos.work, "push", "-q", "origin", "main")
    assert update(repos).ok
    assert not (repos.checkout / "x").exists()
    assert not (repos.checkout / ".git" / "modules").exists()


def test_git_is_started_from_a_list_with_hooks_off_and_no_prompt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, object] = {}

    def fake_run(
        command: list[str], **kwargs: object
    ) -> subprocess.CompletedProcess[str]:
        seen["command"] = command
        seen["kwargs"] = kwargs
        return subprocess.CompletedProcess(command, 0, "out", "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    result = run_git(tmp_path, ["status"])
    assert result == GitResult(0, "out")
    command = seen["command"]
    assert isinstance(command, list)
    assert command[:3] == ["git", "-C", str(tmp_path)]
    assert f"core.hooksPath={os.devnull}" in command
    assert "submodule.recurse=false" in command
    assert command[-1] == "status"
    kwargs = seen["kwargs"]
    assert isinstance(kwargs, dict)
    assert not kwargs.get("shell")
    assert kwargs["stdin"] is subprocess.DEVNULL
    assert kwargs["timeout"] == GIT_TIMEOUT
    env = kwargs["env"]
    assert isinstance(env, dict)
    assert env["GIT_TERMINAL_PROMPT"] == "0"


def test_a_slow_git_and_a_missing_git_are_told_apart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def slow(command: list[str], **kwargs: object) -> None:
        raise subprocess.TimeoutExpired(command, 1)

    monkeypatch.setattr(subprocess, "run", slow)
    with pytest.raises(GitTimeoutError):
        run_git(tmp_path, ["status"])

    def missing(command: list[str], **kwargs: object) -> None:
        raise FileNotFoundError

    monkeypatch.setattr(subprocess, "run", missing)
    with pytest.raises(GitMissingError):
        run_git(tmp_path, ["status"])


# Staleness.


class Clock:
    """A UTC clock the test moves by hand."""

    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


def test_content_that_was_never_checked_is_stale(repos: Repos) -> None:
    updater = ContentUpdater([("team", repos.checkout)])
    status = updater.status()
    assert status.stale
    assert status.checked is None
    assert status.updated is None


def test_a_fresh_check_is_not_stale(repos: Repos) -> None:
    updater = ContentUpdater([("team", repos.checkout)])
    status = updater.refresh()
    assert not status.stale
    assert status.checked == status.updated
    assert status.updates == (
        WorkspaceUpdate("team", True, False, repos.head()[:12], ""),
    )


def test_a_failed_fetch_keeps_the_old_content_and_marks_it_stale(
    repos: Repos, tmp_path: Path
) -> None:
    updater = ContentUpdater([("team", repos.checkout)])
    assert not updater.refresh().stale
    before = repos.head()
    moved = tmp_path / "origin.moved"
    repos.origin.rename(moved)
    status = updater.refresh()
    assert status.stale
    assert status.updates[0].reason == REASON_FETCH_FAILED
    assert not status.updates[0].ok
    assert repos.head() == before
    assert (repos.checkout / "a.md").read_text() == "first\n"
    assert status.checked is not None
    assert status.updated is not None
    assert status.updated <= status.checked
    moved.rename(repos.origin)
    assert not updater.refresh().stale


def test_a_later_success_clears_the_stale_mark(repos: Repos) -> None:
    git(repos.checkout, "checkout", "-q", "-b", "side")
    updater = ContentUpdater([("team", repos.checkout)])
    assert updater.refresh().stale
    git(repos.checkout, "checkout", "-q", "main")
    repos.push("b.md", "second\n")
    status = updater.refresh()
    assert not status.stale
    assert (repos.checkout / "b.md").exists()


def test_content_without_a_check_for_three_intervals_is_stale(
    repos: Repos,
) -> None:
    clock = Clock(datetime(2026, 12, 30, 8, 0, tzinfo=UTC))
    updater = ContentUpdater(
        [("team", repos.checkout)], interval=100, clock=clock
    )
    assert not updater.refresh().stale
    clock.now += timedelta(seconds=300)
    assert not updater.status().stale
    clock.now += timedelta(seconds=1)
    assert updater.status().stale
    updater.refresh()
    assert not updater.status().stale


def test_one_failing_workspace_makes_the_whole_content_stale(
    repos: Repos, tmp_path: Path
) -> None:
    plain = tmp_path / "plain"
    plain.mkdir()
    updater = ContentUpdater([("team", repos.checkout), ("mine", plain)])
    status = updater.refresh()
    assert status.stale
    assert [(u.workspace, u.ok) for u in status.updates] == [
        ("team", True),
        ("mine", False),
    ]
    assert status.updated is None


# What the status never holds.


class FakeGit:
    """A git that answers each command by its first word."""

    def __init__(self, **answers: object) -> None:
        self.answers = answers
        self.calls: list[list[str]] = []

    def __call__(self, folder: Path, args: Sequence[str]) -> GitResult:
        self.calls.append(list(args))
        answer = self.answers.get(args[0])
        if isinstance(answer, Exception):
            raise answer
        if answer is None:
            return GitResult(0, "")
        assert isinstance(answer, GitResult)
        return answer


def fake_folder(tmp_path: Path) -> Path:
    folder = tmp_path / "fake"
    (folder / ".git").mkdir(parents=True)
    return folder


def on_main(**answers: object) -> FakeGit:
    return FakeGit(**{"symbolic-ref": GitResult(0, "main\n")}, **answers)


def test_git_output_never_reaches_the_status(tmp_path: Path) -> None:
    leaked = "https://user:s3cret-token@example.invalid/x.git"
    fake = on_main(fetch=GitResult(128, f"fatal: unable to access '{leaked}'"))
    updater = ContentUpdater([("team", fake_folder(tmp_path))], git=fake)
    status = updater.refresh()
    assert status.updates[0].reason == REASON_FETCH_FAILED
    assert "s3cret" not in repr(status)
    assert "example.invalid" not in repr(status)


def test_an_unexpected_error_is_a_reason_code_not_its_text(
    tmp_path: Path,
) -> None:
    fake = on_main(fetch=RuntimeError("password=hunter2"))
    updater = ContentUpdater([("team", fake_folder(tmp_path))], git=fake)
    status = updater.refresh()
    assert status.updates[0].reason == REASON_UNEXPECTED
    assert "hunter2" not in repr(status)
    assert status.stale


def test_a_timeout_and_a_missing_git_are_reasons(tmp_path: Path) -> None:
    folder = fake_folder(tmp_path)
    slow = on_main(fetch=GitTimeoutError())
    assert update_checkout("t", folder, "main", slow).reason == REASON_TIMEOUT
    none = FakeGit(**{"symbolic-ref": GitMissingError()})
    assert update_checkout("t", folder, "main", none).reason == REASON_NO_GIT


def test_every_reason_has_a_text() -> None:
    for reason in (
        REASON_FETCH_FAILED,
        REASON_LOCAL_CHANGES,
        REASON_NO_GIT,
        REASON_NOT_A_CHECKOUT,
        REASON_NOT_FAST_FORWARD,
        REASON_TIMEOUT,
        REASON_UNEXPECTED,
        REASON_WRONG_BRANCH,
    ):
        assert REASON_TEXT[reason]


def test_git_is_called_with_a_list_and_only_for_the_one_branch(
    tmp_path: Path,
) -> None:
    sha = "a" * 40
    fake = on_main(
        **{
            "status": GitResult(0, ""),
            "rev-parse": GitResult(0, sha + "\n"),
        }
    )
    update_checkout("t", fake_folder(tmp_path), "main", fake)
    fetches = [c for c in fake.calls if c[0] == "fetch"]
    assert len(fetches) == 1
    assert fetches[0][-2:] == [
        "origin",
        "+refs/heads/main:refs/remotes/origin/main",
    ]
    assert "--no-tags" in fetches[0]
    assert "--no-recurse-submodules" in fetches[0]
    assert all(isinstance(part, str) for call in fake.calls for part in call)


# The names and numbers that are allowed.


@pytest.mark.parametrize("name", ["main", "release/1.2", "dev-m11", "a_b.c"])
def test_a_plain_branch_name_is_accepted(name: str) -> None:
    assert check_branch(name) == name


@pytest.mark.parametrize(
    "name",
    [
        "",
        "-x",
        "--upload-pack=x",
        "a..b",
        "a b",
        "a;b",
        "$(x)",
        "`x`",
        "main.lock",
        "a//b",
        "/a",
        "a/",
        ".hidden",
        "x/.y",
        "a@{1}",
        "ü",
        "a" * 101,
        "a\nb",
    ],
)
def test_a_branch_name_that_is_not_plain_is_refused(name: str) -> None:
    with pytest.raises(ContentError, match="not a branch name"):
        check_branch(name)


@pytest.mark.parametrize("seconds", [MIN_INTERVAL, 300, MAX_INTERVAL])
def test_an_allowed_interval_is_accepted(seconds: int) -> None:
    assert check_interval(seconds) == seconds


@pytest.mark.parametrize("seconds", [0, 59, 86401, -60, True, 1.5, "300", None])
def test_an_interval_out_of_range_is_refused(seconds: object) -> None:
    with pytest.raises(ContentError, match="60 to 86400"):
        check_interval(seconds)  # ty: ignore[invalid-argument-type]


def test_the_updater_refuses_a_bad_branch(tmp_path: Path) -> None:
    with pytest.raises(ContentError):
        ContentUpdater([("t", tmp_path)], "-x")
    with pytest.raises(ContentError):
        update_checkout("t", tmp_path, "a b")


# The background thread.


def test_the_thread_updates_again_and_stops(tmp_path: Path) -> None:
    sha = "b" * 40
    fake = on_main(
        **{"status": GitResult(0, ""), "rev-parse": GitResult(0, sha + "\n")}
    )
    updater = ContentUpdater(
        [("team", fake_folder(tmp_path))], interval=0.02, git=fake
    )
    updater.start()
    deadline = time.monotonic() + 10
    while (
        sum(1 for c in fake.calls if c[0] == "fetch") < 3
        and time.monotonic() < deadline
    ):
        time.sleep(0.01)
    updater.stop()
    assert sum(1 for c in fake.calls if c[0] == "fetch") >= 3
    after = len(fake.calls)
    time.sleep(0.1)
    assert len(fake.calls) == after
    assert not any(t.name == "content-update" for t in threading.enumerate())


def test_the_thread_cannot_be_started_twice(tmp_path: Path) -> None:
    fake = on_main(fetch=GitResult(1, ""))
    updater = ContentUpdater(
        [("team", fake_folder(tmp_path))], interval=60, git=fake
    )
    updater.start()
    try:
        with pytest.raises(RuntimeError, match="already running"):
            updater.start()
    finally:
        updater.stop()


def test_each_result_comes_with_the_one_before(tmp_path: Path) -> None:
    seen: list[tuple[WorkspaceUpdate, WorkspaceUpdate | None]] = []
    fake = on_main(fetch=GitResult(1, ""))
    updater = ContentUpdater(
        [("team", fake_folder(tmp_path))],
        git=fake,
        on_result=lambda now, before: seen.append((now, before)),
    )
    updater.refresh()
    updater.refresh()
    assert seen[0][1] is None
    assert seen[1][1] == seen[0][0]
    assert seen[1][0].reason == REASON_FETCH_FAILED


# The setting.


def test_the_content_settings_have_defaults(tmp_path: Path) -> None:
    config = load_config(config_with(tmp_path, ""))
    assert config.service.content_branch == "main"
    assert config.service.content_interval is None


def test_the_content_settings_are_read(tmp_path: Path) -> None:
    text = '[service]\ncontent_branch = "release/1"\ncontent_interval = 300\n'
    config = load_config(config_with(tmp_path, text))
    assert config.service.content_branch == "release/1"
    assert config.service.content_interval == 300


@pytest.mark.parametrize(
    ("text", "where"),
    [
        ('content_branch = "-x"', "service.content_branch"),
        ('content_branch = "a b"', "service.content_branch"),
        ("content_branch = 5", "service.content_branch"),
        ("content_interval = 59", "service.content_interval"),
        ("content_interval = 100000", "service.content_interval"),
        ('content_interval = "300"', "service.content_interval"),
        ("content_interval = true", "service.content_interval"),
    ],
)
def test_a_bad_content_setting_is_refused(
    tmp_path: Path, text: str, where: str
) -> None:
    with pytest.raises(ConfigError) as caught:
        load_config(config_with(tmp_path, f"[service]\n{text}\n"))
    assert any(i.location.startswith(where) for i in caught.value.issues)


# The commands.


def run_main(config: Path, notes: Path, *args: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    status = main(
        ["--config", str(config), "--notes", str(notes), *args],
        stdout=out,
        stderr=err,
        stdin=io.StringIO(),
    )
    return status, out.getvalue(), err.getvalue()


def test_the_command_updates_the_checkout_once(
    tmp_path: Path, repos: Repos
) -> None:
    config = config_with(tmp_path, "")
    repos.push("b.md", "second\n")
    status, out, err = run_main(
        config, repos.checkout, "service-content", "update"
    )
    assert status == 0, err
    assert out.splitlines()[0].startswith("workspace: ")
    assert "updated" in out
    assert (repos.checkout / "b.md").exists()
    status, out, _ = run_main(
        config, repos.checkout, "service-content", "update"
    )
    assert status == 0
    assert "already up to date" in out


def test_the_command_exits_1_and_says_why(tmp_path: Path, repos: Repos) -> None:
    config = config_with(tmp_path, "")
    git(repos.checkout, "checkout", "-q", "-b", "side")
    status, out, err = run_main(
        config, repos.checkout, "service-content", "update"
    )
    assert status == 1
    assert "not on the configured branch" in err
    assert "OK" not in out


def test_the_command_follows_the_configured_branch(
    tmp_path: Path, repos: Repos
) -> None:
    config = config_with(tmp_path, '[service]\ncontent_branch = "release"\n')
    git(repos.checkout, "checkout", "-q", "-b", "release")
    repos.push("r.md", "release\n", branch="release")
    git(repos.checkout, "branch", "-q", "--set-upstream-to=origin/main")
    status, _, err = run_main(
        config, repos.checkout, "service-content", "update"
    )
    assert status == 0, err
    assert (repos.checkout / "r.md").exists()


def test_serve_updates_the_content_when_an_interval_is_set(
    tmp_path: Path,
    repos: Repos,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    key = tmp_path / "gateway.pub"
    key.write_text("not a real key\n")
    monkeypatch.setattr(
        ServiceServer,
        "serve_forever",
        lambda self, *args, **kwargs: (_ for _ in ()).throw(KeyboardInterrupt),
    )
    repos.push("b.md", "second\n")
    config = config_with(
        tmp_path, f'[service]\ngateway_key = "{key}"\ncontent_interval = 60\n'
    )
    status, out, err = run_main(config, repos.checkout, "serve", "--port", "0")
    assert status == 0, err
    assert "updated from branch 'main' every 60 seconds" in out
    assert "OK: Stopped the service." in out
    assert (repos.checkout / "b.md").exists()


def test_serve_does_not_update_without_an_interval(
    tmp_path: Path,
    repos: Repos,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    key = tmp_path / "gateway.pub"
    key.write_text("not a real key\n")
    monkeypatch.setattr(
        ServiceServer,
        "serve_forever",
        lambda self, *args, **kwargs: (_ for _ in ()).throw(KeyboardInterrupt),
    )
    started: list[bool] = []
    monkeypatch.setattr(
        ContentUpdater, "start", lambda self: started.append(True)
    )
    repos.push("b.md", "second\n")
    config = config_with(tmp_path, f'[service]\ngateway_key = "{key}"\n')
    status, out, _ = run_main(config, repos.checkout, "serve", "--port", "0")
    assert status == 0
    assert started == []
    assert "updated from branch" not in out
    assert not (repos.checkout / "b.md").exists()


def test_serve_reports_a_failing_update_and_keeps_the_old_content(
    tmp_path: Path,
    repos: Repos,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    key = tmp_path / "gateway.pub"
    key.write_text("not a real key\n")
    monkeypatch.setattr(
        ServiceServer,
        "serve_forever",
        lambda self, *args, **kwargs: (_ for _ in ()).throw(KeyboardInterrupt),
    )
    shutil.rmtree(repos.origin)
    config = config_with(
        tmp_path, f'[service]\ngateway_key = "{key}"\ncontent_interval = 60\n'
    )
    status, _, err = run_main(config, repos.checkout, "serve", "--port", "0")
    assert status == 0
    assert "WARNING" in err
    assert "could not be fetched" in err
    assert "The old content stays" in err
    assert (repos.checkout / "a.md").read_text() == "first\n"
