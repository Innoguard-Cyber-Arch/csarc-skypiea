#!/usr/bin/env python3
"""Decide whether a pull request's exact head has earned review.

``check``, ``status``, and ``pr_lifecycle.py merge`` share `decide` and its
reason codes (Issue #1082). A clean exact-head Copilot review counts only
when allowed and the Ruleset shape can run it; otherwise the result equals
``off``.

Issue #1704 (tracker #1636 Q5): the gate checks only structure, so a pull
request the merge rules let its author self-merge is never blocked here. A
ready pull request passes unless Copilot left conclusive findings. The
result reports, for information, whether an exact-head ``APPROVED`` review
after the head's last push exists from a ``User`` who is neither the author
nor the last pusher, and from whom. The gate never reads a role
(`role_name` or a team) and never reads the retired admin-bypass marker.
The role and the second-approver requirement are judged only by
``pr_lifecycle.py merge``, and every output says so.

Copilot never submits ``APPROVED``; a clean review is a ``COMMENTED``
review whose body states that it generated no comments. The gate remains
pending while the current head has not been reviewed, and fails closed on
conclusive problems: inline comments, findings Copilot moved into the body
as suppressed low-confidence comments, or wording this module does not
recognize. Unresolved review threads are enforced natively by the
Ruleset's ``required_review_thread_resolution``; ``status`` still lists
them so the local agent loop knows what is left to answer.

Commands:

* ``check``: a local fail-closed evaluation of the ``review`` decision.
* ``publish``: the hosted publisher for the required check. Waiting states
  stay in progress, while conclusive decisions complete as success or failure.
* ``status``: JSON for the local fix loop -- the Copilot findings on the
  current head and the unresolved threads to answer before merging.
"""

from __future__ import annotations

import argparse
import importlib
import json
import os
import re
import subprocess
import sys
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any, Protocol

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    csarc_config = importlib.import_module("csarc_config")
    release_level = importlib.import_module("release_level")
else:
    csarc_config = importlib.import_module(f"{__package__}.csarc_config")
    release_level = importlib.import_module(f"{__package__}.release_level")

COPILOT_LOGINS = {"copilot-pull-request-reviewer[bot]", "copilot"}
CLEAN_BODY = re.compile(r"(?i)\bgenerated (?:no|0) (?:new )?comments\b")
SUPPRESSED_BODY = re.compile(r"(?i)\bsuppressed\b")

CommentLoader = Callable[[object], list[dict[str, Any]]]
# Issue #1805: how far a chain of clean base syncs is followed.
SYNC_CHAIN_LIMIT = 50
OBJECT_ID = re.compile(r"[0-9a-f]{40}")
GitRunner = Callable[[list[str]], tuple[int, str]]
ROLE_NOTE = (
    "This check verifies only structure; the role and second-approver "
    "requirement are judged by lifecycle at merge."
)


class GitHubReader(Protocol):
    """The read-only subset of ``pr_lifecycle.GitHub`` this gate uses."""

    def get(self, repo: str, path: str) -> object:
        """Read one REST resource."""
        ...

    def pages(self, repo: str, path: str) -> list[dict[str, Any]]:
        """Read every page of one REST collection."""
        ...


class LevelDecision(Protocol):
    """The resolved release level and its human review mode."""

    level: str
    review: str


@dataclass(frozen=True)
class CopilotReview:
    """Copilot's verdict on one exact head."""

    state: str
    reason: str
    review: dict[str, Any] | None = None
    findings: list[dict[str, Any]] = field(default_factory=list)


def review_settings(path: Path | None = None) -> str:
    """Return ``copilot`` when Copilot evidence is allowed, else ``human``."""
    config_path = path or csarc_config.CONFIG_FILE
    if not config_path.exists():
        return "human"
    # Schema 2 always states copilot_review; legacy review keys are read
    # only by the pinned CLI's migration registry (SPEC-009, Issue #1071).
    config = csarc_config.load_config(config_path)
    return "copilot" if config["copilot_review"] == "allowed" else "human"


def is_copilot(review: dict[str, Any]) -> bool:
    """Return whether GitHub's Copilot code review App wrote this review."""
    user = review.get("user")
    return (
        isinstance(user, dict)
        and user.get("type") == "Bot"
        and str(user.get("login", "")).casefold() in COPILOT_LOGINS
    )


