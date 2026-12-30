"""Read the current CSARC settings schema and native project facts.

SPEC-009 (Issue #1071) is the closed classification this reader enforces.
`.csarc/config.yml` stores only persistent intent: settings that change
later behavior and cannot be safely reconstructed. One-time seeds, live
repository facts, derived context, and machine metadata never live here;
seeds are read from native sources (LICENSE and language manifests), live
facts are observed by the pinned CLI, and the immutable project mode and
resolved render context live in `.csarc/provenance.json`.

This is a current-only parser. It never normalizes, defaults, or aliases a
legacy setting: an older or unknown schema, a retired or unknown key, a
missing intent, or an invalid value fails closed with one stable error that
points to `csarc update`. Legacy settings are read only by the pinned
CLI's migration registry, outside the repository.
"""

from __future__ import annotations

import ast
import importlib.util
import json
import re
import sys
import tomllib
from pathlib import Path
from types import ModuleType

CONFIG_FILE = Path(".csarc/config.yml")
SCHEMA_KEY = "schema_version"
SCHEMA_VERSION = 2
# Copier needs these two keys to locate the template source and revision;
# they are the only machine metadata the settings file may carry.
COPIER_METADATA_KEYS = frozenset({"_commit", "_src_path"})
# Stable prefix for fail-closed settings errors shared by every reader.
SETTINGS_ERROR_PREFIX = "CSARC settings error"
MIGRATION_COMMAND = "csarc update"

KIND_CHOICE = "choice"
KIND_MULTI = "multi"
KIND_BOOL = "bool"
KIND_INT = "int"
KIND_TEXT = "text"
KIND_MAP = "map"

# Integer settings whose range differs from the default 1 to 100.
INT_RANGES: dict[str, tuple[int, int]] = {"verify_timeout_minutes": (10, 120)}

