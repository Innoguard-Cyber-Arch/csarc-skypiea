"""Tests for new files in the store folder and the sync state (Issue #194).

The checks run on a workspace with two primary local stores, so a file can
sit in one store and miss the other. The list reads the first local store.
"""

import hashlib
import json
import re
from pathlib import Path
from typing import Any

import pytest
from conftest import make_pdf

from csarc_skypiea.cards import CardRepository, FileRecord, SourceCard, Version
from csarc_skypiea.cli import main as _cli  # noqa: F401  (import order)
from csarc_skypiea.config import load_config
from csarc_skypiea.gui.data import GuiData
from csarc_skypiea.gui.files import (
    AUDIT_FILE,
    files_document,
    sync,
    take_in,
)
from csarc_skypiea.gui.write import WriteError
from csarc_skypiea.store import StoreError

PDF = make_pdf("Dropped paper", info_title="A Dropped Paper")
OTHER = make_pdf("Other paper", info_title="Another Paper")
CONFIG = """\
default_workspace = "w"

[workspaces.w]
classification = ["public", "personal", "private"]
notes = ["git@example.invalid:o/n.git"]
stores = ["a", "b", "small"]

[stores.a]
kind = "local"
path = "{a}"
max_level = "private"
primary = true

[stores.b]
kind = "local"
path = "{b}"
max_level = "private"
primary = true

[stores.small]
kind = "local"
path = "{small}"
max_level = "personal"
primary = true
"""


def digest(data: bytes) -> str:
    """Return the bare sha256 of ``data``."""
    return hashlib.sha256(data).hexdigest()


class Setup:
    """A workspace of three primary stores and an empty notes folder."""

    def __init__(self, tmp_path: Path) -> None:
        self.a = tmp_path / "store-a"
        self.b = tmp_path / "store-b"
        self.small = tmp_path / "store-small"
        for folder in (self.a, self.b, self.small):
            folder.mkdir()
        self.notes = tmp_path / "notes"
        (self.notes / "sources").mkdir(parents=True)
        config = tmp_path / "config.toml"
        config.write_text(
            CONFIG.format(a=self.a, b=self.b, small=self.small),
            encoding="utf-8",
        )
        loaded = load_config(config)
        self.data = GuiData(
            loaded, loaded.select_workspace(None), self.notes, lambda _: None
        )

    def store(self, name: str) -> Any:  # noqa: ANN401
        """Return the opened store called ``name``."""
        return next(s for s in self.data.stores if s.name == name)

    def new(self) -> dict[str, Any]:
        """Return the files document."""
        return files_document(self.data)

    def card_files(self) -> list[str]:
        """Return the names of the card files."""
        return sorted(p.name for p in (self.notes / "sources").glob("*.yaml"))

    def audit(self) -> list[dict[str, Any]]:
        """Return the audit entries."""
        path = self.notes / AUDIT_FILE
        if not path.is_file():
            return []
        return [json.loads(line) for line in path.read_text().splitlines()]


@pytest.fixture
def setup(tmp_path: Path) -> Setup:
    return Setup(tmp_path)


def listed(document: dict[str, Any]) -> list[dict[str, Any]]:
    return document["new_files"]


def drop(setup: Setup, name: str, data: bytes) -> Path:
    """Put a file below the first store folder, as the user would."""
    path = setup.a / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


BODY = {
    "title": "A Dropped Paper",
    "authors": ["Ada Lovelace"],
    "year": 2024,
    "level": "personal",
}


def test_empty_folder_lists_nothing(setup: Setup) -> None:
    document = setup.new()
    assert document["has_local_store"] is True
    assert listed(document) == []
    assert document["pending_sync"] == []


def test_without_a_store_folder_the_list_is_empty_and_no_error(
    tmp_path: Path,
) -> None:
    setup = Setup(tmp_path)
    setup.a.rmdir()
    document = setup.new()
    assert document["has_local_store"] is False
    assert listed(document) == []


def test_new_file_shows_name_size_and_hash(setup: Setup) -> None:
    drop(setup, "papers/x.pdf", PDF)
    entry = listed(setup.new())[0]
    assert entry["kind"] == "new"
    assert entry["names"] == ["papers/x.pdf"]
    assert entry["size"] == len(PDF)
    assert entry["sha256"] == digest(PDF)
    assert entry["pdf"] is True
    assert entry["title"] == "A Dropped Paper"


def test_answer_names_no_absolute_path(setup: Setup) -> None:
    drop(setup, "x.pdf", PDF)
    assert str(setup.a) not in json.dumps(setup.new())


def test_blobs_derived_and_hidden_files_are_not_new(setup: Setup) -> None:
    (setup.a / "derived" / "ab").mkdir(parents=True)
    (setup.a / "derived" / "ab" / "t.txt").write_text("text")
    drop(setup, ".DS_Store", b"x")
    drop(setup, ".hidden/y.pdf", PDF)
    assert listed(setup.new()) == []


