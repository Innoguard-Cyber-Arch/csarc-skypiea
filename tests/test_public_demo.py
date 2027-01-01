"""Tests for ``demo preview|pack|check|publish`` (Issue #217).

The notes repository and its remote are local git repositories with fake
data. A fake replaces the GitHub CLI; no test uses the network or deploys.
"""

import hashlib
import io
import json
import os
import subprocess
import tarfile
from dataclasses import dataclass
from pathlib import Path

import pytest
from test_export_public import fill, run, write

from csarc_skypiea import public_demo
from csarc_skypiea.commands import demo as demo_command

pytestmark = pytest.mark.usefixtures("example_config")

ORIGIN = "https://github.com/example-org/notes.git"
REPOSITORY_ID = 42
TOOL = "a" * 40
DATE = "2026-12-28"


def git(root: Path, *args: str) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    done = subprocess.run(  # noqa: S603
        [  # noqa: S607
            "git",
            "-C",
            str(root),
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.org",
            "-c",
            "commit.gpgsign=false",
            *args,
        ],
        check=True,
        capture_output=True,
        env=env,
    )
    return done.stdout.decode().strip()


def commit(root: Path) -> str:
    git(root, "add", "-A")
    git(root, "commit", "-qm", "change")
    git(root, "push", "-q", "origin", "HEAD:main")
    return git(root, "rev-parse", "HEAD")


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    remote = tmp_path / "remote.git"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(remote))
    root = tmp_path / "notes-repo"
    fill(root)
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "remote.origin.url", ORIGIN)
    git(root, "config", f"url.{remote.as_uri()}.insteadOf", ORIGIN)
    git(root, "config", "remote.origin.fetch", "+refs/heads/*:refs/x/*")
    commit(root)
    return root


def demo(repo: Path, *argv: str) -> tuple[int, str, str]:
    return run(repo, "demo", *argv)


def preview(repo: Path, out: Path) -> tuple[int, str, str]:
    return demo(repo, "preview", "--out", str(out), "--generated-date", DATE)


def pack(repo: Path, tmp_path: Path) -> tuple[int, str, str]:
    return demo(
        repo,
        "pack",
        "--export",
        str(tmp_path / "site"),
        "--out",
        str(tmp_path / "demo.tar"),
        "--notes-file",
        str(tmp_path / "notes.txt"),
        "--tool-commit",
        TOOL,
    )


@dataclass
class FakeGitHub:
    """A release of one asset, as the GitHub CLI would show it."""

    asset: bytes
    body: str
    private: bool = True
    immutable: bool = True
    prerelease: bool = False
    failing: str = ""

    def __call__(self, what: str, *args: str) -> bytes:
        if self.failing and self.failing in args:
            raise public_demo.DemoError(f"ERROR: Cannot {what}: fake.")
        if args[0] == "api" and "/releases/" in args[-1]:
            return json.dumps(
                {
                    "tag_name": args[-1].rsplit("/", 1)[1],
                    "draft": False,
                    "prerelease": self.prerelease,
                    "immutable": self.immutable,
                    "assets": [{"name": "demo.tar"}],
                    "body": self.body,
                }
            ).encode()
        if args[0] == "api":
            return json.dumps(
                {"id": REPOSITORY_ID, "private": self.private}
            ).encode()
        if args[1] == "download":
            folder = Path(args[args.index("--dir") + 1])
            (folder / "demo.tar").write_bytes(self.asset)
        return b""


