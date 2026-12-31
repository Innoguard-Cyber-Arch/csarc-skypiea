"""Tests for the limits of the login service (Issue #237).

Threats T3 and T12 of ``docs/threat-models/hosted-service.md``: a stolen
account that downloads everything, and a flood of requests. Every test uses
fake clocks, temporary folders and invented names.
"""

import io
import json
import threading
from datetime import UTC, datetime
from pathlib import Path

import pytest
from test_service import config_with

from csarc_skypiea.cli import main
from csarc_skypiea.config import ConfigError, load_config
from csarc_skypiea.service_audit import (
    AuditError,
    AuditLog,
    Entry,
    iter_records,
    verify,
)
from csarc_skypiea.service_limits import (
    BOUNDS,
    DAY_SECONDS,
    KIND_ORIGINAL,
    KIND_READ,
    PUBLIC_TEXT,
    Limiter,
    LimitError,
    Limits,
    check_limits,
    daily_counts,
)

START = datetime(2026, 12, 30, 8, 0, 0, tzinfo=UTC).timestamp()
DIGEST = "a" * 64


class Clock:
    """Fake clocks that move together."""

    def __init__(self) -> None:
        self.mono = 1000.0
        self.epoch = START

    def monotonic(self) -> float:
        return self.mono

    def wall(self) -> float:
        return self.epoch

    def wait(self, seconds: float) -> None:
        self.mono += seconds
        self.epoch += seconds


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def log(tmp_path: Path, clock: Clock) -> AuditLog:
    return AuditLog(
        tmp_path / "audit.jsonl",
        clock=lambda: datetime.fromtimestamp(clock.epoch, UTC),
    )


def limiter(
    clock: Clock, log: AuditLog | None = None, **limits: int
) -> Limiter:
    return Limiter(Limits(**limits), log=log, clock=clock)


def written(log: AuditLog) -> list[dict[str, str]]:
    if not log.path.exists():
        return []
    return [
        json.loads(line)
        for line in log.path.read_text(encoding="ascii").splitlines()
    ]


def refusal(call: Limiter, who: str = "alice", **kwargs: str) -> LimitError:
    with pytest.raises(LimitError) as caught:
        call.admit(who, **kwargs)
    return caught.value


def take(call: Limiter, who: str = "alice", count: int = 1) -> None:
    """Take ``count`` originals and give each place back at once."""
    for _ in range(count):
        with call.admit(who, KIND_ORIGINAL):
            pass


# The numbers.


def test_the_defaults_are_cautious_and_inside_the_bounds() -> None:
    limits = Limits()
    for name, (low, high) in BOUNDS.items():
        assert low <= getattr(limits, name) <= high
    assert limits.user_per_minute <= limits.global_per_minute
    assert limits.user_concurrent <= limits.global_concurrent
    assert limits.original_daily == 100


def test_the_burst_is_a_part_of_a_minute(clock: Clock) -> None:
    call = limiter(clock, user_per_minute=60)
    for _ in range(15):
        call.admit("alice").release()
    assert refusal(call).reason == "user-rate"


# Frequency.


def test_requests_over_the_rate_are_refused_and_come_back(
    clock: Clock,
) -> None:
    call = limiter(clock, user_per_minute=60)
    for _ in range(15):
        call.admit("alice").release()
    error = refusal(call)
    assert (error.status, error.reason) == (429, "user-rate")
    assert error.retry_after == 1
    clock.wait(1)
    call.admit("alice").release()
    assert refusal(call).reason == "user-rate"


def test_the_wait_grows_with_the_missing_requests(clock: Clock) -> None:
    call = limiter(clock, user_per_minute=4)
    call.admit("alice").release()
    assert refusal(call).retry_after == 15
    clock.wait(7)
    assert refusal(call).retry_after == 8


def test_a_refused_request_uses_up_nothing(clock: Clock) -> None:
    call = limiter(clock, user_per_minute=4, global_per_minute=40)
    call.admit("alice").release()
    for _ in range(50):
        assert refusal(call).reason == "user-rate"
    for number in range(9):
        call.admit(f"user{number}").release()
    assert refusal(call, "user9").reason == "global-rate"