def latest_copilot_review(
    reviews: list[dict[str, Any]], head_sha: str
) -> dict[str, Any] | None:
    """Return Copilot's newest submitted review of the exact head."""
    candidates = [
        review
        for review in reviews
        if is_copilot(review)
        and review.get("commit_id") == head_sha
        and review.get("submitted_at")
        and review.get("state") != "PENDING"
    ]
    if not candidates:
        return None
    return max(candidates, key=lambda item: str(item["submitted_at"]))


def copilot_verdict(
    reviews: list[dict[str, Any]],
    head_sha: str,
    comments_for: CommentLoader,
) -> CopilotReview:
    """Classify Copilot's review of ``head_sha``.

    ``comments_for`` maps a review ID to that review's inline comments; it
    is only called for the one review that decides the verdict.
    """
    review = latest_copilot_review(reviews, head_sha)
    if review is None:
        older = any(is_copilot(item) for item in reviews)
        return CopilotReview(
            "pending",
            (
                "Copilot has not reviewed the current head yet"
                if older
                else "Copilot has not reviewed this pull request yet"
            ),
        )
    if review.get("state") == "DISMISSED":
        return CopilotReview(
            "pending", "Copilot's review of the current head was dismissed"
        )
    comments = comments_for(review["id"])
    findings = [
        {
            "path": comment.get("path"),
            "line": comment.get("line") or comment.get("original_line"),
            "body": comment.get("body"),
            "url": comment.get("html_url"),
        }
        for comment in comments
    ]
    body = str(review.get("body") or "")
    if findings:
        return CopilotReview(
            "changes",
            f"Copilot left {len(findings)} comment(s) on the current head",
            review,
            findings,
        )
    if SUPPRESSED_BODY.search(body):
        return CopilotReview(
            "changes",
            "Copilot reported suppressed low-confidence comments in its "
            "review body",
            review,
            [{"path": None, "line": None, "body": body, "url": None}],
        )
    if not CLEAN_BODY.search(body):
        return CopilotReview(
            "unrecognized",
            "Copilot's review does not state that it generated no comments",
            review,
        )
    return CopilotReview("clean", "Copilot found no issues", review)


def _lifecycle() -> ModuleType:
    return importlib.import_module(
        "pr_lifecycle"
        if __package__ in {None, ""}
        else f"{__package__}.pr_lifecycle"
    )


def _comments_for(
    github: GitHubReader, repo: str, pr_number: int
) -> CommentLoader:
    def load(review_id: object) -> list[dict[str, Any]]:
        return github.pages(
            repo, f"pulls/{pr_number}/reviews/{review_id}/comments?per_page=100"
        )

    return load


def copilot_route(github: GitHubReader, repo: str, branch: str) -> str:
    """Return whether the Ruleset shape can run the Copilot route.

    Only shapes A and E1 (#1058 decision 4) need zero native approvals with
    stale-review dismissal and thread resolution. Shape C, other shapes, or
    an unreadable Ruleset degrade to ``off``; entitlement is never probed.
    """
    try:
        rules = github.get(
            repo, f"rules/branches/{urllib.parse.quote(branch, safe='')}"
        )
    except RuntimeError:
        return "unavailable"
    pull = [
        item.get("parameters")
        for item in (rules if isinstance(rules, list) else [])
        if isinstance(item, dict) and item.get("type") == "pull_request"
    ]
    shaped = (
        bool(pull)
        and all(
            isinstance(item, dict)
            and type(item.get("required_approving_review_count")) is int
            and item["required_approving_review_count"] == 0
            for item in pull
        )
        and any(item.get("dismiss_stale_reviews_on_push") for item in pull)
        and any(item.get("required_review_thread_resolution") for item in pull)
    )
    return "available" if shaped else "unavailable"


def run_git(arguments: list[str]) -> tuple[int, str]:
    """Run one git command in the trusted checkout (#1805).

    Only ``fetch`` writes, and only objects and ``FETCH_HEAD``; no ref or
    working-tree file changes. Replace refs are ignored, so a local
    ``refs/replace`` cannot change what a commit's parents are.
    """
    try:
        result = subprocess.run(  # noqa: S603
            ["git", *arguments],  # noqa: S607
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=120,
            env={**os.environ, "GIT_NO_REPLACE_OBJECTS": "1"},
        )
    except (OSError, subprocess.SubprocessError):
        return 1, ""
    return result.returncode, result.stdout.strip()