@pytest.fixture
def released(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> FakeGitHub:
    status, _, err = preview(repo, tmp_path / "site")
    assert status == 0, err
    status, _, err = pack(repo, tmp_path)
    assert status == 0, err
    fake = FakeGitHub(
        (tmp_path / "demo.tar").read_bytes(),
        "Demo\n" + (tmp_path / "notes.txt").read_text("utf-8"),
    )
    monkeypatch.setattr(public_demo, "gh", fake)
    return fake


def check(
    repo: Path, fake: FakeGitHub, *extra: str, action: str = "check"
) -> tuple[int, str, str]:
    return demo(
        repo,
        action,
        "--tag",
        "demo-1",
        "--sha256",
        sha(fake.asset),
        "--repository-id",
        str(REPOSITORY_ID),
        *extra,
    )


def members(data: bytes) -> dict[str, bytes]:
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as tar:
        found = {}
        for member in tar:
            stream = tar.extractfile(member)
            assert stream
            found[member.name] = stream.read()
    return found


# preview


def test_preview_lists_the_allowed_items(repo: Path, tmp_path: Path) -> None:
    status, out, err = preview(repo, tmp_path / "site")
    assert status == 0, err
    assert "island shown" in out
    manifest = (tmp_path / "site" / "export-manifest.json").read_bytes()
    assert sha(manifest) in out
    assert git(repo, "rev-parse", "HEAD") in out
    assert "hidden" not in out


@pytest.mark.parametrize("state", ["untracked", "changed", "behind", "link"])
def test_preview_needs_a_clean_current_checkout(
    repo: Path, tmp_path: Path, state: str
) -> None:
    if state == "untracked":
        write(repo / "notes" / "new.md", "x\n")
    elif state == "changed":
        write(repo / "notes" / "open.md", "x\n")
    elif state == "behind":
        write(repo / "notes" / "new.md", "x\n")
        commit(repo)
        git(repo, "reset", "-q", "--hard", "HEAD~1")
    else:
        (repo / "notes" / "out.md").symlink_to(tmp_path / "outside.md")
        commit(repo)
    status, _, err = preview(repo, tmp_path / "site")
    assert status == 1
    assert err.startswith("ERROR: ")
    assert not (tmp_path / "site").exists()


def test_preview_ignores_an_ignored_local_card(
    repo: Path, tmp_path: Path
) -> None:
    write(repo / ".gitignore", "sources/local.yaml\n")
    commit(repo)
    write(repo / "sources" / "local.yaml", "not committed\n")
    status, _, err = preview(repo, tmp_path / "site")
    assert status == 0, err


def test_preview_refuses_a_folder_in_a_work_tree(
    repo: Path, tmp_path: Path
) -> None:
    status, _, err = preview(repo, repo / "site")
    assert status == 1
    assert "work tree" in err


@pytest.mark.parametrize("action", ["preview", "check"])
def test_no_public_island_is_refused(
    repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    released: FakeGitHub,
    action: str,
) -> None:
    (repo / "islands" / "shown" / "island.yaml").unlink()
    head = commit(repo)
    if action == "preview":
        status, _, err = preview(repo, tmp_path / "empty")
        assert not (tmp_path / "empty").exists()
    else:
        # A release made by other means, without an island, is refused too.
        files = {
            n: d
            for n, d in members(released.asset).items()
            if not n.startswith("data/islands/") and n != "manifest.json"
        }
        listed = {n: sha(d) for n, d in files.items()}
        files["manifest.json"] = json.dumps(
            {"schema_version": 1, "static_assets": listed}
        ).encode()
        released.asset = public_demo.tar_bytes(files)
        old = released.body.split("content-commit: ")[1][:40]
        released.body = released.body.replace(old, head)
        status, _, err = check(repo, released)
    assert status == 1
    assert "No public island is released" in err


# pack


def test_pack_builds_the_manifest_from_the_export_list(
    repo: Path, tmp_path: Path, released: FakeGitHub
) -> None:
    found = members(released.asset)
    manifest = json.loads(found.pop("manifest.json"))
    listed = json.loads(found["export-manifest.json"])["files"]
    assert manifest["schema_version"] == 1
    assert set(manifest["static_assets"]) == {f["path"] for f in listed} | {
        "export-manifest.json"
    }
    assert manifest["static_assets"] == {n: sha(d) for n, d in found.items()}
    assert f"content-commit: {git(repo, 'rev-parse', 'HEAD')}" in released.body
    assert f"tool-commit: {TOOL}" in released.body
    assert f"export-date: {DATE}" in released.body


@pytest.mark.parametrize("change", ["extra", "hidden", "changed", "forged"])
def test_pack_refuses_a_changed_export(
    repo: Path, tmp_path: Path, change: str
) -> None:
    site = tmp_path / "site"
    assert preview(repo, site)[0] == 0
    if change == "extra":
        write(site / "deploy.toml", "x")
    elif change == "hidden":
        write(site / ".env", "x")
    elif change == "changed":
        write(site / "public.css", "body {}")
    else:
        # The export list is rewritten to match an edited file.
        write(site / "public.css", "body {}")
        listed = json.loads((site / "export-manifest.json").read_bytes())
        for item in listed["files"]:
            item["sha256"] = sha((site / item["path"]).read_bytes())
        write(site / "export-manifest.json", json.dumps(listed))
    status, _, err = pack(repo, tmp_path)
    assert status == 1
    assert err.startswith("ERROR: ")
    assert not (tmp_path / "demo.tar").exists()


# check


def test_check_passes_and_publishes_nothing(
    repo: Path, released: FakeGitHub
) -> None:
    status, out, err = check(repo, released)
    assert status == 0, err
    assert "OK: " in out


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("private", False),
        ("immutable", False),
        ("prerelease", True),
        ("failing", "verify"),
        ("failing", "verify-asset"),
        ("failing", "download"),
        ("failing", "api"),
        ("body", "no values"),
    ],
)
def test_check_fails_closed_on_the_release(
    repo: Path, released: FakeGitHub, field: str, value: object
) -> None:
    setattr(released, field, value)
    status, out, err = check(repo, released)
    assert status == 1
    assert "OK" not in out
    assert err.startswith("ERROR: ")


def test_check_refuses_another_digest_or_repository(
    repo: Path, released: FakeGitHub
) -> None:
    for name, value in (("--sha256", "0" * 64), ("--repository-id", "7")):
        status, _, err = check(repo, released, name, value)
        assert status == 1, err


