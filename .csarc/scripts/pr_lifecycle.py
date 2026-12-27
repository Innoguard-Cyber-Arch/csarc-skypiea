#!/usr/bin/env python3
"""Serialize pull-request lifecycle writes across local tasks."""

from __future__ import annotations

import argparse
import ast
import base64
import contextlib
import copy
import functools
import hashlib
import importlib
import importlib.util
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import time
import urllib.parse
from collections.abc import Callable, Generator, Iterator, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType
from typing import Any, NoReturn, TypeVar

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    csarc_config = importlib.import_module("csarc_config")
else:
    csarc_config = importlib.import_module(f"{__package__}.csarc_config")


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


# Only the configuration reader is eager; every other sibling loads when the
# selected command first needs it.
ci_tier: Any = SiblingModule("ci_tier")
dependabot_auth: Any = SiblingModule("authenticate_dependabot_head")
evidence_freshness: Any = SiblingModule("evidence_freshness")
local_verification: Any = SiblingModule("local_verification")
merge_trace: Any = SiblingModule("merge_trace")
pre_push_hook: Any = SiblingModule("pre_push_hook")
promotion_gate: Any = SiblingModule("promotion_gate")
milestone_state: Any = SiblingModule("sync_milestone_state")
release_level: Any = SiblingModule("release_level")
review_gate: Any = SiblingModule("review_gate")
risk_controls: Any = SiblingModule("risk_controls")
team_roles: Any = SiblingModule("team_roles")
self_hosted_evidence: Any = SiblingModule("self_hosted_evidence")
verification_evidence: Any = SiblingModule("verification_evidence")


def require_milestones() -> None:
    """Fail when the render omits the Milestone scripts (#1208)."""
    try:
        promotion_gate.route_for  # noqa: B018 - loads the sibling
    except (FileNotFoundError, ModuleNotFoundError) as error:
        raise RuntimeError(
            "Milestone route: needs 'lifecycle: milestones'. Set it."
        ) from error


def main_route_kind(base_ref: str, head_ref: str, labels: set[str]) -> str:
    """Classify a route; without Milestones, keep the other recorded kinds."""
    try:
        require_milestones()
    except RuntimeError:
        pass
    else:
        return promotion_gate.route_for(base_ref, head_ref, labels).kind
    if base_ref != "main":
        return "not-applicable"
    if head_ref.startswith(("release-please--", "release/v")):
        return "release-follow-up"
    if "release-recovery" in labels:
        if RECOVERY_BRANCH.fullmatch(head_ref) and "hotfix" not in labels:
            return "release-recovery"
        return "invalid-main-route"
    if head_ref.startswith("fix/") and "hotfix" in labels:
        return "hotfix"
    return "not-applicable"


# Hosted-only code; local renders omit it (#1177).
hosted_checks: Any = SiblingModule("pr_lifecycle_hosted")


# Local and self-hosted merge code; hosted renders omit it (#1365).
_LOCAL_ONLY = (
    "fill_classification_label",
    "merge_route_advice",
    "require_local_pull_policy",
)


def _local_only(name: str) -> Callable[..., object]:
    """Forward one call to the local sibling, sharing these globals."""

    def forward(*args: object, **kwargs: object) -> object:
        try:
            shared = vars(SiblingModule("pr_lifecycle_local")._sibling())
        except (FileNotFoundError, ModuleNotFoundError) as error:
            raise RuntimeError(
                f"{name}: needs verification_mode: local. Set it."
            ) from error
        shared.update(
            item for item in globals().items() if item[0] not in _LOCAL_ONLY
        )
        return shared[name](*args, **kwargs)

    return forward


fill_classification_label = _local_only("fill_classification_label")
merge_route_advice = _local_only("merge_route_advice")
require_local_pull_policy = _local_only("require_local_pull_policy")


def _hosted_globals(name: str) -> dict[str, Any]:
    """Return the hosted sibling namespace, sharing these globals."""
    try:
        shared = vars(hosted_checks._sibling())
    except (FileNotFoundError, ModuleNotFoundError) as error:
        raise RuntimeError(
            f"{name}: needs verification_mode: hosted. Set it."
        ) from error
    for key, value in globals().items():
        shared.setdefault(key, value)
    return shared


def _hosted_only(name: str) -> Callable[..., object]:
    """Forward one call to the hosted sibling."""

    def forward(*args: object, **kwargs: object) -> object:
        return _hosted_globals(name)[name](*args, **kwargs)

    return forward


def __getattr__(name: str) -> object:
    """Read one hosted-only name."""
    try:
        return _hosted_globals(name)[name]
    except (KeyError, RuntimeError) as error:
        raise AttributeError(name) from error


declared_required_contexts = _hosted_only("declared_required_contexts")
non_required_check_failures = _hosted_only("non_required_check_failures")
require_successful_checks = _hosted_only("require_successful_checks")
require_verified_dependabot_head = _hosted_only(
    "require_verified_dependabot_head"
)


# Shared next steps of raised messages (#1253).
GH_RETRY = "Run 'gh auth status' and rerun"
# Issue #1866: every remote write made through `run()` adds one here, so a
# GitHub adapter drops the reads it cached before that write.
REMOTE_WRITES = {"count": 0}
GH_READ_VERBS = frozenset({"checks", "diff", "list", "status", "view"})
GH_API_FIELDS = frozenset({"-F", "-f", "--field", "--input", "--raw-field"})
# ADR self-hosted-verification Q1 (#1318): the exit candidate is checked by
# the trusted base's verifier, whose recorder the candidate may not ship.
EXIT_EVIDENCE_HINT = (
    "To record it, run the base verifier: 'git worktree "
    "add --detach <dir> origin/<base>', then 'CSARC_VERIFICATION_SUBJECT_ROOT"
    '="$PWD" <dir>/.csarc/scripts/verify-fast\'. The evidence stays '
    "self-attested."
)
LS_LEASES = "Run 'git ls-remote origin csarc/leases'"
LEASE_SCHEMA = 2
MAX_TTL_SECONDS = 7200
# Issue #1596 (AC3): the default lease covers a VM full run and its wait.
DEFAULT_TTL_SECONDS = MAX_TTL_SECONDS
# Issue #1596: repository activity can lag a push; retry the readback.
ACTIVITY_ATTEMPTS = 6
ACTIVITY_RETRY_SECONDS = 2.0
LEASE_PUSH_ACTIVITIES = frozenset({"branch_creation", "force_push", "push"})
# Issue #1929: a lease lives at most two hours, so its push is in the last
# day of activity. The full log ("") is read only when that day has no
# match, so the answer equals a full read.
ACTIVITY_WINDOWS = ("day", "")
ActivityAnswer = TypeVar("ActivityAnswer")
MIN_OPERATION_SECONDS = 30
MAINTAINER_ASSOCIATIONS = {"MEMBER", "OWNER"}
# Issue #2018: the review states whose body is scanned for a
# merge-blocker marker. CHANGES_REQUESTED already blocks through
# `current_reviews`; DISMISSED is a withdrawn review.
MARKER_REVIEW_STATES = {"APPROVED", "COMMENTED"}
SHA = re.compile(r"[0-9a-f]{40}")
SHA256 = re.compile(r"[0-9a-f]{64}")
OWNER = re.compile(r"[A-Za-z0-9._/@:-]{1,200}")
ACTOR = re.compile(r"[A-Za-z0-9_.-]+(?:\[bot\])?")
# Issue #2009 (SPEC-004): reads may use a read-only App token.
READ_TOKEN_COMMAND = "CSARC_GH_READ_TOKEN_COMMAND"  # noqa: S105 - a name
READ_TOKEN_SECONDS = 50 * 60
READ_TOKEN_TIMEOUT = 60
READ_TOKEN = re.compile(r"[A-Za-z0-9_.-]{20,1024}")
# `rulesets` shows bypass actors only to an editor, so it stays on the gh
# login. Issue #2011: `activity` names who pushed a lease ref and who
# last pushed the head, which decides who counts as an independent
# approver; that must not depend on what the App can see, so every
# activity read also stays on the gh login.
USER_READS = re.compile(r"repos/[^/]+/[^/]+/(?:rulesets|activity)(?:[/?]|$)")
# Issue #2011: one GraphQL read serves the pull request's Issue comments
# and reviews while one merge snapshot runs with the read token.
CONVERSATION_QUERY = (
    "query($owner:String!,$name:String!,$number:Int!){repository("
    "owner:$owner,name:$name){pullRequest(number:$number){"
    "comments(first:100){pageInfo{hasNextPage}nodes{databaseId id url "
    "body createdAt updatedAt authorAssociation author{__typename login}}}"
    "reviews(first:100){pageInfo{hasNextPage}nodes{databaseId id url body "
    "state submittedAt authorAssociation commit{oid} "
    "author{__typename login}}}}}}"
)
REPOSITORY = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
DELIVERY_BRANCH = re.compile(r"^dev/m([1-9][0-9]*)-[a-z0-9][a-z0-9-]*$")
PROMOTION_BRANCH = re.compile(r"^promote/m([1-9][0-9]*)-[a-z0-9][a-z0-9-]*$")
RECOVERY_BRANCH = re.compile(r"^fix/([1-9][0-9]*)-[a-z0-9][a-z0-9-]*$")
RELEASE_BRANCH = re.compile(
    r"^release/v(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)"
    r"(?:-beta\.[1-9]\d*)?$"
)
ISSUE_WORK_BRANCH = re.compile(
    r"^(?:build|chore|ci|docs|feat|fix|refactor|revert|test)/"
    r"([1-9][0-9]*)-[a-z0-9][a-z0-9-]*$"
)
# ADR portal-docs-registration D12 (Issue #1466): a docs-sync head merges
# on the trusted base's sync check instead of an approval.
DOCS_SYNC_BRANCH = re.compile(
    r"docs-sync/([a-z0-9][a-z0-9._-]*)/"
    r"(v(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*))"
)
DOCS_SYNC_REGISTRY = Path("portal/docs-registry.json")
DOCS_SYNC_COMMAND = Path("portal/scripts/sync-external-docs.py")

# Issue #1811: csarc-portal keeps the registry and its check at the root;
# csarc-devops kept them under portal/ until the portal moved out.
DOCS_SYNC_LAYOUTS = (
    (Path("docs-registry.json"), Path("scripts/sync-external-docs.py")),
    (DOCS_SYNC_REGISTRY, DOCS_SYNC_COMMAND),
)
DOCS_SYNC_CHECKS = (
    "registration",
    "release",
    "attestation",
    "content",
    "scope",
    "checks",
    "trace",
)
WORK_CLOSURE_MARKER = "Work Issue closure evidence"
UNCHECKED = re.compile(r"(?m)^\s*[-*+]\s+\[\s*\]")
EDIT_LISTS = ("add-label", "remove-label", "add-assignee", "remove-assignee")
CLOSING_ISSUE = re.compile(
    r"(?<!\w)(?:Closes|Fixes|Resolves)[ \t]+#([1-9][0-9]*)(?!\w)"
)
BLOCKER = re.compile(
    r"(?i)^(?:blocked|blocker)\s*:|^\[merge-blocker\]|^\[P[01]\]"
)
BLOCKER_RESOLVED = re.compile(
    r"(?i)^merge blocker resolved\s*:|^\[merge-blocker-resolved\]"
)
DRAFT_EVENTS = {"convert_to_draft", "converted_to_draft"}
REVIEW_CHECK_CONTEXT = "review"
MAINTAINER_PERMISSIONS = {"admin", "maintain"}
REVIEWED_MERGE_BYPASS_ACTORS = [
    {
        "actor_type": "RepositoryRole",
        "actor_id": 5,
        "bypass_mode": "pull_request",
    }
]
# Issue #1653: only these team roles merge through lifecycle; into `main`
# (or any base other than `dev/m*`, Q28) only the first two self-merge.
MERGE_ROLES = ("admins", "developers", "testers")
MAIN_SELF_MERGE_ROLES = ("admins", "developers")
SELF_MERGE_INTENTS = ("patch", "minor", "no-release")
# Issue #1656: a person's Dependabot merge keeps the narrower intents.
DEPENDABOT_SELF_MERGE_INTENTS = ("patch", "no-release")
# Issue #1655: who may be the second approver of each `main` row (Q13,
# Q17, Q18), and the heads that are never a standalone change.
SECOND_APPROVER_ROLES = {
    "second-approver": ("admins", "developers", "testers"),
    "admins-second-approver": ("admins",),
}
NON_STANDALONE_HEADS = (
    "dev/m",
    "promote/m",
    "release-please--",
    "release/v",
)
# Issue #2128 (owner decision, EY item 455, 2026-12-26): a self-merge into
# `main` is limited to low-risk paths and fails closed. A path is low risk
# only when no high-risk token appears in it and it is a documentation,
# test, product-source, or site file (or, for a person's Dependabot merge,
# a dependency manifest or lockfile). Any other path, a path list that
# could not be read, and an empty list are high risk. The tokens name
# workflows, runner code and configs, release files, security files
# (gates, audits, secrets, permissions, scans), and the merge rules.
HIGH_RISK_PATH_TOKENS = (
    ".github/",
    ".githooks/",
    ".csarc/",
    "audit",
    "authoriz",
    "changelog",
    "ci-policy",
    "ci_policy",
    "codeowners",
    "gitleaks",
    "lifecycle",
    "merge",
    "osv",
    "permission",
    "policies/",
    "release",
    "role",
    "ruleset",
    "runner",
    "secret",
    "security",
    "self-hosted",
    "self_hosted",
    "trusted",
    "verif",
    "version",
    "workflow",
    "zizmor",
)
LOW_RISK_PREFIXES = ("docs/", "tests/", "src/", "site/")
DEPENDENCY_FILES = frozenset(
    {
        "Cargo.lock",
        "Cargo.toml",
        "go.mod",
        "go.sum",
        "package-lock.json",
        "package.json",
        "pnpm-lock.yaml",
        "pyproject.toml",
        "uv.lock",
        "yarn.lock",
    }
)
TITLE_TYPE = re.compile(
    r"(feat|fix|docs|refactor|test|build|ci|chore|revert)"
    r"(?:\([a-z0-9._/-]+\))?(!)?: "
)
BREAKING_FOOTER = re.compile(r"(?m)^BREAKING[ -]CHANGE:")
# Each protection state maps to exactly one merge route: `allowed` lets
# lifecycle merge, `manual-only` leaves a human merge recorded as untraced,
# and `blocked` has no route until the condition is fixed. Without a
# Ruleset, `lifecycle` means lifecycle alone enforced the merge rules.
MERGE_ROUTES = {
    "enforced": "allowed",
    "lifecycle": "allowed",
    "docs-sync": "allowed",
    "inconclusive": "manual-only",
    "unknown": "manual-only",
    "blocked": "blocked",
}
COPILOT_FINDINGS = ("copilot-changes", "copilot-unrecognized")
AGENT_PROTECTIONS = frozenset(
    state for state, route in MERGE_ROUTES.items() if route == "allowed"
)
DEPENDABOT_UPDATE_TYPE = re.compile(r"(?m)^\s*update-type:\s*(\S+)\s*$")
DEPENDABOT_SEMVER = {
    "version-update:semver-major": "major",
    "version-update:semver-minor": "minor",
    "version-update:semver-patch": "patch",
}
SEMVER_ORDER = ("major", "minor", "patch")
LEASE_CORE_FIELDS = (
    "schema_version",
    "repository",
    "pull_request",
    "head_sha",
    "head_tree",
    "base_ref",
    "base_sha",
    "default_branch",
    "owner",
    "actor",
    "capability_digest",
    "acquired_at",
    "expires_at",
    "refs",
    "reclaimed_commits",
)
# Optional core field naming the still-live lease commit an explicit renewal
# replaced (Issue #1017). Its presence is what lets an exact-head
# authorization posted under the first lease of an unbroken renewal chain
# stay valid; an ordinary acquire never carries it.
RENEWAL_FIELD = "renews"
MAX_RENEWAL_CHAIN = 64


def canonical_json(value: object) -> str:
    """Return stable compact JSON for comments and commit messages."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def parse_time(value: object, label: str) -> datetime:
    """Parse an aware GitHub timestamp or fail closed."""
    if not isinstance(value, str):
        raise RuntimeError(f"{label}: no timestamp. {GH_RETRY}.")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as error:
        raise RuntimeError(
            f"{label}: invalid timestamp. {GH_RETRY}."
        ) from error
    if parsed.tzinfo is None:
        raise RuntimeError(f"{label}: timestamp has no timezone. {GH_RETRY}.")
    return parsed.astimezone(UTC)


class CommandError(RuntimeError):
    """One failed local command that keeps its raw output as `detail`."""

    def __init__(self, command: list[str], detail: str) -> None:
        """Wrap `detail` for people and keep it unchanged for classifiers."""
        super().__init__(
            f"Command failed: {' '.join(command)}: {detail}. Fix it and retry."
        )
        self.detail = detail


# gh 2.106.0 prints this hint on stderr for `gh pr view` and similar reads:
# a `hint:` line, then indented lines that start with `gh event listen`.
# Only that block is dropped (Issue #1851), so a real stderr error still
# wins; stdout is the detail when stderr held only the hint.
GH_HINT = "hint: "
GH_HINT_COMMAND = "gh event listen"


def command_detail(stdout: str, stderr: str) -> str:
    """Return a failed command's detail without the gh event-listen hint."""
    lines = stderr.splitlines()
    kept: list[str] = []
    index = 0
    while index < len(lines):
        end = index + 1
        while end < len(lines) and lines[end][:1].isspace():
            end += 1
        if (
            lines[index].startswith(GH_HINT)
            and end > index + 1
            and lines[index + 1].lstrip().startswith(GH_HINT_COMMAND)
        ):
            index = end
            continue
        kept.append(lines[index])
        index += 1
    return "\n".join(kept).strip() or stdout.strip() or stderr.strip()


def remote_write(command: list[str]) -> bool:
    """Return whether one command may change GitHub state (#1866)."""
    if command[:2] == ["git", "push"]:
        return True
    if command[:1] != ["gh"] or len(command) < 3:
        return False
    if command[1] != "api":
        return command[2] not in GH_READ_VERBS
    if "graphql" in command:
        return any("mutation" in part for part in command)
    for flag in ("--method", "-X"):
        if flag in command:
            method = command[command.index(flag) + 1 :]
            return not method or method[0].upper() != "GET"
    # gh sends POST by default once a field or body is given.
    return any(part in GH_API_FIELDS for part in command)


def run(
    command: list[str],
    *,
    input_text: str | None = None,
    env: dict[str, str] | None = None,
) -> str:
    """Run one local command and return stdout."""
    if remote_write(command):
        REMOTE_WRITES["count"] += 1
    result = subprocess.run(  # noqa: S603
        command,
        input=input_text,
        text=True,
        encoding="utf-8",
        capture_output=True,
        env=env,
        check=False,
    )
    if result.returncode:
        detail = command_detail(result.stdout, result.stderr)
        raise CommandError(command, detail)
    return result.stdout.strip()


