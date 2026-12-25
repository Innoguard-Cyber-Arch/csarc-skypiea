#!/usr/bin/env python3
"""Classify CI work by changed paths and delivery stage."""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import asdict, dataclass, replace
from fnmatch import fnmatchcase
from pathlib import Path

PROJECT_SCOPES = frozenset(
    {
        "governance",
        "product",
        "shell",
        "source",
        "template",
        "unknown",
        "workflow",
    }
)
VALID_SCOPES = PROJECT_SCOPES | {"dependency", "docs", "release"}


# Issue #1476: `prepare-candidate` writes these version files. Only these
# exact paths form the `release` scope.
RELEASE_VERSION_FILES = frozenset(
    {".csarc/release-please-manifest.json", ".csarc/version.txt"}
)
# Issue #1481: only full checks these paths; the value is the plan reason.
FULL_PATHS = {
    ".csarc/.ignore": "changes which files Ruff and ty check",
    ".csarc/provenance.json": "only csarc update writes template provenance",
    ".csarc/release-please-config.json": "changes how releases are cut",
    ".gitattributes": "changes line endings and archive contents",
    "LICENSE": "changes the license that license checks read",
}


@dataclass(frozen=True)
class Plan:
    """Machine-readable CI routing decision."""

    tier: str
    reason: str
    scopes: tuple[str, ...]
    run_project: bool
    run_osv: bool
    # Issue #1478: up to 5 changed paths that raised the tier to full.
    full_paths: tuple[str, ...] = ()
    # Issue #1548: up to 5 changed paths that run the Python lower bounds.
    lower_bounds: tuple[str, ...] = ()


def scope_for(path: str) -> str:  # noqa: C901
    """Map one repository path to its narrowest CI concern."""
    name = Path(path).name.removesuffix(".jinja")
    if path in RELEASE_VERSION_FILES:
        return "release"
    # Issue #1481: full anyway; `source` keeps draft project checks.
    if path in FULL_PATHS:
        return "source"
    if path.startswith(
        ("docs/site/", ".csarc/site/", ".github/ISSUE_TEMPLATE/")
    ):
        return "docs"
    if path == ".gitignore":
        return "source"
    if (
        path.startswith((".github/workflows/", ".github/actions/"))
        or "/.github/workflows/" in path
        or "/.github/actions/" in path
        or name in {"action.yml", "action.yaml", "zizmor.yml"}
    ):
        return "workflow"
    if path in {
        ".csarc/config.yml",
        ".github/CODEOWNERS",
        ".csarc/REVIEWERS",
        "AGENTS.md",
    } or path.startswith(
        (
            ".csarc/policies/",
            "template/.csarc/policies/",
            ".csarc/scripts/apply-repository-settings",
            ".csarc/scripts/check-governance-drift",
            ".csarc/scripts/request-reviewer",
        )
    ):
        return "governance"
    if path.endswith(".sh") or (
        path.startswith((".csarc/scripts/", "template/.csarc/scripts/"))
        and "." not in name
    ):
        return "shell"
    if name in {
        "Cargo.lock",
        "Cargo.toml",
        "dependabot.yml",
        "go.mod",
        "go.sum",
        "go.work",
        "package.json",
        "package-lock.json",
        "pnpm-lock.yaml",
        "pnpm-workspace.yaml",
        "pyproject.toml",
        "uv.lock",
        "yarn.lock",
    } or path.startswith(".github/dependency-review-config"):
        return "dependency"
    if (
        path == "copier.yml"
        or path.startswith("profiles/")
        or (
            # Issue #1476: compare whole paths, not the basename.
            path.startswith("template/")
            and path.removeprefix("template/")
            not in {
                ".csarc/release-please-manifest.json",
                ".csarc/release-please-config.json",
                ".csarc/version.txt",
            }
        )
    ):
        return "template"
    if path.startswith("docs/") or path.endswith((".md", ".html")):
        return "docs"
    if path.startswith(("src/", "tests/", ".csarc/scripts/")):
        return "source"
    # Issue #1477: any other path outside `.csarc/` and the root dot paths
    # is the project's own product. It runs fast plus the product hook.
    return "unknown" if path.startswith(".") else "product"


