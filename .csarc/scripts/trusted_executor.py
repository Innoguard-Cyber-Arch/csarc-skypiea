#!/usr/bin/env python3
"""Stage the trusted-base verification executor and compare candidate gates.

Hosted `verify` runs from `pull_request_target`, so its workflow YAML always
comes from the default branch. Issue #1086: the files that decide what the
required result means -- the entry points, the stage gate, the path router,
and the configuration reader -- must also come from the trusted pull request
base instead of the candidate. `prepare` copies exactly that control set out
of the trusted base checkout before the candidate is checked out; the hosted
job then runs the staged entry point with `CSARC_VERIFICATION_SUBJECT_ROOT`
pointing at the exact candidate tree, so the checks themselves (tests, lint,
scans) still exercise the candidate's code. Issue #1325: in a generated
project the control set also holds every `.csarc/scripts` file and the
base's `.csarc/config.yml`, so the check scripts and the settings that
select steps come from the base too; the candidate's own tests and lint
configuration still run, because they are the subject.

`self-test` runs only after the authoritative result exists. It compares the
candidate's own router and configuration reader with the trusted decision and
labels every difference as non-authoritative; it always exits 0 so candidate
code can never decide the required result through it.

Issue #1069 (G2) extends the same boundary to merges and to generated
projects. This file is byte-identical in the template repository
(`scripts/`) and in generated projects (`.csarc/scripts/`), and it also owns
the base-commit policy: a read-only, fail-closed reader for the current
configuration schema (SPEC-009 schema 2, Issue #1071, through the shared
current-only `csarc_config` parser), the governance-switch route for changes to
`.csarc/scripts` or relaxed governance values, the release-channel
verification floor, and the materialized trusted base the local lifecycle
re-executes from. Candidate copies of these rules only ever run as a
non-authoritative self-test.

Issue #1106: the guided release candidate check (`release/v*` into the
default branch) also decides a required result, so `prepare --control-set
release` stages its entry point and every Python module beside it from the
same trusted base. The hosted job then validates the exact candidate tree
with that copy, and candidate code never runs in the step that holds a token.
"""

from __future__ import annotations

import argparse
import ast
import base64
import contextlib
import hashlib
import importlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from collections.abc import Generator, Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    csarc_config = importlib.import_module("csarc_config")
else:
    csarc_config = importlib.import_module(f"{__package__}.csarc_config")

EXECUTOR_TRUSTED = "trusted-base"
EXECUTOR_LEGACY = "candidate-legacy"
CONTROL_FILES = (
    "scripts/ci_tier.py",
    "scripts/csarc_config.py",
    "scripts/resolve-cache-root",
    "scripts/trusted_executor.py",
    "scripts/verification-step",
    "scripts/verify-fast",
    "scripts/verify-template.sh",
    # Issue #1333: the root security checks, their pinned tool installers,
    # and the secret-scan settings also come from the trusted base. The
    # candidate supplies only the files they read; generator and
    # consistency checks stay candidate-supplied.
    ".gitleaks.toml",
    *(
        f"scripts/{name}"
        for name in (
            "check-bypass-lifecycle",
            "check-update-conflicts",
            "check_action_pins.py",
            # Issue #1577: the #1569 registry check for new packages.
            "dependency_existence.py",
            "install-actionlint",
            "install-gitleaks",
            "install-osv-scanner",
            "install-shellcheck",
            "lint-workflows-shell",
            "release_phase_rulesets.py",
            "scan-secrets",
            # Issue #1826: the SAST stage's rules and scan program.
            "template_sast.py",
            "verify-dependencies",
        )
    ),
    # Issue #1826: the generated SAST step's installer and source.
    "template/.csarc/scripts/install-tool",
    "template/.csarc/scripts/resolve-cache-root",
    "template/.csarc/scripts/verify.jinja",
)
CONTROL_GLOBS = ("scripts/verify-stage-*",)
# Issue #1358: the protected checks' settings, staged when the base has
# them, so the checks never read the candidate's copies. Issue #1691: the
# secret scan compares the candidate's ignore list with this copy. Issue
# #1678: SAST applies only the base's reviewed exceptions.
CHECK_SETTINGS = (
    ".csarc/sast-exceptions.json",
    ".github/actionlint.yaml",
    ".gitleaksignore",
    ".shellcheckrc",
    "osv-scanner.toml",
    "zizmor.yml",
)
# Generated projects keep the same control set under .csarc/scripts, with
# `verify` as their full entry point (Issue #1069).
GENERATED_SCRIPTS = ".csarc/scripts"
GENERATED_CONTROL_FILES = (
    ".csarc/scripts/ci_tier.py",
    ".csarc/scripts/csarc_config.py",
    ".csarc/scripts/resolve-cache-root",
    ".csarc/scripts/trusted_executor.py",
    ".csarc/scripts/verification-step",
    ".csarc/scripts/verify",
    ".csarc/scripts/verify-fast",
)
# Issue #1325: a generated control set also carries every check script
# beside the entry points and the settings that select steps, so the
# hosted and VM runs never execute a candidate copy of a check. The
# candidate only supplies the files the checks read.
GENERATED_SETTINGS = ".csarc/config.yml"
MANIFEST = "trusted-executor.json"
# Issue #1106: the release control set is the guided candidate entry point
# plus every Python module in the same directory, so a module it loads
# indirectly can never fall back to a candidate copy.
RELEASE_ENTRY = "verify-release-candidate"
CONTROL_SET_VERIFICATION = "verification"
CONTROL_SET_RELEASE = "release"
CONTROL_SETS = (CONTROL_SET_VERIFICATION, CONTROL_SET_RELEASE)


def scripts_prefix(root: Path) -> str:
    """Return the control-script directory for the repository layout."""
    return (
        GENERATED_SCRIPTS
        if (root / GENERATED_SCRIPTS).is_dir()
        and not (root / "scripts" / "verify-template.sh").is_file()
        else "scripts"
    )


def release_control_paths(root: Path) -> list[str]:
    """Return the guided release candidate control set under `root`."""
    prefix = scripts_prefix(root)
    paths = {f"{prefix}/{RELEASE_ENTRY}"}
    paths.update(
        path.relative_to(root).as_posix()
        for path in (root / prefix).glob("*.py")
    )
    return sorted(paths)


def control_paths(
    root: Path, control_set: str = CONTROL_SET_VERIFICATION
) -> list[str]:
    """Return the sorted relative control-set paths present under `root`."""
    if control_set == CONTROL_SET_RELEASE:
        return release_control_paths(root)
    if control_set != CONTROL_SET_VERIFICATION:
        raise RuntimeError(
            f"Control set is unknown: {control_set}. "
            "Use 'verification' or 'release'."
        )
    settings = {
        path
        for path in CHECK_SETTINGS
        if (root / path).is_symlink() or (root / path).exists()
    }
    if scripts_prefix(root) == GENERATED_SCRIPTS:
        paths = {*GENERATED_CONTROL_FILES, GENERATED_SETTINGS, *settings}
        # Symbolic links are listed too, so prepare rejects them instead of
        # silently leaving that check to the candidate.
        paths.update(
            path.relative_to(root).as_posix()
            for path in (root / GENERATED_SCRIPTS).iterdir()
            if path.is_symlink() or path.is_file()
        )
        return sorted(paths)
    paths = {*CONTROL_FILES, *settings}
    for pattern in CONTROL_GLOBS:
        paths.update(
            path.relative_to(root).as_posix()
            for path in root.glob(pattern)
            if path.is_file()
        )
    return sorted(paths)