class ReadToken:
    """Fetch, cache, and refresh the optional read-only App token."""

    def __init__(
        self,
        environ: Mapping[str, str] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Read the setting from `environ` when a read first needs it."""
        self._environ = os.environ if environ is None else environ
        self._clock = clock
        self._token = ""
        self._fetched = 0.0
        self._off = False
        # Issue #2011: reads that used the token, and reads that GitHub
        # refused with the token and that ran again with the gh login.
        self.used = 0
        self.fallbacks: list[str] = []
        # Token answers given again without a new read, by a GraphQL batch
        # or this run's read cache; with `used`, this tells a caller
        # whether its own reads returned token data.
        self.served = 0

    def _command(self) -> list[str] | None:
        """Return the argv array, or None when the setting does not apply."""
        raw = self._environ.get(READ_TOKEN_COMMAND, "")
        if not raw or self._environ.get("GITHUB_ACTIONS") == "true":
            return None
        try:
            command = json.loads(raw)
        except json.JSONDecodeError:
            command = None
        if (
            not isinstance(command, list)
            or not command
            or not all(isinstance(item, str) and item for item in command)
        ):
            self._fail("the setting is not a JSON array of strings")
            return None
        return command

    def _fail(self, reason: str) -> None:
        """Stop using the token in this process and say so once."""
        self._off = True
        self._token = ""
        sys.stdout.write(
            f"NOTICE: Read token: {reason}. GitHub reads use the gh login.\n"
        )
        sys.stdout.flush()

    def _fetch(self, command: list[str]) -> None:
        """Run the token command without a shell and keep its token."""
        try:
            result = subprocess.run(  # noqa: S603 - argv array, no shell
                command,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=READ_TOKEN_TIMEOUT,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            self._fail(f"'{command[0]}' did not run")
            return
        token = result.stdout.strip()
        if result.returncode:
            self._fail(f"'{command[0]}' exited with {result.returncode}")
        elif READ_TOKEN.fullmatch(token) is None:
            self._fail(f"'{command[0]}' printed no token")
        else:
            self._token = token
            self._fetched = self._clock()

    def env(
        self, base: Mapping[str, str] | None = None
    ) -> dict[str, str] | None:
        """Return a read environment with the token, or None for gh login."""
        if self._off or (command := self._command()) is None:
            return None
        age = self._clock() - self._fetched
        if not self._token or age >= READ_TOKEN_SECONDS:
            self._fetch(command)
        if not self._token:
            return None
        child = dict(self._environ if base is None else base)
        child.pop(READ_TOKEN_COMMAND, None)
        child["GH_TOKEN"] = self._token
        return child

    def expire(self) -> None:
        """Drop a token that GitHub rejected, so the next read fetches one."""
        self._token = ""

    def summary(self) -> str:
        """Return one NOTICE that names the reads that used the gh login."""
        if not self.used and not self.fallbacks:
            return ""
        counts: dict[str, int] = {}
        for name in self.fallbacks:
            counts[name] = counts.get(name, 0) + 1
        named = ", ".join(f"{name} ({count})" for name, count in counts.items())
        fell = f"{len(self.fallbacks)} fell back to the gh login"
        reads = "1 read" if self.used == 1 else f"{self.used} reads"
        rest = f"{fell}: {named}." if named else "none fell back."
        return f"NOTICE: Read token: {reads} used it; {rest}\n"


READ_TOKEN_SOURCE = ReadToken()


def read_name(command: list[str]) -> str:
    """Return a short name for one read, without values that vary."""
    if command[:2] != ["gh", "api"]:
        return Path(command[0]).name
    if "graphql" in command:
        return "graphql"
    endpoint = command[-1].partition("?")[0]
    return SHA.sub("<sha>", endpoint)


def read_run(command: list[str], *, env: dict[str, str] | None = None) -> str:
    """Run one GitHub read with the read token, else with the gh login."""
    token_env = READ_TOKEN_SOURCE.env(env)
    if token_env is not None:
        try:
            output = run(command, env=token_env)
        except CommandError as error:
            if "HTTP 401" in error.detail or "Bad credentials" in error.detail:
                READ_TOKEN_SOURCE.expire()
                if (token_env := READ_TOKEN_SOURCE.env(env)) is not None:
                    with contextlib.suppress(CommandError):
                        output = run(command, env=token_env)
                        READ_TOKEN_SOURCE.used += 1
                        return output
            READ_TOKEN_SOURCE.fallbacks.append(read_name(command))
        else:
            READ_TOKEN_SOURCE.used += 1
            return output
    # Without a token, the call is the one the gh login always made.
    return run(command) if env is None else run(command, env=env)


def conversation_user(author: object) -> dict[str, str] | None:
    """Return the REST `user` of one GraphQL author, or None if unsure."""
    if (
        isinstance(author, dict)
        and author.get("__typename") == "User"
        and isinstance(author.get("login"), str)
        and author["login"]
    ):
        return {"login": author["login"], "type": "User"}
    return None


def rest_comment(node: dict[str, Any]) -> dict[str, Any] | None:
    """Return one GraphQL Issue comment in its REST shape."""
    user = conversation_user(node.get("author"))
    if user is None or type(node.get("databaseId")) is not int:
        return None
    return {
        "id": node["databaseId"],
        "node_id": node.get("id"),
        "html_url": node.get("url"),
        "body": node.get("body"),
        "created_at": node.get("createdAt"),
        "updated_at": node.get("updatedAt"),
        "author_association": node.get("authorAssociation"),
        "user": user,
    }


def rest_review(node: dict[str, Any]) -> dict[str, Any] | None:
    """Return one GraphQL review in its REST shape."""
    user = conversation_user(node.get("author"))
    if user is None or type(node.get("databaseId")) is not int:
        return None
    review = {
        "id": node["databaseId"],
        "node_id": node.get("id"),
        "html_url": node.get("url"),
        "body": node.get("body"),
        "state": node.get("state"),
        "commit_id": (node.get("commit") or {}).get("oid"),
        "author_association": node.get("authorAssociation"),
        "user": user,
    }
    # REST omits `submitted_at` from a review that is not submitted.
    if node.get("submittedAt"):
        review["submitted_at"] = node["submittedAt"]
    return review


def rest_items(
    connection: object,
    shape: Callable[[dict[str, Any]], dict[str, Any] | None],
) -> list[dict[str, Any]] | None:
    """Return a complete GraphQL connection in REST shape, else None."""
    if not isinstance(connection, dict):
        return None
    page = connection.get("pageInfo")
    nodes = connection.get("nodes")
    if (
        not isinstance(page, dict)
        or page.get("hasNextPage") is not False
        or not isinstance(nodes, list)
    ):
        return None
    items: list[dict[str, Any]] = []
    for node in nodes:
        item = shape(node) if isinstance(node, dict) else None
        if item is None:
            return None
        items.append(item)
    return items


class Conversation:
    """Serve one pull request's Issue comments and reviews from GraphQL."""

    def __init__(self, repo: str, number: int) -> None:
        """Bind the batch to one pull request; nothing is read yet."""
        self.repo = repo
        self.number = number
        self._items: dict[str, list[dict[str, Any]]] | None = None

    def serve(self, repo: str, path: str) -> list[dict[str, Any]] | None:
        """Return a copy of one served collection, or None for REST."""
        key = {
            f"issues/{self.number}/comments?per_page=100": "comments",
            f"pulls/{self.number}/reviews?per_page=100": "reviews",
        }.get(path)
        if key is None or repo.casefold() != self.repo.casefold():
            return None
        if self._items is None:
            self._items = self._read()
        items = self._items.get(key)
        if items is None:
            return None
        READ_TOKEN_SOURCE.served += 1
        return copy.deepcopy(items)

    def _read(self) -> dict[str, list[dict[str, Any]]]:
        """Run the query with the read token only; failures return {}."""
        token_env = READ_TOKEN_SOURCE.env()
        if token_env is None:
            return {}
        owner, _, name = self.repo.partition("/")
        command = [
            "gh",
            "api",
            "graphql",
            "-f",
            f"query={CONVERSATION_QUERY}",
            "-f",
            f"owner={owner}",
            "-f",
            f"name={name}",
            "-F",
            f"number={self.number}",
        ]
        try:
            payload = json.loads(run(command, env=token_env))
            READ_TOKEN_SOURCE.used += 1
            pull = payload["data"]["repository"]["pullRequest"]
        except CommandError as error:
            first = (error.detail.splitlines() or [""])[0]
            return self._fail(first or "gh failed")
        except (json.JSONDecodeError, KeyError, TypeError):
            return self._fail("GitHub answered unexpectedly")
        if payload.get("errors") or not isinstance(pull, dict):
            return self._fail("GitHub answered unexpectedly")
        items: dict[str, list[dict[str, Any]]] = {}
        shapes = (("comments", rest_comment), ("reviews", rest_review))
        for key, shape in shapes:
            served = rest_items(pull.get(key), shape)
            if served is not None:
                items[key] = served
        return items

    def _fail(self, reason: str) -> dict[str, list[dict[str, Any]]]:
        """Say once that this pull request's reads use REST."""
        sys.stdout.write(
            f"NOTICE: GraphQL read of pull request #{self.number}: "
            f"{reason.rstrip('.')}. Its comments and reviews use REST.\n"
        )
        sys.stdout.flush()
        return {}


@contextlib.contextmanager
def conversation_reads(
    github: object, repo: str, number: int
) -> Generator[None]:
    """Let one merge snapshot read comments and reviews through GraphQL."""
    if not isinstance(github, GitHub) or github.conversation is not None:
        yield
        return
    github.conversation = Conversation(repo, number)
    try:
        yield
    finally:
        github.conversation = None


def token_results() -> int:
    """Return how many read results came through the read token so far."""
    return READ_TOKEN_SOURCE.used + READ_TOKEN_SOURCE.served


class GitHub:
    """Small GitHub CLI adapter that never handles a token directly."""

    # Issue #2011: set only while `conversation_reads` runs.
    conversation: Conversation | None = None

    # Issue #1866: this run's REST reads, kept until the next remote write.
    _reads: dict[tuple[str, ...], str]
    _read_writes: int = -1
    # Issue #2011: the cached reads whose answer came through the read token.
    _token_reads: set[tuple[str, ...]]

    def get(self, repo: str, path: str, *, fresh: bool = False) -> object:
        """Read one REST resource; `fresh` skips this run's cache."""
        endpoint = f"repos/{repo}"
        if path:
            endpoint = f"{endpoint}/{path}"
        return self._read(["gh", "api", endpoint], endpoint, fresh=fresh)

    def _read(
        self, command: list[str], endpoint: str, *, fresh: bool = False
    ) -> object:
        """Run one REST read and reuse its answer until the next write."""
        if self._read_writes != REMOTE_WRITES["count"]:
            self._reads = {}
            self._token_reads = set()
            self._read_writes = REMOTE_WRITES["count"]
        key = tuple(command)
        cached = self._reads.get(key)
        if fresh or cached is None:
            before = token_results()
            if USER_READS.match(endpoint):
                cached = run(command)
            else:
                cached = read_run(command)
            if "/activity" not in command[-1]:
                self._reads[key] = cached
                if token_results() != before:
                    self._token_reads.add(key)
                else:
                    self._token_reads.discard(key)
        elif key in self._token_reads:
            # Issue #2011: a cached token answer is still token data, so a
            # caller that counts token results sees it (`merge_conversation`).
            READ_TOKEN_SOURCE.served += 1
        return json.loads(cached)

    def viewer(self, explicit_actor: str = "") -> str:
        """Return a verified user, or an explicitly supplied App actor."""
        if explicit_actor:
            if ACTOR.fullmatch(explicit_actor) is None:
                raise RuntimeError(
                    "GitHub actor: invalid --actor. Pass a GitHub login."
                )
            return explicit_actor
        try:
            payload = json.loads(run(["gh", "api", "user"]))
            login = payload.get("login") if isinstance(payload, dict) else None
            if isinstance(login, str) and login:
                return login
        except RuntimeError as error:
            raise RuntimeError(
                "GitHub actor: unavailable. GitHub App callers pass --actor "
                "from trusted action output."
            ) from error
        raise RuntimeError("GitHub actor: unavailable. Run 'gh auth login'.")

    def ref_pusher(self, repo: str, ref: str, commit: str) -> str:
        """Return the GitHub login that pushed `commit` to `ref` (#1596)."""
        memo = self._lease_activity()
        key = ("push", repo, ref, commit)
        if key in memo:
            return str(memo[key])
        for attempt in range(ACTIVITY_ATTEMPTS):
            login = self._activity_match(
                repo,
                ref,
                lambda items: ref_pusher_from_activity(items, ref, commit),
            )
            if login:
                memo[key] = login
                return login
            if attempt + 1 < ACTIVITY_ATTEMPTS:
                time.sleep(ACTIVITY_RETRY_SECONDS)
        raise RuntimeError(
            f"Lease push {ref}: no GitHub activity names its pusher. "
            f"{GH_RETRY}."
        )

    def ref_release(
        self, repo: str, ref: str, commit: str
    ) -> tuple[str, str] | None:
        """Return who deleted `ref` at `commit` and when, if GitHub did."""
        memo = self._lease_activity()
        key = ("release", repo, ref, commit)
        if key in memo:
            return memo[key]
        release = self._activity_match(
            repo,
            ref,
            lambda items: ref_release_from_activity(items, ref, commit),
        )
        if release:
            memo[key] = release
        return release

    def _lease_activity(self) -> dict[tuple[str, str, str, str], Any]:
        """Return this process's memo of found lease activity (#1929 AC3)."""
        return vars(self).setdefault("_found_lease_activity", {})

    def _activity_match(
        self,
        repo: str,
        ref: str,
        match: Callable[[list[dict[str, Any]]], ActivityAnswer | None],
    ) -> ActivityAnswer | None:
        """Return the first page answer `match` gives, newest first (#1929)."""
        for window in ACTIVITY_WINDOWS:
            for page in self.activity_pages(repo, ref, window):
                answer = match(page)
                if answer:
                    return answer
        return None

    def activity_pages(
        self, repo: str, ref: str, window: str = ""
    ) -> Iterator[list[dict[str, Any]]]:
        """Yield the activity of one ref one page at a time, newest first."""
        query = {"ref": ref, "direction": "desc", "per_page": "100"}
        if window:
            query["time_period"] = window
        endpoint = f"repos/{repo}/activity?{urllib.parse.urlencode(query)}"
        while endpoint:
            output = run(
                [
                    "gh",
                    "api",
                    "--include",
                    "-H",
                    "Accept: application/vnd.github+json",
                    endpoint,
                ]
            )
            headers, page = included_page(output, endpoint)
            yield page
            endpoint = next_page_endpoint(headers)

    def pages(self, repo: str, path: str) -> list[dict[str, Any]]:
        """Read and flatten every page of a REST collection."""
        conversation = self.conversation
        if conversation is not None:
            items = conversation.serve(repo, path)
            if items is not None:
                return items
        return self.api_pages(f"repos/{repo}/{path}")

    def login_pages(self, repo: str, path: str) -> list[dict[str, Any]]:
        """Read every page of a REST collection with the gh login."""
        return self.api_pages(f"repos/{repo}/{path}", login=True)

    def graphql(self, query: str, variables: dict[str, str]) -> object:
        """Run one read-only GraphQL query (history check, #1676)."""
        fields = [f"{key}={value}" for key, value in variables.items()]
        arguments = [item for field in fields for item in ("-f", field)]
        return json.loads(
            read_run(
                ["gh", "api", "graphql", "-f", f"query={query}", *arguments]
            )
        )

    def _slurp(self, endpoint: str, *, login: bool = False) -> object:
        """Read every page of one REST endpoint as one JSON list."""
        command = [
            "gh",
            "api",
            "--paginate",
            "--slurp",
            "-H",
            "Accept: application/vnd.github+json",
            endpoint,
        ]
        # Issue #2011: a login read skips the read token and this run's cache.
        if login:
            return json.loads(run(command))
        return self._read(command, endpoint)

    def _send(
        self,
        method: str,
        endpoint: str,
        body: dict[str, object],
        label: str,
        next_step: str = GH_RETRY,
    ) -> dict[str, Any]:
        """Send one JSON write and require an object response."""
        result = json.loads(
            run(
                ["gh", "api", "--method", method, endpoint, "--input", "-"],
                input_text=json.dumps(body),
            )
        )
        if not isinstance(result, dict):
            raise RuntimeError(f"{label}: invalid response. {next_step}.")
        return result

    def api_pages(
        self, endpoint: str, *, login: bool = False
    ) -> list[dict[str, Any]]:
        """Read and flatten every page of any REST collection endpoint."""
        payload = self._slurp(endpoint, login=login)
        if not isinstance(payload, list):
            raise RuntimeError(
                f"GitHub collection {endpoint}: not a list. {GH_RETRY}."
            )
        pages = (
            payload if payload and isinstance(payload[0], list) else [payload]
        )
        items = [item for page in pages for item in page]
        if not all(isinstance(item, dict) for item in items):
            raise RuntimeError(
                f"GitHub collection {endpoint}: invalid entries. {GH_RETRY}."
            )
        return items

    def collection(
        self,
        repo: str,
        path: str,
        key: str,
        response_sha: str | None = None,
    ) -> list[dict[str, Any]]:
        """Read one keyed collection across every REST response page."""
        payload = self._slurp(f"repos/{repo}/{path}")
        if not isinstance(payload, list):
            raise RuntimeError(
                f"GitHub collection {path}: not paginated. {GH_RETRY}."
            )
        items: list[dict[str, Any]] = []
        for page in payload:
            if not isinstance(page, dict) or not isinstance(
                page.get(key), list
            ):
                raise RuntimeError(
                    f"GitHub collection {path}: no {key}. {GH_RETRY}."
                )
            if response_sha is not None and page.get("sha") != response_sha:
                raise RuntimeError(
                    f"GitHub collection {path}: another SHA. {GH_RETRY}."
                )
            entries = page[key]
            if not all(isinstance(item, dict) for item in entries):
                raise RuntimeError(
                    f"GitHub collection {path}: invalid entries. {GH_RETRY}."
                )
            items.extend(entries)
        return items

    def merge(
        self,
        repo: str,
        pr_number: int,
        head_sha: str,
        title: str,
        message: str,
    ) -> dict[str, Any]:
        """Synchronously merge one exact PR head through the REST API."""
        pull = self.get(repo, f"pulls/{pr_number}", fresh=True)
        head = pull.get("head") if isinstance(pull, dict) else None
        if not isinstance(head, dict) or head.get("sha") != head_sha:
            raise RuntimeError(
                f"Pull request #{pr_number}: head moved before the merge. "
                "Rerun check on the new head."
            )
        return self._send(
            "PUT",
            f"repos/{repo}/pulls/{pr_number}/merge",
            {
                "sha": head_sha,
                "merge_method": "squash",
                "commit_title": title,
                "commit_message": message,
            },
            "GitHub merge",
            "Check the PR state on GitHub",
        )

    def comment(self, repo: str, pr_number: int, body: str) -> dict[str, Any]:
        """Create one audit comment."""
        return self._send(
            "POST",
            f"repos/{repo}/issues/{pr_number}/comments",
            {"body": body},
            "GitHub comment",
        )

    def edit_comment(
        self, repo: str, comment_id: int, body: str
    ) -> dict[str, Any]:
        """Replace the body of the lifecycle's one evidence summary."""
        return self._send(
            "PATCH",
            f"repos/{repo}/issues/comments/{comment_id}",
            {"body": body},
            "GitHub comment",
        )

    def close_issue(self, repo: str, issue_number: int) -> dict[str, Any]:
        """Close one validated work Issue as completed."""
        return self._send(
            "PATCH",
            f"repos/{repo}/issues/{issue_number}",
            {"state": "closed", "state_reason": "completed"},
            "GitHub Issue close",
        )


def remote_repository(url: str) -> str:
    """Resolve an origin URL to its GitHub owner/name identity."""
    patterns = (
        r"https://github\.com/([^/]+/[^/]+?)(?:\.git)?$",
        r"ssh://git@github\.com/([^/]+/[^/]+?)(?:\.git)?$",
        r"git@github\.com:([^/]+/[^/]+?)(?:\.git)?$",
    )
    for pattern in patterns:
        match = re.fullmatch(pattern, url)
        if match:
            return match.group(1)
    raise RuntimeError(
        "origin: not the requested github.com repository. Fix the remote."
    )


def ref_pusher_from_activity(
    items: list[dict[str, Any]], ref: str, commit: str
) -> str:
    """Return the one login whose activity pushed `commit` to `ref`, or ""."""
    logins = {
        str((item.get("actor") or {}).get("login") or "")
        for item in items
        if item.get("ref") == ref
        and item.get("after") == commit
        and item.get("activity_type") in LEASE_PUSH_ACTIVITIES
    } - {""}
    if len(logins) > 1:
        raise RuntimeError(
            f"Lease push {ref}: more than one pusher. {LS_LEASES}."
        )
    return next(iter(logins), "")


def ref_release_from_activity(
    items: list[dict[str, Any]], ref: str, commit: str
) -> tuple[str, str] | None:
    """Return who deleted `ref` at `commit` and when, from one page."""
    for item in items:
        if (
            item.get("ref") == ref
            and item.get("before") == commit
            and item.get("activity_type") == "branch_deletion"
        ):
            login = str((item.get("actor") or {}).get("login") or "")
            return login, str(item.get("timestamp") or "")
    return None


def included_page(
    output: str, endpoint: str
) -> tuple[str, list[dict[str, Any]]]:
    """Split `gh api --include` output into its headers and one list page."""
    parts = re.split(r"\r?\n\r?\n", output, maxsplit=1)
    if len(parts) != 2:
        raise RuntimeError(
            f"GitHub collection {endpoint}: no headers. {GH_RETRY}."
        )
    page = json.loads(parts[1])
    if not isinstance(page, list) or not all(
        isinstance(item, dict) for item in page
    ):
        raise RuntimeError(
            f"GitHub collection {endpoint}: invalid entries. {GH_RETRY}."
        )
    return parts[0], page


def next_page_endpoint(headers: str) -> str:
    """Return the gh endpoint of the Link header's next page, or ""."""
    for line in headers.splitlines():
        name, _, value = line.partition(":")
        if name.strip().casefold() != "link":
            continue
        for link in re.finditer(r'<([^>]+)>\s*;\s*rel="([^"]+)"', value):
            if link.group(2) != "next":
                continue
            url = urllib.parse.urlsplit(link.group(1))
            path = url.path.removeprefix("/api/v3").lstrip("/")
            if not path.startswith(("repos/", "repositories/")):
                raise RuntimeError(
                    f"GitHub collection {path}: unexpected next page. "
                    f"{GH_RETRY}."
                )
            return f"{path}?{url.query}" if url.query else path
    return ""


def require_pushed_by(
    github: GitHub, lease: dict[str, Any], commit: str, refs: list[str]
) -> None:
    """Require that the lease actor itself pushed each lease ref (#1596)."""
    for ref in refs:
        pusher = github.ref_pusher(str(lease["repository"]), ref, commit)
        if pusher.casefold() != str(lease["actor"]).casefold():
            raise RuntimeError(
                f"Lease push {ref}: pushed by {pusher}, not "
                f"{lease['actor']}. {LS_LEASES}."
            )


def require_origin(repo: str) -> None:
    """Require local origin to be the requested GitHub repository."""
    origin = remote_repository(run(["git", "remote", "get-url", "origin"]))
    if origin.casefold() != repo.casefold():
        raise RuntimeError(
            "origin: not the requested repository. Fix the remote."
        )


def pr_ref(pr_number: int) -> str:
    """Return the repository-wide lock ref for one pull request."""
    return f"refs/heads/csarc/leases/pr-{pr_number}"


def base_lane_ref(base_ref: str) -> str:
    """Return one collision-resistant lease ref for a destination branch."""
    digest = hashlib.sha256(base_ref.encode()).hexdigest()
    return f"refs/heads/csarc/leases/base-{digest}"


def lease_refs(pull: dict[str, Any], default_branch: str) -> list[str]:
    """Lock the PR and its shared destination lane."""
    del default_branch
    base = pull.get("base") or {}
    base_ref = base.get("ref")
    if not isinstance(base_ref, str) or not base_ref:
        raise RuntimeError(
            f"Pull request: base branch unavailable. {GH_RETRY}."
        )
    return [pr_ref(int(pull["number"])), base_lane_ref(base_ref)]


def live_pull(
    github: GitHub, repo: str, pr_number: int, head_sha: str
) -> dict[str, Any]:
    """Require one open pull request at the exact expected head."""
    payload = github.get(repo, f"pulls/{pr_number}")
    if not isinstance(payload, dict):
        raise RuntimeError(f"Live pull request: invalid response. {GH_RETRY}.")
    head = payload.get("head") or {}
    if (
        payload.get("number") != pr_number
        or payload.get("state") != "open"
        or payload.get("merged") is not False
        or head.get("sha") != head_sha
    ):
        raise RuntimeError(
            "Live pull request: state or head drifted. Recheck it."
        )
    return payload


def branch_sha(github: GitHub, repo: str, branch: str) -> str:
    """Return the exact live commit of one destination branch."""
    payload = github.get(
        repo, f"git/ref/heads/{urllib.parse.quote(branch, safe='')}"
    )
    sha = (
        (payload.get("object") or {}).get("sha")
        if isinstance(payload, dict)
        else None
    )
    if not isinstance(sha, str) or SHA.fullmatch(sha) is None:
        raise RuntimeError(f"Destination branch: ref unavailable. {GH_RETRY}.")
    return sha


def remote_ref(ref: str) -> str | None:
    """Return the exact origin ref SHA, rejecting ambiguous output."""
    output = run(["git", "ls-remote", "--refs", "origin", ref])
    if not output:
        return None
    lines = output.splitlines()
    if len(lines) != 1:
        raise RuntimeError(f"Remote lease ref {ref}: ambiguous. {LS_LEASES}.")
    try:
        sha, observed_ref = lines[0].split("\t", 1)
    except ValueError as error:
        raise RuntimeError(
            f"Remote lease ref {ref}: invalid. {LS_LEASES}."
        ) from error
    if observed_ref != ref or SHA.fullmatch(sha) is None:
        raise RuntimeError(f"Remote lease ref {ref}: invalid. {LS_LEASES}.")
    return sha


def write_json(path: Path, payload: dict[str, object]) -> None:
    """Atomically write evidence without following an output symlink."""
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise RuntimeError(f"Output {path}: not a regular file. Fix the path.")
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(
        dir=path.parent, prefix=f".{path.name}."
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, indent=2, sort_keys=True)
            stream.write("\n")
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def read_lease(path: Path) -> dict[str, Any]:
    """Load structurally valid lease evidence."""
    if path.is_symlink() or not path.is_file():
        raise RuntimeError("Lease evidence: not a regular file. Fix the path.")
    payload = json.loads(path.read_text(encoding="utf-8"))
    if (
        not isinstance(payload, dict)
        or payload.get("schema_version") != LEASE_SCHEMA
    ):
        raise RuntimeError(
            "Lease evidence: invalid schema. Reacquire the lease."
        )
    required = {
        "repository": str,
        "pull_request": int,
        "head_sha": str,
        "head_tree": str,
        "base_ref": str,
        "base_sha": str,
        "default_branch": str,
        "owner": str,
        "actor": str,
        "capability": str,
        "capability_digest": str,
        "acquired_at": str,
        "expires_at": str,
        "lease_commit": str,
        "refs": list,
        "reclaimed_commits": list,
    }
    # Issue #1596: leases no longer post an audit comment; an evidence file
    # written before that keeps its unused `audit_url`, which is dropped.
    payload.pop("audit_url", None)
    if any(
        not isinstance(payload.get(key), kind) for key, kind in required.items()
    ):
        raise RuntimeError("Lease evidence: incomplete. Reacquire the lease.")
    if (
        SHA.fullmatch(payload["head_sha"]) is None
        or SHA.fullmatch(payload["head_tree"]) is None
        or SHA.fullmatch(payload["base_sha"]) is None
        or SHA.fullmatch(payload["lease_commit"]) is None
    ):
        raise RuntimeError("Lease evidence: invalid SHA. Reacquire the lease.")
    if (
        REPOSITORY.fullmatch(payload["repository"]) is None
        or OWNER.fullmatch(payload["owner"]) is None
        or ACTOR.fullmatch(payload["actor"]) is None
        or SHA256.fullmatch(payload["capability"]) is None
        or SHA256.fullmatch(payload["capability_digest"]) is None
        or not payload["base_ref"]
        or not payload["default_branch"]
        or payload["pull_request"] < 1
    ):
        raise RuntimeError(
            "Lease evidence: invalid identity. Reacquire the lease."
        )
    if set(payload) - {RENEWAL_FIELD} != {
        *LEASE_CORE_FIELDS,
        "capability",
        "lease_commit",
    }:
        raise RuntimeError(
            "Lease evidence: unexpected fields. Reacquire the lease."
        )
    if RENEWAL_FIELD in payload and (
        not isinstance(payload[RENEWAL_FIELD], str)
        or SHA.fullmatch(payload[RENEWAL_FIELD]) is None
    ):
        raise RuntimeError(
            "Lease renewal evidence: invalid. Reacquire the lease."
        )
    if (
        hashlib.sha256(payload["capability"].encode()).hexdigest()
        != payload["capability_digest"]
    ):
        raise RuntimeError(
            "Lease capability: remote digest differs. Reacquire the lease."
        )
    if not all(
        isinstance(commit, str) and SHA.fullmatch(commit)
        for commit in payload["reclaimed_commits"]
    ):
        raise RuntimeError(f"Lease reclaim history: invalid. {LS_LEASES}.")
    validate_refs(payload)
    return payload


def validate_refs(lease: dict[str, Any]) -> None:
    """Limit evidence to the PR ref and deterministic destination lane."""
    refs = lease.get("refs")
    expected = [
        pr_ref(int(lease["pull_request"])),
        base_lane_ref(str(lease["base_ref"])),
    ]
    if (
        not isinstance(refs, list)
        or not all(isinstance(ref, str) for ref in refs)
        or refs != expected
    ):
        raise RuntimeError(f"Lease refs: invalid. {LS_LEASES}.")


def lease_core(lease: dict[str, Any]) -> dict[str, object]:
    """Return the exact fields committed as immutable lease evidence."""
    core = {field: lease[field] for field in LEASE_CORE_FIELDS}
    if RENEWAL_FIELD in lease:
        core[RENEWAL_FIELD] = lease[RENEWAL_FIELD]
    return core


def lease_message(lease: dict[str, Any]) -> str:
    """Return the only valid lease commit message."""
    return (
        f"chore: lease PR #{lease['pull_request']}\n\n"
        f"{canonical_json(lease_core(lease))}"
    )


def require_lease(
    github: GitHub,
    lease: dict[str, Any],
    repo: str,
    pr_number: int,
    head_sha: str,
) -> None:
    """Revalidate lease identity, scope, and immutable remote commit."""
    require_origin(repo)
    if (
        lease["repository"].casefold() != repo.casefold()
        or lease["pull_request"] != pr_number
        or lease["head_sha"] != head_sha
    ):
        raise RuntimeError("Lease: not for this pull request. Use its lease.")
    validate_refs(lease)
    if parse_time(lease["expires_at"], "Lease") <= datetime.now(
        UTC
    ) + timedelta(seconds=MIN_OPERATION_SECONDS):
        raise RuntimeError("Lease: expired. Inspect it before release.")
    require_committed_lease(github, lease)
    pull = live_pull(github, repo, pr_number, head_sha)
    repository = github.get(repo, "")
    base = pull.get("base") or {}
    if (
        not isinstance(repository, dict)
        or lease["default_branch"] != repository.get("default_branch")
        or lease["base_ref"] != base.get("ref")
        or lease["base_sha"] != base.get("sha")
        or lease["refs"] != lease_refs(pull, lease["default_branch"])
    ):
        raise RuntimeError(
            "Lease scope: base or destination drifted. Reacquire the lease."
        )
    if branch_sha(github, repo, lease["base_ref"]) != lease["base_sha"]:
        raise RuntimeError("Destination branch: advanced. Update the branch.")


def require_committed_lease(github: GitHub, lease: dict[str, Any]) -> None:
    """Match mutable evidence to its canonical remote commit and refs."""
    capability = str(lease.get("capability", ""))
    digest = hashlib.sha256(capability.encode()).hexdigest()
    if not secrets.compare_digest(digest, str(lease["capability_digest"])):
        raise RuntimeError("Lease capability: invalid. Reacquire the lease.")
    refs = lease["refs"]
    for ref in refs:
        if remote_ref(ref) != lease["lease_commit"]:
            raise RuntimeError(
                f"Lease ownership {ref}: changed or missing. {LS_LEASES}."
            )
    repo = lease["repository"]
    head_sha = lease["head_sha"]
    lease_commit = github.get(repo, f"git/commits/{lease['lease_commit']}")
    head_commit = github.get(repo, f"git/commits/{head_sha}")
    if not isinstance(lease_commit, dict) or not isinstance(head_commit, dict):
        raise RuntimeError(
            f"Remote lease commit: metadata unavailable. {GH_RETRY}."
        )
    parents = lease_commit.get("parents")
    tree = lease_commit.get("tree") or {}
    head_tree = head_commit.get("tree") or {}
    if (
        lease_commit.get("sha") != lease["lease_commit"]
        or lease_commit.get("message") != lease_message(lease)
        or not isinstance(parents, list)
        or [item.get("sha") for item in parents if isinstance(item, dict)]
        != [head_sha]
        or tree.get("sha") != lease["head_tree"]
        or head_tree.get("sha") != lease["head_tree"]
    ):
        raise RuntimeError(f"Remote lease commit: not canonical. {LS_LEASES}.")
    require_pushed_by(github, lease, str(lease["lease_commit"]), refs)


def caller_lease(args: argparse.Namespace, github: GitHub) -> dict[str, Any]:
    """Read the lease evidence and require the caller that acquired it."""
    lease = read_lease(args.lease)
    require_caller(lease, args.owner, getattr(args, "actor", ""), github)
    return lease


def require_caller(
    lease: dict[str, Any], owner: str, actor: str, github: GitHub
) -> None:
    """Require the task owner and actor that acquired the lease."""
    if lease["owner"] != owner:
        raise RuntimeError(
            "Lifecycle lease: held by another owner. Use your lease."
        )
    if str(lease["actor"]).casefold() != github.viewer(actor).casefold():
        raise RuntimeError(
            "GitHub actor: changed after the lease. Reacquire the lease."
        )


def release_refs(lease: dict[str, Any], refs: list | None = None) -> None:
    """Delete only refs that still point at this exact lease commit."""
    validate_refs(lease)
    commit = lease["lease_commit"]
    refs = refs or lease["refs"]
    command = ["git", "push", "--atomic", "--porcelain"]
    command.extend(f"--force-with-lease={ref}:{commit}" for ref in refs)
    command.append("origin")
    command.extend(f":{ref}" for ref in refs)
    run(command)


def confirm_refs(lease: dict[str, Any]) -> None:
    """CAS every lease ref immediately before the merge mutation."""
    validate_refs(lease)
    if parse_time(lease["expires_at"], "Lease") <= datetime.now(UTC):
        raise RuntimeError(
            "Lease: expired before the merge. Reacquire the lease."
        )
    commit = lease["lease_commit"]
    create_refs(commit, lease["refs"], dict.fromkeys(lease["refs"], commit))


def create_refs(
    commit: str,
    refs: list[str],
    expected: dict[str, str | None] | None = None,
) -> None:
    """Atomically create absent lease refs without overwriting a winner."""
    expected = expected or {ref: None for ref in refs}
    command = ["git", "push", "--atomic", "--porcelain"]
    command.extend(
        f"--force-with-lease={ref}:{expected.get(ref) or ''}" for ref in refs
    )
    command.append("origin")
    command.extend(f"{commit}:{ref}" for ref in refs)
    try:
        run(command)
    except CommandError:
        # Issue #1356: a push can land although the client reports failure.
        if any(remote_ref(ref) != commit for ref in refs):
            raise


def expired_remote_lease(
    github: GitHub, repo: str, commit_sha: str, held_ref: str, owner: str = ""
) -> dict[str, Any]:
    """Validate one canonical expired lease before an atomic reclaim."""
    core = canonical_remote_lease(github, repo, commit_sha, held_ref)
    left = parse_time(core["expires_at"], "Existing lease") - datetime.now(UTC)
    if left.total_seconds() > 0:
        raise RuntimeError(
            f"PR lifecycle lease: owner '{owner}' holds it for "
            f"{int(left.total_seconds())} more seconds. If you lost its "
            f"evidence file, run 'pr_lifecycle.py recover --repo {repo} "
            f"--pr-number {core['pull_request']} --head-sha "
            f"{core['head_sha']} --owner {owner}'."
            if core["owner"] == owner
            else "PR lifecycle lease: held by another owner. Wait for its "
            "release."
        )
    return core


def recover(args: argparse.Namespace, github: GitHub) -> None:
    """Release this caller's live lease after its evidence file is lost."""
    require_origin(args.repo)
    ref = pr_ref(args.pr_number)
    commit = remote_ref(ref)
    if commit is None:
        raise RuntimeError("Lease: none for this pull request. Acquire one.")
    lease = {
        **canonical_remote_lease(github, args.repo, commit, ref),
        "lease_commit": commit,
    }
    if not (landed := merged_pull(github, lease)):
        live_pull(github, args.repo, args.pr_number, args.head_sha)
    if (
        lease["owner"] != args.owner
        or lease["actor"].casefold() != github.viewer(args.actor).casefold()
        or lease["head_sha"] != args.head_sha
    ):
        raise RuntimeError(
            "Lease: owner, actor, or head differs. Wait for its release."
        )
    keep = [r for r in lease["refs"] if remote_ref(r) == commit]
    sys.stdout.write(
        f"NOTICE: Lease {commit} of '{args.owner}' expires "
        f"{lease['expires_at']}. Recovery deletes {' '.join(keep)}; skips "
        f"{' '.join(set(lease['refs']) - set(keep)) or 'none'}.\n"
    )
    if not args.apply:
        sys.stdout.write("NOTICE: Dry run only. Rerun with '--apply'.\n")
        return
    if landed:
        close_merged(github, lease, landed)
    release_refs(lease, keep)
    sys.stdout.write("OK: Lease released. Acquire a new lease.\n")


def merged_pull(github: GitHub, lease: dict[str, Any]) -> dict[str, Any] | None:
    """Return the merge commit of the leased head and tree, or None if open."""
    repo = lease["repository"]
    pull = github.get(repo, f"pulls/{lease['pull_request']}")
    if not isinstance(pull, dict) or not pull.get("merged"):
        return None
    commit = github.get(repo, f"git/commits/{pull['merge_commit_sha']}")
    if not isinstance(commit, dict) or [
        pull["head"]["sha"],
        commit["tree"]["sha"],
    ] != [lease["head_sha"], lease["head_tree"]]:
        raise RuntimeError("Merged PR: another head or tree. Inspect it.")
    return commit


def close_merged(
    github: GitHub, lease: dict[str, Any], commit: dict[str, Any]
) -> None:
    """Mark the attempt summary the merge commit cites as merged."""
    repo = lease["repository"]
    trailers = dict(merge_trace.parse_trailers(str(commit.get("message"))))
    for item in github.pages(
        repo, f"issues/{lease['pull_request']}/comments?per_page=100"
    ):
        with contextlib.suppress(merge_trace.EvidenceError):
            summary = merge_trace.parse_summary(str(item.get("body")))
            url = str(item.get("html_url"))
            if summary.status == "attempt" and summary.record[
                "digest"
            ] == trailers.get("CSARC-Evidence-SHA256"):
                github.edit_comment(
                    repo,
                    comment_id(url),
                    merge_trace.summary_comment(
                        summary.record,
                        summary.data,
                        "merged",
                        [
                            f"merge-trace: result=traced merge={commit['sha']}"
                            f" evidence={url} closeout=readback"
                        ],
                    ),
                )


def canonical_remote_lease(
    github: GitHub, repo: str, commit_sha: str, held_ref: str
) -> dict[str, Any]:
    """Validate one remote lease commit's canonical message, parent, tree."""
    payload = github.get(repo, f"git/commits/{commit_sha}")
    if not isinstance(payload, dict) or payload.get("sha") != commit_sha:
        raise RuntimeError(f"Existing lease commit: unavailable. {GH_RETRY}.")
    message = payload.get("message")
    try:
        if not isinstance(message, str) or "\n\n" not in message:
            raise ValueError
        core = json.loads(message.split("\n\n", 1)[1])
        if (
            not isinstance(core, dict)
            or set(core) - {RENEWAL_FIELD} != set(LEASE_CORE_FIELDS)
            or (
                RENEWAL_FIELD in core
                and SHA.fullmatch(str(core[RENEWAL_FIELD])) is None
            )
            or core.get("schema_version") != LEASE_SCHEMA
            or str(core.get("repository", "")).casefold() != repo.casefold()
            or not isinstance(core.get("pull_request"), int)
            or int(core["pull_request"]) < 1
            or OWNER.fullmatch(str(core.get("owner", ""))) is None
            or ACTOR.fullmatch(str(core.get("actor", ""))) is None
            or not isinstance(core.get("refs"), list)
            or held_ref not in core["refs"]
            or not isinstance(core.get("reclaimed_commits"), list)
            or not all(
                isinstance(commit, str) and SHA.fullmatch(commit)
                for commit in core["reclaimed_commits"]
            )
            or SHA.fullmatch(str(core.get("head_sha", ""))) is None
            or SHA.fullmatch(str(core.get("head_tree", ""))) is None
            or SHA.fullmatch(str(core.get("base_sha", ""))) is None
            or SHA256.fullmatch(str(core.get("capability_digest", ""))) is None
            or message != lease_message(core)
        ):
            raise ValueError
        validate_refs(core)
        acquired_at = parse_time(core.get("acquired_at"), "Existing lease")
        expires_at = parse_time(core.get("expires_at"), "Existing lease")
        ttl = (expires_at - acquired_at).total_seconds()
        if not 60 <= ttl <= MAX_TTL_SECONDS:
            raise ValueError
    except (KeyError, RuntimeError, ValueError) as error:
        raise RuntimeError(
            f"Existing lease commit: not canonical. {LS_LEASES}."
        ) from error
    parents = payload.get("parents")
    tree = payload.get("tree") or {}
    head = github.get(repo, f"git/commits/{core['head_sha']}")
    if (
        not isinstance(parents, list)
        or [item.get("sha") for item in parents if isinstance(item, dict)]
        != [core["head_sha"]]
        or tree.get("sha") != core["head_tree"]
        or not isinstance(head, dict)
        or (head.get("tree") or {}).get("sha") != core["head_tree"]
    ):
        raise RuntimeError(
            f"Existing lease commit: invalid parent or tree. {LS_LEASES}."
        )
    return core


RENEWAL_IDENTITY_FIELDS = (
    "repository",
    "pull_request",
    "head_sha",
    "head_tree",
    "base_ref",
    "base_sha",
    "default_branch",
    "owner",
    "actor",
    "capability_digest",
    "refs",
)


def chain_entry(lease: dict[str, Any], commit: str) -> dict[str, object]:
    """Return one lease-chain record entry without the raw capability."""
    return {
        "commit": commit,
        "event": "renew" if RENEWAL_FIELD in lease else "acquire",
        "acquired_at": lease["acquired_at"],
        "expires_at": lease["expires_at"],
        "pushed_by": lease["actor"],
    }


def lease_chain(github: GitHub, lease: dict[str, Any]) -> list[dict[str, Any]]:
    """Return the validated lease chain of one lease, oldest first."""
    repo = str(lease["repository"])
    held = pr_ref(int(lease["pull_request"]))
    entries = [chain_entry(lease, str(lease.get("lease_commit") or ""))]
    current: dict[str, Any] = lease
    for _ in range(MAX_RENEWAL_CHAIN):
        predecessor_sha = current.get(RENEWAL_FIELD)
        if predecessor_sha is None:
            return entries[::-1]
        predecessor = canonical_remote_lease(
            github, repo, str(predecessor_sha), held
        )
        if any(
            predecessor.get(field) != lease[field]
            for field in RENEWAL_IDENTITY_FIELDS
        ):
            raise RuntimeError(
                "Lease renewal chain: identity changed. Acquire a fresh lease."
            )
        renewed_at = parse_time(current["acquired_at"], "Lease")
        started_at = parse_time(predecessor["acquired_at"], "Renewed lease")
        if not started_at < renewed_at:
            raise RuntimeError(
                "Lease renewal chain: out of order. Acquire a fresh lease."
            )
        require_pushed_by(github, lease, str(predecessor_sha), [held])
        entry = chain_entry(predecessor, str(predecessor_sha))
        released = github.ref_release(repo, held, str(predecessor_sha))
        if released is not None:
            entry["released_by"], entry["released_at"] = released
        entries.append(entry)
        current = predecessor
    raise RuntimeError("Lease renewal chain: too long. Acquire a fresh lease.")


def authorization_anchor(github: GitHub, lease: dict[str, Any]) -> datetime:
    """Return the earliest time an exact-head authorization may carry."""
    return parse_time(lease_chain(github, lease)[0]["acquired_at"], "Lease")


def lease_chain_record(
    github: GitHub, lease: dict[str, Any]
) -> dict[str, object]:
    """Return the lease chain and its digest for the delivery record."""
    entries = lease_chain(github, lease)
    digest = hashlib.sha256(canonical_json(entries).encode()).hexdigest()
    return {"entries": entries, "digest": f"sha256:{digest}"}


def renewable_lease(
    args: argparse.Namespace, github: GitHub
) -> dict[str, Any] | None:
    """Return the lease an explicit `--renew` continues, if any."""
    path = getattr(args, "renew", None)
    if path is None:
        return None
    previous = read_lease(path)
    require_caller(previous, args.owner, getattr(args, "actor", ""), github)
    commit = str(previous["lease_commit"])
    try:
        if (
            previous["repository"].casefold() != args.repo.casefold()
            or previous["pull_request"] != args.pr_number
            or previous["head_sha"] != args.head_sha
        ):
            raise RuntimeError("Lease: another PR or head. Use its lease.")
        observed = {remote_ref(ref) for ref in previous["refs"]}
        if observed == {commit} and parse_time(
            previous["expires_at"], "Lease"
        ) > datetime.now(UTC) + timedelta(seconds=MIN_OPERATION_SECONDS):
            require_lease(
                github, previous, args.repo, args.pr_number, args.head_sha
            )
            return previous
        if not observed <= {None, commit}:
            raise RuntimeError(f"Lease ownership: changed. {LS_LEASES}.")
        held = pr_ref(args.pr_number)
        if canonical_remote_lease(
            github, args.repo, commit, held
        ) != lease_core(previous):
            raise RuntimeError(f"Remote lease commit: differs. {LS_LEASES}.")
        require_pushed_by(github, previous, commit, [held])
    except RuntimeError as error:
        raise RuntimeError(
            f"Lease renewal: failed ({error}). Release it, acquire a fresh "
            "lease, and reauthorize the exact head."
        ) from error
    return previous


def acquire(args: argparse.Namespace, github: GitHub) -> None:  # noqa: C901
    """Atomically acquire, or explicitly renew, the PR and lane refs."""
    if SHA.fullmatch(args.head_sha) is None:
        raise RuntimeError(
            "Head SHA: not 40 lowercase hex characters. Pass 'git rev-parse "
            "HEAD'."
        )
    if OWNER.fullmatch(args.owner) is None:
        raise RuntimeError(
            "Owner: not a stable task or human ID. Pass --owner task/<name>."
        )
    if not 60 <= args.ttl_seconds <= MAX_TTL_SECONDS:
        raise RuntimeError(
            f"Lease TTL: out of range. Use 60 to {MAX_TTL_SECONDS} seconds."
        )
    require_origin(args.repo)
    previous = renewable_lease(args, github)
    pull = live_pull(github, args.repo, args.pr_number, args.head_sha)
    repository = github.get(args.repo, "")
    if not isinstance(repository, dict) or not isinstance(
        repository.get("default_branch"), str
    ):
        raise RuntimeError(
            f"Repository: default branch unavailable. {GH_RETRY}."
        )
    refs = lease_refs(pull, repository["default_branch"])
    base = pull.get("base") or {}
    if (
        not isinstance(base.get("ref"), str)
        or SHA.fullmatch(str(base.get("sha", ""))) is None
    ):
        raise RuntimeError(
            f"Pull request: base identity unavailable. {GH_RETRY}."
        )
    if branch_sha(github, args.repo, base["ref"]) != base["sha"]:
        raise RuntimeError(
            "Pull request: base differs from its destination ref. Run 'git "
            "fetch origin'."
        )
    observed = {ref: remote_ref(ref) for ref in refs}
    if previous is not None:
        if refs != previous["refs"] or any(
            existing not in {None, previous["lease_commit"]}
            for existing in observed.values()
        ):
            raise RuntimeError(
                f"Lease ownership: changed before renewal. {LS_LEASES}."
            )
    else:
        for ref, existing in observed.items():
            if existing is not None:
                expired_remote_lease(
                    github, args.repo, existing, ref, args.owner
                )
    acquired = datetime.now(UTC)
    tree = run(["git", "rev-parse", f"{args.head_sha}^{{tree}}"])
    capability = (
        str(previous["capability"])
        if previous is not None
        else secrets.token_hex(32)
    )
    core: dict[str, object] = {
        "schema_version": LEASE_SCHEMA,
        "repository": args.repo,
        "pull_request": args.pr_number,
        "head_sha": args.head_sha,
        "head_tree": tree,
        "base_ref": base["ref"],
        "base_sha": base["sha"],
        "default_branch": repository["default_branch"],
        "owner": args.owner,
        "actor": github.viewer(getattr(args, "actor", "")),
        "capability_digest": hashlib.sha256(capability.encode()).hexdigest(),
        "acquired_at": acquired.isoformat().replace("+00:00", "Z"),
        "expires_at": (acquired + timedelta(seconds=args.ttl_seconds))
        .isoformat()
        .replace("+00:00", "Z"),
        "refs": refs,
        "reclaimed_commits": []
        if previous is not None
        else sorted(
            {commit for commit in observed.values() if commit is not None}
        ),
    }
    if previous is not None:
        if any(
            core[field] != previous[field] for field in RENEWAL_IDENTITY_FIELDS
        ):
            raise RuntimeError(
                "Lease renewal: identity changed. Acquire a fresh lease."
            )
        core[RENEWAL_FIELD] = previous["lease_commit"]
    commit_env = os.environ.copy()
    commit_env.update(
        {
            "GIT_AUTHOR_NAME": "CSARC PR lifecycle lease",
            "GIT_AUTHOR_EMAIL": "pr-lifecycle@invalid.example",
            "GIT_COMMITTER_NAME": "CSARC PR lifecycle lease",
            "GIT_COMMITTER_EMAIL": "pr-lifecycle@invalid.example",
        }
    )
    commit = run(
        ["git", "commit-tree", tree, "-p", args.head_sha],
        input_text=f"{lease_message(core)}\n",
        env=commit_env,
    )
    if SHA.fullmatch(commit) is None:
        raise RuntimeError(
            "Lease commit: Git created an invalid one. Run 'pr_lifecycle.py "
            "acquire' again."
        )
    create_refs(commit, refs, observed)
    evidence = {**core, "capability": capability, "lease_commit": commit}
    try:
        # Issue #1596: no public comment; GitHub's record of who pushed the
        # refs binds the lease to the actor instead.
        require_pushed_by(github, evidence, commit, refs)
        write_json(args.output, evidence)
    except Exception:
        if previous is not None and set(observed.values()) == {
            previous["lease_commit"]
        }:
            # Restore the previous lease rather than dropping it.
            create_refs(
                str(previous["lease_commit"]),
                refs,
                {ref: commit for ref in refs},
            )
        else:
            release_refs(evidence)
        raise
    if previous is None:
        warn_prior_authorization(github, evidence)


def warn_prior_authorization(github: GitHub, lease: dict[str, Any]) -> None:
    """Say when a fresh lease strands an earlier exact-head authorization."""
    try:
        prior = find_exact_head_authorization(
            github,
            str(lease["repository"]),
            int(lease["pull_request"]),
            str(lease["head_sha"]),
        )
    except RuntimeError as error:
        sys.stderr.write(
            f"WARNING: Earlier authorizations: not checked ({error}). "
            "Check the PR comments by hand.\n"
        )
        return
    if prior is None or parse_time(
        prior.get("created_at"), "Authorization"
    ) >= parse_time(lease["acquired_at"], "Lease"):
        return
    sys.stderr.write(
        "WARNING: Authorization "
        f"{prior.get('html_url') or 'comment'}: predates this fresh lease, "
        "so it is void. Post a new one; next time keep the lease chain with "
        "'acquire --renew <old lease.json>', even after it expired or was "
        "released.\n"
    )


def live_repository_role(github: GitHub, repo: str, login: str) -> str:
    """Return the live repository `role_name` of one user, or `unknown`."""
    try:
        permission = github.get(
            repo,
            f"collaborators/{urllib.parse.quote(login, safe='')}/permission",
        )
    except RuntimeError:
        return "unknown"
    if not isinstance(permission, dict):
        return "unknown"
    user = permission.get("user")
    role = permission.get("role_name")
    if (
        not isinstance(user, dict)
        or str(user.get("login") or "").casefold() != login.casefold()
        or not isinstance(role, str)
        or not role
    ):
        return "unknown"
    return role


def is_maintainer(github: GitHub, repo: str, login: str) -> bool:
    """Return whether a live `role_name` is `maintain` or `admin`."""
    return live_repository_role(github, repo, login) in MAINTAINER_PERMISSIONS


def authorization(
    github: GitHub, repo: str, pr_number: int, head_sha: str, url: str
) -> dict[str, Any]:
    """Require a maintainer authorization bound to the exact PR head."""
    parsed = urllib.parse.urlparse(url)
    expected_path = f"/{repo}/pull/{pr_number}"
    if (
        parsed.scheme != "https"
        or parsed.netloc.casefold() != "github.com"
        or parsed.path.casefold() != expected_path.casefold()
        or re.fullmatch(r"issuecomment-(\d+)", parsed.fragment) is None
    ):
        raise RuntimeError(
            "Authorization URL: not a comment on this PR. Fix the URL."
        )
    comment_id = parsed.fragment.removeprefix("issuecomment-")
    payload = github.get(repo, f"issues/comments/{comment_id}")
    if not isinstance(payload, dict):
        raise RuntimeError(
            f"Authorization comment: invalid response. {GH_RETRY}."
        )
    body = payload.get("body")
    user = payload.get("user") or {}
    expected_body = authorization_statement(repo, pr_number, head_sha)
    if (
        payload.get("html_url") != url
        or not str(payload.get("issue_url", "")).endswith(
            f"/issues/{pr_number}"
        )
        or not isinstance(user.get("login"), str)
        or user.get("type") != "User"
        or normalized_comment_body(body) != expected_body
    ):
        raise RuntimeError(
            "Authorization: not an exact maintainer statement. Run "
            "'pr_lifecycle.py authorization-template'."
        )
    if not is_maintainer(github, repo, user["login"]):
        raise RuntimeError(
            "Authorization actor: no maintainer permission. Ask a maintainer."
        )
    parse_time(payload.get("created_at"), "Authorization")
    return payload


def find_exact_head_authorization(
    github: GitHub,
    repo: str,
    pr_number: int,
    head_sha: str,
    *,
    require_admin: bool = False,
) -> dict[str, Any] | None:
    """Return the newest exact-head maintainer authorization, if one exists."""
    expected_body = authorization_statement(repo, pr_number, head_sha)
    comments = github.pages(repo, f"issues/{pr_number}/comments?per_page=100")
    candidates: list[dict[str, Any]] = []
    for payload in comments:
        if not isinstance(payload, dict):
            continue
        user = payload.get("user") or {}
        if (
            normalized_comment_body(payload.get("body")) != expected_body
            or not isinstance(user.get("login"), str)
            or user.get("type") != "User"
        ):
            continue
        role = live_repository_role(github, repo, str(user["login"]))
        if role != "admin" and (
            require_admin or role not in MAINTAINER_PERMISSIONS
        ):
            continue
        if not isinstance(payload.get("created_at"), str):
            continue
        candidates.append(payload)
    if not candidates:
        return None
    return max(
        candidates,
        key=lambda item: parse_time(item.get("created_at"), "Authorization"),
    )


def normalized_comment_body(body: object) -> str | None:
    """Return a comment body with web-UI line endings and padding removed."""
    if not isinstance(body, str):
        return None
    return body.replace("\r\n", "\n").strip()


def authorization_statement(repo: str, pr_number: int, head_sha: str) -> str:
    """Return the exact affirmative authorization accepted by the tool."""
    binding = {
        "repository": repo,
        "pull_request": pr_number,
        "head_sha": head_sha,
    }
    return (
        "PR lifecycle merge authorization\n\n"
        f"`{canonical_json(binding)}`\n\n"
        "I authorize this exact pull request head for one merge attempt."
    )


def open_work_issue(
    github: GitHub,
    repo: str,
    pull: dict[str, Any],
    issue_number: int,
    route: str,
) -> dict[str, Any]:
    """Require the PR to close only its open work Issue, and return it."""
    closing_issues = [
        int(value)
        for value in CLOSING_ISSUE.findall(str(pull.get("body") or ""))
    ]
    if closing_issues != [issue_number]:
        raise RuntimeError(f"{route}: does not close its Issue. Fix the body.")
    issue = github.get(repo, f"issues/{issue_number}")
    if (
        not isinstance(issue, dict)
        or type(issue.get("number")) is not int
        or issue["number"] != issue_number
        or issue.get("pull_request") is not None
        or issue.get("state") != "open"
    ):
        raise RuntimeError(f"{route} Issue: not open. Reopen it.")
    return issue


def require_routine_route(  # noqa: C901
    github: GitHub,
    repo: str,
    lease: dict[str, Any],
    pull: dict[str, Any],
) -> str:
    """Require a same-repository Issue or exact current-main sync route."""
    base_ref = (pull.get("base") or {}).get("ref")
    head = pull.get("head")
    if not isinstance(head, dict):
        raise RuntimeError(
            "Routine pull request: invalid head. Fix the branch."
        )
    head_ref = head.get("ref")
    head_repo_payload = head.get("repo")
    head_repo = (
        head_repo_payload.get("full_name")
        if isinstance(head_repo_payload, dict)
        else None
    )
    if base_ref == lease["default_branch"]:
        raise RuntimeError(
            "Routine fallback: forbidden on default-branch routes. Use review."
        )
    if (
        not isinstance(base_ref, str)
        or DELIVERY_BRANCH.fullmatch(base_ref) is None
        or not isinstance(head_ref, str)
        or not isinstance(head_repo, str)
        or head_repo.casefold() != repo.casefold()
    ):
        raise RuntimeError(
            "Routine fallback: needs a same-repository delivery route. Push "
            "the branch here."
        )
    work = ISSUE_WORK_BRANCH.fullmatch(head_ref)
    if work:
        issue = open_work_issue(
            github, repo, pull, int(work.group(1)), "Routine work branch"
        )
        delivery = DELIVERY_BRANCH.fullmatch(base_ref)
        expected_milestone = int(delivery.group(1)) if delivery else None
        milestone = issue.get("milestone")
        if milestone is None:
            actual_milestone = None
        elif (
            isinstance(milestone, dict) and type(milestone.get("number")) is int
        ):
            actual_milestone = milestone["number"]
        else:
            raise RuntimeError(
                "Routine work branch Issue: invalid Milestone. Set its "
                "Milestone."
            )
        if actual_milestone != expected_milestone:
            raise RuntimeError(
                "Routine work Issue: Milestone differs from the base. Retarget "
                "the PR."
            )
        return "issue"
    main_sha = branch_sha(github, repo, str(lease["default_branch"]))
    require_milestones()
    head_sha = head.get("sha")
    base_sha = (pull.get("base") or {}).get("sha")
    if (
        not isinstance(head_sha, str)
        or SHA.fullmatch(head_sha) is None
        or not isinstance(base_sha, str)
        or SHA.fullmatch(base_sha) is None
    ):
        raise RuntimeError(
            "Routine sync commit: invalid identity. Recreate the sync branch "
            "from main."
        )
    source = main_sha
    if head_ref != promotion_gate.delivery_sync.sync_branch_name(
        base_ref, main_sha
    ):
        # Issue #1745: a sync may merge an earlier main commit.
        source = earlier_main_source(
            github, repo, base_ref, head_ref, head_sha, main_sha
        )
    if not sync_compare(github, repo, source, head_sha):
        raise RuntimeError("Routine sync head: lacks current main. Merge main.")
    if sync_parents(github, repo, head_sha) != [base_sha, source]:
        raise RuntimeError(
            "Routine sync head: not main merged into the base. Recreate the "
            "sync branch from main."
        )
    return "sync"


def sync_compare(github: GitHub, repo: str, older: str, newer: str) -> bool:
    """Return whether `newer` contains the exact `older` commit."""
    comparison = github.get(
        repo,
        f"compare/{urllib.parse.quote(older, safe='')}..."
        f"{urllib.parse.quote(newer, safe='')}",
    )
    status = comparison.get("status") if isinstance(comparison, dict) else None
    if not isinstance(status, str):
        raise RuntimeError(f"Routine sync: invalid comparison. {GH_RETRY}.")
    return promotion_gate.delivery_sync.includes_main(status)


def sync_parents(github: GitHub, repo: str, head_sha: str) -> list[object]:
    """Return the parent SHAs of one sync head, in order."""
    commit = github.get(repo, f"git/commits/{head_sha}")
    parents = commit.get("parents") if isinstance(commit, dict) else None
    return (
        [item.get("sha") for item in parents if isinstance(item, dict)]
        if isinstance(parents, list)
        else []
    )


def earlier_main_source(
    github: GitHub,
    repo: str,
    base_ref: str,
    head_ref: str,
    head_sha: str,
    main_sha: str,
) -> str:
    """Return the earlier main commit that one sync head names (#1745)."""
    parents = sync_parents(github, repo, head_sha)
    source = parents[1] if len(parents) == 2 else None
    if (
        not isinstance(source, str)
        or SHA.fullmatch(source) is None
        or head_ref
        != promotion_gate.delivery_sync.sync_branch_name(base_ref, source)
    ):
        raise RuntimeError(
            "Routine fallback: needs a work branch or a main sync branch. "
            "Fix the head."
        )
    if not sync_compare(github, repo, source, main_sha):
        raise RuntimeError(
            "Routine sync source: not on main. Recreate the sync branch from "
            "main."
        )
    return source


def require_default_branch_issue_route(
    github: GitHub,
    repo: str,
    lease: dict[str, Any],
    pull: dict[str, Any],
) -> None:
    """Require a same-repository, Milestone-less Issue route into default."""
    head = pull.get("head")
    if not isinstance(head, dict):
        raise RuntimeError(
            "Routine pull request: invalid head. Fix the branch."
        )
    head_ref = head.get("ref")
    head_repo_payload = head.get("repo")
    head_repo = (
        head_repo_payload.get("full_name")
        if isinstance(head_repo_payload, dict)
        else None
    )
    if (
        not isinstance(head_repo, str)
        or head_repo.casefold() != repo.casefold()
    ):
        raise RuntimeError(
            "Stable route: head is in another repository. Push the branch here."
        )
    work = ISSUE_WORK_BRANCH.fullmatch(str(head_ref)) if head_ref else None
    if work is None:
        raise RuntimeError(
            "Stable route: head is not an Issue work branch. Use "
            "type/<Issue>-<slug>."
        )
    issue = open_work_issue(
        github, repo, pull, int(work.group(1)), "Stable route"
    )
    if issue.get("milestone") is not None:
        raise RuntimeError("Stable route Issue: has a Milestone. Remove it.")


def require_authorized_route(
    github: GitHub,
    repo: str,
    lease: dict[str, Any],
    pull: dict[str, Any],
) -> None:
    """Require a route that one admins exact-head authorization may merge."""
    # Issue #1655: the admin-bypass routes (#918, #1064) carry over to the
    # admins self-authorization without the marker. A release or promotion
    # head into the default branch is in this repository; any other head
    # into it is a live Milestone-less Issue work branch; another base takes
    # only a routine Issue or sync route.
    base_ref = (pull.get("base") or {}).get("ref")
    if base_ref == lease["default_branch"]:
        head = pull.get("head") or {}
        head_ref = str(head.get("ref") or "")
        labels = names(pull)
        kind = main_route_kind(str(base_ref), head_ref, labels)
        if RELEASE_BRANCH.fullmatch(head_ref) or kind == "milestone":
            head_repo = head.get("repo") or {}
            head_repo_name = str(head_repo.get("full_name") or "")
            if head_repo_name.casefold() != repo.casefold():
                raise RuntimeError(
                    "Authorized route: release or promotion head is in "
                    "another repository. Push the branch here."
                )
            return
        require_default_branch_issue_route(github, repo, lease, pull)
        return
    route = require_routine_route(github, repo, lease, pull)
    if route not in {"issue", "sync"}:
        raise RuntimeError(
            "Authorized route: routine Issue or sync routes only. Use review."
        )


def unresolved_blocker(comments: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Return the latest unresolved merge-blocker marker."""
    latest_blocker: tuple[datetime, dict[str, Any]] | None = None
    latest_resolution: datetime | None = None
    for comment in comments:
        created = parse_time(comment.get("created_at"), "Comment")
        body = str(comment.get("body") or "").lstrip()
        if comment.get("author_association") not in MAINTAINER_ASSOCIATIONS:
            continue
        if BLOCKER_RESOLVED.search(body) and (
            latest_resolution is None or created > latest_resolution
        ):
            latest_resolution = created
        elif BLOCKER.search(body) and (
            latest_blocker is None or created >= latest_blocker[0]
        ):
            latest_blocker = (created, comment)
    if latest_blocker is None:
        return None
    if latest_resolution is not None and latest_resolution > latest_blocker[0]:
        return None
    return latest_blocker[1]


def current_reviews(
    reviews: list[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Return each reviewer's current decisive review."""
    current: dict[str, dict[str, Any]] = {}
    ordered = sorted(
        reviews,
        key=lambda item: (
            parse_time(item.get("submitted_at"), "Review")
            if item.get("submitted_at")
            else datetime.min.replace(tzinfo=UTC)
        ),
    )
    for review in ordered:
        user = review.get("user") or {}
        login = user.get("login")
        if not isinstance(login, str) or not review.get("submitted_at"):
            continue
        reviewer = login.casefold()
        state = str(review.get("state") or "")
        if state in {"APPROVED", "CHANGES_REQUESTED", "DISMISSED"}:
            current[reviewer] = review
    return current


def effective_protection(
    github: GitHub,
    repo: str,
    branch: str,
    reviewed_merge: bool = False,
    copilot_mode: bool = False,
    local_mode: bool = False,
    local_fallback: bool = False,
    dependabot_route: bool = False,
) -> tuple[str, str, set[tuple[str, int]], bool, bool]:
    """Prove review and check enforcement for an exact-head merge."""
    result = _effective_protection(
        github,
        repo,
        branch,
        reviewed_merge,
        copilot_mode,
        local_mode,
        local_fallback,
        dependabot_route,
    )
    if local_mode and result[0] == "unknown":
        return "inconclusive", result[1], set(), False, False
    return result


# Issue #1210: GitHub's exact answer when a private repository on the Free
# plan asks for branch rules; the plan cannot hold a Ruleset at all.
RULES_PLAN_UNSUPPORTED = (
    "Upgrade to GitHub Pro or make this repository public to enable this "
    "feature. (HTTP 403)"
)


def rules_plan_unsupported(error: RuntimeError) -> bool:
    """Return whether a rules read failed only because the plan lacks it."""
    # Issue #1293: compare the raw `gh` output, never the wrapped text.
    return (
        isinstance(error, CommandError)
        and error.detail == f"gh: {RULES_PLAN_UNSUPPORTED}"
    )


def malformed_check(item: object) -> bool:
    """Return whether one required-check entry lacks its context or app."""
    return (
        not isinstance(item, dict)
        or not isinstance(item.get("context"), str)
        or not item["context"]
        or type(item.get("integration_id")) is not int
        or item["integration_id"] <= 0
    )


def _effective_protection(  # noqa: C901
    github: GitHub,
    repo: str,
    branch: str,
    reviewed_merge: bool,
    copilot_mode: bool,
    local_mode: bool,
    local_fallback: bool,
    dependabot_route: bool,
) -> tuple[str, str, set[tuple[str, int]], bool, bool]:
    """Classify the effective Ruleset shape for `effective_protection`."""
    try:
        rules = github.get(
            repo, f"rules/branches/{urllib.parse.quote(branch, safe='')}"
        )
    except RuntimeError as error:
        if not rules_plan_unsupported(error):
            return "unknown", str(error), set(), False, False
        # Issue #1210: the plan has no Ruleset, so the branch has none and
        # only the lifecycle merge rules (#1653) may still let it merge.
        return (
            "none",
            "this private repository's GitHub plan does not support "
            "Rulesets, so no Ruleset enforces review or required checks",
            set(),
            False,
            False,
        )
    if not isinstance(rules, list) or not all(
        isinstance(item, dict) for item in rules
    ):
        return (
            "unknown",
            "effective branch rules are unavailable",
            set(),
            False,
            False,
        )
    pull_rules = [item for item in rules if item.get("type") == "pull_request"]
    check_rules = [
        item for item in rules if item.get("type") == "required_status_checks"
    ]
    if not pull_rules and not check_rules:
        # Issue #1076: a complete read with no review or check rule means
        # the platform enforces nothing; only the lifecycle merge rules
        # in `merge_snapshot` (#1653) may still let lifecycle merge.
        return (
            "none",
            "no Ruleset enforces review or required checks on this branch",
            set(),
            False,
            False,
        )
    if any(
        not isinstance(item.get("parameters"), dict)
        for item in pull_rules + check_rules
    ):
        return (
            "unknown",
            "effective rule parameters are malformed",
            set(),
            False,
            False,
        )
    pull = [item["parameters"] for item in pull_rules]
    checks = [item["parameters"] for item in check_rules]
    review_flags = (
        "dismiss_stale_reviews_on_push",
        "require_code_owner_review",
        "require_last_push_approval",
        "required_review_thread_resolution",
    )
    if any(
        type(parameters.get("required_approving_review_count")) is not int
        or parameters["required_approving_review_count"] < 0
        or any(
            type(parameters.get(field)) is not bool for field in review_flags
        )
        for parameters in pull
    ):
        return (
            "unknown",
            "pull request rules are malformed",
            set(),
            False,
            False,
        )
    required_groups = [
        parameters.get("required_status_checks") for parameters in checks
    ]
    if any(not isinstance(items, list) for items in required_groups):
        return (
            "unknown",
            "required check rules are malformed",
            set(),
            False,
            False,
        )
    required_items = [item for items in required_groups for item in items]
    if any(map(malformed_check, required_items)):
        return (
            "unknown",
            "required check rules are malformed",
            set(),
            False,
            False,
        )
    required_contexts = {
        (str(item["context"]), int(item["integration_id"]))
        for item in required_items
        if isinstance(item, dict)
    }
    copilot_rules = [
        item for item in rules if item.get("type") == "copilot_code_review"
    ]

    def flag(field: str) -> bool:
        return any(item.get(field) is True for item in pull)

    zero_review = bool(pull) and all(
        item.get("required_approving_review_count") == 0 for item in pull
    )
    stale_and_threads = flag("dismiss_stale_reviews_on_push") and flag(
        "required_review_thread_resolution"
    )
    level_check_controls = (
        zero_review
        and stale_and_threads
        and any(
            context == REVIEW_CHECK_CONTEXT for context, _ in required_contexts
        )
    )
    local_e1_shape = False
    if local_mode:
        review_controls = (
            bool(pull)
            and all(
                item.get("required_approving_review_count", 0) >= 1
                for item in pull
            )
            and stale_and_threads
            and flag("require_last_push_approval")
        )
        # E1 fallback (#1058 decisions 4 and 5, #1657): local needs no
        # native approval but keeps stale-review dismissal, thread
        # resolution, and no bypass actor or exactly the reviewed one below.
        local_e1_shape = (
            local_fallback
            and not review_controls
            and zero_review
            and stale_and_threads
        )
        review_controls = review_controls or local_e1_shape
        missing_reason = (
            "local mode needs native review, stale-review dismissal, "
            "last-push approval, and thread controls"
            + (", or the E1 fallback shape" if local_fallback else "")
        )
    elif copilot_mode:
        # Issue #752: zero required approvals is only safe while Copilot
        # re-reviews every push and the `review` required check (which
        # accepts a clean exact-head Copilot review or a maintainer
        # approval) guards the merge; `level_check_controls` holds both.
        review_controls = level_check_controls and any(
            isinstance(item.get("parameters"), dict)
            and item["parameters"].get("review_on_push") is True
            for item in copilot_rules
        )
        missing_reason = (
            "Copilot review-on-push, stale-review dismissal, thread, or "
            "`review` check rules are missing"
        )
    else:
        native_review_controls = (
            any(
                item.get("required_approving_review_count", 0) >= 1
                for item in pull
            )
            and stale_and_threads
            and flag("require_code_owner_review")
            and flag("require_last_push_approval")
        )
        review_controls = native_review_controls or level_check_controls
        missing_reason = (
            "native approval controls or the level-aware `review` check are "
            "missing"
        )
    if not review_controls or (not local_mode and not required_contexts):
        return (
            "blocked",
            missing_reason,
            set(),
            False,
            False,
        )
    ruleset_id_values = [
        item.get("ruleset_id") for item in pull_rules + check_rules
    ]
    if not ruleset_id_values or any(
        type(value) is not int or value <= 0 for value in ruleset_id_values
    ):
        return (
            "unknown",
            "effective rules do not expose their Ruleset identity",
            set(),
            False,
            False,
        )
    ruleset_ids = set(ruleset_id_values)
    reviewed_bypass = False
    hidden_bypass = False
    for ruleset_id in ruleset_ids:
        try:
            ruleset = github.get(repo, f"rulesets/{ruleset_id}")
        except RuntimeError as error:
            return "unknown", str(error), set(), False, False
        if not isinstance(ruleset, dict):
            return (
                "unknown",
                "effective Ruleset is malformed",
                set(),
                False,
                False,
            )
        bypass_actors = ruleset.get("bypass_actors")
        if ruleset.get("enforcement") != "active":
            return (
                "blocked",
                "an effective Ruleset is inactive",
                set(),
                False,
                False,
            )
        if local_mode:
            # Issue #1657: the Ruleset has no bypass actor; an unreapplied
            # one may still hold exactly the reviewed actor.
            if bypass_actors == []:
                continue
            if (
                not reviewed_merge
                or bypass_actors != REVIEWED_MERGE_BYPASS_ACTORS
            ):
                return (
                    "blocked",
                    "local mode exposes an unverified admin pull-request "
                    "bypass",
                    set(),
                    False,
                    False,
                )
            reviewed_bypass = True
        elif bypass_actors != []:
            # #1262: a non-admin token cannot read bypass actors; the
            # Dependabot route needs proof that it can never bypass.
            hidden = "bypass_actors" not in ruleset
            if hidden and not (
                dependabot_route
                and ruleset.get("current_user_can_bypass") == "never"
            ):
                return (
                    "blocked",
                    "an effective Ruleset hides its bypass actors; only a "
                    "Dependabot merge that can never bypass may proceed",
                    set(),
                    False,
                    False,
                )
            if not reviewed_merge or (
                not hidden and bypass_actors != REVIEWED_MERGE_BYPASS_ACTORS
            ):
                return (
                    "blocked",
                    "an effective Ruleset permits an unverified bypass",
                    set(),
                    False,
                    False,
                )
            reviewed_bypass = True
            hidden_bypass = hidden_bypass or hidden
    copilot_only_block_possible = all(
        item.get("type")
        in {
            "copilot_code_review",
            "non_fast_forward",
            "pull_request",
            "required_status_checks",
        }
        for item in rules
    ) and any(
        item.get("ruleset_id") in ruleset_ids
        and isinstance(item.get("parameters"), dict)
        and item["parameters"].get("review_on_push") is True
        for item in copilot_rules
    )
    return (
        "enforced",
        (
            "exact-head review and checks are revalidated by lifecycle"
            + (
                "; GitHub hides the bypass actors, and this token can never "
                "bypass"
                if hidden_bypass
                else ""
            )
            if reviewed_bypass
            else "server-side merge controls are active without bypass"
        ),
        required_contexts,
        reviewed_bypass,
        copilot_only_block_possible,
    )


def merge_route(protection: str) -> str:
    """Return the `allowed`, `manual-only`, or `blocked` merge route."""
    return MERGE_ROUTES.get(protection, "blocked")


def release_intent(title: str, messages: list[str]) -> str:
    """Return the highest release intent of the title and its commits."""
    # Issue #1653: `release_policy.release_intent()` applied to every
    # commit too, so a `fix` title cannot hide a `feat` or breaking commit.
    # A title outside the convention is `unknown`.
    rank = ("no-release", "patch", "minor", "major")
    highest = 0
    for index, text in enumerate([title, *messages]):
        match = TITLE_TYPE.match(text)
        if match is None and index == 0:
            return "unknown"
        if BREAKING_FOOTER.search(text) or (match and match[2]):
            return "major"
        kind = match[1] if match else ""
        intent = 2 if kind == "feat" else 1 if kind in {"fix", "revert"} else 0
        highest = max(highest, intent)
    return rank[highest]


def low_risk_path(path: str, dependency: bool) -> bool:
    """Return True for a documentation, test, source, or site path."""
    lowered = path.casefold()
    if any(token in lowered for token in HIGH_RISK_PATH_TOKENS):
        return False
    if path.startswith(LOW_RISK_PREFIXES):
        return True
    if dependency and path.rsplit("/", 1)[-1] in DEPENDENCY_FILES:
        return True
    return "/" not in path and path.endswith(".md")


def low_risk_paths(paths: list[str] | None, dependency: bool) -> bool:
    """Return True only when every changed path is known and low risk."""
    return bool(paths) and all(
        low_risk_path(path, dependency) for path in paths or []
    )


def pull_paths(
    github: GitHub, repo: str, pull: dict[str, Any]
) -> list[str] | None:
    """Return every changed path, or None when the list is not trustworthy."""
    try:
        files = github.pages(repo, f"pulls/{pull['number']}/files?per_page=100")
    except (RuntimeError, OSError):
        return None
    # GitHub lists at most 3000 files; a full list may be a truncated one.
    if not files or len(files) >= 3000:
        return None
    return sorted(
        {
            str(item[key])
            for item in files
            for key in ("filename", "previous_filename")
            if item.get(key)
        }
    )


def merge_rule(
    base_ref: str,
    head_ref: str,
    role: str,
    level: str,
    intent: str,
    update: str = "major",
    paths: list[str] | None = None,
) -> tuple[str, str]:
    """Return the merge target and category of tracker #1636's table."""
    # Issue #1653: every pull request into `dev/m*` is self-merged.
    # Issue #2128 (owner decision, EY item 455, 2026-12-26): into `main`,
    # admins and developers self-merge without an owner exact-head answer
    # only a low-risk change: a docs- or normal-level patch, minor, or
    # no-release change (documentation-only and tests-only changes are
    # no-release) or a person's Dependabot minor or patch update, and only
    # when every changed path is known and low risk. A major, a promotion
    # or release head, a governance level, a title outside the commit
    # convention, and any other or unknown path keep the Issue #1655 rows:
    # every other row needs a second approver, and a governance level or a
    # high-risk path needs an admins second approver. Admins may
    # self-authorize either one. Testers never self-merge into `main`.
    if DELIVERY_BRANCH.fullmatch(base_ref):
        return "dev/m*", "self-merge"
    dependabot = head_ref.startswith("dependabot/")
    if dependabot and role == "app":
        # Issue #1656: the app keeps its review.
        return "main", "authorization"
    safe = low_risk_paths(paths, dependabot)
    if (
        role in MAIN_SELF_MERGE_ROLES
        and safe
        and not head_ref.startswith(NON_STANDALONE_HEADS)
        and (
            (
                update in {"minor", "patch"}
                and intent in DEPENDABOT_SELF_MERGE_INTENTS
            )
            if dependabot
            else level in {"docs", "normal"} and intent in SELF_MERGE_INTENTS
        )
    ):
        return "main", "self-merge"
    if safe and (dependabot or level in {"docs", "normal"}):
        return "main", "second-approver"
    return "main", "admins-second-approver"


def merger_role(
    repo: str, policy: dict[str, Any], actor: str
) -> dict[str, str]:
    """Read the merge actor's live team role, or fail closed (#1653)."""
    # Users and accounts outside every child team never merge through
    # lifecycle. The record names the team read and when it was read.
    role_team = str(policy.get("role_team") or "")
    read_at = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    role = team_role_reader(repo, policy)(actor)
    if role not in MERGE_ROLES:
        raise RuntimeError(
            f"Merge role: {actor} is {role}, not admins, developers, or "
            "testers. Ask a team member to merge it."
        )
    org = role_team.partition("/")[0]
    team = f"{org}/{role}" if role_team else "project_owner/backup_owner"
    return {"login": actor, "role": role, "team": team, "read_at": read_at}


def second_approver(
    github: GitHub,
    repo: str,
    pull: dict[str, Any],
    excluded: set[str],
    roles: tuple[str, ...],
    role_of: Callable[[str], str],
) -> tuple[dict[str, Any] | None, str]:
    """Return the newest second approval of the exact head, or why none."""
    # Issue #1655 (#719, #1610, Q12, Q13): only a GitHub review `APPROVED` of
    # the exact head counts. It must come after the server time the head was
    # last pushed, from a `User` who is neither excluded nor the head's last
    # pusher, and whose live team role is one of `roles`. An unknown push
    # keeps no approval. The role is read now, never from `role_name`.
    head_sha = str((pull.get("head") or {}).get("sha") or "")
    pushers, unknown, pushed = review_gate.head_pushers(github, repo, pull)
    if unknown or pushed is None:
        return None, unknown or "the head push time is unknown"
    reviews = github.pages(
        repo, f"pulls/{pull.get('number')}/reviews?per_page=100"
    )
    fresh = [
        review
        for review in reviews
        if review.get("submitted_at")
        and parse_time(review["submitted_at"], "Review") > pushed
    ]
    approved: list[dict[str, Any]] = []
    for login, review in current_reviews(fresh).items():
        user = review.get("user") or {}
        if (
            login in excluded | pushers
            or review.get("state") != "APPROVED"
            or review.get("commit_id") != head_sha
            or user.get("type") != "User"
        ):
            continue
        role = role_of(str(user["login"]))
        if role in roles:
            approved.append({**review, "role": role})
    if not approved:
        return None, ""
    return max(
        approved,
        key=lambda item: parse_time(item["submitted_at"], "Review approval"),
    ), ""


def self_authorization(
    github: GitHub, repo: str, pull: dict[str, Any], actor: str, url: str
) -> dict[str, Any] | None:
    """Return the merge actor's newest exact-head authorization comment."""
    # Issue #1655 (AC4): the `authorization_statement()` text, posted by the
    # merge actor as a `User`. A `url` that names any other comment stops
    # the merge.
    number = int(pull.get("number") or 0)
    head_sha = str((pull.get("head") or {}).get("sha") or "")
    expected = authorization_statement(repo, number, head_sha)
    found = [
        comment
        for comment in github.pages(
            repo, f"issues/{number}/comments?per_page=100"
        )
        if normalized_comment_body(comment.get("body")) == expected
        and (comment.get("user") or {}).get("type") == "User"
        and str((comment.get("user") or {}).get("login") or "").casefold()
        == actor
        and isinstance(comment.get("created_at"), str)
        and (not url or comment.get("html_url") == url)
    ]
    if url and not found:
        raise RuntimeError(
            "Self-authorization: the comment is not the merge actor's "
            "exact-head authorization. Merge as its author, or name your own."
        )
    if not found:
        return None
    return max(
        found, key=lambda item: parse_time(item["created_at"], "Authorization")
    )


def member(login: str, role: str, policy: dict[str, Any]) -> dict[str, str]:
    """Return one recorded team read (#1655 AC6)."""
    org = str(policy.get("role_team") or "").partition("/")[0]
    return {
        "login": login,
        "role": role,
        "team": f"{org}/{role}" if org else "project_owner/backup_owner",
        "read_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
    }


def repository_root() -> Path:
    """Return the repository root for root and generated layouts."""
    parent = Path(__file__).resolve().parents[1]
    return parent.parent if parent.name == ".csarc" else parent


def configured_verification_mode(github: GitHub, repo: str) -> str:
    """Return the live-visibility mode; fail closed on drift (SPEC-011)."""
    config = csarc_config.load_config(repository_root() / ".csarc/config.yml")
    repository = github.get(repo, "")
    private = repository.get("private") if isinstance(repository, dict) else 0
    if not isinstance(private, bool):
        raise RuntimeError(f"Repository visibility: unavailable. {GH_RETRY}.")
    # ADR self-hosted D9 (#1287): warn only; the merge decision is unchanged.
    if text := merge_trace.retire_warning(
        repo, private, lambda path: github.get(repo, path)
    ):
        sys.stderr.write(f"WARNING: {text}\n")
    mode = str(
        config[f"verification_mode_{'private' if private else 'public'}"]
    )
    flows = repository_root() / ".github/workflows"
    if (mode == "hosted", mode == "self-hosted") != (
        (flows / "pr-policy.yml").is_file(),
        (flows / "csarc-verify.yml").is_file(),
    ):
        if not private and (flows / "csarc-verify.yml").is_file():
            # ADR self-hosted-verification D9 (#1318): only the message
            # differs. This still fails closed like any stale render; the
            # settings reader already rejects a public self-hosted mode.
            raise RuntimeError(
                "Verification mode self-hosted: the repository turned public "
                "before 'csarc self-hosted retire', so no pull request can "
                "merge. Make it private again, run 'csarc self-hosted retire "
                "--apply', merge its pull request, then make it public."
            )
        raise RuntimeError(
            f"Verification mode {mode}: the rendered files do not match the "
            "current visibility. Run 'csarc update' to render again."
        )
    return mode


def trusted_executor_module() -> ModuleType:
    """Load the base-policy module beside this lifecycle (Issue #1069)."""
    if __package__ in {None, ""}:
        return importlib.import_module("trusted_executor")
    return importlib.import_module(f"{__package__}.trusted_executor")


def subject_repository_root() -> Path:
    """Return the Git checkout the operator runs the lifecycle from."""
    return Path(run(["git", "rev-parse", "--show-toplevel"])).resolve()


TRUSTED_RERUN_FLAG = "--trusted-rerun"
# Set only by a process the lifecycle itself started on the trusted base.
TRUSTED_RERUN_SHA = ""


def run_from_trusted_base(args: argparse.Namespace) -> int | None:
    """Re-execute a merge decision from the lease's trusted base commit."""
    lease = read_lease(args.lease)
    base_sha = str(lease["base_sha"])
    executor = trusted_executor_module()
    if getattr(args, "trusted_rerun", "") == base_sha:
        # Only the parent's own argv flag marks a re-run (#2096); an
        # operator environment variable never skips it.
        global TRUSTED_RERUN_SHA
        TRUSTED_RERUN_SHA = base_sha
        return None
    subject = subject_repository_root()
    entry = Path(__file__).resolve().relative_to(repository_root())
    with executor.trusted_base_checkout(subject, base_sha) as base:
        script = base / entry
        if not script.is_file():
            raise RuntimeError(
                "Trusted base: no PR lifecycle entry point. Merge by the "
                "pre-lifecycle cutover in .csarc/docs/csarc.md."
            )
        sys.stdout.write(
            f"NOTICE: PR lifecycle {args.handler_name} runs from trusted base "
            f"{base_sha}.\n"
        )
        sys.stdout.flush()
        # Isolated, no bytecode, UTF-8, and no inherited PYTHON* variable:
        # the base scripts import only themselves and the standard library.
        return subprocess.run(  # noqa: S603 - trusted base entry point
            [
                sys.executable,
                *executor.TRUSTED_PYTHON_FLAGS,
                str(script),
                *sys.argv[1:],
                TRUSTED_RERUN_FLAG,
                base_sha,
            ],
            env=executor.trusted_python_env(),
            check=False,
        ).returncode


def bootstrap_trusted_base(args: argparse.Namespace) -> None:
    """Hand merge decisions to the trusted base before they start."""
    if getattr(args, "handler_name", "") not in {"check", "merge"}:
        return
    status = run_from_trusted_base(args)
    if status is not None:
        raise SystemExit(status)


def require_owner_authorizer(policy: dict[str, Any], login: str) -> None:
    """Require an owner to authorize a governance-level change (#1595)."""
    owners = policy.get("owners") or []
    if policy.get("level") != "governance" or not owners:
        return
    if login.casefold() not in owners:
        raise RuntimeError(
            f"Governance level: {login} is not project_owner or "
            "backup_owner. Ask an owner to authorize the exact head."
        )


def team_role_reader(repo: str, policy: dict[str, Any]) -> Callable[[str], str]:
    """Return the live team role lookup of the trusted base (#1651)."""
    owners = tuple(str(owner) for owner in policy.get("owners") or ())
    return process_role_lookup(repo, str(policy.get("role_team") or ""), owners)


@functools.cache
def process_role_lookup(
    repo: str, role_team: str, owners: tuple[str, ...]
) -> Callable[[str], str]:
    """Return one team role lookup per run (#1866)."""
    return team_roles.TeamRoles(repo, role_team, owners, read=team_read).role


def team_read(endpoint: str) -> object:
    """Read one team resource like `team_roles.gh_api`, with the read token."""
    try:
        output = read_run(["gh", "api", endpoint])
    except CommandError as error:
        raise team_roles.TeamReadError(error.detail) from error
    try:
        return json.loads(output)
    except json.JSONDecodeError as error:
        # message-pattern: allow X4 gh-style detail that team_roles classifies
        raise team_roles.TeamReadError("invalid JSON") from error


def non_required_failures(snapshot: dict[str, object]) -> list[dict[str, str]]:
    """Return the snapshot's failed non-required checks (Issue #1661)."""
    items = snapshot.get("non_required_check_failures")
    return [
        {
            "name": str(item.get("name")),
            "conclusion": str(item.get("conclusion")),
        }
        for item in (items if isinstance(items, list) else [])
        if isinstance(item, dict)
    ]


def warn_non_required_checks(snapshot: dict[str, object]) -> None:
    """Warn about each failed check outside the declared required set."""
    for item in non_required_failures(snapshot):
        sys.stderr.write(
            f"WARNING: Non-required check {item['name']!r}: "
            f"{item['conclusion']} on the exact head; it does not block "
            "this merge, and the delivery record lists it. Fix the check.\n"
        )


def merge_rule_line(snapshot: dict[str, object]) -> str:
    """Name the merge target, category, and each role read (#1655 AC6)."""
    rule: Any = snapshot.get("merge_rule") or {}
    who: Any = rule.get("merger") or {}
    extra = ""
    for key, label in (
        ("second_approver", "second approver"),
        ("authorizer", "authorizer"),
    ):
        if isinstance(other := rule.get(key), dict):
            extra += (
                f"; {label} {other.get('login')} with role {other.get('role')}"
            )
    return (
        f"NOTICE: Merge rule: target {rule.get('target')}, category "
        f"{rule.get('category')}, release intent "
        f"{rule.get('release_intent')}, merger {who.get('login')} with role "
        f"{who.get('role')} (team {who.get('team')}, read at "
        f"{who.get('read_at')}){extra}.\n"
    )


def print_policy_self_test(snapshot: dict[str, object]) -> None:
    """Print the non-authoritative candidate policy comparison."""
    lines = snapshot.get("policy_self_test")
    if isinstance(lines, list):
        sys.stdout.writelines(f"{line}\n" for line in lines)


def provenance_at(git: list[str], sha: str) -> dict[str, object] | None:
    """Return one commit's '.csarc/provenance.json', or None (#1840)."""
    try:
        record = json.loads(
            run([*git, "show", f"{sha}:.csarc/provenance.json"])
        )
    except (RuntimeError, ValueError):
        return None
    return record if isinstance(record, dict) else None


def verified_sync_head(
    github: GitHub,
    lease: dict[str, Any],
    pull: dict[str, Any],
    self_hosted: bool,
) -> bool:
    """Return whether the trusted base re-derives a clean, verified sync."""
    # Issues #860, #1867, and #2017: the VM runs such a sync fast, so the
    # path tier is fast too; any other head keeps it, so a fast run there is
    # refused.
    head_ref = str((pull.get("head") or {}).get("ref") or "")
    if not self_hosted or not head_ref.startswith(
        self_hosted_evidence.SYNC_PREFIX
    ):
        return False
    repo = str(lease["repository"])
    # Decide only in the trusted base re-run: isolated Python, and the
    # base's exact scripts; read Git from that checkout (Issue #1069).
    root = repository_root()
    git = self_hosted_evidence.plain_git(root)
    reason = trusted_executor_module().python_reason() or (
        self_hosted_evidence.trusted_code_reason(
            git,
            str(lease["base_sha"]),
            Path(__file__).resolve().parent.relative_to(root).as_posix(),
        )
    )
    if not reason:
        try:
            for sha in (lease["base_sha"], lease["head_sha"]):
                trusted_executor_module().ensure_commit(root, str(sha))
            main_sha = branch_sha(github, repo, "main")
        except (OSError, RuntimeError) as error:
            reason = str(error).rstrip(".") or "live main is unreadable"
        else:
            reason = self_hosted_evidence.sync_full_reason(
                github,
                lambda path: github.get(repo, path),
                repo,
                lease,
                head_ref,
                main_sha,
                git,
            )
    # message-pattern: allow X1 NOTICE tier line beside the level line
    sys.stderr.write(
        f"NOTICE: The sync keeps the full suite: {reason}.\n"
        if reason
        else "NOTICE: Clean sync of main with full VM evidence: fast binds.\n"
    )
    return not reason


def base_policy_decision(
    lease: dict[str, Any],
    pull: dict[str, Any],
    labels: set[str],
    verified_sync: bool = False,
) -> dict[str, Any]:
    """Select the merge route and path tier from the trusted base (#1069)."""
    # `verified_sync` comes from `verified_sync_head`, never from the VM run.
    executor = trusted_executor_module()
    subject = subject_repository_root()
    base_sha = str(lease["base_sha"])
    head_sha = str(lease["head_sha"])
    for sha in (base_sha, head_sha):
        executor.ensure_commit(subject, sha)
    git = ["git", "-C", str(subject)]
    merge_base = run([*git, "merge-base", base_sha, head_sha])
    listing = subprocess.run(  # noqa: S603 - fixed git arguments
        [
            *git,
            "diff",
            "--no-renames",
            "--name-only",
            "-z",
            merge_base,
            head_sha,
        ],
        capture_output=True,
        check=False,
    )
    if listing.returncode:
        raise RuntimeError(f"Changed paths: cannot list them. {GH_RETRY}.")
    labels_csv = ",".join(sorted(labels))
    with tempfile.TemporaryDirectory(prefix="csarc-base-policy-") as scratch:
        # Issue #1325: read the base settings from the lease's base commit,
        # so the route never compares the candidate with itself, even when
        # this entry point is not running from the trusted base checkout.
        base_config = Path(scratch) / "base-config.yml"
        # Issue #1653: a self-merge names the settings blob of its role_team.
        config_blob = run([*git, "rev-parse", f"{base_sha}:.csarc/config.yml"])
        base_config.write_text(
            run([*git, "show", f"{base_sha}:.csarc/config.yml"]) + "\n",
            encoding="utf-8",
        )
        candidate_config = Path(scratch) / "candidate-config.yml"
        candidate_config.write_text(
            run([*git, "show", f"{head_sha}:.csarc/config.yml"]) + "\n",
            encoding="utf-8",
        )
        provenance = Path(scratch) / "candidate-provenance.json"
        with contextlib.suppress(RuntimeError):
            provenance.write_text(
                run([*git, "show", f"{head_sha}:.csarc/provenance.json"])
            )
        # Issue #1595: the change-level rules come from the base commit too;
        # a candidate edit of the rule file never decides its own level.
        rules_file: Path | None = Path(scratch) / "change-levels.json"
        try:
            rules_file.write_text(
                run(
                    [
                        *git,
                        "show",
                        f"{base_sha}:{executor.change_levels_path(subject)}",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
        except RuntimeError:
            rules_file = None
        try:
            candidate, schema_source = executor.read_candidate_config(
                candidate_config, provenance
            )
            base_values = executor.read_config(base_config)
            decision = executor.classify_route(
                [
                    item.decode("utf-8", "surrogateescape")
                    for item in listing.stdout.split(b"\0")
                    if item
                ],
                base_values,
                candidate,
                executor.read_change_levels(rules_file),
            )
        except (OSError, ValueError) as error:
            raise RuntimeError(
                f"Trusted base: cannot read the configuration: {error}. Fix "
                "'.csarc/config.yml'."
            ) from error
        # message-pattern: allow X1 NOTICE level line built by level_line
        sys.stderr.write(decision.level_line() + "\n")
        executor.require_route(decision, labels)
        # Issue #1840: only a standalone stable pull request into `main` may
        # switch project_maturity; the base checks the route before merge.
        executor.require_maturity_switch(
            base_values,
            candidate,
            base_ref=str(lease["base_ref"]),
            head_ref=str((pull.get("head") or {}).get("ref") or ""),
            labels=labels,
            base_provenance=provenance_at(git, base_sha),
            candidate_provenance=provenance_at(git, head_sha),
        )
        # Issue #1270: the repository side of the registration is the
        # Issue this pull request closes.
        issues = CLOSING_ISSUE.findall(str(pull.get("body") or ""))
        executor.require_registration(
            base_values, candidate, ", ".join(f"#{n}" for n in issues) or "-"
        )
        changed_files = Path(scratch) / "changed-files"
        changed_files.write_bytes(listing.stdout)
        plan = Path(scratch) / "ci-plan.json"
        run(
            [
                sys.executable,
                str(Path(__file__).resolve().with_name("ci_tier.py")),
                "--event",
                "pull_request",
                "--base",
                str(lease["base_ref"]),
                "--head",
                str((pull.get("head") or {}).get("ref") or ""),
                "--labels",
                labels_csv,
                "--files-from",
                str(changed_files),
                "--output-json",
                str(plan),
                "--draft",
                "false",
                *(["--verified-sync"] if verified_sync else []),
            ]
        )
        path_tier = str(json.loads(plan.read_text(encoding="utf-8"))["tier"])
        self_test = (
            executor.policy_self_test(
                subject,
                base_config=base_config,
                candidate_config=candidate_config,
                changed_files=changed_files,
                labels=labels_csv,
                trusted=decision,
                rules=rules_file,
            )
            if run([*git, "rev-parse", "HEAD"]) == head_sha
            else [
                "Candidate policy self-test skipped: the current checkout "
                "is not the candidate head."
            ]
        )
    return {
        "route": decision.route,
        "reasons": list(decision.reasons),
        "level": decision.level,
        "level_reasons": list(decision.level_reasons),
        # Issue #1595: owners come from the base settings.
        "config_blob": config_blob,
        "owners": [
            str(base_values.get(key) or "").casefold()
            for key in ("project_owner", "backup_owner")
            if base_values.get(key)
        ],
        # Issue #1651: merge roles come from the base's role_team teams.
        "role_team": str(base_values.get("role_team") or ""),
        "schema_source": schema_source,
        "path_tier": path_tier,
        "self_test": self_test,
    }


def authenticated_dependabot_commit(
    github: GitHub,
    repo: str,
    pull: dict[str, Any],
    head_sha: str,
    base_sha: str,
) -> tuple[str, dict[str, Any]]:
    """Return the head kind and its GitHub-signed Dependabot commit."""
    eligible, reason, live_base_sha, _, live_head_sha = (
        dependabot_auth.validated_dependabot_snapshot(pull, repo)
    )
    if not eligible or live_base_sha != base_sha or live_head_sha != head_sha:
        raise RuntimeError(
            f"Dependabot merge identity: invalid: {reason}. Merge it manually."
        )

    commit = github.get(repo, f"commits/{head_sha}")
    comparison = github.get(repo, f"compare/{base_sha}...{head_sha}")
    if not isinstance(commit, dict) or not isinstance(comparison, dict):
        raise RuntimeError(
            f"Dependabot head: metadata unavailable. {GH_RETRY}."
        )
    direct, direct_reason = dependabot_auth.authenticated_dependabot_head(
        pull, commit, repo, base_sha
    )
    kind = "direct"
    if not direct:
        # Issue #1052: a synced head is release -> sync -> Dependabot.
        chain: list[dict[str, Any]] = []
        current = commit
        for _ in range(2):
            parents = current.get("parents")
            parent_sha = (
                (parents[0] or {}).get("sha")
                if isinstance(parents, list) and len(parents) == 1
                else ""
            )
            if (
                not isinstance(parent_sha, str)
                or SHA.fullmatch(parent_sha) is None
            ):
                raise RuntimeError(
                    "Dependabot head: not authenticated: "
                    + direct_reason
                    + ". Merge it manually."
                )
            parent = github.get(repo, f"commits/{parent_sha}")
            current = parent if isinstance(parent, dict) else {}
            chain.append(current)
        dependabot_sha = chain[1].get("sha")
        dependabot_comparison = (
            github.get(repo, f"compare/{base_sha}...{dependabot_sha}")
            if isinstance(dependabot_sha, str)
            and SHA.fullmatch(dependabot_sha) is not None
            else {}
        )
        child, child_reason, _, _ = (
            dependabot_auth.sync_child_candidate_from_base(
                pull,
                commit,
                chain[0],
                chain[1],
                (
                    dependabot_comparison
                    if isinstance(dependabot_comparison, dict)
                    else {}
                ),
                repo,
                base_sha,
            )
        )
        if not child:
            raise RuntimeError(
                "Dependabot head: not authenticated: "
                f"{direct_reason}; {child_reason}. Merge it manually."
            )
        kind = "sync-child"
        commit = chain[1]
    return kind, commit


def dependabot_update_scope(message: str) -> list[str]:
    """Return every update type a signed Dependabot commit states."""
    _, separator, metadata = message.partition("updated-dependencies:")
    types = DEPENDABOT_UPDATE_TYPE.findall(metadata) if separator else []
    return sorted(set(types))


def dependabot_update(head: str, scope: list[str]) -> tuple[str, str]:
    """Return the update's semver level, and why it fell back to major."""
    if not head:
        return "major", "the head is not an authenticated Dependabot commit"
    if not scope:
        return "major", "the signed commit states no update-type"
    unknown = [item for item in scope if item not in DEPENDABOT_SEMVER]
    if unknown:
        return "major", f"{unknown[0]} is not a semver update"
    # Issue #1738: a group takes its strictest semver level.
    levels = {DEPENDABOT_SEMVER[item] for item in scope}
    return next(level for level in SEMVER_ORDER if level in levels), ""


def require_local_dependabot_head(
    github: GitHub,
    repo: str,
    pull: dict[str, Any],
    head_sha: str,
    base_sha: str,
) -> tuple[str, list[str]]:
    """Authenticate a Dependabot head and read its update scope."""
    kind, commit = authenticated_dependabot_commit(
        github, repo, pull, head_sha, base_sha
    )
    message = (commit.get("commit") or {}).get("message")
    return kind, dependabot_update_scope(
        message if isinstance(message, str) else ""
    )


def commit_tree_sha(github: GitHub, repo: str, sha: str) -> str | None:
    """Return one commit's tree SHA, or None when GitHub cannot show it."""
    commit = github.get(repo, f"git/commits/{urllib.parse.quote(sha)}")
    tree = commit.get("tree") if isinstance(commit, dict) else None
    tree_sha = tree.get("sha") if isinstance(tree, dict) else None
    return tree_sha if isinstance(tree_sha, str) else None


def require_routine_quota_fallback(
    github: GitHub,
    lease: dict[str, Any],
    pull: dict[str, Any],
    authorization_payload: dict[str, Any],
    note_url: str,
) -> set[str]:
    """Validate a canonical routine-PR quota note and every bound run."""
    raise RuntimeError(
        "Quota fallback: retired by SPEC-009. Use the "
        "governance-switch route for an Actions outage."
    )


def head_file_reader(
    github: GitHub, repo: str, head: str
) -> Callable[[str], str | None]:
    """Return a reader of one file at the head; None when it is missing."""
    retry = merge_trace.ApiRetry()

    def read(path: str) -> str | None:
        # Issue #1334: only a 404 means missing; other errors are retryable.
        # Issue #1900: a transient error retries like the merge audit does.
        endpoint = f"contents/{urllib.parse.quote(path)}?ref={head}"
        answer: list[object] = []

        def attempt() -> tuple[int, str]:
            try:
                answer.append(github.get(repo, endpoint))
            except CommandError as error:
                return 1, error.detail
            return 0, ""

        code, detail = retry.read(attempt)
        if code:
            if merge_trace.api_error_kind(detail) == "not-found":
                return None
            raise RuntimeError(
                merge_trace.read_failure(
                    f"Head file {path}", detail, "rerun the command"
                )
            )
        data = answer[-1]
        if isinstance(data, dict) and data.get("type") == "file":
            # A binary evidence file still exists; never fail on decoding.
            return base64.b64decode(str(data["content"])).decode(
                errors="replace"
            )
        return None

    return read


def requirement_trace(
    github: GitHub, repo: str, pull: dict[str, Any], head: str, local: object
) -> dict[str, object] | None:
    """Check the closing Issue's trace; at merge also its `check:` runs."""
    body = str(pull.get("body") or "")
    numbers = sorted({int(value) for value in CLOSING_ISSUE.findall(body)})
    refs = [str((pull.get(key) or {}).get("ref")) for key in ("base", "head")]
    if not numbers or not risk_controls.traced_route(*refs):
        return None
    issue = github.get(repo, f"issues/{numbers[0]}")
    if len(numbers) != 1 or not isinstance(issue, dict):
        raise RuntimeError(
            "Traced pull request: must close one Issue. Fix the body."
        )
    files = github.pages(repo, f"pulls/{pull['number']}/files?per_page=100")
    keys = ("filename", "previous_filename")

    read = head_file_reader(github, repo, head)

    logins = [str(a.get("login")) for a in issue.get("assignees") or []]
    trace, problems, notes = risk_controls.ready(
        (numbers[0], str(issue.get("body") or ""), logins),
        body,
        sorted({str(f[key]) for f in files for key in keys if f.get(key)}),
        ci_tier.scope_for,
        read,
    )
    evidence = trace.get("evidence", {}).values()
    names = {v[6:] for v in evidence if v.startswith("check:")}
    if local is not None and (
        names := names - ({"verify"} if local else set())
    ):
        path = f"commits/{head}/check-runs?filter=latest&per_page=100"
        runs = github.collection(repo, path, "check_runs")
        passed = {
            r.get("name") for r in runs if r.get("conclusion") == "success"
        }
        problems += [f"RK31 check did not pass: {n}" for n in names - passed]
    if problems:
        raise RuntimeError(
            "Requirement trace: incomplete (SPEC-010).\n"
            + "\n".join(f"requirement-trace: {line}" for line in problems)
            + "\nFix each listed item."
        )
    sys.stdout.writelines(f"requirement-trace: {line}\n" for line in notes)
    return trace


def trace_command(args: argparse.Namespace, github: GitHub) -> None:
    """Run the Ready requirement-trace check for validate-pr-policy."""
    pull = live_pull(github, args.repo, args.pr_number, args.head_sha)
    requirement_trace(github, args.repo, pull, args.head_sha, None)


class ApprovalOnlyError(RuntimeError):
    """A Draft probe found that only an approval or authorization is missing."""


# Review-gate codes that someone other than the agent must resolve.
APPROVAL_CODES = frozenset({"approval-required"})
READY_HINT = (
    "WARNING: Draft pull request: only an approval or authorization from "
    "someone else is missing. Mark it Ready with 'pr_lifecycle.py state "
    "--state ready', so that the reviewer is asked.\n"
)


def probe_stop(error: RuntimeError) -> str:
    """Return the NOTICE that names where the Draft probe stopped (#2011)."""
    reason = (str(error).strip().splitlines() or ["no reason"])[0]
    return (
        "NOTICE: Draft probe: stopped before the approval inputs, so no "
        f"Ready hint: {reason.rstrip('.')}.\n"
    )


def require_closing_issues(
    github: GitHub, repo: str, pull: dict[str, Any]
) -> None:
    """Require every closing reference to be an Issue with no open box."""
    for issue_number in sorted(
        {
            int(value)
            for value in CLOSING_ISSUE.findall(str(pull.get("body") or ""))
        }
    ):
        issue = github.get(repo, f"issues/{issue_number}")
        if not isinstance(issue, dict) or issue.get("pull_request") is not None:
            raise RuntimeError(
                f"Closing reference #{issue_number}: not an Issue. Edit the PR "
                "body."
            )
        if UNCHECKED.search(str(issue.get("body") or "")):
            raise RuntimeError(
                f"Issue #{issue_number}: unchecked checklist item. Complete it."
            )


def docs_sync_layout() -> tuple[Path, Path] | None:
    """Return the trusted base's docs registry and check command."""
    # Issue #1811: the first layout whose registry exists wins; the command
    # must sit in the same layout. None means no docs-sync route.
    root = repository_root()
    for registry, command in DOCS_SYNC_LAYOUTS:
        if (root / registry).is_file():
            return registry, command
    return None


def docs_sync_target(repo: str, pull: dict[str, Any]) -> tuple[str, str]:
    """Return the `(folder, tag)` of a docs-sync head, or `("", "")`."""
    head = pull.get("head") or {}
    match = DOCS_SYNC_BRANCH.fullmatch(str(head.get("ref") or ""))
    if match is None or docs_sync_layout() is None:
        return "", ""
    source = str((head.get("repo") or {}).get("full_name") or "")
    if source.casefold() != repo.casefold():
        raise RuntimeError("Docs sync: head is in a fork. Push it here.")
    return match.group(1), match.group(2)


def docs_sync_check(
    lease: dict[str, Any], folder: str, tag: str
) -> dict[str, str]:
    """Run the trusted base's read-only sync check; return its trace."""
    base_sha = str(lease["base_sha"])
    layout = docs_sync_layout()
    relative = layout[1] if layout is not None else DOCS_SYNC_COMMAND
    command = repository_root() / relative
    if base_sha != TRUSTED_RERUN_SHA:
        raise RuntimeError("Docs sync check: not on the base. Run 'merge'.")
    if not command.is_file():
        raise RuntimeError(
            f"Docs sync check: no {relative} on the base. Add it."
        )
    try:
        result = subprocess.run(  # noqa: S603 - trusted base command
            [
                sys.executable,
                "-Es",
                str(command),
                "--check",
                "--pr",
                str(lease["pull_request"]),
                "--head",
                str(lease["head_sha"]),
                "--base",
                base_sha,
            ],
            cwd=subject_repository_root(),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=900,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise RuntimeError(
            f"Docs sync check: did not finish ({error}). Rerun it."
        ) from error
    seen: dict[str, dict[str, Any]] = {}
    problems: list[str] = []
    for line in result.stdout.splitlines():
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            item = None
        name = item.get("check") if isinstance(item, dict) else None
        if (
            not isinstance(item, dict)
            or name not in DOCS_SYNC_CHECKS
            or name in seen
            or type(item.get("ok")) is not bool
        ):
            problems.append(f"bad line {line[:80]!r}")
            continue
        seen[str(name)] = item
        if item["ok"] is not True:
            problems.append(f"{name}: {str(item.get('reason'))[:200]}")
    problems += [
        f"{name}: no result" for name in DOCS_SYNC_CHECKS if name not in seen
    ]
    trace = {
        key: str(seen.get("trace", {}).get(key) or "")
        for key in ("repository", "folder", "tag", "commit", "package_sha256")
    }
    if not problems and (
        REPOSITORY.fullmatch(trace["repository"]) is None
        or (trace["folder"], trace["tag"]) != (folder, tag)
        or SHA.fullmatch(trace["commit"]) is None
        or SHA256.fullmatch(trace["package_sha256"]) is None
    ):
        problems.append("trace: fields differ from the branch")
    if result.returncode or problems:
        detail = "\n".join(problems)
        raise RuntimeError(
            f"Docs sync check: failed (exit {result.returncode}).\n{detail}\n"
            f"{result.stderr[-500:]}\nFix each item, then rerun the sync."
        )
    return trace


def merge_pull_base(
    lease: dict[str, Any], pr_number: int, timeline: list[dict[str, Any]]
) -> dict[str, Any]:
    """Return the base that hosted merge checks must bind to (#1775)."""
    changes = [
        parse_time(item.get("created_at"), "Base change")
        for item in timeline
        if item.get("event") == "base_ref_changed"
    ]
    return {
        "number": pr_number,
        "ref": str(lease["base_ref"]),
        "sha": str(lease["base_sha"]),
        "changed_at": max(changes, default=None),
    }


def verification_floor(
    release: tuple[str, str, str],
    policy: dict[str, Any],
    lease: dict[str, Any],
    labels: set[str],
    self_hosted: bool,
    head_ref: str | None = None,
) -> str:
    """Return the release floor that binds the evidence tier, and say why."""
    # Issue #1601: on the registered VM, a docs-level change into `main`
    # needs fast only. The trusted base computed the level. Hosted and local
    # evidence keep the release-level floor. `release` is the release-level
    # decision's channel, suite, and source.
    channel, suite, source = release
    executor = trusted_executor_module()
    base, level = str(lease["base_ref"]), str(policy.get("level") or "")
    if self_hosted and executor.channel_floor(
        base, labels, level, head_ref
    ) == ("stable", "fast"):
        line = executor.floor_line(base, labels, level, head_ref)
        suite = "fast"
    else:
        # Issue #1918: the internal `beta` level is shown as `milestone`.
        name = "milestone" if channel == "beta" else channel
        line = f"NOTICE: Verification floor is '{suite}' ({name}): {source}."
    # message-pattern: allow X1 NOTICE floor line next to the level line
    sys.stderr.write(line + "\n")
    return suite


def pull_conversation(
    read: Callable[[str, str], list[dict[str, Any]]], repo: str, number: int
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Read the comments and reviews that the merge blocker scan uses."""
    comments = [
        *read(repo, f"issues/{number}/comments?per_page=100"),
        *read(repo, f"pulls/{number}/comments?per_page=100"),
    ]
    return comments, read(repo, f"pulls/{number}/reviews?per_page=100")


def blocker_comments(
    comments: list[dict[str, Any]], reviews: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Return the comments and review bodies that can carry a marker."""
    # Issue #2018: a review body counts when its state is COMMENTED or
    # APPROVED. An APPROVED review that also writes a marker is a
    # contradictory signal, and ignoring it let the pull request merge.
    # CHANGES_REQUESTED already blocks through `current_reviews`, and a
    # DISMISSED body must not bring a withdrawn blocker back.
    return [
        *comments,
        *(
            {**review, "created_at": review.get("submitted_at")}
            for review in reviews
            if review.get("state") in MARKER_REVIEW_STATES
            and review.get("submitted_at")
            and review.get("body")
        ),
    ]


def has_marker(comments: list[dict[str, Any]]) -> bool:
    """Return whether any body carries a merge-blocker marker."""
    bodies = [str(item.get("body") or "").lstrip() for item in comments]
    return any(BLOCKER.search(b) or BLOCKER_RESOLVED.search(b) for b in bodies)


def merge_conversation(
    github: GitHub, repo: str, number: int
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Return the blocker scan input and the reviews of one pull request."""
    before = token_results()
    comments, reviews = pull_conversation(github.pages, repo, number)
    marked = blocker_comments(comments, reviews)
    token_read = token_results() != before
    if isinstance(github, GitHub) and token_read and has_marker(marked):
        comments, reviews = pull_conversation(github.login_pages, repo, number)
        marked = blocker_comments(comments, reviews)
    return marked, reviews


def merge_snapshot(  # noqa: C901
    github: GitHub,
    lease: dict[str, Any],
    authorization_url: str = "",
    explicit_actor: str = "",
    quota_fallback_note_url: str = "",
    require_dependabot_head: bool = False,
    probe: bool = False,
) -> dict[str, object]:
    """Re-read every mutable merge input while the lease is held."""
    repo = lease["repository"]
    pr_number = lease["pull_request"]
    head_sha = lease["head_sha"]
    require_lease(github, lease, repo, pr_number, head_sha)
    pull = live_pull(github, repo, pr_number, head_sha)
    folder, tag = docs_sync_target(repo, pull)
    verification_mode = configured_verification_mode(github, repo)
    # Issue #1378 (ADR template-self-hosted D4 G3): a private repository
    # merges only from a clone that runs the trusted pre-push secret scan.
    pre_push_hook.require(Path(), lease["base_sha"], github.get(repo, ""))
    # Self-hosted keeps the local governance; only its evidence differs.
    self_hosted = verification_mode == "self-hosted"
    if self_hosted:
        verification_mode = "local"
    dependabot_head = ""
    dependabot_scope: list[str] = []
    head_ref = str((pull.get("head") or {}).get("ref") or "")
    if require_dependabot_head and verification_mode == "local":
        # Issue #1076: local mode has no hosted eligibility workflow; the
        # signed commit's own update scope replaces it.
        dependabot_head, dependabot_scope = require_local_dependabot_head(
            github, repo, pull, str(head_sha), str(lease["base_sha"])
        )
    elif require_dependabot_head:
        dependabot_head = require_verified_dependabot_head(
            github, repo, pull, str(head_sha), str(lease["base_sha"])
        )
    elif head_ref.startswith("dependabot/"):
        # Issue #1738: a person's check or merge without the flag still
        # authenticates a `dependabot/` head; a failure refuses it.
        dependabot_head, dependabot_scope = require_local_dependabot_head(
            github, repo, pull, str(head_sha), str(lease["base_sha"])
        )
    if pull.get("draft") is not False and not probe:
        raise RuntimeError("Pull request: Draft at merge time. Mark it ready.")
    level_decision = resolve_release_level(github, repo, pull)
    label_names = {name.casefold() for name in names(pull)}
    # Issue #1069: the trusted base selects the merge route and path tier;
    # the candidate's own policy only runs as a non-authoritative self-test.
    policy = base_policy_decision(
        lease,
        pull,
        label_names,
        verified_sync_head(github, lease, pull, self_hosted),
    )
    floor = verification_floor(
        (level_decision.level, level_decision.suite, level_decision.source),
        policy,
        lease,
        label_names,
        self_hosted,
        str((pull.get("head") or {}).get("ref") or ""),
    )
    comments, reviews = merge_conversation(github, repo, pr_number)
    blocker = unresolved_blocker(comments)
    if blocker is not None:
        raise RuntimeError(
            "Merge blocked by an unresolved comment: "
            + str(blocker.get("html_url") or "unknown URL")
            + ". Resolve it."
        )
    review_states = current_reviews(reviews)
    blockers = sorted(
        login
        for login, review in review_states.items()
        if review.get("state") == "CHANGES_REQUESTED"
    )
    if blockers:
        raise RuntimeError(
            "Changes requested: by " + ", ".join(blockers) + ". Resolve them."
        )
    actor = github.viewer(explicit_actor).casefold()
    if actor != str(lease["actor"]).casefold():
        raise RuntimeError(
            "GitHub actor: changed after the lease. Reacquire the lease."
        )
    # Issue #1653: the live team role and tracker #1636's merge rules
    # decide who may merge. Only the hosted Dependabot workflow keeps its
    # app identity.
    pull_base = str((pull.get("base") or {}).get("ref") or "")
    merger = (
        {"login": actor, "role": "app", "team": "-", "read_at": "-"}
        if dependabot_head and actor.endswith("[bot]")
        else merger_role(repo, policy, actor)
    )
    intent = (
        "beta"
        if DELIVERY_BRANCH.fullmatch(pull_base)
        else release_intent(
            str(pull.get("title") or ""),
            pull_commit_messages(github, repo, pr_number),
        )
    )
    # Issue #1656: a person's Dependabot merge grades the signed commit's
    # `update-type`, apart from the title's release intent (AC4).
    if dependabot_head and merger["role"] != "app" and not dependabot_scope:
        _, dependabot_scope = require_local_dependabot_head(
            github, repo, pull, str(head_sha), str(lease["base_sha"])
        )
    update, update_reason = (
        dependabot_update(str(dependabot_head), dependabot_scope)
        if head_ref.startswith("dependabot/")
        else ("major", "")
    )
    target, category = merge_rule(
        pull_base,
        head_ref,
        merger["role"],
        str(policy.get("level") or "governance"),
        intent,
        update,
        pull_paths(github, repo, pull),
    )
    # Issue #1655: set only when a second approver or an admins
    # self-authorization meets the row.
    approval: dict[str, Any] | None = None
    signed: dict[str, Any] | None = None
    second: dict[str, str] | None = None
    authorizer: dict[str, str] | None = None
    # Issue #1082: the `review` check, `status`, and merge share one
    # decision. Issue #1704: that decision is structural only; the role is
    # judged below, never by the gate. Dependabot follows the merge rules,
    # never the admin bypass (#1656 replaces #1262).
    review_input = review_gate.review_inputs(
        github,
        repo,
        pr_number,
        {**pull, "draft": False} if probe else pull,
        review_settings(),
        level_decision,
        actor=actor,
    )

    def approval_only(reason: str) -> NoReturn:
        # Agent-owned inputs that do not depend on the approval: closing
        # Issues, the requirement trace, and local evidence. Hosted checks
        # skip Draft heads, so they are judged only after Ready.
        if pull.get("draft") is False:
            raise RuntimeError(reason)
        require_closing_issues(github, repo, pull)
        requirement_trace(
            github, repo, pull, str(head_sha), verification_mode == "local"
        )
        if verification_mode == "local" and not self_hosted:
            local_verification.require(
                head_sha=str(head_sha),
                tree_sha=str(lease["head_tree"]),
                base_ref=str(lease["base_ref"]),
                base_sha=str(lease["base_sha"]),
                required_tier=trusted_executor_module().stronger_suite(
                    floor, policy["path_tier"]
                ),
            )
        raise ApprovalOnlyError(reason)

    review_decision = review_gate.decide(review_input)
    if folder:
        # D12: a docs-sync head merges only on its sync check.
        code = review_decision["code"]
        if code not in {"structure", "exact-head-review"}:
            raise RuntimeError(f"Docs sync: {code} is not allowed. Drop it.")
        review_decision.update(
            passed=True, source="docs-sync", code="docs-sync"
        )
        review_decision["reason"] = "Docs sync passed"
    elif category == "self-merge" and review_decision["source"] not in {
        "review",
        "copilot",
    }:
        # Issue #1653: a self-merge row needs no approval; an exact-head
        # review stays recorded, and unresolved Copilot findings still block.
        # The head must still be a live Issue work branch (or a `dev/m*`
        # sync), so a self-merge never lands an unrelated branch.
        if review_decision["code"] in COPILOT_FINDINGS:
            raise RuntimeError(review_decision["reason"])
        # An authenticated Dependabot head has no Issue (#1656).
        if target == "dev/m*":
            require_routine_route(github, repo, lease, pull)
        elif not dependabot_head:
            require_default_branch_issue_route(github, repo, lease, pull)
        review_decision.update(
            passed=True, state="success", source="self-merge", code="self-merge"
        )
        review_decision["reason"] = f"{merger['role']} self-merge into {target}"
    elif category in SECOND_APPROVER_ROLES:
        # Issue #1655: a second approver, or an admins self-authorization.
        # Copilot is never the second approver (#752), but its unresolved
        # findings still block. A bot author makes the merger the excluded
        # party (tracker: Dependabot, Q20).
        if review_decision["code"] in COPILOT_FINDINGS:
            raise RuntimeError(review_decision["reason"])
        role_of = team_role_reader(repo, policy)
        author = pull.get("user") or {}
        author_login = str(author.get("login") or "").casefold()
        bot_author = author.get("type") == "Bot"
        excluded = {author_login, actor} if bot_author else {author_login}
        approval, unknown = second_approver(
            github,
            repo,
            pull,
            excluded,
            SECOND_APPROVER_ROLES[category],
            role_of,
        )
        subject_role = (
            role_of(author_login)
            if author_login and not bot_author
            else merger["role"]
        )
        admins = merger["role"] == "admins" and subject_role == "admins"
        if approval is None and admins:
            # A named comment checks its route first (#918); an
            # authenticated Dependabot head is its own route (#1656).
            routed = bool(authorization_url)
            if routed and not dependabot_head:
                require_authorized_route(github, repo, lease, pull)
            signed = self_authorization(
                github, repo, pull, actor, authorization_url
            )
            if signed is not None and not routed and not dependabot_head:
                require_authorized_route(github, repo, lease, pull)
        if approval is not None:
            approver = str((approval.get("user") or {}).get("login") or "")
            second = member(approver, str(approval["role"]), policy)
            review_decision.update(
                passed=True,
                state="success",
                source="second-approver",
                code="second-approver",
                reason=f"{second['role']} {approver} approved the exact head",
            )
        elif signed is not None:
            authorizer = member(actor, "admins", policy)
            review_decision.update(
                passed=True,
                state="success",
                source="self-authorization",
                code="self-authorization",
                reason=f"admins {actor} authorized the exact head",
            )
        else:
            who = ", ".join(SECOND_APPROVER_ROLES[category])
            reason = (
                "Second approver: no approval of the exact head after its "
                f"last push by a member of {who} other than the "
                + ("merger" if bot_author else "author")
                + " and the last pusher"
                + (f" ({unknown})" if unknown else "")
                + (f"; major, as {update_reason}" if update_reason else "")
                + ". Ask one to approve it, or an admins author to "
                "authorize it."
            )
            if probe:
                approval_only(reason)
            raise RuntimeError(reason)
    elif category == "authorization":
        # Issue #1704 (tracker AC1, Q5): only the hosted Dependabot workflow
        # merges as an app. Its Actions token cannot read org teams, and a
        # repository role never grants power, so no approval counts here.
        raise RuntimeError(
            "Dependabot app merge: no team role is readable from the Actions "
            "token. Ask an admins or developers member to run "
            "'pr_lifecycle.py merge'."
        )
    if not review_decision["passed"]:
        if probe and review_decision["code"] in APPROVAL_CODES:
            approval_only(review_decision["reason"])
        raise RuntimeError(review_decision["reason"])
    source = review_decision["source"]
    bypass_route = "hotfix" if "hotfix" in label_names else None
    docs_sync_trace: dict[str, str] = {}
    if source == "second-approver" and approval is not None:
        auth = {**approval, "created_at": approval.get("submitted_at")}
        authorization_source = "review"
        authorization_url = str(approval.get("html_url") or "")
    elif source == "self-authorization" and signed is not None:
        if parse_time(
            signed.get("created_at"), "Authorization"
        ) < authorization_anchor(github, lease):
            raise RuntimeError(
                "Authorization: predates the active lease. Renew a live lease "
                "with 'acquire --renew' to keep it."
            )
        auth = signed
        authorization_source = "comment"
        authorization_url = str(signed.get("html_url") or "")
    elif source in {"docs-sync", "self-merge"}:
        # Issue #1653: both rest on the merger's role and the evidence.
        if source == "docs-sync":
            docs_sync_trace = docs_sync_check(lease, folder, tag)
        auth: dict[str, Any] = {"user": {"login": actor}}
        auth["created_at"] = datetime.now(UTC).isoformat()
        authorization_source = str(source)
        authorization_url = f"https://github.com/{repo}/pull/{pr_number}"
    elif source in {"review", "copilot"}:
        reviewed = (
            review_input["approval"]
            if source == "review"
            else review_input["copilot"].review
        )
        auth = {**reviewed, "created_at": reviewed.get("submitted_at")}
        authorization_source = source
        authorization_url = str(reviewed.get("html_url") or "")
    else:
        # Issue #1657 (Q21): a hotfix follows the merge rules; no emergency
        # route is left.
        raise RuntimeError(
            f"Review source: {source} merges by no route. Fix the gate."
        )
    authorized_at = parse_time(auth.get("created_at"), "Authorization")
    timeline = github.pages(repo, f"issues/{pr_number}/timeline?per_page=100")
    if any(
        item.get("event") in DRAFT_EVENTS
        and parse_time(item.get("created_at"), "Draft event") >= authorized_at
        for item in timeline
    ):
        raise RuntimeError(
            "Merge authorization: a newer Draft event voids it. Reauthorize."
        )
    require_closing_issues(github, repo, pull)

    base = pull.get("base") or {}
    base_ref = base.get("ref")
    if not isinstance(base_ref, str):
        raise RuntimeError(
            f"Pull request: base branch unavailable. {GH_RETRY}."
        )
    title = pull.get("title")
    if not isinstance(title, str) or not title.strip():
        raise RuntimeError(f"Pull request: title unavailable. {GH_RETRY}.")
    head_ref = str((pull.get("head") or {}).get("ref") or "")
    if verification_mode == "local":
        fill_classification_label(github, repo, pull)
        require_local_pull_policy(repo, pull)
        if head_ref.startswith("sync/main-to-"):
            # Issue #1400: check the exact current-main sync structure; it
            # also requires the Milestone scripts that #1393's gate needs.
            require_routine_route(github, repo, lease, pull)
            # Issue #1393: replay the hosted `verify-sync` authorization.
            SiblingModule("delivery_sync_local").local_gate(
                github.get, lease, pull
            )
    (
        protection,
        reason,
        required_contexts,
        reviewed_bypass,
        _copilot_only_block,
    ) = effective_protection(
        github,
        repo,
        base_ref,
        # Any exact-head authorization may safely coexist with a reviewed
        # bypass actor shape; unknown bypass shapes still block.
        authorization_source in {"review", "copilot", "comment", "self-merge"},
        # Copilot is never required: only Copilot evidence needs its rules.
        authorization_source == "copilot",
        verification_mode == "local",
        # Issue #1657: admin_bypass is retired; the lifecycle judges
        # two-person review, so local mode always accepts the E1 shape.
        verification_mode == "local",
        dependabot_route=bool(dependabot_head),
    )
    authorization_actor = str((auth.get("user") or {}).get("login", ""))
    mergeable_state = pull.get("mergeable_state")
    if reviewed_bypass and mergeable_state != "clean":
        # Issue #1783: the retired admin bypass no longer widens this to
        # Copilot-only blocks; only local mode accepts a blocked state.
        reviewed_policy_block = (
            mergeable_state == "blocked" and verification_mode == "local"
        )
        if reviewed_policy_block:
            if live_repository_role(github, repo, actor) != "admin":
                protection = "blocked"
                reason = "The merge actor is not the live admin bypass actor"
            elif review_gate.unresolved_threads(repo, pr_number):
                protection = "blocked"
                reason = "Unresolved review threads prevent admin bypass"
            else:
                reason = (
                    "exact-head authorization, verification, and review "
                    "threads are revalidated before the audited bypass"
                )
        else:
            protection = "blocked"
            reason = "GitHub does not report the reviewed pull request as clean"
    server_enforcement = "ruleset"
    warn_non_required = False
    non_required_failures: object = []
    if folder and protection != "none":
        protection = "blocked"
        reason = "the docs-sync route needs a repository without a Ruleset"
    if protection == "none":
        # Issue #1653: no writer count decides the route any more; the role
        # read, the merge rules, and every exact-head control above did.
        server_enforcement = "none"
        if mergeable_state != "clean" and not (
            # #1661: in hosted mode a failing check outside the declared
            # required set only warns; the declared ones bind below.
            mergeable_state == "unstable" and verification_mode != "local"
        ):
            # Nothing on the server blocks an `unstable` or unknown state,
            # so lifecycle never treats it as mergeable.
            protection = "blocked"
            reason = (
                f"GitHub reports mergeable_state={mergeable_state!r}; "
                "without a Ruleset only a clean pull request can merge"
            )
        else:
            protection = "docs-sync" if folder else "lifecycle"
            reason = (
                f"no Ruleset; lifecycle revalidated the {category} merge "
                f"into {target} by {actor} ({merger['role']})"
            )
            if verification_mode != "local":
                required_contexts = declared_required_contexts()
                warn_non_required = mergeable_state == "unstable"
    if quota_fallback_note_url:
        # SPEC-009 retired the quota fallback; this always refuses.
        require_routine_quota_fallback(
            github, lease, pull, auth, quota_fallback_note_url
        )
    # The release-channel floor and the trusted path tier both bind local
    # evidence; the stronger one wins (Issue #1069).
    required_tier = trusted_executor_module().stronger_suite(
        floor, policy["path_tier"]
    )
    check_evidence = "not-enforced"
    local_evidence: dict[str, Any] | None = None
    # Local and hosted evidence share one normalized record; only its trust
    # label differs.
    verification_record: dict[str, Any] | None = None
    hosted_evidence: dict[str, Any] = {}
    vm_evidence: dict[str, Any] | None = None
    outage: dict[str, Any] | None = None
    config_path = repository_root() / ".csarc/config.yml"
    exit_reason = (
        self_hosted_evidence.exit_reason(
            subject_repository_root(), config_path, lease
        )
        if self_hosted
        else ""
    )
    # Q12 (#1317): the first registration of an unregistered self-hosted
    # base cannot have VM evidence yet; it merges on local evidence.
    registration_reason = (
        self_hosted_evidence.registration_reason(
            subject_repository_root(), config_path, lease
        )
        if self_hosted and not exit_reason
        else ""
    )
    if self_hosted and not exit_reason and not registration_reason:
        try:
            vm_evidence = self_hosted_evidence.require(
                github, repo, lease, pull, config_path, required_tier
            )
        except RuntimeError as error:
            # Issue #1665: an opted-in repository merges on audited local
            # evidence while GitHub shows the registered VM down.
            outage = self_hosted_evidence.fallback(
                github,
                lease,
                pull,
                config_path,
                error,
                route=str(policy["route"]),
                role=lambda login: live_repository_role(github, repo, login),
            )
    if vm_evidence is not None:
        check_evidence = "self-hosted-registered"
        verification_record = evidence_freshness.normalized_record(
            vm_evidence, evidence_freshness.TRUST_SELF_HOSTED
        )
    elif verification_mode == "local":
        try:
            local_evidence = local_verification.require(
                head_sha=str(head_sha),
                tree_sha=str(lease["head_tree"]),
                base_ref=str(lease["base_ref"]),
                base_sha=str(lease["base_sha"]),
                required_tier=required_tier,
            )
        except RuntimeError as error:
            if not exit_reason:
                raise
            # #1318: a public or hosted exit render ships no recorder, so
            # the trusted base's verifier checks the candidate instead.
            raise RuntimeError(
                f"{str(error).rstrip('.')}. {EXIT_EVIDENCE_HINT}"
            ) from error
        check_evidence = "local-self-attested"
        verification_record = evidence_freshness.normalized_record(
            local_evidence, evidence_freshness.TRUST_LOCAL
        )
    elif protection in AGENT_PROTECTIONS:
        check_evidence = require_successful_checks(
            github,
            repo,
            head_sha,
            required_contexts,
            None,
            hosted_evidence,
            pull_base=merge_pull_base(lease, pr_number, timeline),
            required_tier=required_tier,
        )
        if hosted_evidence:
            verification_record = evidence_freshness.normalized_record(
                hosted_evidence, evidence_freshness.TRUST_HOSTED
            )
        if warn_non_required:
            non_required_failures = non_required_check_failures(
                github, repo, head_sha, required_contexts
            )
    trace = requirement_trace(
        github, repo, pull, str(head_sha), verification_mode == "local"
    )
    require_lease(github, lease, repo, pr_number, head_sha)
    return {
        "requirement_trace": trace,
        "repository": repo,
        "pull_request": pr_number,
        "head_sha": head_sha,
        "head_ref": head_ref,
        "base_ref": lease["base_ref"],
        "base_sha": lease["base_sha"],
        "title": title,
        "authorization_url": authorization_url,
        "authorization_created_at": auth["created_at"],
        "authorization_actor": authorization_actor,
        "authorization_source": authorization_source,
        "release_level": level_decision.level,
        "required_review": level_decision.review,
        "bypass_route": bypass_route,
        "reviewed_bypass": reviewed_bypass,
        "protection": protection,
        "merge_mode": (
            "agent" if protection in AGENT_PROTECTIONS else "human-only"
        ),
        "merge_permission": merge_route(protection),
        "server_enforcement": server_enforcement,
        "merge_identity": merger["role"],
        # Issue #1653 (AC5): the target, category, and live role read.
        "merge_rule": {
            "target": target,
            # Issue #1655 (AC6): how the row was met, and by whom.
            "category": (
                "second-approver"
                if second
                else "self-authorization"
                if authorizer
                else category
            ),
            "requirement": category,
            "release_intent": intent,
            "merger": merger,
            "second_approver": second,
            "authorizer": authorizer,
        },
        "protection_reason": reason,
        "required_check_evidence": check_evidence,
        "local_verification": local_evidence,
        # Issue #1683: the local project scanner report the record names.
        "scanner_report": (
            local_verification.scanner_report(str(head_sha))
            if local_evidence
            else None
        ),
        "verification_record": verification_record,
        "hosted_verification": hosted_evidence or None,
        "self_hosted_verification": vm_evidence,
        "self_hosted_exit": exit_reason,
        "self_hosted_registration": registration_reason,
        "self_hosted_fallback": outage,
        "trailer_route": trailer_route(
            str(lease["base_ref"]),
            head_ref,
            label_names,
            bool(dependabot_head),
            bool(folder),
        ),
        "docs_sync_trace": docs_sync_trace,
        "merge_route": policy["route"],
        "merge_route_reasons": policy["reasons"],
        "change_level": policy.get("level", "governance"),
        "config_blob": policy.get("config_blob", ""),
        "change_level_reasons": policy.get("level_reasons", []),
        "schema_source": policy.get("schema_source", "base"),
        "required_tier": required_tier,
        "policy_self_test": policy["self_test"],
        # The delivery record keeps the retired field, always false (#1704).
        "admin_bypass": False,
        "dependabot_head": dependabot_head,
        "dependabot_update_scope": dependabot_scope,
        "review_decision": review_decision,
        "non_required_check_failures": non_required_failures,
    }


def args_snapshot(
    github: GitHub,
    lease: dict[str, Any],
    args: argparse.Namespace,
    probe: bool = False,
) -> dict[str, object]:
    """Take the merge snapshot with this command's own inputs."""
    with conversation_reads(
        github, str(lease["repository"]), int(lease["pull_request"])
    ):
        return merge_snapshot(
            github,
            lease,
            args.authorization_url,
            getattr(args, "actor", ""),
            getattr(args, "quota_fallback_note_url", ""),
            getattr(args, "require_dependabot_head", False),
            probe,
        )


def review_settings() -> str:
    """Return this checkout's normalized Copilot review setting."""
    return review_gate.review_settings(
        Path(__file__).resolve().parents[2] / ".csarc/config.yml"
    )


def resolve_release_level(
    github: GitHub, repo: str, pull: dict[str, Any]
) -> release_level.Decision:
    """Resolve the live pull request's review requirement."""
    config = Path(__file__).resolve().parents[2] / ".csarc/config.yml"
    return release_level.resolve_pull(
        github, repo, pull, release_level.load_settings(config)
    )


def leased_pull(
    github: GitHub, lease: dict[str, Any], args: argparse.Namespace
) -> dict[str, Any]:
    """Revalidate the lease, then read the live pull request."""
    require_lease(github, lease, args.repo, args.pr_number, args.head_sha)
    return live_pull(github, args.repo, args.pr_number, args.head_sha)


def with_coverage(pr_body: str, issue_body: str) -> str:
    """Return the PR body with the tool-computed `Coverage:` line (#1597)."""
    problems: list[str] = []
    risks = risk_controls.parse_risks(issue_body, problems)
    acs = risk_controls.parse_acs(issue_body, problems)
    lines = risk_controls.lines_of(pr_body)
    found = [
        index
        for index, line in risk_controls.unfenced(lines)
        if line.rstrip() == risk_controls.EVIDENCE
    ]
    if problems or len(found) != 1:
        return pr_body
    value = f"Coverage: {risk_controls.coverage_digest(acs, risks)}"
    end = found[0] + 1
    while end < len(lines) and not lines[end].startswith(("## ", "|")):
        end += 1
    section = range(found[0] + 1, end)
    if at := next(
        (i for i in section if lines[i].strip().startswith("Coverage:")), 0
    ):
        lines[at] = value
    elif at := next(
        (
            i
            for i in section
            if risk_controls.ISSUE_LINE.fullmatch(lines[i].strip())
        ),
        0,
    ):
        lines.insert(at + 1, value)
    else:
        return pr_body
    return "\n".join(lines)


def fill_coverage(
    github: GitHub, repo: str, pull: dict[str, Any]
) -> dict[str, Any]:
    """Write the closing Issue's coverage digest into the PR body (#1597)."""
    body = str(pull.get("body") or "")
    numbers = sorted({int(value) for value in CLOSING_ISSUE.findall(body)})
    if len(numbers) != 1:
        return pull
    issue = github.get(repo, f"issues/{numbers[0]}")
    if not isinstance(issue, dict):
        return pull
    filled = with_coverage(body, str(issue.get("body") or ""))
    if filled == body.replace("\r\n", "\n"):
        return pull
    run(
        [
            "gh",
            "pr",
            "edit",
            str(pull["number"]),
            "-R",
            repo,
            "--body-file",
            "-",
        ],
        input_text=filled,
    )
    sys.stdout.write("NOTICE: Coverage digest was written from the Issue.\n")
    return {**pull, "body": filled}


def mutate_state(args: argparse.Namespace, github: GitHub) -> None:
    """Change Draft state only while the exact lease remains live."""
    lease = caller_lease(args, github)
    pull = leased_pull(github, lease, args)
    current = bool(pull.get("draft"))
    desired = args.state == "draft"
    if current == desired:
        raise RuntimeError(
            f"Pull request: already {args.state}. No change needed."
        )
    if not desired:
        pull = fill_coverage(github, args.repo, pull)
        requirement_trace(github, args.repo, pull, args.head_sha, None)
        with contextlib.suppress(RuntimeError):
            merge_route_advice(github, args.repo, pull)
    command = ["gh", "pr", "ready", str(args.pr_number), "--repo", args.repo]
    if desired:
        command.append("--undo")
    run(command)
    updated = leased_pull(github, lease, args)
    if bool(updated.get("draft")) != desired:
        raise RuntimeError(
            "Pull request: Draft state did not change. Run 'gh pr view'."
        )


def read_body_file(body_file: Path | None) -> str | None:
    """Read an optional UTF-8 pull-request body."""
    if body_file is None:
        return None
    try:
        return body_file.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as error:
        raise RuntimeError(
            "Pull request body file: not UTF-8. Save it as UTF-8."
        ) from error


def tracker_keyword() -> str:
    """Return the keyword a promotion PR links its tracker with (#1965)."""
    config = csarc_config.load_config(repository_root() / ".csarc/config.yml")
    owner = csarc_config.resolve_release_ownership(config)
    return "Refs" if owner == "csarc-owned" else "Closes"


def promotion_milestone(
    github: GitHub, repo: str, head: str, body: str
) -> list[str]:
    """Return the tracker Milestone option of a `promote/m<N>-*` PR."""
    route = re.fullmatch(r"promote/m([0-9]+)-[a-z0-9][a-z0-9-]*", head)
    if route is None:
        return []
    keyword = tracker_keyword()
    reference = (
        re.compile(r"[Rr][Ee][Ff][Ss]\s+#([0-9]+)")
        if keyword == "Refs"
        else CLOSING_ISSUE
    )
    tracker = reference.search(body)
    issue = github.get(repo, f"issues/{tracker[1]}") if tracker else {}
    if not isinstance(issue, dict):
        issue = {}
    milestone = issue.get("milestone") or {}
    if (
        "pull_request" in issue
        or not str(issue.get("title")).startswith(f"Milestone {route[1]}: ")
        or str(milestone.get("number")) != route[1]
    ):
        raise RuntimeError(
            f"Milestone {route[1]} promotion: no tracker reference. Add "
            f"'{keyword} #N' for its tracker Issue."
        )
    return ["--milestone", str(milestone.get("title"))]


def names(item: object, key: str = "labels", field: str = "name") -> set[str]:
    """Return one field of each object in a payload list, as strings."""
    values = item.get(key) if isinstance(item, dict) else None
    return {
        str(v.get(field) or "") for v in values or [] if isinstance(v, dict)
    }


def create_draft_pull(  # noqa: C901
    args: argparse.Namespace, github: GitHub
) -> None:
    """Create one clean, pushed pull request directly in Draft state."""
    if REPOSITORY.fullmatch(args.repo) is None:
        raise RuntimeError(
            "Repository: invalid identity. Pass --repo owner/name."
        )
    if not args.title.strip() or "\n" in args.title:
        raise RuntimeError(
            "Pull request title: not one non-empty line. Pass one line."
        )
    body = read_body_file(args.body_file)
    if body is None or not body.strip():
        raise RuntimeError("Pull request body: empty. Write it.")
    require_origin(args.repo)
    milestone = promotion_milestone(github, args.repo, args.head, body)
    # Issue #1313: the PR takes every assignee of its one linked Issue.
    numbers = set(CLOSING_ISSUE.findall(body))
    if len(numbers) > 1:
        raise RuntimeError("Pull request body: closes several Issues. Use one.")
    issue = github.get(args.repo, f"issues/{min(numbers)}") if numbers else {}
    people = names(issue, "assignees", "login")
    if isinstance(issue, dict) and numbers:
        # Issue #1597 (AC3): the tool writes the coverage digest.
        body = with_coverage(body, str(issue.get("body") or ""))
    for branch in (args.base, args.head):
        run(["git", "check-ref-format", "--branch", branch])
    current_branch = run(["git", "branch", "--show-current"])
    if current_branch != args.head:
        raise RuntimeError("Current branch: differs from --head. Check it out.")
    if run(["git", "status", "--porcelain"]):
        raise RuntimeError("Worktree: not clean. Commit or stash changes.")
    head_sha = run(["git", "rev-parse", "HEAD"])
    if SHA.fullmatch(head_sha) is None:
        raise RuntimeError("Current head commit: invalid. Run 'git log -1'.")
    if branch_sha(github, args.repo, args.head) != head_sha:
        raise RuntimeError("Remote branch: not at current HEAD. Push it.")
    branch_sha(github, args.repo, args.base)
    output = run(
        [
            "gh",
            "pr",
            "create",
            "--repo",
            args.repo,
            "--base",
            args.base,
            "--head",
            args.head,
            "--title",
            args.title,
            "--body-file",
            "-",
            "--draft",
            *milestone,
        ],
        input_text=body,
    )
    url = output.splitlines()[-1].strip() if output else ""
    match = re.fullmatch(
        rf"https://github\.com/{re.escape(args.repo)}/pull/([1-9][0-9]*)",
        url,
    )
    if match is None:
        raise RuntimeError(
            "GitHub: no pull request URL returned. Run 'gh pr list --head "
            "<branch>'."
        )
    pull = github.get(args.repo, f"pulls/{int(match.group(1))}")
    head = pull.get("head") if isinstance(pull, dict) else None
    base = pull.get("base") if isinstance(pull, dict) else None
    actual_body = str(pull.get("body") or "") if isinstance(pull, dict) else ""
    if (
        not isinstance(pull, dict)
        or pull.get("state") != "open"
        or pull.get("draft") is not True
        or pull.get("title") != args.title
        or actual_body.replace("\r\n", "\n").rstrip("\n")
        != body.replace("\r\n", "\n").rstrip("\n")
        or not isinstance(head, dict)
        or head.get("ref") != args.head
        or head.get("sha") != head_sha
        or not isinstance(base, dict)
        or base.get("ref") != args.base
    ):
        raise RuntimeError(
            "Created pull request: not Draft. Convert it to Draft."
        )
    try:
        if people:
            run(
                [
                    "gh",
                    "pr",
                    "edit",
                    url,
                    "--add-assignee",
                    ",".join(sorted(people)),
                ]
            )
    except RuntimeError as error:
        raise RuntimeError(
            f"Pull request {url}: Issue assignees not set. Run "
            "'pr_lifecycle.py edit --add-assignee <login>'."
        ) from error
    # Issue #1536: local renders warn about body gaps while still a Draft.
    with contextlib.suppress(RuntimeError):
        merge_route_advice(github, args.repo, pull, head_sha)
    # message-pattern: allow X1 URL output for callers
    sys.stdout.write(url + "\n")


def edit_metadata(args: argparse.Namespace, github: GitHub) -> None:
    """Edit the body, labels, assignees, or milestone under the lease."""
    lease = caller_lease(args, github)
    pull = leased_pull(github, lease, args)
    labels = names(pull)
    body_file = getattr(args, "body_file", None)
    requested_body = read_body_file(body_file)
    if not any(
        (
            body_file is not None,
            args.add_label,
            args.remove_label,
            args.add_assignee,
            args.remove_assignee,
            args.milestone is not None,
            args.remove_milestone,
        )
    ):
        raise RuntimeError(
            "Edit: nothing requested. Give a body, label, or milestone."
        )
    values = [
        (f, v) for f in EDIT_LISTS for v in getattr(args, f.replace("-", "_"))
    ]
    if any("\n" in value or not value for _, value in values):
        raise RuntimeError("Names: empty or multi-line. Pass one-line names.")
    expected_labels = (labels | set(args.add_label)) - set(args.remove_label)
    command = ["gh", "pr", "edit", str(args.pr_number), "--repo", args.repo]
    if requested_body is not None:
        command.extend(("--body-file", "-"))
    for flag, value in values:
        command.extend((f"--{flag}", value))
    if args.milestone is not None:
        command.extend(("--milestone", args.milestone))
    elif args.remove_milestone:
        command.append("--remove-milestone")
    run(command, input_text=requested_body)
    updated = leased_pull(github, lease, args)
    updated_labels = names(updated)
    people = names(pull, "assignees", "login") | set(args.add_assignee)
    milestone = updated.get("milestone") or {}
    milestone_matches = (
        args.milestone is None or milestone.get("title") == args.milestone
    ) and (not args.remove_milestone or updated.get("milestone") is None)
    body_matches = requested_body is None or (
        str(updated.get("body") or "").replace("\r\n", "\n").rstrip("\n")
        == requested_body.replace("\r\n", "\n").rstrip("\n")
    )
    if (
        updated_labels != expected_labels
        or names(updated, "assignees", "login")
        != people - set(args.remove_assignee)
        or not milestone_matches
        or not body_matches
    ):
        raise RuntimeError(
            "Pull request metadata: did not change. Run 'gh pr view'."
        )


def check(args: argparse.Namespace, github: GitHub) -> None:
    """Print the live merge snapshot without mutating GitHub."""
    lease = caller_lease(args, github)
    # Issue #1745: the merge-time version check runs first, so its failure
    # shows before reviews, VM evidence, or authorization. Issue #1784: a
    # Dependabot pull request runs it too, as `merge` does.
    check_release_candidate(github, lease)
    try:
        snapshot = args_snapshot(github, lease, args)
    except RuntimeError:
        # A Draft that waits only for someone else gets one hint to
        # mark it Ready; lifecycle never changes the state here.
        try:
            args_snapshot(github, lease, args, probe=True)
        except ApprovalOnlyError:
            sys.stderr.write(READY_HINT)
        except RuntimeError as stop:
            # Issue #2011: say where the probe stopped, so a missing hint
            # names the input that is still open.
            sys.stdout.write(probe_stop(stop))
        raise
    require_release_security(snapshot)
    warn_non_required_checks(snapshot)
    sys.stderr.write(merge_rule_line(snapshot))
    # message-pattern: allow X1 JSON output
    sys.stdout.write(json.dumps(snapshot, indent=2, sort_keys=True) + "\n")


def check_release_candidate(github: GitHub, lease: dict[str, Any]) -> None:
    """Run the version check that `merge` runs, before its snapshot."""
    repo = str(lease["repository"])
    pr_number = int(lease["pull_request"])
    head_sha = str(lease["head_sha"])
    # The origin and lease checks stay the first remote facts read.
    require_lease(github, lease, repo, pr_number, head_sha)
    pull = live_pull(github, repo, pr_number, head_sha)
    head_ref = str((pull.get("head") or {}).get("ref") or "")
    level = resolve_release_level(github, repo, pull).level
    evidence = revalidate_release_candidate(github, lease, head_ref, level)
    if evidence:
        # message-pattern: allow X2 release_policy output without change
        sys.stderr.write(evidence.rstrip() + "\n")


def require_no_release_dependabot(head_ref: str, title: str) -> None:
    """Stop a release-worthy Dependabot title before the version check."""
    # Issue #1784: a Dependabot head cannot carry a version commit.
    if not head_ref.startswith("dependabot/"):
        return
    if release_intent(title, []) in {"patch", "minor", "major"}:
        raise RuntimeError(
            "Dependabot pull request: its release-worthy title needs a "
            "version commit that a Dependabot head cannot carry. Comment "
            "'@dependabot recreate' on it to reopen it with the 'build' "
            "prefix."
        )


def revalidate_release_candidate(
    github: GitHub,
    lease: dict[str, Any],
    head_ref: str,
    release_phase_name: str,
) -> str:
    """Refresh the candidate status against the lease-bound current base."""
    release_candidate = RELEASE_BRANCH.fullmatch(
        head_ref
    ) or head_ref.startswith("release-please--branches--main--components--")
    promotion = PROMOTION_BRANCH.fullmatch(head_ref)
    root = Path(__file__).resolve().parents[2]
    config = csarc_config.load_config(root / ".csarc/config.yml")
    try:
        # One shared resolver decides the Release writer (#1068).
        csarc_owned = csarc_config.renders_release_workflow(config)
    except ValueError as error:
        raise RuntimeError(str(error)) from error
    if not csarc_owned:
        return ""
    repo = str(lease["repository"])
    pr_number = int(lease["pull_request"])
    head_sha = str(lease["head_sha"])
    require_lease(github, lease, repo, pr_number, head_sha)
    if head_ref.startswith("sync/main-to-"):
        pull = live_pull(github, repo, pr_number, head_sha)
        if require_routine_route(github, repo, lease, pull) != "sync":
            raise RuntimeError(
                "Release bypass: needs a formal sync route. Use one."
            )
        return ""
    if promotion is not None:
        source_sha = run(["git", "-C", str(root), "rev-parse", f"{head_sha}^1"])
        return run(
            [
                sys.executable,
                str(root / ".csarc" / "scripts" / "release_policy.py"),
                "verify-promotion-version",
                "--root",
                str(root),
                "--source-sha",
                source_sha,
                "--head-sha",
                head_sha,
                "--phase",
                release_phase_name,
            ]
        )
    if not release_candidate:
        pull = live_pull(github, repo, pr_number, head_sha)
        require_no_release_dependabot(head_ref, str(pull.get("title") or ""))
        # Issue #1918: the trusted base's prerelease mode picks the role.
        role = release_level.checkpoint_role(
            github, repo, pull, str(config.get("prerelease") or "off")
        )
        return run(
            [
                sys.executable,
                str(root / ".csarc" / "scripts" / "release_policy.py"),
                "verify-delivery-version",
                "--root",
                str(root),
                "--base-sha",
                str(lease["base_sha"]),
                "--head-sha",
                head_sha,
                "--phase",
                release_phase_name,
                "--checkpoint-role",
                role,
                "--pr-title",
                str(pull.get("title") or ""),
            ]
        )
    with tempfile.TemporaryDirectory(
        prefix="csarc-release-candidate-"
    ) as directory:
        candidate = Path(directory) / "pull-request.json"
        candidate.write_text(
            json.dumps(
                {
                    "number": pr_number,
                    "sha": head_sha,
                    "headBranchName": head_ref,
                    "baseBranchName": lease["base_ref"],
                    "baseSha": lease["base_sha"],
                }
            ),
            encoding="utf-8",
        )
        env = os.environ.copy()
        env.update(
            {
                "GITHUB_REPOSITORY": repo,
                "GITHUB_SERVER_URL": "https://github.com",
                "GITHUB_RUN_ID": "pr-lifecycle",
                "RUNNER_TEMP": directory,
                "STATUS_URL": f"https://github.com/{repo}/pull/{pr_number}",
            }
        )
        return run(
            [
                str(root / ".csarc" / "scripts" / "verify-release-candidate"),
                str(candidate),
            ],
            env=env,
        )


def trailer_route(
    base_ref: str,
    head_ref: str,
    labels: set[str],
    dependabot: bool,
    docs_sync: bool = False,
) -> str:
    """Name the legal lifecycle route recorded in `CSARC-Route`."""
    if docs_sync:
        return "docs-sync"
    if dependabot or head_ref.startswith("dependabot/"):
        return "dependabot"
    if head_ref.startswith("sync/main-to-"):
        return "sync"
    kind = main_route_kind(base_ref, head_ref, set(labels))
    if kind in {
        "hotfix",
        "milestone",
        "release-follow-up",
        "release-recovery",
    }:
        return kind
    if "hotfix" in labels:
        return "hotfix"
    return "issue"


def require_head_contains_base(
    github: GitHub, repo: str, lease: dict[str, Any]
) -> None:
    """Refuse a head that does not contain the lease-bound base commit."""
    comparison = github.get(
        repo, f"compare/{lease['base_sha']}...{lease['head_sha']}"
    )
    status = comparison.get("status") if isinstance(comparison, dict) else None
    if status not in {"ahead", "identical"}:
        raise RuntimeError(
            "Pull request head: lacks the base "
            f"{lease['base_sha']} (compare status {status!r}). Merge the "
            "base and rerun 'verify' or 'verify-fast'."
        )


NO_INDEPENDENT_REVIEW = "no-independent-review"


def delivery_record(
    snapshot: dict[str, object],
    lease: dict[str, Any],
    verification: dict[str, Any],
    chain: dict[str, object],
) -> dict[str, object]:
    """Return the v2 delivery record of one merge (Issue #1596 AC1)."""
    executor = verification.get("executor")
    executor = executor if isinstance(executor, dict) else {}
    source = str(snapshot.get("authorization_source") or "")
    actor = str(snapshot.get("authorization_actor") or "")
    url = str(snapshot.get("authorization_url") or "")
    authorization: dict[str, object] = (
        {
            "mode": source,
            "by": actor,
            "config": ".csarc/config.yml",
            "config_blob": str(snapshot.get("config_blob") or ""),
        }
        if source == "self-merge"
        else {"mode": source, "by": actor, "url": url}
    )
    rule: Any = snapshot.get("merge_rule") or {}
    review: dict[str, object] = (
        {"reviewer": actor, "url": url}
        if source in {"review", "copilot"}
        else {"reviewer": None, "status": NO_INDEPENDENT_REVIEW}
    )
    trace = snapshot.get("requirement_trace")
    return {
        "head_sha": lease["head_sha"],
        "tree_sha": verification.get("tree_sha"),
        "base_ref": lease["base_ref"],
        "base_sha": lease["base_sha"],
        "verification": {
            "trust": verification.get("trust"),
            "run_id": executor.get("run_id"),
            "run_attempt": executor.get("run_attempt"),
            "job_id": executor.get("job_id"),
            "run_url": executor.get("run_url"),
        },
        "tier": verification.get("tier"),
        "scopes": verification.get("scopes"),
        "route": str(snapshot.get("trailer_route") or "issue"),
        "change_level": str(snapshot.get("change_level") or "governance"),
        "authorization": authorization,
        "review": review,
        "merge_rule": {
            "target": rule.get("target"),
            "category": rule.get("category"),
            "requirement": rule.get("requirement"),
            "release_intent": rule.get("release_intent"),
            "merger": rule.get("merger"),
            "second_approver": rule.get("second_approver"),
            "authorizer": rule.get("authorizer"),
        },
        "lease_chain": chain,
        "requirement_trace": (
            {
                "result": "traced",
                "issue": trace.get("issue"),
                "coverage_digest": trace.get("coverage_digest"),
                "security_risks": trace.get("security") or [],
            }
            if isinstance(trace, dict) and trace
            else {"result": "not-applicable"}
        ),
        # Issue #1661: digest-covered, so an audit can list each warning.
        **(
            {"non_required_check_failures": failures}
            if (failures := non_required_failures(snapshot))
            else {}
        ),
        # Issue #1683: a local scan's report stays in Git metadata; the
        # record keeps the digest of each file.
        **(
            {"scanner_report": report}
            if isinstance(report := snapshot.get("scanner_report"), dict)
            else {}
        ),
    }


def merge_evidence(
    snapshot: dict[str, object],
    lease: dict[str, Any],
    chain: dict[str, object] | None = None,
) -> tuple[bytes, str]:
    """Return canonical evidence bytes and trust bound to the lease tree."""
    local = snapshot.get("local_verification")
    hosted = snapshot.get("hosted_verification")
    if isinstance(local, dict):
        payload, trust = local, "self-attested-local"
    elif isinstance(hosted, dict):
        payload, trust = hosted, "github-hosted"
    elif isinstance(vm := snapshot.get("self_hosted_verification"), dict):
        payload, trust = vm, "self-hosted-registered"
    else:
        raise RuntimeError(
            "evidence-missing: no exact-head verification evidence. "
            "Rerun verification."
        )
    if (
        payload.get("head_sha") != lease["head_sha"]
        or payload.get("tree_sha") != lease["head_tree"]
    ):
        raise RuntimeError(
            "Verification evidence: not bound to the leased tree. Rerun "
            "'verify' on the exact head."
        )
    trace = snapshot.get("requirement_trace")
    if isinstance(trace, dict):
        payload = {**payload, "requirement_trace": trace}
    if chain is not None:
        payload = {
            **payload,
            "delivery_record": delivery_record(snapshot, lease, payload, chain),
        }
    try:
        return merge_trace.canonical_bytes(payload), trust
    except merge_trace.EvidenceError as error:
        raise RuntimeError(
            f"Verification evidence: {error}. Rerun verification."
        ) from error


def comment_id(url: str) -> int:
    """Return the numeric ID of one PR-comment locator."""
    match = merge_trace.COMMENT_LOCATOR.fullmatch(url)
    if match is None:
        raise RuntimeError(
            "Merge evidence summary: invalid URL. Delete the marker comment."
        )
    return int(match.group("comment"))


def ensure_summary(
    github: GitHub,
    repo: str,
    pr_number: int,
    record: dict[str, object],
    data: bytes,
) -> str:
    """Create, or replace in place, the PR's single evidence summary."""
    summaries = [
        comment
        for comment in github.pages(
            repo, f"issues/{pr_number}/comments?per_page=100"
        )
        if merge_trace.is_summary(str(comment.get("body") or ""))
    ]
    if len(summaries) > 1:
        raise RuntimeError(
            "Merge evidence summary: more than one. Remove the extra "
            "marker comments."
        )
    body = merge_trace.summary_comment(record, data)
    if not summaries:
        created = github.comment(repo, pr_number, body)
        url = str(created.get("html_url") or "")
        comment_id(url)
        return url
    existing = summaries[0]
    url = str(existing.get("html_url") or "")
    comment_id(url)
    try:
        current = merge_trace.parse_summary(str(existing.get("body") or ""))
    except merge_trace.EvidenceError:
        current = None
    if current is not None and current.status != "attempt":
        raise RuntimeError(
            "Merge evidence summary: records a completed merge "
            f"({current.status}). Do not change it."
        )
    if current is None or current.record != record or current.data != data:
        github.edit_comment(repo, comment_id(url), body)
    return url


def security_trailer(snapshot: dict[str, object]) -> str:
    """Name the linked Issue's `security` risks, or '' (Issue #1602)."""
    trace = snapshot.get("requirement_trace")
    if not isinstance(trace, dict) or not trace.get("security"):
        return ""
    return f"#{trace['issue']}:{','.join(map(str, trace['security']))}"


# Issue #1850: the squash trailer is written only after the pull request has
# materialized its version, so a release-only head names the same risks
# itself. `release_policy.py` reproduces its notes from this trailer.
RELEASE_ONLY_SUBJECT = re.compile(r"^chore\(main\): release ")
SECURITY_LINE = re.compile(r"(?m)^CSARC-Security: (.*)$")


def release_security_problem(snapshot: dict[str, object], message: str) -> str:
    """Return why a version commit's security trailer is wrong, or ''."""
    if not isinstance(snapshot.get("requirement_trace"), dict):
        return ""
    if not RELEASE_ONLY_SUBJECT.match(message):
        return ""
    expected = security_trailer(snapshot)
    if SECURITY_LINE.findall(message) == ([expected] if expected else []):
        return ""
    if expected:
        return (
            f"Version commit: needs exactly 'CSARC-Security: {expected}' for "
            "the linked Issue's security risks. Rerun prepare-candidate with "
            f"--security '{expected}' and commit that trailer."
        )
    return (
        "Version commit: names a security risk that the linked Issue does "
        "not have. Rerun prepare-candidate without --security and drop the "
        "CSARC-Security trailer."
    )


def require_release_security(snapshot: dict[str, object]) -> None:
    """Stop a version commit that misses its Issue's security risks."""
    if not isinstance(snapshot.get("requirement_trace"), dict):
        return
    root = repository_root()
    config = csarc_config.load_config(root / ".csarc/config.yml")
    try:
        if not csarc_config.renders_release_workflow(config):
            return
    except ValueError as error:
        raise RuntimeError(str(error)) from error
    message = run(
        [
            "git",
            "-C",
            str(root),
            "show",
            "-s",
            "--format=%B",
            str(snapshot["head_sha"]),
        ]
    )
    if problem := release_security_problem(snapshot, message):
        raise RuntimeError(problem)


def merge_trailers(
    contract: dict[str, Any],
    snapshot: dict[str, object],
    lease: dict[str, Any],
    locator: str,
    record: dict[str, object],
) -> list[tuple[str, str]]:
    """Build the fixed squash trailers for one lifecycle merge."""
    values: dict[str, str | list[str]] = {
        "CSARC-Evidence": locator,
        "CSARC-Evidence-SHA256": str(record["digest"]),
        "CSARC-Evidence-Tree": str(lease["head_tree"]),
        "CSARC-Trust": str(record["trust"]),
        "CSARC-Route": str(record["route"]),
        "CSARC-Approval": str(snapshot.get("authorization_source") or ""),
        "CSARC-Authorization": str(snapshot.get("authorization_url") or ""),
    }
    if value := security_trailer(snapshot):
        values["CSARC-Security"] = value
    try:
        return merge_trace.build_trailers(contract, values)
    except merge_trace.EvidenceError as error:
        raise RuntimeError(str(error)) from error


def pull_commits(
    github: GitHub, repo: str, pr_number: int
) -> list[dict[str, Any]]:
    """Read every commit object of the pull request being squashed."""
    return [
        item
        for item in github.pages(
            repo, f"pulls/{pr_number}/commits?per_page=100"
        )
        if isinstance(item, dict)
    ]


def sync_source(
    github: GitHub, repo: str, route: str, head_sha: str
) -> str | None:
    """Return the main parent of a routine sync head, else None (#1822)."""
    if route != "sync":
        return None
    parents = sync_parents(github, repo, head_sha)
    source = parents[1] if len(parents) == 2 else None
    return source if isinstance(source, str) else None


def pull_commit_messages(
    github: GitHub, repo: str, pr_number: int
) -> list[str]:
    """Read every commit message of the pull request being squashed."""
    return [
        str((item.get("commit") or {}).get("message") or "")
        for item in github.pages(
            repo, f"pulls/{pr_number}/commits?per_page=100"
        )
    ]


def non_required_trace(
    snapshot: dict[str, object], lease: dict[str, Any], suffix: str
) -> list[str]:
    """Keep each failed non-required check visible after merge (#1661)."""
    failures = non_required_failures(snapshot)
    if not failures:
        return []
    return [
        f"non-required-check-trace: failed={len(failures)} "
        f"head={lease['head_sha']} {suffix}; did not block the merge: "
        + ", ".join(f"{x['name']} ({x['conclusion']})" for x in failures)
    ]


def trace_lines(
    snapshot: dict[str, object], lease: dict[str, Any], suffix: str
) -> list[str]:
    """Return the audit trace lines recorded in the summary status."""
    lines: list[str] = []
    # Issue #1239: new settings judged by a release schema stay visible.
    if str(snapshot.get("schema_source") or "base") != "base":
        lines.append(
            f"schema-trace: schema_source={snapshot['schema_source']} {suffix}"
        )
    if snapshot.get("reviewed_bypass") is True:
        reason = (
            "exact-head-copilot-review"
            if snapshot.get("authorization_source") == "copilot"
            else "self-merge"
            if snapshot.get("authorization_source") == "self-merge"
            else "exact-head-review"
        )
        lines.append(
            "bypass-trace: "
            f"release_level={snapshot['release_level']} "
            f"route={snapshot['bypass_route']} "
            f"actor={lease['actor']} reason={reason} {suffix}"
        )
    if snapshot.get("authorization_source") == "copilot":
        lines.append(
            "copilot-review-trace: "
            f"review={snapshot['authorization_url']} "
            f"head={lease['head_sha']} actor={lease['actor']} {suffix}"
        )
    rule: Any = snapshot.get("merge_rule") or {}
    who: Any = rule.get("merger") or {}
    sync: Any = snapshot.get("docs_sync_trace") or {}
    if snapshot.get("protection") == "docs-sync":
        # Issue #1466 (ADR D12): the source package and the runner's role.
        lines.append(
            "docs-sync-trace: "
            f"source={sync['repository']} tag={sync['tag']} "
            f"commit={sync['commit']} package_sha256={sync['package_sha256']} "
            f"runner={lease['actor']} role={who.get('role', '-')} "
            f"head={lease['head_sha']} {suffix}"
        )
    elif snapshot.get("server_enforcement") == "none":
        # Issue #1653: no Ruleset; the role and merge rule decided it.
        lines.append(
            "lifecycle-trace: "
            f"merger={lease['actor']} role={who.get('role', '-')} "
            f"category={rule.get('category', '-')} server_enforcement=none "
            f"head={lease['head_sha']} {suffix}; no Ruleset enforced this "
            "merge, lifecycle revalidated every control"
        )
    scope = snapshot.get("dependabot_update_scope")
    if isinstance(scope, list) and scope:
        lines.append(
            "dependabot-trace: "
            f"kind={snapshot['dependabot_head']} "
            f"update_types={','.join(str(item) for item in scope)} "
            f"route=dependabot release_level={snapshot['release_level']} "
            f"{suffix}"
        )
    lines += non_required_trace(snapshot, lease, suffix)
    local_evidence = snapshot.get("local_verification")
    if isinstance(local_evidence, dict):
        lines.append(
            "local-verification-trace: "
            f"head={lease['head_sha']} tree={local_evidence['tree_sha']} "
            f"base={lease['base_sha']} tier={local_evidence['tier']} "
            f"scopes={','.join(local_evidence['scopes'])} {suffix} "
            "trust=self-attested-local; this is not trusted hosted evidence"
        )
    if any(
        snapshot.get(key)
        for key in (
            "self_hosted_verification",
            "self_hosted_exit",
            "self_hosted_registration",
            "self_hosted_fallback",
        )
    ):
        lines += self_hosted_evidence.trace_lines(snapshot, suffix)
    return lines


# Issue #1907: promotion routes whose Milestone a merge may close.
PROMOTION_ROUTE = re.compile(
    r"^(?:promote|dev)/m([1-9][0-9]*)-[a-z0-9][a-z0-9-]*$"
)
# GitHub closes the tracker from the closing keyword just after the merge.
MILESTONE_CLOSE_ATTEMPTS = 4
MILESTONE_CLOSE_DELAY = 3


def close_promotion_milestone(repo: str, refs: tuple[str, str]) -> None:
    """Close a promoted Milestone that is not csarc-owned (#1907)."""
    base_ref, head_ref = refs
    route = PROMOTION_ROUTE.fullmatch(head_ref)
    root = repository_root()
    if (
        base_ref != "main"
        or route is None
        or (root / ".github/workflows/pr-policy.yml").is_file()
        or not Path(__file__).with_name("sync_milestone_state.py").is_file()
    ):
        return
    number = int(route.group(1))
    config = csarc_config.load_config(root / ".csarc/config.yml")
    if csarc_config.resolve_release_ownership(config) == "csarc-owned":
        return
    decision = milestone_state.close_promoted_milestone(repo, number)
    for _ in range(MILESTONE_CLOSE_ATTEMPTS - 1):
        if decision.allowed or "Issue is still open" not in decision.summary:
            break
        time.sleep(MILESTONE_CLOSE_DELAY)
        decision = milestone_state.close_promoted_milestone(repo, number)
    if not decision.allowed:
        raise RuntimeError(
            "Promotion merge: done, but the Milestone stays open. "
            f"{decision.summary.rstrip('.')}."
        )
    sys.stdout.write(f"OK: {decision.summary}\n")


def merge(args: argparse.Namespace, github: GitHub) -> None:  # noqa: C901
    """Merge only when the lease and exact-head controls are enforced."""
    lease = caller_lease(args, github)
    if landed := merged_pull(github, lease):
        close_merged(github, lease, landed)
        release(args, github)
        sys.stdout.write("OK: Already merged; lease released.\n")
        return
    try:
        contract = merge_trace.load_contract()
    except merge_trace.EvidenceError as error:
        raise RuntimeError(str(error)) from error
    snapshot = args_snapshot(github, lease, args)
    if snapshot["merge_mode"] != "agent":
        permission = str(snapshot.get("merge_permission") or "blocked")
        step = (
            "A human maintainer must merge it manually, untraced"
            if permission == "manual-only"
            else "Fix the condition before a merge"
        )
        raise RuntimeError(
            f"Agent merge is {permission}: "
            f"{snapshot.get('protection_reason') or 'protection is unproven'}"
            f". {step}."
        )
    print_policy_self_test(snapshot)
    warn_non_required_checks(snapshot)
    sys.stdout.write(merge_rule_line(snapshot))
    require_release_security(snapshot)
    candidate_evidence = revalidate_release_candidate(
        github,
        lease,
        str(snapshot.get("head_ref") or ""),
        str(snapshot.get("release_level") or ""),
    )
    if candidate_evidence:
        # message-pattern: allow X2 release_policy output without change
        sys.stdout.write(candidate_evidence.rstrip() + "\n")
    snapshot = args_snapshot(github, lease, args)
    title = str(snapshot["title"])
    require_head_contains_base(github, args.repo, lease)
    # Because the head contains the base, the squash tree is the head tree;
    # read it back before merging and bind it to the evidence.
    if commit_tree_sha(github, args.repo, args.head_sha) != lease["head_tree"]:
        raise RuntimeError(
            "tree-mismatch: the head tree differs from the verified "
            "tree. Rerun verification."
        )
    # Issue #1596: one delivery record, with the validated lease chain, in
    # the same summary and digest as before.
    data, trust = merge_evidence(
        snapshot, lease, lease_chain_record(github, lease)
    )
    route = str(snapshot.get("trailer_route") or "issue")
    try:
        record = merge_trace.envelope(
            data,
            trust=trust,
            route=route,
            version=merge_trace.DELIVERY_RECORD_VERSION,
        )
    except merge_trace.EvidenceError as error:
        raise RuntimeError(str(error)) from error
    # The only pre-merge write is the durable evidence summary; every trace
    # waits until the merge is read back (Issue #1073).
    locator = ensure_summary(github, args.repo, args.pr_number, record, data)
    trailers = merge_trailers(contract, snapshot, lease, locator, record)
    message = merge_trace.squash_message(
        merge_trace.breaking_footers(
            merge_trace.branch_messages(
                pull_commits(github, args.repo, args.pr_number),
                sync_source(github, args.repo, route, args.head_sha),
            )
        ),
        trailers,
    )
    confirm_refs(lease)
    if branch_sha(github, args.repo, lease["base_ref"]) != lease["base_sha"]:
        raise RuntimeError(
            "Destination branch: advanced before merge. Update the branch."
        )
    try:
        result = github.merge(
            args.repo, args.pr_number, args.head_sha, title, message
        )
    except RuntimeError:
        # GitHub may merge although the response is lost.
        if not (landed := merged_pull(github, lease)):
            raise
        result = {"merged": True, "sha": landed["sha"]}
    merge_sha = result.get("sha")
    if result.get("merged") is not True or not isinstance(merge_sha, str):
        raise RuntimeError(
            "Merge: GitHub did not merge it synchronously. Check the PR."
        )
    merged = github.get(args.repo, f"pulls/{args.pr_number}")
    merge_commit = github.get(args.repo, f"git/commits/{merge_sha}")
    parents = (
        merge_commit.get("parents") if isinstance(merge_commit, dict) else None
    )
    if (
        not isinstance(merged, dict)
        or merged.get("merged") is not True
        or (merged.get("head") or {}).get("sha") != args.head_sha
        or merged.get("merge_commit_sha") != merge_sha
        or branch_sha(github, args.repo, lease["base_ref"]) != merge_sha
        or not isinstance(parents, list)
        or [item.get("sha") for item in parents if isinstance(item, dict)]
        != [lease["base_sha"]]
    ):
        raise RuntimeError(
            "Merged pull request: state differs from the response. Run 'gh pr "
            "view'."
        )
    commit = merge_commit if isinstance(merge_commit, dict) else {}
    merged_tree = (commit.get("tree") or {}).get("sha")
    merged_trailers = merge_trace.parse_trailers(
        str(commit.get("message") or "")
    )
    suffix = f"merge={merge_sha} evidence={locator}"
    status = (
        "tree-mismatch"
        if merged_tree != lease["head_tree"]
        else "trailer-mismatch"
        if merged_trailers != trailers
        else "merged"
    )
    result_name = "traced" if status == "merged" else status
    lines = [
        f"merge-trace: result={result_name} {suffix} tree={merged_tree} "
        f"expected_tree={lease['head_tree']} route={route} trust={trust} "
        f"actor={lease['actor']} server_enforcement="
        f"{snapshot.get('server_enforcement') or 'ruleset'} "
        f"identity={snapshot.get('merge_identity') or 'unknown'}"
    ]
    if status == "merged":
        lines.extend(trace_lines(snapshot, lease, suffix))
        # Issue #1596 (AC2): the release enters the record before the refs
        # are deleted; a mismatch keeps the refs and so has no release.
        lines.append(
            f"lease-trace: release={lease['lease_commit']} "
            f"by={lease['actor']} at="
            f"{datetime.now(UTC).isoformat().replace('+00:00', 'Z')} {suffix}"
        )
    github.edit_comment(
        args.repo,
        comment_id(locator),
        merge_trace.summary_comment(record, data, status, lines),
    )
    if status != "merged":
        raise RuntimeError(
            f"{status}: merge commit {merge_sha} lacks the verified tree "
            "or trailers. Run 'git show --stat' on it."
        )
    release_refs(lease)
    close_promotion_milestone(
        args.repo, (str(lease["base_ref"]), str(snapshot.get("head_ref") or ""))
    )


def release(args: argparse.Namespace, github: GitHub) -> None:
    """Release only the exact lease held by this evidence file."""
    lease = caller_lease(args, github)
    if (
        lease["repository"].casefold() != args.repo.casefold()
        or lease["pull_request"] != args.pr_number
    ):
        raise RuntimeError("Lease: not for this pull request. Use its lease.")
    require_origin(args.repo)
    require_committed_lease(github, lease)
    release_refs(lease)


def authorization_template(args: argparse.Namespace, github: GitHub) -> None:
    """Print the exact statement a human maintainer may post."""
    lease = caller_lease(args, github)
    require_lease(github, lease, args.repo, args.pr_number, args.head_sha)
    sys.stdout.write(
        authorization_statement(args.repo, args.pr_number, args.head_sha)
    )


def issue_body_arguments(body_file: Path | None) -> list[str]:
    """Validate and return the optional GitHub CLI body arguments."""
    if body_file is None:
        return []
    if not body_file.is_file():
        raise RuntimeError("Issue body file: missing. Create it.")
    return ["--body-file", str(body_file)]


def edit_standalone_issue(args: argparse.Namespace, github: GitHub) -> None:
    """Edit an Issue only after proving the target is not a pull request."""
    values = [
        *args.add_label,
        *args.remove_label,
        *args.add_assignee,
        *([args.issue_type] if args.issue_type else []),
    ]
    if REPOSITORY.fullmatch(args.repo) is None or args.issue_number < 1:
        raise RuntimeError(
            "Issue: invalid identity. Pass a positive Issue number."
        )
    if (not values and not args.remove_type and args.body_file is None) or any(
        not value or "\n" in value for value in values
    ):
        raise RuntimeError(
            "Issue metadata: empty or multi-line. Pass one-line values."
        )
    issue = github.get(args.repo, f"issues/{args.issue_number}")
    if (
        not isinstance(issue, dict)
        or issue.get("number") != args.issue_number
        or issue.get("pull_request") is not None
    ):
        raise RuntimeError("Target: not a standalone Issue. Choose one.")
    command = [
        "gh",
        "issue",
        "edit",
        str(args.issue_number),
        "--repo",
        args.repo,
    ]
    for label in args.add_label:
        command.extend(("--add-label", label))
    for label in args.remove_label:
        command.extend(("--remove-label", label))
    for assignee in args.add_assignee:
        command.extend(("--add-assignee", assignee))
    command.extend(issue_body_arguments(args.body_file))
    if args.issue_type:
        command.extend(("--type", args.issue_type))
    elif args.remove_type:
        command.append("--remove-type")
    run(command)


def work_closure_message(binding: dict[str, object]) -> str:
    """Return exact, replay-safe evidence for one work Issue closure."""
    return f"{WORK_CLOSURE_MARKER}\n\n`{canonical_json(binding)}`"


def prior_closure(
    github: GitHub, binding: dict[str, object], text: str, merged_at: str
) -> bool:
    """Return whether evidence binds an earlier merged PR to this Issue."""
    try:
        prior = json.loads(text.removeprefix(WORK_CLOSURE_MARKER).strip("\n`"))
        number = prior["pull_request"]
        pull: Any = github.get(str(binding["repository"]), f"pulls/{number}")
        keys = ("base_ref", "issue", "repository", "schema_version")
        return (
            text == work_closure_message(prior)
            and all(prior[key] == binding[key] for key in keys)
            and number != binding["pull_request"]
            and pull["merged"] is True
            and str(pull["merged_at"]) < merged_at
            and pull["head"]["sha"] == prior["head_sha"]
            and pull["base"]["ref"] == prior["base_ref"]
            and pull["merge_commit_sha"] == prior["merge_commit_sha"]
        )
    except (ValueError, LookupError, TypeError):
        return False


def close_work_issue(  # noqa: C901
    args: argparse.Namespace, github: GitHub
) -> None:
    """Close one Issue only after its exact work PR reaches its dev branch."""
    if (
        REPOSITORY.fullmatch(args.repo) is None
        or args.pr_number < 1
        or SHA.fullmatch(args.head_sha) is None
    ):
        raise RuntimeError(
            "Work Issue closure: invalid input. Pass --pr-number and "
            "--head-sha."
        )
    repository = github.get(args.repo, "")
    pull = github.get(args.repo, f"pulls/{args.pr_number}")
    if not isinstance(repository, dict) or not isinstance(pull, dict):
        raise RuntimeError(
            f"Work Issue closure: state unavailable. {GH_RETRY}."
        )
    head = pull.get("head") or {}
    base = pull.get("base") or {}
    head_repo = head.get("repo") or {} if isinstance(head, dict) else {}
    merge_sha = pull.get("merge_commit_sha")
    if (
        pull.get("number") != args.pr_number
        or pull.get("state") != "closed"
        or pull.get("merged") is not True
        or not isinstance(pull.get("merged_at"), str)
        or not isinstance(head, dict)
        or head.get("sha") != args.head_sha
        or not isinstance(head_repo, dict)
        or str(head_repo.get("full_name", "")).casefold()
        != args.repo.casefold()
        or not isinstance(base, dict)
        or not isinstance(merge_sha, str)
        or SHA.fullmatch(merge_sha) is None
    ):
        raise RuntimeError(
            "Merged pull request: invalid identity or head. Pass the merged PR "
            "number and head SHA."
        )
    parse_time(pull["merged_at"], "Pull request merge")
    default_branch = repository.get("default_branch")
    base_ref = base.get("ref")
    head_ref = head.get("ref")
    if not isinstance(default_branch, str) or not isinstance(base_ref, str):
        raise RuntimeError(
            f"Pull request: destination unavailable. {GH_RETRY}."
        )
    if base_ref == default_branch:
        sys.stdout.write(
            f"NOTICE: PR #{args.pr_number}: default-branch closing remains "
            "GitHub-native.\n"
        )
        return
    delivery = DELIVERY_BRANCH.fullmatch(base_ref)
    work = ISSUE_WORK_BRANCH.fullmatch(str(head_ref or ""))
    if delivery is None or work is None:
        raise RuntimeError(
            "Merged pull request: not a Milestone work route. Run close-work "
            "only for dev/m* work."
        )
    issue_number = int(work.group(1))
    closing_issues = [
        int(value)
        for value in CLOSING_ISSUE.findall(str(pull.get("body") or ""))
    ]
    if closing_issues != [issue_number]:
        raise RuntimeError(
            "Work pull request: does not close its Issue. Fix the body."
        )
    issue = github.get(args.repo, f"issues/{issue_number}")
    if (
        not isinstance(issue, dict)
        or issue.get("number") != issue_number
        or issue.get("pull_request") is not None
    ):
        raise RuntimeError(
            "Work Issue: invalid identity. Fix the work branch name."
        )
    expected_milestone = int(delivery.group(1))
    issue_milestone = issue.get("milestone") or {}
    pull_milestone = pull.get("milestone") or {}
    if (
        not isinstance(issue_milestone, dict)
        or not isinstance(pull_milestone, dict)
        or issue_milestone.get("number") != expected_milestone
        or pull_milestone.get("number") != expected_milestone
    ):
        raise RuntimeError(
            "Work Issue: PR or dev branch disagrees. Fix the route."
        )
    binding: dict[str, object] = {
        "base_ref": base_ref,
        "head_sha": args.head_sha,
        "issue": issue_number,
        "merge_commit_sha": merge_sha,
        "pull_request": args.pr_number,
        "repository": args.repo,
        "schema_version": 1,
    }
    message = work_closure_message(binding)
    comments = github.pages(args.repo, f"issues/{issue_number}/comments")
    evidence = [
        str(comment.get("body") or "")
        for comment in comments
        if str(comment.get("body") or "").startswith(WORK_CLOSURE_MARKER)
    ]
    # #1335: a reopened Issue may be finished by a later merged PR.
    current = evidence[-1:] == [message]
    earlier = evidence[:-1] if current else evidence
    if message in earlier or not all(
        prior_closure(github, binding, text, pull["merged_at"])
        for text in earlier
    ):
        raise RuntimeError(
            "Work Issue: conflicting closure evidence. Run 'gh issue view'."
        )
    state = issue.get("state")
    if state == "closed":
        if issue.get("state_reason") != "completed" or not current:
            raise RuntimeError(
                "Work Issue: closed without matching evidence. Reopen it."
            )
        sys.stdout.write(
            f"NOTICE: Issue #{issue_number} is already closed by PR "
            f"#{args.pr_number}.\n"
        )
        return
    if state != "open":
        raise RuntimeError("Work Issue: invalid state. Run 'gh issue view'.")
    if not current:
        github.comment(args.repo, issue_number, message)
    result = github.close_issue(args.repo, issue_number)
    if (
        result.get("number") != issue_number
        or result.get("state") != "closed"
        or result.get("state_reason") != "completed"
    ):
        raise RuntimeError(
            "Issue closure: GitHub did not confirm it. Run 'gh issue view'."
        )
    sys.stdout.write(
        f"OK: Issue #{issue_number} closed by merged PR #{args.pr_number}.\n"
    )


def compact_tokens(text: str) -> str:
    """Remove source-language separators without hiding command tokens."""
    return re.sub(r"[^a-z0-9_./@-]+", "", text.casefold())


def lifecycle_api_target(compact: str) -> bool:
    """Return whether text names a mutable pull-request or Issue endpoint."""
    repository = r"repos/(?:[^/?]+/)?[^/?]+"
    prefix = repository + r"/(?:pulls|issues)/[^/?]+"
    return bool(
        re.search(prefix + r"(?:[?]|$)", compact)
        or re.search(prefix + r"/(?:labels|milestones)(?:[/?-]|$)", compact)
        or re.search(repository + r"/pulls/.+?/merge(?:[?]|$)", compact)
    )


def declarative_writer_violations(text: str) -> list[str]:
    """Find GraphQL and action writers regardless of their host language."""
    compact = compact_tokens(text)
    graphql_writers = [
        "convert" + "pullrequest" + "todraft",
        "mark" + "pullrequest" + "readyforreview",
        "merge" + "pullrequest",
        "update" + "pullrequest",
        "add" + "labelstolabelable",
        "remove" + "labelsfromlabelable",
    ]
    violations = []
    if any(
        re.search(rf"(?:graphql|mutation).{{0,500}}{writer}", compact)
        for writer in graphql_writers
    ):
        violations.append("GraphQL PR lifecycle mutation")
    release_writer = "googleapis/" + "release-please-" + "action@"
    if release_writer in compact:
        violations.append("opaque release pull-request writer")
    return violations


def command_writer_violations(text: str) -> list[str]:
    """Find lifecycle writes in shell or YAML logical command blocks."""
    violations: list[str] = []
    shell = text.replace("\\\r\n", " ").replace("\\\n", " ")
    # A `\`` escaped backtick is a literal character inside a double-quoted
    # bash string, never command substitution, so text between a pair of
    # them is documentation (e.g. a human-facing message describing a
    # command to run), not something this file executes. Drop those spans,
    # and whole-line `#` comments for the same reason, before matching so
    # described commands cannot combine with unrelated text into a false
    # write (#643).
    shell = re.sub(r"\\`.*?\\`", "", shell, flags=re.DOTALL)
    lines = [
        "" if line.lstrip().startswith("#") else line
        for line in shell.splitlines()
    ]
    blocks = [*lines, "\n".join(lines)]
    for block in blocks:
        compact = compact_tokens(block)
        if any(
            f"ghpr{operation}" in compact
            for operation in ("ready", "edit", "merge")
        ):
            violations.append("direct gh pr lifecycle command")
        if "ghprcreate" in compact:
            violations.append("direct gh pr creation")
        if "ghissueedit" in compact and any(
            option in compact
            for option in (
                "--add-label",
                "--remove-label",
                "--milestone",
                "--remove-milestone",
            )
        ):
            violations.append("gh issue metadata write")
        if "ghapi" in compact and lifecycle_api_target(compact):
            lowered = block.casefold()
            markers = re.findall(r"(?:--method|-x)", lowered)
            methods = re.findall(
                r"(?:--method|-x)[\s='\"`\\]*([a-z]+)", lowered
            )
            fields = any(
                option in compact
                for option in ("--field", "--raw-field", "--input", "-f")
            )
            if (
                len(methods) != len(markers)
                or any(
                    method not in {"get", "head", "options"}
                    for method in methods
                )
                or (not methods and fields)
            ):
                violations.append("REST pull-request or issue metadata write")

    return violations + declarative_writer_violations(text)


def ast_name(node: ast.AST, aliases: dict[str, str]) -> str:
    """Return a dotted call name, resolving imported module aliases."""
    if isinstance(node, ast.Name):
        return aliases.get(node.id, node.id)
    if isinstance(node, ast.Attribute):
        prefix = ast_name(node.value, aliases)
        return f"{prefix}.{node.attr}" if prefix else node.attr
    if isinstance(node, ast.Call):
        name = ast_name(node.func, aliases)
        return f"{name}()" if name else ""
    return ""


def ast_text(node: ast.AST, values: dict[str, str]) -> str | None:
    """Resolve string constants while retaining safe dynamic placeholders."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        return values.get(node.id)
    if isinstance(node, ast.JoinedStr):
        return "".join(
            value.value
            if isinstance(value, ast.Constant) and isinstance(value.value, str)
            else "dynamic"
            for value in node.values
        )
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = ast_text(node.left, values)
        right = ast_text(node.right, values)
        return None if left is None or right is None else left + right
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "str"
    ):
        return "dynamic"
    return None


def ast_argv(
    node: ast.AST, values: dict[str, str], sequences: dict[str, list[str]]
) -> list[str] | None:
    """Resolve a constant subprocess argv, preserving dynamic arguments."""
    if isinstance(node, ast.Name):
        return sequences.get(node.id)
    if isinstance(node, (ast.List, ast.Tuple)):
        result: list[str] = []
        for item in node.elts:
            if isinstance(item, ast.Starred):
                expanded = ast_argv(item.value, values, sequences)
                if expanded is None:
                    return None
                result.extend(expanded)
                continue
            result.append(ast_text(item, values) or "dynamic")
        return result
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = ast_argv(node.left, values, sequences)
        right = ast_argv(node.right, values, sequences)
        return None if left is None or right is None else left + right
    text = ast_text(node, values)
    return [text] if text is not None else None


def python_writer_violations(text: str) -> list[str]:  # noqa: C901
    """Inspect Python calls structurally instead of flattening source text."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    aliases: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for item in node.names:
                aliases[item.asname or item.name] = item.name
        elif isinstance(node, ast.ImportFrom) and node.module:
            for item in node.names:
                aliases[item.asname or item.name] = f"{node.module}.{item.name}"

    values: dict[str, str] = {}
    sequences: dict[str, list[str]] = {}
    clients: dict[str, str] = {}
    violations: list[str] = []
    subprocess_calls = {
        "os.popen",
        "os.system",
        "subprocess.call",
        "subprocess.check_call",
        "subprocess.check_output",
        "subprocess.Popen",
        "subprocess.run",
    }
    write_methods = {"delete", "patch", "post", "put"}
    known_methods = write_methods | {"get", "head", "options"}
    events = sorted(
        (
            node
            for node in ast.walk(tree)
            if isinstance(
                node, (ast.Assign, ast.AnnAssign, ast.AugAssign, ast.Call)
            )
        ),
        key=lambda node: (node.lineno, node.col_offset),
    )
    for node in events:
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = (
                node.targets if isinstance(node, ast.Assign) else [node.target]
            )
            value = node.value
            client = (
                ast_name(value.func, aliases).casefold().replace("()", "")
                if isinstance(value, ast.Call)
                else ""
            )
            resolved_text = (
                ast_text(value, values) if value is not None else None
            )
            resolved_argv = (
                ast_argv(value, values, sequences)
                if value is not None
                else None
            )
            for target_node in targets:
                if not isinstance(target_node, ast.Name):
                    continue
                values.pop(target_node.id, None)
                sequences.pop(target_node.id, None)
                clients.pop(target_node.id, None)
                if resolved_text is not None:
                    values[target_node.id] = resolved_text
                if resolved_argv is not None:
                    sequences[target_node.id] = resolved_argv
                if client in {
                    "httpx.asyncclient",
                    "httpx.client",
                    "requests.session",
                }:
                    clients[target_node.id] = client
            continue
        if isinstance(node, ast.AugAssign):
            if not isinstance(node.op, ast.Add) or not isinstance(
                node.target, ast.Name
            ):
                continue
            name = node.target.id
            added_text = ast_text(node.value, values)
            if name in values and added_text is not None:
                values[name] += added_text
            else:
                values.pop(name, None)
            added_argv = ast_argv(node.value, values, sequences)
            if name in sequences and added_argv is not None:
                sequences[name] = [*sequences[name], *added_argv]
            else:
                sequences.pop(name, None)
            clients.pop(name, None)
            continue

        name = ast_name(node.func, aliases)
        if name in subprocess_calls and node.args:
            argv = ast_argv(node.args[0], values, sequences)
            if argv is not None:
                violations.extend(command_writer_violations(" ".join(argv)))

        parts = name.casefold().replace("()", "").split(".")
        if parts and parts[0] in clients:
            parts = [*clients[parts[0]].split("."), *parts[1:]]
        root = parts[0] if parts else ""
        leaf = parts[-1] if parts else ""
        if root not in {"httpx", "requests", "urllib"}:
            continue
        keywords = {item.arg: item.value for item in node.keywords if item.arg}
        method: str | None = None
        url_node: ast.AST | None = None
        urllib_request = name.casefold().endswith("urllib.request.request")
        urllib_urlopen = name.casefold().endswith("urllib.request.urlopen")
        first_url = node.args[0] if node.args else keywords.get("url")
        if urllib_request:
            url_node = first_url
            method_node = keywords.get("method")
            if method_node is not None:
                resolved = ast_text(method_node, values)
                method = resolved.casefold() if resolved is not None else None
            elif "data" in keywords or len(node.args) > 1:
                method = "post"
            else:
                method = "get"
        elif urllib_urlopen:
            url_node = first_url
            method = (
                "post" if "data" in keywords or len(node.args) > 1 else "get"
            )
        elif leaf in known_methods:
            method = leaf
            url_node = first_url
        elif leaf == "request":
            method_node = node.args[0] if node.args else keywords.get("method")
            url_node = (
                node.args[1] if len(node.args) > 1 else keywords.get("url")
            )
            resolved = (
                ast_text(method_node, values)
                if method_node is not None
                else None
            )
            method = resolved.casefold() if resolved is not None else None
        else:
            continue
        url = ast_text(url_node, values) if url_node is not None else None
        lifecycle_target = url is not None and lifecycle_api_target(
            compact_tokens(url)
        )
        unresolved_urllib = (urllib_request or urllib_urlopen) and (
            (method is None and lifecycle_target)
            or (url is None and method in write_methods)
        )
        exposed = (
            lifecycle_target
            or root in {"httpx", "requests"}
            or unresolved_urllib
        )
        if method in write_methods and exposed:
            violations.append("Python HTTP client lifecycle mutation")
        elif method not in known_methods and exposed:
            violations.append("Python HTTP method cannot be proven read-only")
    return violations


def writer_violations(text: str) -> list[str]:
    """Find lifecycle writes in scripts and workflows."""
    try:
        ast.parse(text)
    except SyntaxError:
        found = command_writer_violations(text)
    else:
        found = declarative_writer_violations(text)
        found.extend(python_writer_violations(text))
    return sorted(set(found))


def _trusted_exact_path(
    root: Path, path: Path, trusted: frozenset[str]
) -> bool:
    """Trust only exact in-root paths from `trusted`, rejecting symlinks."""
    try:
        relative = path.relative_to(root)
    except ValueError:
        return False
    if relative.as_posix() not in trusted:
        return False
    current = root
    if current.is_symlink():
        return False
    for part in relative.parts:
        current /= part
        if current.is_symlink():
            return False
    try:
        resolved_root = root.resolve(strict=True)
        resolved = path.resolve(strict=True)
        resolved.relative_to(resolved_root)
    except FileNotFoundError:
        return False
    except ValueError:
        return False
    return resolved == resolved_root / relative


def canonical_scanner_helper(root: Path, path: Path) -> bool:
    """Trust only exact in-root helper paths without symlink components."""
    return _trusted_exact_path(
        root,
        path,
        frozenset(
            {
                ".csarc/scripts/pr_lifecycle.py",
                "template/.csarc/scripts/pr_lifecycle.py",
            }
        ),
    )


def dependabot_auto_merge_exemption(root: Path, path: Path) -> bool:
    """Trust the two exact dependabot-auto-merge.yml paths (see #602)."""
    return _trusted_exact_path(
        root,
        path,
        frozenset(
            {
                ".github/workflows/dependabot-auto-merge.yml",
                "template/.github/workflows/dependabot-auto-merge.yml",
            }
        ),
    )


def scan_writers(root: Path) -> None:
    """Fail when repository automation bypasses the lifecycle tool."""
    paths = [
        *root.glob(".github/workflows/*.yml"),
        *root.glob(".github/workflows/*.yaml"),
        *root.joinpath(".csarc/scripts").rglob("*"),
        *root.glob("template/.github/workflows/*.yml"),
        *root.glob("template/.github/workflows/*.yaml"),
        *root.joinpath("template/.csarc/scripts").rglob("*"),
    ]
    violations: list[str] = []
    for path in sorted(set(paths)):
        relative = path.relative_to(root)
        if (
            not path.is_file()
            or ("__pycache__" in relative.parts and path.suffix == ".pyc")
            or canonical_scanner_helper(root, path)
            or dependabot_auto_merge_exemption(root, path)
        ):
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError as error:
            raise RuntimeError(
                f"Automation file {relative}: not UTF-8. Save it as UTF-8."
            ) from error
        found = writer_violations(text)
        violations.extend(f"{relative}: {item}" for item in found)
    if violations:
        raise RuntimeError(
            "Unleased PR lifecycle writer: found.\n"
            + "\n".join(violations)
            + "\nRoute each write through 'pr_lifecycle.py'."
        )


def parser() -> argparse.ArgumentParser:
    """Build the command-line interface."""
    result = argparse.ArgumentParser(description=__doc__)
    commands = result.add_subparsers(required=True)
    acquire_command = commands.add_parser("acquire")
    acquire_command.add_argument("--repo", required=True)
    acquire_command.add_argument("--pr-number", required=True, type=int)
    acquire_command.add_argument("--head-sha", required=True)
    acquire_command.add_argument("--owner", required=True)
    acquire_command.add_argument("--actor", default="")
    acquire_command.add_argument(
        "--ttl-seconds", type=int, default=DEFAULT_TTL_SECONDS
    )
    acquire_command.add_argument("--output", type=Path, required=True)
    acquire_command.add_argument(
        "--renew",
        type=Path,
        help="lease evidence whose chain to keep for the same head and "
        "owner, live, expired, or released",
    )
    acquire_command.set_defaults(handler=acquire)
    scan_command = commands.add_parser("scan-writers")
    scan_command.add_argument("--root", type=Path, default=Path.cwd())
    scan_command.set_defaults(scan_root=True)
    create_command = commands.add_parser("create")
    create_command.add_argument("--repo", required=True)
    create_command.add_argument("--base", required=True)
    create_command.add_argument("--head", required=True)
    create_command.add_argument("--title", required=True)
    create_command.add_argument("--body-file", type=Path, required=True)
    create_command.set_defaults(handler=create_draft_pull)
    issue_edit = commands.add_parser("issue-edit")
    issue_edit.add_argument("--repo", required=True)
    issue_edit.add_argument("--issue-number", required=True, type=int)
    issue_edit.add_argument("--add-label", action="append", default=[])
    issue_edit.add_argument("--remove-label", action="append", default=[])
    issue_edit.add_argument("--add-assignee", action="append", default=[])
    issue_edit.add_argument("--body-file", type=Path)
    issue_type = issue_edit.add_mutually_exclusive_group()
    issue_type.add_argument("--type", dest="issue_type")
    issue_type.add_argument("--remove-type", action="store_true")
    issue_edit.set_defaults(handler=edit_standalone_issue)
    close_work = commands.add_parser("close-work")
    close_work.add_argument("--repo", required=True)
    close_work.add_argument("--pr-number", required=True, type=int)
    close_work.add_argument("--head-sha", required=True)
    close_work.set_defaults(handler=close_work_issue)
    trace = commands.add_parser("trace")
    trace.add_argument("--repo", required=True)
    trace.add_argument("--pr-number", required=True, type=int)
    trace.add_argument("--head-sha", required=True)
    trace.set_defaults(handler=trace_command)

    for name in (
        "state",
        "edit",
        "check",
        "merge",
        "authorization-template",
        "release",
        "recover",
    ):
        command = commands.add_parser(name)
        command.add_argument("--repo", required=True)
        command.add_argument("--pr-number", required=True, type=int)
        if name == "recover":
            command.add_argument("--apply", action="store_true")
            command.set_defaults(handler=recover)
        else:
            command.add_argument("--lease", type=Path, required=True)
        command.add_argument("--owner", required=True)
        command.add_argument("--actor", default="")
        if name != "release":
            command.add_argument("--head-sha", required=True)
        if name in {"check", "merge"}:
            command.add_argument(
                TRUSTED_RERUN_FLAG,
                dest="trusted_rerun",
                default="",
                help=argparse.SUPPRESS,
            )
            command.add_argument("--authorization-url", default="")
            command.add_argument("--quota-fallback-note-url", default="")
            command.add_argument(
                "--require-dependabot-head", action="store_true"
            )
        if name == "state":
            command.add_argument(
                "--state", choices=("ready", "draft"), required=True
            )
        if name == "edit":
            command.add_argument("--body-file", type=Path)
            for flag in EDIT_LISTS:
                command.add_argument(f"--{flag}", action="append", default=[])
            milestone = command.add_mutually_exclusive_group()
            milestone.add_argument("--milestone")
            milestone.add_argument("--remove-milestone", action="store_true")
        command.set_defaults(handler_name=name)
    return result


def main() -> None:
    """Run one fail-closed lifecycle operation."""
    args = parser().parse_args()
    github = GitHub()
    try:
        bootstrap_trusted_base(args)
        if hasattr(args, "scan_root"):
            scan_writers(args.root.resolve())
        elif hasattr(args, "handler"):
            args.handler(args, github)
        elif args.handler_name == "state":
            mutate_state(args, github)
        elif args.handler_name == "check":
            check(args, github)
        elif args.handler_name == "edit":
            edit_metadata(args, github)
        elif args.handler_name == "merge":
            merge(args, github)
        elif args.handler_name == "authorization-template":
            authorization_template(args, github)
        else:
            release(args, github)
    except (RuntimeError, json.JSONDecodeError) as error:
        sys.stderr.write(f"ERROR: {error}\n")
        raise SystemExit(1) from error
    finally:
        # Issue #2011: say which reads still used the gh login.
        sys.stdout.write(READ_TOKEN_SOURCE.summary())


if __name__ == "__main__":
    # Issue #1407: stop on native Windows before any Git or GitHub call.
    if sys.platform == "win32":
        raise SystemExit("ERROR: Native Windows: unsupported. Run in WSL2.")
    main()
