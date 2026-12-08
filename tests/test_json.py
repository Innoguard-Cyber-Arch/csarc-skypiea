"""Issue #60: ``--json`` prints the result of each data function."""

import dataclasses
import io
import json
from pathlib import Path

import pytest
from conftest import FakeHttp
from test_check import LABELS, LEVELS, PDF, make_card, write_note

from csarc_skypiea.cards import CardRepository, FileRecord, SourceCard
from csarc_skypiea.check import check
from csarc_skypiea.cli import main
from csarc_skypiea.commands.base import (
    JSON_SCHEMA,
    DataclassInstance,
    json_document,
)
from csarc_skypiea.commands.notes import (
    CheckResult,
    check_result,
    inventory,
)
from csarc_skypiea.commands.sources import manual_queue
from csarc_skypiea.commands.workspace import workspace_info
from csarc_skypiea.config import load_config
from csarc_skypiea.notes import load_notes
from csarc_skypiea.store import Classification, ContentStore, LocalBackend

GHOST = "sha256:" + "1" * 64


@pytest.fixture
def notes(tmp_path: Path) -> Path:
    path = tmp_path / "notes-repo"
    path.mkdir()
    return path


@pytest.fixture
def store(isolated_home: Path) -> ContentStore:
    """The 'solo-local' store of the example configuration."""
    root = isolated_home / "stores" / "solo"
    return ContentStore(
        "solo-local", LocalBackend(root), Classification(LEVELS), "secret"
    )


def run(notes: Path, *argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    status = main(
        ["--notes", str(notes), *argv], stdout=out, stderr=err, http=FakeHttp()
    )
    return status, out.getvalue(), err.getvalue()


def run_json(notes: Path, *argv: str) -> tuple[int, dict, str]:
    """Run with --json; check the bytes are the sorted, indented document."""
    status, out, err = run(notes, *argv, "--json")
    document = json.loads(out)
    assert out == (
        json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True)
        + "\n"
    )
    assert document["schema"] == JSON_SCHEMA == 1
    return status, document, err


def expected(workspace: str, data: DataclassInstance) -> dict:
    return json_document(workspace, data)


def cards_in(notes: Path) -> list[SourceCard]:
    return CardRepository(notes).load_all()


@pytest.fixture
def library(notes: Path, store: ContentStore) -> None:
    """A stored card, a card whose file is in no store, and a candidate."""
    digest = store.put_bytes(PDF, level="personal").address
    repository = CardRepository(notes)
    repository.save(make_card("alpha-2024", digest=digest))
    repository.save(make_card("ghost-2024", title="Ghost", digest=GHOST))
    repository.save(make_card("open-2024", title="Open"))


@pytest.fixture
def waiting(notes: Path) -> None:
    """Cards that wait for a manual download, and one blocked version."""
    repository = CardRepository(notes)
    paywall = make_card("paid-2024", title="Paid | Work")
    paywall.status = "manual-download"
    paywall.manual_reason = "paywall"
    paywall.manual_note = "tried the library"
    repository.save(paywall)
    plain = make_card("plain-2024", title="Plain")
    plain.status = "manual-download"
    repository.save(plain)
    blocked = make_card("split-2024", title="Split", digest=GHOST)
    blocked.versions[0].fetch_status = "fetch-blocked"
    blocked.versions[0].files = []
    blocked.versions.append(
        dataclasses.replace(
            blocked.versions[0],
            id="v:split-2024@arxiv-v1",
            type="preprint",
            label="arxiv-v1",
            fetch_status=None,
            files=[
                FileRecord(
                    GHOST,
                    1,
                    "application/pdf",
                    "scan:x.pdf",
                    "2026-12-07T00:00:00Z",
                )
            ],
        )
    )
    repository.save(blocked)


# AC2 and AC4: --json equals the data function result.


@pytest.mark.usefixtures("example_config")
@pytest.mark.parametrize("name", ["solo", "team"])
def test_workspace_json_matches_data(
    notes: Path, example_config: Path, name: str
) -> None:
    status, document, err = run_json(notes, "--workspace", name, "workspace")
    assert (status, err) == (0, "")
    config = load_config(example_config)
    data = workspace_info(config, config.select_workspace(name))
    assert document == expected(name, data)


