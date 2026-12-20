"""Issue #72: the composite action that notes repositories call."""

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
ACTION = ROOT / "actions" / "notes-check" / "action.yml"
README = ROOT / "README.md"
PINNED = re.compile(r"[\w.-]+/[\w./-]+@[0-9a-f]{40}")
CALL = "Innoguard-Cyber-Arch/csarc-skypiea/actions/notes-check@"


def action() -> dict:
    return yaml.safe_load(ACTION.read_text(encoding="utf-8"))


def steps() -> list[dict]:
    return action()["runs"]["steps"]


def step(name: str) -> dict:
    (found,) = [s for s in steps() if s["name"] == name]
    return found


# AC1 and AC3: one pinned commit sets the action and the tool.


def test_every_action_is_pinned_to_a_full_sha() -> None:
    text = ACTION.read_text(encoding="utf-8")
    uses = [s["uses"] for s in steps() if "uses" in s]
    assert uses
    for target in uses:
        assert PINNED.fullmatch(target), target
        # The version goes in a comment after the SHA.
        assert re.search(re.escape(target) + r" # v\d+\.\d+\.\d+", text)


def test_the_tool_comes_from_the_action_commit() -> None:
    script = step("Install csarc-skypiea from this action's commit")["run"]
    assert 'uv tool install --python 3.14 "$GITHUB_ACTION_PATH/../.."' in script
    assert "git+" not in script
    assert step("Set up uv 0.12.15")["with"]["version"] == "0.12.15"
    assert (ROOT / "pyproject.toml").is_file()
    assert ACTION.parent.parent.parent == ROOT


def test_the_tool_bin_directory_does_not_depend_on_the_runner() -> None:
    # Issue #92: the default tool bin directory may not be writable.
    script = step("Install csarc-skypiea from this action's commit")["run"]
    assert 'tool_bin="$RUNNER_TEMP/' in script
    assert 'export UV_TOOL_BIN_DIR="$tool_bin"' in script
    assert '>> "$GITHUB_PATH"' in script
    assert script.index("UV_TOOL_BIN_DIR") < script.index("uv tool install")


# AC2: inputs, no secret, and no token left behind.


def test_inputs_and_defaults() -> None:
    inputs = action()["inputs"]
    assert set(inputs) == {"levels", "warn-uncited", "workspace", "checkout"}
    assert inputs["levels"]["required"] is True
    assert inputs["warn-uncited"]["default"] == "true"
    assert inputs["checkout"]["default"] == "true"


def test_no_secret_and_no_persisted_token() -> None:
    text = ACTION.read_text(encoding="utf-8")
    assert "secrets." not in text
    assert "github.token" not in text
    checkout = step("Check out the notes repository")
    assert checkout["with"]["persist-credentials"] is False


def test_inputs_reach_scripts_only_through_the_environment() -> None:
    # Template expressions inside a script would let an input inject shell.
    for item in steps():
        assert "${{" not in item.get("run", ""), item["name"]


# The check script itself, run with the installed package.


def run_check(
    tmp_path: Path, **inputs: str
) -> subprocess.CompletedProcess[str]:
    shim = tmp_path / "bin" / "csarc-skypiea"
    shim.parent.mkdir(exist_ok=True)
    shim.write_text(
        f'#!/bin/sh\nexec "{sys.executable}" -m csarc_skypiea "$@"\n',
        encoding="utf-8",
    )
    shim.chmod(0o755)
    notes = tmp_path / "notes"
    notes.mkdir(exist_ok=True)
    env = {
        "PATH": f"{shim.parent}{os.pathsep}{os.environ['PATH']}",
        "HOME": str(tmp_path),
        "LEVELS": inputs.get("levels", "public,personal,private,secret"),
        "WARN_UNCITED": inputs.get("warn_uncited", "true"),
        "WORKSPACE": inputs.get("workspace", ""),
    }
    return subprocess.run(  # noqa: S603
        ["/bin/bash", "-e", "-c", step("Run check")["run"]],
        cwd=notes,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_check_passes_on_an_empty_notes_repository(tmp_path: Path) -> None:
    result = run_check(tmp_path)
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[0] == "workspace: -"


def test_workspace_input_names_the_output(tmp_path: Path) -> None:
    result = run_check(tmp_path, workspace="team")
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[0] == "workspace: team"


def test_uncited_paragraph_is_a_warning(tmp_path: Path) -> None:
    note = tmp_path / "notes" / "notes" / "a.md"
    note.parent.mkdir(parents=True)
    note.write_text(
        "---\nclassification: public\ntlp: TLP:CLEAR\n---\n\nNo citation.\n",
        encoding="utf-8",
    )
    warned = run_check(tmp_path)
    assert "paragraph has no citation" in warned.stdout + warned.stderr
    quiet = run_check(tmp_path, warn_uncited="false")
    assert "paragraph has no citation" not in quiet.stdout + quiet.stderr
    assert warned.returncode == quiet.returncode


@pytest.mark.parametrize(
    ("inputs", "message"),
    [
        ({"warn_uncited": "yes"}, "Input 'warn-uncited' is 'yes'"),
        ({"levels": "public,"}, "levels"),
    ],
)
def test_bad_inputs_fail(
    tmp_path: Path, inputs: dict[str, str], message: str
) -> None:
    result = run_check(tmp_path, **inputs)
    assert result.returncode != 0
    assert message in result.stderr


# AC4: the README shows a call that matches the action.


def test_readme_example_matches_the_action() -> None:
    text = README.read_text(encoding="utf-8")
    assert f"{CALL}<SHA>" in text
    block = text[text.index(f"{CALL}<SHA>") :]
    block = block[block.index("with:") + len("with:") : block.index("```")]
    given = set(re.findall(r"^\s+([a-z-]+):", block, re.MULTILINE))
    assert "levels" in given
    assert given <= set(action()["inputs"])
