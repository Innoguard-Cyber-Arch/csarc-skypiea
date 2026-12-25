#!/usr/bin/env python3
"""Generate and check the repository's derived files from one entry point.

Subcommands (Issue #1899 renamed the former spec_to_issue.py to this file
and added the product manifest; a future generator is a subcommand of this
file, never a new file):

- ``spec validate [paths]``: validate spec documents, decision records, and
  their local links.
- ``spec sync``: synchronize approved specs to GitHub Issues.
- ``product-manifest write|check [--root DIR]``: write or check the product
  manifest and README icon (details below).

Product manifest (Issue #1899): every repository that uses the CSARC
template declares a `product` block in `.csarc/config.yml` and commits what
this script derives from it, so the csarc-products site only collects files:

- `docs/product.json` (schema `csarc-product/1`): the product key, name,
  lane, summary, handbook link, and an index of `docs/adr/` decisions,
  newest first. The output is byte-identical to the products prototype
  (`scripts/product-manifest.mjs`, 2026-12-06) for the same inputs.
- `docs/assets/product-icon-light.svg` and `-dark.svg`: the declared
  function icon in fixed colors, because GitHub README files cannot read CSS
  variables. Dark lines for the light theme, light lines for the dark theme,
  and the `#ffe000` accent in both.
- The `<!-- csarc:product-icon -->` block at the top of `README.md`, which
  switches the two files with `<picture>`. Only that block is rewritten;
  every byte outside it stays as it is. Without a README.md (documentation
  off), the block is skipped.

`product-manifest write` regenerates the files; `check` fails when any of
them is stale. While an update defers the product block (#1608), `check`
skips with a notice until the block and `docs/product.json` exist.
"""

from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from urllib.parse import unquote, urldefrag, urlparse

SPEC_ID = re.compile(r"^SPEC-[0-9]{3,}$")
PRIORITIES = {"P0", "P1", "P2", "P3"}
STATUSES = {"draft", "proposed", "approved"}
TRACKING = {"issue", "none", "story"}
ADR_STATUSES = {"Accepted", "Proposed", "Rejected", "Superseded"}
ADR_DIRECTORIES = (Path("docs/adr"), Path("docs/decisions"))
ADR_SECTIONS = (
    "問題與限制",
    "決定",
    "評估過的替代方案",
    "重新評估條件",
)
MARKDOWN_LINK = re.compile(r"(?<!!)\[[^]]+]\(([^)\s]+)\)")
FULLWIDTH_COLON = "\N{FULLWIDTH COLON}"
LOGGER = logging.getLogger(__name__)
# The labels file sits at policies/ in this repository and at .csarc/policies/
# in a generated project.
LABELS_FILES = (
    Path(".csarc/policies/labels.json"),
    Path("policies/labels.json"),
)


class SpecError(ValueError):
    """Raised when a spec violates the repository contract."""


@dataclass(frozen=True)
class Spec:
    """One validated specification and its GitHub Issue metadata."""

    path: Path
    spec_id: str
    title: str
    owner: str
    priority: str
    estimate: str
    status: str
    tracking: str
    body: str


def _parse_front_matter(
    path: Path, lines: list[str]
) -> tuple[dict[str, str], int]:
    if not lines or lines[0].strip() != "---":
        raise SpecError(
            f"{path}: front matter must start with '---'. Add '---' as line 1."
        )

    try:
        end = next(
            index
            for index, line in enumerate(lines[1:], 1)
            if line.strip() == "---"
        )
    except StopIteration as error:
        raise SpecError(
            f"{path}: unclosed front matter. Add a closing '---' line."
        ) from error

    metadata: dict[str, str] = {}
    for line in lines[1:end]:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if ":" not in line:
            raise SpecError(
                f"{path}: bad front-matter line: {line}. "
                "Write it as 'key: value'."
            )
        key, value = line.split(":", 1)
        metadata[key.strip()] = value.strip().strip('"').strip("'")

    return metadata, end


def _validate_metadata(path: Path, metadata: dict[str, str]) -> None:
    required = {"id", "title", "owner", "priority", "estimate", "status"}
    missing = sorted(required - metadata.keys())
    if missing:
        raise SpecError(
            f"{path}: lacks {', '.join(missing)}. Add them to the front matter."
        )
    if not SPEC_ID.fullmatch(metadata["id"]):
        raise SpecError(f"{path}: id must match 'SPEC-<number>'. Set 'id'.")
    if metadata["priority"] not in PRIORITIES:
        raise SpecError(
            f"{path}: priority must be one of {sorted(PRIORITIES)}. "
            "Set 'priority'."
        )
    if metadata["status"] not in STATUSES:
        raise SpecError(
            f"{path}: status must be one of {sorted(STATUSES)}. Set 'status'."
        )
    if metadata.get("tracking", "issue") not in TRACKING:
        raise SpecError(
            f"{path}: tracking must be one of {sorted(TRACKING)}. "
            "Set 'tracking'."
        )


