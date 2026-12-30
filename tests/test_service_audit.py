"""Tests for the audit chain of the login service (Issue #231).

Every original the service provides, and every attempt it refuses, is one
record in a file that only grows; each record holds the hash of the one
before it. Threat T10 of ``docs/threat-models/hosted-service.md``. Every test
uses temporary folders and invented names.
"""

import io
import json
import os
import stat
import threading
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest
from test_service import config_with

from csarc_skypiea.cli import main
from csarc_skypiea.config import ConfigError, load_config
from csarc_skypiea.service_audit import (
    FIELDS,
    FIRST_PREVIOUS,
    Anchor,
    AuditError,
    AuditLog,
    Entry,
    anchor_line,
    audit_first,
    latest,
    parse_anchors,
    verify,
)

DIGEST = "a" * 64
MOMENT = datetime(2026, 12, 30, 8, 15, 30, 999999, tzinfo=UTC)


def served(who: str = "alice", item: str = DIGEST) -> Entry:
    return Entry(who, "original", item, "private", "served")


def refused(reason: str = "above-ceiling") -> Entry:
    return Entry("mallory", "original", DIGEST, "secret", "refused", reason)


@pytest.fixture
def log(tmp_path: Path) -> AuditLog:
    return AuditLog(tmp_path / "audit.jsonl", clock=lambda: MOMENT)


def fill(log: AuditLog, count: int = 5) -> list[str]:
    for number in range(count):
        log.record(served(item=f"{number:064x}"))
    return log.path.read_text(encoding="ascii").splitlines()


def rewrite(path: Path, lines: list[str]) -> None:
    path.write_text("".join(f"{line}\n" for line in lines), encoding="ascii")


def change(line: str, **fields: object) -> str:
    data = json.loads(line)
    data.update(fields)
    return json.dumps(data, sort_keys=True, separators=(",", ":"))


# The records.


def test_the_first_record_starts_the_chain(log: AuditLog) -> None:
    record = log.record(served())
    assert record.seq == 1
    assert record.prev == FIRST_PREVIOUS
    assert record.time == "2026-12-30T08:15:30Z"
    assert (record.who, record.action, record.item) == (
        "alice",
        "original",
        DIGEST,
    )
    assert (record.level, record.result, record.reason) == (
        "private",
        "served",
        "",
    )
    assert len(record.hash) == 64


def test_each_record_holds_the_hash_of_the_one_before(log: AuditLog) -> None:
    first = log.record(served())
    second = log.record(refused())
    third = log.record(served())
    assert (second.seq, third.seq) == (2, 3)
    assert second.prev == first.hash
    assert third.prev == second.hash
    assert len({first.hash, second.hash, third.hash}) == 3


def test_the_record_holds_only_the_fixed_fields(log: AuditLog) -> None:
    log.record(served())
    log.record(refused())
    lines = log.path.read_text(encoding="ascii").splitlines()
    assert len(lines) == 2
    for line in lines:
        assert list(json.loads(line)) == sorted(FIELDS)
        assert "://" not in line
        assert "?" not in line


def test_a_refusal_is_recorded_and_the_chain_goes_on(log: AuditLog) -> None:
    log.record(served())
    record = log.record(refused("roster-unreadable"))
    log.record(served())
    assert (record.result, record.reason) == ("refused", "roster-unreadable")
    result = verify(log.path)
    assert result.problem is None
    assert result.records == 3


def test_the_file_is_private_to_its_owner(log: AuditLog) -> None:
    log.record(served())
    assert stat.S_IMODE(log.path.stat().st_mode) == 0o600


def test_a_value_with_quotes_and_unicode_stays_one_line(log: AuditLog) -> None:
    log.record(served(who='a"b\\c é'))
    lines = log.path.read_text(encoding="ascii").splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0])["who"] == 'a"b\\c é'
    assert verify(log.path).problem is None


def test_a_value_cannot_forge_a_second_record(log: AuditLog) -> None:
    forged = 'x"}\n{"seq":9,"hash":"' + "0" * 64 + '"}'
    with pytest.raises(AuditError, match="control character"):
        log.record(served(who=forged))
    assert not log.path.exists()
    log.record(served(who="x"))
    assert len(log.path.read_text(encoding="ascii").splitlines()) == 1