def test_same_content_twice_is_one_entry(setup: Setup) -> None:
    drop(setup, "one.pdf", PDF)
    drop(setup, "deep/two.pdf", PDF)
    entries = listed(setup.new())
    assert len(entries) == 1
    assert entries[0]["names"] == ["deep/two.pdf", "one.pdf"]


def test_file_with_a_card_is_not_listed(setup: Setup) -> None:
    drop(setup, "x.pdf", PDF)
    take_in(setup.data, {"sha256": digest(PDF), **BODY})
    assert listed(setup.new()) == []


def test_orphan_blob_is_listed(setup: Setup) -> None:
    setup.store("a").put_bytes(OTHER, level="public")
    entry = listed(setup.new())[0]
    assert entry["kind"] == "orphan"
    assert entry["names"] == []
    assert entry["sha256"] == digest(OTHER)


def test_take_in_stores_everywhere_then_writes_the_card(
    setup: Setup,
) -> None:
    path = drop(setup, "x.pdf", PDF)
    answer = take_in(setup.data, {"sha256": digest(PDF), **BODY})
    assert answer["result"]["card"] == "w:lovelace-2024-dropped-paper"
    assert setup.card_files() == ["lovelace-2024-dropped-paper.yaml"]
    for name in ("a", "b", "small"):
        assert setup.store(name).has(digest(PDF))
    assert path.read_bytes() == PDF
    cards = CardRepository(setup.notes).load_all()
    assert cards[0].classification == "personal"
    assert cards[0].versions[0].files[0].sha256 == f"sha256:{digest(PDF)}"
    assert setup.audit()[0]["action"] == "take-in"
    assert sorted(answer["files"]) == [
        AUDIT_FILE,
        "sources/lovelace-2024-dropped-paper.yaml",
    ]
    assert listed(setup.new()) == []


def test_take_in_of_an_orphan(setup: Setup) -> None:
    setup.store("a").put_bytes(OTHER, level="public")
    take_in(
        setup.data,
        {"sha256": digest(OTHER), "title": "Another Paper", "level": "public"},
    )
    card = CardRepository(setup.notes).load_all()[0]
    assert card.classification == "public"
    assert setup.store("b").has(digest(OTHER))


def test_same_hash_is_not_taken_in_twice(setup: Setup) -> None:
    drop(setup, "x.pdf", PDF)
    take_in(setup.data, {"sha256": digest(PDF), **BODY})
    drop(setup, "copy.pdf", PDF)
    with pytest.raises(WriteError, match="already has card"):
        take_in(setup.data, {"sha256": digest(PDF), **BODY})
    assert len(setup.card_files()) == 1
    assert len(setup.audit()) == 1