def is_control_path(path: str) -> bool:
    """Return whether one repository path belongs to the control set."""
    return (
        path in CONTROL_FILES
        or path == GENERATED_SETTINGS
        or path in CHECK_SETTINGS
        or PurePosixPath(path).parent.as_posix() == GENERATED_SCRIPTS
        or (path.startswith("scripts/verify-stage-") and "/" not in path[8:])
    )


def digest(path: Path) -> str:
    """Return the SHA-256 digest of one file."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def prepare(
    source: Path,
    destination: Path,
    control_set: str = CONTROL_SET_VERIFICATION,
) -> dict[str, str]:
    """Copy the trusted control set and record its manifest.

    The copy fails closed: a missing control file, a symbolic link, or an
    existing destination never produces a partially trusted executor.
    """
    source = source.resolve()
    if destination.exists():
        raise RuntimeError(
            f"Executor exists: {destination}. Delete that folder."
        )
    files: dict[str, str] = {}
    for relative in control_paths(source, control_set):
        origin = source / relative
        if origin.is_symlink() or not origin.is_file():
            raise RuntimeError(
                f"Trusted control file is missing or not a regular file: "
                f"{relative}. Restore it from the base commit."
            )
        files[relative] = digest(origin)
    for relative in files:
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source / relative, target)
        # Keep the trusted copy read-only so an accidental candidate write
        # fails loudly; this is not a sandbox against hostile test code.
        target.chmod(
            stat.S_IMODE(target.stat().st_mode)
            & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH)
        )
    manifest = {"executor": EXECUTOR_TRUSTED, "files": files}
    (destination / MANIFEST).write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return files


def verify_manifest(destination: Path) -> None:
    """Fail closed when the staged control set no longer matches its digest."""
    manifest = json.loads((destination / MANIFEST).read_text(encoding="utf-8"))
    files = manifest.get("files")
    if manifest.get("executor") != EXECUTOR_TRUSTED or not isinstance(
        files, dict
    ):
        raise RuntimeError(
            "Bad executor manifest: malformed. Rerun the 'verify' job."
        )
    for relative, expected in files.items():
        if digest(destination / relative) != expected:
            raise RuntimeError(
                f"Control file changed: {relative}. Rerun the 'verify' job."
            )


def load_plan(path: Path) -> dict[str, object] | None:
    """Read one router plan, or None when the candidate produced none."""
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return value if isinstance(value, dict) else None


def self_test_report(
    *,
    base_plan: dict[str, object] | None,
    candidate_plan: dict[str, object] | None,
    base_ownership: str,
    candidate_ownership: str,
    changed_files: list[str],
) -> list[str]:
    """Describe candidate-versus-trusted differences as non-authoritative."""
    lines = [
        "Candidate gate self-test (non-authoritative): the trusted-base "
        "executor already decided the required result; nothing below can "
        "change it.",
    ]
    changed_gate = sorted(
        path for path in changed_files if is_control_path(path)
    )
    if changed_gate:
        lines.append(
            "Candidate changes trusted control files (effective only after "
            "merge): " + ", ".join(changed_gate)
        )
    if base_plan is None:
        lines.append("Trusted plan is unavailable; no comparison was made.")
        return lines
    if candidate_plan is None:
        lines.append("Candidate router produced no readable plan.")
    else:
        for key in ("tier", "scopes", "run_project"):
            base_value = base_plan.get(key)
            candidate_value = candidate_plan.get(key)
            if base_value != candidate_value:
                lines.append(
                    f"Router difference {key}: trusted={base_value!r} "
                    f"candidate={candidate_value!r}"
                )
    if base_ownership != candidate_ownership:
        lines.append(
            "Config reader difference release_ownership: "
            f"trusted={base_ownership!r} candidate={candidate_ownership!r}"
        )
    if len(lines) == 1 + bool(changed_gate):
        lines.append("Candidate router and config reader agree with trusted.")
    return lines


# File-command and credential variables never reach candidate self-test code,
# so it cannot set environment, PATH, or outputs for later steps.
SCRUBBED_ENVIRONMENT = (
    "GH_TOKEN",
    "GITHUB_ENV",
    "GITHUB_OUTPUT",
    "GITHUB_PATH",
    "GITHUB_STATE",
    "GITHUB_STEP_SUMMARY",
    "GITHUB_TOKEN",
)


def candidate_environment() -> dict[str, str]:
    """Return the environment handed to candidate self-test code."""
    return {
        key: value
        for key, value in os.environ.items()
        if key not in SCRUBBED_ENVIRONMENT
        and not key.startswith(("ACTIONS_", "CSARC_VERIFICATION_"))
    }


def run_candidate_gate(
    candidate_root: Path, router_args: list[str], *, timeout: float = 120.0
) -> tuple[dict[str, object] | None, str]:
    """Run the candidate's router and config reader without authority."""
    environment = candidate_environment()
    prefix = scripts_prefix(candidate_root)
    with tempfile.TemporaryDirectory(prefix="candidate-gate-") as scratch:
        output = Path(scratch) / "plan.json"
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            subprocess.run(  # noqa: S603 - candidate self-test, no authority
                [
                    sys.executable,
                    str(candidate_root / prefix / "ci_tier.py"),
                    *router_args,
                    "--output-json",
                    str(output),
                ],
                cwd=candidate_root,
                env=environment,
                check=False,
                capture_output=True,
                timeout=timeout,
            )
        plan = load_plan(output)
    try:
        reader = subprocess.run(  # noqa: S603 - candidate self-test
            [
                sys.executable,
                str(candidate_root / prefix / "csarc_config.py"),
                "release_ownership",
            ],
            cwd=candidate_root,
            env=environment,
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError):
        return plan, "unavailable"
    ownership = reader.stdout.strip() if reader.returncode == 0 else ""
    return plan, ownership or "unavailable"


def read_router_args(path: Path) -> list[str]:
    """Read the NUL-terminated trusted router arguments to replay.

    Empty arguments (for example `--labels ""`) are kept; only the final
    terminator is dropped.
    """
    raw = path.read_bytes()
    if not raw.endswith(b"\0"):
        raise ValueError(
            "Router arguments are bad: no NUL end. Rerun the 'verify' job."
        )
    return [item.decode("utf-8") for item in raw[:-1].split(b"\0")]


def read_changed_files(path: Path | None) -> list[str]:
    """Read a NUL-separated changed-file list when one is available."""
    if path is None:
        return []
    try:
        raw = path.read_bytes()
    except OSError:
        return []
    return [
        item.decode("utf-8", "replace") for item in raw.split(b"\0") if item
    ]


# ---------------------------------------------------------------------------
# Issue #1069 (G2): base-commit policy shared by hosted and local gates.
# ---------------------------------------------------------------------------

SCHEMA_KEY = csarc_config.SCHEMA_KEY
# Issue #1071 (Q1) switched the writer to schema 2 only after this reader
# could validate it. The reader is current-only: legacy schemas are read by
# the pinned CLI's migration registry, never by repository scripts, and a
# later schema must first be added here in a trusted base before any writer
# emits it (#1058 decision 8).
CURRENT_SCHEMA = csarc_config.SCHEMA_VERSION
SUPPORTED_SCHEMAS = (CURRENT_SCHEMA,)