# Persistent intent (SPEC-009). Every key is required in schema 2.
INTENT_SETTINGS: dict[str, tuple[str, tuple[str, ...]]] = {
    "languages": (KIND_MULTI, ("go", "python", "rust", "typescript")),
    # Issue #1785: languages with SAST and OSV only, no toolchain module.
    "scan_only_languages": (KIND_MULTI, ("go", "python", "typescript")),
    "python_floor": (KIND_CHOICE, ("latest", "3.12", "3.13", "3.14")),
    "documentation_mode": (
        KIND_CHOICE,
        ("template-and-content", "content-only", "off"),
    ),
    "documentation_languages": (
        KIND_CHOICE,
        ("zh-tw", "en", "zh-tw+en", "en+zh-tw"),
    ),
    "verification_mode_private": (
        KIND_CHOICE,
        ("self-hosted", "hosted", "local"),
    ),
    "verification_mode_public": (KIND_CHOICE, ("hosted", "local")),
    "copilot_review": (KIND_CHOICE, ("allowed", "off")),
    "governance_mode": (KIND_CHOICE, ("managed", "observe")),
    "release_ownership": (
        KIND_CHOICE,
        ("csarc-owned", "product-owned", "verification-only"),
    ),
    "release_trigger": (KIND_CHOICE, ("main", "manual")),
    "project_maturity": (KIND_CHOICE, ("early", "formal")),
    "code_owner": (KIND_TEXT, ()),
    "enable_codeql": (KIND_BOOL, ()),
    "scheduled_checks": (
        KIND_MULTI,
        ("governance-drift", "template-update", "dependency-scan"),
    ),
    "lifecycle": (KIND_MULTI, ("issues", "milestones")),
    "coverage_mode": (KIND_CHOICE, ("global", "diff")),
    "coverage_threshold": (KIND_INT, ()),
    "security_reporting_channel": (KIND_TEXT, ()),
    "container": (KIND_BOOL, ()),
    "project_verification_hook": (KIND_TEXT, ()),
    # Issue #1683: the opt-in project scanner and its SARIF upload.
    "project_scanner_command": (KIND_TEXT, ()),
    "project_scanner_sarif": (KIND_CHOICE, ("off", "upload")),
    "github_project_url": (KIND_TEXT, ()),
    "project_owner": (KIND_TEXT, ()),
    "backup_owner": (KIND_TEXT, ()),
    # Issue #1651: "<org>/<parent team>" whose child teams give merge roles.
    "role_team": (KIND_TEXT, ()),
    "security_acknowledge_days": (KIND_INT, ()),
    "security_fix_days": (KIND_INT, ()),
    "self_hosted_runner": (KIND_MAP, ("id", "registration")),
    "self_hosted_environments": (KIND_MULTI, ("dev", "uat")),
    # Issue #1665: opt in to audited local evidence while the VM is down.
    "self_hosted_fallback": (KIND_CHOICE, ("off", "local")),
    # Head branches of agent-written pull requests that the VM refuses.
    "agent_branch_prefix": (KIND_TEXT, ()),
    # Job timeout of the self-hosted csarc-verify.yml job, in minutes.
    "verify_timeout_minutes": (KIND_INT, ()),
    "typescript_mode": (KIND_CHOICE, ("package", "application")),
    # Issue #1548: fnmatch patterns of committed model or data files that
    # also run the Python lower bounds in fast verification.
    "lower_bound_paths": (KIND_MULTI, ()),
    # Issue #1682: the opt-in hosted OS matrix and the command it runs.
    "os_matrix": (KIND_MULTI, ("ubuntu", "macos", "windows")),
    "os_matrix_command": (KIND_TEXT, ()),
    # Issue #1684: the command whose output becomes one PR comment.
    "pr_comment_command": (KIND_TEXT, ()),
    # Issue #1821: the Python file with the release version marker.
    "python_version_file": (KIND_TEXT, ()),
    # Issue #1847: Dockerfile directories that Dependabot updates.
    "dependabot_docker_directories": (KIND_MULTI, ()),
    # Issue #1876: when complete-release deletes a closed Milestone's dev/m*.
    "delivery_branch_cleanup": (
        KIND_CHOICE,
        ("after-release", "after-production-acceptance"),
    ),
    # Issue #1918: whether dev/m* work publishes betas; off defers all of it.
    "prerelease": (KIND_CHOICE, ("off", "checkpoint")),
    # Issue #1904: Milestone 35 settings that main reads and checks before
    # the Milestone writes them (#1899, #1902, #1903). #1899 gives product
    # its behavior. The product fields stay inline: a newer base's release
    # inventory parses this table with `ast` and resolves only string names.
    "product": (
        KIND_MAP,
        ("key", "name", "lane", "icon", "handbook", "summary"),
    ),
    "owner_team": (KIND_TEXT, ()),
    "product_owner": (KIND_TEXT, ()),
    "template_track": (KIND_CHOICE, ("stable", "pinned", "none")),
    "template_target": (KIND_TEXT, ()),
    "profile_listing": (KIND_CHOICE, ("allow", "member")),
    # Issue #1905: docs-only keeps only the CSARC records and documentation.
    "adoption_scope": (KIND_CHOICE, ("full", "docs-only")),
    # Issue #2063: the minimal SDLC keeps four requirements and renders no
    # Milestone, promotion, or template-document files.
    "sdlc_profile": (KIND_CHOICE, ("full", "minimal", "base")),
    # Issue #1939: the command that adds files to each release.
    "project_release_command": (KIND_TEXT, ()),
    # Issue #2039: the one GitHub App that may run a local release, by its
    # numeric App id and bot account id. The fields stay inline (#1904).
    "release_app": (KIND_MAP, ("app_id", "bot_user_id")),
    # Issue #2188: the base profile's pinned merge checker, pinned roster
    # snapshot, runner labels, job time limit, and required check names.
    "merge_check": (KIND_MAP, ("tag", "sha256")),
    "roster_snapshot": (KIND_MAP, ("path", "sha256")),
    "audit_baseline": (KIND_TEXT, ()),
    "ci_runner": (KIND_MULTI, ()),
    "ci_timeout_minutes": (KIND_INT, ()),
    "required_checks": (KIND_MULTI, ()),
}
OPTIONAL_DEFAULTS: dict[str, object] = {
    "agent_branch_prefix": "agent/",
    "verify_timeout_minutes": 30,
    "dependabot_docker_directories": [],
    "delivery_branch_cleanup": "after-release",
    "prerelease": "off",
    "github_project_url": "",
    "lower_bound_paths": [],
    "os_matrix": [],
    "os_matrix_command": "",
    "pr_comment_command": "",
    "python_version_file": "",
    "project_release_command": "",
    "project_scanner_command": "",
    "project_scanner_sarif": "off",
    "typescript_mode": "package",
    "project_owner": "",
    "backup_owner": "",
    "role_team": "",
    "scan_only_languages": [],
    "security_acknowledge_days": 3,
    "security_fix_days": 30,
    "self_hosted_fallback": "off",
    "product": {},
    "owner_team": "",
    "product_owner": "",
    "template_track": "",
    "template_target": "",
    "profile_listing": "",
    "adoption_scope": "full",
    "sdlc_profile": "full",
    "release_app": {},
    "merge_check": {},
    "roster_snapshot": {},
    "audit_baseline": "",
    "ci_runner": [],
    "ci_timeout_minutes": 30,
    "required_checks": [],
}
# Issue #1905: the CI/CD, language, and verification settings a docs-only
# scope fixes off; any other value contradicts it.
DOCS_ONLY_OFF: dict[str, object] = {
    "languages": [],
    "scan_only_languages": [],
    "lifecycle": [],
    "scheduled_checks": [],
    "container": False,
    "enable_codeql": False,
    "os_matrix": [],
    "os_matrix_command": "",
    "pr_comment_command": "",
    "project_scanner_command": "",
    "release_ownership": "verification-only",
    "verification_mode_private": "local",
    "verification_mode_public": "local",
}
# SPEC-011: the registration keys exist exactly when the private mode is
# self-hosted; an empty runner mapping means "not yet registered".
SELF_HOSTED_KEYS = ("self_hosted_runner", "self_hosted_environments")
# SPEC-011 transition (#1069 decision 8): until the trusted base reads the
# two visibility settings, the writer keeps this one legacy key, and the
# reader reads it as the same mode for both visibilities.
LEGACY_MODE = "verification_mode"
MODES = frozenset({"verification_mode_private", "verification_mode_public"})
# Derived context that is saved only as a one-time user decision when no
# native manifest resolves it uniquely (SPEC-009); otherwise it is absent.
DECISION_SETTINGS: dict[str, tuple[str, tuple[str, ...]]] = {
    "package_name": (KIND_TEXT, ()),
    "project_run_command": (KIND_TEXT, ()),
}
# Issue #1657: settings retired by team roles. No behavior reads them, but
# an older trusted base requires admin_bypass, so a file written for it
# keeps the key until that base reads this schema; the value is still
# checked, and the next update removes it.
RETIRED_SETTINGS: dict[str, tuple[str, tuple[str, ...]]] = {
    "admin_bypass": (KIND_CHOICE, ("off", "beta-only", "always")),
    "delegate_normal_changes": (KIND_BOOL, ()),
    "single_writer_merger": (KIND_TEXT, ()),
}
RELEASE_OWNERSHIPS = frozenset(INTENT_SETTINGS["release_ownership"][1])
ALLOWED_KEYS = frozenset(
    {
        SCHEMA_KEY,
        LEGACY_MODE,
        *COPIER_METADATA_KEYS,
        *INTENT_SETTINGS,
        *DECISION_SETTINGS,
        *RETIRED_SETTINGS,
    }
)