def test_new_files_intake_leaves_no_half_card(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    drop(setup, "x.pdf", PDF)
    backend = setup.store("b").backend

    def broken(*_: object, **__: object) -> None:
        raise StoreError("store b is down")

    monkeypatch.setattr(backend, "create", broken)
    with pytest.raises(StoreError):
        take_in(setup.data, {"sha256": digest(PDF), **BODY})
    assert setup.card_files() == []
    assert setup.audit() == []
    entry = listed(setup.new())[0]
    assert entry["sha256"] == digest(PDF)


def test_level_above_a_primary_store_refuses_before_any_write(
    setup: Setup,
) -> None:
    drop(setup, "x.pdf", PDF)
    with pytest.raises(StoreError):
        take_in(setup.data, {"sha256": digest(PDF), **BODY, "level": "private"})
    assert setup.card_files() == []
    assert not setup.store("a").has(digest(PDF))


def test_levels_a_primary_store_refuses_are_not_offered(setup: Setup) -> None:
    document = setup.new()
    assert document["levels"] == ["public", "personal", "private"]
    assert document["writable_levels"] == ["public", "personal"]


def test_blocked_levels_are_explained_and_match_the_choices(
    setup: Setup,
) -> None:
    document = setup.new()
    assert document["level_limits"] == [
        {"level": "private", "refused_by": ["small"]}
    ]
    blocked = {item["level"] for item in document["level_limits"]}
    assert blocked == set(document["levels"]) - set(document["writable_levels"])


def test_nothing_to_explain_when_every_level_can_be_chosen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(
        globals(), "CONFIG", CONFIG.replace('["a", "b", "small"]', '["a", "b"]')
    )
    document = Setup(tmp_path).new()
    assert document["level_limits"] == []
    assert document["writable_levels"] == document["levels"]


def test_the_explanation_names_stores_and_levels_only(setup: Setup) -> None:
    text = json.dumps(setup.new()["level_limits"])
    assert str(setup.small) not in text
    assert "/" not in text


def test_level_is_required(setup: Setup) -> None:
    drop(setup, "x.pdf", PDF)
    body = {k: v for k, v in BODY.items() if k != "level"}
    with pytest.raises(WriteError, match="'level' is required"):
        take_in(setup.data, {"sha256": digest(PDF), **body})
    assert setup.card_files() == []


def test_only_a_pdf_can_be_taken_in(setup: Setup) -> None:
    drop(setup, "notes.txt", b"plain text")
    with pytest.raises(WriteError, match="PDF"):
        take_in(setup.data, {"sha256": digest(b"plain text"), **BODY})
    assert setup.card_files() == []


@pytest.mark.parametrize(
    "extra",
    [
        {"path": "../x.pdf"},
        {"title": ""},
        {"year": "2024"},
        {"year": 99999},
        {"level": "ultra"},
        {"tlp": "TLP:PINK"},
        {"authors": "Ada"},
    ],
)
def test_bad_requests_change_nothing(
    setup: Setup, extra: dict[str, Any]
) -> None:
    drop(setup, "x.pdf", PDF)
    with pytest.raises(WriteError):
        take_in(setup.data, {"sha256": digest(PDF), **BODY, **extra})
    assert setup.card_files() == []
    assert setup.audit() == []


def test_unknown_hash_is_not_found(setup: Setup) -> None:
    with pytest.raises(WriteError, match="scan again"):
        take_in(setup.data, {"sha256": "0" * 64, **BODY})


def test_scan_does_not_follow_links_out_of_the_store_folder(
    setup: Setup, tmp_path: Path
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.pdf").write_bytes(PDF)
    (setup.a / "link.pdf").symlink_to(outside / "secret.pdf")
    (setup.a / "linked").symlink_to(outside, target_is_directory=True)
    document = setup.new()
    assert listed(document) == []
    assert sorted(document["skipped"]) == [
        "link.pdf: symbolic link",
        "linked: symbolic link",
    ]


def card_in_one_store(setup: Setup, level: str = "personal") -> str:
    """Add a card whose file is in store a only; return its hash."""
    setup.store("a").put_bytes(PDF, level="public")
    version = Version("v:p-1@published", "published", "published")
    version.files.append(
        FileRecord(
            f"sha256:{digest(PDF)}", len(PDF), "application/pdf", "t", "2026"
        )
    )
    CardRepository(setup.notes).save(
        SourceCard(
            id="w:p-1",
            title="P",
            status="downloaded",
            classification=level,
            tlp="TLP:RED",
            added="2026-12-01",
            versions=[version],
        )
    )
    return digest(PDF)


def test_version_in_some_primary_stores_waits_for_a_sync(
    setup: Setup,
) -> None:
    card_in_one_store(setup)
    (waiting,) = setup.new()["pending_sync"]
    assert waiting["card"] == "w:p-1"
    assert waiting["present"] == ["a"]
    assert waiting["missing"] == ["b", "small"]


def test_a_store_below_the_card_level_is_not_a_missing_store(
    setup: Setup,
) -> None:
    card_in_one_store(setup, level="private")
    (waiting,) = setup.new()["pending_sync"]
    assert waiting["missing"] == ["b"]


def test_one_click_sync_fills_the_missing_stores(setup: Setup) -> None:
    sha = card_in_one_store(setup)
    answer = sync(setup.data, {"sha256": sha})
    assert answer["result"]["stores"] == ["b", "small"]
    assert setup.store("b").has(sha)
    assert setup.new()["pending_sync"] == []
    assert setup.audit()[0]["action"] == "sync"
    with pytest.raises(WriteError, match="already in every"):
        sync(setup.data, {"sha256": sha})


def test_sync_of_an_unknown_file_is_refused(setup: Setup) -> None:
    with pytest.raises(WriteError, match="No card"):
        sync(setup.data, {"sha256": "1" * 64})


def test_an_unreachable_store_is_reported_not_fatal(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    card_in_one_store(setup)

    def down(_: str) -> bool:
        raise StoreError("down")

    monkeypatch.setattr(setup.store("b"), "has", down)
    document = setup.new()
    assert document["unreachable"] == ["b"]


def test_refresh_reuses_hashes_of_unchanged_files(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    drop(setup, "x.pdf", PDF)
    setup.new()
    calls: list[int] = []
    original = Path.read_bytes

    def counting(self: Path) -> bytes:
        calls.append(1)
        return original(self)

    monkeypatch.setattr(Path, "read_bytes", counting)
    setup.new()
    assert calls == []


def test_front_end_calls_only_endpoints_that_exist() -> None:
    from csarc_skypiea.gui.documents import ENDPOINTS

    static = Path(__file__).parents[1] / "src/csarc_skypiea/gui/static"
    text = (static / "documents.js").read_text(encoding="utf-8")
    used = set(re.findall(r"'(document-[a-z-]+)'", text))
    assert {"document-take-in", "document-sync"} <= used
    assert used <= set(ENDPOINTS)