def _validate_body(path: Path, body: str) -> None:
    if not body:
        raise SpecError(
            f"{path}: spec body is empty. Add the required '##' sections."
        )
    required_sections = (
        "Problem",
        "Outcome",
        "Acceptance criteria",
        "Out of scope",
        "Verification",
    )
    missing_sections = [
        section
        for section in required_sections
        if not re.search(
            rf"^## {re.escape(section)}\s*$",
            body,
            flags=re.IGNORECASE | re.MULTILINE,
        )
    ]
    if missing_sections:
        raise SpecError(
            f"{path}: no '## {missing_sections[0]}'. Add that section."
        )
    if not re.search(r"^- \[[ xX]\] ", body, flags=re.MULTILINE):
        raise SpecError(
            f"{path}: no acceptance criterion checkbox. Add a '- [ ]' item."
        )


def parse_spec_text(path: Path, text: str) -> Spec:
    """Parse and validate one specification string."""
    lines = text.splitlines()
    metadata, end = _parse_front_matter(path, lines)
    _validate_metadata(path, metadata)

    body = "\n".join(lines[end + 1 :]).strip()
    _validate_body(path, body)

    return Spec(
        path=path,
        spec_id=metadata["id"],
        title=metadata["title"],
        owner=metadata["owner"],
        priority=metadata["priority"],
        estimate=metadata["estimate"],
        status=metadata["status"],
        tracking=metadata.get("tracking", "issue"),
        body=body,
    )


def parse_spec(path: Path) -> Spec:
    """Read and validate one specification file."""
    return parse_spec_text(path, path.read_text(encoding="utf-8"))


def validate_unique_ids(specs: list[Spec]) -> None:
    """Reject ambiguous durable references across specification files."""
    seen: dict[str, Path] = {}
    for spec in specs:
        previous = seen.get(spec.spec_id)
        if previous is not None:
            raise SpecError(
                f"{spec.path}: duplicate id {spec.spec_id}; "
                f"first used by {previous}. Give one spec a new 'id'."
            )
        seen[spec.spec_id] = spec.path


def validate_adr(path: Path) -> None:  # noqa: C901
    """Validate one durable Architecture Decision Record."""
    if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*\.md", path.name):
        raise SpecError(
            f"{path}: ADR filename is not a slug. "
            "Rename it to 'lower-case-words.md'."
        )
    text = path.read_text(encoding="utf-8")
    status = re.search(
        rf"^- \*\*狀態{FULLWIDTH_COLON}\*\*(\w+)\s*$",
        text,
        re.MULTILINE,
    )
    if status is None or status.group(1) not in ADR_STATUSES:
        raise SpecError(
            f"{path}: ADR status must be one of {sorted(ADR_STATUSES)}. "
            "Set its status."
        )
    if status.group(1) == "Superseded" and not re.search(
        rf"^- \*\*取代者{FULLWIDTH_COLON}\*\*\S.+$", text, re.MULTILINE
    ):
        raise SpecError(
            f"{path}: ADR must name its successor. Link the superseding ADR."
        )
    date = re.search(
        rf"^- \*\*日期{FULLWIDTH_COLON}\*\*(\d{{4}}-\d{{2}}-\d{{2}})\s*$",
        text,
        re.MULTILINE,
    )
    if date is None:
        raise SpecError(
            f"{path}: ADR date must use 'YYYY-MM-DD'. Rewrite the date."
        )
    try:
        dt.date.fromisoformat(date.group(1))
    except ValueError as error:
        raise SpecError(
            f"{path}: ADR date is invalid. Use a real 'YYYY-MM-DD' date."
        ) from error
    for section in ADR_SECTIONS:
        if not re.search(rf"^## {re.escape(section)}\s*$", text, re.MULTILINE):
            raise SpecError(f"{path}: no '## {section}'. Add that section.")
    headings = re.findall(r"^## (.+?)\s*$", text, re.MULTILINE)
    positions = [headings.index(section) for section in ADR_SECTIONS]
    if positions != sorted(positions) or headings[-1] != ADR_SECTIONS[-1]:
        raise SpecError(
            f"{path}: ADR sections must follow {ADR_SECTIONS} and end with "
            f"'## {ADR_SECTIONS[-1]}'. Reorder the sections."
        )
    if not re.search(
        rf"^- \*\*來源 Issues?{FULLWIDTH_COLON}\*\*[^\n]*"
        r"https://github\.com/[^/\s)]+/[^/\s)]+/issues/[1-9]\d*",
        text,
        re.MULTILINE,
    ):
        raise SpecError(
            f"{path}: no source Issue URL. Add the Issue URL to '來源 Issue'."
        )
    if not re.search(
        rf"^- \*\*實作 PRs?{FULLWIDTH_COLON}\*\*[^\n]*"
        r"https://github\.com/[^/\s)]+/[^/\s)]+/pull/[1-9]\d*",
        text,
        re.MULTILINE,
    ):
        raise SpecError(
            f"{path}: no implementation PR URL. Add the PR URL to '實作 PR'."
        )