CODE_OWNER = re.compile(
    r"^@(?:(?![A-Za-z0-9-]*--)[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?"
    r"|[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)$"
)
# Issue #1233: one GitHub user login, or '' for writer auto-detection.
GITHUB_LOGIN = re.compile(r"^(?=.{1,39}$)[A-Za-z0-9](?:-?[A-Za-z0-9])*$")
# Issue #1651: an organization login and one team slug, or ''.
ROLE_TEAM = re.compile(
    r"^(?=[^/]{1,39}/)[A-Za-z0-9](?:-?[A-Za-z0-9])*/[a-z0-9][a-z0-9_-]{0,99}$"
)
PACKAGE_NAME = re.compile(r"^[a-z_][a-z0-9_]*$")
# Issue #1904 (#1899): the product block. The products site owns the lane
# list, so a lane is checked for format only.
PRODUCT_REQUIRED = ("key", "name", "lane", "icon")
PRODUCT_ICONS = (
    "gate",
    "gauge",
    "dataset",
    "workflow",
    "pipeline",
    "board",
    "toolbox",
    "loop",
    "portal",
    "foundation",
)
PRODUCT_KEY = re.compile(r"^(?=.{1,64}$)[a-z0-9](?:[a-z0-9-]*[a-z0-9])?$")
PRODUCT_LANE = re.compile(r"^(?=.{1,64}$)[a-z0-9]+(?:-[a-z0-9]+)*$")
# Issue #1904 (#1903): a published stable template release.
RELEASE_TAG = re.compile(r"^v[0-9]+\.[0-9]+\.[0-9]+$")
HOOK_PATH = re.compile(r"^[A-Za-z0-9._/-]+$")
PIN_SHA256 = re.compile(r"[0-9a-f]{64}")
COMMIT_SHA = re.compile(r"[0-9a-f]{40}")
# Issue #1847: one repository-relative Dependabot directory or glob, such as
# runners/*, or "." for the root. No leading "/", "." or ".." segment.
DOCKER_DIRECTORY = re.compile(
    r"^(?:\.|(?!\.\.?(?:/|$))[A-Za-z0-9._*-]+"
    r"(?:/(?!\.\.?(?:/|$))[A-Za-z0-9._*-]+)*)$"
)
PLACEHOLDERS = frozenset({"todo", "tbd", "placeholder"})
# SPEC-011: "<vm id> <csarc-devops registration Issue URL>".
RUNNER = re.compile(
    r"[a-z0-9][a-z0-9-]{0,31} "
    r"https://github\.com/[A-Za-z0-9-]+/csarc-devops/issues/[1-9][0-9]*"
)


class SettingsError(ValueError):
    """A saved setting is missing, unknown, retired, or contradictory."""


# Issue #1839: say why a public repository has no self-hosted choice.
PUBLIC_MODE_KEY = "verification_mode_public"
PUBLIC_SELF_HOSTED_REASON = (
    ", because anyone can open a pull request on a public repository and "
    "run code on a self-hosted runner"
)


def settings_error(path: Path, detail: str) -> SettingsError:
    """Return one stable fail-closed error that names the recovery path."""
    return SettingsError(
        f"{SETTINGS_ERROR_PREFIX}: {detail} in {path}. Run 'git checkout "
        f"-- {CONFIG_FILE}', then '{MIGRATION_COMMAND} --data KEY=VALUE'."
    )


def _scalar(value: str) -> object:
    """Parse the scalar forms emitted by Copier's YAML serializer."""
    if value in {"true", "false"}:
        return value == "true"
    if value in {"null", "~"}:
        return None
    if value.startswith(("'", '"', "[", "{")):
        try:
            return ast.literal_eval(value)
        except (SyntaxError, ValueError):
            pass
    try:
        return int(value)
    except ValueError:
        return value


