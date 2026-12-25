#!/usr/bin/env python3
"""Validate one trusted GitHub-hosted verification job's execution evidence."""

from __future__ import annotations

import importlib
import json
import re
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    evidence_freshness = importlib.import_module("evidence_freshness")
else:
    evidence_freshness = importlib.import_module(
        f"{__package__}.evidence_freshness"
    )

TIER_RANK = {"docs": 0, "fast": 1, "full": 2}
VALID_SCOPES = {
    "dependency",
    "docs",
    "governance",
    "product",
    "release",
    "shell",
    "source",
    "template",
    "unknown",
    "workflow",
}
REQUIRED_STEPS = (
    "Select trusted verification plan",
    "Bind trusted verification identity",
)
REUSE_STEP_NAME = "Reuse trusted verification"
SYNC_STEP_NAME = "Validate trusted clean sync"
ROUTE_ANNOTATION_TITLE = "Trusted verification route evidence"
# Route claim fragments shared by the execution, reuse, and sync step names.
_SCOPES_TREE = r"scopes=([a-z,-]+) tree=([0-9a-f]{40}) command="
_COMMAND = r"(\./.csarc/scripts/(?:verify-fast|verify-template\.sh|verify))"
_BASE = (
    r"base=([A-Za-z0-9._/-]+) base-sha=([0-9a-f]{40}) "
    r"labels=([0-9a-f]{64}) release=(beta|stable|none)"
)
_SOURCE = (
    r"source-run=([1-9][0-9]*) source-job=([1-9][0-9]*) "
    r"source-check=([1-9][0-9]*)$"
)
EXECUTION_STEP = re.compile(
    r"^Execute trusted verification tier=(docs|fast|full) "
    + _SCOPES_TREE
    + _COMMAND
    + "(?: "
    + _BASE
    + r"(?: executor=(trusted-base))?)?$"
)
# Issue #1086: an execution claim without `executor=trusted-base` ran the
# candidate's own entry point (every run before the trusted executor, and any
# run whose pull request base predates it).
EXECUTOR_TRUSTED = "trusted-base"
EXECUTOR_LEGACY = "candidate-legacy"
REUSE_STEP = re.compile(
    r"^Reuse trusted verification tier=(docs|fast|full) "
    + _SCOPES_TREE
    + _COMMAND
    + " "
    + _BASE
    + " "
    + _SOURCE
)
SYNC_STEP = re.compile(
    r"^Validate trusted clean sync tier=(fast) "
    + _SCOPES_TREE
    + r"(\./.csarc/scripts/verify-fast) "
    + _BASE
    + " main=([0-9a-f]{40}) "
    + _SOURCE
)
TOOLCHAIN_STEP = re.compile(
    r"^Set up (Python 3\.[0-9]+|uv 0\.12\.15|pnpm 11\.22\.0|"
    r"Node\.js 24|Rust 1\.98\.0|Go 1\.27\.1)$"
)
# Step-name prefix -> claim kind and the pattern its full name must match.
CLAIM_KINDS = {
    "Execute trusted": ("execution", EXECUTION_STEP),
    "Reuse trusted": ("reuse", REUSE_STEP),
    "Validate trusted clean sync": ("sync", SYNC_STEP),
}
# Route annotation fields, in the order the step name renders them.
ROUTE_FIELDS = (
    "tier",
    "scopes",
    "tree",
    "command",
    "base",
    "base_sha",
    "labels",
    "release",
)
SOURCE_FIELDS = ("source_run", "source_job", "source_check")


def evidence_error(problem: str) -> RuntimeError:
    """Build one evidence failure that tells the reader to rerun the job."""
    return RuntimeError(f"Evidence: {problem}. Rerun the 'verify' job.")


def needs_route_annotations(job: dict[str, Any]) -> bool:
    """Return whether a successful fixed route step needs its annotation."""
    steps = job.get("steps")
    return isinstance(steps, list) and any(
        isinstance(step, dict)
        and step.get("name") in {REUSE_STEP_NAME, SYNC_STEP_NAME}
        and step.get("status") == "completed"
        and step.get("conclusion") == "success"
        for step in steps
    )


def route_annotation_match(
    annotations: list[dict[str, Any]] | None,
    kind: str,
) -> re.Match[str]:
    """Parse the one structured route claim emitted by the trusted job."""
    matches = [
        annotation
        for annotation in annotations or []
        if annotation.get("title") == ROUTE_ANNOTATION_TITLE
    ]
    if len(matches) != 1:
        raise evidence_error("route annotation is missing or duplicate")
    annotation = matches[0]
    message = annotation.get("message")
    try:
        claim = (
            json.loads(message)
            if annotation.get("annotation_level") == "notice"
            and isinstance(message, str)
            else None
        )
    except json.JSONDecodeError as error:
        raise evidence_error("route annotation is malformed") from error
    strings = ROUTE_FIELDS + (("main",) if kind == "sync" else ())
    # Render a well-formed claim as its step name so one pattern checks both.
    match = (
        (REUSE_STEP if kind == "reuse" else SYNC_STEP).fullmatch(
            " ".join(
                [
                    REUSE_STEP_NAME if kind == "reuse" else SYNC_STEP_NAME,
                    *(
                        f"{field.replace('_', '-')}={claim[field]}"
                        for field in strings + SOURCE_FIELDS
                    ),
                ]
            )
        )
        if isinstance(claim, dict)
        and set(claim) == {"schema_version", "kind", *strings, *SOURCE_FIELDS}
        and type(claim["schema_version"]) is int
        and claim["schema_version"] == 1
        and claim["kind"] == kind
        and all(isinstance(claim[field], str) for field in strings)
        and all(
            type(claim[field]) is int and claim[field] > 0
            for field in SOURCE_FIELDS
        )
        else None
    )
    if match is None:
        raise evidence_error("route annotation is malformed")
    return match


