#!/usr/bin/env python3
"""Validate one Milestone lifecycle Issue and synchronize GitHub state."""

from __future__ import annotations

import argparse
import hashlib
import importlib
import importlib.util
import json
import re
import shutil
import subprocess
import sys
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

# Shared next step of raised messages (#1253).
GH_RETRY = "Run 'gh auth status' and rerun"


def _load_sibling(name: str) -> ModuleType:
    """Load one script module that sits beside this file."""
    path = Path(__file__).resolve().with_name(f"{name}.py")
    cached = sys.modules.get(name)
    cached_file = getattr(cached, "__file__", None)
    if (
        cached is not None
        and cached_file
        and Path(cached_file).resolve() == path
    ):
        return cached
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ModuleNotFoundError(
            f"Sibling module {path}: unavailable. Run 'csarc update'."
        )
    module = importlib.util.module_from_spec(spec)
    # Register a first load so nested imports share it; a same-named module
    # from another directory keeps its registration.
    if cached is None:
        sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        if sys.modules.get(name) is module:
            del sys.modules[name]
        raise
    return module


class SiblingModule:
    """Import one sibling script module only when a command first uses it."""

    def __init__(self, name: str) -> None:
        """Remember the sibling module name without importing it."""
        object.__setattr__(self, "_sibling_name", name)
        object.__setattr__(self, "_sibling_module", None)

    def _sibling(self) -> ModuleType:
        module = object.__getattribute__(self, "_sibling_module")
        if module is None:
            name = object.__getattribute__(self, "_sibling_name")
            if __package__ in {None, ""}:
                module = _load_sibling(name)
            else:
                module = importlib.import_module(f"{__package__}.{name}")
            object.__setattr__(self, "_sibling_module", module)
        return module

    @property
    def __dict__(self) -> dict[str, Any]:  # type: ignore[override]
        """Return the loaded module namespace, so restores reach it (#1408)."""
        return vars(self._sibling())

    def __getattr__(self, attribute: str) -> object:
        """Load the sibling on first use and read one attribute."""
        return getattr(self._sibling(), attribute)

    def __setattr__(self, attribute: str, value: object) -> None:
        """Write one attribute on the loaded sibling module."""
        setattr(self._sibling(), attribute, value)

    def __delattr__(self, attribute: str) -> None:
        """Delete one attribute from the loaded sibling module."""
        delattr(self._sibling(), attribute)


# Issue-body helpers such as gh-issue-edit import this module; the branch and
# release siblings load only when a Milestone command first needs them.
stale_branch_detection: Any = SiblingModule("stale_branch_detection")
release_level: Any = SiblingModule("release_level")
csarc_config: Any = SiblingModule("csarc_config")


# Hosted-only code; local renders omit it (#1177).
hosted_gates: Any = SiblingModule("sync_milestone_state_hosted")
_HOSTED_HALF = Path(__file__).with_name("sync_milestone_state_hosted.py")


def _hosted_only(name: str) -> Callable[..., Decision]:
    """Forward one call to the hosted sibling, sharing these globals."""

    def forward(*args: object, **kwargs: object) -> Decision:
        try:
            shared = vars(hosted_gates._sibling())
        except (FileNotFoundError, ModuleNotFoundError) as error:
            raise SystemExit(
                f"ERROR: {name}: needs verification_mode: hosted. Set it."
            ) from error
        for key, value in globals().items():
            shared.setdefault(key, value)
        return shared[name](*args, **kwargs)

    return forward


check_merge_group = _hosted_only("check_merge_group")
check_pr = _hosted_only("check_pr")
check_scope = _hosted_only("check_scope")
reconcile = _hosted_only("reconcile")

# Issue #1694: start approval is retired; the check keeps its name so
# existing Rulesets still find it, and it now validates only the
# Milestone lifecycle contract.
CHECK_NAME = "Milestone approval"
TRACKER_SECTIONS = (
    "Proposal",
    "Completion evidence",
    "Early termination",
    "Promotion",
)
WORK_KIND_LABELS = {"bug", "documentation", "enhancement"}
# A work Issue self-declares scope expansion with this literal body line.
# Its own presence (not its wording) is the whole signal -- see
# `has_scope_sentinel()`.
SCOPE_SENTINEL = "Tracker scope: expanded"
# The tracker's auto-regenerated closure-verification section. Deliberately
# not part of TRACKER_SECTIONS: it cannot exist before the first
# `regenerate-reconciliation` run, so requiring it at tracker-creation time
# would make a tracker permanently uncreatable.
RECONCILIATION_HEADING = "Reconciliation"
# A work Issue closed as not planned was cancelled or superseded, not
# delivered; it is shown as such and does not block a completed closure.
NOT_PLANNED_STATUS = "Not planned"
# Strict per-Issue delivery evidence took effect with #816 (merge commit
# 057b83e35a). Work Issues closed before then are historical records: they
# are labelled as such instead of being judged retroactively (#1012).
STRICT_DELIVERY_CUTOFF = "2026-09-19T19:06:52Z"
HISTORICAL_STATUS = "Closed before #816"
SETTLED_STATUSES = {"Delivered", NOT_PLANNED_STATUS, HISTORICAL_STATUS}
_FINGERPRINT_COMMENT = re.compile(
    r"<!--\s*reconciliation-fingerprint:\s*([0-9a-f]+)\s*-->"
)
_CLOSING_KEYWORD = re.compile(
    r"(?<!\w)(?:Closes|Fixes|Resolves)[ \t]+#(\d+)(?!\w)", re.IGNORECASE
)
_TRACKING_KEYWORD = re.compile(r"(?<!\w)Refs[ \t]+#(\d+)(?!\w)", re.IGNORECASE)
_PROMOTION_BRANCH = re.compile(r"^promote/m([1-9][0-9]*)-[a-z0-9][a-z0-9-]*$")


@dataclass(frozen=True)
class Decision:
    """One fail-closed lifecycle decision."""

    allowed: bool
    summary: str
    pending: bool = False


