#!/usr/bin/env python3
"""Block internal information in commits before they become public.

This repository is public. The gate checks the lines that each commit adds,
the paths it adds lines to, and each commit message. It stops on:

  local-path    a machine-local absolute path; the patterns come from the
                template pre-commit hook, so both checks agree
  private-ip    an RFC 1918 or shared-address (100.64/10) IPv4 address,
                or an IPv6 unique-local address (fc and fd prefixes)
  internal-host a host name under a private suffix, such as 'internal',
                'lan', 'local', 'corp', 'home.arpa', or 'ts.net'
  denylist      a term from the denylist; the list stays outside the
                repository because the list itself is internal

Callers:

  scripts/scrub_gate.py --base REF   check the commits in REF..HEAD
  scripts/scrub_gate.py --pre-push   check the commits that a push sends;
                                     Git writes the refs to standard input

The denylist has one case-insensitive term on each line; a line that starts
with '#' is a comment. The gate reads it from '--denylist PATH', else from
the file in the SKYPIEA_SCRUB_DENYLIST environment variable, else from
'$XDG_CONFIG_HOME/csarc-skypiea/scrub-denylist' when that file exists. The
SKYPIEA_SCRUB_TERMS environment variable adds one term on each line. With no
denylist, the gate checks only the generic rules. A hit never prints a
denylist term: it prints the term's position in the list instead.

This file must parse under the Python 3.12 grammar and use only the standard
library, because Git hooks run it with the system 'python3'.
"""

import argparse
import importlib.machinery
import os
import re
import subprocess
import sys
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType

DENYLIST_ENV = "SKYPIEA_SCRUB_DENYLIST"
TERMS_ENV = "SKYPIEA_SCRUB_TERMS"
TEMPLATE_HOOK = ".githooks/pre-commit"
ZERO = re.compile(r"^0+$")
HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")
# Git prints this marker before each commit's patch; see `log_patches`.
COMMIT_MARK = "\x01"

_OCTET = r"(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)"
PRIVATE_IP = re.compile(
    "|".join(
        (
            # IPv4: 10/8, 172.16/12, 192.168/16, and 100.64/10.
            rf"(?<![\w.])(?:10(?:\.{_OCTET}){{3}}"
            r"|(?:172\.(?:1[6-9]|2\d|3[01])"
            r"|192\.168"
            r"|100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7]))"
            rf"(?:\.{_OCTET}){{2}})(?![\w.]*\d)",
            # IPv6 unique-local (fc and fd prefixes) with two more groups.
            r"(?i:(?<![\w:])f[cd][0-9a-f]{2}(?::[0-9a-f]{0,4}){2,7}(?![\w:]))",
        )
    )
)
_HOST_SUFFIXES = (
    "internal",
    "intranet",
    "corp",
    "lan",
    "local",
    "localdomain",
    r"home\.arpa",
    r"ts\.net",
)
# A host has at least one label before the suffix. The lookahead skips a
# call such as `threading.local()`.
INTERNAL_HOST = re.compile(
    r"(?i:(?<![\w.-])(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+"
    rf"(?:{'|'.join(_HOST_SUFFIXES)})(?![\w(-]|\.\w))"
)


@dataclass(frozen=True)
class Hit:
    """One piece of internal information and where it is."""

    commit: str
    where: str
    rule: str
    shown: str


@dataclass(frozen=True)
class Rules:
    """The patterns that the gate applies to each line of text."""

    local_path: re.Pattern[str]
    tail: re.Pattern[str]
    denylist: tuple[str, ...] = ()

    def scan(self, text: str) -> Iterator[tuple[str, str]]:
        """Yield the rule name and shown value of each hit in one line."""
        for match in self.local_path.finditer(text):
            tail = self.tail.match(text, match.end())
            shown = match.group() + (tail.group() if tail else "")
            yield "local-path", shown[:120]
        for match in PRIVATE_IP.finditer(text):
            yield "private-ip", match.group()
        for match in INTERNAL_HOST.finditer(text):
            yield "internal-host", match.group()
        folded = text.casefold()
        for number, term in enumerate(self.denylist, start=1):
            if term in folded:
                yield "denylist", f"entry {number}"


class GateError(Exception):
    """A setting or Git state that stops the gate before it checks."""


