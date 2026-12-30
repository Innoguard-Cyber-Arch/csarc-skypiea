"""Tests for ``csarc-skypiea init`` (Issue #210).

``init`` writes the first configuration from two answers and must never
change a file that exists. Every test uses a temporary folder as the
configuration file and the two folders; nothing reads the real home.
"""

import io
from pathlib import Path

import pytest

from csarc_skypiea.cli import main
from csarc_skypiea.config import LocalStoreConfig, load_config


class Terminal(io.StringIO):
    """A stdin that looks like a terminal."""

    def isatty(self) -> bool:
        return True


def run(
    config: Path, *args: str, stdin: io.StringIO | None = None
) -> tuple[int, str, str]:
    """Run ``csarc-skypiea --config <config> init ...``."""
    out, err = io.StringIO(), io.StringIO()
    status = main(
        ["--config", str(config), "init", *args],
        stdout=out,
        stderr=err,
        stdin=io.StringIO() if stdin is None else stdin,
    )
    return status, out.getvalue(), err.getvalue()


def test_init_writes_a_config_the_loader_accepts(tmp_path: Path) -> None:
    config = tmp_path / "config" / "config.toml"
    notes, sources = tmp_path / "notes", tmp_path / "sources"
    status, out, _ = run(
        config, "--notes", str(notes), "--sources", str(sources)
    )
    assert status == 0
    loaded = load_config(config)
    workspace = loaded.workspaces["me"]
    assert workspace.classification == (
        "public",
        "personal",
        "private",
        "secret",
    )
    assert workspace.path == notes
    (store,) = loaded.stores_for(workspace)
    assert isinstance(store, LocalStoreConfig)
    assert store.primary is True
    assert store.max_level == "secret"
    assert store.path == sources
    assert loaded.default_workspace == "me"
    assert str(config) in out
    assert "csarc-skypiea gui" in out


def test_init_creates_the_folders(tmp_path: Path) -> None:
    notes, sources = tmp_path / "a" / "notes", tmp_path / "b" / "sources"
    run(tmp_path / "c.toml", "--notes", str(notes), "--sources", str(sources))
    assert notes.is_dir()
    assert sources.is_dir()


def test_init_never_overwrites_an_existing_config(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    config.write_text("# my own settings\n", encoding="utf-8")
    status, out, err = run(
        config,
        "--notes",
        str(tmp_path / "n"),
        "--sources",
        str(tmp_path / "s"),
    )
    assert status == 1
    assert config.read_text(encoding="utf-8") == "# my own settings\n"
    assert str(config) in err
    assert "--config" in err
    assert out == ""
    # Nothing was created either.
    assert not (tmp_path / "n").exists()
    assert not (tmp_path / "s").exists()


def test_without_a_terminal_a_missing_flag_fails_and_names_it(
    tmp_path: Path,
) -> None:
    config = tmp_path / "config.toml"
    status, _, err = run(config, "--notes", str(tmp_path / "n"))
    assert status == 1
    assert "pass --sources," in err
    assert not config.exists()


def test_in_a_terminal_it_asks_and_enter_takes_the_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    config = tmp_path / "config.toml"
    status, out, _ = run(config, stdin=Terminal("\n\n"))
    assert status == 0
    assert "Folder for your notes" in out
    assert (tmp_path / "csarc-skypiea" / "notes").is_dir()
    assert (tmp_path / "csarc-skypiea" / "sources").is_dir()
    assert load_config(config).workspaces["me"].path == (
        tmp_path / "csarc-skypiea" / "notes"
    )


def test_in_a_terminal_an_answer_replaces_the_default(
    tmp_path: Path,
) -> None:
    notes, sources = tmp_path / "my notes", tmp_path / "my sources"
    config = tmp_path / "config.toml"
    status, _, _ = run(config, stdin=Terminal(f"{notes}\n{sources}\n"))
    assert status == 0
    assert load_config(config).workspaces["me"].path == notes


def test_a_bad_workspace_name_writes_nothing(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    status, _, err = run(
        config,
        "--name",
        "bad name!",
        "--notes",
        str(tmp_path / "n"),
        "--sources",
        str(tmp_path / "s"),
    )
    assert status == 1
    assert "not valid" in err
    assert not config.exists()
    assert not (tmp_path / "n").exists()


def test_generated_config_holds_no_credential_or_s3_store(
    tmp_path: Path,
) -> None:
    config = tmp_path / "config.toml"
    run(
        config,
        "--notes",
        str(tmp_path / "n"),
        "--sources",
        str(tmp_path / "s"),
    )
    text = config.read_text(encoding="utf-8")
    for word in ("credentials", "keychain", "endpoint", "bucket", "s3"):
        assert word not in text


def test_workspace_command_runs_after_init(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = tmp_path / "config.toml"
    run(
        config,
        "--notes",
        str(tmp_path / "n"),
        "--sources",
        str(tmp_path / "s"),
    )
    out, err = io.StringIO(), io.StringIO()
    status = main(
        ["--config", str(config), "workspace"], stdout=out, stderr=err
    )
    assert status == 0, err.getvalue()
    assert (
        "store: me-local (local, max_level=secret, primary)" in out.getvalue()
    )
    capsys.readouterr()


def test_a_path_with_quotes_and_non_ascii_is_written_safely(
    tmp_path: Path,
) -> None:
    notes = tmp_path / 'we"ird 筆記'
    config = tmp_path / "config.toml"
    status, _, _ = run(
        config, "--notes", str(notes), "--sources", str(tmp_path / "s")
    )
    assert status == 0
    assert load_config(config).workspaces["me"].path == notes


def test_a_relative_folder_is_written_as_a_full_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    config = tmp_path / "config.toml"
    status, _, _ = run(config, "--notes", "notes/../mine", "--sources", "files")
    assert status == 0
    loaded = load_config(config)
    assert loaded.workspaces["me"].path == tmp_path / "mine"
    (store,) = loaded.stores_for(loaded.workspaces["me"])
    assert isinstance(store, LocalStoreConfig)
    assert store.path == tmp_path / "files"


def test_notes_and_files_may_not_share_a_folder(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    for notes, sources in (
        (tmp_path / "a", tmp_path / "a"),
        (tmp_path / "a", tmp_path / "a" / "files"),
        (tmp_path / "a" / "notes", tmp_path / "a"),
    ):
        status, _, err = run(
            config, "--notes", str(notes), "--sources", str(sources)
        )
        assert status == 1
        assert "separate folders" in err
    assert not config.exists()
    assert not (tmp_path / "a").exists()