ROUTE_ORDINARY = "ordinary"
ROUTE_GOVERNANCE_SWITCH = "governance-switch"
GOVERNANCE_SWITCH_LABEL = "governance-switch"
GOVERNED_SCRIPTS = GENERATED_SCRIPTS + "/"
# Each tuple runs from the strictest to the most relaxed value.
GOVERNANCE_ORDER: dict[str, tuple[str, ...]] = {
    "admin_bypass": ("off", "beta-only", "always"),
    "copilot_review": ("off", "allowed"),
    "governance_mode": ("managed", "observe"),
    # SPEC-011: self-hosted is in neither order, so any switch to or from
    # it takes the reviewed route.
    "verification_mode_private": ("hosted", "local"),
    "verification_mode_public": ("hosted", "local"),
    # Issue #1665: turning the VM-outage fallback on relaxes the evidence.
    "self_hosted_fallback": ("off", "local"),
}
# Any change to the self-hosted registration is a governance switch.
GOVERNANCE_EXACT = csarc_config.SELF_HOSTED_KEYS
# Issue #1325: hosted CI reads release_ownership from the candidate to pick
# the release checks, so any change to it takes the reviewed route.
# Issue #1840: project_maturity changes the breaking-change bump rule.
GOVERNANCE_CHANGES = ("release_ownership", "project_maturity")
# Issue #1840: only a standalone stable pull request into `main` may switch
# the maturity; these labels, heads, and template upgrades are other routes.
MATURITY_KEY = "project_maturity"
MATURITY_ROUTE_LABELS = ("promotion", "hotfix", "release-recovery")
MATURITY_ROUTE_HEADS = (
    "dev/m",
    "promote/m",
    "release-please--",
    "release/v",
    "dependabot/",
    "automation/",
)
TEMPLATE_RELEASE_KEYS = ("commit_sha", "release_tag")
GOVERNANCE_FLAGS = ("enable_codeql",)
GOVERNANCE_LISTS = ("lifecycle", "scheduled_checks")
GOVERNANCE_MINIMUMS = ("coverage_threshold",)
# Issue #1233: naming a new single-writer merger widens who may merge.
GOVERNANCE_GRANTS = ("single_writer_merger",)
# Issue #1595: turning on the one-time delegation drops per-PR authorization.
GOVERNANCE_ENABLES = ("delegate_normal_changes",)

# Issue #1595: change levels from the trusted base's path rules.
LEVEL_DOCS = "docs"
LEVEL_NORMAL = "normal"
LEVEL_GOVERNANCE = "governance"
LEVELS = (LEVEL_DOCS, LEVEL_NORMAL, LEVEL_GOVERNANCE)
CHANGE_LEVELS = "policies/change-levels.json"
GENERATED_CHANGE_LEVELS = ".csarc/policies/change-levels.json"
CHANGE_LEVEL_LISTS = ("security_docs", "governance", "docs", "docs_exclude")

SUITE_RANK = {"fast": 0, "full": 1}
FULL_FLOOR_LABELS = frozenset({"hotfix", "promotion", "release-recovery"})
DELIVERY_BASE = re.compile(r"dev/m[1-9][0-9]*-[a-z0-9][a-z0-9-]*")
# GIT_* variables that only reach a remote; plain_git_env drops the rest.
# They come from the operator's own shell, never from pull request content:
# an SSH key command or an editor's askpass helper, HTTP and TLS settings,
# and the prompt switch. GIT_PROXY_COMMAND is dropped: it serves only the
# git:// protocol, which GitHub no longer offers.
GIT_TRANSPORT = (
    "GIT_ASKPASS",
    "GIT_HTTP_",
    "GIT_SSH",
    "GIT_SSL_",
    "GIT_TERMINAL_PROMPT",
)
GIT_TIMEOUT = 300
# Issue #1069: the trusted base re-run. -I ignores every PYTHON* variable,
# the script directory, and the user site; -B writes no bytecode; UTF-8
# mode keeps a non-UTF-8 locale from failing on a non-ASCII title.
TRUSTED_PYTHON_FLAGS = ("-I", "-B", "-X", "utf8")
# The PYTHON* variables the re-run sets, so that a Python it starts (such as
# ci_tier.py) has the same settings.
TRUSTED_PYTHON_ENV = {
    "PYTHONDONTWRITEBYTECODE": "1",
    "PYTHONNOUSERSITE": "1",
    "PYTHONUTF8": "1",
}
# Output settings that change no import; any other PYTHON* variable (such as
# PYTHONPATH, PYTHONHOME, or PYTHONSAFEPATH) is removed.
PYTHON_OUTPUT_ENV = ("PYTHONIOENCODING", "PYTHONUNBUFFERED", "PYTHONUTF8")
SHA = re.compile(r"[0-9a-f]{40}")
PULL_FILES_LIMIT = 3000


def config_schema(path: Path) -> int:
    """Return the declared configuration schema, failing closed if unknown."""
    values = csarc_config.parse_settings_text(
        path.read_text(encoding="utf-8"), path
    )
    try:
        return csarc_config.declared_schema(values, path)
    except csarc_config.SettingsError as error:
        raise ValueError(
            f"{error} Schema is too new: base reads schema {CURRENT_SCHEMA} "
            "only. Merge a reader of the new schema first."
        ) from error


def read_config(path: Path) -> dict[str, object]:
    """Read the current configuration schema without writing.

    Retired keys, unknown keys or metadata, missing intent, and any other
    schema fail closed; nothing is normalized from legacy defaults.
    """
    config_schema(path)
    return csarc_config.load_config(path)


# Issue #1239: a template upgrade can add settings this base cannot read.
RELEASES = "repos/Innoguard-Cyber-Arch/csarc-repo-template"


def gh_api(endpoint: str) -> Any:  # noqa: ANN401
    """Read one GitHub REST object with the operator's login; failures raise.

    The template repository is readable only by organization members
    (docs/adr/template-self-hosted-verification.md D2), so a failed read
    names the member login commands instead of a bare exit status.
    """
    command = ["gh", "api", endpoint]
    result = subprocess.run(command, capture_output=True, check=False)  # noqa: S603
    if result.returncode:
        detail = result.stderr.decode("utf-8", "replace").strip()
        raise RuntimeError(
            f"GitHub cannot read {endpoint}: {detail or 'gh failed'}. Run "
            "'gh auth login' as an organization member and 'gh auth "
            "setup-git', then run the lifecycle locally."
        )
    return json.loads(result.stdout)


class _Names(ast.NodeTransformer):
    """Inline string constants such as `KIND_TEXT`."""

    def __init__(self, names: dict[str, Any]) -> None:
        self.names = names

    def visit_Name(self, node: ast.Name) -> ast.AST:
        value = self.names.get(node.id)
        return ast.Constant(value) if isinstance(value, str) else node