def evidence_match(
    job: dict[str, Any],
    annotations: list[dict[str, Any]] | None = None,
) -> tuple[str, re.Match[str]]:
    """Return the job's one trusted execution, reuse, or sync claim."""
    claims = [
        (name, *CLAIM_KINDS[prefix])
        for name in successful_steps(job)
        for prefix in CLAIM_KINDS
        if name.startswith(prefix)
    ]
    if len(claims) != 1:
        raise evidence_error("need one execution, reuse, or sync step")
    ((name, kind, pattern),) = claims
    # The fixed route step names carry their claim in an annotation.
    if name in {REUSE_STEP_NAME, SYNC_STEP_NAME}:
        return kind, route_annotation_match(annotations, kind)
    match = pattern.fullmatch(name)
    if match is None:
        raise evidence_error("route evidence is malformed")
    return kind, match


def parse_github_time(value: object, field: str) -> datetime:
    """Parse one required GitHub UTC timestamp."""
    if not isinstance(value, str) or not value:
        raise evidence_error(f"{field} is missing")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as error:
        raise evidence_error(f"{field} is malformed") from error
    if parsed.tzinfo is None:
        raise evidence_error(f"{field} has no timezone")
    return parsed.astimezone(UTC)


def successful_steps(job: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Return uniquely named successful steps from one completed job."""
    steps = job.get("steps")
    if not isinstance(steps, list) or not steps:
        raise evidence_error("job has no step evidence")
    result: dict[str, dict[str, Any]] = {}
    for item in steps:
        if not isinstance(item, dict):
            raise evidence_error("job has a malformed step")
        name = item.get("name")
        if not isinstance(name, str) or not name or name in result:
            raise evidence_error("duplicate or malformed step names")
        if (
            item.get("status") == "completed"
            and item.get("conclusion") == "success"
        ):
            result[name] = item
    return result


def toolchain_token(step_name: str) -> str | None:
    """Return the canonical token for one pinned setup step."""
    match = TOOLCHAIN_STEP.fullmatch(step_name)
    if match is None:
        return None
    return (
        match.group(1).casefold().replace("node.js", "node").replace(" ", "-")
    )


def source_ids(match: re.Match[str]) -> tuple[int, int, int]:
    """Return the run, job, and check IDs ending a reuse or sync claim."""
    run, job, check = map(int, match.groups()[-3:])
    return run, job, check


def evidence_source_ids(
    job: dict[str, Any],
    annotations: list[dict[str, Any]] | None = None,
) -> tuple[str, int, int, int] | None:
    """Return one direct execution source claimed by a reuse or sync job."""
    kind, match = evidence_match(job, annotations)
    if kind == "execution":
        return None
    return kind, *source_ids(match)


def validate_verification_job(  # noqa: C901
    check_run: dict[str, Any],
    workflow_run: dict[str, Any],
    job: dict[str, Any],
    *,
    repo: str,
    head_sha: str,
    tree_sha: str,
    now: datetime | None = None,
    max_age_hours: float | None = None,
    full_command: str = "./.csarc/scripts/verify",
    required_tier: str | None = None,
    expected_toolchain: set[str] | None = None,
    source_evidence: tuple[dict[str, Any], dict[str, Any], dict[str, Any], str]
    | None = None,
    annotations: list[dict[str, Any]] | None = None,
    commit_tree: Callable[[str], str | None] | None = None,
) -> dict[str, object]:
    """Validate exact-tree, toolchain, result, runner, and freshness claims."""
    # Issue #1075: the window comes from trusted policy and may only be
    # tightened; reject a widened request before reading any evidence.
    max_age_hours = evidence_freshness.policy_max_age_hours(max_age_hours)
    if any(
        re.fullmatch(r"[0-9a-f]{40}", sha) is None
        for sha in (head_sha, tree_sha)
    ):
        raise evidence_error("commit identity is malformed")
    records = (check_run, workflow_run, job)
    repository = workflow_run.get("repository")
    if (
        any(record.get("head_sha") != head_sha for record in records)
        or not isinstance(repository, dict)
        or repository.get("full_name") != repo
    ):
        raise evidence_error("repository or exact head does not match")
    run_id = workflow_run.get("id")
    check_id = check_run.get("id")
    if (
        type(run_id) is not int
        or run_id <= 0
        or job.get("run_id") != run_id
        or type(check_id) is not int
        or check_id <= 0
        or job.get("id") != check_id
        or job.get("run_attempt") != workflow_run.get("run_attempt")
    ):
        raise evidence_error("run identity does not match")
    if any(
        record.get("status") != "completed"
        or record.get("conclusion") != "success"
        for record in records
    ):
        raise evidence_error("run did not complete successfully")
    if job.get("name") != "verify" or job.get("html_url") != check_run.get(
        "details_url"
    ):
        raise evidence_error("job identity does not match")
    labels = job.get("labels")
    if (
        not isinstance(labels, list)
        or "ubuntu-latest" not in labels
        or type(job.get("runner_id")) is not int
        or job["runner_id"] <= 0
        or job.get("runner_group_name") != "GitHub Actions"
    ):
        raise evidence_error("runner is not ubuntu-latest")
    if "self-hosted" in labels:
        raise evidence_error("untrusted runner")

    completed_at = parse_github_time(job.get("completed_at"), "completion time")
    evidence_freshness.require_fresh(
        completed_at,
        subject="Trusted verification",
        now=now,
        max_age_hours=max_age_hours,
    )

    steps = successful_steps(job)
    missing_steps = [name for name in REQUIRED_STEPS if name not in steps]
    if missing_steps:
        raise evidence_error(
            "toolchain or routing steps failed: " + ", ".join(missing_steps)
        )
    kind, match = evidence_match(job, annotations)
    sync = kind == "sync"
    tier, raw_scopes, claimed_tree, command = match.groups()[:4]
    scopes = raw_scopes.split(",")
    if required_tier is not None and required_tier not in TIER_RANK:
        raise evidence_error("required tier is invalid")
    if (
        tier not in TIER_RANK
        or scopes != sorted(set(scopes))
        or any(scope not in VALID_SCOPES for scope in scopes)
        or (full_command if tier == "full" else "./.csarc/scripts/verify-fast")
        != command
    ):
        raise evidence_error("tier, scopes, or command is invalid")
    if required_tier is not None and TIER_RANK[tier] < TIER_RANK[required_tier]:
        raise evidence_error("tier is insufficient")
    if claimed_tree != tree_sha:
        raise evidence_error("tree does not match the commit")
    common: dict[str, object] = {
        "check_run_id": check_id,
        "run_id": run_id,
        "job_id": job.get("id"),
        "repository": repo,
        "head_sha": head_sha,
        "tree_sha": tree_sha,
        "tier": tier,
        "scopes": scopes,
        "command": command,
        **dict(
            zip(
                ("base", "base_sha", "labels", "release_level"),
                match.groups()[4:8],
                strict=True,
            )
        ),
    }
    if kind != "execution":
        if source_evidence is None:
            raise evidence_error("reuse has no direct execution source")
        source_run_id, source_job_id, source_check_id = source_ids(match)
        source_check, source_run, source_job, source_tree = source_evidence
        if (
            source_run.get("id") != source_run_id
            or source_job.get("id") != source_job_id
            or source_check.get("id") != source_check_id
        ):
            raise evidence_error("reuse source identity does not match")
        if (
            needs_route_annotations(source_job)
            or evidence_source_ids(source_job) is not None
        ):
            raise evidence_error("reuse has no direct execution source")
        source = validate_verification_job(
            source_check,
            source_run,
            source_job,
            repo=repo,
            head_sha=str(source_check.get("head_sha") or ""),
            tree_sha=source_tree,
            now=now,
            max_age_hours=max_age_hours,
            full_command=full_command,
            required_tier="full" if sync else required_tier,
            expected_toolchain=expected_toolchain,
        )
        # Reuse binds every route claim after the three run identifiers.
        if kind == "reuse" and any(
            source[key] != common[key] for key in list(common)[3:]
        ):
            raise evidence_error("reuse route does not match its source")
        if (
            sync
            and source["head_sha"] != match.group(9)
            and (
                commit_tree is None
                or commit_tree(match.group(9)) != source["tree_sha"]
            )
        ):
            raise evidence_error("sync main does not match its source")
        return {
            **common,
            "executor": source["executor"],
            "toolchain": source["toolchain"],
            "completed_at": source["completed_at"],
            "reused": True,
            "source_run_id": source_run_id,
            "source_job_id": source_job_id,
            "source_check_run_id": source_check_id,
            "sync_main_sha": match.group(9) if sync else None,
        }

    successful_toolchain = [
        token
        for step_name in steps
        if (token := toolchain_token(step_name)) is not None
    ]
    if (
        "uv-0.12.15" not in successful_toolchain
        or len(successful_toolchain) != len(set(successful_toolchain))
        or (
            expected_toolchain is not None
            and set(successful_toolchain) != expected_toolchain
        )
    ):
        raise evidence_error("invalid toolchain evidence")
    return {
        **common,
        "executor": match.group(9) or EXECUTOR_LEGACY,
        "toolchain": successful_toolchain,
        "completed_at": completed_at.isoformat(),
        "reused": False,
    }