# Tests replace this runner with one bound to a fixture repository.
git_runner: GitRunner = run_git


def clean_sync_commits(after: str, before: str, base: str) -> list[str]:
    """Return the merges of one push when it only syncs the base (#1805).

    Every first-parent commit from ``after`` back to ``before`` must be a
    merge whose first parent is the previous head, whose second parent is
    an ancestor of ``base``, and whose tree equals ``git merge-tree
    --write-tree`` of the two parents: no conflict resolved by hand and no
    extra change. Anything else, or any git failure, returns ``[]``.
    """
    if not all(OBJECT_ID.fullmatch(value) for value in (after, before, base)):
        return []
    git = git_runner
    # The objects may be missing from a fresh checkout; a failed fetch is
    # judged by the reads below.
    git(["fetch", "--no-tags", "--quiet", "origin", after, base])
    merges: list[str] = []
    current = after
    while current != before:
        if len(merges) >= SYNC_CHAIN_LIMIT:
            return []
        code, parents = git(["rev-list", "--parents", "-n", "1", current])
        ids = parents.split()
        if code or len(ids) != 3 or ids[0] != current:
            return []
        first, second = ids[1], ids[2]
        ancestor, _ = git(["merge-base", "--is-ancestor", second, base])
        tree_code, tree = git(["rev-parse", f"{current}^{{tree}}"])
        merged_code, merged = git(["merge-tree", "--write-tree", first, second])
        if (
            ancestor
            or tree_code
            or merged_code
            or not tree
            or merged.splitlines()[:1] != [tree]
        ):
            return []
        merges.append(current)
        current = first
    return merges


def login_of(value: object) -> str:
    """Return a casefolded GitHub login from a user object, or ``""``."""
    if isinstance(value, dict) and isinstance(value.get("login"), str):
        return value["login"].casefold()
    return ""


def sync_pushers(
    github: GitHubReader,
    repo: str,
    pull: dict[str, Any],
    activity: list[dict[str, Any]],
    newest: dict[str, Any],
    commit: object,
) -> tuple[dict[str, Any], object, set[str], set[str]]:
    """Skip the newest pushes that only sync the base (#1805).

    Returns the push and head commit whose pusher and committer are
    excluded, the logins that only synced, and the synced merge commits.
    Any doubt stops the walk at the push reached so far; a chain longer
    than ``SYNC_CHAIN_LIMIT`` falls back to the newest push.
    """
    base_object = pull.get("base")
    base = str(
        (base_object if isinstance(base_object, dict) else {}).get("sha") or ""
    )
    push, head, synced, merges = newest, commit, set(), set()
    parse = _lifecycle().parse_time
    for _ in range(SYNC_CHAIN_LIMIT):
        before = push.get("before")
        after = str(push.get("after") or "")
        if push.get("activity_type") != "push" or not isinstance(before, str):
            return push, head, synced, merges
        found = clean_sync_commits(after, before, base)
        earlier = [item for item in activity if item.get("after") == before]
        if not found or not earlier:
            return push, head, synced, merges
        try:
            previous = github.get(repo, f"commits/{before}")
            prior = max(
                earlier, key=lambda item: parse(item["timestamp"], "Push")
            )
        except RuntimeError:
            return push, head, synced, merges
        synced |= {
            login_of(push.get("actor")),
            login_of(head.get("committer") if isinstance(head, dict) else None),
        } - {""}
        merges |= set(found)
        push, head = prior, previous
    # The chain never reached a content push: keep the original rule.
    return newest, commit, set(), set()


def content_pushers(
    pull: dict[str, Any], activity: list[dict[str, Any]], merges: set[str]
) -> set[str]:
    """Return who made a branch activity other than a verified sync."""
    base_object = pull.get("base")
    base = str(
        (base_object if isinstance(base_object, dict) else {}).get("sha") or ""
    )
    others: set[str] = set()
    for item in activity:
        after = str(item.get("after") or "")
        if (after in merges and item.get("activity_type") == "push") or (
            # Creating the branch at a base commit adds no content.
            item.get("activity_type") == "branch_creation"
            and OBJECT_ID.fullmatch(after)
            and OBJECT_ID.fullmatch(base)
            and not git_runner(["merge-base", "--is-ancestor", after, base])[0]
        ):
            continue
        others.add(login_of(item.get("actor")))
    return others


