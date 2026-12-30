"""Tests for the locations panel (Issue #193).

The panel shows where the notes repository, the stores and the cache are,
and which stores hold the file of each card version. It must never show a
credential. The S3 store here has no network: the autouse ``no_network``
fixture blocks every connection, so the store counts as unreachable.
"""

import json
from pathlib import Path
from typing import Any

import pytest
from conftest import make_pdf

from csarc_skypiea.cards import CardRepository, FileRecord, SourceCard, Version
from csarc_skypiea.cli import main as _cli  # noqa: F401  (import order)
from csarc_skypiea.config import load_config
from csarc_skypiea.gui.data import GuiData
from csarc_skypiea.gui.locations import locations_document, redact_url
from csarc_skypiea.net import NetworkError
from csarc_skypiea.store import credentials as store_credentials
from csarc_skypiea.store.s3 import S3Backend

SECRET_ITEM = "my-private-keychain-item"  # noqa: S105
SECRET_VAR = "MY_PRIVATE_ENV_VARIABLE"  # noqa: S105
PDF = make_pdf("Located paper", info_title="A Located Paper")
CONFIG = """\
default_workspace = "w"

[workspaces.w]
classification = ["public", "personal", "private"]
notes = ["git@example.invalid:o/n.git"]
stores = ["disk", "online"]

[stores.disk]
kind = "local"
path = "{disk}"
max_level = "private"
primary = true

[stores.online]
kind = "s3"
endpoint = "https://account.example.invalid"
bucket = "the-bucket"
credentials = "{credentials}"
max_level = "personal"
primary = true

[cache]
path = "{cache}"
max_bytes = 4096
"""


def build(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    credentials: str = f"keychain:{SECRET_ITEM}",
) -> GuiData:
    """Return GuiData for a local store plus an S3 store with no network."""
    monkeypatch.setenv(SECRET_VAR, "key-id:secret-value")

    def offline(*_: object, **__: object) -> bool:
        raise NetworkError("no connection")

    monkeypatch.setattr(S3Backend, "exists", offline)
    # No real keychain: the same fake on every machine, with or without the
    # keyring package or a backend.
    monkeypatch.setattr(
        store_credentials,
        "_keyring_reader",
        lambda: lambda _service, _account: "key-id:secret-value",
    )
    disk = tmp_path / "disk"
    disk.mkdir(parents=True)
    notes = tmp_path / "notes"
    (notes / "sources").mkdir(parents=True)
    config = tmp_path / "config.toml"
    config.write_text(
        CONFIG.format(
            disk=disk, cache=tmp_path / "cache", credentials=credentials
        ),
        encoding="utf-8",
    )
    loaded = load_config(config)
    return GuiData(loaded, loaded.select_workspace(None), notes, lambda _: None)


def add_card(data: GuiData, content: bytes, *, store: bool) -> str:
    """Write a card for ``content``; put the file in the local store."""
    import hashlib

    digest = hashlib.sha256(content).hexdigest()
    if store:
        local = next(s for s in data.stores if s.name == "disk")
        local.put_bytes(content, level="public")
    version = Version("v:located@manual", "published", "manual")
    version.files.append(
        FileRecord(
            f"sha256:{digest}", len(content), "application/pdf", "t", "2026"
        )
    )
    card = SourceCard(
        id="w:located",
        title="Located",
        status="downloaded",
        classification="public",
        tlp="TLP:CLEAR",
        added="2026-12-28",
        versions=[version],
    )
    CardRepository(data.notes).save(card)
    return digest


def test_stores_show_kind_limit_and_primary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = build(tmp_path, monkeypatch)
    stores = {s["name"]: s for s in locations_document(data)["stores"]}
    assert stores["disk"]["kind"] == "local"
    assert stores["disk"]["path"] == str(tmp_path / "disk")
    assert stores["disk"]["max_level"] == "private"
    assert stores["disk"]["primary"] is True
    assert stores["online"]["kind"] == "s3"
    assert stores["online"]["bucket"] == "the-bucket"
    assert stores["online"]["max_level"] == "personal"
    assert stores["online"]["path"] is None


def test_credentials_are_reduced_to_their_kind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for reference, kind in (
        (f"keychain:{SECRET_ITEM}", "keychain"),
        (f"env:{SECRET_VAR}", "env"),
    ):
        data = build(tmp_path / kind, monkeypatch, reference)
        text = json.dumps(locations_document(data))
        online = next(
            s
            for s in locations_document(data)["stores"]
            if s["name"] == "online"
        )
        assert online["credentials"] == kind
        assert SECRET_ITEM not in text
        assert SECRET_VAR not in text
        assert "hunter2" not in text
        assert "secret-value" not in text


