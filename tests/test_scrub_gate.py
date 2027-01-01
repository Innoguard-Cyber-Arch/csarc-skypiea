"""Tests for the scrub gate (Issue #8).

Every sample of internal information is built at run time from parts, so
this file itself never adds a hit for the gate or the template hook.
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import scrub_gate as gate

ROOT = Path(__file__).resolve().parents[1]
FAKE_TERM = "zebra-falcon-quill"
PRIVATE_ENVIRONMENT = ("GIT_", "SKYPIEA_SCRUB_", "COV_CORE_", "COVERAGE_")


def ip(*parts: int) -> str:
    return ".".join(str(part) for part in parts)


def host(*labels: str) -> str:
    return ".".join(labels)


def user_path() -> str:
    return "/" + "Users" + "/someone/notes"


def linux_home_path() -> str:
    return "/" + "home" + "/someone/notes"


@pytest.fixture
def rules() -> gate.Rules:
    return gate.load_template_rules(ROOT)


def rule_names(rules: gate.Rules, text: str) -> list[str]:
    return [rule for rule, _ in rules.scan(text)]


# AC1, AC4: local-path rule, reused from the template hook.


@pytest.mark.parametrize("text", [user_path(), linux_home_path()])
def test_local_path_is_a_hit(rules: gate.Rules, text: str) -> None:
    assert rule_names(rules, f"see {text} for details") == ["local-path"]


def test_local_path_placeholder_is_not_a_hit(rules: gate.Rules) -> None:
    assert rule_names(rules, "/" + "Users/<user>/notes") == []


def test_missing_template_hook_stops_the_gate(tmp_path: Path) -> None:
    with pytest.raises(gate.GateError, match="Local-path rule failed"):
        gate.load_template_rules(tmp_path)


# AC1, AC4: private-ip rule.


@pytest.mark.parametrize(
    "address",
    [
        ip(10, 1, 2, 3),
        ip(172, 16, 0, 1),
        ip(172, 31, 255, 254),
        ip(192, 168, 1, 20),
        ip(100, 64, 0, 1),
        ip(100, 127, 9, 9),
        "fd12" + ":3456::1",
        "FC00" + ":1:2:3",
    ],
)
def test_private_address_is_a_hit(rules: gate.Rules, address: str) -> None:
    assert rule_names(rules, f"connect to {address}:8080.") == ["private-ip"]


@pytest.mark.parametrize(
    "text",
    [
        ip(8, 8, 8, 8),
        ip(127, 0, 0, 1),
        ip(172, 32, 0, 1),
        ip(100, 128, 0, 1),
        ip(192, 169, 1, 1),
        "version " + ip(10, 1, 2),
        "version " + ip(10, 1, 2, 3, 4),
        ip(10, 1, 2, 300),
        "fe80" + "::1",
    ],
)
def test_public_or_non_address_is_not_a_hit(
    rules: gate.Rules, text: str
) -> None:
    assert rule_names(rules, text) == []


# AC1, AC4: internal-host rule.


@pytest.mark.parametrize(
    "name",
    [
        host("build", "internal"),
        host("wiki", "intranet"),
        host("git", "corp"),
        host("nas", "lan"),
        host("printer", "local"),
        host("db", "localdomain"),
        host("router", "home", "arpa"),
        host("laptop", "tail1234", "ts", "net"),
        host("Build-01", "Internal"),
    ],
)
def test_internal_host_is_a_hit(rules: gate.Rules, name: str) -> None:
    text = f"ssh admin@{name} or open https://{name}:8443/."
    assert rule_names(rules, text) == ["internal-host", "internal-host"]


@pytest.mark.parametrize(
    "text",
    [
        "state = threading" + ".local()",
        "pip installs into ~/" + ".local/bin",
        "mail alice@" + host("corp", "example", "com"),
        "copy " + host("", "env", "local"),
        "the suffix " + host("", "internal") + " is reserved",
        host("docs", "example", "com"),
    ],
)
def test_ordinary_text_is_not_an_internal_host(
    rules: gate.Rules, text: str
) -> None:
    assert rule_names(rules, text) == []


# AC1, AC2, AC4: denylist rule.


def test_denylist_hit_hides_the_term(rules: gate.Rules) -> None:
    denied = gate.Rules(
        rules.local_path,
        rules.tail,
        ("unused-term", FAKE_TERM),
    )
    hits = list(denied.scan(f"Project {FAKE_TERM.upper()} starts"))
    assert hits == [("denylist", "entry 2")]


def test_no_denylist_runs_only_generic_rules(tmp_path: Path) -> None:
    environ = {"XDG_CONFIG_HOME": str(tmp_path / "empty")}
    assert gate.load_denylist(ROOT, None, environ) == ([], "")


def test_denylist_reads_file_from_environment(tmp_path: Path) -> None:
    listing = tmp_path / "denylist"
    listing.write_text(f"# comment\n\n  {FAKE_TERM}  \nOther\n", "utf-8")
    environ = {gate.DENYLIST_ENV: str(listing)}
    terms, source = gate.load_denylist(ROOT, None, environ)
    assert terms == [FAKE_TERM, "other"]
    assert source == "a denylist file"


def test_denylist_option_wins_over_environment(tmp_path: Path) -> None:
    listing = tmp_path / "denylist"
    listing.write_text("from-option\n", "utf-8")
    environ = {gate.DENYLIST_ENV: str(tmp_path / "absent")}
    terms, _ = gate.load_denylist(ROOT, str(listing), environ)
    assert terms == ["from-option"]


def test_denylist_reads_default_config_file(tmp_path: Path) -> None:
    listing = tmp_path / "csarc-skypiea" / "scrub-denylist"
    listing.parent.mkdir()
    listing.write_text(f"{FAKE_TERM}\n", "utf-8")
    environ = {"XDG_CONFIG_HOME": str(tmp_path)}
    assert gate.load_denylist(ROOT, None, environ)[0] == [FAKE_TERM]


def test_denylist_reads_terms_environment(tmp_path: Path) -> None:
    environ = {
        "XDG_CONFIG_HOME": str(tmp_path),
        gate.TERMS_ENV: f"{FAKE_TERM}\n# note\nSecond",
    }
    terms, source = gate.load_denylist(ROOT, None, environ)
    assert terms == [FAKE_TERM, "second"]
    assert source == f"'{gate.TERMS_ENV}'"


def test_missing_explicit_denylist_fails(tmp_path: Path) -> None:
    environ = {gate.DENYLIST_ENV: str(tmp_path / "absent")}
    with pytest.raises(gate.GateError, match="is not a file"):
        gate.load_denylist(ROOT, None, environ)


def test_denylist_inside_repository_fails(tmp_path: Path) -> None:
    listing = tmp_path / "denylist"
    listing.write_text(f"{FAKE_TERM}\n", "utf-8")
    with pytest.raises(gate.GateError, match="inside the repository"):
        gate.load_denylist(tmp_path, str(listing), {})


# Pre-push input parsing.


def test_pre_push_revisions() -> None:
    zero = "0" * 40
    old, new = "a" * 40, "b" * 40
    text = (
        f"refs/heads/x {new} refs/heads/x {old}\n"
        f"refs/heads/y {new} refs/heads/y {zero}\n"
        f"(delete) {zero} refs/heads/z {old}\n"
    )
    assert gate.pre_push_revisions(text) == [
        [f"{old}..{new}"],
        [new, "--not", "--remotes"],
    ]


# End-to-end checks in a scratch repository.


def git_environ(home: Path) -> dict[str, str]:
    environ = {
        key: value
        for key, value in os.environ.items()
        # Coverage settings would make scratch processes write data here.
        if not key.startswith(PRIVATE_ENVIRONMENT)
    }
    environ.update(
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_NOSYSTEM="1",
        GIT_AUTHOR_NAME="Test",
        GIT_AUTHOR_EMAIL="test@example.com",
        GIT_COMMITTER_NAME="Test",
        GIT_COMMITTER_EMAIL="test@example.com",
        HOME=str(home),
        XDG_CONFIG_HOME=str(home / ".config"),
    )
    return environ


def run(
    repo: Path, environ: dict[str, str], *command: str, stdin: str = ""
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        command,
        cwd=repo,
        env=environ,
        input=stdin,
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.fixture
def repo(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    work = tmp_path / "work"
    environ = git_environ(tmp_path / "home")
    (tmp_path / "home").mkdir()
    for relative in (".githooks/pre-commit", "scripts/scrub_gate.py"):
        target = work / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / relative, target)
    shutil.copy2(ROOT / "scripts/verify-product", work / "scripts")
    run(tmp_path, environ, "git", "init", "-q", "-b", "main", str(work))
    commit(work, environ, "README.md", "base\n", "chore: add base")
    return work, environ


def commit(
    repo: Path, environ: dict[str, str], name: str, text: str, message: str
) -> None:
    (repo / name).write_text(text, "utf-8")
    run(repo, environ, "git", "add", "-A")
    result = run(repo, environ, "git", "commit", "-q", "-m", message)
    assert result.returncode == 0, result.stderr


def gate_command(*arguments: str) -> tuple[str, ...]:
    return (sys.executable, "scripts/scrub_gate.py", *arguments)


def test_clean_commits_pass(repo: tuple[Path, dict[str, str]]) -> None:
    work, environ = repo
    commit(work, environ, "notes.md", "public text\n", "docs: add notes")
    result = run(work, environ, *gate_command("--base", "HEAD~1"))
    assert result.returncode == 0, result.stderr
    assert "OK: Scrub gate found no internal information." in result.stdout
    assert "checks only the generic rules" in result.stdout


def test_hits_in_lines_paths_and_messages_fail(
    repo: tuple[Path, dict[str, str]], tmp_path: Path
) -> None:
    work, environ = repo
    listing = tmp_path / "denylist"
    listing.write_text(f"{FAKE_TERM}\n", "utf-8")
    environ[gate.DENYLIST_ENV] = str(listing)
    body = "\n".join(
        [
            f"path {user_path()}",
            f"address {ip(192, 168, 0, 7)}",
            f"host {host('ci', 'internal')}",
            f"code name {FAKE_TERM}",
        ]
    )
    commit(
        work,
        environ,
        f"{FAKE_TERM}.md",
        body + "\n",
        f"docs: add notes\n\nDeployed on {host('nas', 'lan')}.",
    )
    result = run(work, environ, *gate_command("--base", "HEAD~1"))
    assert result.returncode == 1
    errors = result.stderr.splitlines()
    for expected in (
        f"'{FAKE_TERM}.md:1' in commit",
        "adds local-path",
        f"'{FAKE_TERM}.md:2' in commit",
        "adds private-ip",
        f"'{FAKE_TERM}.md:3' in commit",
        "adds internal-host",
        f"'{FAKE_TERM}.md:4' in commit",
        "'commit message line 3' in commit",
    ):
        assert any(expected in line for line in errors), expected
    denied = [line for line in errors if "adds denylist 'entry 1'" in line]
    assert len(denied) == 2  # the file path and line 4
    assert FAKE_TERM not in result.stdout
    assert "read 1 denylist terms" in result.stdout


def test_hit_removed_by_a_later_commit_still_fails(
    repo: tuple[Path, dict[str, str]],
) -> None:
    work, environ = repo
    commit(work, environ, "a.md", f"{ip(10, 0, 0, 5)}\n", "docs: add a")
    commit(work, environ, "a.md", "clean\n", "docs: clean a")
    result = run(work, environ, *gate_command("--base", "HEAD~2"))
    assert result.returncode == 1
    assert "adds private-ip" in result.stderr


def test_pre_push_mode_reads_refs(repo: tuple[Path, dict[str, str]]) -> None:
    work, environ = repo
    base = run(work, environ, "git", "rev-parse", "HEAD").stdout.strip()
    commit(work, environ, "b.md", f"{host('x', 'corp')}\n", "docs: add b")
    head = run(work, environ, "git", "rev-parse", "HEAD").stdout.strip()
    stdin = f"refs/heads/main {head} refs/heads/main {base}\n"
    result = run(
        work, environ, *gate_command("--pre-push", "origin", "url"), stdin=stdin
    )
    assert result.returncode == 1
    assert "adds internal-host" in result.stderr


def test_bad_denylist_setting_exits_2(
    repo: tuple[Path, dict[str, str]], tmp_path: Path
) -> None:
    work, environ = repo
    environ[gate.DENYLIST_ENV] = str(tmp_path / "absent")
    result = run(work, environ, *gate_command("--base", "HEAD"))
    assert result.returncode == 2
    assert result.stderr.startswith("ERROR: Denylist failed:")


# AC3: the CI hook and the local pre-push hook.


def test_verify_product_runs_the_gate(
    repo: tuple[Path, dict[str, str]],
) -> None:
    work, environ = repo
    run(work, environ, "git", "switch", "-q", "-c", "feature")
    commit(work, environ, "c.md", f"{ip(172, 20, 1, 1)}\n", "docs: add c")
    environ["CSARC_CI_BASE"] = "main"
    environ["PATH"] = (
        f"{Path(sys.executable).parent}{os.pathsep}{environ['PATH']}"
    )
    result = run(work, environ, "scripts/verify-product")
    assert result.returncode == 1
    assert "adds private-ip" in result.stderr


def test_verify_product_fails_on_unknown_base(
    repo: tuple[Path, dict[str, str]],
) -> None:
    work, environ = repo
    environ["CSARC_CI_BASE"] = "no-such-branch"
    result = run(work, environ, "scripts/verify-product")
    assert result.returncode == 1
    assert "base 'no-such-branch' is unknown" in result.stderr


def config_hooks_supported(work: Path, environ: dict[str, str]) -> bool:
    marker = work.parent / "hook-ran"
    probe = [
        ("hook.probe.event", "post-checkout"),
        ("hook.probe.command", f"touch '{marker}'"),
    ]
    for key, value in probe:
        run(work, environ, "git", "config", key, value)
    run(
        work, environ, "git", "hook", "run", "--ignore-missing", "post-checkout"
    )
    run(work, environ, "git", "config", "--remove-section", "hook.probe")
    return marker.exists()


def test_config_pre_push_hook_blocks_the_push(
    repo: tuple[Path, dict[str, str]], tmp_path: Path
) -> None:
    work, environ = repo
    if not config_hooks_supported(work, environ):
        pytest.skip("this Git has no config-based hooks (hook.<name>.event)")
    remote = tmp_path / "remote.git"
    run(tmp_path, environ, "git", "init", "-q", "--bare", str(remote))
    run(work, environ, "git", "remote", "add", "origin", str(remote))
    environ["PATH"] = (
        f"{Path(sys.executable).parent}{os.pathsep}{environ['PATH']}"
    )
    for key, value in (
        ("hook.skypiea-scrub-gate.event", "pre-push"),
        ("hook.skypiea-scrub-gate.command", "scripts/scrub_gate.py --pre-push"),
    ):
        run(work, environ, "git", "config", key, value)
    pushed = run(work, environ, "git", "push", "-q", "origin", "main")
    assert pushed.returncode == 0, pushed.stderr
    commit(work, environ, "d.md", f"{ip(10, 9, 9, 9)}\n", "docs: add d")
    blocked = run(work, environ, "git", "push", "-q", "origin", "main")
    assert blocked.returncode != 0
    assert "adds private-ip" in blocked.stderr


def test_a_file_marked_binary_is_still_scanned(
    repo: tuple[Path, dict[str, str]],
) -> None:
    work, environ = repo
    address = ip(10, 1, 2, 3)
    (work / ".gitattributes").write_text("*.bin binary\n", "utf-8")
    text = f"one\x00two\r{address}\n"
    commit(work, environ, "data.bin", text, "docs: add data")
    result = run(work, environ, *gate_command("--base", "HEAD~1"))
    assert result.returncode == 1, result.stdout
    assert address in result.stderr


def test_a_copy_outside_the_checkout_uses_its_own_rules(
    repo: tuple[Path, dict[str, str]], tmp_path: Path
) -> None:
    work, environ = repo
    trusted = tmp_path / "trusted"
    shutil.copytree(work / "scripts", trusted / "scripts")
    shutil.copytree(work / ".githooks", trusted / ".githooks")
    # The checked commits replace both files with ones that pass everything.
    (work / "scripts/scrub_gate.py").write_text("", "utf-8")
    weak = "import re\nPATTERNS = TAIL = re.compile('(?!)')\n"
    (work / ".githooks/pre-commit").write_text(weak, "utf-8")
    commit(work, environ, "notes.md", f"{user_path()}\n", "docs: add notes")
    result = run(
        work,
        environ,
        sys.executable,
        "-I",
        str(trusted / "scripts/scrub_gate.py"),
        "--base",
        "HEAD~1",
    )
    assert result.returncode == 1, result.stdout
    assert "local-path" in result.stderr