# Issue #1899: the product manifest reads the same ADR fields that
# validate_adr checks. JavaScript line terminators end a value, so the
# manifest matches the csarc-product/1 prototype byte for byte.
ADR_LINE_END = "\n\r\u2028\u2029"


def adr_field(text: str, name: str) -> str:
    """Return the raw value of one ADR metadata line, or ''."""
    match = re.search(
        rf"^- \*\*{re.escape(name)}{FULLWIDTH_COLON}\*\*"
        rf"([^{ADR_LINE_END}]+)(?=[{ADR_LINE_END}]|\Z)",
        text,
        re.MULTILINE,
    )
    return "" if match is None else match.group(1)


def adr_section(text: str, heading: str) -> str:
    """Return the untrimmed body of one '## heading' section, or ''."""
    start = text.find(f"\n## {heading}\n")
    if start < 0:
        return ""
    body = text[start + len(heading) + 5 :]
    end = body.find("\n## ")
    return body if end < 0 else body[:end]


def validate_adr_index(
    adrs: list[Path], index_path: Path = Path("docs/README.md")
) -> None:
    """Require the documentation map to list every current ADR."""
    current = sorted(path for path in adrs if path.parent == Path("docs/adr"))
    if not current:
        return
    if not index_path.is_file():
        raise SpecError(
            f"{index_path}: no '## Decision records'. Add that section."
        )
    text = index_path.read_text(encoding="utf-8")
    section = re.search(
        r"^## Decision records\s*$\n(.*?)(?=^## |\Z)",
        text,
        re.MULTILINE | re.DOTALL,
    )
    if section is None:
        raise SpecError(
            f"{index_path}: no '## Decision records'. Add that section."
        )
    targets = {
        Path(unquote(urldefrag(target).url)).as_posix()
        for target in MARKDOWN_LINK.findall(section.group(1))
    }
    missing = [
        path.name
        for path in current
        if (Path("adr") / path.name).as_posix() not in targets
    ]
    if missing:
        raise SpecError(
            f"{index_path}: ADR index is missing {', '.join(missing)}. "
            "Link them there."
        )


def validate_local_links(paths: list[Path], repo_root: Path) -> None:
    """Reject broken repository-local Markdown links."""
    root = repo_root.resolve()
    for path in paths:
        text = path.read_text(encoding="utf-8")
        for raw_target in MARKDOWN_LINK.findall(text):
            target_text = unquote(urldefrag(raw_target).url)
            parsed = urlparse(target_text)
            if not target_text or parsed.scheme or target_text.startswith("/"):
                continue
            target = (path.parent / target_text).resolve()
            if not target.is_relative_to(root) or not target.exists():
                raise SpecError(
                    f"{path}: linked file does not exist: {raw_target}. "
                    "Correct the link."
                )


def build_issue_body(spec: Spec, source_url: str) -> str:
    """Build the managed body stored in the matching GitHub Issue."""
    matches = list(re.finditer(r"^## (.+?)\s*$", spec.body, re.MULTILINE))
    sections = [
        (
            match.group(1),
            spec.body[
                match.end() : matches[index + 1].start()
                if index + 1 < len(matches)
                else len(spec.body)
            ].strip(),
        )
        for index, match in enumerate(matches)
    ]
    section_map = {title.casefold(): content for title, content in sections}
    supplement = "\n\n".join(
        [
            f"<!-- csarc-spec-id: {spec.spec_id} -->",
            "\n".join(
                [
                    f"> Source: [{spec.path.as_posix()}]({source_url})  ",
                    f"> Owner: {spec.owner}  ",
                    f"> Priority: {spec.priority}  ",
                    f"> Expected size: {spec.estimate}  ",
                    f"> Spec status: {spec.status}",
                ]
            ),
            *(
                f"**{title}**\n\n{content}"
                for title, content in sections
                if title.casefold() not in {"problem", "acceptance criteria"}
            ),
        ]
    )
    return (
        "### 問題\n\n"
        f"{section_map['problem']}\n\n"
        "### 完成條件\n\n"
        f"{section_map['acceptance criteria']}\n\n"
        "### 補充\n\n"
        f"{supplement}\n"
    )


