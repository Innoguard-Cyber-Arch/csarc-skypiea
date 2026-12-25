#!/usr/bin/env python3
"""Require the trusted pre-push secret scan hook (Issue #1378).

ADR template-self-hosted-verification D4 G3: a private repository on the
GitHub Free plan has no push protection, so each maintainer clone runs
`.githooks/pre-push` (a `scan-secrets` pass over the pushed commits).
Lifecycle `check`/`merge`, `publish-release`, and `csarc self-hosted
verify` stop when `core.hooksPath` is not `.githooks` or the hook differs
from the trusted base. A public repository keeps GitHub's push protection,
and a GitHub Actions job pushes nothing, so neither is checked. A base
without the hook has nothing to compare and is not checked either.

`git push --no-verify` and pushes from other clones still bypass the hook;
the full secret scan of every verification (G4) remains the backstop.

Shared verbatim between `scripts/`, `template/.csarc/scripts/`, and
`src/csarc_cli/`; keep all three copies byte-identical. This module must
parse under the Python 3.12 grammar.
"""

import os
import subprocess
import sys
from collections.abc import Callable, Mapping
from pathlib import Path

HOOK = ".githooks/pre-push"
INSTALL = "git config core.hooksPath .githooks"


class HookError(RuntimeError):
    """The clone does not run the trusted pre-push secret scan."""


def _run(*arguments: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(arguments, capture_output=True, check=False)  # noqa: S603


def local_hook(root: Path, ref: str) -> bytes | None:
    """Return the hook at `ref` in the clone, or None when it has none."""
    listing = _run("git", "-C", str(root), "ls-tree", ref, "--", HOOK)
    if listing.returncode:
        raise HookError(
            f"Pre-push hook: '{ref}' is not in this clone. Run 'git fetch', "
            "then run the command again."
        )
    if listing.stdout.strip():
        return _run("git", "-C", str(root), "show", f"{ref}:{HOOK}").stdout
    return None


def remote_hook(repo: str, ref: str) -> bytes | None:
    """Return the hook on GitHub at `ref`, or None when it has none."""
    raw = "Accept: application/vnd.github.raw"
    result = _run(
        "gh", "api", "-H", raw, f"repos/{repo}/contents/{HOOK}?ref={ref}"
    )
    if result.returncode and b"HTTP 404" not in result.stderr:
        raise HookError(
            f"Pre-push hook: '{ref}' cannot be read from GitHub. Run "
            f"'gh auth status', then run the command again."
        )
    return None if result.returncode else result.stdout


def problem(root: Path, trusted: bytes) -> str:
    """Return why the clone's hook differs from `trusted`, or ''."""
    top = Path(
        os.fsdecode(
            _run(
                "git", "-C", str(root), "rev-parse", "--show-toplevel"
            ).stdout.strip()
        )
        or root
    )
    configured = os.fsdecode(
        _run("git", "-C", str(top), "config", "core.hooksPath").stdout.strip()
    )
    hook = top / HOOK
    if not configured:
        return "core.hooksPath is not set"
    if (top / Path(configured).expanduser()).resolve() != hook.parent.resolve():
        return f"core.hooksPath is '{configured}', not '.githooks'"
    if not hook.is_file():
        return f"{HOOK} is missing"
    if hook.read_bytes() != trusted:
        return f"{HOOK} differs from the trusted base"
    return "" if os.access(hook, os.X_OK) else f"{HOOK} is not executable"


def require(
    root: Path,
    ref: str,
    repository: object,
    read: Callable[[str], bytes | None] | None = None,
    environ: Mapping[str, str] = os.environ,
) -> None:
    """Stop a private repository's clone that lacks the trusted hook."""
    if (
        not (isinstance(repository, dict) and repository.get("private") is True)
        or environ.get("GITHUB_ACTIONS") == "true"
    ):
        return
    trusted = (read or (lambda name: local_hook(root, name)))(ref)
    if reason := trusted is not None and problem(root, trusted):
        raise HookError(
            f"Pre-push secret scan: {reason}. Run '{INSTALL}' and restore "
            f"{HOOK} from '{ref}', then run the command again."
        )


def main(argv: list[str]) -> int:
    """`pre_push_hook.py ROOT OWNER/NAME REF`: check against GitHub."""
    root, repo, ref = argv
    if os.environ.get("GITHUB_ACTIONS") == "true":
        return 0
    try:
        visibility = _run("gh", "api", f"repos/{repo}", "--jq", ".private")
        if visibility.returncode:
            raise HookError(
                f"Pre-push hook: visibility of '{repo}' is unknown. Run "
                f"'gh auth status', then run the command again."
            )
        private = {"private": visibility.stdout.strip() == b"true"}
        require(Path(root), ref, private, lambda name: remote_hook(repo, name))
    except HookError as error:
        sys.stderr.write(f"ERROR: {error}\n")
        return 1
    return 0


if __name__ == "__main__":
    # Issue #1407: stop on native Windows before any Git or GitHub call.
    if sys.platform == "win32":
        raise SystemExit("ERROR: Native Windows: unsupported. Run in WSL2.")
    sys.exit(main(sys.argv[1:]))