def test_the_global_limit_stops_many_users(clock: Clock) -> None:
    call = limiter(clock, user_per_minute=4, global_per_minute=8)
    call.admit("alice").release()
    call.admit("bob").release()
    error = refusal(call, "carol")
    assert (error.status, error.reason) == (429, "global-rate")
    clock.wait(8)
    call.admit("carol").release()


def test_one_user_does_not_affect_another(clock: Clock) -> None:
    call = limiter(clock, user_per_minute=4, original_daily=1)
    take(call, "alice")
    assert refusal(call, "alice", kind=KIND_ORIGINAL).reason == "daily-limit"
    call.admit("bob", KIND_ORIGINAL).release()


# Requests in progress.


def test_requests_in_progress_are_limited_and_released(clock: Clock) -> None:
    call = limiter(clock, user_concurrent=2)
    first = call.admit("alice")
    second = call.admit("alice")
    error = refusal(call)
    assert (error.status, error.reason) == (429, "user-busy")
    first.release()
    third = call.admit("alice")
    assert refusal(call).reason == "user-busy"
    second.release()
    third.release()


def test_leaving_the_with_block_gives_the_place_back(clock: Clock) -> None:
    call = limiter(clock, user_concurrent=1)
    with call.admit("alice"):
        assert refusal(call).reason == "user-busy"
    call.admit("alice").release()


def test_a_failing_request_still_gives_the_place_back(clock: Clock) -> None:
    call = limiter(clock, user_concurrent=1)
    with pytest.raises(RuntimeError), call.admit("alice"):
        raise RuntimeError("the answer failed")
    call.admit("alice").release()


def test_releasing_twice_gives_back_only_one_place(clock: Clock) -> None:
    call = limiter(clock, user_concurrent=2, global_concurrent=2)
    first = call.admit("alice")
    held = call.admit("bob")
    first.release()
    first.release()
    other = call.admit("carol")
    assert refusal(call, "dave").reason == "global-busy"
    held.release()
    other.release()


def test_the_global_concurrency_stops_many_users(clock: Clock) -> None:
    call = limiter(clock, user_concurrent=2, global_concurrent=2)
    one = call.admit("alice")
    two = call.admit("bob")
    error = refusal(call, "carol")
    assert (error.status, error.reason) == (429, "global-busy")
    one.release()
    call.admit("carol").release()
    two.release()


def test_threads_never_pass_the_limit_in_progress(clock: Clock) -> None:
    call = limiter(clock, user_per_minute=6000, user_concurrent=3)
    admitted: list[object] = []
    refused: list[LimitError] = []
    done = threading.Event()
    guard = threading.Lock()

    def work() -> None:
        try:
            permit = call.admit("alice")
        except LimitError as error:
            with guard:
                refused.append(error)
            return
        with guard:
            admitted.append(permit)
        done.wait(10)
        permit.release()

    threads = [threading.Thread(target=work) for _ in range(30)]
    for thread in threads:
        thread.start()
    deadline = 0
    while len(admitted) + len(refused) < 30 and deadline < 1000:
        threading.Event().wait(0.01)
        deadline += 1
    assert len(admitted) == 3
    assert len(refused) == 27
    done.set()
    for thread in threads:
        thread.join()
    call.admit("alice").release()


# The daily allowance.


def test_the_daily_quota_stops_a_user(clock: Clock) -> None:
    call = limiter(clock, original_daily=3)
    take(call, count=3)
    error = refusal(call, kind=KIND_ORIGINAL)
    assert (error.status, error.reason) == (429, "daily-limit")
    assert call.usage("alice").left == 0
    call.admit("alice", KIND_READ).release()


def test_the_wait_is_until_the_oldest_original_leaves_the_window(
    clock: Clock,
) -> None:
    call = limiter(clock, original_daily=2)
    take(call)
    clock.wait(3600)
    take(call)
    error = refusal(call, kind=KIND_ORIGINAL)
    assert error.retry_after == DAY_SECONDS - 3600
    clock.wait(DAY_SECONDS - 3600)
    take(call)


def test_the_window_rolls_it_is_not_a_calendar_day(clock: Clock) -> None:
    call = limiter(clock, original_daily=1)
    clock.wait(16 * 3600 - 60)
    take(call)
    clock.wait(120)
    assert refusal(call, kind=KIND_ORIGINAL).reason == "daily-limit"
    clock.wait(DAY_SECONDS - 120)
    take(call)