def run_gh(arguments: list[str]) -> str:
    """Run GitHub CLI without invoking a shell."""
    gh_binary = shutil.which("gh")
    if gh_binary is None:
        raise RuntimeError(
            "GitHub CLI is missing: Issue sync needs 'gh'. Install GitHub CLI."
        )
    # The executable is resolved locally.
    # Arguments are passed without a shell.
    result = subprocess.run(  # noqa: S603
        [gh_binary, *arguments],
        check=True,
        text=True,
        encoding="utf-8",
        capture_output=True,
    )
    return result.stdout.strip()


def find_issue(repo: str, spec_id: str) -> int | None:
    """Return the existing managed Issue number, if one exists."""
    marker = f"<!-- csarc-spec-id: {spec_id} -->"
    result = run_gh(
        [
            "issue",
            "list",
            "--repo",
            repo,
            "--state",
            "all",
            "--search",
            f'"csarc-spec-id: {spec_id}" in:body',
            "--json",
            "number,body",
            "--limit",
            "100",
        ]
    )
    for item in json.loads(result or "[]"):
        if marker in item.get("body", "").splitlines():
            return int(item["number"])
    return None


def sync_spec(
    spec: Spec,
    repo: str,
    source_ref: str,
    server_url: str,
    assignee: str,
) -> None:
    """Create or update the GitHub Issue that corresponds to one spec."""
    if spec.status == "draft":
        LOGGER.info("skip draft: %s", spec.path)
        return
    if spec.tracking == "none":
        LOGGER.info("skip untracked current spec: %s", spec.path)
        return
    if not assignee or "\n" in assignee:
        raise SpecError(
            "Issue assignee is empty: use a GitHub login. "
            "Pass '--assignee <login>'."
        )

    repo_root = Path.cwd().resolve()
    absolute_path = spec.path.resolve()
    if not absolute_path.is_relative_to(repo_root):
        raise SpecError(
            f"{spec.path}: spec is outside the repo. "
            "Move it under 'docs/specs/'."
        )
    relative_path = absolute_path.relative_to(repo_root)
    source_url = (
        f"{server_url}/{repo}/blob/{source_ref}/{relative_path.as_posix()}"
    )
    body = build_issue_body(spec, source_url)
    title = spec.title
    issue_type = "Feature" if spec.tracking == "story" else "Task"
    issue_number = find_issue(repo, spec.spec_id)
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", delete=False
    ) as handle:
        handle.write(body)
        body_path = Path(handle.name)
    # Create and edit take the same fields under their own flag names.
    if issue_number is None:
        action, label, assign = ["create"], "--label", "--assignee"
    else:
        action = ["edit", str(issue_number)]
        label, assign = "--add-label", "--add-assignee"
    try:
        output = run_gh(
            [
                "issue",
                *action,
                "--repo",
                repo,
                "--title",
                title,
                "--body-file",
                str(body_path),
                label,
                "enhancement",
                assign,
                assignee,
                "--type",
                issue_type,
            ]
        )
        if issue_number is None:
            LOGGER.info("created: %s", output)
        else:
            LOGGER.info("updated: #%s", issue_number)
    finally:
        body_path.unlink(missing_ok=True)


def discover_specs(paths: list[str]) -> list[Path]:
    """Resolve explicit spec paths or discover all default spec files."""
    if paths:
        candidates = [Path(item) for item in paths]
        missing = [str(path) for path in candidates if not path.is_file()]
        if missing:
            raise SpecError(
                f"spec file does not exist: {', '.join(missing)}. "
                "Pass a real path."
            )
        return candidates
    return sorted(Path("docs/specs").glob("*.md"))


def discover_adrs() -> list[Path]:
    """Discover current and legacy ADRs, excluding their instructions."""
    return [
        path
        for directory in ADR_DIRECTORIES
        for path in sorted(directory.glob("*.md"))
        if path.name != "README.md"
    ]


def load_labels(path: Path) -> list[dict[str, str]]:
    """Load the repository label policy used by Issue synchronization."""
    raw: object = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        raise SpecError(
            f"{path}: labels policy must be a list. Make it a JSON array."
        )

    labels: list[dict[str, str]] = []
    for item in raw:
        if not isinstance(item, dict):
            raise SpecError(
                f"{path}: every label must be an object. "
                "Correct the label entries."
            )
        label = {key: item.get(key) for key in ("name", "color", "description")}
        if not all(
            isinstance(value, str) and value for value in label.values()
        ):
            raise SpecError(
                f"{path}: a label lacks name, color, or description. "
                "Fill in all three."
            )
        labels.append(label)
    return labels


def settings_module() -> ModuleType:
    """Import csarc_config from this script's directory on first use."""
    directory = str(Path(__file__).resolve().parent)
    if directory not in sys.path:
        sys.path.insert(0, directory)
    import csarc_config

    return csarc_config