def other_work_of(
    github: GitHubReader,
    repo: str,
    pull: dict[str, Any],
    activity: list[dict[str, Any]],
    synced: set[str],
    merges: set[str],
    page_size: int,
) -> set[str]:
    """Return the syncers who also pushed or committed anything else.

    ``page_size`` is the raw length of the activity page; a full page may
    hide older pushes. Any unexpected shape keeps every syncer out.
    """
    if not synced:
        return set()
    if page_size >= 100:
        # A full first page may hide older pushes: keep every syncer out.
        return set(synced)
    try:
        commits = github.pages(
            repo, f"pulls/{pull['number']}/commits?per_page=100"
        )
    except RuntimeError:
        return set(synced)
    if not isinstance(commits, list) or len(commits) >= 250:
        return set(synced)
    others = content_pushers(pull, activity, merges)
    for item in commits:
        if not isinstance(item, dict):
            return set(synced)
        if item.get("sha") in merges:
            continue
        logins = {login_of(item.get("author")), login_of(item.get("committer"))}
        if "" in logins:
            # A commit not linked to an account could be the syncer's.
            return set(synced)
        others |= logins
    return synced & others


def head_pushers(
    github: GitHubReader, repo: str, pull: dict[str, Any]
) -> tuple[set[str], str, Any]:
    """Return who last pushed or committed the exact head, and when.

    Issue #1211 (revising #1058 decision 27): an approval is independent
    unless its reviewer authored the pull request or last pushed the
    approved head. The merge actor is no longer excluded; an agent that
    pushes under a maintainer's account still makes that maintainer's
    approval non-independent. The head commit's GitHub committer and the
    actor of the newest branch activity whose ``after`` is the head are
    excluded. When no such push is readable the pusher is unknown and the
    second element names why: no approval counts as independent then.

    Issue #1610: the third element is the newest server time the head was
    pushed, the later of that branch activity and any pull request
    ``head_ref_force_pushed`` timeline event for the head (all pages), or
    ``None`` whenever the second element is set. A committer date is never
    used, because the pusher chooses it.
    """
    head = pull.get("head") or {}
    sha = str(head.get("sha") or "")
    ref = str(head.get("ref") or "")
    head_repo = str((head.get("repo") or {}).get("full_name") or "")
    if not sha or not ref or not head_repo:
        return (
            set(),
            "the pull request head repository or branch is unknown",
            None,
        )
    branch = urllib.parse.quote(f"refs/heads/{ref}", safe="")
    try:
        commit = github.get(repo, f"commits/{sha}")
        activity = github.get(head_repo, f"activity?ref={branch}&per_page=100")
        timeline = github.pages(
            repo, f"issues/{pull['number']}/timeline?per_page=100"
        )
    except RuntimeError as error:
        return set(), f"the head pusher could not be read: {error}", None
    branch_pushes = [
        item
        for item in (activity if isinstance(activity, list) else [])
        if isinstance(item, dict)
        and item.get("activity_type") != "branch_deletion"
        and isinstance(item.get("timestamp"), str)
    ]
    pushes = [item for item in branch_pushes if item.get("after") == sha]
    if not pushes:
        return set(), "no push of the exact head was found on its branch", None
    parse = _lifecycle().parse_time
    newest = max(pushes, key=lambda item: parse(item["timestamp"], "Push"))
    if not login_of(newest.get("actor")):
        return set(), "the last push of the exact head has no actor", None
    # Issue #1805: pushes that only sync the base do not make their pusher
    # the last pusher; the push before them does, unless the syncer also
    # pushed or committed anything else on the pull request.
    push, head_commit, synced, merges = sync_pushers(
        github, repo, pull, branch_pushes, newest, commit
    )
    login = login_of(push.get("actor"))
    if not login:
        return set(), "the last push of the exact head has no actor", None
    pushers = {login}
    committer = (
        head_commit.get("committer") if isinstance(head_commit, dict) else None
    )
    if login_of(committer):
        pushers.add(login_of(committer))
    page_size = len(activity) if isinstance(activity, list) else 100
    pushers |= other_work_of(
        github, repo, pull, branch_pushes, synced, merges, page_size
    )
    forced = [
        parse(event.get("created_at"), "Push")
        for event in timeline
        if event.get("event") == "head_ref_force_pushed"
        and event.get("commit_id") == sha
    ]
    return pushers, "", max([parse(newest["timestamp"], "Push"), *forced])