@pytest.mark.parametrize(
    ("entry", "message"),
    [
        (Entry("", "original", DIGEST, "private", "served"), "'who'"),
        (Entry("a", "original", "", "private", "served"), "'item'"),
        (Entry("a", "original", DIGEST, "", "served"), "'level'"),
        (Entry("a", "original", "x" * 257, "private", "served"), "longer"),
        (Entry("a", "original", "a\x00b", "private", "served"), "control"),
        (Entry("a", "original", "a\x7fb", "private", "served"), "control"),
        (Entry("a", "original", "https://h/x", "private", "served"), "link"),
        (Entry("a", "original", "x?y=1", "private", "served"), "query"),
        (Entry("a", "Original", DIGEST, "private", "served"), "'action'"),
        (Entry("a", "", DIGEST, "private", "served"), "'action'"),
        (Entry("a", "original", DIGEST, "private", "maybe"), "'result'"),
        (Entry("a", "original", DIGEST, "private", "refused"), "'reason'"),
        (
            Entry("a", "original", DIGEST, "private", "refused", "Bad Reason"),
            "'reason'",
        ),
        (
            Entry("a", "original", DIGEST, "private", "served", "x" * 65),
            "reason",
        ),
    ],
)
def test_an_entry_that_is_not_allowed_writes_nothing(
    log: AuditLog, entry: Entry, message: str
) -> None:
    with pytest.raises(AuditError, match=message):
        log.record(entry)
    assert not log.path.exists()


# The check: a change, a deletion or a reorder is found (T10).


def test_a_chain_that_was_not_touched_is_intact(log: AuditLog) -> None:
    fill(log)
    result = verify(log.path)
    assert result.problem is None
    assert result.records == 5
    assert result.last is not None
    assert result.last.seq == 5


@pytest.mark.parametrize(
    "fields",
    [
        {"who": "someone-else"},
        {"item": "b" * 64},
        {"level": "public"},
        {"result": "refused", "reason": "x"},
        {"time": "2020-01-01T00:00:00Z"},
        {"seq": 3, "prev": "f" * 64},
    ],
)
def test_a_changed_record_is_found(
    log: AuditLog, fields: dict[str, object]
) -> None:
    lines = fill(log)
    lines[2] = change(lines[2], **fields)
    rewrite(log.path, lines)
    result = verify(log.path)
    assert result.problem is not None
    assert result.problem.startswith("line 3:")
    assert result.records == 2


def test_a_record_with_a_recomputed_hash_breaks_the_next_link(
    log: AuditLog,
) -> None:
    from csarc_skypiea.service_audit import Record, _digest, _line, _parse

    lines = fill(log)
    record = _parse(lines[2].encode("ascii"))
    assert isinstance(record, Record)
    forged = replace(record, who="someone-else")
    forged = replace(forged, hash=_digest(forged.body()))
    lines[2] = _line(forged).decode("ascii").rstrip("\n")
    rewrite(log.path, lines)
    result = verify(log.path)
    assert result.problem is not None
    assert result.problem.startswith("line 4:")
    assert "does not follow" in result.problem


@pytest.mark.parametrize("gone", [0, 2, 3])
def test_a_deleted_record_is_found(log: AuditLog, gone: int) -> None:
    lines = fill(log)
    del lines[gone]
    rewrite(log.path, lines)
    result = verify(log.path)
    assert result.problem is not None
    assert "removed, added or moved" in result.problem


def test_two_swapped_records_are_found(log: AuditLog) -> None:
    lines = fill(log)
    lines[1], lines[2] = lines[2], lines[1]
    rewrite(log.path, lines)
    assert verify(log.path).problem is not None


def test_a_copied_record_is_found(log: AuditLog) -> None:
    lines = fill(log)
    lines.insert(3, lines[1])
    rewrite(log.path, lines)
    assert verify(log.path).problem is not None


def test_a_record_added_at_the_end_with_no_chain_is_found(
    log: AuditLog,
) -> None:
    lines = fill(log)
    lines.append(change(lines[-1], seq=6))
    rewrite(log.path, lines)
    assert verify(log.path).problem is not None