def release_settings(tag: object, commit: object, api: Any) -> dict[str, Any]:  # noqa: ANN401
    """Read one immutable stable release's settings tables with `ast`."""
    if not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", str(tag)):
        raise RuntimeError(
            f"Release tag is invalid: {tag!r} is not a stable CSARC release "
            "tag. Upgrade from a published vX.Y.Z release."
        )
    release = api(f"{RELEASES}/releases/tags/{tag}")
    if (release["tag_name"], release["draft"], release["prerelease"]) != (
        tag,
        False,
        False,
    ) or not (release.get("published_at") and release.get("immutable")):
        raise RuntimeError(
            f"Release {tag} is unusable: it is not a published immutable "
            "stable release. Upgrade from a published stable release."
        )
    target = api(f"{RELEASES}/git/ref/tags/{tag}")["object"]
    while target["type"] == "tag":
        target = api(f"{RELEASES}/git/tags/{target['sha']}")["object"]
    if SHA.fullmatch(str(commit)) is None or target["sha"] != commit:
        raise RuntimeError(
            f"Release {tag} does not match the settings: the tag does not "
            f"point to _commit {commit}. Rerun the upgrade from that release."
        )
    path = "template/.csarc/scripts/csarc_config.py"
    source = api(f"{RELEASES}/contents/{path}?ref={commit}")["content"]
    names: dict[str, Any] = {}
    for node in ast.parse(base64.b64decode(source)).body:
        target = (
            getattr(node, "target", None) or getattr(node, "targets", [0])[0]
        )
        with contextlib.suppress(AttributeError, ValueError, TypeError):
            value = _Names(names).visit(getattr(node, "value", ast.AST()))
            names[target.id] = ast.literal_eval(value)
    if names.get("SCHEMA_VERSION") != CURRENT_SCHEMA:
        raise RuntimeError(
            f"Release {tag} is unusable: it writes another schema. Upgrade "
            f"from a release that writes schema {CURRENT_SCHEMA}."
        )
    return {**names["INTENT_SETTINGS"], **names.get("DECISION_SETTINGS", {})}


def read_candidate_config(
    path: Path,
    provenance: Path | None = None,
    api: Any = gh_api,  # noqa: ANN401
) -> tuple[dict[str, object], str]:
    """Read the candidate settings and name the schema that judged them.

    Unknown settings get a read-only inventory against the release `_commit`
    names; anything unexpected stops (dry-run inventory before action).
    Issue #1595: a settings change is governance level by path, so the
    inventory no longer waits for a governance-switch label.
    """
    try:
        return read_config(path), "base"
    except csarc_config.SettingsError:
        values = csarc_config.parse_settings_text(path.read_text("utf-8"), path)
        new = sorted(set(values) - csarc_config.ALLOWED_KEYS)
        if not new:
            raise
    known: dict[str, Any] = {}
    tag, why = None, "the inventory has unexpected items"
    try:
        saved = provenance.read_text("utf-8") if provenance else "{}"
        tag = json.loads(saved).get("release_tag")
        known = release_settings(tag, values.get("_commit"), api)
    except Exception as error:  # every failure stays closed
        why = str(error) or type(error).__name__
    items = []
    for key in new:
        spec, value = known.get(key), values[key]
        ok = isinstance(spec, tuple) and len(spec) == 2
        kind, allowed = spec if ok else (None, ())
        matches = {
            "bool": type(value) is bool,
            "int": type(value) is int,
            "text": type(value) is str,
            "choice": value in allowed,
            "multi": type(value) is list and set(value) <= set(allowed),
            # Issue #1904: a block holds only the released fields, as text.
            "map": type(value) is dict
            and set(value) <= set(allowed)
            and all(type(item) is str for item in value.values()),
        }.get(str(kind))
        items.append(
            f"{key} not checked"
            if not known
            else f"{key} unknown to {tag}"
            if matches is None
            else f"{key} {kind} from {tag}, value "
            + ("matches" if matches else "does not match")
        )
    if known and all(item.endswith(" matches") for item in items):
        checked = {key: values[key] for key in values if key not in new}
        csarc_config.validate_config(checked, path)
        values = {**checked, **{key: values[key] for key in new}}
        seen = ",".join(f"{key}:{known[key][0]}:{tag}" for key in new)
        source = f"release:{tag} inventory={seen}"
        # message-pattern: allow X1 stdout carries the JSON route decision
        sys.stderr.write(f"NOTICE: schema_source={source}: accepted.\n")
        return values, source
    raise ValueError(
        f"settings {', '.join(new)} come from a newer CSARC template release "
        f"than this base reads, and the release schema cannot verify them: "
        f"{why.rstrip('.')}. Inventory: {'; '.join(items)}. Confirm the "
        "upgrade targets a published stable CSARC release, or merge by hand."
    )


def governance_relaxations(  # noqa: C901
    base: dict[str, object], candidate: dict[str, object]
) -> list[str]:
    """List every governance value the candidate relaxes from its base."""
    relaxed: list[str] = []
    for key, order in GOVERNANCE_ORDER.items():
        # An omitted optional setting means its default (Issue #1665).
        default = csarc_config.OPTIONAL_DEFAULTS.get(key)
        before, after = base.get(key, default), candidate.get(key, default)
        if before == after:
            continue
        if before in order and after in order:
            if order.index(str(after)) > order.index(str(before)):
                relaxed.append(f"{key}: {before} -> {after}")
        else:
            # An unordered change (added, removed, or unknown) counts as a
            # relaxation so it can only land through the reviewed route.
            relaxed.append(f"{key}: {before} -> {after}")
    for key in GOVERNANCE_CHANGES:
        if base.get(key) != candidate.get(key):
            relaxed.append(f"{key}: {base.get(key)} -> {candidate.get(key)}")
    for key in GOVERNANCE_FLAGS:
        if base.get(key) is True and candidate.get(key) is not True:
            relaxed.append(f"{key}: true -> {candidate.get(key)}")
    for key in GOVERNANCE_LISTS:
        before_items = base.get(key)
        after_items = candidate.get(key)
        removed = sorted(
            {str(item) for item in before_items}
            if isinstance(before_items, list)
            else set()
        )
        if isinstance(after_items, list):
            removed = [item for item in removed if item not in after_items]
        if removed:
            relaxed.append(f"{key}: removes {', '.join(removed)}")
    for key in GOVERNANCE_MINIMUMS:
        before, after = base.get(key), candidate.get(key)
        if type(before) is int and (type(after) is not int or after < before):
            relaxed.append(f"{key}: {before} -> {after}")
    for key in GOVERNANCE_EXACT:
        if base.get(key) != candidate.get(key):
            relaxed.append(f"{key}: {base.get(key)} -> {candidate.get(key)}")
    for key in GOVERNANCE_GRANTS:
        before, after = base.get(key, ""), candidate.get(key, "")
        if after and after != before:
            relaxed.append(f"{key}: {before or '-'} -> {after}")
    for key in GOVERNANCE_ENABLES:
        if candidate.get(key) is True and base.get(key) is not True:
            relaxed.append(f"{key}: {base.get(key, False)} -> true")
    return relaxed


def change_levels_path(root: Path) -> str:
    """Return the change-level rule file path for the repository layout."""
    return (
        GENERATED_CHANGE_LEVELS
        if scripts_prefix(root) == GENERATED_SCRIPTS
        else CHANGE_LEVELS
    )


def parse_change_levels(text: str) -> dict[str, tuple[str, ...]]:
    """Parse one change-level rule file, failing closed on any other shape."""
    data = json.loads(text)
    if not isinstance(data, dict) or data.get("schema_version") != 1:
        raise ValueError(
            "Change levels: schema_version is not 1. Restore the base rules."
        )
    rules: dict[str, tuple[str, ...]] = {}
    for key in CHANGE_LEVEL_LISTS:
        items = data.get(key)
        if not isinstance(items, list) or not all(
            isinstance(item, str) and item for item in items
        ):
            raise ValueError(
                f"Change levels: {key} is not a list. Restore the base rules."
            )
        rules[key] = tuple(items)
    return rules