def parse_settings_text(  # noqa: C901
    text: str, path: Path
) -> dict[str, object]:
    """Parse the flat scalar/list YAML subset without validating it.

    This is the shared tokenizer, not a settings reader: callers that need
    a trusted value must use :func:`load_config`.
    """
    result: dict[str, object] = {}
    active_key: str | None = None
    # The nested item a deeper-indented line continues: (name, indent, raw).
    nested_item: tuple[str, int, str] | None = None
    for raw_line in text.splitlines():
        if not raw_line or raw_line.lstrip().startswith("#"):
            continue
        if raw_line.startswith("- "):
            if active_key is None:
                raise ValueError(
                    f"Bad item in {path}: '{raw_line}'. Put it under 'key:'."
                )
            active_list = result[active_key]
            if not isinstance(active_list, list):
                raise ValueError(
                    f"Bad item in {path}: '{raw_line}'. Put it under 'key:'."
                )
            active_list.append(_scalar(raw_line[2:].strip()))
            continue
        if raw_line[0].isspace():
            # SPEC-011: one nested mapping level, e.g. self_hosted_runner.
            item, colon, item_value = raw_line.strip().partition(":")
            nested = None if active_key is None else result[active_key]
            indent = len(raw_line) - len(raw_line.lstrip())
            if (
                isinstance(nested, dict)
                and nested_item is not None
                and indent > nested_item[1]
            ):
                # Issue #1904 (#1899): YAML folds a long nested value (a
                # product summary) onto deeper-indented lines joined by spaces.
                name, item_indent, raw = nested_item
                raw = f"{raw} {raw_line.strip()}"
                nested[name] = _scalar(raw)
                nested_item = (name, item_indent, raw)
                continue
            if colon and (nested == [] or isinstance(nested, dict)):
                if not isinstance(nested, dict):
                    nested = result[str(active_key)] = {}
                nested[item] = _scalar(item_value.strip())
                nested_item = (item, indent, item_value.strip())
                continue
            if active_key is None or not isinstance(result[active_key], str):
                raise ValueError(
                    f"Bad indentation in {path}: '{raw_line}'. "
                    "Unindent the line."
                )
            result[active_key] = f"{result[active_key]} {raw_line.strip()}"
            continue
        key, separator, raw_value = raw_line.partition(":")
        if not separator or not key:
            raise ValueError(
                f"Bad setting in {path}: '{raw_line}'. Use 'key: value'."
            )
        raw_value = raw_value.strip()
        result[key] = _scalar(raw_value) if raw_value else []
        active_key = key
        nested_item = None
    return result


def declared_schema(values: dict[str, object], path: Path) -> int:
    """Return the declared schema or fail closed for a legacy file."""
    if SCHEMA_KEY not in values:
        raise SettingsError(
            f"{SETTINGS_ERROR_PREFIX}: {path} has no {SCHEMA_KEY}: it uses a "
            f"legacy settings schema. Run '{MIGRATION_COMMAND}' with the "
            "pinned CLI to migrate it."
        )
    schema = values[SCHEMA_KEY]
    if type(schema) is not int or schema != SCHEMA_VERSION:
        raise SettingsError(
            f"{SETTINGS_ERROR_PREFIX}: {path} declares {SCHEMA_KEY} "
            f"{schema!r}; this reader accepts only schema {SCHEMA_VERSION}. "
            "Use the CLI release that wrote it instead of rewriting it."
        )
    return schema


def _validate_text(key: str, value: str, path: Path) -> None:
    """Validate the free-text settings that still have a fixed shape."""
    stripped = value.strip()
    if key == "code_owner":
        if value and CODE_OWNER.fullmatch(value) is None:
            raise settings_error(
                path, "code_owner must be '', @user, or @organization/team"
            )
    elif key == "security_reporting_channel":
        if not stripped or stripped.lower() in PLACEHOLDERS or "<" in value:
            raise settings_error(
                path, "security_reporting_channel needs an approved channel"
            )
    elif key in (
        "project_verification_hook",
        "os_matrix_command",
        "pr_comment_command",
        "project_scanner_command",
        "project_release_command",
        "python_version_file",
    ):
        if value and (
            stripped != value
            or value.startswith("/")
            or ".." in value.split("/")
            or HOOK_PATH.fullmatch(value) is None
            or (key == "python_version_file" and not value.endswith(".py"))
        ):
            suffix = " to a .py file" if key == "python_version_file" else ""
            raise settings_error(
                path, f"{key} must be a safe repository-relative path{suffix}"
            )
    elif key == "package_name":
        if PACKAGE_NAME.fullmatch(value) is None:
            raise settings_error(
                path, "package_name must be a lowercase Python identifier"
            )
    elif key == "project_run_command" and (
        not stripped or stripped.lower() in PLACEHOLDERS or "<" in value
    ):
        raise settings_error(
            path, "project_run_command needs a working command"
        )