def run_gh(arguments: list[str]) -> str:
    """Run GitHub CLI without a shell."""
    executable = shutil.which("gh")
    if executable is None:
        raise RuntimeError("GitHub CLI: 'gh' not found. Install it.")
    result = subprocess.run(  # noqa: S603
        [executable, *arguments],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return result.stdout.strip()


def _pages(raw: str) -> list[dict[str, Any]]:
    """Flatten a paginated GitHub REST response."""
    value = json.loads(raw)
    if not isinstance(value, list):
        raise RuntimeError(f"GitHub collection: invalid. {GH_RETRY}.")
    if value and isinstance(value[0], list):
        value = [item for page in value for item in page]
    if not all(isinstance(item, dict) for item in value):
        raise RuntimeError(f"GitHub collection item: invalid. {GH_RETRY}.")
    return value


def _api_pages(path: str) -> list[dict[str, Any]]:
    """Read and flatten one paginated GitHub REST collection."""
    return _pages(run_gh(["api", "--paginate", "--slurp", path]))


def _section_match(body: str, heading: str) -> re.Match[str] | None:
    """Find a tracker section under an H2 or H3 heading (#1160)."""
    for level in (2, 3):
        match = re.search(
            rf"(?ms)^({'#' * level} {re.escape(heading)}\s*$\n)"
            rf"(.*?)(?=^#{{1,{level}}} |\Z)",
            body,
        )
        if match is not None:
            return match
    return None


def _section(body: str, heading: str) -> str | None:
    """Return one tracker section body (see `_section_match`)."""
    match = _section_match(body, heading)
    return None if match is None else match.group(2).strip()


def _meaningful(text: str | None) -> bool:
    """Reject an absent, empty, or comment-only section."""
    if text is None:
        return False
    without_comments = re.sub(r"(?s)<!--.*?-->", "", text)
    return bool(without_comments.strip())


def _replace_section(body: str, heading: str, content: str) -> str:
    """Replace one section's content at its own level, or append an H2."""
    match = _section_match(body, heading)
    level = "##" if match is None else match.group(1).split(" ", 1)[0]
    block = f"{level} {heading}\n\n{content.strip()}\n\n"
    if match is not None:
        return body[: match.start()] + block + body[match.end() :]
    return body.rstrip("\n") + "\n\n" + block


def _remove_section(body: str, heading: str) -> str:
    """Return body with one whole section (heading included) removed."""
    match = _section_match(body, heading)
    if match is not None:
        body = body[: match.start()] + body[match.end() :]
    return body.rstrip("\n") + "\n"


def _fingerprint(text: str) -> str:
    """Return one short, stable content fingerprint."""
    return hashlib.sha256(text.strip().encode("utf-8")).hexdigest()[:16]


def acceptance_decision(description: str) -> Decision:
    """Validate the Milestone description Acceptance criteria (#1739)."""
    section = _section(description, "Acceptance criteria") or ""
    marks = re.findall(r"(?m)^- \[([ xX])\] (.*)$", section)
    unchecked = [text.strip() for mark, text in marks if mark == " "]
    if marks and not unchecked:
        return Decision(True, "Milestone acceptance criteria complete")
    return Decision(
        False,
        "Milestone Acceptance criteria: unchecked or missing: "
        + ("; ".join(unchecked) or "every checkbox")
        + ". Check them in the Milestone description",
    )


def checklist_complete(body: str) -> bool:
    """Return whether a body contains checkboxes and all are checked."""
    checkboxes = re.findall(r"(?m)^- \[([ xX])\] ", body)
    return bool(checkboxes) and all(mark.lower() == "x" for mark in checkboxes)


def has_scope_sentinel(body: str) -> bool:
    """Return whether one work Issue has self-declared a scope expansion."""
    return re.search(rf"(?m)^{re.escape(SCOPE_SENTINEL)}\s*$", body) is not None


def promotion_complete(body: str) -> bool:
    """Return whether every checkbox in the tracker Promotion section is set."""
    section = _section(body, "Promotion")
    return section is not None and checklist_complete(section)


def promotion_decision(body: str) -> Decision:
    """Validate that a tracker's Promotion section is ready to close."""
    if _section(body, "Promotion") is None:
        return Decision(False, "The lifecycle Issue needs a Promotion section")
    if not promotion_complete(body):
        return Decision(
            False, "Complete every Promotion readiness checkbox first"
        )
    return Decision(True, "Promotion checklist complete")


def promotion_readiness(body: str, description: str) -> Decision:
    """Validate both checklists a promotion needs before merge (#1739)."""
    promotion = promotion_decision(body)
    return acceptance_decision(description) if promotion.allowed else promotion


def append_completion_evidence(body: str, evidence_url: str) -> str:
    """Append one delivery evidence URL into the Completion evidence section."""
    match = _section_match(body, "Completion evidence")
    if match is None:
        raise RuntimeError(
            "Lifecycle Issue: no Completion evidence section. Add it."
        )
    heading = match.group(1)
    kept = re.sub(r"(?s)<!--.*?-->", "", match.group(2)).strip()
    if evidence_url in kept:
        return body
    lines = [line for line in kept.splitlines() if line.strip()]
    lines.append(evidence_url)
    new_section = heading + "\n".join(lines) + "\n\n"
    return body[: match.start()] + new_section + body[match.end() :]


def load_snapshot(repo: str, number: int) -> dict[str, Any]:
    """Read one current Milestone and its Issues and pull requests."""
    milestone = json.loads(run_gh(["api", f"repos/{repo}/milestones/{number}"]))
    issues = _api_pages(
        f"repos/{repo}/issues?milestone={number}&state=all&per_page=100"
    )
    return {"repo": repo, "milestone": milestone, "issues": issues}


def tracker(snapshot: dict[str, Any]) -> dict[str, Any] | None:
    """Return the unique exact-title lifecycle Issue, if present."""
    milestone = snapshot["milestone"]
    expected = f"Milestone {milestone['number']}: {milestone['title']}"
    matches = [
        issue
        for issue in snapshot["issues"]
        if issue.get("title") == expected and "pull_request" not in issue
    ]
    return matches[0] if len(matches) == 1 else None


def _milestone_errors(milestone: dict[str, Any]) -> list[str]:
    """Validate Milestone fields that are independent of the tracker."""
    if not milestone.get("due_on"):
        return ["The Milestone must have a real due date"]
    return []


def _parent_membership_errors(
    issues: list[dict[str, Any]], milestone_number: int
) -> list[str]:
    """Require native parent Issues to share their sub-issue Milestone."""
    members = {
        issue.get("number")
        for issue in issues
        if "pull_request" not in issue and isinstance(issue.get("number"), int)
    }
    missing: dict[int, list[int]] = {}
    for issue in issues:
        if "pull_request" in issue or issue.get("parent_issue_url") is None:
            continue
        parent_url = issue.get("parent_issue_url")
        match = (
            re.search(r"/issues/([1-9][0-9]*)$", parent_url)
            if isinstance(parent_url, str)
            else None
        )
        if match is None:
            return ["GitHub returned invalid parent Issue data"]
        parent = int(match.group(1))
        child = issue.get("number")
        if parent not in members and isinstance(child, int):
            missing.setdefault(parent, []).append(child)
    return [
        f"Parent Issue #{parent} must share Milestone {milestone_number} "
        f"with sub-issue(s) {', '.join(f'#{child}' for child in children)}"
        for parent, children in sorted(missing.items())
    ]


def _tracker_classification_errors(item: dict[str, Any]) -> list[str]:
    """Validate native Feature type or the portable label fallback."""
    labels = {
        str(label.get("name") or "").casefold()
        for label in item.get("labels", [])
        if isinstance(label, dict)
    }
    issue_type = item.get("type")
    if issue_type is None:
        if "enhancement" in labels:
            return []
        return [
            "The lifecycle Issue must use the enhancement label when "
            "native Issue Types are unavailable"
        ]
    if not isinstance(issue_type, dict) or not isinstance(
        issue_type.get("name"), str
    ):
        return ["GitHub returned invalid lifecycle Issue type data"]

    errors = []
    if issue_type["name"] != "Feature":
        errors.append("The lifecycle Issue must use the Feature type")
    if labels & WORK_KIND_LABELS:
        errors.append(
            "The lifecycle Issue must not repeat its native Type with a "
            "work-kind label"
        )
    return errors


IGNORED_CHECKPOINTS = (
    "WARNING: Checkpoints section: ignored because prerelease is off, so "
    "every dev/m* work PR merges without a version. Set 'prerelease: "
    "checkpoint' to use it, or delete it after the promotion.\n"
)


def prerelease_mode() -> str:
    """Return the configured prerelease mode; unset means `off` (#1918)."""
    try:
        config = csarc_config.load_config()
    except (csarc_config.SettingsError, OSError):
        return "off"
    return str(config.get("prerelease") or "off")


def _checkpoint_errors(
    body: str, issues: list[dict[str, Any]], milestone_number: int
) -> list[str]:
    """Validate beta checkpoints only with `prerelease: checkpoint`."""
    ignored = prerelease_mode() != "checkpoint"
    try:
        roles = release_level.declared_checkpoints(body)
    except ValueError as error:
        if ignored:
            sys.stderr.write(IGNORED_CHECKPOINTS)
            return []
        return [str(error)]
    if roles is None:
        return []
    if ignored:
        sys.stderr.write(IGNORED_CHECKPOINTS)
        return []
    members = {
        item.get("number")
        for item in issues
        if item.get("pull_request") is None
        and (item.get("milestone") or {}).get("number") == milestone_number
    }
    return [
        f"Checkpoint Issue #{number} is not a work Issue in this Milestone"
        for number in sorted(roles)
        if number not in members
    ]


def tracker_errors(snapshot: dict[str, Any]) -> list[str]:
    """Validate the lifecycle Issue identity and stable body contract."""
    milestone = snapshot.get("milestone")
    if not isinstance(milestone, dict):
        return ["GitHub returned invalid Milestone data"]
    number = milestone.get("number")
    title = milestone.get("title")
    description = milestone.get("description")
    if not isinstance(number, int) or not isinstance(title, str):
        return ["GitHub returned invalid Milestone identity"]
    errors = _milestone_errors(milestone)
    errors.extend(_parent_membership_errors(snapshot["issues"], number))
    item = tracker(snapshot)
    if item is None:
        errors.append(
            f"Create exactly one Issue titled: Milestone {number}: {title}"
        )
        return errors
    errors.extend(_tracker_classification_errors(item))
    body = item.get("body")
    if not isinstance(body, str):
        errors.append("The lifecycle Issue body is missing")
    else:
        if not _meaningful(_section(body, "Proposal")):
            errors.append(
                "The lifecycle Issue needs a non-empty Proposal section"
            )
        for heading in TRACKER_SECTIONS[1:]:
            if _section(body, heading) is None:
                errors.append(f"The lifecycle Issue needs a {heading} section")
        errors.extend(_checkpoint_errors(body, snapshot["issues"], number))
    if (
        not isinstance(description, str)
        or re.search(
            rf"(?mi)^Lifecycle Issue:\s*#{item['number']}\s*$", description
        )
        is None
    ):
        errors.append(
            f"The Milestone description must contain `Lifecycle Issue: "
            f"#{item['number']}`"
        )
    return errors


def lifecycle_decision(
    snapshot: dict[str, Any], *, require_open: bool = True
) -> Decision:
    """Validate the Milestone lifecycle contract; no approval (#1694)."""
    errors = tracker_errors(snapshot)
    item = tracker(snapshot)
    if errors or item is None:
        return Decision(False, "; ".join(errors))
    if require_open and item.get("state") != "open":
        return Decision(
            False, "The lifecycle Issue must remain open while work runs"
        )
    return Decision(True, "Milestone lifecycle is valid")


def load_issue_snapshot(repo: str, number: int) -> dict[str, Any]:
    """Read one work Issue for scope-sentinel evaluation."""
    issue = json.loads(run_gh(["api", f"repos/{repo}/issues/{number}"]))
    return {"repo": repo, "issue": issue}


def scope_decision(snapshot: dict[str, Any]) -> Decision:
    """Report a work Issue's scope-expansion marker; it needs no approval."""
    issue = snapshot.get("issue")
    if not isinstance(issue, dict):
        return Decision(False, "GitHub returned invalid Issue data")
    body = issue.get("body")
    if isinstance(body, str) and has_scope_sentinel(body):
        return Decision(
            True, "Scope expansion declared; start approval is retired"
        )
    return Decision(True, "In scope")


def _linked_work_items(
    snapshot: dict[str, Any], tracker_number: int
) -> list[dict[str, Any]]:
    """Return every non-tracker Issue (not a pull request) in this Milestone."""
    return [
        issue
        for issue in snapshot["issues"]
        if issue.get("number") != tracker_number and "pull_request" not in issue
    ]


def _merged_at(pull_issue: dict[str, Any]) -> str | None:
    """Return one pull request's merge timestamp, if it has merged."""
    pull_request = pull_issue.get("pull_request")
    if not isinstance(pull_request, dict):
        return None
    merged_at = pull_request.get("merged_at")
    return merged_at if isinstance(merged_at, str) else None


def _closing_pull_requests(
    snapshot: dict[str, Any],
) -> dict[int, list[dict[str, Any]]]:
    """Map each Issue number to the pull requests that declare closing it."""
    mapping: dict[int, list[dict[str, Any]]] = {}
    for issue in snapshot["issues"]:
        if "pull_request" not in issue:
            continue
        body = issue.get("body")
        if not isinstance(body, str):
            continue
        for match in _CLOSING_KEYWORD.finditer(body):
            mapping.setdefault(int(match.group(1)), []).append(issue)
    return mapping


def _delivery_row(
    issue: dict[str, Any],
    pulls: list[dict[str, Any]],
    status: str,
    children: list[int],
) -> tuple[str, str]:
    """Return one reconciliation table row and its delivery status."""
    number = issue.get("number")
    title = str(issue.get("title", "")).replace("|", "\\|")
    state = issue.get("state", "unknown")
    # #1335: an Issue reopened and finished later cites its last merged PR.
    merged_pulls = sorted(
        (pull for pull in pulls if _merged_at(pull)),
        key=lambda pull: str(_merged_at(pull)),
    )
    chosen = merged_pulls[-1] if merged_pulls else (pulls[0] if pulls else None)
    pr_cell = f"#{chosen['number']}" if chosen else "(none found)"
    merged = chosen is not None and _merged_at(chosen) is not None
    if children and not pulls:
        pr_cell = "sub-issues " + ", ".join(f"#{child}" for child in children)
    row = (
        f"| #{number} {title} | {state} | {pr_cell} | "
        f"{'yes' if merged else 'no'} | {status} |"
    )
    return row, status


def _parent_number(issue: dict[str, Any]) -> int | None:
    match = re.search(
        r"/issues/([0-9]+)$", str(issue.get("parent_issue_url") or "")
    )
    return int(match.group(1)) if match else None


def _parent_status(issue: dict[str, Any], sub_statuses: list[str]) -> str:
    """Return a parent Issue's status from its sub-issues and checklist."""
    if issue.get("state") != "closed":
        return "Pending"
    if issue.get("state_reason") == "not_planned":
        return NOT_PLANNED_STATUS
    if any(status not in SETTLED_STATUSES for status in sub_statuses):
        return "Sub-issues not settled"
    if not checklist_complete(str(issue.get("body") or "")):
        return "Acceptance incomplete or missing"
    return "Delivered"


def _delivery_statuses(
    snapshot: dict[str, Any], tracker_number: int
) -> tuple[dict[int, str], dict[int, list[int]]]:
    """Return every linked Issue's delivery status and its sub-issues."""
    items = {
        int(issue["number"]): issue
        for issue in _linked_work_items(snapshot, tracker_number)
        if type(issue.get("number")) is int
    }
    children: dict[int, list[int]] = {}
    for number, issue in items.items():
        parent = _parent_number(issue)
        if parent in items:
            children.setdefault(parent, []).append(number)
    closing = _closing_pull_requests(snapshot)
    statuses: dict[int, str] = {}

    def status_of(number: int, seen: frozenset[int]) -> str:
        if number in statuses:
            return statuses[number]
        issue = items[number]
        pulls = closing.get(number, [])
        kids = sorted(children.get(number, []))
        if not kids or pulls or number in seen:
            result = _delivery_status(issue, pulls)
        else:
            result = _parent_status(
                issue, [status_of(kid, seen | {number}) for kid in kids]
            )
        statuses[number] = result
        return result

    for number in items:
        status_of(number, frozenset())
    return statuses, {parent: sorted(kids) for parent, kids in children.items()}


def _delivery_status(issue: dict[str, Any], pulls: list[dict[str, Any]]) -> str:
    """Return the shared delivery decision for one Milestone work Issue."""
    if issue.get("state") != "closed":
        return "Pending"
    if issue.get("state_reason") == "not_planned":
        return NOT_PLANNED_STATUS
    body = issue.get("body")
    if not any(_merged_at(pull) for pull in pulls):
        status = "Closed without a merged PR"
    elif not isinstance(body, str) or not checklist_complete(body):
        status = "Acceptance incomplete or missing"
    else:
        return "Delivered"
    closed_at = issue.get("closed_at")
    if isinstance(closed_at, str) and closed_at < STRICT_DELIVERY_CUTOFF:
        return HISTORICAL_STATUS
    return status


def reconciliation_status(body: str) -> Decision:
    """Return whether the tracker's Reconciliation section is fresh."""
    section = _section(body, RECONCILIATION_HEADING)
    if not isinstance(section, str) or not _meaningful(section):
        return Decision(False, "Reconciliation section is missing")
    match = _FINGERPRINT_COMMENT.search(section)
    if match is None:
        return Decision(False, "Reconciliation section has no fingerprint")
    rest = _remove_section(body, RECONCILIATION_HEADING)
    if match.group(1) != _fingerprint(rest):
        return Decision(
            False, "Reconciliation: stale, regenerate before closing"
        )
    return Decision(True, "Reconciliation is fresh")


def regenerate_reconciliation(snapshot: dict[str, Any]) -> str:
    """Return the tracker body with a freshly rebuilt Reconciliation section."""
    item = tracker(snapshot)
    if item is None:
        raise RuntimeError("Lifecycle Issue: none or several found. Keep one.")
    body = item.get("body")
    if not isinstance(body, str):
        raise RuntimeError("Lifecycle Issue: body missing. Write it.")
    base = _remove_section(body, RECONCILIATION_HEADING)
    fingerprint = _fingerprint(base)
    items = sorted(
        _linked_work_items(snapshot, item["number"]),
        key=lambda issue: issue.get("number", 0),
    )
    closing = _closing_pull_requests(snapshot)
    statuses, children = _delivery_statuses(snapshot, item["number"])
    lines = [
        f"<!-- reconciliation-fingerprint: {fingerprint} -->",
        (
            "Auto-regenerated from live Milestone state. Re-run "
            "`regenerate-reconciliation` after editing this Issue and "
            "before closing it as completed -- editing any other section "
            "marks this one stale."
        ),
        "",
        "| Work Issue | State | Delivering PR | Merged | Status |",
        "| --- | --- | --- | --- | --- |",
    ]
    delivered = 0
    for issue in items:
        number = int(issue["number"])
        row, status = _delivery_row(
            issue,
            closing.get(number, []),
            statuses[number],
            children.get(number, []),
        )
        lines.append(row)
        if status == "Delivered":
            delivered += 1
    if not items:
        lines.append("| _(no linked work Issues found)_ | | | | |")
    lines.append("")
    lines.append(f"_{len(items)} linked work Issue(s); {delivered} delivered._")
    return _replace_section(base, RECONCILIATION_HEADING, "\n".join(lines))


def record_reconciliation(repo: str, milestone_number: int) -> Decision:
    """Regenerate and persist the tracker's Reconciliation section."""
    snapshot = load_snapshot(repo, milestone_number)
    item = tracker(snapshot)
    if item is None:
        return Decision(False, "; ".join(tracker_errors(snapshot)))
    try:
        new_body = regenerate_reconciliation(snapshot)
    except RuntimeError as error:
        return Decision(False, str(error))
    if new_body != item.get("body"):
        run_gh(
            [
                "issue",
                "edit",
                str(item["number"]),
                "--repo",
                repo,
                "--body",
                new_body,
            ]
        )
    return Decision(True, f"Recorded reconciliation on #{item['number']}")


def _completed_closure(
    snapshot: dict[str, Any], tracker_number: int, body: str
) -> Decision:
    """Validate the completed-closure evidence chain for one tracker."""
    statuses, _ = _delivery_statuses(snapshot, tracker_number)
    undelivered = []
    for issue in _linked_work_items(snapshot, tracker_number):
        status = statuses.get(int(issue["number"]), "Pending")
        if status not in SETTLED_STATUSES:
            undelivered.append(f"#{issue['number']} ({status})")
    if undelivered:
        return Decision(
            False, f"Non-delivered work Issues: {', '.join(undelivered)}"
        )
    acceptance = acceptance_decision(
        snapshot["milestone"].get("description") or ""
    )
    if not acceptance.allowed:
        return acceptance
    if not promotion_complete(body):
        return Decision(False, "Complete every Promotion readiness checkbox")
    evidence = _section(body, "Completion evidence")
    if (
        not isinstance(evidence, str)
        or not _meaningful(evidence)
        or "https://github.com/" not in evidence
    ):
        return Decision(
            False, "Completed closure needs a GitHub delivery evidence URL"
        )
    reconciliation = reconciliation_status(body)
    if not reconciliation.allowed:
        return reconciliation
    return Decision(True, "Completed with delivery evidence")


def closure_decision(snapshot: dict[str, Any]) -> Decision:
    """Validate completed and not-planned lifecycle closure paths."""
    errors = tracker_errors(snapshot)
    item = tracker(snapshot)
    if errors or item is None:
        return Decision(False, "; ".join(errors))
    if item.get("state") != "closed":
        return Decision(False, "The lifecycle Issue is still open")
    body = item.get("body", "")
    reason = item.get("state_reason")
    if reason == "completed":
        return _completed_closure(snapshot, item["number"], body)
    if reason == "not_planned":
        open_items = [
            issue
            for issue in snapshot["issues"]
            if issue.get("number") != item.get("number")
            and issue.get("state") == "open"
        ]
        if open_items:
            numbers = ", ".join(f"#{issue['number']}" for issue in open_items)
            return Decision(
                False, f"Move or close unfinished items first: {numbers}"
            )
        if not _meaningful(_section(body, "Early termination")):
            return Decision(False, "Not-planned closure needs an explanation")
        return Decision(True, "Stopped early with all unfinished work disposed")
    return Decision(False, "Use the completed or not planned close reason")


def _set_milestone_state(repo: str, number: int, state: str) -> None:
    """Set one Milestone state."""
    run_gh(
        [
            "api",
            "--method",
            "PATCH",
            f"repos/{repo}/milestones/{number}",
            "--raw-field",
            f"state={state}",
        ]
    )


def close_milestone(repo: str, number: int) -> Decision:
    """Close a released Milestone with the operator's own login (#1739)."""
    try:
        _set_milestone_state(repo, number, "closed")
    except (RuntimeError, subprocess.CalledProcessError):
        return Decision(
            False,
            f"Milestone {number}: still open after its tracker closed. "
            f"Run 'gh api --method PATCH repos/{repo}/milestones/{number}"
            " -f state=closed'",
        )
    return Decision(True, "")


def release_ownership() -> str | None:
    """Return the saved release_ownership, or None without a config (#1907)."""
    script = Path(__file__).resolve()
    root = script.parents[2 if script.parent.parent.name == ".csarc" else 1]
    path = root / ".csarc/config.yml"
    if not path.is_file():
        return None
    config = csarc_config.load_config(path)
    return str(csarc_config.resolve_release_ownership(config, path))


def close_command(repo: str, number: int) -> str:
    """Return the close-milestone command for this layout (#1907)."""
    script = Path(__file__).resolve()
    generated = script.parent.parent.name == ".csarc"
    folder = ".csarc/scripts" if generated else "scripts"
    return (
        f"python3 {folder}/sync_milestone_state.py close-milestone "
        f"--repo {repo} --milestone {number}"
    )


def close_promoted_milestone(repo: str, number: int) -> Decision:
    """Close a promoted Milestone that is not csarc-owned (#1907)."""
    if release_ownership() == "csarc-owned":
        return Decision(
            False,
            f"Milestone {number}: release_ownership is csarc-owned, so "
            "'complete-release' closes it after the release. Run that.",
        )
    snapshot = load_snapshot(repo, number)
    if snapshot["milestone"].get("state") == "closed":
        return Decision(True, f"Milestone {number}: already closed.")
    decision = closure_decision(snapshot)
    if not decision.allowed:
        return Decision(
            False,
            f"Milestone {number}: still open ({decision.summary}). Fix "
            f"that, then run '{close_command(repo, number)}'.",
        )
    closed = close_milestone(repo, number)
    if not closed.allowed:
        return closed
    return Decision(True, f"Closed Milestone {number}.")


def _promotion_pulls(repo: str, main_sha: str) -> list[dict[str, Any]]:
    """Return the merged Milestone promotions whose merge is `main_sha`."""
    pulls = _api_pages(f"repos/{repo}/commits/{main_sha}/pulls?per_page=100")
    promotions = []
    for pull in pulls:
        base = pull.get("base")
        head = pull.get("head")
        head_ref = head.get("ref") if isinstance(head, dict) else None
        if (
            isinstance(base, dict)
            and base.get("ref") == "main"
            and isinstance(head_ref, str)
            and _PROMOTION_BRANCH.fullmatch(head_ref)
            and pull.get("merge_commit_sha") == main_sha
            and isinstance(pull.get("merged_at"), str)
        ):
            promotions.append(pull)
    return promotions


def complete_release(  # noqa: C901
    repo: str,
    main_sha: str,
    evidence_url: str,
    *,
    outcome: str,
) -> Decision:
    """Close one Milestone only after its promotion release has succeeded."""
    evidence_paths = {"published": "releases/tag", "no-release": "actions/runs"}
    if outcome not in evidence_paths:
        return Decision(False, f"Unknown release outcome: {outcome}")
    expected_prefix = f"https://github.com/{repo}/{evidence_paths[outcome]}/"
    if not evidence_url.startswith(expected_prefix):
        return Decision(False, "Release completion evidence URL is invalid")

    promotions = _promotion_pulls(repo, main_sha)
    if not promotions:
        return Decision(True, "This main commit is not a Milestone promotion")
    if len(promotions) != 1:
        return Decision(False, "Main commit has no unique Milestone promotion")

    pull = promotions[0]
    head_ref = str(pull["head"]["ref"])
    branch_match = _PROMOTION_BRANCH.fullmatch(head_ref)
    milestone = pull.get("milestone")
    milestone_number = (
        milestone.get("number") if isinstance(milestone, dict) else None
    )
    if (
        branch_match is None
        or not isinstance(milestone_number, int)
        or milestone_number != int(branch_match.group(1))
    ):
        return Decision(False, "Promotion branch and Milestone differ")
    # Issue #1907: other owners close the tracker at merge, not here.
    ownership = release_ownership()
    if ownership not in {None, "csarc-owned"}:
        return Decision(
            False,
            f"complete-release: release_ownership is {ownership}, and only "
            "csarc-owned releases close a Milestone here. Its promotion PR "
            "closes the tracker with 'Closes #<tracker>'; then run "
            f"'{close_command(repo, milestone_number)}'.",
        )
    body = pull.get("body")
    if not isinstance(body, str) or _CLOSING_KEYWORD.search(body):
        return Decision(
            False,
            "Milestone promotion must keep its tracker open until release: "
            "the PR body is missing or has a closing keyword. Use "
            "'Refs #<tracker>' instead of 'Closes', 'Fixes', or 'Resolves'; "
            "'complete-release' closes the tracker after the release.",
        )
    trackers = {
        int(match.group(1)) for match in _TRACKING_KEYWORD.finditer(body)
    }
    if len(trackers) != 1:
        return Decision(False, "Milestone promotion needs exactly one Refs #N")
    tracker_number = next(iter(trackers))
    snapshot = load_snapshot(repo, milestone_number)
    issue = tracker(snapshot)
    issue_milestone = None if issue is None else issue.get("milestone")
    if (
        issue is None
        or issue.get("number") != tracker_number
        or not str(issue.get("title") or "").startswith(
            f"Milestone {milestone_number}: "
        )
        or not isinstance(issue_milestone, dict)
        or issue_milestone.get("number") != milestone_number
    ):
        return Decision(
            False, "Promotion does not reference its Milestone tracker"
        )

    promotion_url = f"https://github.com/{repo}/commit/{main_sha}"
    issue_body = issue.get("body")
    if not isinstance(issue_body, str):
        return Decision(False, "The lifecycle Issue body is missing")
    retry_ready = (
        promotion_url in issue_body
        and evidence_url in issue_body
        and reconciliation_status(issue_body).allowed
    )
    # A retried completion already closed the tracker.
    lifecycle = lifecycle_decision(snapshot, require_open=not retry_ready)
    if not lifecycle.allowed:
        return lifecycle

    # Issue #1882: a retry that finds the tracker already closed writes
    # nothing, so its snapshot is still current and is not read again.
    already_closed = (
        issue.get("state") == "closed"
        and issue.get("state_reason") == "completed"
    )
    updated_body = issue_body
    try:
        for url in (promotion_url, evidence_url):
            updated_body = append_completion_evidence(updated_body, url)
        issue["body"] = updated_body
        updated_body = regenerate_reconciliation(snapshot)
    except RuntimeError as error:
        return Decision(False, str(error))
    issue["body"] = updated_body
    issue["state"] = "closed"
    issue["state_reason"] = "completed"
    closure = closure_decision(snapshot)
    if not closure.allowed:
        return closure
    if updated_body != issue_body:
        run_gh(
            [
                "issue",
                "edit",
                str(tracker_number),
                "--repo",
                repo,
                "--body",
                updated_body,
            ]
        )
    written = updated_body != issue_body or not already_closed
    if not already_closed:
        run_gh(
            [
                "api",
                "--method",
                "PATCH",
                f"repos/{repo}/issues/{tracker_number}",
                "--raw-field",
                "state=closed",
                "--raw-field",
                "state_reason=completed",
            ]
        )
    # Issue #1739: self-hosted and local renders omit the hosted reconcile.
    closed = (
        reconcile(
            repo, milestone_number, snapshot=None if written else snapshot
        )
        if _HOSTED_HALF.is_file()
        else close_milestone(repo, milestone_number)
    )
    if not closed.allowed:
        return closed
    # Issue #1876: the closed Milestone's delivery branch goes with it,
    # unless the project waits for production acceptance.
    held = delivery_branch_hold(repo, milestone_number)
    cleanup = (
        held
        if held is not None
        else delete_delivery_branch(
            repo, milestone_number, tracker_number, pull, main_sha, gh=run_gh
        ).summary
    )
    return Decision(
        True,
        f"Completed tracker #{tracker_number} and Milestone "
        f"{milestone_number}. {cleanup}",
    )


# Issue #1876: after complete-release closes a Milestone, it deletes the
# Milestone's delivery branch by compare-and-swap. The branch is deleted
# only when the Milestone is closed, exactly one `dev/m<N>-*` branch exists
# (never `main`), its tip is in the merged `promote/m<N>-*` head, the
# released promotion commit is in `main` (promotions are squashed), and no
# open pull request uses it. Otherwise it is kept and the reason printed.
# The deletion is recorded as a tracker comment, because editing the closed
# tracker body would make its Reconciliation stale. A failed read or push
# keeps the branch and never fails the already published release.

_Runner = Callable[[list[str]], str]
# Any read or push failure keeps the branch instead of failing the release.
_BRANCH_ERRORS = (
    AttributeError,
    KeyError,
    OSError,
    RuntimeError,
    TypeError,
    ValueError,
    subprocess.SubprocessError,
)

_BRANCH_MARKER = "<!-- csarc-delivery-branch-cleanup -->"
# A helper reset first, so only gh's own login answers the push.
_GIT_CREDENTIALS = [
    "-c",
    "credential.helper=",
    "-c",
    "credential.helper=!gh auth git-credential",
]


def _run_command(arguments: list[str]) -> str:
    """Run one command without a shell and return its standard output."""
    result = subprocess.run(  # noqa: S603
        arguments,
        text=True,
        encoding="utf-8",
        capture_output=True,
        check=False,
    )
    if result.returncode:
        detail = (result.stderr or result.stdout).strip().splitlines()
        raise RuntimeError(
            detail[-1] if detail else f"exit {result.returncode}"
        )
    return result.stdout


def _contains(gh: _Runner, repo: str, ancestor: str, tip: str) -> bool:
    """Return whether `ancestor` is reachable from `tip` on GitHub."""
    path = (
        f"repos/{repo}/compare/{ancestor}...{urllib.parse.quote(tip, safe='')}"
    )
    status = json.loads(gh(["api", f"{path}?per_page=1"])).get("status")
    return status in {"identical", "ahead"}


def _delivery_branches(
    gh: _Runner, repo: str, milestone: int
) -> list[tuple[str, str]]:
    """Return every remote `dev/m<N>-*` branch with its tip."""
    shape = re.compile(rf"refs/heads/(dev/m{milestone}-[a-z0-9][a-z0-9-]*)")
    refs = json.loads(
        gh(["api", f"repos/{repo}/git/matching-refs/heads/dev/m{milestone}-"])
    )
    return [
        (match.group(1), str((ref.get("object") or {}).get("sha") or ""))
        for ref in refs
        if (match := shape.fullmatch(str(ref.get("ref") or "")))
    ]


def _branch_blockers(
    gh: _Runner,
    repo: str,
    milestone: int,
    promotion: dict[str, Any],
    main_sha: str,
) -> tuple[str, str, list[str]]:
    """Return the branch, its tip, and failed gates; raise if none is left."""
    state = json.loads(gh(["api", f"repos/{repo}/milestones/{milestone}"]))
    found = _delivery_branches(gh, repo, milestone)
    if not found:
        raise LookupError(milestone)
    if len(found) > 1:
        names = ", ".join(name for name, _ in found)
        return f"dev/m{milestone}-*", "", [f"several branches match ({names})"]
    branch, tip = found[0]
    problems: list[str] = []
    if state.get("state") != "closed":
        problems.append(f"Milestone {milestone} is open")
    if branch == "main" or not re.fullmatch(r"[0-9a-f]{40}", tip):
        problems.append("the branch is not a delivery branch")
        return branch, tip, problems
    head = str((promotion.get("head") or {}).get("sha") or "")
    if not re.fullmatch(r"[0-9a-f]{40}", head) or not _contains(
        gh, repo, tip, head
    ):
        problems.append(
            f"tip {tip[:12]} is not in promotion #{promotion['number']}"
        )
    if not _contains(gh, repo, main_sha, "main"):
        problems.append(f"promotion commit {main_sha[:12]} is not in main")
    owner = repo.split("/")[0]
    for query in (f"base={branch}", f"head={owner}:{branch}"):
        query = urllib.parse.quote(query, safe="=:/")
        if json.loads(gh(["api", f"repos/{repo}/pulls?state=open&{query}"])):
            problems.append(f"an open pull request uses {branch}")
            break
    return branch, tip, problems


def delete_delivery_branch(
    repo: str,
    milestone: int,
    tracker: int,
    promotion: dict[str, Any],
    main_sha: str,
    *,
    gh: _Runner | None = None,
    git: _Runner | None = None,
    acceptance_url: str = "",
) -> Decision:
    """Delete the closed Milestone's delivery branch, or report why not."""
    gh = gh or (lambda arguments: _run_command(["gh", *arguments]))
    git = git or (lambda arguments: _run_command(["git", *arguments]))
    try:
        branch, tip, problems = _branch_blockers(
            gh, repo, milestone, promotion, main_sha
        )
    except LookupError:
        return Decision(
            True,
            f"Delivery branch dev/m{milestone}-*: none left. Nothing to do.",
        )
    except _BRANCH_ERRORS as error:
        return Decision(
            False,
            f"Delivery branch kept: read failed ({error}). "
            "Review it, then delete it by hand.",
        )
    if problems:
        return Decision(
            False,
            f"Delivery branch {branch} kept: {'; '.join(problems)}. "
            "Delete it by hand once these clear.",
        )
    ref = f"refs/heads/{branch}"
    try:
        git(
            [
                *_GIT_CREDENTIALS,
                "push",
                "--porcelain",
                f"--force-with-lease={ref}:{tip}",
                f"https://github.com/{repo}.git",
                f":{ref}",
            ]
        )
    except _BRANCH_ERRORS as error:
        # A push can land although the client reports failure (#1356).
        try:
            landed = not _delivery_branches(gh, repo, milestone)
        except _BRANCH_ERRORS:
            landed = False
        if not landed:
            return Decision(
                False,
                f"Delivery branch {branch} kept: push failed ({error}). "
                "Check the branch, then rerun this step.",
            )
    deleted = f"Delivery branch {branch}: deleted at {tip[:12]}."
    record = (
        f"{_BRANCH_MARKER}\nDelivery branch deleted: `{branch}` at "
        f"`{tip}`, contained in promotion #{promotion['number']} "
        f"(merged as `{main_sha}`) after Milestone {milestone} closed."
    )
    if acceptance_url:
        record += f" Production acceptance: {acceptance_url}"
    try:
        gh(["issue", "comment", str(tracker), "--repo", repo, "--body", record])
    except _BRANCH_ERRORS as error:
        return Decision(
            True,
            f"{deleted} Recording it failed ({error}). "
            f"Comment the deletion on #{tracker} by hand.",
        )
    return Decision(True, deleted)


def delivery_branch_hold(repo: str, milestone: int) -> str | None:
    """Return why complete-release keeps the branch, or None to delete it."""
    try:
        config = csarc_config.load_config()
    except (csarc_config.SettingsError, OSError) as error:
        return f"Delivery branch kept: settings unreadable ({error})."
    if config.get("delivery_branch_cleanup") != "after-production-acceptance":
        return None
    command = (
        f"python3 {Path(__file__).as_posix()} delete-delivery-branch "
        f"--repo {repo} --milestone {milestone} --acceptance-url <URL>"
    )
    return (
        f"Delivery branch dev/m{milestone}-* kept: production acceptance "
        f"comes first. After it is recorded, run '{command}'."
    )


def delete_after_acceptance(
    repo: str, milestone: int, acceptance_url: str
) -> Decision:
    """Delete a closed Milestone's branch once production acceptance exists."""
    if not re.fullmatch(r"https://[^\s]+", acceptance_url):
        return Decision(
            False,
            "Acceptance URL: not an https URL. Pass the acceptance record.",
        )
    item = tracker(load_snapshot(repo, milestone))
    body = item.get("body") if item is not None else None
    if item is None or not isinstance(body, str):
        return Decision(
            False, "Lifecycle Issue: none or several found. Keep one."
        )
    # complete-release records the promotion commit in Completion evidence.
    commits = re.findall(
        rf"https://github\.com/{re.escape(repo)}/commit/([0-9a-f]{{40}})", body
    )
    for main_sha in reversed(commits):
        promotions = _promotion_pulls(repo, main_sha)
        if len(promotions) == 1:
            return delete_delivery_branch(
                repo,
                milestone,
                int(item["number"]),
                promotions[0],
                main_sha,
                gh=run_gh,
                acceptance_url=acceptance_url,
            )
    return Decision(
        False,
        f"Milestone {milestone}: no released promotion in its tracker. "
        "Run this after complete-release.",
    )


def preflight(repo: str, number: int) -> Decision:
    """Validate a Milestone's own metadata before any work is dispatched."""
    snapshot = load_snapshot(repo, number)
    errors = tracker_errors(snapshot)
    hygiene = stale_branch_detection.stale_branch_report(repo)["summary"]
    base = (
        "; ".join(errors) if errors else "Milestone metadata is ready for work"
    )
    return Decision(not errors, f"{base} | {hygiene}")


def main() -> None:
    """Run the PR gate or synchronize one event-selected Milestone."""
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command", required=True)
    gates: tuple[tuple[str, str, dict[str, Any]], ...] = (
        ("check-pr", "--pr", {"type": int}),
        ("check-merge-group", "--head-sha", {}),
    )
    for name, key, options in gates:
        gate = subparsers.add_parser(name)
        gate.add_argument("--repo", required=True)
        gate.add_argument(key, required=True, **options)
        mode = gate.add_mutually_exclusive_group()
        mode.add_argument("--read-only", action="store_true")
        mode.add_argument("--publish-only", action="store_true")
    promotion = subparsers.add_parser("check-promotion")
    promotion.add_argument("--milestone-description", required=True)
    complete = subparsers.add_parser("complete-release")
    complete.add_argument("--repo", required=True)
    complete.add_argument("--main-sha", required=True)
    complete.add_argument("--evidence-url", required=True)
    complete.add_argument(
        "--outcome", choices=("published", "no-release"), required=True
    )
    cleanup = subparsers.add_parser("delete-delivery-branch")
    cleanup.add_argument("--repo", required=True)
    cleanup.add_argument("--milestone", required=True, type=int)
    cleanup.add_argument("--acceptance-url", required=True)
    # Every remaining subcommand takes --repo and one required number.
    for name, key in (
        ("check-scope", "--issue"),
        ("regenerate-reconciliation", "--milestone"),
        ("reconcile", "--milestone"),
        ("preflight", "--milestone"),
        ("close-milestone", "--milestone"),
    ):
        command = subparsers.add_parser(name)
        command.add_argument("--repo", required=True)
        command.add_argument(key, required=True, type=int)
        if name == "reconcile":
            command.add_argument("--event-issue", type=int)
            command.add_argument("--event-action")
    args = parser.parse_args()
    decision = _dispatch(args)
    print(decision.summary)  # noqa: T201
    if not decision.allowed:
        raise SystemExit(1)


def _dispatch(args: argparse.Namespace) -> Decision:
    """Route one parsed subcommand to its handler function."""
    # Subcommands that call one handler with (repo, number).
    numbered: dict[str, tuple[str, str]] = {
        "check-scope": ("check_scope", "issue"),
        "regenerate-reconciliation": ("record_reconciliation", "milestone"),
        "preflight": ("preflight", "milestone"),
        "close-milestone": ("close_promoted_milestone", "milestone"),
    }
    if args.command in {"check-pr", "check-merge-group"}:
        if args.command == "check-pr":
            gate, subject = check_pr, args.pr
        else:
            gate, subject = check_merge_group, args.head_sha
        decision = gate(args.repo, subject, record_check=not args.read_only)
        return (
            Decision(True, f"Published {CHECK_NAME}: {decision.summary}")
            if args.publish_only
            else decision
        )
    if args.command == "check-promotion":
        return promotion_readiness(sys.stdin.read(), args.milestone_description)
    if args.command == "complete-release":
        return complete_release(
            args.repo,
            args.main_sha,
            args.evidence_url,
            outcome=args.outcome,
        )
    if args.command == "delete-delivery-branch":
        return delete_after_acceptance(
            args.repo, args.milestone, args.acceptance_url
        )
    if args.command in numbered:
        handler, number = numbered[args.command]
        return globals()[handler](args.repo, getattr(args, number))
    return reconcile(
        args.repo,
        args.milestone,
        event_issue=args.event_issue,
        event_action=args.event_action,
    )


if __name__ == "__main__":
    # Issue #1407: stop on native Windows before any Git or GitHub call.
    if sys.platform == "win32":
        raise SystemExit("ERROR: Native Windows: unsupported. Run in WSL2.")
    main()