def requires_full_on_main(path: str) -> bool:
    """Return whether a standalone change needs the full local suite."""
    name = Path(path).name.removesuffix(".jinja")
    if path == "copier.yml" or path.startswith(("profiles/", "src/csarc_cli/")):
        return True
    # Issue #1476: a version change to `main` keeps the full path tier it
    # had as an `unknown` path; only delivery branches gain fast.
    if path in RELEASE_VERSION_FILES:
        return True
    if path.startswith("template/") and not path.startswith(
        (
            "template/.github/workflows/",
            "template/.github/actions/",
            "template/.csarc/scripts/",
        )
    ):
        return True
    return path.startswith(
        (".csarc/scripts/", "template/.csarc/scripts/")
    ) and (
        name
        in {
            "check-verify-attestation",
            "ci_tier.py",
            "verify",
            "verify-fast",
            "verify-template.sh",
            "verify_attestation.py",
            "write-verify-attestation",
        }
        or name.startswith("verify-stage-")
    )


def add_scopes(plan: Plan, extra_scopes: set[str]) -> Plan:
    """Add explicitly requested checks without weakening the computed plan."""
    unknown = extra_scopes - VALID_SCOPES
    if unknown:
        raise ValueError(
            f"Unknown CI scope: {', '.join(sorted(unknown))}. Use VALID_SCOPES."
        )
    scopes = tuple(sorted(set(plan.scopes) | extra_scopes))
    full = plan.tier == "full"
    return replace(
        plan,
        scopes=scopes,
        run_project=plan.run_project
        or full
        or bool(PROJECT_SCOPES & set(scopes)),
        run_osv=plan.run_osv or full or "dependency" in scopes,
    )


def classify(  # noqa: C901
    event: str,
    base: str,
    head: str,
    labels: set[str],
    changed_files: list[str],
    *,
    force_full: bool = False,
    draft: bool = False,
    verified_sync: bool = False,
    lower_bound_paths: tuple[str, ...] = (),
) -> Plan:
    """Select a safe tier from the event, delivery stage, and changed paths."""
    full_paths: tuple[str, ...] = ()
    scopes = tuple(sorted({scope_for(path) for path in changed_files}))
    promotion = (
        event in {"pull_request", "merge_group"}
        and base == "main"
        and (
            re.fullmatch(r"dev/m[1-9][0-9]*-[a-z0-9][a-z0-9-]*", head)
            is not None
            or "promotion" in labels
        )
    )
    main_pr = event == "pull_request" and base == "main"
    if force_full:
        tier, reason = "full", "manual full verification"
    elif draft and scopes == ("docs",):
        tier, reason = "fast", "draft documentation change"
    elif draft:
        tier, reason = "fast", "draft risk-owner verification"
    elif promotion:
        tier, reason = "full", "delivery promotion"
    elif main_pr and "hotfix" in labels:
        tier, reason = "full", "hotfix to main"
    elif main_pr and "release-recovery" in labels:
        tier, reason = "full", "release recovery to main"
    elif event == "merge_group":
        tier, reason = "full", "merge queue candidate"
    elif event == "push":
        tier, reason = "post-merge", "pull request result already verified"
    elif verified_sync:
        tier, reason = "fast", "verified clean delivery synchronization"
    elif not changed_files:
        tier, reason = "full", "changed paths unavailable"
    elif hits := [
        p for p in changed_files if p in FULL_PATHS or scope_for(p) == "unknown"
    ]:
        # Issue #1481: name the first path that needs full and why.
        tier = "full"
        reason = f"{hits[0]}: {FULL_PATHS.get(hits[0], 'unclassified path')}"
        full_paths = tuple(hits[:5])
    elif main_pr and (
        hits := [p for p in changed_files if requires_full_on_main(p)]
    ):
        tier, reason = "full", "standalone generator or verifier change"
        full_paths = tuple(hits[:5])
    elif scopes == ("docs",):
        tier, reason = "fast", "documentation-only change"
    else:
        tier, reason = "fast", "change-aware pull request verification"
    # add_scopes derives the run flags from the tier and scopes.
    plan = Plan(
        tier=tier,
        reason=reason,
        scopes=scopes,
        run_project=False,
        run_osv=any(
            Path(path).name in {"install-tool", "verify-dependencies"}
            for path in changed_files
        ),
        full_paths=full_paths,
        lower_bounds=tuple(
            p
            for p in changed_files
            if any(fnmatchcase(p, g) for g in lower_bound_paths)
        )[:5],
    )
    return add_scopes(plan, set())