def validate_product(value: object, path: Path) -> None:
    """Validate the product block: required fields and their formats."""
    if value == {}:
        return
    fields = INTENT_SETTINGS["product"][1]
    if not isinstance(value, dict) or set(value) - set(fields):
        raise settings_error(path, "product must map only " + ", ".join(fields))
    missing = [key for key in PRODUCT_REQUIRED if key not in value]
    if missing:
        raise settings_error(path, "product needs " + ", ".join(missing))
    for key, item in value.items():
        if (
            not isinstance(item, str)
            or not item.strip()
            or item.strip() != item
            or "\n" in item
            or item.lower() in PLACEHOLDERS
            or "<" in item
        ):
            raise settings_error(
                path, f"product {key} must be one line of real text"
            )
    if PRODUCT_KEY.fullmatch(value["key"]) is None:
        raise settings_error(
            path, "product key must use lowercase letters, digits, and hyphens"
        )
    if PRODUCT_LANE.fullmatch(value["lane"]) is None:
        raise settings_error(
            path,
            "product lane must use lowercase letters, digits, and hyphens",
        )
    if value["icon"] not in PRODUCT_ICONS:
        raise settings_error(
            path, "product icon must be one of " + ", ".join(PRODUCT_ICONS)
        )


def validate_pin(key: str, value: object, path: Path) -> None:
    """Accept {} or the fields of a base profile pin (#2188).

    `merge_check` is a release tag and the sha256 of its tarball, with an
    optional repository path to a vendored copy of the tarball (#2179);
    `roster_snapshot` is a repository path and the sha256 of its file.
    """
    if value == {}:
        return
    fields = INTENT_SETTINGS[key][1]
    optional = ("path",) if key == "merge_check" else ()
    if not isinstance(value, dict) or not set(fields) <= set(value) <= {
        *fields,
        *optional,
    }:
        raise settings_error(
            path, f"{key} must be {{}} or map {' and '.join(fields)}"
        )
    digest = value["sha256"]
    if not isinstance(digest, str) or PIN_SHA256.fullmatch(digest) is None:
        raise settings_error(path, f"{key} sha256 needs 64 hex digits")
    if key == "merge_check":
        tag = value["tag"]
        if not isinstance(tag, str) or RELEASE_TAG.fullmatch(tag) is None:
            raise settings_error(path, f"{key} tag must be vX.Y.Z")
    if key != "merge_check" or "path" in value:
        pin_path = value["path"]
        if (
            not isinstance(pin_path, str)
            or HOOK_PATH.fullmatch(pin_path) is None
            or pin_path.startswith("/")
            or ".." in pin_path.split("/")
        ):
            raise settings_error(
                path, f"{key} path must be a repository-relative path"
            )


def validate_release_app(value: object, path: Path) -> None:
    """Accept {} or exactly the two positive numeric IDs (#2039).

    Names are never accepted: GitHub can give a deleted App's slug to a
    new App, but it never reuses a numeric id.
    """
    if value == {}:
        return
    fields = INTENT_SETTINGS["release_app"][1]
    if (
        not isinstance(value, dict)
        or set(value) != set(fields)
        or any(
            type(item) is not int or not 0 < item < 2**63
            for item in value.values()
        )
    ):
        raise settings_error(
            path,
            "release_app must be {} or map app_id and bot_user_id to "
            "positive numeric IDs",
        )


def _validate_template_track(config: dict[str, object], path: Path) -> None:
    """Check the template track against its target and notice (#1903).

    A target exists exactly for a pinned track. A set track decides the
    weekly template-update check: on for stable and pinned, off for none.
    """
    track = config.get("template_track")
    if (track == "pinned") != bool(config.get("template_target")):
        raise settings_error(
            path,
            "template_target is set exactly when template_track is pinned",
        )
    checks = config.get("scheduled_checks")
    notice = isinstance(checks, list) and "template-update" in checks
    if track and notice != (track in ("stable", "pinned")):
        raise settings_error(
            path,
            f"template_track is {track}, so scheduled_checks "
            + ("must list" if track != "none" else "must not list")
            + " template-update; change template_track with csarc update",
        )


def effective_profile_listing(listing: object, visibility: object) -> str:
    """Return the profile listing an empty value means (#1903).

    A public repository is listed for everyone (allow); a private or
    internal one only for organization members (member).
    """
    if listing in ("allow", "member"):
        return str(listing)
    return "allow" if visibility == "public" else "member"


def docs_only_conflicts(config: dict[str, object]) -> list[str]:
    """Return the settings that contradict a docs-only scope (#1905)."""
    if config.get("adoption_scope") != "docs-only":
        return []
    conflicts = [
        key
        for key, value in DOCS_ONLY_OFF.items()
        if key in config and config[key] != value
    ]
    if config.get("documentation_mode") == "template-and-content":
        conflicts.append("documentation_mode")
    return conflicts


def _validate_adoption_scope(config: dict[str, object], path: Path) -> None:
    """Fail closed on a docs-only scope with CI/CD settings (#1905)."""
    conflicts = docs_only_conflicts(config)
    if conflicts:
        raise settings_error(
            path,
            "adoption_scope is docs-only, so "
            + ", ".join(conflicts)
            + " must stay off (documentation_mode content-only or off); "
            "change them, or adoption_scope=full, with csarc update",
        )