def review_inputs(
    github: GitHubReader,
    repo: str,
    pr_number: int,
    pull: dict[str, Any],
    mode: str,
    level: LevelDecision,
    *,
    actor: str = "",
) -> dict[str, Any]:
    """Read every live input of `decide`; merge adds its actor.

    The merge ``actor`` no longer limits who may approve (#1211): only the
    pull request author and the head's last pusher are excluded. Issue
    #1704: ``approval`` is the newest structural exact-head approval; no
    role is read.
    """
    lifecycle = _lifecycle()
    head_sha = str((pull.get("head") or {}).get("sha") or "")
    author = str((pull.get("user") or {}).get("login") or "").casefold()
    reviews = github.pages(repo, f"pulls/{pr_number}/reviews?per_page=100")
    states = lifecycle.current_reviews(reviews)
    pushers: set[str] = set()
    unknown_pusher = ""
    pushed = None
    if mode == "copilot" or any(
        login != author
        and review.get("state") == "APPROVED"
        and review.get("commit_id") == head_sha
        for login, review in states.items()
    ):
        # Read the pusher only when an approval could count.
        pushers, unknown_pusher, pushed = head_pushers(github, repo, pull)
    # Issue #1610: GitHub moves an older review's commit_id to a
    # force-pushed head, so only reviews submitted after the current head
    # was pushed can be evidence for it; an unknown push time keeps none.
    reviews = [
        review
        for review in reviews
        if pushed
        and review.get("submitted_at")
        and lifecycle.parse_time(review["submitted_at"], "Review") > pushed
    ]
    states = lifecycle.current_reviews(reviews)
    approvals = (
        []
        if unknown_pusher
        else exact_head_reviews(states, head_sha, ({author} | pushers) - {""})
    )
    inputs: dict[str, Any] = {
        "repository": repo,
        "pull_request": pr_number,
        "head_sha": head_sha,
        "draft": pull.get("draft") is not False,
        "mode": mode,
        "release_level": level.level,
        "required_review": level.review,
        "approval": approvals[0] if approvals else None,
        "approval_independence": unknown_pusher,
        "copilot_route": "unavailable",
        "copilot": None,
    }
    if mode == "copilot":
        inputs["copilot_route"] = copilot_route(
            github, repo, str((pull.get("base") or {}).get("ref") or "")
        )
        inputs["copilot"] = copilot_verdict(
            reviews, head_sha, _comments_for(github, repo, pr_number)
        )
    return inputs


def exact_head_reviews(
    states: dict[str, dict[str, Any]],
    head_sha: str,
    excluded: set[str],
) -> list[dict[str, Any]]:
    """Return every structural exact-head approval, newest first.

    Issue #1704: an ``APPROVED`` review whose ``commit_id`` is the head,
    from a ``User`` not in ``excluded`` (the author and the last pusher).
    The caller passes only reviews submitted after the head's last push
    (#1610). No role is read; lifecycle judges it at merge.
    """
    parse = _lifecycle().parse_time
    approved = [
        review
        for login, review in states.items()
        if login not in excluded
        and review.get("state") == "APPROVED"
        and review.get("commit_id") == head_sha
        and isinstance(review.get("user"), dict)
        and review["user"].get("type") == "User"
    ]
    return sorted(
        approved,
        key=lambda item: parse(item.get("submitted_at"), "Review approval"),
        reverse=True,
    )


def _binding(inputs: dict[str, Any], item: dict[str, Any]) -> dict[str, Any]:
    """Bind accepted evidence to its exact repository, head, and author."""
    return {
        "repository": inputs["repository"],
        "pull_request": inputs["pull_request"],
        "head_sha": inputs["head_sha"],
        "id": item.get("id"),
        "author": (item.get("user") or {}).get("login"),
        "state": item.get("state"),
        "commit_id": item.get("commit_id"),
        "at": item.get("submitted_at") or item.get("created_at"),
        "url": item.get("html_url"),
    }


