# ruff: noqa: F811 (fixtures are imported from test_check)
import argparse
import hashlib
import io
import json
import subprocess
import sys
from importlib.metadata import entry_points
from pathlib import Path

import pytest
from conftest import FakeHttp
from test_check import Run, clean, cli, make_card, notes, store  # noqa: F401

from csarc_skypiea.cards import CardRepository, SourceCard
from csarc_skypiea.cli import build_parser, main
from csarc_skypiea.commands import COMMANDS
from csarc_skypiea.config import CONFIG_ENV

DATA = b"example source file\n"
DIGEST = hashlib.sha256(DATA).hexdigest()


def run(*argv: str, http: FakeHttp | None = None) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    status = main(list(argv), stdout=out, stderr=err, http=http or FakeHttp())
    return status, out.getvalue(), err.getvalue()


@pytest.fixture
def source(tmp_path: Path) -> Path:
    path = tmp_path / "paper.pdf"
    path.write_bytes(DATA)
    return path


def test_console_script_is_registered() -> None:
    (script,) = entry_points(group="console_scripts", name="csarc-skypiea")
    assert script.value == "csarc_skypiea.cli:main"


# AC2: every command names the current workspace.

ARGV_BY_COMMAND = {
    "workspace": [["workspace"]],
    "search": [["search", "indirect", "prompt", "injection", "--limit", "2"]],
    "intake": [["intake", "2302.12173", "--level", "{level}"]],
    "fetch": [["fetch"]],
    "queue": [["queue"]],
    "mark-manual": [
        [
            "mark-manual",
            "w:greshake-2023-not-what-youve-signed",
            "--reason",
            "paywall",
        ]
    ],
    "source": [
        ["source", "distribution", "w:greshake-2023-not-what-youve-signed"]
    ],
    "scan": [["scan", "{folder}"]],
    "check": [["check"]],
    "inventory": [["inventory"]],
    "extract": [["extract"]],
    "rag-manifest": [["rag-manifest", "--output", "{folder}/manifest.json"]],
    "island": [
        ["island", "new", "pi", "--kind", "once", "--question", "Why?"],
        ["island", "list"],
    ],
    "layout": [["layout"]],
    "export-public": [["export-public", "--dry-run"]],
    "topics": [["topics"]],
    "store": [
        ["store", "put", "{source}", "--level", "{level}"],
        ["store", "verify", DIGEST],
        ["store", "range", DIGEST, "--length", "7"],
        ["store", "get", DIGEST],
    ],
}


# 'gui' and 'serve' serve until they are stopped; test_gui.py and
# test_service.py check them. 'service-audit' needs an audit file;
# test_service_audit.py checks it, and 'service-content' needs a git
# checkout; test_service_content.py checks it, and 'service-limits' only
# prints configured numbers; test_service_limits.py checks it. 'text' needs
# an extracted card; its workspace line is checked below. 'demo' needs a git
# checkout with a remote; test_public_demo.py checks it.
SERVING_COMMANDS = {
    "demo",
    "gui",
    "serve",
    "service-audit",
    "service-content",
    "service-limits",
    "text",
}


def test_every_command_has_a_workspace_case() -> None:
    names = {c.name for c in COMMANDS}
    assert set(ARGV_BY_COMMAND) | SERVING_COMMANDS == names