# --- Product manifest (Issue #1899) ---------------------------------------

SCHEMA = "csarc-product/1"
MANIFEST = Path("docs/product.json")
README = Path("README.md")
ADR_DIRECTORY = ADR_DIRECTORIES[0]
ICON_FILES = {
    "light": Path("docs/assets/product-icon-light.svg"),
    "dark": Path("docs/assets/product-icon-dark.svg"),
}
# Line colors per GitHub theme: the products site's ink for each theme.
ICON_LINES = {"light": "#141416", "dark": "#ececef"}
ICON_ACCENT = "#ffe000"
ICON_SIZE = 48
BLOCK_START = "<!-- csarc:product-icon -->"
BLOCK_END = "<!-- /csarc:product-icon -->"
WRITE_COMMANDS = (
    ".csarc/scripts/csarc_generate.py",
    "scripts/csarc_generate.py",
)
SUMMARY_LIMIT = 220
# JavaScript String.prototype.trim() whitespace, so text matches the
# prototype even where Python's str.strip() set differs.
JS_SPACE = (
    " \t\n\v\f\r\u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005"
    "\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"
)
JS_WHITESPACE = f"[{JS_SPACE}]"
LINK = re.compile(r"\[([^\]]+)\]\([^)]+\)")
COMMENT = re.compile(r"<!--[\s\S]*?-->")
SKIPPED_BLOCK = re.compile(r"^(#|- \*\*|\||```|>)")
LINK_ONLY = re.compile(r"\[[^\]]+\]\([^)]+\)")
LIST_MARK = re.compile(
    rf"^{JS_WHITESPACE}*[-*0-9.]+{JS_WHITESPACE}+", re.MULTILINE
)
LONE_SURROGATE = re.compile("[\ud800-\udfff]")

# The ten shared function icons, copied from csarc-toolkit#2 ("Ship the
# shared function icons", open and unreleased on 2026-12-06; its shapes are
# the products prototype `public/lib/icons.mjs` of 2026-12-06). Rules: 24
# grid, 1.75 stroke, round caps and joins, exactly one accent part. Each part
# is (tag, attributes, is_accent).
Part = tuple[str, dict[str, object], bool]
ICONS: dict[str, tuple[Part, ...]] = {
    "gate": (
        ("path", {"d": "M3 12h4"}, False),
        ("path", {"d": "M8 5v14M14 5v14M8 9h6"}, False),
        ("path", {"d": "M15 12h6M18.5 9.5 21 12l-2.5 2.5"}, True),
    ),
    "gauge": (
        ("path", {"d": "M4 17a8 8 0 0 1 16 0"}, False),
        ("path", {"d": "M4 17a8 8 0 0 1 4.2-7"}, True),
        ("path", {"d": "M12 17l3.5-4.5"}, False),
        ("circle", {"cx": 12, "cy": 17, "r": 1.25}, False),
    ),
    "dataset": (
        ("rect", {"x": 4, "y": 15, "width": 16, "height": 4, "rx": 1}, False),
        (
            "rect",
            {"x": 5.5, "y": 10, "width": 13, "height": 4, "rx": 1},
            False,
        ),
        ("rect", {"x": 7, "y": 5, "width": 10, "height": 4, "rx": 1}, True),
    ),
    "workflow": (
        ("circle", {"cx": 5, "cy": 12, "r": 2}, False),
        ("path", {"d": "M7 12h3M14 12h3"}, False),
        ("circle", {"cx": 12, "cy": 12, "r": 2}, True),
        ("path", {"d": "M17.5 9.5 19 11l2.5-3"}, False),
        ("path", {"d": "M17 15h4"}, False),
    ),
    "pipeline": (
        ("path", {"d": "M2.5 7h6l3 5-3 5h-6l3-5z"}, False),
        ("path", {"d": "M12.5 7h6l3 5-3 5h-6l3-5z"}, True),
    ),
    "board": (
        (
            "rect",
            {"x": 3.5, "y": 5, "width": 4.5, "height": 14, "rx": 1},
            False,
        ),
        (
            "rect",
            {"x": 9.75, "y": 9, "width": 4.5, "height": 10, "rx": 1},
            True,
        ),
        (
            "rect",
            {"x": 16, "y": 13, "width": 4.5, "height": 6, "rx": 1},
            False,
        ),
    ),
    "toolbox": (
        ("rect", {"x": 3, "y": 9, "width": 18, "height": 11, "rx": 2}, False),
        (
            "path",
            {
                "d": "M9 9V6.5A1.5 1.5 0 0 1 10.5 5h3A1.5 1.5 0 0 1 15 "
                "6.5V9M3 14h18"
            },
            False,
        ),
        (
            "rect",
            {"x": 10.5, "y": 12.5, "width": 3, "height": 3, "rx": 0.5},
            True,
        ),
    ),
    "loop": (
        ("path", {"d": "M19.5 12a7.5 7.5 0 1 1-2.2-5.3"}, False),
        ("path", {"d": "M19.5 3.5v4h-4"}, True),
    ),
    "portal": (
        ("rect", {"x": 3, "y": 4, "width": 18, "height": 16, "rx": 2}, False),
        ("path", {"d": "M3 8.5h18"}, True),
        ("path", {"d": "M9 8.5V20"}, False),
    ),
    "foundation": (
        ("rect", {"x": 5, "y": 9, "width": 5, "height": 6, "rx": 1}, False),
        ("rect", {"x": 14, "y": 9, "width": 5, "height": 6, "rx": 1}, False),
        ("path", {"d": "M2.5 18.5h19"}, True),
        ("path", {"d": "M7.5 15v3.5M16.5 15v3.5"}, False),
    ),
}