def _validate_modes(config: dict[str, object], path: Path) -> None:
    """Fail closed on a mixed or incomplete verification mode (SPEC-011)."""
    legacy = config.get(LEGACY_MODE)
    if legacy is not None:
        if legacy not in ("local", "hosted") or MODES & set(config):
            raise settings_error(
                path, f"{LEGACY_MODE} is {legacy!r}; use local or hosted, alone"
            )
        config.update(dict.fromkeys(MODES, config.pop(LEGACY_MODE)))
    self_hosted = config.get("verification_mode_private") == "self-hosted"
    if self_hosted and config.get("container") is True:
        # The VM gives jobs no Docker daemon yet (ADR D8, #1281).
        raise settings_error(
            path,
            "container needs Docker, which self-hosted verification lacks "
            "(ADR D8); set verification_mode_private to local or hosted, "
            "or container to false",
        )
    if config.get("self_hosted_fallback", "off") != "off" and not self_hosted:
        raise settings_error(
            path, "self_hosted_fallback needs a self-hosted private mode"
        )
    if bool(config.get("os_matrix")) != bool(config.get("os_matrix_command")):
        # Issue #1682: the OS matrix needs both its systems and its command.
        raise settings_error(
            path, "os_matrix and os_matrix_command are set together"
        )
    if config.get("project_scanner_sarif", "off") != "off" and not config.get(
        "project_scanner_command"
    ):
        # Issue #1683: only a configured scanner has a SARIF report.
        raise settings_error(
            path, "project_scanner_sarif needs project_scanner_command"
        )
    runner = config.get(SELF_HOSTED_KEYS[0], {})
    if (
        [key in config for key in SELF_HOSTED_KEYS] != [self_hosted] * 2
        or not (
            runner == {}
            or (
                isinstance(runner, dict)
                and len(runner) == 2
                and RUNNER.fullmatch(
                    f"{runner.get('id')} {runner.get('registration')}"
                )
            )
        )
        or config.get(SELF_HOSTED_KEYS[1]) == []
    ):
        raise settings_error(
            path,
            "a self-hosted private mode needs self_hosted_environments and "
            "self_hosted_runner: {} or its id and csarc-devops Issue URL",
        )


def _validate_value(  # noqa: C901
    key: str, spec: tuple[str, tuple[str, ...]], value: object, path: Path
) -> None:
    """Validate one setting against its SPEC-009 kind and values."""
    kind, allowed = spec
    if kind == KIND_CHOICE:
        # Issue #1904: a choice whose default is empty may be left empty.
        empty = value == "" and OPTIONAL_DEFAULTS.get(key) == ""
        if not empty and (not isinstance(value, str) or value not in allowed):
            raise settings_error(
                path,
                f"{key} is {value!r}; expected one of "
                + ", ".join(allowed)
                + PUBLIC_SELF_HOSTED_REASON * (key == PUBLIC_MODE_KEY),
            )
    elif kind == KIND_MULTI:
        if not isinstance(value, list) or any(
            not isinstance(item, str)
            or (item not in allowed if allowed else not item or "," in item)
            for item in value
        ):
            raise settings_error(
                path,
                f"{key} must be a list containing only "
                + (", ".join(allowed) or "patterns without commas"),
            )
        if len(value) != len(set(value)):
            raise settings_error(path, f"{key} repeats a value")
        if key == "dependabot_docker_directories" and not all(
            DOCKER_DIRECTORY.fullmatch(item) for item in value
        ):
            raise settings_error(
                path,
                f"{key} must list repository-relative directories without "
                "a leading '/' or '..'",
            )
    elif kind == KIND_BOOL:
        if not isinstance(value, bool):
            raise settings_error(path, f"{key} must be true or false")
    elif kind == KIND_INT:
        low, high = INT_RANGES.get(key, (1, 100))
        if type(value) is not int or not low <= value <= high:
            raise settings_error(
                path, f"{key} must be an integer from {low} to {high}"
            )
    elif kind == KIND_MAP:
        if key == "product":
            validate_product(value, path)
        elif key == "release_app":
            validate_release_app(value, path)
        elif key in ("merge_check", "roster_snapshot"):
            validate_pin(key, value, path)
    elif not isinstance(value, str):
        raise settings_error(path, f"{key} must be a string")
    elif key == "agent_branch_prefix" and not HOOK_PATH.fullmatch(value):
        raise settings_error(path, f"{key} needs a branch prefix")
    elif key in (
        "single_writer_merger",
        "project_owner",
        "backup_owner",
        "product_owner",
    ):
        if value and GITHUB_LOGIN.fullmatch(value) is None:
            raise settings_error(path, f"{key} must be '' or one GitHub login")
    elif key in ("role_team", "owner_team"):
        if value and ROLE_TEAM.fullmatch(value) is None:
            raise settings_error(path, f"{key} must be '' or <org>/<team>")
    elif key == "audit_baseline":
        if value and COMMIT_SHA.fullmatch(value) is None:
            raise settings_error(path, f"{key} must be '' or 40 hex digits")
    elif key == "template_target":
        if value and RELEASE_TAG.fullmatch(value) is None:
            raise settings_error(path, f"{key} must be '' or vX.Y.Z")
    else:
        _validate_text(key, value, path)