@pytest.mark.usefixtures("example_config")
@pytest.mark.parametrize(
    "argv",
    [argv for cases in ARGV_BY_COMMAND.values() for argv in cases],
    ids=lambda argv: " ".join(argv[:2]),
)
@pytest.mark.parametrize("workspace", [None, "solo", "team"])
def test_output_starts_with_workspace(
    argv: list[str],
    workspace: str | None,
    source: Path,
    tmp_path: Path,
    fake_http: FakeHttp,
) -> None:
    level = "open" if workspace == "team" else "public"
    folder = tmp_path / "drop"
    folder.mkdir()
    args = [a.format(source=source, level=level, folder=folder) for a in argv]
    args = ["--notes", str(tmp_path / "notes"), *args]
    if workspace is not None:
        args = ["--workspace", workspace, *args]
    if "store" in args and DIGEST in args:
        before = args[: args.index("store") + 1]
        run(*before, "put", str(source), "--level", level)
    if "mark-manual" in args or "source" in args:
        before = args[
            : args.index("mark-manual" if "mark-manual" in args else "source")
        ]
        run(*before, "intake", "2302.12173", "--level", level, http=fake_http)
    status, out, err = run(*args, http=fake_http)
    assert status == 0, err
    if "layout" in args:
        # A JSON command names the workspace in the document.
        assert json.loads(out)["workspace"] == (workspace or "solo")
        return
    assert out.splitlines()[0] == f"workspace: {workspace or 'solo'}"


@pytest.mark.usefixtures("example_config")
def test_workspace_option_after_subcommand(source: Path) -> None:
    status, out, _ = run(
        "store", "put", str(source), "--workspace", "team", "--level", "open"
    )
    assert status == 0
    assert out.splitlines()[0] == "workspace: team"


@pytest.mark.usefixtures("example_config")
def test_workspace_command_lists_details() -> None:
    status, out, _ = run("workspace")
    assert status == 0
    assert out.splitlines() == [
        "workspace: solo",
        "classification: public < personal < private < secret",
        "notes: git@example.invalid:owner/notes.git",
        "store: solo-local (local, max_level=secret, primary)",
        "store: solo-archive (local, max_level=personal)",
        "store: solo-s3 (s3, max_level=personal)",
    ]


@pytest.mark.usefixtures("example_config")
def test_unknown_workspace_fails() -> None:
    status, out, err = run("--workspace", "nobody", "workspace")
    assert status == 1
    assert out == ""
    assert err.startswith("ERROR: Workspace 'nobody' is unknown")


# AC1 through the CLI: every problem is listed.