class ManifestError(ValueError):
    """The product declaration or a generated file cannot be used."""


def js_trim(text: str) -> str:
    """Trim like JavaScript's String.prototype.trim()."""
    return text.strip(JS_SPACE)


def plain(text: str) -> str:
    """Drop Markdown link targets, emphasis, and code marks."""
    return js_trim(re.sub(r"[*`]", "", LINK.sub(r"\1", text)))


def utf16_length(text: str) -> int:
    """Count UTF-16 code units, as JavaScript's String.length does."""
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


def utf16_prefix(text: str, units: int) -> str:
    """Return the first UTF-16 code units, as JavaScript's slice does."""
    data = text.encode("utf-16-le", "surrogatepass")[: units * 2]
    return data.decode("utf-16-le", "surrogatepass")


def first_paragraph(text: str, limit: int = SUMMARY_LIMIT) -> str:
    """Return the first prose paragraph as one plain, bounded line."""
    blocks = [
        js_trim(block)
        for block in re.split(rf"\n{JS_WHITESPACE}*\n", COMMENT.sub("", text))
    ]
    index = next(
        (
            position
            for position, block in enumerate(blocks)
            if block
            and not SKIPPED_BLOCK.match(block)
            and not LINK_ONLY.fullmatch(block)
        ),
        -1,
    )
    paragraph = "" if index < 0 else blocks[index]
    # A paragraph ending in a colon introduces a list: keep the list too.
    following = blocks[index + 1] if index + 1 < len(blocks) else ""
    if re.search("[\uff1a:]$", paragraph) and following:
        paragraph = f"{paragraph} {LIST_MARK.sub('・', following)}"
    flat = plain(paragraph.replace("\n", " "))
    if utf16_length(flat) > limit:
        return utf16_prefix(flat, limit - 2) + "⋯⋯"
    return flat


def without_icon_block(readme: str) -> str:
    """Remove the managed icon block, so it never becomes the summary."""
    start = readme.find(BLOCK_START)
    end = readme.find(BLOCK_END, start)
    if start < 0 or end < 0:
        return readme
    return readme[:start] + readme[end + len(BLOCK_END) :]


def read_text(path: Path) -> str:
    """Read one UTF-8 file, or '' when it does not exist."""
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""


def adr_entries(root: Path) -> list[dict[str, str]]:
    """Index the ADRs under docs/adr, newest first."""
    directory = root / ADR_DIRECTORY
    names = (
        sorted(
            path.name
            for path in directory.iterdir()
            if path.name.endswith(".md") and path.name != "README.md"
        )
        if directory.is_dir()
        else []
    )
    entries = []
    for name in names:
        text = read_text(directory / name)
        title = re.search(r"^# ([^\n\r\u2028\u2029]+)", text, re.MULTILINE)
        decision = adr_section(text, "決定")
        entries.append(
            {
                "file": f"{ADR_DIRECTORY.as_posix()}/{name}",
                "title": plain(name if title is None else title.group(1)),
                "status": plain(js_trim(adr_field(text, "狀態"))) or "—",
                "date": plain(js_trim(adr_field(text, "日期"))),
                "decision": first_paragraph(js_trim(decision)),
            }
        )
    # Stable, like Array.prototype.sort: equal dates keep file order.
    return sorted(entries, key=lambda entry: entry["date"], reverse=True)


def load_product(root: Path) -> dict[str, str]:
    """Return the validated product declaration of the repository."""
    settings = settings_module()
    config = settings.load_config(root / settings.CONFIG_FILE)
    product = config.get("product")
    if not isinstance(product, dict) or not product:
        raise ManifestError(
            f"Product declaration is missing: {settings.CONFIG_FILE} has "
            "no product block. Run 'csarc update', or add product: with key, "
            "name, lane, and icon."
        )
    return {key: str(value) for key, value in product.items()}


