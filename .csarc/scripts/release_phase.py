#!/usr/bin/env python3
"""Shared beta/stable release format and early/formal maturity (Issue #918).

Release channel and project maturity are independent axes:

    beta    X.Y.Z-beta.N   (GitHub pre-release)
    stable  X.Y.Z          (GitHub latest candidate)
    early   stable major == 0
    formal  stable major >= 1

Historical alpha tags are migrated out-of-band. They are intentionally not
part of this public parser, so unknown or retired versions fail closed.

Shared verbatim between the root repository, `template/.csarc/scripts/` (see
AGENTS.md's "Keep shared policy changes synchronized between root and
template/" rule), and `src/csarc_cli/release_phase.py`. The third copy
exists only because the distributed `csarc` wheel ships `src/csarc_cli`
alone (see `[tool.hatch.build.targets.wheel]` in pyproject.toml) -- the
CLI cannot import a sibling repository adapter module that will not be present
once installed. Keep the root and CLI copies byte-identical; the generated
copy drops definitions no generated caller runs (#1129).
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

PHASES = ("beta", "stable")
MATURITIES = ("early", "formal")
PRERELEASE_PHASES = ("beta",)

# Canonical SemVer form used everywhere except PEP 440 (Python) surfaces.
_VERSION_RE = re.compile(
    r"^(?P<major>0|[1-9]\d*)\.(?P<minor>0|[1-9]\d*)\.(?P<patch>0|[1-9]\d*)"
    r"(?:-(?P<phase>beta)\.(?P<n>[1-9]\d*))?$"
)


class ReleasePhaseError(ValueError):
    """A version string or requested channel is not legal under Issue #918."""


@dataclass(frozen=True)
class ParsedVersion:
    """One parsed ``X.Y.Z`` or ``X.Y.Z-beta.N`` version."""

    major: int
    minor: int
    patch: int
    phase: str | None
    n: int | None

    @property
    def core(self) -> tuple[int, int, int]:
        """Return the (major, minor, patch) tuple, ignoring any suffix."""
        return (self.major, self.minor, self.patch)

    @property
    def is_prerelease(self) -> bool:
        """Return whether this version carries a beta suffix."""
        return self.phase is not None

    @property
    def release_kind(self) -> str:
        """Return the canonical public channel for this version."""
        return "beta" if self.phase is not None else "stable"

    def core_string(self) -> str:
        """Return the unsuffixed `X.Y.Z` form."""
        return f"{self.major}.{self.minor}.{self.patch}"

    def format(self) -> str:
        """Return the canonical SemVer string for this version."""
        return format_version(
            self.major, self.minor, self.patch, self.phase, self.n
        )

    def precedence_key(self) -> tuple[int, int, int, int, str, int]:
        """Return a sortable key implementing SemVer precedence."""
        is_release = 1 if self.phase is None else 0
        return (
            self.major,
            self.minor,
            self.patch,
            is_release,
            self.phase or "",
            self.n or 0,
        )


def parse_version(text: str) -> ParsedVersion:
    """Parse a canonical version string (an optional leading 'v' is fine)."""
    stripped = text[1:] if text[:1] in {"v", "V"} else text
    match = _VERSION_RE.fullmatch(stripped)
    if match is None:
        raise ReleasePhaseError(
            f"invalid release version {text!r}: expected X.Y.Z or "
            "X.Y.Z-beta.N. Use one of those forms."
        )
    phase = match.group("phase")
    n = match.group("n")
    return ParsedVersion(
        major=int(match.group("major")),
        minor=int(match.group("minor")),
        patch=int(match.group("patch")),
        phase=phase,
        n=int(n) if n is not None else None,
    )


def is_valid_version(text: str) -> bool:
    """Return whether `text` is a well-formed version under this module."""
    try:
        parse_version(text)
    except ReleasePhaseError:
        return False
    return True