def read_change_levels(path: Path | None) -> dict[str, tuple[str, ...]] | None:
    """Read the base's rule file; None when it is absent or unreadable."""
    if path is None:
        return None
    try:
        return parse_change_levels(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def path_pattern(pattern: str) -> re.Pattern[str]:
    """Compile one rule pattern: `**` spans segments, `*` stays in one."""
    parts = re.split(r"(\*\*/|\*\*|\*|\?)", pattern)
    regex = "".join(
        {"**/": "(?:.*/)?", "**": ".*", "*": "[^/]*", "?": "[^/]"}.get(
            part, re.escape(part)
        )
        for part in parts
    )
    return re.compile(regex)


def _matches(path: str, patterns: tuple[str, ...]) -> str:
    """Return the first pattern that matches `path`, or ''."""
    return next(
        (item for item in patterns if path_pattern(item).fullmatch(path)), ""
    )


def path_level(path: str, rules: dict[str, tuple[str, ...]]) -> tuple[str, str]:
    """Return one path's level and the rule that decided it."""
    # The control set and the rule file itself are a floor the rules
    # cannot lower (Issue #1595 R1).
    if is_control_path(path) or path in {
        CHANGE_LEVELS,
        GENERATED_CHANGE_LEVELS,
    }:
        return LEVEL_GOVERNANCE, "trusted control set"
    if path in rules["security_docs"]:
        return LEVEL_GOVERNANCE, "security_docs"
    if rule := _matches(path, rules["governance"]):
        return LEVEL_GOVERNANCE, rule
    if (rule := _matches(path, rules["docs"])) and not _matches(
        path, rules["docs_exclude"]
    ):
        return LEVEL_DOCS, rule
    return LEVEL_NORMAL, "other paths"


def _shown(paths: list[str]) -> str:
    """Return at most five paths, with a count of the rest."""
    extra = f" and {len(paths) - 5} more" if len(paths) > 5 else ""
    return ", ".join(paths[:5]) + extra


def classify_level(
    changed_files: list[str] | None,
    rules: dict[str, tuple[str, ...]] | None,
    route_reasons: tuple[str, ...] = (),
) -> tuple[str, tuple[str, ...]]:
    """Return the highest change level and the reasons that selected it."""
    if rules is None:
        return LEVEL_GOVERNANCE, (
            "the trusted base has no readable change-level rules",
            *route_reasons,
        )
    if changed_files is None:
        return LEVEL_GOVERNANCE, ("changed paths are unavailable",)
    by_level: dict[str, dict[str, list[str]]] = {name: {} for name in LEVELS}
    for path in sorted(set(changed_files)):
        level, rule = path_level(path, rules)
        by_level[level].setdefault(rule, []).append(path)
    level = next(
        (name for name in reversed(LEVELS) if by_level[name]),
        LEVEL_NORMAL,
    )
    if route_reasons:
        level = LEVEL_GOVERNANCE
    reasons = [
        f"{rule}: {_shown(paths)}" for rule, paths in by_level[level].items()
    ]
    if not changed_files and not route_reasons:
        reasons.append("no changed paths")
    return level, (*reasons, *route_reasons)


@dataclass(frozen=True)
class RouteDecision:
    """One base-policy merge route and the reasons that selected it."""

    route: str
    reasons: tuple[str, ...]
    level: str = LEVEL_GOVERNANCE
    level_reasons: tuple[str, ...] = ()

    def as_json(self) -> dict[str, object]:
        """Return the stable machine-readable form."""
        return {
            "route": self.route,
            "reasons": list(self.reasons),
            "level": self.level,
            "level_reasons": list(self.level_reasons),
        }

    def level_line(self) -> str:
        """Return the one level line that check, merge, and the VM print."""
        return (
            f"NOTICE: Change level is '{self.level}': "
            + "; ".join(self.level_reasons)
            + "."
        )


def classify_route(
    changed_files: list[str] | None,
    base_config: dict[str, object],
    candidate_config: dict[str, object],
    rules: dict[str, tuple[str, ...]] | None,
) -> RouteDecision:
    """Select the change level and merge route from base-owned rules only.

    Issue #1595: every former governance-switch reason is governance level,
    and the governance-switch route is exactly the governance level.
    """
    reasons: list[str] = []
    if changed_files is None:
        reasons.append("changed paths are unavailable")
    else:
        governed = sorted(
            path for path in changed_files if path.startswith(GOVERNED_SCRIPTS)
        )
        if governed:
            shown = ", ".join(governed[:5])
            extra = (
                f" and {len(governed) - 5} more" if len(governed) > 5 else ""
            )
            reasons.append(f"changes {GOVERNED_SCRIPTS}: {shown}{extra}")
    base_schema = base_config.get(SCHEMA_KEY, CURRENT_SCHEMA)
    candidate_schema = candidate_config.get(SCHEMA_KEY, CURRENT_SCHEMA)
    if base_schema != candidate_schema:
        reasons.append(
            f"changes {SCHEMA_KEY}: {base_schema} -> {candidate_schema}"
        )
    reasons.extend(
        f"relaxes {item}"
        for item in governance_relaxations(base_config, candidate_config)
    )
    level, level_reasons = classify_level(changed_files, rules, tuple(reasons))
    route = (
        ROUTE_GOVERNANCE_SWITCH if level == LEVEL_GOVERNANCE else ROUTE_ORDINARY
    )
    if route == ROUTE_GOVERNANCE_SWITCH and not reasons:
        reasons = [f"change level is {LEVEL_GOVERNANCE}"]
    return RouteDecision(route, tuple(reasons), level, level_reasons)


def require_route(decision: RouteDecision, labels: set[str]) -> None:
    """Fail closed when a governance-switch label contradicts the level.

    Issue #1595: the trusted base derives the route from the change level,
    so the label is no longer required; a label on a change the base does
    not classify as governance level is refused, so it never misleads.
    """
    if (
        GOVERNANCE_SWITCH_LABEL in labels
        and decision.route != ROUTE_GOVERNANCE_SWITCH
    ):
        raise RuntimeError(
            f"Pull request has the '{GOVERNANCE_SWITCH_LABEL}' label, but "
            f"the trusted base classifies it as {decision.level} level: "
            + "; ".join(decision.level_reasons)
            + f". Remove the '{GOVERNANCE_SWITCH_LABEL}' label."
        )


def template_release(
    provenance: dict[str, object] | None,
) -> tuple[object, ...]:
    """Return the template release one provenance record names."""
    record = provenance if isinstance(provenance, dict) else {}
    return tuple(record.get(key) for key in TEMPLATE_RELEASE_KEYS)


def maturity_switch_refusal(
    base: dict[str, object],
    candidate: dict[str, object],
    *,
    base_ref: str,
    head_ref: str,
    labels: set[str],
    base_provenance: dict[str, object] | None = None,
    candidate_provenance: dict[str, object] | None = None,
) -> str:
    """Return why this pull request may not switch the maturity, or ''.

    Issue #1840: the maturity decides whether a breaking change bumps the
    minor or the major version, so only an explicit standalone stable pull
    request into `main` may change it. Milestone work, a promotion, a
    hotfix, a release route, and a 'csarc update' to another template
    release fail before merge. A pull request that keeps the value passes.
    """
    before, after = base.get(MATURITY_KEY), candidate.get(MATURITY_KEY)
    if before == after:
        return ""
    target = base_ref.removeprefix("refs/heads/").removeprefix("origin/")
    route_labels = sorted(set(MATURITY_ROUTE_LABELS) & labels)
    if DELIVERY_BASE.fullmatch(target) is not None:
        why = f"it is Milestone work into '{target}'"
    elif target != "main":
        why = f"its base '{target}' is not 'main'"
    elif route_labels:
        why = f"it has the '{', '.join(route_labels)}' label"
    elif head_ref.startswith(MATURITY_ROUTE_HEADS):
        why = f"its head '{head_ref}' is not a standalone work branch"
    elif template_release(base_provenance) != template_release(
        candidate_provenance
    ):
        why = "it is a 'csarc update' to another template release"
    else:
        return ""
    return (
        f"Project maturity switch {MATURITY_KEY} {before} -> {after}: {why}, "
        "and only a standalone stable pull request into 'main' may change "
        f"it. Remove the {MATURITY_KEY} change, then open a pull request "
        "from a work branch into 'main' that changes only it."
    )


def require_maturity_switch(
    base: dict[str, object],
    candidate: dict[str, object],
    *,
    base_ref: str,
    head_ref: str,
    labels: set[str],
    base_provenance: dict[str, object] | None = None,
    candidate_provenance: dict[str, object] | None = None,
) -> None:
    """Fail closed when a maturity switch takes another route (#1840)."""
    reason = maturity_switch_refusal(
        base,
        candidate,
        base_ref=base_ref,
        head_ref=head_ref,
        labels=labels,
        base_provenance=base_provenance,
        candidate_provenance=candidate_provenance,
    )
    if reason:
        raise RuntimeError(reason)


def require_registration(
    base: dict[str, object], candidate: dict[str, object], issue: str = "-"
) -> None:
    """Print the registration inventory, then require its link (#1270).

    Only the URL format is checked; csarc-devops is never read, because the
    VM enforces the registration itself (ADR D7, Q5).
    """
    keys = ("verification_mode_private", *GOVERNANCE_EXACT)
    changes = [
        f"- {key}: {base.get(key, '-')} -> {candidate.get(key, '-')}"
        for key in keys
        if base.get(key) != candidate.get(key)
    ]
    if not changes:
        return
    runner = candidate.get(keys[1])
    runner = runner if isinstance(runner, dict) else {}
    url = runner.get("registration")
    sys.stdout.write(
        "NOTICE: Self-hosted registration inventory follows; csarc-devops "
        "is not read.\n"
    )
    changes[:0] = [f"- Issue: {issue}", f"- registration: {url or '-'}"]
    sys.stdout.writelines(f"{line}\n" for line in changes)
    if candidate.get(keys[0]) == "self-hosted" and not (
        csarc_config.RUNNER.fullmatch(f"{runner.get('id')} {url}")
    ):
        detail = f"{url} is not a csarc-devops Issue" if url else "missing"
        raise RuntimeError(
            f"Self-hosted registration: {detail}. Set "
            "self_hosted_runner.registration to "
            "https://github.com/<owner>/csarc-devops/issues/<n>."
        )


def stronger_suite(first: str, second: str) -> str:
    """Return the stronger of two verification suites."""
    aliases = {"baseline": "fast", "docs": "fast"}
    first, second = aliases.get(first, first), aliases.get(second, second)
    if first not in SUITE_RANK or second not in SUITE_RANK:
        raise ValueError("Suite is unknown: no rank. Use 'fast' or 'full'.")
    return max((first, second), key=SUITE_RANK.__getitem__)


# Issue #2122: a release-only pull request (`release/v<version>`) always
# needs the full suite.
RELEASE_ONLY_HEAD = re.compile(r"release/v\d+\.\d+\.\d+")


def channel_floor(
    base_ref: str,
    labels: set[str],
    level: str | None = None,
    head_ref: str | None = None,
) -> tuple[str, str]:
    """Return the release channel and verification floor for one base.

    Delivery branches carry beta work (fast floor). Every other base, which
    covers standalone work, hotfixes, and release recovery on `main`, is a
    stable route that needs full evidence; so do the tier labels. Issue
    #1601: a docs-level change into `main` needs fast only. Issue #2122: so
    does a normal-level change from a known head that is not a release-only
    branch, so the path tier decides its suite. The trusted base computes
    `level`; an unknown level or head keeps the full floor.
    """
    base = base_ref.removeprefix("refs/heads/").removeprefix("origin/")
    if labels & FULL_FLOOR_LABELS:
        return "stable", "full"
    if DELIVERY_BASE.fullmatch(base) is not None:
        return "beta", "fast"
    if base != "main":
        return "stable", "full"
    head = (head_ref or "").removeprefix("refs/heads/")
    if RELEASE_ONLY_HEAD.fullmatch(head):
        return "stable", "full"
    if level == LEVEL_DOCS or (level == LEVEL_NORMAL and head):
        return "stable", "fast"
    return "stable", "full"


def floor_line(
    base_ref: str,
    labels: set[str],
    level: str | None,
    head_ref: str | None = None,
) -> str:
    """Return the one line that names the floor and why (Issue #1601)."""
    channel, floor = channel_floor(base_ref, labels, level, head_ref)
    base = base_ref.removeprefix("refs/heads/").removeprefix("origin/")
    if tier_labels := sorted(labels & FULL_FLOOR_LABELS):
        why = "label " + ", ".join(tier_labels)
    elif channel == "beta":
        why = f"delivery branch {base}"
    elif RELEASE_ONLY_HEAD.fullmatch(
        (head_ref or "").removeprefix("refs/heads/")
    ):
        why = f"release-only branch {head_ref} into {base}"
    else:
        why = f"{level or 'unknown'} level into {base}"
    # Issue #1918: the internal `beta` channel is shown as `milestone`.
    name = "milestone" if channel == "beta" else channel
    return f"NOTICE: Verification floor is '{floor}' ({name}): {why}."


def _git(root: Path, *args: str, data: bytes | None = None) -> bytes:
    """Run one Git command in `root`, failing closed with its error."""
    result = subprocess.run(  # noqa: S603 - fixed git arguments
        ["git", "-C", str(root), *args],  # noqa: S607
        input=data,
        capture_output=True,
        check=False,
    )
    if result.returncode:
        detail = result.stderr.decode("utf-8", "replace").strip()
        raise RuntimeError(
            f"git {args[0]} failed: {detail}. Rerun the 'verify' job."
        )
    return result.stdout


def trusted_python_env() -> dict[str, str]:
    """Return the environment of the trusted base re-run of one decision.

    No inherited PYTHON* variable (such as PYTHONPATH) may change which
    modules the base scripts, or a Python they start, import, and no run
    writes bytecode beside them. Output settings pass through.
    """
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("PYTHON") or key in PYTHON_OUTPUT_ENV
    }
    return {**env, **TRUSTED_PYTHON_ENV}