def declared(root: Path) -> bool:
    """Tell whether the settings file holds a product block."""
    settings = settings_module()
    config = settings.load_config(root / settings.CONFIG_FILE)
    return bool(config.get("product"))


def manifest_text(root: Path, product: dict[str, str]) -> str:
    """Render docs/product.json exactly as the prototype does."""
    readme = without_icon_block(read_text(root / README))
    summary = product.get("summary")
    if summary is None:
        summary = first_paragraph(
            re.sub(r"^# [^\n\r\u2028\u2029]+", "", readme, count=1, flags=re.M)
        )
    manifest = {
        "schema": SCHEMA,
        "key": product["key"],
        "name": product["name"],
        "lane": product["lane"],
        "summary": summary,
        "handbook": product.get("handbook"),
        "adrs": adr_entries(root),
    }
    text = json.dumps(manifest, ensure_ascii=False, indent=2)
    # JSON.stringify escapes a lone surrogate that a cut summary can leave.
    return (
        LONE_SURROGATE.sub(lambda match: f"\\u{ord(match.group()):04x}", text)
        + "\n"
    )


def number(value: object) -> str:
    """Spell one attribute number the way JavaScript's String() does."""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def icon_svg(name: str, theme: str) -> str:
    """Render one function icon with fixed colors for one GitHub theme."""
    if name not in ICONS:
        raise ManifestError(
            f"Product icon is unknown: {name!r} is not a shared function "
            "icon. Set product icon to one of " + ", ".join(ICONS) + "."
        )
    lines = [
        f"<!-- Generated by csarc_generate.py: function icon {name!r} from "
        "csarc-toolkit#2. Do not edit. -->",
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" '
        f'width="{ICON_SIZE}" height="{ICON_SIZE}" fill="none" '
        f'stroke="{ICON_LINES[theme]}" stroke-width="1.75" '
        'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">',
    ]
    for tag, attributes, accent in ICONS[name]:
        spelled = " ".join(
            f'{key}="{number(value)}"' for key, value in attributes.items()
        )
        if accent:
            # Closed shapes are filled with the accent; lines are stroked.
            closed = tag != "path" or str(attributes["d"]).lower().endswith("z")
            spelled += f' {"fill" if closed else "stroke"}="{ICON_ACCENT}"'
        lines.append(f"  <{tag} {spelled}/>")
    lines.append("</svg>")
    return "\n".join(lines) + "\n"


def icon_block(product: dict[str, str]) -> str:
    """Return the managed README block that switches the two icons."""
    alt = html.escape(product["name"], quote=True)
    return "\n".join(
        (
            BLOCK_START,
            "<picture>",
            '  <source media="(prefers-color-scheme: dark)" '
            f'srcset="{ICON_FILES["dark"].as_posix()}">',
            f'  <img src="{ICON_FILES["light"].as_posix()}" alt="{alt}" '
            f'width="{ICON_SIZE}" height="{ICON_SIZE}">',
            "</picture>",
            BLOCK_END,
        )
    )


def readme_text(readme: str, product: dict[str, str]) -> str:
    """Replace only the managed block, or put a new one at the top."""
    if readme.count(BLOCK_START) > 1:
        raise ManifestError(
            f"README icon block is repeated: {README} has more than one "
            f"'{BLOCK_START}'. Keep one block and delete the others."
        )
    block = icon_block(product)
    start = readme.find(BLOCK_START)
    if start < 0:
        return f"{block}\n\n{readme}"
    end = readme.find(BLOCK_END, start)
    if end < 0:
        raise ManifestError(
            f"README icon block is unclosed: {README} has no '{BLOCK_END}' "
            f"after '{BLOCK_START}'. Add the closing line."
        )
    return readme[:start] + block + readme[end + len(BLOCK_END) :]


def expected_files(root: Path) -> dict[Path, str]:
    """Return every generated file and its expected content."""
    product = load_product(root)
    files = {
        MANIFEST: manifest_text(root, product),
        **{
            path: icon_svg(product["icon"], theme)
            for theme, path in ICON_FILES.items()
        },
    }
    # A render with documentation off ships no README; the icon block then
    # waits until the project adds one.
    readme_path = root / README
    if readme_path.is_file():
        files[README] = readme_text(
            readme_path.read_text(encoding="utf-8"), product
        )
    return files


def write_command(root: Path) -> str:
    """Name the repository-local command that rewrites the files."""
    for command in WRITE_COMMANDS:
        if (root / command).is_file():
            return f"python3 {command} product-manifest write"
    return f"python3 {WRITE_COMMANDS[0]} product-manifest write"