def format_version(
    major: int, minor: int, patch: int, phase: str | None, n: int | None
) -> str:
    """Return the canonical ``X.Y.Z`` or ``X.Y.Z-beta.N`` string."""
    if phase is None:
        if n is not None:
            raise ReleasePhaseError(
                "stable version has pre-release N: no phase. "
                "Remove the '.N' suffix."
            )
        return f"{major}.{minor}.{patch}"
    if phase not in PRERELEASE_PHASES:
        raise ReleasePhaseError(
            f"bad pre-release phase: {phase!r}. Use '-beta.N'."
        )
    if not isinstance(n, int) or n < 1:
        raise ReleasePhaseError(
            "pre-release number is invalid: N must be positive. Use N >= 1."
        )
    return f"{major}.{minor}.{patch}-{phase}.{n}"


def format_pep440(
    major: int, minor: int, patch: int, phase: str | None, n: int | None
) -> str:
    """Return the PEP 440-normalized form for Python package surfaces."""
    if phase is None:
        return format_version(major, minor, patch, None, None)
    letter = {"beta": "b"}.get(phase)
    if letter is None or not isinstance(n, int) or n < 1:
        raise ReleasePhaseError(
            f"PEP 440 version failed: phase {phase!r} is unknown. Use 'beta'."
        )
    return f"{major}.{minor}.{patch}{letter}{n}"


# The mirror image of `_VERSION_RE`'s hyphenated `-beta.N` shape: the compact
# form `format_pep440` produces (`0.16.0b1`).
_PEP440_COMPACT_RE = re.compile(
    r"^(?P<major>0|[1-9]\d*)\.(?P<minor>0|[1-9]\d*)\.(?P<patch>0|[1-9]\d*)"
    r"(?:(?P<letter>b)(?P<n>[1-9]\d*))?$"
)
_PEP440_LETTER_TO_PHASE = {"b": "beta"}


def parse_pep440(text: str) -> ParsedVersion:
    """Parse a PEP 440-normalized version string (Issue #744)."""
    stripped = text[1:] if text[:1] in {"v", "V"} else text
    match = _PEP440_COMPACT_RE.fullmatch(stripped)
    if match is None:
        raise ReleasePhaseError(
            f"invalid PEP 440 version {text!r}: expected X.Y.Z or "
            "X.Y.Zb1. Use one of those forms."
        )
    letter = match.group("letter")
    n = match.group("n")
    return ParsedVersion(
        major=int(match.group("major")),
        minor=int(match.group("minor")),
        patch=int(match.group("patch")),
        phase=_PEP440_LETTER_TO_PHASE[letter] if letter else None,
        n=int(n) if n is not None else None,
    )


def normalize(text: str) -> str:
    """Return `text`'s canonical SemVer form, accepting either shape."""
    try:
        parsed = parse_version(text)
    except ReleasePhaseError:
        parsed = parse_pep440(text)
    return parsed.format()


def validate_declared_phase(
    version: str, declared_phase: str, maturity: str | None = None
) -> ParsedVersion:
    """Fail closed unless ``version`` matches its channel and maturity."""
    if declared_phase not in PHASES:
        raise ReleasePhaseError(
            f"unknown release phase {declared_phase!r}: expected one of "
            + ", ".join(PHASES)
            + ". Declare one of them."
        )
    parsed = parse_version(version)
    if maturity is not None and maturity not in MATURITIES:
        raise ReleasePhaseError(
            f"unknown project maturity {maturity!r}: expected one of "
            + ", ".join(MATURITIES)
            + ". Declare one of them."
        )
    if declared_phase == "beta":
        if parsed.phase != "beta":
            raise ReleasePhaseError(
                f"{version} lacks the beta suffix: beta is declared. "
                "Add '-beta.N'."
            )
    elif parsed.phase is not None:
        raise ReleasePhaseError(
            f"{version} carries a {parsed.phase} suffix: {declared_phase} "
            "releases must be unsuffixed. Remove the suffix."
        )
    if maturity == "early" and parsed.major != 0:
        raise ReleasePhaseError(
            f"{version} has major version {parsed.major}: an early release "
            "requires major version 0, and 'project_maturity' in "
            "'.csarc/config.yml' on 'main' is 'early'. Use '0.Y.Z', or merge "
            "a standalone stable pull request into 'main' that sets "
            "'project_maturity: formal' first."
        )
    if maturity == "formal" and parsed.major == 0:
        raise ReleasePhaseError(
            f"{version} has major version 0: a formal release requires "
            "major version >= 1, and 'project_maturity' in "
            "'.csarc/config.yml' on 'main' is 'formal'. Use '1.0.0' or later."
        )
    return parsed