@pytest.mark.parametrize(
    "make",
    [
        lambda line: line.replace(",", ", ", 1),
        lambda line: json.dumps(json.loads(line), indent=1),
        lambda line: line[:-1] + ',"extra":"x"}',
        lambda line: line.replace(',"who":"alice"', ""),
        lambda line: line.replace('"seq":3', '"seq":3,"seq":4'),
        lambda line: line.replace('"seq":3', '"seq":true'),
        lambda line: line.replace('"seq":3', '"seq":"3"'),
        lambda line: "not json",
        lambda line: "[]",
        lambda line: line.replace("2026-12-30", "yesterday"),
        lambda line: line.replace('"prev":"', '"prev":"ZZZZ'),
    ],
)
def test_a_line_that_is_not_a_canonical_record_is_found(
    log: AuditLog, make: Callable[[str], str]
) -> None:
    lines = fill(log)
    lines[2] = make(lines[2])
    rewrite(log.path, lines)
    result = verify(log.path)
    assert result.problem is not None
    assert result.problem.startswith("line 3:")


def test_a_partial_last_record_is_found(log: AuditLog) -> None:
    fill(log, 3)
    with log.path.open("ab") as handle:
        handle.write(b'{"seq":4')
    result = verify(log.path)
    assert result.problem is not None
    assert "partial" in result.problem


def test_a_file_that_cannot_be_read_is_not_intact(tmp_path: Path) -> None:
    result = verify(tmp_path / "missing.jsonl")
    assert result.problem is not None
    assert "cannot read" in result.problem
    assert str(tmp_path) in result.problem


# Anchors: a cut tail is found.


def test_a_cut_tail_is_not_seen_by_the_chain_alone(log: AuditLog) -> None:
    lines = fill(log)
    rewrite(log.path, lines[:3])
    assert verify(log.path).problem is None


def test_a_cut_tail_is_found_with_anchors(log: AuditLog) -> None:
    lines = fill(log)
    anchor = latest(log.path)
    rewrite(log.path, lines[:3])
    result = verify(log.path, [Anchor(anchor.seq, anchor.hash)])
    assert result.problem is not None
    assert "anchor 5 is not in the chain" in result.problem


def test_a_rewritten_chain_is_found_with_anchors(tmp_path: Path) -> None:
    first = AuditLog(tmp_path / "a.jsonl", clock=lambda: MOMENT)
    fill(first)
    anchor = latest(first.path)
    second = AuditLog(tmp_path / "b.jsonl", clock=lambda: MOMENT)
    for _ in range(5):
        second.record(served(who="rewritten"))
    result = verify(second.path, [Anchor(anchor.seq, anchor.hash)])
    assert result.problem is not None
    assert "anchor" in result.problem


def test_anchors_in_the_chain_are_counted(log: AuditLog) -> None:
    fill(log)
    wanted = []
    for line in log.path.read_text(encoding="ascii").splitlines()[1:4:2]:
        data = json.loads(line)
        wanted.append(Anchor(data["seq"], data["hash"]))
    result = verify(log.path, wanted)
    assert result.problem is None
    assert result.anchors == 2


def test_an_anchor_line_is_read_back(log: AuditLog) -> None:
    record = log.record(served())
    text = f"# kept in the content repository\n\n{anchor_line(record)}\n"
    assert parse_anchors(text) == [Anchor(record.seq, record.hash)]
    assert anchor_line(record).split() == [
        "1",
        record.hash,
        "2026-12-30T08:15:30Z",
    ]


@pytest.mark.parametrize(
    "text",
    [
        "x",
        "1",
        f"0 {DIGEST}",
        f"-1 {DIGEST}",
        "1 " + "g" * 64,
        f"1 {DIGEST} a b",
    ],
)
def test_a_bad_anchor_line_is_refused(text: str) -> None:
    with pytest.raises(AuditError, match="Anchor line 1"):
        parse_anchors(text)


def test_the_latest_record_of_an_empty_or_broken_chain_is_refused(
    log: AuditLog,
) -> None:
    log.path.write_text("")
    with pytest.raises(AuditError, match="no record"):
        latest(log.path)
    log.path.write_text("garbage\n")
    with pytest.raises(AuditError, match="not intact"):
        latest(log.path)


# Failing closed.


def test_nothing_is_provided_when_the_audit_cannot_be_written(
    tmp_path: Path,
) -> None:
    folder = tmp_path / "audit.jsonl"
    folder.mkdir()
    provided: list[str] = []
    with pytest.raises(AuditError, match="Cannot write the audit log"):
        audit_first(
            AuditLog(folder), served(), lambda: provided.append("original")
        )
    assert provided == []