@pytest.mark.usefixtures("example_config", "library")
@pytest.mark.parametrize("skip", [False, True])
def test_inventory_json_matches_data(
    notes: Path, store: ContentStore, skip: bool
) -> None:
    flags = ["--skip-store"] if skip else []
    status, document, _ = run_json(notes, "inventory", *flags)
    assert status == 0
    data = inventory(cards_in(notes), None if skip else [store])
    assert document == expected("solo", data)
    assert [row["id"] for row in document["cards"]] == [
        "w:alpha-2024",
        "w:ghost-2024",
        "w:open-2024",
    ]


@pytest.mark.usefixtures("example_config")
def test_inventory_json_empty(notes: Path) -> None:
    status, document, _ = run_json(notes, "inventory")
    assert (status, document["cards"]) == (0, [])


@pytest.mark.usefixtures("example_config", "waiting")
def test_queue_json_matches_data(notes: Path) -> None:
    status, document, err = run_json(notes, "queue")
    assert (status, err) == (0, "")
    assert document == expected("solo", manual_queue(cards_in(notes)))
    assert [g["reason"] for g in document["groups"]] == [
        "paywall",
        "unspecified",
    ]
    assert [b["id"] for b in document["blocked"]] == ["v:split-2024@published"]


@pytest.mark.usefixtures("example_config")
def test_queue_json_empty(notes: Path) -> None:
    status, document, _ = run_json(notes, "queue")
    assert (status, document["groups"], document["blocked"]) == (0, [], [])