def read_paths(path: Path) -> list[str]:
    """Read NUL-delimited paths without losing whitespace or newlines."""
    return [
        item.decode("utf-8", errors="surrogateescape")
        for item in path.read_bytes().split(b"\0")
        if item
    ]


def write_outputs(path: Path, plan: Plan) -> None:
    """Expose scalar plan fields as GitHub Actions step outputs."""
    with path.open("a", encoding="utf-8") as output:
        for key, value in asdict(plan).items():
            if isinstance(value, tuple):
                value = ",".join(value)
            elif isinstance(value, bool):
                value = str(value).lower()
            output.write(f"{key}={value}\n")


def render_summary(plan: Plan) -> str:
    """Render the routing evidence shown in the workflow summary."""
    scopes = ", ".join(plan.scopes) or "none"
    return (
        "## CI routing\n\n"
        f"- Tier: `{plan.tier}`\n"
        f"- Reason: {plan.reason}\n"
        f"- Scopes: `{scopes}`\n"
        f"- Project checks: `{plan.run_project}`\n"
        f"- OSV: `{plan.run_osv}`\n"
    )


def explain_full(plan: dict, suite: str, floor: str = "") -> str:
    """Return why the suite is full (#1478), or "" when it is not."""
    # `repr` escapes control characters in a path; the summary fences the
    # line, so a path cannot add Markdown or HTML there.
    paths = plan.get("full_paths") or []
    if suite != "full":
        return ""
    if paths:
        cause = "; ".join(
            f"{path[:120]!r} ("
            + (
                "not classified yet, scope unknown"
                if scope_for(path) == "unknown"
                else FULL_PATHS.get(
                    path, "standalone generator or verifier change"
                )
            )
            + ")"
            for path in paths
        )
    elif plan.get("tier") == "full":
        cause = plan.get("reason", "")
    elif "floor=full" in floor:
        cause = "floor (the stable channel needs the full suite)"
    else:
        cause = "a full suite was requested"
    return f"Full because: {cause}"


def main() -> None:
    """Classify one workflow event and write its evidence."""
    if sys.argv[1:2] == ["explain"]:
        plan, suite, floor = sys.argv[2:]
        text = Path(plan).read_text(encoding="utf-8")
        if line := explain_full(json.loads(text), suite, floor):
            sys.stdout.write(f"NOTICE: {line}\n")
        return
    parser = argparse.ArgumentParser()
    parser.add_argument("--event", required=True)
    for option in ("--base", "--head", "--labels"):
        parser.add_argument(option, default="")
    parser.add_argument("--files-from", type=Path, required=True)
    parser.add_argument("--output-json", type=Path, required=True)
    for option in ("--github-output", "--summary"):
        parser.add_argument(option, type=Path)
    parser.add_argument("--force-full", action="store_true")
    parser.add_argument("--draft", choices=("true", "false"), default="false")
    parser.add_argument("--verified-sync", action="store_true")
    parser.add_argument("--extra-scopes", default="")
    parser.add_argument("--lower-bound-paths", default="")
    args = parser.parse_args()
    try:
        plan = add_scopes(
            classify(
                args.event,
                args.base,
                args.head,
                set(filter(None, args.labels.split(","))),
                read_paths(args.files_from),
                force_full=args.force_full,
                draft=args.draft == "true",
                verified_sync=args.verified_sync,
                lower_bound_paths=tuple(
                    filter(None, args.lower_bound_paths.split(","))
                ),
            ),
            set(filter(None, args.extra_scopes.split(","))),
        )
    except ValueError as error:
        parser.error(str(error))
    args.output_json.write_text(
        json.dumps(asdict(plan), indent=2) + "\n", encoding="utf-8"
    )
    if args.github_output:
        write_outputs(args.github_output, plan)
    if args.summary:
        with args.summary.open("a", encoding="utf-8") as summary:
            summary.write(render_summary(plan))


if __name__ == "__main__":
    # Issue #1407: stop on native Windows before any Git or GitHub call.
    if sys.platform == "win32":
        raise SystemExit("ERROR: Native Windows: unsupported. Run in WSL2.")
    main()