def git(root: Path, *arguments: str) -> str:
    """Run one Git command in `root` and return its standard output."""
    result = subprocess.run(  # noqa: S603
        ["git", "-C", str(root), "-c", "core.quotePath=false", *arguments],  # noqa: S607
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", "replace").strip()
        raise GateError(
            f"Git command failed: 'git {' '.join(arguments)}': {detail}. "
            "Fetch the missing commits and run the gate again."
        )
    return result.stdout.decode("utf-8", "replace")


def load_template_rules(root: Path) -> Rules:
    """Return generic rules that reuse the template's local-path patterns."""
    hook = str(root / TEMPLATE_HOOK)
    name = "csarc_template_pre_commit"
    try:
        loader = importlib.machinery.SourceFileLoader(name, hook)
        module = ModuleType(name)
        module.__file__ = hook
        loader.exec_module(module)
        patterns = module.PATTERNS
        tail = module.TAIL
    except (AttributeError, ImportError, OSError, SyntaxError) as error:
        raise GateError(
            f"Local-path rule failed: '{TEMPLATE_HOOK}' has no usable "
            f"PATTERNS or TAIL ({type(error).__name__}). Restore the "
            "template hook or update this gate."
        ) from error
    return Rules(local_path=patterns, tail=tail)


def parse_terms(text: str) -> list[str]:
    """Return the folded terms of a denylist, without comments or blanks."""
    terms = []
    for line in text.splitlines():
        term = line.strip()
        if term and not term.startswith("#"):
            terms.append(term.casefold())
    return terms


def default_denylist(environ: dict[str, str]) -> Path:
    """Return the per-user denylist path that the gate reads by default."""
    config = environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(config) / "csarc-skypiea" / "scrub-denylist"


def load_denylist(
    root: Path, option: str | None, environ: dict[str, str]
) -> tuple[list[str], str]:
    """Return the denylist terms and a description of where they came from.

    A path given by the option or the environment must exist. A path inside
    the repository is an error, because the list itself is internal.
    """
    explicit = option or environ.get(DENYLIST_ENV) or ""
    path = Path(explicit).expanduser() if explicit else None
    if path is None:
        fallback = default_denylist(environ)
        path = fallback if fallback.is_file() else None
    terms: list[str] = []
    sources: list[str] = []
    if path is not None:
        if not path.is_file():
            raise GateError(
                f"Denylist failed: '{path}' is not a file. Create it or "
                f"unset '{DENYLIST_ENV}'."
            )
        if path.resolve().is_relative_to(root.resolve()):
            raise GateError(
                "Denylist failed: the file is inside the repository. Move "
                "it outside the repository and point the gate at it."
            )
        terms += parse_terms(path.read_text("utf-8"))
        sources.append("a denylist file")
    if extra := parse_terms(environ.get(TERMS_ENV, "")):
        terms += extra
        sources.append(f"'{TERMS_ENV}'")
    return terms, " and ".join(sources)


def added_lines(patch: Iterable[str]) -> Iterator[tuple[int, str]]:
    """Yield the new line number and text of each added line in hunks."""
    number = 0
    for line in patch:
        if match := HUNK.match(line):
            number = int(match.group(1))
        elif line.startswith("+"):
            yield number, line[1:]
            number += 1
        elif line.startswith(" "):
            number += 1


def split_patch(lines: list[str]) -> Iterator[tuple[str, list[str]]]:
    """Yield each new path and its hunk lines from one commit's patch."""
    path, hunks = "", []
    for line in [*lines, "diff --git"]:
        if line.startswith("diff --git"):
            if path and hunks:
                yield path, hunks
            path, hunks = "", []
        elif not hunks and line.startswith("+++ "):
            name = line[4:]
            path = name[2:] if name.startswith("b/") else ""
        elif path and (hunks or line.startswith("@@")):
            hunks.append(line)


def log_patches(root: Path, revisions: list[str]) -> dict[str, list[str]]:
    """Return each commit's patch lines; a merge shows only its resolution."""
    output = git(
        root,
        "log",
        f"--format={COMMIT_MARK}%H",
        "--patch",
        "--unified=0",
        "--no-color",
        "--no-ext-diff",
        # Attributes in the checked commits must not hide the added lines.
        "--text",
        "--no-textconv",
        "--no-renames",
        "--diff-merges=remerge",
        "--src-prefix=a/",
        "--dst-prefix=b/",
        *revisions,
        "--",
    )
    patches: dict[str, list[str]] = {}
    current: list[str] = []
    # Only a line feed ends a line of a patch; a file may hold other breaks.
    for line in output.split("\n"):
        if line.startswith(COMMIT_MARK):
            current = patches.setdefault(line[1:].strip(), [])
        else:
            current.append(line)
    return patches


def log_messages(root: Path, revisions: list[str]) -> dict[str, str]:
    """Return each commit's full message."""
    output = git(root, "log", "--format=%H%x00%B%x1e", *revisions, "--")
    messages = {}
    for record in output.split("\x1e"):
        commit, _, body = record.strip("\n").partition("\x00")
        if commit:
            messages[commit] = body
    return messages


def scan_commits(root: Path, revisions: list[str], rules: Rules) -> list[Hit]:
    """Return every hit in the patches and messages of the commits."""
    found: list[Hit] = []
    for commit, patch in log_patches(root, revisions).items():
        for path, hunks in split_patch(patch):
            found += [
                Hit(commit, path, rule, shown)
                for rule, shown in rules.scan(path)
            ]
            for number, text in added_lines(hunks):
                found += [
                    Hit(commit, f"{path}:{number}", rule, shown)
                    for rule, shown in rules.scan(text)
                ]
    for commit, message in log_messages(root, revisions).items():
        for number, text in enumerate(message.splitlines(), start=1):
            found += [
                Hit(commit, f"commit message line {number}", rule, shown)
                for rule, shown in rules.scan(text)
            ]
    return found


def pre_push_revisions(text: str) -> list[list[str]]:
    """Return the revision arguments for each ref that a push updates."""
    ranges = []
    for line in text.splitlines():
        fields = line.split()
        if len(fields) != 4:
            continue
        _, local_sha, _, remote_sha = fields
        if ZERO.match(local_sha):
            continue
        if ZERO.match(remote_sha):
            ranges.append([local_sha, "--not", "--remotes"])
        else:
            ranges.append([f"{remote_sha}..{local_sha}"])
    return ranges


def report(found: list[Hit]) -> None:
    """Write one error line for each hit."""
    for hit in found:
        sys.stderr.write(
            f"ERROR: Internal information: '{hit.where}' in commit "
            f"'{hit.commit[:12]}' adds {hit.rule} '{hit.shown}'. Remove it, "
            "rewrite the commit, and push again.\n"
        )


def main(argv: list[str], environ: dict[str, str] | None = None) -> int:
    """Check commits for internal information; return 1 on a hit."""
    environ = dict(os.environ) if environ is None else environ
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--base", help="check the commits in BASE..HEAD")
    mode.add_argument(
        "--pre-push",
        action="store_true",
        help="read pre-push refs from standard input",
    )
    parser.add_argument("--denylist", help="denylist file outside the repo")
    parser.add_argument("hook_arguments", nargs="*", help=argparse.SUPPRESS)
    arguments = parser.parse_args(argv)
    try:
        top = git(Path.cwd(), "rev-parse", "--show-toplevel").strip()
        root = Path(top)
        # The patterns come from beside this script, not from the checkout
        # it reads, so a trusted copy also brings trusted patterns.
        rules = load_template_rules(Path(__file__).resolve().parents[1])
        terms, source = load_denylist(root, arguments.denylist, environ)
        rules = Rules(rules.local_path, rules.tail, tuple(terms))
        if arguments.pre_push:
            ranges = pre_push_revisions(sys.stdin.read())
        else:
            ranges = [[f"{arguments.base}..HEAD"]]
        found = [
            hit
            for revisions in ranges
            for hit in scan_commits(root, revisions, rules)
        ]
    except GateError as error:
        sys.stderr.write(f"ERROR: {error}\n")
        return 2
    if source:
        sys.stdout.write(
            f"NOTICE: Scrub gate read {len(terms)} denylist terms from "
            f"{source}.\n"
        )
    else:
        sys.stdout.write(
            "NOTICE: Scrub gate found no denylist; it checks only the "
            "generic rules.\n"
        )
    report(found)
    if not found:
        sys.stdout.write("OK: Scrub gate found no internal information.\n")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