def validate_config(
    config: dict[str, object], path: Path = CONFIG_FILE
) -> None:
    """Fail closed unless `config` is exactly a valid schema 2 file."""
    declared_schema(config, path)
    unknown = sorted(key for key in config if key not in ALLOWED_KEYS)
    if not unknown:
        _validate_modes(config, path)
    if unknown:
        raise settings_error(
            path,
            "unknown or retired settings "
            + ", ".join(unknown)
            + f" are not part of schema {SCHEMA_VERSION}",
        )
    missing = sorted(
        set(INTENT_SETTINGS) - {*config, *OPTIONAL_DEFAULTS, *SELF_HOSTED_KEYS}
    )
    if missing:
        raise settings_error(
            path, "missing persistent settings " + ", ".join(missing)
        )
    for key, spec in {
        **INTENT_SETTINGS,
        **DECISION_SETTINGS,
        **RETIRED_SETTINGS,
    }.items():
        if key in config:
            _validate_value(key, spec, config[key], path)
    _validate_template_track(config, path)
    _validate_adoption_scope(config, path)
    full, scanned = (
        config.get(key) for key in ("languages", "scan_only_languages")
    )
    both = sorted(
        set(full) & set(scanned)
        if isinstance(full, list) and isinstance(scanned, list)
        else ()
    )
    if both:
        # Issue #1785: a language has its full module or only the scans.
        raise settings_error(
            path,
            "languages and scan_only_languages both list "
            + ", ".join(both)
            + "; a language gets either its full module or only the scans, "
            "so remove it from scan_only_languages to keep the module, or "
            "from languages to keep only the scans",
        )