def test_check_refuses_an_older_content_commit(
    repo: Path, released: FakeGitHub
) -> None:
    write(repo / "notes" / "later.md", "x\n")
    commit(repo)
    status, _, err = check(repo, released)
    assert status == 1
    assert "older" in err


def tarred(entries: list[tuple[tarfile.TarInfo, bytes]]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as tar:
        for info, data in entries:
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


@pytest.mark.parametrize(
    "bad", ["../out", "/abs", ".hidden", "a/.b", "unlisted", "link", "twice"]
)
def test_check_refuses_an_unsafe_tar(
    repo: Path, released: FakeGitHub, bad: str
) -> None:
    entries = [
        (tarfile.TarInfo(n), d) for n, d in members(released.asset).items()
    ]
    info = tarfile.TarInfo("INDEX.html" if bad == "twice" else bad)
    if bad == "link":
        info.type = tarfile.SYMTYPE
        info.linkname = "index.html"
    entries.append((info, b"" if bad == "link" else b"x"))
    released.asset = tarred(entries)
    status, _, err = check(repo, released)
    assert status == 1
    assert err.startswith("ERROR: ")


def test_check_refuses_files_that_are_not_the_export(
    repo: Path, released: FakeGitHub
) -> None:
    files = members(released.asset)
    files["public.css"] = b"body {}"
    manifest = json.loads(files["manifest.json"])
    manifest["static_assets"]["public.css"] = sha(b"body {}")
    files["manifest.json"] = json.dumps(manifest).encode()
    released.asset = public_demo.tar_bytes(files)
    status, _, err = check(repo, released)
    assert status == 1
    assert "not what this tool exports" in err


def test_check_runs_the_boundary_check(
    repo: Path, released: FakeGitHub
) -> None:
    files = members(released.asset)
    files["public.css"] = f"/* {repo} */".encode()
    manifest = json.loads(files["manifest.json"])
    manifest["static_assets"]["public.css"] = sha(files["public.css"])
    files["manifest.json"] = json.dumps(manifest).encode()
    released.asset = public_demo.tar_bytes(files)
    status, _, err = check(repo, released)
    assert status == 1
    assert "boundary" in err


@pytest.mark.parametrize("skip", ["--force", "--skip-check", "--yes"])
def test_there_is_no_skip_option(
    repo: Path, released: FakeGitHub, skip: str
) -> None:
    for action in ("check", "publish"):
        with pytest.raises(SystemExit):
            check(repo, released, skip, action=action)


# publish


@pytest.fixture
def program(tmp_path: Path) -> tuple[Path, Path]:
    log = tmp_path / "applied.txt"
    path = tmp_path / "apply.sh"
    write(path, f'#!/bin/sh\nls "$1" "$1/data" > "{log}"\n')
    path.chmod(0o755)
    return path, log


def publish(
    repo: Path, fake: FakeGitHub, program: Path
) -> tuple[int, str, str]:
    return check(repo, fake, "--apply", str(program), action="publish")


def test_publish_applies_only_the_static_files(
    repo: Path,
    released: FakeGitHub,
    program: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(demo_command, "confirm", lambda q: "demo-1")
    status, _, err = publish(repo, released, program[0])
    assert status == 0, err
    applied = program[1].read_text("utf-8")
    assert "index.html" in applied
    assert "index.json" in applied
    assert "\nmanifest.json" not in applied


@pytest.mark.parametrize("case", ["answer", "check", "pipe", "moved"])
def test_publish_does_not_apply(
    repo: Path,
    released: FakeGitHub,
    program: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    case: str,
) -> None:
    if case == "answer":
        monkeypatch.setattr(demo_command, "confirm", lambda q: "yes")
    elif case == "check":
        released.immutable = False
        monkeypatch.setattr(demo_command, "confirm", lambda q: "demo-1")
    elif case == "pipe":
        monkeypatch.setattr("sys.stdin", io.StringIO("demo-1\n"))
    else:

        def move(question: str) -> str:
            write(repo / "notes" / "later.md", "x\n")
            commit(repo)
            return "demo-1"

        monkeypatch.setattr(demo_command, "confirm", move)
    status, _, err = publish(repo, released, program[0])
    assert status == 1
    assert err.startswith("ERROR: ")
    assert not program[1].exists()


def test_the_wording_does_not_call_the_site_public(
    repo: Path,
    released: FakeGitHub,
    program: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    asked: list[str] = []

    def answer(question: str) -> str:
        asked.append(question)
        return "no"

    monkeypatch.setattr(demo_command, "confirm", answer)
    assert publish(repo, released, program[0])[0] == 1
    assert "to the demo site" in asked[0]
    with pytest.raises(SystemExit):
        demo(repo, "--help")
    assert "public" not in capsys.readouterr().out


def test_publish_reports_a_failed_program(
    repo: Path,
    released: FakeGitHub,
    program: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    write(program[0], "#!/bin/sh\nexit 3\n")
    monkeypatch.setattr(demo_command, "confirm", lambda q: "demo-1")
    status, _, err = publish(repo, released, program[0])
    assert status == 1
    assert "status 3" in err