def next_prerelease_n(
    existing: Iterable[str], major: int, minor: int, patch: int, phase: str
) -> int:
    """Return the next `.N` for `major.minor.patch` + `phase`, starting at 1."""
    highest = 0
    for raw in existing:
        try:
            parsed = parse_version(raw)
        except ReleasePhaseError:
            continue
        if parsed.core == (major, minor, patch) and parsed.phase == phase:
            highest = max(highest, parsed.n or 0)
    return highest + 1


def phase_version(
    core_version: str,
    phase: str,
    existing: Iterable[str] = (),
    *,
    maturity: str | None = None,
) -> str:
    """Return the version string for `core_version` (plain X.Y.Z) at `phase`."""
    parsed_core = parse_version(core_version)
    if parsed_core.phase is not None:
        raise ReleasePhaseError(
            f"{core_version} is not plain X.Y.Z: it has a suffix. "
            "Remove the suffix."
        )
    if phase in PRERELEASE_PHASES:
        n = next_prerelease_n(
            existing,
            parsed_core.major,
            parsed_core.minor,
            parsed_core.patch,
            phase,
        )
        candidate = format_version(
            parsed_core.major, parsed_core.minor, parsed_core.patch, phase, n
        )
    else:
        candidate = core_version
    validate_declared_phase(candidate, phase, maturity)
    return candidate


def sort_by_precedence(versions: Iterable[str]) -> list[str]:
    """Return only the well-formed versions, ascending by SemVer precedence."""
    parsed = []
    for raw in versions:
        try:
            parsed.append((parse_version(raw), raw))
        except ReleasePhaseError:
            continue
    parsed.sort(key=lambda item: item[0].precedence_key())
    return [raw for _, raw in parsed]


@dataclass(frozen=True)
class RetentionDecision:
    """One Release's retention classification (dry-run only; #744 group 3)."""

    version: str
    keep: bool
    reason: str


def retention_plan(versions: Iterable[str]) -> list[RetentionDecision]:
    """Classify every version as keep/delete under Issue #744 decision 5."""
    parsed: list[tuple[ParsedVersion, str]] = []
    for raw in versions:
        try:
            parsed.append((parse_version(raw), raw))
        except ReleasePhaseError:
            continue

    decisions: dict[str, RetentionDecision] = {}
    stable = [
        (version, raw) for version, raw in parsed if version.phase is None
    ]
    prereleases = [
        (version, raw) for version, raw in parsed if version.phase is not None
    ]

    for version, raw in stable:
        decisions[raw] = RetentionDecision(
            raw,
            True,
            f"unsuffixed {version.release_kind} release is always kept",
        )

    if prereleases:
        newest_group = max(version.core[:2] for version, _ in prereleases)
        group_items = sorted(
            (
                (version, raw)
                for version, raw in prereleases
                if version.core[:2] == newest_group
            ),
            key=lambda item: item[0].precedence_key(),
        )
        _latest_version, latest_raw = group_items[-1]
        decisions[latest_raw] = RetentionDecision(
            latest_raw,
            True,
            "latest pre-release string in the newest major.minor group "
            f"{newest_group[0]}.{newest_group[1]}",
        )
        for version, raw in prereleases:
            if raw == latest_raw:
                continue
            group = version.core[:2]
            if group == newest_group:
                reason = (
                    "superseded by a newer pre-release in the same "
                    f"{group[0]}.{group[1]} major.minor group"
                )
            else:
                reason = (
                    f"pre-release belongs to an older major.minor group "
                    f"({group[0]}.{group[1]}) than the newest "
                    f"({newest_group[0]}.{newest_group[1]})"
                )
            decisions[raw] = RetentionDecision(raw, False, reason)

    return [decisions[raw] for _, raw in parsed]
