"""Hosted-only half of `sync_milestone_state.py`, which lends it its globals."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from sync_milestone_state import (
        CHECK_NAME,
        GH_RETRY,
        Decision,
        _pages,
        _set_milestone_state,
        closure_decision,
        lifecycle_decision,
        load_issue_snapshot,
        load_snapshot,
        run_gh,
        scope_decision,
        tracker,
        tracker_errors,
    )

# Work Issue actions that can change a closed Milestone's delivery facts.
# Every other work Issue event (labels, edits, comments) leaves it alone.
_CLOSED_MILESTONE_ACTIONS = {"milestoned", "demilestoned", "reopened"}


def check_scope(repo: str, number: int) -> Decision:
    """Validate the scope-expansion gate for one work Issue."""
    snapshot = load_issue_snapshot(repo, number)
    return scope_decision(snapshot)


def _set_issue_state(repo: str, number: int, state: str) -> None:
    """Set one Issue state."""
    run_gh(
        [
            "api",
            "--method",
            "PATCH",
            f"repos/{repo}/issues/{number}",
            "--raw-field",
            f"state={state}",
        ]
    )


def _record_check(repo: str, head_sha: str, decision: Decision) -> None:
    """Publish the latest lifecycle decision on one pull-request head."""
    status = "queued" if decision.pending else "completed"
    arguments = [
        "api",
        "--method",
        "POST",
        f"repos/{repo}/check-runs",
        "--raw-field",
        f"name={CHECK_NAME}",
        "--raw-field",
        f"head_sha={head_sha}",
        "--raw-field",
        f"status={status}",
        "--raw-field",
        f"output[title]={CHECK_NAME}",
        "--raw-field",
        f"output[summary]={decision.summary}",
    ]
    if not decision.pending:
        conclusion = "success" if decision.allowed else "failure"
        arguments.extend(["--raw-field", f"conclusion={conclusion}"])
    run_gh(arguments)


def _pull_head(repo: str, number: object) -> tuple[dict[str, Any], str]:
    """Read one pull request and require its exact head SHA."""
    pull = json.loads(run_gh(["api", f"repos/{repo}/pulls/{number}"]))
    head_sha = pull.get("head", {}).get("sha")
    if not isinstance(head_sha, str) or not head_sha:
        raise RuntimeError(f"GitHub pull-request head: invalid. {GH_RETRY}.")
    return pull, head_sha


def refresh_pr_checks(snapshot: dict[str, Any]) -> int:
    """Refresh the lifecycle check for every open PR in this Milestone."""
    decision = lifecycle_decision(snapshot)
    count = 0
    repo = snapshot["repo"]
    for issue in snapshot["issues"]:
        if issue.get("state") != "open" or "pull_request" not in issue:
            continue
        _, head_sha = _pull_head(repo, issue["number"])
        _record_check(repo, head_sha, decision)
        count += 1
    return count


def check_pr(repo: str, number: int, *, record_check: bool = True) -> Decision:
    """Validate the Milestone lifecycle and optionally record its check."""
    pull, head_sha = _pull_head(repo, number)
    decision = _pull_decision(repo, pull)
    if record_check:
        _record_check(repo, head_sha, decision)
    return decision


def _pull_decision(repo: str, pull: dict[str, Any]) -> Decision:
    """Read the lifecycle decision for one pull-request payload."""
    milestone = pull.get("milestone")
    if milestone is None:
        return Decision(True, "This pull request is not part of a Milestone")
    milestone_number = milestone.get("number")
    if not isinstance(milestone_number, int):
        raise RuntimeError(
            f"GitHub pull-request lifecycle data: invalid. {GH_RETRY}."
        )
    return lifecycle_decision(load_snapshot(repo, milestone_number))


def check_merge_group(
    repo: str, head_sha: str, *, record_check: bool = True
) -> Decision:
    """Recheck every pull request represented by one merge-group commit."""
    pulls = _pages(run_gh(["api", f"repos/{repo}/commits/{head_sha}/pulls"]))
    if not pulls:
        decision = Decision(
            False, "No pull request belongs to this merge group"
        )
    else:
        decisions = [_pull_decision(repo, pull) for pull in pulls]
        blocked = [
            decision.summary for decision in decisions if not decision.allowed
        ]
        decision = Decision(
            not blocked,
            "; ".join(blocked)
            if blocked
            else "Every queued Milestone is valid",
            pending=bool(blocked)
            and all(item.pending for item in decisions if not item.allowed),
        )
    if record_check:
        _record_check(repo, head_sha, decision)
    return decision


def _unchanged_lifecycle(
    snapshot: dict[str, Any],
    item: dict[str, Any] | None,
    errors: list[str],
    event_issue: int | None,
    event_action: str | None,
) -> Decision | None:
    """Return a no-op decision when an event cannot change the lifecycle."""
    closed = snapshot["milestone"].get("state") == "closed"
    work_event = event_issue not in {None, 0} and (
        item is None or item.get("number") != event_issue
    )
    if work_event and (
        (closed and event_action not in _CLOSED_MILESTONE_ACTIONS)
        or (
            event_action not in {"milestoned", "demilestoned"}
            and not errors
            and item is not None
        )
    ):
        return Decision(
            True,
            f"Work Issue #{event_issue} does not change Milestone lifecycle",
        )
    open_work = any(
        issue.get("state") == "open"
        and "pull_request" not in issue
        and (item is None or issue.get("number") != item.get("number"))
        for issue in snapshot["issues"]
    )
    if (
        not closed
        or not errors
        or open_work
        or (item is not None and item.get("state") != "closed")
    ):
        return None
    # A finished Milestone that only fails rules adopted after it closed
    # keeps its closure; report the gaps instead of reopening history.
    summary = "; ".join(errors)
    notice = summary.replace("%", "%25").replace("\n", "%0A")
    # message-pattern: allow X1 workflow annotation
    print(f"::notice title=Closed Milestone governance gaps::{notice}")  # noqa: T201
    return Decision(True, f"Closed Milestone keeps its closure: {summary}")


def reconcile(
    repo: str,
    number: int,
    *,
    event_issue: int | None = None,
    event_action: str | None = None,
    snapshot: dict[str, Any] | None = None,
) -> Decision:
    """Synchronize one relevant Milestone event and refresh its PR checks."""
    snapshot = snapshot or load_snapshot(repo, number)
    milestone = snapshot["milestone"]
    item = tracker(snapshot)
    errors = tracker_errors(snapshot)
    skipped = _unchanged_lifecycle(
        snapshot, item, errors, event_issue, event_action
    )
    if skipped is not None:
        return skipped
    if item is None:
        if milestone.get("state") == "closed":
            _set_milestone_state(repo, number, "open")
        decision = Decision(False, "; ".join(errors))
        refresh_pr_checks(snapshot)
        return decision
    if item.get("state") == "open":
        if milestone.get("state") == "closed":
            _set_milestone_state(repo, number, "open")
        decision = lifecycle_decision(snapshot)
        refresh_pr_checks(snapshot)
        return decision
    decision = closure_decision(snapshot)
    if decision.allowed:
        if milestone.get("state") == "open":
            _set_milestone_state(repo, number, "closed")
    else:
        _set_issue_state(repo, item["number"], "open")
        if milestone.get("state") == "closed":
            _set_milestone_state(repo, number, "open")
    refresh_pr_checks(snapshot)
    return decision