@pytest.mark.usefixtures("example_config")
def test_queue_json_and_markdown_exclude_each_other(
    notes: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as caught:
        run(notes, "queue", "--json", "--markdown", str(tmp_path / "q.md"))
    assert caught.value.code == 2
    assert "not allowed with argument" in capsys.readouterr().err
    assert not (tmp_path / "q.md").exists()


def only_store_warnings(err: str) -> bool:
    """Return whether stderr holds only the unavailable-store warnings."""
    return all(line.startswith("WARNING: Store ") for line in err.splitlines())


def check_data(notes: Path, stores: list[ContentStore]) -> CheckResult:
    cards, card_problems = CardRepository(notes).load_valid()
    found, note_problems = load_notes(notes)
    return check_result(
        cards,
        found,
        LEVELS,
        stores,
        problems=[*card_problems, *note_problems],
    )


@pytest.mark.usefixtures("example_config")
def test_check_json_passes_with_status_zero(
    notes: Path, store: ContentStore
) -> None:
    digest = store.put_bytes(PDF, level="personal").address
    CardRepository(notes).save(make_card("alpha-2024", digest=digest))
    write_note(notes, "alpha.md", LABELS + "Claim [@w:alpha-2024, p.2].\n")
    status, document, err = run_json(notes, "check")
    assert status == 0
    assert only_store_warnings(err)
    assert document == expected("solo", check_data(notes, [store]))
    assert document["ok"] is True
    assert (document["cards"], document["notes"]) == (1, 1)


@pytest.mark.usefixtures("example_config", "library")
def test_check_json_keeps_the_failing_status(
    notes: Path, store: ContentStore
) -> None:
    write_note(notes, "bad.md", LABELS + "Claim [@w:missing-2024].\n")
    text_status, _, text_err = run(notes, "check")
    status, document, err = run_json(notes, "check")
    assert status == text_status == 1
    assert only_store_warnings(err)
    assert document == expected("solo", check_data(notes, [store]))
    assert document["ok"] is False
    # The errors are the problem lines of the text output, in order.
    assert [f"  {e}" for e in document["errors"]] == [
        line for line in text_err.splitlines() if line.startswith("  ")
    ]


@pytest.mark.usefixtures("library")
def test_check_json_without_config(
    notes: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CSARC_SKYPIEA_CONFIG", str(tmp_path / "absent.toml"))
    levels = ",".join(LEVELS)
    argv = ("check", "--store-check", "skip", "--levels", levels)
    status, document, _ = run_json(notes, *argv)
    assert (status, document["workspace"]) == (0, "-")
    cards, _ = CardRepository(notes).load_valid()
    found, _ = load_notes(notes)
    report = check(cards, found, LEVELS, [], store_mode="skip")
    assert document["errors"] == report.errors


@pytest.mark.usefixtures("example_config", "library")
def test_json_is_stable(notes: Path) -> None:
    for command in ("workspace", "inventory", "queue", "check"):
        first = run(notes, command, "--json")
        assert run(notes, command, "--json") == first
        assert not first[1].startswith("workspace:")


# R2: --json carries only what the text output shows.


@pytest.mark.usefixtures("example_config", "library")
def test_inventory_json_rebuilds_the_text(notes: Path) -> None:
    for flags in ([], ["--skip-store"]):
        _, text, _ = run(notes, "inventory", *flags)
        _, document, _ = run_json(notes, "inventory", *flags)
        lines = [f"workspace: {document['workspace']}"]
        for row in document["cards"]:
            assert set(row) == {
                "id",
                "status",
                "classification",
                "versions",
                "files",
                "files_in_store",
            }
            if row["files_in_store"] is None:
                files = f"files {row['files']} not checked"
            else:
                files = f"files {row['files_in_store']}/{row['files']} in store"
            lines.append(
                f"{row['id']}  {row['status']}  {row['classification']}  "
                f"versions {row['versions']}  {files}"
            )
        assert text.splitlines() == lines


@pytest.mark.usefixtures("example_config", "waiting")
def test_queue_json_rebuilds_the_text(notes: Path) -> None:
    _, text, _ = run(notes, "queue")
    _, document, _ = run_json(notes, "queue")
    lines = [f"workspace: {document['workspace']}"]
    for group in document["groups"]:
        assert set(group) == {"reason", "description", "cards"}
        lines.append(f"[{group['reason']}] {group['description']}")
        for card in group["cards"]:
            assert set(card) == {"id", "file_name", "link", "title", "note"}
            link = card["link"] or "-"
            lines.append(
                f"  {card['id']}  {card['file_name']}  {link}  {card['title']}"
            )
            if card["note"]:
                lines.append(f"    note: {card['note']}")
    lines.append(
        "[blocked-version] another version is stored; fetch could not get these"
    )
    for version in document["blocked"]:
        assert set(version) == {
            "id",
            "file_name",
            "link",
            "title",
            "fetch_status",
            "description",
        }
        link = version["link"] or "-"
        lines.append(
            f"  {version['id']}  {version['file_name']}  {link}  "
            f"{version['title']}"
        )
        lines.append(
            f"    fetch_status: {version['fetch_status']}: "
            f"{version['description']}"
        )
    assert text.splitlines() == lines


@pytest.mark.usefixtures("example_config")
@pytest.mark.parametrize("name", ["solo", "team"])
def test_workspace_json_rebuilds_the_text(notes: Path, name: str) -> None:
    _, text, _ = run(notes, "--workspace", name, "workspace")
    _, document, _ = run_json(notes, "--workspace", name, "workspace")
    lines = [
        f"workspace: {document['workspace']}",
        "classification: " + " < ".join(document["classification"]),
    ]
    lines += [f"notes: {repository}" for repository in document["notes"]]
    for store in document["stores"]:
        assert set(store) == {"name", "kind", "max_level", "primary"}
        role = ", primary" if store["primary"] else ""
        lines.append(
            f"store: {store['name']} ({store['kind']}, "
            f"max_level={store['max_level']}{role})"
        )
    assert text.splitlines() == lines
    # Only the stores of the selected workspace are listed.
    other = "team-local" if name == "solo" else "solo-local"
    assert other not in json.dumps(document)


@pytest.mark.usefixtures("example_config", "library")
def test_json_leaves_out_card_fields_the_text_hides(notes: Path) -> None:
    for command in ("inventory", "queue", "check"):
        _, out, _ = run(notes, command, "--json")
        for hidden in ('"tlp"', "TLP:", '"identifiers"', "10.5555/"):
            assert hidden not in out, (command, hidden)