def test_a_read_does_not_count_against_the_allowance(clock: Clock) -> None:
    call = limiter(clock, original_daily=1, user_per_minute=6000)
    for _ in range(20):
        call.admit("alice", KIND_READ).release()
    take(call)


def test_a_restart_does_not_reset_the_quota(
    clock: Clock, log: AuditLog
) -> None:
    for number in range(3):
        log.record(
            Entry("alice", "original", f"{number:064x}", "private", "served")
        )
    clock.wait(60)
    call = limiter(clock, original_daily=3)
    assert call.seed(iter_records(log.path)) == 3
    assert refusal(call, kind=KIND_ORIGINAL).reason == "daily-limit"
    call.admit("bob", KIND_ORIGINAL).release()


def test_the_restart_counts_only_served_originals_of_the_last_day(
    clock: Clock, log: AuditLog
) -> None:
    log.record(Entry("alice", "original", DIGEST, "private", "served"))
    clock.wait(DAY_SECONDS + 1)
    log.record(Entry("alice", "original", DIGEST, "private", "served"))
    log.record(Entry("alice", "original", DIGEST, "private", "refused", "x"))
    log.record(Entry("alice", "read", DIGEST, "private", "served"))
    log.record(Entry("bob", "original", DIGEST, "private", "served"))
    call = limiter(clock, original_daily=5)
    assert call.seed(iter_records(log.path)) == 2
    assert call.usage("alice").used == 1
    assert call.usage("bob").used == 1
    assert daily_counts(iter_records(log.path), clock.epoch) == {
        "alice": 1,
        "bob": 1,
    }


def test_a_missing_audit_file_means_nothing_was_taken(
    clock: Clock, tmp_path: Path
) -> None:
    assert list(iter_records(tmp_path / "none.jsonl")) == []
    call = limiter(clock)
    assert call.seed(iter_records(tmp_path / "none.jsonl")) == 0


def test_a_damaged_audit_file_is_an_error_not_an_empty_quota(
    clock: Clock, log: AuditLog
) -> None:
    log.record(Entry("alice", "original", DIGEST, "private", "served"))
    with log.path.open("ab") as handle:
        handle.write(b"not a record\n")
    with pytest.raises(AuditError) as caught:
        limiter(clock).seed(iter_records(log.path))
    assert "Line 2" in str(caught.value)


def test_a_partial_last_line_is_an_error(clock: Clock, log: AuditLog) -> None:
    log.record(Entry("alice", "original", DIGEST, "private", "served"))
    with log.path.open("ab") as handle:
        handle.write(b'{"seq":2')
    with pytest.raises(AuditError):
        list(iter_records(log.path))


# Size and time of one answer.


def test_an_answer_over_the_size_is_refused_with_413(clock: Clock) -> None:
    call = limiter(clock, max_bytes=1000)
    with call.admit("alice", KIND_ORIGINAL) as permit:
        permit.check_size(1000)
        with pytest.raises(LimitError) as caught:
            permit.check_size(1001)
    assert (caught.value.status, caught.value.reason) == (413, "too-large")


def test_a_stream_that_grows_past_the_size_is_cut(clock: Clock) -> None:
    call = limiter(clock, max_bytes=1000)
    with call.admit("alice", KIND_ORIGINAL) as permit:
        permit.send(600)
        permit.send(400)
        with pytest.raises(LimitError) as caught:
            permit.send(1)
    assert caught.value.status == 413


def test_a_stream_that_takes_too_long_is_cut(clock: Clock) -> None:
    call = limiter(clock, stream_seconds=10)
    with call.admit("alice", KIND_ORIGINAL) as permit:
        clock.wait(10)
        permit.send(1)
        clock.wait(1)
        with pytest.raises(LimitError) as caught:
            permit.send(1)
    assert (caught.value.status, caught.value.reason) == (408, "too-slow")


def test_what_a_client_is_told_names_nobody_and_no_number(
    clock: Clock,
) -> None:
    call = limiter(clock, user_concurrent=1, original_daily=1)
    held = call.admit("alice-secret-name")
    error = refusal(call, "alice-secret-name")
    assert str(error) == PUBLIC_TEXT[429]
    assert "alice" not in str(error)
    assert not any(ch.isdigit() for ch in str(error))
    held.release()


# The audit of a refusal.