def python_reason(
    flags: Any = sys.flags,  # noqa: ANN401 - sys.flags has no public type
    environ: Mapping[str, str] = os.environ,
) -> str:
    """Return why this Python is not the trusted base re-run, or ''.

    -I keeps this interpreter's imports to the base scripts, but a Python
    the lifecycle starts reads the environment, so the variables count too.
    """
    if not (flags.isolated and flags.dont_write_bytecode):
        return "the lifecycle Python does not run with -I -B"
    python = {
        key: value
        for key, value in environ.items()
        if key.startswith("PYTHON") and key not in PYTHON_OUTPUT_ENV
    }
    required = {
        key: value
        for key, value in TRUSTED_PYTHON_ENV.items()
        if key not in PYTHON_OUTPUT_ENV
    }
    if python != required:
        return "the lifecycle environment sets other PYTHON* variables"
    return ""


def plain_git_env() -> dict[str, str]:
    """Return an environment in which Git sees only one repository's objects.

    A GIT_* variable such as GIT_DIR, GIT_OBJECT_DIRECTORY, or
    GIT_ALTERNATE_OBJECT_DIRECTORIES can point Git at other objects, refs,
    or settings, so only the variables that reach a remote are kept.
    Replace refs and grafts could swap a parent or a tree, so none applies.
    """
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("GIT_") or key.startswith(GIT_TRANSPORT)
    }
    env.update(GIT_NO_REPLACE_OBJECTS="1", GIT_GRAFT_FILE=os.devnull)
    return env