def load_config(path: Path = CONFIG_FILE) -> dict[str, object]:
    """Load and validate the current settings schema without defaults."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as error:
        raise SettingsError(
            f"{SETTINGS_ERROR_PREFIX}: cannot read {path}: {error}. Run "
            f"'{MIGRATION_COMMAND}' to restore the managed settings."
        ) from error
    config = parse_settings_text(text, path)
    validate_config(config, path)
    return config


def resolve_release_ownership(
    config: dict[str, object], path: Path = CONFIG_FILE
) -> str:
    """Return the single saved release owner or fail closed (Issue #1068).

    The saved value is the only authority: a missing owner is never
    re-derived from project_mode, live workflows, or Copier defaults, so
    every reader (CLI, shell adapters, workflows) sees the same answer.
    """
    ownership = config.get("release_ownership")
    if ownership is None:
        raise SettingsError(
            f"{SETTINGS_ERROR_PREFIX}: release_ownership is missing from "
            f"{path}: no release writer is saved. Run 'csarc update --data "
            "release_ownership=<" + "|".join(sorted(RELEASE_OWNERSHIPS)) + ">'."
        )
    if not isinstance(ownership, str) or ownership not in RELEASE_OWNERSHIPS:
        raise SettingsError(
            f"{SETTINGS_ERROR_PREFIX}: release_ownership in {path} is "
            f"{ownership!r}: expected "
            + ", ".join(sorted(RELEASE_OWNERSHIPS))
            + ". Fix it with 'csarc update'."
        )
    # project_mode is provenance, not a setting; the CLI passes it when it
    # checks a resolved render context.
    if ownership == "product-owned" and config.get("project_mode") == "new":
        raise SettingsError(
            f"{SETTINGS_ERROR_PREFIX}: release_ownership product-owned "
            f"contradicts project_mode new in {path}: a new project has no "
            "product release writer. Run 'csarc update --data "
            "release_ownership=<csarc-owned|verification-only>'."
        )
    return ownership


def renders_release_workflow(
    config: dict[str, object], path: Path = CONFIG_FILE
) -> bool:
    """Return whether CSARC is the one Release writer for this project."""
    return resolve_release_ownership(config, path) == "csarc-owned"


# ---------------------------------------------------------------------------
# Native project facts (SPEC-009 one-time seeds and derived context).
# ---------------------------------------------------------------------------

LICENSE_PROPRIETARY = "proprietary"
LICENSE_CUSTOM = "custom"
_PROPRIETARY_LINE = re.compile(
    r"^Copyright \(c\) (?P<holder>.+?)\. All rights reserved\.$"
)
_COPYRIGHT_LINE = re.compile(r"^\s*Copyright \(c\) (?P<holder>.+?)\s*$")


def license_facts(root: Path) -> tuple[str, str]:
    """Return the license and copyright holder declared by LICENSE.

    LICENSE is the native source for both one-time seeds. A text that is
    not one of the three CSARC starter licenses is ``custom``: it belongs to
    the product and its holder is not inferred.
    """
    path = root / "LICENSE"
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return LICENSE_CUSTOM, ""
    lines = text.splitlines()
    first = next((line.strip() for line in lines if line.strip()), "")
    proprietary = _PROPRIETARY_LINE.fullmatch(first)
    if proprietary is not None:
        return LICENSE_PROPRIETARY, proprietary.group("holder")
    if first == "MIT License":
        identifier = "MIT"
    elif first == "Apache License" and "Version 2.0, January 2004" in text:
        identifier = "Apache-2.0"
    else:
        return LICENSE_CUSTOM, ""
    holders = [
        match.group("holder")
        for line in lines
        if (match := _COPYRIGHT_LINE.fullmatch(line)) is not None
        and "{" not in match.group("holder")
        and "[" not in match.group("holder")
    ]
    return identifier, holders[-1] if holders else ""


_DESCRIPTION_BLOCK = re.compile(
    r"<!-- csarc-project-description:start -->\n(?P<text>.*?)\n"
    r"<!-- csarc-project-description:end -->",
    re.DOTALL,
)


def _readme_identity(root: Path) -> tuple[str, str]:
    """Return the human name and description the README seed recorded."""
    try:
        text = (root / "README.md").read_text(encoding="utf-8")
    except (FileNotFoundError, NotADirectoryError):
        return "", ""
    title = next(
        (
            line[2:].strip()
            for line in text.splitlines()
            if line.startswith("# ")
        ),
        "",
    )
    block = _DESCRIPTION_BLOCK.search(text)
    return title, block.group("text").strip() if block else ""


def _manifest_identity(root: Path) -> tuple[str, str]:
    """Return the product name and description from its native manifest."""
    pyproject = root / "pyproject.toml"
    if pyproject.is_file():
        project = tomllib.loads(pyproject.read_text(encoding="utf-8")).get(
            "project", {}
        )
        if isinstance(project, dict) and isinstance(project.get("name"), str):
            return project["name"], str(project.get("description", ""))
    package = root / "package.json"
    if package.is_file():
        payload = json.loads(package.read_text(encoding="utf-8"))
        if isinstance(payload, dict) and isinstance(payload.get("name"), str):
            return payload["name"], str(payload.get("description", ""))
    cargo = root / "Cargo.toml"
    if cargo.is_file():
        crate = tomllib.loads(cargo.read_text(encoding="utf-8")).get(
            "package", {}
        )
        if isinstance(crate, dict) and isinstance(crate.get("name"), str):
            return crate["name"], str(crate.get("description", ""))
    gomod = root / "go.mod"
    if gomod.is_file():
        for line in gomod.read_text(encoding="utf-8").splitlines():
            if line.startswith("module "):
                return line.split()[1].rsplit("/", 1)[-1], ""
    return root.resolve().name, ""


def _repository_facts() -> ModuleType:
    """Load the shared repository detector shipped beside this reader."""
    path = Path(__file__).with_name("repository_facts.py")
    spec = importlib.util.spec_from_file_location("repository_facts", path)
    if spec is None or spec.loader is None:
        raise ImportError(
            f"Cannot load {path}: no spec. Run 'git restore' on it."
        )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _origin_url(root: Path) -> str:
    """Return the GitHub URL the shared detector observes for origin.

    The URL is a live fact (SPEC-009, Issue #1072): it is read from local
    Git every time and is empty whenever the detector reports it unknown or
    ambiguous, never a guess or a value saved earlier.
    """
    detector = _repository_facts()
    origin = detector.observe_origin(root, detector.git_runner(root))
    return str(origin["value"]) if origin["state"] == detector.KNOWN else ""


def project_facts(root: Path) -> dict[str, object]:
    """Return the one-time seeds and offline facts read from native sources.

    Runtime never asks GitHub for these values (SPEC-009): the name and
    description come from the README seed or the product manifest, legal
    facts from LICENSE, and the repository URL from the local origin remote
    through the shared repository detector.
    """
    slug, manifest_description = _manifest_identity(root)
    title, readme_description = _readme_identity(root)
    project_license, holder = license_facts(root)
    return {
        "copyright_holder": holder,
        "project_description": readme_description or manifest_description,
        "project_license": project_license,
        "project_name": title or slug,
        "project_slug": slug,
        "repository_url": _origin_url(root),
    }


def main(argv: list[str] | None = None) -> int:
    """Print one configuration value for shell callers."""
    arguments = list(sys.argv[1:] if argv is None else argv)
    # Issue #1318: a trusted check root reads its own settings, not the
    # settings of the tree it checks.
    path = CONFIG_FILE
    if len(arguments) == 3 and arguments[0] == "--config":
        path = Path(arguments[1])
        arguments = arguments[2:]
    if len(arguments) != 1:
        # message-pattern: allow X3 usage
        sys.stderr.write("Usage: csarc_config.py [--config PATH] <key>\n")
        return 2
    key = arguments[0]
    try:
        config = load_config(path)
        if key == "release_ownership":
            value: object = resolve_release_ownership(config)
        elif key not in INTENT_SETTINGS and key not in DECISION_SETTINGS:
            raise KeyError(
                f"{key} is not a schema {SCHEMA_VERSION} setting: it has "
                "a native source. Read SPEC-009."
            )
        else:
            value = config.get(key, OPTIONAL_DEFAULTS.get(key))
    except (OSError, KeyError, ValueError) as error:
        message = error.args[0] if isinstance(error, KeyError) else error
        sys.stderr.write(f"ERROR: {message}\n")
        return 1
    if isinstance(value, list):
        # message-pattern: allow X1 value for shell callers
        sys.stdout.write(",".join(str(item) for item in value) + "\n")
    elif isinstance(value, bool):
        # message-pattern: allow X1 value for shell callers
        sys.stdout.write(f"{str(value).lower()}\n")
    elif value is not None:
        # message-pattern: allow X1 value for shell callers
        sys.stdout.write(f"{value}\n")
    return 0


if __name__ == "__main__":
    # Issue #1407: stop on native Windows before any Git or GitHub call.
    if sys.platform == "win32":
        raise SystemExit("ERROR: Native Windows: unsupported. Run in WSL2.")
    raise SystemExit(main())