def test_a_refusal_leaves_an_audit_record(clock: Clock, log: AuditLog) -> None:
    call = limiter(clock, log, original_daily=1)
    take(call)
    refusal(call, kind=KIND_ORIGINAL, item=DIGEST, level="private")
    [record] = written(log)
    assert (record["who"], record["action"], record["result"]) == (
        "alice",
        "original",
        "refused",
    )
    assert (record["reason"], record["item"], record["level"]) == (
        "daily-limit",
        DIGEST,
        "private",
    )
    assert verify(log.path).problem is None


def test_every_reason_has_its_own_short_code(
    clock: Clock, log: AuditLog
) -> None:
    wide = {"user_per_minute": 6000, "global_per_minute": 60000}
    taken = limiter(clock, log, original_daily=1, **wide)
    take(taken)
    refusal(taken, kind=KIND_ORIGINAL)
    busy = limiter(clock, log, user_concurrent=1, **wide)
    hold = busy.admit("bob")
    refusal(busy, "bob")
    crowded = limiter(clock, log, global_concurrent=1, **wide)
    other = crowded.admit("carol")
    refusal(crowded, "dave")
    slow = limiter(clock, log, user_per_minute=4)
    slow.admit("erin").release()
    refusal(slow, "erin")
    shared = limiter(clock, log, user_per_minute=4, global_per_minute=4)
    shared.admit("fay").release()
    refusal(shared, "gus")
    hold.release()
    other.release()
    reasons = [record["reason"] for record in written(log)]
    assert sorted(reasons) == [
        "daily-limit",
        "global-busy",
        "global-rate",
        "user-busy",
        "user-rate",
    ]


def test_a_flood_of_refusals_writes_one_record_a_minute(
    clock: Clock, log: AuditLog
) -> None:
    call = limiter(clock, log, user_concurrent=1)
    held = call.admit("alice")
    for _ in range(200):
        refusal(call)
    assert len(written(log)) == 1
    clock.wait(61)
    refusal(call)
    assert len(written(log)) == 2
    other = call.admit("bob")
    refusal(call, "bob")
    assert len(written(log)) == 3
    held.release()
    other.release()


def test_an_unwritable_audit_still_refuses_the_request(
    clock: Clock, tmp_path: Path
) -> None:
    broken = AuditLog(tmp_path)
    call = limiter(clock, broken, user_concurrent=1)
    held = call.admit("alice")
    assert refusal(call).reason == "user-busy"
    held.release()


def test_a_name_the_audit_refuses_is_still_refused(
    clock: Clock, log: AuditLog
) -> None:
    call = limiter(clock, log, user_concurrent=1)
    held = call.admit("a?b")
    assert refusal(call, "a?b").reason == "user-busy"
    assert written(log) == []
    held.release()


def test_without_an_audit_nothing_is_written_and_nothing_fails(
    clock: Clock,
) -> None:
    call = limiter(clock, user_concurrent=1)
    held = call.admit("alice")
    assert refusal(call).reason == "user-busy"
    held.release()


def test_a_request_needs_a_name_and_a_known_kind(clock: Clock) -> None:
    call = limiter(clock)
    with pytest.raises(ValueError, match="needs a user name"):
        call.admit("")
    with pytest.raises(ValueError, match="known kind"):
        call.admit("alice", "delete")


# The tables stay small.


def test_idle_users_are_forgotten(clock: Clock) -> None:
    call = limiter(clock)
    for number in range(50):
        call.admit(f"user{number}").release()
    assert call.users() == 50
    clock.wait(120)
    call.admit("late").release()
    assert call.users() == 1


def test_a_user_with_something_left_is_kept(clock: Clock) -> None:
    call = limiter(clock, original_daily=5)
    take(call, "taker")
    held = call.admit("holder")
    call.admit("plain").release()
    clock.wait(120)
    call.admit("late").release()
    assert call.users() == 3
    assert call.usage("taker").used == 1
    held.release()
    clock.wait(DAY_SECONDS)
    call.admit("later").release()
    clock.wait(120)
    call.admit("last").release()
    assert call.users() == 1


# The settings.


def test_the_limits_are_read_from_the_service_section(tmp_path: Path) -> None:
    config = config_with(
        tmp_path,
        "[service.limits]\n"
        "user_per_minute = 30\n"
        "global_per_minute = 300\n"
        "user_concurrent = 2\n"
        "global_concurrent = 20\n"
        "max_bytes = 1000000\n"
        "stream_seconds = 60\n"
        "original_daily = 25\n",
    )
    assert load_config(config).service.limits == Limits(
        30, 300, 2, 20, 1_000_000, 60, 25
    )