def test_url_userinfo_is_removed() -> None:
    assert redact_url("https://u:p@host.example/x") == "https://host.example/x"
    assert redact_url("git@host.example:o/n.git") == "git@host.example:o/n.git"
    assert redact_url("https://host.example/x") == "https://host.example/x"


def test_notes_remote_is_read_from_git_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = build(tmp_path, monkeypatch)
    git = data.notes / ".git"
    git.mkdir()
    (git / "config").write_text(
        '[core]\n\tbare = false\n[remote "origin"]\n'
        "\turl = https://tok:en@host.example/o/n.git\n",
        encoding="utf-8",
    )
    notes = locations_document(data)["notes"]
    assert notes["path"] == str(data.notes)
    assert notes["remote"] == "https://host.example/o/n.git"
    assert notes["remote_name"] == "origin"
    assert "tok:en" not in json.dumps(notes)


def test_relative_notes_path_is_shown_in_full(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = build(tmp_path, monkeypatch)
    monkeypatch.chdir(data.notes)
    data.notes = Path(".")
    shown = locations_document(data)["notes"]["path"]
    assert shown == str(data.notes.resolve())
    assert shown != "."


def test_notes_without_git_or_remote_do_not_fail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = build(tmp_path, monkeypatch)
    assert locations_document(data)["notes"]["remote"] is None
    (data.notes / ".git").mkdir()
    (data.notes / ".git" / "config").write_text("not [ valid", encoding="utf-8")
    assert locations_document(data)["notes"]["remote"] is None


def test_worktree_git_file_points_to_the_common_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = build(tmp_path, monkeypatch)
    common = tmp_path / "main.git"
    (common / "worktrees" / "x").mkdir(parents=True)
    (common / "config").write_text(
        '[remote "origin"]\n\turl = git@host.example:o/n.git\n',
        encoding="utf-8",
    )
    (common / "worktrees" / "x" / "commondir").write_text("../..\n")
    (data.notes / ".git").write_text(
        f"gitdir: {common / 'worktrees' / 'x'}\n", encoding="utf-8"
    )
    remote = locations_document(data)["notes"]["remote"]
    assert remote == "git@host.example:o/n.git"


def test_cache_shows_path_use_and_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = build(tmp_path, monkeypatch)
    cache = locations_document(data)["cache"]
    assert cache["path"] == str(tmp_path / "cache")
    assert cache["used_bytes"] == 0
    assert cache["limit_bytes"] == 4096


def test_version_in_a_local_store_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = build(tmp_path, monkeypatch)
    add_card(data, PDF, store=True)
    (version,) = locations_document(data)["versions"]
    assert version["where"] == "local"
    assert version["stores"] == ["disk"]
    assert version["unreachable"] == ["online"]  # not opened: no network


def test_version_without_any_file_is_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = build(tmp_path, monkeypatch)
    add_card(data, PDF, store=False)
    (version,) = locations_document(data)["versions"]
    assert version["where"] == "none"
    assert version["stores"] == []


def test_unreachable_store_does_not_fail_the_panel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = build(tmp_path, monkeypatch)
    add_card(data, PDF, store=True)
    document = locations_document(data)
    assert {s["name"] for s in document["stores"]} == {"disk", "online"}


def test_levels_a_primary_store_refuses_are_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = build(tmp_path, monkeypatch)
    document = locations_document(data)
    assert document["writable_levels"] == ["public", "personal", "private"]
    assert document["level_limits"] == [
        {"level": "private", "refused_by": ["online"]}
    ]


def test_panel_answer_has_only_whitelisted_store_fields(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = build(tmp_path, monkeypatch)
    for store in locations_document(data)["stores"]:
        assert set(store) == {
            "name",
            "kind",
            "max_level",
            "primary",
            "opened",
            "path",
            "endpoint",
            "bucket",
            "credentials",
        }


def test_panel_does_not_change_any_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = build(tmp_path, monkeypatch)
    add_card(data, PDF, store=True)
    before = sorted(p.relative_to(tmp_path) for p in tmp_path.rglob("*"))
    locations_document(data)
    after = sorted(p.relative_to(tmp_path) for p in tmp_path.rglob("*"))
    assert before == after


def test_front_end_asks_only_the_locations_endpoint() -> None:
    from csarc_skypiea.gui import server

    script = Path(server.__file__).with_name("static") / "locations.js"
    text = script.read_text(encoding="utf-8")
    assert "/api/locations" in text
    assert "innerHTML" not in text
    _: Any = None