def test_config_errors_are_listed_together(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "config.toml"
    path.write_text(
        'default_workspace = "ghost"\n'
        "[workspaces.solo]\n"
        'classification = ["public"]\n'
        'stores = ["nowhere"]\n',
        encoding="utf-8",
    )
    monkeypatch.setenv(CONFIG_ENV, str(path))
    status, out, err = run("workspace")
    assert status == 1
    assert out == ""
    lines = err.splitlines()
    assert lines[0].startswith("ERROR: Configuration")
    assert "2 problems found" in lines[0]
    assert lines[1].startswith("  workspaces.solo.stores[0]: ")
    assert lines[2].startswith("  default_workspace: ")


def test_config_option_overrides_environment(
    example_config: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv(CONFIG_ENV, str(tmp_path / "absent.toml"))
    status, out, _ = run("--config", str(example_config), "workspace")
    assert status == 0
    assert out.startswith("workspace: solo\n")


def test_missing_config_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(CONFIG_ENV, str(tmp_path / "absent.toml"))
    status, _, err = run("workspace")
    assert status == 1
    assert "file: not found" in err


# AC3 and AC4 through the CLI.


@pytest.mark.usefixtures("example_config")
def test_store_put_and_verify(source: Path, isolated_home: Path) -> None:
    status, out, _ = run("store", "put", str(source), "--level", "public")
    assert status == 0
    assert f"OK: Stored 'sha256:{DIGEST}' in 'solo-local'." in out
    blob = (
        isolated_home
        / "stores"
        / "solo"
        / "blobs"
        / "sha256"
        / DIGEST[:2]
        / DIGEST
    )
    assert blob.read_bytes() == DATA
    status, out, _ = run("store", "put", str(source), "--level", "public")
    assert status == 0
    assert "already has" in out
    status, out, err = run("store", "verify", "sha256:" + DIGEST)
    assert status == 0
    assert f"OK: Store 'solo-local' has 'sha256:{DIGEST}'" in out
    assert "NOTICE: Store 'solo-archive' has no" in out
    assert err.startswith("WARNING: Store 'solo-s3' is not available")


@pytest.mark.usefixtures("example_config")
def test_store_put_refuses_level_above_limit(
    source: Path, isolated_home: Path
) -> None:
    status, out, err = run(
        "--workspace",
        "team",
        "store",
        "put",
        str(source),
        "--level",
        "restricted",
    )
    assert status == 1
    assert out == "workspace: team\n"
    assert "accepts level 'restricted'" in err
    assert not (isolated_home / "stores" / "team").exists()


@pytest.mark.usefixtures("example_config")
def test_store_put_refuses_wrong_digest(source: Path) -> None:
    status, _, err = run("store", "put", str(source), "--sha256", "0" * 64)
    assert status == 1
    assert err.startswith("ERROR: Write to store 'solo-local' was refused")


@pytest.mark.usefixtures("example_config")
def test_store_verify_missing_blob() -> None:
    status, _, err = run("store", "verify", DIGEST)
    assert status == 1
    assert "is missing" in err


@pytest.mark.usefixtures("example_config")
def test_store_verify_bad_digest() -> None:
    status, _, err = run("store", "verify", "not-a-digest")
    assert status == 1
    assert "is not valid" in err


def test_module_entry_point_runs() -> None:
    done = subprocess.run(
        [sys.executable, "-m", "csarc_skypiea", "--version"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0
    assert done.stdout.startswith("csarc-skypiea ")


def test_store_put_needs_a_primary_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, source: Path
) -> None:
    path = tmp_path / "config.toml"
    path.write_text(
        'default_workspace = "solo"\n'
        "[workspaces.solo]\n"
        'classification = ["public"]\n'
        'stores = ["archive"]\n'
        "[stores.archive]\n"
        'kind = "local"\n'
        'path = "~/archive"\n'
        'max_level = "public"\n',
        encoding="utf-8",
    )
    monkeypatch.setenv(CONFIG_ENV, str(path))
    status, out, err = run("store", "put", str(source))
    assert status == 1
    assert out == "workspace: solo\n"
    assert "has no primary store" in err


# Issue #121: text prints the extracted text of pages.


def test_text_single_page(cli: Run, clean: SourceCard) -> None:
    del clean
    assert cli("extract")[0] == 0
    status, out, err = cli("text", "w:alpha-2024", "2")
    assert status == 0, err
    assert out.splitlines() == ["workspace: solo", "second page"]


def test_text_page_range(cli: Run, clean: SourceCard) -> None:
    del clean
    cli("extract")
    status, out, _ = cli("text", "v:alpha-2024@published", "2-3")
    assert status == 0
    assert out.splitlines() == [
        "workspace: solo",
        "--- page 2 ---",
        "second page",
        "--- page 3 ---",
        "third page",
    ]


def test_text_json_lists_pages(cli: Run, clean: SourceCard) -> None:
    cli("extract")
    status, out, _ = cli("text", "alpha-2024", "1-2", "--json")
    assert status == 0
    document = json.loads(out)
    assert document["workspace"] == "solo"
    assert document["id"] == "w:alpha-2024"
    assert document["version"] == "v:alpha-2024@published"
    assert document["sha256"] == clean.versions[0].files[0].sha256
    assert document["pages"] == [
        {"page": 1, "text": "first page"},
        {"page": 2, "text": "second page"},
    ]


def test_text_page_past_the_end(cli: Run, clean: SourceCard) -> None:
    del clean
    cli("extract")
    status, out, err = cli("text", "w:alpha-2024", "3-4")
    assert status == 1
    assert "first page" not in out
    assert "Page 4 of 'w:alpha-2024' does not exist" in err
    assert "the text has 3 pages" in err


def test_text_not_extracted_yet(cli: Run, clean: SourceCard) -> None:
    del clean
    status, _, err = cli("text", "w:alpha-2024", "1")
    assert status == 1
    assert "not extracted yet" in err
    assert "Run 'csarc-skypiea extract w:alpha-2024' first." in err


def test_text_bad_pages_and_unknown_card(cli: Run, clean: SourceCard) -> None:
    del clean
    for pages in ("0", "x", "5-3", "../1", "-1"):
        status, _, err = cli("text", "w:alpha-2024", pages)
        assert status == 1
        assert f"Pages '{pages}' are not valid" in err
    status, _, err = cli("text", "w:none", "1")
    assert status == 1
    assert "was not found" in err


def test_text_card_without_file(cli: Run, notes: Path) -> None:
    CardRepository(notes).save(make_card("bare-2024"))
    status, _, err = cli("text", "w:bare-2024", "1")
    assert status == 1
    assert "has no stored file" in err


def test_text_path_safe(cli: Run, clean: SourceCard, notes: Path) -> None:
    cli("extract")
    # The file is found by the recorded digest, never by the argument.
    for wanted in (
        "../../etc/passwd",
        f"{notes}/x",
        clean.versions[0].files[0].sha256,
    ):
        status, out, err = cli("text", wanted, "1")
        assert status == 1
        assert "first page" not in out
        assert "was not found" in err


def test_text_reads_workspace_only(
    cli: Run, clean: SourceCard, notes: Path, isolated_home: Path
) -> None:
    del clean
    cli("extract")

    def snapshot(root: Path) -> dict[str, bytes]:
        return {
            str(p.relative_to(root)): p.read_bytes()
            for p in root.rglob("*")
            if p.is_file()
        }

    before = (snapshot(isolated_home), snapshot(notes))
    status, out, _ = cli("text", "w:alpha-2024", "1-3")
    assert status == 0
    assert (snapshot(isolated_home), snapshot(notes)) == before
    # A workspace without the file's store cannot read the text.
    status, _, err = cli("--workspace", "team", "text", "w:alpha-2024", "1")
    assert status == 1
    assert "not extracted yet" in err
    assert out.splitlines()[0] == "workspace: solo"


def mounted_config(tmp_path: Path, defaults: str) -> Path:
    for name in ("me", "team"):
        (tmp_path / name).mkdir(exist_ok=True)
    path = tmp_path / "mount.toml"
    path.write_text(
        f"""{defaults}
[workspaces.me]
classification = ["public", "private"]
path = "{tmp_path / "me"}"

[workspaces.team]
classification = ["public", "internal"]
path = "{tmp_path / "team"}"

[workspaces.loose]
classification = ["public"]
""",
        encoding="utf-8",
    )
    return path


def mounted(tmp_path: Path, *argv: str) -> tuple[int, str, str]:
    config = mounted_config(tmp_path, 'default_workspace = "me"')
    return run("--config", str(config), *argv)


def new_island(tmp_path: Path, workspace: str, code: str) -> None:
    status, _, err = mounted(
        tmp_path,
        "--workspace",
        workspace,
        "island",
        "new",
        code,
        "--kind",
        "once",
        "--question",
        "Why?",
    )
    assert status == 0, err


def test_workspace_path_is_the_notes_folder(tmp_path: Path) -> None:
    new_island(tmp_path, "me", "mine")
    assert (tmp_path / "me" / "islands" / "mine" / "island.yaml").is_file()
    status, out, _ = mounted(tmp_path, "island", "list")
    assert status == 0
    assert out.splitlines()[0] == "workspace: me"
    assert "mine" in out


def test_single_workspace_output_is_unchanged(tmp_path: Path) -> None:
    new_island(tmp_path, "me", "mine")
    config = mounted_config(tmp_path, 'default_workspace = "me"')
    via_path = run("--config", str(config), "island", "list")
    via_notes = run(
        "--config",
        str(config),
        "--notes",
        str(tmp_path / "me"),
        "island",
        "list",
    )
    assert via_path == via_notes
    # A single --workspace among default_workspaces is still one workspace.
    config = mounted_config(tmp_path, 'default_workspaces = ["me", "team"]')
    single = run("--config", str(config), "--workspace", "me", "island", "list")
    assert single == via_path
    as_json = run(
        "--config", str(config), "--workspace", "me", "island", "list", "--json"
    )
    assert json.loads(as_json[1])["workspace"] == "me"
    assert "workspaces" not in json.loads(as_json[1])


def test_two_workspaces_label_every_island(tmp_path: Path) -> None:
    new_island(tmp_path, "me", "mine")
    new_island(tmp_path, "team", "ours")
    status, out, err = mounted(
        tmp_path, "--workspace", "me", "--workspace", "team", "island", "list"
    )
    assert status == 0, err
    lines = out.splitlines()
    assert lines[0] == "workspaces: me, team"
    assert [line.split()[0] for line in lines[1:]] == ["[me]", "[team]"]
    assert "mine" in lines[1]
    assert "ours" in lines[2]


def test_default_workspaces_mount_without_a_flag(tmp_path: Path) -> None:
    new_island(tmp_path, "me", "mine")
    config = mounted_config(tmp_path, 'default_workspaces = ["me", "team"]')
    status, out, _ = run("--config", str(config), "island", "list")
    assert status == 0
    assert out.splitlines()[0] == "workspaces: me, team"


def test_two_workspaces_json_names_each_workspace(tmp_path: Path) -> None:
    new_island(tmp_path, "me", "mine")
    new_island(tmp_path, "team", "ours")
    status, out, _ = mounted(
        tmp_path,
        "island",
        "list",
        "--json",
        "--workspace",
        "me",
        "--workspace",
        "team",
    )
    assert status == 0
    document = json.loads(out)
    assert document["schema"] == 1
    assert [d["workspace"] for d in document["workspaces"]] == ["me", "team"]
    codes = [d["islands"][0]["code"] for d in document["workspaces"]]
    assert codes == ["mine", "ours"]


def test_check_labels_each_workspace(tmp_path: Path) -> None:
    status, out, err = mounted(
        tmp_path, "check", "--workspace", "me", "--workspace", "team"
    )
    assert status == 0, err
    result = out.splitlines()[1:]
    assert result
    assert {line.split()[0] for line in result} == {"[me]", "[team]"}


def test_mounted_workspace_needs_a_path(tmp_path: Path) -> None:
    status, out, err = mounted(
        tmp_path, "--workspace", "me", "--workspace", "loose", "island", "list"
    )
    assert status == 1
    assert out == ""
    assert "Workspace 'loose' has no 'path'" in err


def test_mounting_refuses_notes_option(tmp_path: Path) -> None:
    status, _, err = mounted(
        tmp_path,
        "--notes",
        str(tmp_path),
        "--workspace",
        "me",
        "--workspace",
        "team",
        "island",
        "list",
    )
    assert status == 1
    assert "'--notes' names one folder" in err


def test_command_without_mount_support_is_refused(tmp_path: Path) -> None:
    status, out, err = mounted(
        tmp_path, "--workspace", "me", "--workspace", "team", "inventory"
    )
    assert status == 1
    assert out == ""
    assert "'inventory' acts on one workspace" in err


# Every action that writes, with arguments that parse.
WRITING = [
    ["store", "put", "paper.pdf", "--level", "public"],
    ["store", "mirror", "--manifest", "m.json", "out"],
    ["intake", "2302.12173", "--level", "public"],
    ["fetch"],
    ["mark-manual", "w:x", "--reason", "paywall"],
    ["source", "distribution", "w:x", "--version", "a", "--set", "none"],
    ["scan", "drop"],
    ["extract"],
    ["rag-manifest", "--output", "manifest.json"],
    ["island", "new", "pi", "--kind", "once", "--question", "Why?"],
    ["island", "add", "pi", "w:x"],
    ["island", "review", "pi"],
    ["island", "conclude", "pi", "note.md"],
    ["island", "archive", "pi"],
    ["island", "reopen", "pi"],
    ["island", "revise", "pi", "--add", "v:x@y"],
    ["island", "claim", "add", "pi", "c1", "--text", "A."],
    ["island", "claim", "set", "pi", "c1", "--text", "B."],
    ["island", "claim", "retract", "pi", "c1"],
    ["island", "build-on", "pi", "old"],
    ["island", "cite", "pi", "notes/x.md"],
]
READING = [
    ["workspace"],
    ["search", "x"],
    ["queue"],
    ["source", "distribution", "w:x"],
    ["check"],
    ["inventory"],
    ["text", "w:x", "1"],
    ["layout"],
    ["export-public", "--dry-run"],
    ["demo", "preview", "--out", "x"],
    ["topics"],
    ["gui"],
    ["serve"],
    ["service-audit", "verify"],
    ["service-audit", "anchor"],
    ["service-content", "update"],
    ["service-limits", "show"],
    ["island", "list"],
    ["island", "show", "pi"],
    ["store", "verify", DIGEST],
    ["store", "get", DIGEST],
    ["store", "link", DIGEST],
    ["store", "range", DIGEST],
]


def parsed(argv: list[str]) -> argparse.Namespace:
    return build_parser().parse_args(argv)


def test_every_command_is_classified_as_writing_or_reading() -> None:
    assert all(parsed(argv).writes(parsed(argv)) for argv in WRITING)
    assert not any(parsed(argv).writes(parsed(argv)) for argv in READING)
    classified = {argv[0] for argv in WRITING + READING}
    assert classified == {c.name for c in COMMANDS}


def snapshot(*folders: Path) -> list[Path]:
    return sorted(p for f in folders for p in f.rglob("*"))


@pytest.mark.parametrize("argv", WRITING, ids=lambda argv: " ".join(argv[:2]))
def test_write_requires_target(tmp_path: Path, argv: list[str]) -> None:
    config = mounted_config(tmp_path, 'default_workspaces = ["me", "team"]')
    before = snapshot(tmp_path / "me", tmp_path / "team")
    status, out, err = run("--config", str(config), *argv)
    assert status == 1
    assert out == ""
    assert "writes: it needs a target, and none is guessed" in err
    assert "'--target NAME'" in err
    assert snapshot(tmp_path / "me", tmp_path / "team") == before


def test_write_goes_only_to_the_target(tmp_path: Path) -> None:
    config = mounted_config(tmp_path, 'default_workspaces = ["me", "team"]')
    status, out, err = run(
        "--config",
        str(config),
        "--target",
        "team",
        "island",
        "new",
        "ours",
        "--kind",
        "once",
        "--question",
        "Why?",
    )
    assert status == 0, err
    assert out.splitlines()[0] == "workspace: team"
    assert (tmp_path / "team" / "islands" / "ours" / "island.yaml").is_file()
    assert snapshot(tmp_path / "me") == []


def test_target_option_works_after_the_subcommand(tmp_path: Path) -> None:
    config = mounted_config(tmp_path, 'default_workspaces = ["me", "team"]')
    status, out, _ = run(
        "--config", str(config), "island", "list", "--target", "me"
    )
    assert status == 0
    assert out.splitlines()[0] == "workspace: me"


def test_target_must_be_mounted(tmp_path: Path) -> None:
    config = mounted_config(tmp_path, 'default_workspaces = ["me", "team"]')
    status, out, err = run(
        "--config", str(config), "--target", "loose", "island", "list"
    )
    assert status == 1
    assert out == ""
    assert "Target 'loose' is not mounted" in err
    assert "'me', 'team'" in err


def test_target_of_a_single_workspace_changes_nothing(tmp_path: Path) -> None:
    config = mounted_config(tmp_path, 'default_workspace = "me"')
    plain = run("--config", str(config), "island", "list")
    with_target = run(
        "--config", str(config), "--target", "me", "island", "list"
    )
    assert plain == with_target
    status, _, err = run(
        "--config", str(config), "--target", "team", "island", "list"
    )
    assert status == 1
    assert "Target 'team' is not mounted" in err


def test_single_workspace_still_writes_without_a_target(
    tmp_path: Path,
) -> None:
    new_island(tmp_path, "me", "mine")
    assert (tmp_path / "me" / "islands" / "mine").is_dir()
