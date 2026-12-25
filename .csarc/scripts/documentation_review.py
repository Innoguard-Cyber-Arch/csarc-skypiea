#!/usr/bin/env python3
"""Validate the documentation record of a pull request.

Issue #1597: a work pull request no longer binds a review to a head SHA.
The change level from the trusted base decides what is needed: a docs-level
change needs nothing; a normal- or governance-level change that touches no
documentation states its documentation impact in one line. The exact-head
`validate_review` form stays for the Milestone promotion alignment (#1176).
"""

import argparse
import importlib
import json
import os
import re
import sys
from pathlib import Path

FIELD = re.compile(
    r"(?im)^[ \t]*-?[ \t]*(Status|Reviewed head|Reason):[ \t]*(.+?)[ \t]*$"
)
FULL_SHA = re.compile(r"^[0-9a-f]{40}$")
PASSING = {"aligned", "not-applicable"}
BLOCKING = {"drift", "inconclusive"}
IMPACT = re.compile(
    r"(?im)^[ \t]*-?[ \t]*(?:文件影響|Documentation impact)[ \t]*[:\uff1a]"
    r"[ \t]*(.*?)[ \t]*$"
)
PLACEHOLDER = ("replace", "todo", "tbd", "<")


def parse_review(body: str) -> dict[str, str]:
    """Return normalized documentation-review fields from a PR body."""
    return {
        name.casefold().replace(" ", "_"): unquote(value.strip())
        for name, value in FIELD.findall(body)
    }


def unquote(value: str) -> str:
    """Drop one backtick pair that wraps the whole value, if present."""
    if value.count("`") == 2 and value[0] == value[-1] == "`":
        return value[1:-1].strip()
    return value


def validate_review(body: str, head_sha: str, mode: str) -> str:
    """Validate a review state against the exact pull-request head."""
    if mode == "off":
        return "Documentation review skipped because documentation_mode is off."
    fields = parse_review(body)
    status = fields.get("status", "")
    if status not in PASSING | BLOCKING:
        raise ValueError(
            "Documentation review status is invalid: it must be aligned, "
            "drift, not-applicable, or inconclusive. Edit the PR body."
        )
    reviewed_head = fields.get("reviewed_head", "").casefold()
    if (
        not FULL_SHA.fullmatch(reviewed_head)
        or reviewed_head != head_sha.casefold()
    ):
        raise ValueError(
            "Documentation review head is wrong: not the exact 40-character "
            "PR head. Set 'Reviewed head' to it."
        )
    reason = fields.get("reason", "")
    if status == "not-applicable" and (
        not reason or reason.casefold().startswith(("replace", "todo", "tbd"))
    ):
        raise ValueError(
            "Documentation review is incomplete: no concrete reason. "
            "Fill 'Reason'."
        )
    if status in BLOCKING:
        raise ValueError(
            f"Documentation review is {status}: release is blocked. Fix the "
            "content or the doubt."
        )
    return f"Documentation review is {status} for {reviewed_head}."


def is_documentation(path: str) -> bool:
    """Return whether one changed path is documentation."""
    name = path.removesuffix(".jinja")
    return (
        name.endswith(".md")
        or name.startswith("docs/")
        or "/docs/" in f"/{name}"
    )


def change_level(files: list[str] | None, rules_path: Path | None) -> str:
    """Return the trusted base's change level for the changed paths."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    executor = importlib.import_module("trusted_executor")
    rules = executor.read_change_levels(rules_path)
    return executor.classify_level(files, rules)[0]


def validate_impact(
    body: str, level: str, files: list[str] | None, mode: str
) -> str:
    """Require a documentation-impact line only where nothing shows it."""
    if mode == "off":
        return "Documentation review skipped because documentation_mode is off."
    if level == "docs":
        return "Documentation record not needed: the change is docs level."
    documents = sorted(path for path in files or [] if is_documentation(path))
    if documents:
        return f"Documentation changed: {', '.join(documents[:5])}."
    reasons = [unquote(value.strip()) for value in IMPACT.findall(body)]
    reason = next((value for value in reasons if value), "")
    if not reason or reason.casefold().startswith(PLACEHOLDER):
        raise ValueError(
            f"Documentation impact: missing for a {level}-level change that "
            "touches no documentation. Write one line '文件影響: <reason>' "
            "in the PR body."
        )
    return f"Documentation impact stated by the author: {reason}"


def read_files(path: str) -> list[str] | None:
    """Read a GitHub pull-request file listing, or None if unreadable."""
    try:
        pages = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(pages, list):
        return None
    items = [
        item
        for page in pages
        for item in (page if isinstance(page, list) else [page])
    ]
    if not all(isinstance(item, dict) for item in items):
        return None
    return [
        str(item[key])
        for item in items
        for key in ("filename", "previous_filename")
        if isinstance(item.get(key), str)
    ]


def main(argv: list[str] | None = None) -> int:
    """Read record inputs from arguments or pull-request policy variables."""
    env = os.environ.get
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--mode",
        default=env("DOCUMENTATION_MODE", "template-and-content"),
        choices=("template-and-content", "content-only", "off"),
    )
    parser.add_argument("--body", default=env("PR_BODY", ""))
    parser.add_argument("--files-json", required=True)
    parser.add_argument("--rules", type=Path)
    args = parser.parse_args(argv)
    try:
        files = read_files(args.files_json)
        level = change_level(files, args.rules)
        message = validate_impact(args.body, level, files, args.mode)
        if args.mode == "off":
            sys.stdout.write(f"NOTICE: {message}\n")
        else:
            sys.stdout.write(f"OK: {message}\n")
    except ValueError as error:
        sys.stderr.write(f"ERROR: {error}\n")
        return 1
    return 0


if __name__ == "__main__":
    # Issue #1407: stop on native Windows before any Git or GitHub call.
    if sys.platform == "win32":
        raise SystemExit("ERROR: Native Windows: unsupported. Run in WSL2.")
    raise SystemExit(main())