def ensure_commit(root: Path, sha: str) -> None:
    """Make one exact commit available locally, fetching it if needed."""
    if SHA.fullmatch(sha) is None:
        raise RuntimeError(
            "Base commit is malformed: not a SHA. Pass a 40-character SHA."
        )

    def git(*args: str) -> bool:
        try:
            return not subprocess.run(  # noqa: S603 - fixed git arguments
                ["git", "-C", str(root), *args],  # noqa: S607
                capture_output=True,
                check=False,
                env=plain_git_env(),
                timeout=GIT_TIMEOUT,
            ).returncode
        except (OSError, subprocess.SubprocessError):
            return False

    exists = ("cat-file", "-e", f"{sha}^{{commit}}")
    if git(*exists):
        return
    if not (
        git("fetch", "--no-tags", "--quiet", "origin", sha) and git(*exists)
    ):
        raise RuntimeError(
            f"git fetch failed: commit {sha} is not available. Rerun the "
            "'verify' job."
        )


@contextlib.contextmanager
def trusted_base_checkout(root: Path, base_sha: str) -> Generator[Path]:
    """Check out one exact trusted base commit beside the candidate.

    The detached checkout shares the object store, so base scripts that read
    history (release and promotion revalidation) keep working, while every
    decision file comes from the base commit instead of the candidate tree.
    """
    ensure_commit(root, base_sha)
    with tempfile.TemporaryDirectory(prefix="csarc-trusted-base-") as scratch:
        checkout = Path(scratch) / "base"
        _git(
            root,
            "worktree",
            "add",
            "--detach",
            "--quiet",
            str(checkout),
            base_sha,
        )
        try:
            actual = _git(checkout, "rev-parse", "HEAD").decode().strip()
            if actual != base_sha:
                raise RuntimeError(
                    "Base checkout is wrong: not the lease base. "
                    "Rerun the 'verify' job."
                )
            yield checkout
        finally:
            with contextlib.suppress(RuntimeError):
                _git(root, "worktree", "remove", "--force", str(checkout))


def read_pull_files(path: Path) -> list[str] | None:
    """Read a GitHub pull-request file listing, or None if incomplete.

    The REST listing stops at 3,000 files, so a listing that reaches the cap
    is treated as unavailable instead of as complete.
    """
    try:
        pages = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(pages, list):
        return None
    items = (
        [item for page in pages for item in page]
        if all(isinstance(page, list) for page in pages)
        else pages
    )
    files: list[str] = []
    for item in items:
        if not isinstance(item, dict) or not isinstance(
            item.get("filename"), str
        ):
            return None
        files.append(item["filename"])
        previous = item.get("previous_filename")
        if isinstance(previous, str):
            files.append(previous)
    return None if len(items) >= PULL_FILES_LIMIT else files


def read_changed_files_strict(path: Path) -> list[str]:
    """Read a NUL-separated changed-file list, raising when unreadable."""
    return [
        item.decode("utf-8", "replace")
        for item in path.read_bytes().split(b"\0")
        if item
    ]


def policy_self_test(
    candidate_root: Path,
    *,
    base_config: Path,
    candidate_config: Path,
    changed_files: Path | None,
    labels: str,
    trusted: RouteDecision,
    timeout: float = 120.0,
    rules: Path | None = None,
) -> list[str]:
    """Replay the candidate's own route rules without any authority."""
    lines = [
        "Candidate policy self-test (non-authoritative): the trusted base "
        f"already selected route {trusted.route}; nothing below changes it.",
    ]
    script = (
        candidate_root / scripts_prefix(candidate_root) / "trusted_executor.py"
    )
    if not script.is_file():
        lines.append("Candidate has no base-policy reader to compare.")
        return lines
    command = [
        sys.executable,
        str(script),
        "route",
        "--base-config",
        str(base_config),
        "--candidate-config",
        str(candidate_config),
        "--labels",
        labels,
        "--json",
    ]
    if changed_files is not None:
        command.extend(["--changed-files", str(changed_files)])
    if rules is not None:
        command.extend(["--rules", str(rules)])
    try:
        result = subprocess.run(  # noqa: S603 - candidate self-test only
            command,
            cwd=candidate_root,
            env=candidate_environment(),
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=timeout,
        )
        candidate = json.loads(result.stdout)
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
        candidate = None
    if not isinstance(candidate, dict):
        lines.append("Candidate policy produced no readable route.")
    elif candidate != trusted.as_json():
        lines.append(
            f"Route difference: trusted={trusted.as_json()!r} "
            f"candidate={candidate!r}"
        )
    else:
        lines.append("Candidate policy agrees with the trusted route.")
    return lines


def _route_command(args: argparse.Namespace) -> int:
    """Print or enforce one base-policy route."""
    labels = {label for label in args.labels.split(",") if label}
    try:
        base = read_config(args.base_config)
        candidate, _ = read_candidate_config(
            args.candidate_config, args.candidate_provenance
        )
    except (OSError, ValueError) as error:
        sys.stderr.write(f"ERROR: {error}\n")
        return 1
    changed: list[str] | None = []
    if args.pull_files is not None:
        changed = read_pull_files(args.pull_files)
    elif args.changed_files is not None:
        try:
            changed = read_changed_files_strict(args.changed_files)
        except OSError:
            changed = None
    decision = classify_route(
        changed, base, candidate, read_change_levels(args.rules)
    )
    if args.json:
        # message-pattern: allow X1 JSON route decision
        sys.stdout.write(json.dumps(decision.as_json(), sort_keys=True) + "\n")
    else:
        # message-pattern: allow X1 NOTICE level line built by level_line
        sys.stdout.write(decision.level_line() + "\n")
        sys.stdout.write(f"NOTICE: Merge route is '{decision.route}'.\n")
        sys.stdout.writelines(f"- {reason}\n" for reason in decision.reasons)
    if args.enforce:
        try:
            require_route(decision, labels)
            require_registration(base, candidate)
        except RuntimeError as error:
            sys.stderr.write(f"ERROR: {error}\n")
            return 1
    return 0


def offline_level(args: argparse.Namespace) -> RouteDecision:
    """Classify the change level offline (Issue #1595, VM plan step).

    Unlike `route`, this never reads a release schema, so a candidate
    setting the base cannot read is governance level instead of an API call.
    """
    try:
        changed: list[str] | None = read_changed_files_strict(
            args.changed_files
        )
    except OSError:
        changed = None
    rules = read_change_levels(args.rules)
    try:
        if args.base_config is None or args.candidate_config is None:
            raise ValueError("Settings: not given. Pass both files.")
        base = read_config(args.base_config)
        candidate = read_config(args.candidate_config)
    except (OSError, ValueError):
        level, reasons = classify_level(
            changed, rules, ("the trusted base cannot read the settings",)
        )
        return RouteDecision(ROUTE_GOVERNANCE_SWITCH, (), level, reasons)
    return classify_route(changed, base, candidate, rules)