def test_nothing_is_provided_when_the_folder_is_missing(tmp_path: Path) -> None:
    provided: list[str] = []
    log = AuditLog(tmp_path / "gone" / "audit.jsonl")
    with pytest.raises(AuditError, match="Cannot write the audit log"):
        audit_first(log, served(), lambda: provided.append("original"))
    assert provided == []


def test_nothing_is_provided_through_a_symbolic_link(tmp_path: Path) -> None:
    target = tmp_path / "elsewhere.jsonl"
    target.write_text("")
    link = tmp_path / "audit.jsonl"
    link.symlink_to(target)
    provided: list[str] = []
    with pytest.raises(AuditError):
        audit_first(AuditLog(link), served(), lambda: provided.append("x"))
    assert provided == []
    assert target.read_text() == ""


@pytest.mark.skipif(os.geteuid() == 0, reason="root can write anywhere")
def test_nothing_is_provided_when_the_file_is_read_only(log: AuditLog) -> None:
    log.record(served())
    log.path.chmod(0o400)
    provided: list[str] = []
    with pytest.raises(AuditError, match="Cannot write"):
        audit_first(log, served(), lambda: provided.append("x"))
    assert provided == []
    assert len(log.path.read_text(encoding="ascii").splitlines()) == 1


def test_the_record_is_on_the_disk_before_the_original_is_provided(
    log: AuditLog,
) -> None:
    seen: list[int] = []

    def provide() -> str:
        seen.append(len(log.path.read_text(encoding="ascii").splitlines()))
        return "the original"

    assert audit_first(log, served(), provide) == "the original"
    assert seen == [1]


def test_a_failed_provide_still_leaves_its_record(log: AuditLog) -> None:
    def provide() -> str:
        raise RuntimeError("the store is down")

    with pytest.raises(RuntimeError):
        audit_first(log, served(), provide)
    assert len(log.path.read_text(encoding="ascii").splitlines()) == 1


def test_audit_first_is_only_for_entries_that_say_served(log: AuditLog) -> None:
    provided: list[str] = []
    with pytest.raises(ValueError, match="served"):
        audit_first(log, refused(), lambda: provided.append("x"))
    assert provided == []
    assert not log.path.exists()


def test_a_damaged_last_record_stops_the_writing(log: AuditLog) -> None:
    fill(log, 2)
    with log.path.open("ab") as handle:
        handle.write(b'{"seq":3\n')
    before = log.path.read_bytes()
    with pytest.raises(AuditError, match="damaged"):
        log.record(served())
    assert log.path.read_bytes() == before


def test_a_partial_last_record_stops_the_writing(log: AuditLog) -> None:
    fill(log, 2)
    with log.path.open("ab") as handle:
        handle.write(b'{"seq":3')
    before = log.path.read_bytes()
    with pytest.raises(AuditError, match="partial"):
        log.record(served())
    assert log.path.read_bytes() == before


def test_a_last_record_that_is_too_long_stops_the_writing(
    log: AuditLog,
) -> None:
    fill(log, 1)
    with log.path.open("ab") as handle:
        handle.write(b"x" * 5000 + b"\n")
    with pytest.raises(AuditError, match="longer"):
        log.record(served())


def test_writing_never_changes_what_is_already_there(log: AuditLog) -> None:
    lines = fill(log, 3)
    before = log.path.read_bytes()
    log.record(served())
    assert log.path.read_bytes().startswith(before)
    assert log.path.read_text(encoding="ascii").splitlines()[:3] == lines


def test_a_file_that_is_not_a_regular_file_is_refused(tmp_path: Path) -> None:
    fifo = tmp_path / "audit.jsonl"
    os.mkfifo(fifo)
    reader = os.open(fifo, os.O_RDONLY | os.O_NONBLOCK)
    try:
        with pytest.raises(AuditError, match="not a regular file"):
            AuditLog(fifo).record(served())
    finally:
        os.close(reader)


# Many writers.