def test_without_a_limits_table_the_defaults_apply(tmp_path: Path) -> None:
    config = config_with(tmp_path, "[service]\nport = 8830\n")
    assert load_config(config).service.limits == Limits()


@pytest.mark.parametrize(
    ("line", "name"),
    [
        ("original_daily = 0", "original_daily"),
        ("original_daily = -5", "original_daily"),
        ("original_daily = 100001", "original_daily"),
        ("original_daily = 1.5", "original_daily"),
        ('original_daily = "100"', "original_daily"),
        ("original_daily = true", "original_daily"),
        ("user_concurrent = 65", "user_concurrent"),
        ("max_bytes = 0", "max_bytes"),
        ("stream_seconds = 3601", "stream_seconds"),
        ("user_per_minute = 2000\nglobal_per_minute = 100", "user_per_minute"),
        (
            "user_concurrent = 40\nglobal_concurrent = 10",
            "user_concurrent",
        ),
        ("speed = 5", "speed"),
    ],
)
def test_a_bad_limit_is_refused_and_named(
    tmp_path: Path, line: str, name: str
) -> None:
    config = config_with(tmp_path, f"[service.limits]\n{line}\n")
    with pytest.raises(ConfigError) as caught:
        load_config(config)
    assert [i.location for i in caught.value.issues] == [
        f"service.limits.{name}"
    ]


def test_the_limits_must_be_a_table(tmp_path: Path) -> None:
    config = config_with(tmp_path, "[service]\nlimits = 5\n")
    with pytest.raises(ConfigError) as caught:
        load_config(config)
    assert caught.value.issues[0].location == "service.limits"


def test_the_check_names_every_problem() -> None:
    limits, problems = check_limits({"original_daily": 0, "speed": 1})
    assert limits == Limits()
    assert [name for name, _ in problems] == ["original_daily", "speed"]


# The command.


def run_command(config: Path, *args: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    status = main(
        ["--config", str(config), "service-limits", *args],
        stdout=out,
        stderr=err,
        stdin=io.StringIO(),
    )
    return status, out.getvalue(), err.getvalue()


def test_show_prints_the_limits_in_force(tmp_path: Path) -> None:
    config = config_with(tmp_path, "[service.limits]\noriginal_daily = 7\n")
    status, out, err = run_command(config, "show")
    assert status == 0, err
    assert "originals per user in 24 hours: 7" in out
    assert "requests per user per minute: 120" in out
    assert "No audit log is set" in out


def test_show_lists_what_each_user_took_in_the_last_day(
    tmp_path: Path,
) -> None:
    audit = AuditLog(tmp_path / "audit.jsonl")
    for who, count in (("alice", 3), ("bob", 1)):
        for number in range(count):
            audit.record(
                Entry(who, "original", f"{number:064x}", "private", "served")
            )
    audit.record(Entry("carol", "original", DIGEST, "private", "refused", "x"))
    config = config_with(
        tmp_path,
        f'[service]\naudit_log = "{audit.path}"\n'
        "[service.limits]\noriginal_daily = 5\n",
    )
    before = audit.path.read_bytes()
    status, out, err = run_command(config, "show")
    assert status == 0, err
    assert "alice: 3 taken, 2 left" in out
    assert "bob: 1 taken, 4 left" in out
    assert "carol" not in out
    assert audit.path.read_bytes() == before


def test_show_says_so_when_nothing_was_taken(tmp_path: Path) -> None:
    config = config_with(
        tmp_path, f'[service]\naudit_log = "{tmp_path / "none.jsonl"}"\n'
    )
    status, out, _ = run_command(config, "show")
    assert status == 0
    assert "No original was provided in the last 24 hours." in out


def test_show_reports_a_damaged_audit_file(tmp_path: Path) -> None:
    audit = tmp_path / "audit.jsonl"
    audit.write_text("garbage\n", encoding="ascii")
    config = config_with(tmp_path, f'[service]\naudit_log = "{audit}"\n')
    status, _, err = run_command(config, "show")
    assert status == 1
    assert "Line 1" in err