def decide(inputs: dict[str, Any]) -> dict[str, Any]:
    """Return the one review decision shared by every entry point."""
    result = {
        key: inputs[key]
        for key in (
            "repository",
            "head_sha",
            "mode",
            "release_level",
            "required_review",
        )
    }
    result["role"] = "judged by lifecycle at merge"
    result["second_approver"] = "judged by lifecycle at merge"
    verdict = inputs["copilot"]
    if verdict is not None:
        result["copilot"] = {
            "state": verdict.state,
            "reason": verdict.reason,
            "route": inputs["copilot_route"],
            "review_url": (verdict.review or {}).get("html_url"),
            "findings": verdict.findings,
        }

    def done(
        state: str,
        code: str,
        reason: str,
        source: str | None = None,
        item: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        result.update(
            state=state,
            passed=state == "success",
            source=source,
            code=code,
            reason=reason,
            evidence=_binding(inputs, item) if item is not None else None,
        )
        return result

    approval = inputs["approval"]
    if approval is not None:
        return done(
            "success",
            "exact-head-review",
            "The structure is valid; "
            + str((approval.get("user") or {}).get("login") or "")
            + " approved the exact head after its last push: "
            + str(approval.get("html_url") or ""),
            "review",
            approval,
        )
    if inputs["draft"]:
        return done(
            "pending",
            "draft",
            "Draft pull requests are not reviewed; mark it ready for review",
        )
    copilot_code = ""
    if verdict is not None and inputs["copilot_route"] == "available":
        if verdict.state == "clean" and verdict.review is not None:
            return done(
                "success",
                "copilot-clean",
                "Copilot reviewed the exact head and found no issues: "
                + str(verdict.review.get("html_url") or ""),
                "copilot",
                verdict.review,
            )
        if verdict.state in {"changes", "unrecognized"}:
            copilot_code = f"copilot-{verdict.state}"
    if copilot_code:
        return done(
            "failure",
            copilot_code,
            f"{verdict.reason}. Answer the findings and push",
        )
    structure = (
        "The structure is valid; no exact-head APPROVED review after its "
        "last push exists from someone other than the author and the last "
        "pusher"
    )
    if inputs.get("approval_independence"):
        # #1211: an unknown last pusher makes every approval non-independent.
        structure += (
            "; an approval does not count while its independence is "
            "unknown: " + inputs["approval_independence"]
        )
    return done("success", "structure", structure, "structure")


def evaluate(
    github: GitHubReader,
    repo: str,
    pr_number: int,
    config: Path | None = None,
) -> dict[str, Any]:
    """Return the review decision for the pull request's current head."""
    pull = github.get(repo, f"pulls/{pr_number}")
    if not isinstance(pull, dict):
        raise RuntimeError(
            "Pull request: unavailable. Run 'gh auth status' and rerun."
        )
    level = release_level.resolve_pull(
        github, repo, pull, release_level.load_settings(config)
    )
    return decide(
        review_inputs(
            github, repo, pr_number, pull, review_settings(config), level
        )
    )


def unresolved_threads(repo: str, pr_number: int) -> list[dict[str, Any]]:
    """Return unresolved review threads through GraphQL."""
    lifecycle = _lifecycle()
    owner, name = repo.split("/", 1)
    query = (
        "query($owner:String!,$name:String!,$number:Int!){repository("
        "owner:$owner,name:$name){pullRequest(number:$number){reviewThreads("
        "first:100){nodes{id isResolved isOutdated comments(first:1){nodes{"
        "author{login} path body url}}}}}}}"
    )
    payload = json.loads(
        lifecycle.run(
            [
                "gh",
                "api",
                "graphql",
                "-f",
                f"query={query}",
                "-F",
                f"owner={owner}",
                "-F",
                f"name={name}",
                "-F",
                f"number={pr_number}",
            ]
        )
    )
    nodes = payload["data"]["repository"]["pullRequest"]["reviewThreads"][
        "nodes"
    ]
    threads = []
    for node in nodes:
        if node.get("isResolved"):
            continue
        first = (node.get("comments", {}).get("nodes") or [{}])[0]
        threads.append(
            {
                "id": node.get("id"),
                "outdated": node.get("isOutdated"),
                "author": (first.get("author") or {}).get("login"),
                "path": first.get("path"),
                "body": first.get("body"),
                "url": first.get("url"),
            }
        )
    return threads


def parser() -> argparse.ArgumentParser:
    """Build the command-line parser."""
    result = argparse.ArgumentParser(description=__doc__)
    commands = result.add_subparsers(dest="command", required=True)
    for name in ("check", "status", "publish"):
        command = commands.add_parser(name)
        command.add_argument("--repo", required=True)
        command.add_argument("--pr", type=int, required=True)
        command.add_argument("--config", type=Path)
        if name == "publish":
            command.add_argument("--details-url", required=True)
            command.add_argument("--run-id", type=int, required=True)
    return result


def publish_check(
    repo: str,
    decision: dict[str, Any],
    details_url: str,
    run_id: int,
) -> None:
    """Publish one three-state review check from the trusted workflow."""
    lifecycle = _lifecycle()
    state = decision.get("state")
    head_sha = decision.get("head_sha")
    run_url = lifecycle.actions_run_url(details_url, repo)
    if (
        state not in {"pending", "success", "failure"}
        or not isinstance(head_sha, str)
        or re.fullmatch(r"[0-9a-f]{40}", head_sha) is None
        or run_id < 1
        or run_url != details_url.rstrip("/")
        or not run_url.endswith(f"/{run_id}")
    ):
        raise RuntimeError(
            "Review check publication: invalid identity. Pass --details-url "
            "and --run-id."
        )
    payload: dict[str, Any] = {
        "name": "review",
        "head_sha": head_sha,
        "status": "queued" if state == "pending" else "completed",
        "details_url": run_url,
        "external_id": f"csarc-review:{run_id}:{head_sha}",
        "output": {
            "title": "Review pending"
            if state == "pending"
            else "Review decision",
            "summary": str(
                decision.get("reason") or "Review decision unavailable"
            ).rstrip(".")
            + ".\n\n"
            + ROLE_NOTE,
        },
    }
    if state != "pending":
        payload["conclusion"] = state
    response = json.loads(
        lifecycle.run(
            [
                "gh",
                "api",
                "--method",
                "POST",
                f"repos/{repo}/check-runs",
                "--input",
                "-",
            ],
            input_text=json.dumps(payload),
        )
    )
    if (
        not isinstance(response, dict)
        or response.get("name") != "review"
        or response.get("head_sha") != head_sha
        or response.get("status") != payload["status"]
        or response.get("external_id") != payload["external_id"]
        or response.get("conclusion") != payload.get("conclusion")
    ):
        raise RuntimeError(
            "GitHub review check: invalid. Run 'gh auth status' and rerun."
        )


def main(argv: list[str] | None = None) -> int:
    """Run one review-gate command."""
    args = parser().parse_args(argv)
    lifecycle = _lifecycle()
    github = lifecycle.GitHub()
    try:
        decision = evaluate(github, args.repo, args.pr, args.config)
        if args.command == "status":
            decision["unresolved_threads"] = unresolved_threads(
                args.repo, args.pr
            )
            # message-pattern: allow X1 JSON output
            sys.stdout.write(json.dumps(decision, indent=2) + "\n")
            return 0
        if args.command == "publish":
            publish_check(args.repo, decision, args.details_url, args.run_id)
            reason = str(decision["reason"]).rstrip(".")
            sys.stdout.write(
                f"OK: Published review {decision['state']}: {reason} "
                "(structure only; the role and second-approver requirement are "
                "judged by lifecycle at merge).\n"
            )
            return 0
    except (RuntimeError, ValueError, KeyError) as error:
        sys.stderr.write(f"ERROR: {error}\n")
        return 1
    reason = str(decision["reason"]).rstrip(".")
    if decision["passed"]:
        sys.stdout.write(
            f"OK: Review passed ({decision['source']}): {reason} "
            "(structure only; the role and second-approver requirement are "
            "judged by lifecycle at merge).\n"
        )
        return 0
    sys.stderr.write(
        f"ERROR: Review gate: {reason} (structure only; the role and "
        "second-approver requirement are judged by lifecycle at merge). Fix "
        "it and rerun.\n"
    )
    return 1


if __name__ == "__main__":
    # Issue #1407: stop on native Windows before any Git or GitHub call.
    if sys.platform == "win32":
        raise SystemExit("ERROR: Native Windows: unsupported. Run in WSL2.")
    raise SystemExit(main())