def test_threads_and_two_logs_on_one_file_keep_the_chain(
    tmp_path: Path,
) -> None:
    path = tmp_path / "audit.jsonl"
    logs = [AuditLog(path), AuditLog(path)]
    errors: list[Exception] = []

    def work(log: AuditLog, name: str) -> None:
        try:
            for number in range(25):
                log.record(served(who=name, item=f"{number:064x}"))
        except Exception as error:
            errors.append(error)

    threads = [
        threading.Thread(target=work, args=(logs[n % 2], f"user{n}"))
        for n in range(8)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    result = verify(path)
    assert result.problem is None
    assert result.records == 200


# The command and the setting.


def run_command(config: Path, *args: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    status = main(
        ["--config", str(config), "service-audit", *args],
        stdout=out,
        stderr=err,
        stdin=io.StringIO(),
    )
    return status, out.getvalue(), err.getvalue()


def test_verify_says_ok_for_an_intact_chain(
    tmp_path: Path, log: AuditLog
) -> None:
    fill(log)
    config = config_with(tmp_path, "")
    status, out, err = run_command(config, "verify", "--log", str(log.path))
    assert status == 0, err
    assert out.splitlines()[0].startswith("workspace: ")
    assert "5 records" in out
    assert "number 5" in out


def test_verify_exits_1_and_names_the_line_for_a_changed_chain(
    tmp_path: Path, log: AuditLog
) -> None:
    lines = fill(log)
    lines[1] = change(lines[1], who="someone-else")
    rewrite(log.path, lines)
    config = config_with(tmp_path, "")
    status, _, err = run_command(config, "verify", "--log", str(log.path))
    assert status == 1
    assert "line 2" in err
    assert "not intact" in err


def test_verify_with_anchors_finds_a_cut_tail(
    tmp_path: Path, log: AuditLog
) -> None:
    lines = fill(log)
    config = config_with(tmp_path, "")
    status, anchor, err = run_command(config, "anchor", "--log", str(log.path))
    assert status == 0, err
    anchors = tmp_path / "anchors.txt"
    anchors.write_text(anchor.splitlines()[-1] + "\n")
    status, _, err = run_command(
        config, "verify", "--log", str(log.path), "--anchors", str(anchors)
    )
    assert status == 0, err
    rewrite(log.path, lines[:3])
    status, _, err = run_command(
        config, "verify", "--log", str(log.path), "--anchors", str(anchors)
    )
    assert status == 1
    assert "anchor 5" in err


def test_anchor_prints_the_latest_record(tmp_path: Path, log: AuditLog) -> None:
    fill(log, 3)
    config = config_with(tmp_path, "")
    status, out, _ = run_command(config, "anchor", "--log", str(log.path))
    assert status == 0
    seq, digest, moment = out.splitlines()[-1].split()
    assert (seq, moment) == ("3", "2026-12-30T08:15:30Z")
    assert digest == latest(log.path).hash


def test_a_bad_anchor_file_is_refused(tmp_path: Path, log: AuditLog) -> None:
    fill(log)
    bad = tmp_path / "anchors.txt"
    bad.write_text("nonsense\n")
    config = config_with(tmp_path, "")
    status, _, err = run_command(
        config, "verify", "--log", str(log.path), "--anchors", str(bad)
    )
    assert status == 1
    assert "Anchor line 1" in err
    status, _, err = run_command(
        config,
        "verify",
        "--log",
        str(log.path),
        "--anchors",
        str(tmp_path / "missing.txt"),
    )
    assert status == 1
    assert "Cannot use the anchors" in err


def test_the_audit_log_comes_from_the_service_section(
    tmp_path: Path, log: AuditLog
) -> None:
    fill(log, 2)
    config = config_with(tmp_path, f'[service]\naudit_log = "{log.path}"\n')
    assert load_config(config).service.audit_log == log.path
    status, out, err = run_command(config, "verify")
    assert status == 0, err
    assert "2 records" in out


def test_without_an_audit_log_the_command_says_so(tmp_path: Path) -> None:
    config = config_with(tmp_path, "")
    for action in ("verify", "anchor"):
        status, _, err = run_command(config, action)
        assert status == 1
        assert "No audit log is set" in err


def test_the_audit_log_path_must_be_absolute(tmp_path: Path) -> None:
    config = config_with(tmp_path, '[service]\naudit_log = "audit.jsonl"\n')
    with pytest.raises(ConfigError) as caught:
        load_config(config)
    assert any(
        issue.location.startswith("service.audit_log")
        for issue in caught.value.issues
    )


def test_the_commands_write_nothing(tmp_path: Path, log: AuditLog) -> None:
    fill(log)
    before = log.path.read_bytes()
    config = config_with(tmp_path, "")
    run_command(config, "verify", "--log", str(log.path))
    run_command(config, "anchor", "--log", str(log.path))
    assert log.path.read_bytes() == before