def stale_files(root: Path) -> list[Path]:
    """List the generated files whose committed content differs."""
    return [
        path
        for path, text in expected_files(root).items()
        if read_text(root / path) != text
    ]


def write(root: Path) -> list[Path]:
    """Rewrite each stale generated file and return what changed."""
    changed = []
    for path, text in expected_files(root).items():
        target = root / path
        if read_text(target) == text:
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(text.encode("utf-8", "surrogatepass"))
        changed.append(path)
    return changed


# --- Spec commands ----------------------------------------------------------


def labels_file() -> Path:
    """Return the label definitions this checkout carries."""
    for path in LABELS_FILES:
        if path.is_file():
            return path
    return LABELS_FILES[-1]


def run_spec(args: argparse.Namespace) -> int:
    """Validate specs or synchronize approved specs to GitHub Issues."""
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    specs = [parse_spec(path) for path in discover_specs(args.paths)]

    if args.command == "validate":
        adrs = discover_adrs() if not args.paths else []
        for adr in adrs:
            validate_adr(adr)
        validate_adr_index(adrs)
        if not specs:
            raise SpecError(
                "no spec files found: docs/specs is empty. "
                "Add a 'SPEC-<number>' file."
            )
        validate_unique_ids(specs)
        validate_local_links([spec.path for spec in specs] + adrs, Path.cwd())
        for spec in specs:
            LOGGER.info("valid: %s (%s)", spec.path, spec.status)
        for adr in adrs:
            LOGGER.info("valid: %s", adr)
        return 0

    if not specs:
        LOGGER.info("no spec files found")
        return 0
    validate_unique_ids(specs)

    for label in load_labels(labels_file()):
        run_gh(
            [
                "label",
                "create",
                label["name"],
                "--repo",
                args.repo,
                "--color",
                label["color"],
                "--description",
                label["description"],
                "--force",
            ]
        )
    for spec in specs:
        sync_spec(
            spec,
            args.repo,
            args.source_ref,
            args.server_url,
            args.assignee,
        )
    return 0


def run_product_manifest(args: argparse.Namespace) -> int:
    """Run the product-manifest write or check command."""
    root = args.root.resolve()
    settings = settings_module()
    try:
        if args.command == "write":
            changed = write(root)
            names = ", ".join(path.as_posix() for path in changed)
            sys.stdout.write(
                f"OK: Product manifest updated {names}.\n"
                if changed
                else "OK: Product manifest files are current.\n"
            )
            return 0
        if not declared(root) and not (root / MANIFEST).exists():
            # An update whose trusted base predates the product setting
            # defers the block (#1608); the next update saves it.
            sys.stdout.write(
                "NOTICE: Product manifest check skipped: "
                f"{settings.CONFIG_FILE} declares no product block yet. "
                "Run 'csarc update' to declare it.\n"
            )
            return 0
        stale = stale_files(root)
    except (ManifestError, settings.SettingsError) as error:
        sys.stderr.write(f"ERROR: {error}\n")
        return 1
    if stale:
        names = ", ".join(path.as_posix() for path in stale)
        sys.stderr.write(
            f"ERROR: Product manifest is stale: {names} differs from what "
            f".csarc/config.yml, README.md, and docs/adr give. Run "
            f"'{write_command(root)}', then commit the result.\n"
        )
        return 1
    sys.stdout.write("OK: Product manifest files are current.\n")
    return 0


def build_parser() -> argparse.ArgumentParser:
    """Build the subcommand parser."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    groups = parser.add_subparsers(dest="group", required=True)

    spec = groups.add_parser("spec", help="validate or sync spec documents")
    spec_commands = spec.add_subparsers(dest="command", required=True)
    validate = spec_commands.add_parser("validate")
    validate.add_argument("paths", nargs="*")
    sync = spec_commands.add_parser("sync")
    sync.add_argument("paths", nargs="*")
    sync.add_argument("--repo", required=True)
    sync.add_argument("--source-ref", required=True)
    sync.add_argument("--assignee", required=True)
    sync.add_argument(
        "--server-url",
        default=os.environ.get("GITHUB_SERVER_URL", "https://github.com"),
    )

    product = groups.add_parser(
        "product-manifest", help="write or check the product manifest"
    )
    product.add_argument("command", choices=("write", "check"))
    product.add_argument("--root", type=Path, default=Path.cwd())
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run one generator subcommand."""
    args = build_parser().parse_args(argv)
    if args.group == "spec":
        return run_spec(args)
    return run_product_manifest(args)


if __name__ == "__main__":
    # Issue #1407: stop on native Windows before any Git or GitHub call.
    if sys.platform == "win32":
        raise SystemExit("ERROR: Native Windows: unsupported. Run in WSL2.")
    raise SystemExit(main())