def _level_command(args: argparse.Namespace) -> int:
    """Print the change-level line offline."""
    # message-pattern: allow X1 NOTICE level line built by level_line
    sys.stdout.write(offline_level(args).level_line() + "\n")
    return 0


def _floor_command(args: argparse.Namespace) -> int:
    """Print the release-channel floor and the suite it selects."""
    labels = {label for label in args.labels.split(",") if label}
    change_level = None
    if args.changed_files is not None:
        decision = offline_level(args)
        change_level = decision.level
        # message-pattern: allow X1 NOTICE level line built by level_line
        sys.stderr.write(decision.level_line() + "\n")
    # message-pattern: allow X1 stdout carries the key=value plan
    sys.stderr.write(
        floor_line(args.base, labels, change_level, args.head) + "\n"
    )
    level, floor = channel_floor(args.base, labels, change_level, args.head)
    try:
        suite = stronger_suite(floor, args.path_tier)
    except ValueError as error:
        sys.stderr.write(f"ERROR: {error}\n")
        return 2
    # message-pattern: allow X1 key=value plan
    sys.stdout.write(f"level={level} floor={floor} suite={suite}\n")
    return 0


def policy_main(args: argparse.Namespace) -> int:
    """Run one base-policy command (Issue #1069)."""
    handler = {
        "route": _route_command,
        "level": _level_command,
        "channel-floor": _floor_command,
    }.get(args.command)
    if handler is not None:
        return handler(args)
    if args.command == "read-config":
        try:
            values = read_config(args.config)
            value = values if args.key is None else values[args.key]
        except (OSError, KeyError, ValueError) as error:
            sys.stderr.write(f"ERROR: {error}\n")
            return 1
        if isinstance(value, dict):
            # message-pattern: allow X1 value for shell callers
            sys.stdout.write(json.dumps(value, sort_keys=True) + "\n")
        elif isinstance(value, list):
            # message-pattern: allow X1 value for shell callers
            sys.stdout.write(",".join(str(item) for item in value) + "\n")
        elif isinstance(value, bool):
            # message-pattern: allow X1 value for shell callers
            sys.stdout.write(f"{str(value).lower()}\n")
        elif value is not None:
            # message-pattern: allow X1 value for shell callers
            sys.stdout.write(f"{value}\n")
        return 0
    return 2


def parse_args(argv: list[str]) -> argparse.Namespace:
    """Parse command-line arguments."""
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    stage = commands.add_parser("prepare", help="stage the trusted executor")
    stage.add_argument("--source", type=Path, required=True)
    stage.add_argument("--destination", type=Path, required=True)
    stage.add_argument(
        "--control-set", choices=CONTROL_SETS, default=CONTROL_SET_VERIFICATION
    )
    check = commands.add_parser("verify", help="check the staged digests")
    check.add_argument("--destination", type=Path, required=True)
    compare = commands.add_parser(
        "self-test", help="report candidate gate differences"
    )
    compare.add_argument("--candidate-root", type=Path, required=True)
    compare.add_argument("--router-args", type=Path, required=True)
    compare.add_argument(
        "--trusted-plan",
        dest="base_plan",
        metavar="TRUSTED_PLAN",
        type=Path,
        required=True,
    )
    compare.add_argument(
        "--trusted-ownership",
        dest="base_ownership",
        metavar="TRUSTED_OWNERSHIP",
        default="",
    )
    compare.add_argument("--changed-files", type=Path)
    compare.add_argument("--summary", type=Path)
    reader = commands.add_parser(
        "read-config", help="read any supported schema, failing closed"
    )
    reader.add_argument("--config", type=Path, required=True)
    reader.add_argument("--key")
    route = commands.add_parser("route", help="select the base-policy route")
    route.add_argument("--base-config", type=Path, required=True)
    route.add_argument("--candidate-config", type=Path, required=True)
    route.add_argument("--candidate-provenance", type=Path)
    changed = route.add_mutually_exclusive_group()
    changed.add_argument("--changed-files", type=Path)
    changed.add_argument("--pull-files", type=Path)
    route.add_argument("--rules", type=Path)
    route.add_argument("--labels", default="")
    route.add_argument("--json", action="store_true")
    route.add_argument("--enforce", action="store_true")
    level = commands.add_parser("level", help="print the change level")
    level.add_argument("--base-config", type=Path, required=True)
    level.add_argument("--candidate-config", type=Path, required=True)
    level.add_argument("--changed-files", type=Path, required=True)
    level.add_argument("--rules", type=Path)
    floor = commands.add_parser(
        "channel-floor", help="print the release-channel verification floor"
    )
    floor.add_argument("--base", required=True)
    floor.add_argument("--labels", default="")
    floor.add_argument("--head", default=None)
    floor.add_argument("--path-tier", default="fast")
    # Issue #1601: with the changed paths, the docs level can lower the
    # floor; without them the floor ignores the level.
    floor.add_argument("--changed-files", type=Path)
    floor.add_argument("--base-config", type=Path)
    floor.add_argument("--candidate-config", type=Path)
    floor.add_argument("--rules", type=Path)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Run one trusted-executor command."""
    args = parse_args(sys.argv[1:] if argv is None else argv)
    if args.command == "prepare":
        try:
            files = prepare(args.source, args.destination, args.control_set)
        except (OSError, RuntimeError) as error:
            sys.stderr.write(f"ERROR: {error}\n")
            return 1
        count = len(files)
        sys.stdout.write(
            f"OK: Staged {count} trusted control files in "
            f"'{args.destination}'.\n"
        )
        return 0
    if args.command == "verify":
        try:
            verify_manifest(args.destination)
        except (OSError, RuntimeError, ValueError) as error:
            sys.stderr.write(f"ERROR: {error}\n")
            return 1
        return 0
    if args.command in {"read-config", "route", "level", "channel-floor"}:
        return policy_main(args)
    try:
        router_args = read_router_args(args.router_args)
    except (OSError, ValueError):
        router_args = None
    if router_args is None:
        candidate_plan, candidate_ownership = None, "unavailable"
    else:
        candidate_plan, candidate_ownership = run_candidate_gate(
            args.candidate_root.resolve(), router_args
        )
    lines = self_test_report(
        base_plan=load_plan(args.base_plan),
        candidate_plan=candidate_plan,
        base_ownership=args.base_ownership,
        candidate_ownership=candidate_ownership,
        changed_files=read_changed_files(args.changed_files),
    )
    for line in lines:
        # message-pattern: allow X1 workflow annotation
        sys.stdout.write(f"::notice title=Candidate gate self-test::{line}\n")
    if args.summary is not None:
        with args.summary.open("a", encoding="utf-8") as summary:
            summary.write(
                "### Candidate gate self-test (non-authoritative)\n\n"
            )
            summary.writelines(f"- {line}\n" for line in lines)
    return 0


if __name__ == "__main__":
    # Issue #1407: stop on native Windows before any Git or GitHub call.
    if sys.platform == "win32":
        raise SystemExit("ERROR: Native Windows: unsupported. Run in WSL2.")
    raise SystemExit(main())
