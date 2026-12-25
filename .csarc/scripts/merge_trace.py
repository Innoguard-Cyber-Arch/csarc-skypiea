#!/usr/bin/env python3
"""Canonical merge evidence, durable summaries, and squash trailers (#1073).

One evidence payload binds a merge to the exact verified tree. The payload
is a JSON object serialized with a subset of RFC 8785 (JCS); its SHA-256
digest, the locator of the pull request's single durable summary comment,
and the verified tree travel in fixed `CSARC-*` trailers on the squash
commit. The trailers are an after-the-fact audit record, never evidence:
they cannot satisfy `verify` or any merge or release gate.

The governance baseline (where the merge audit starts) and the audit of the
merges after it live here too, so `csarc status` and the release path read
one implementation. `python3 merge_trace.py audit --strict` exits non-zero
when a merge after the baseline lacks valid trailers or evidence.
`python3 merge_trace.py report` lists the merged pull requests of one
Milestone or period for an audit, and writes nothing else (#1628). Its
release table maps each version to the pull requests of its verified
release records, or of its tag range before records existed (#1630).

Shared verbatim between `scripts/`, `template/.csarc/scripts/`, and
`src/csarc_cli/merge_trace.py`. The third copy exists only because the
distributed `csarc` wheel ships `src/csarc_cli` alone. Keep all three copies
byte-identical; this module must parse under the Python 3.12 grammar
because hosted workflows may run it before Python 3.14 is set up.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import time
import unicodedata
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

# Shared next step of raised messages (#1253).
RESTORE_IT = "Restore it with 'csarc update'"

# Shared next step of raised messages (#1253).
RESTORE_CONTRACT = "Restore the contract with 'csarc update'"

ENVELOPE_VERSION = 1
# Issue #1596: v2 adds one digest-covered `delivery_record` to the same
# summary; readers accept both versions and v1 history stays traced.
DELIVERY_RECORD_VERSION = 2
ENVELOPE_VERSIONS = (ENVELOPE_VERSION, DELIVERY_RECORD_VERSION)
DELIVERY_RECORD_FIELDS = (
    "head_sha",
    "tree_sha",
    "base_ref",
    "base_sha",
    "verification",
    "tier",
    "scopes",
    "route",
    "change_level",
    "authorization",
    "review",
    "lease_chain",
    "requirement_trace",
)
CONTRACT_SCHEMA = 1
CONTRACT_RELATIVE = Path("policies") / "merge-trailers.json"
# The writer marker for the governance baseline: the template source keeps
# the contract at the root, generated projects under `.csarc/`.
CONTRACT_TREE_PATHS = (
    ".csarc/policies/merge-trailers.json",
    "policies/merge-trailers.json",
)
ANSWERS_PATHS = (".csarc/config.yml", ".copier-answers.yml")
PROVENANCE_PATH = ".csarc/provenance.json"
WATCHED_PATHS = (*CONTRACT_TREE_PATHS, *ANSWERS_PATHS, PROVENANCE_PATH)
CANONICAL_REPOSITORY = "Innoguard-Cyber-Arch/csarc-repo-template"
CANONICAL_REPOSITORY_ID = 1_340_899_393
MAX_SAFE_INTEGER = 2**53 - 1
TIMESTAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")
SHA = re.compile(r"[0-9a-f]{40}")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
# Issue #1602: the linked Issue and its `security` risk IDs.
SECURITY_RISKS = re.compile(r"#[1-9][0-9]*:R[0-9]{1,2}(?:,R[0-9]{1,2})*")
GITHUB_URL = re.compile(
    r"https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/"
    r"(?:pull|issues)/[1-9][0-9]*"
    r"(?:#(?:issuecomment|pullrequestreview|discussion_r)-[1-9][0-9]*)?"
)
COMMENT_LOCATOR = re.compile(
    r"https://github\.com/(?P<repo>[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/"
    r"(?:pull|issues)/(?P<number>[1-9][0-9]*)"
    r"#issuecomment-(?P<comment>[1-9][0-9]*)"
)
TRAILER_LINE = re.compile(r"^(CSARC-[A-Za-z0-9-]+): (.+)$")
BREAKING_FOOTER = re.compile(r"^(BREAKING[ -]CHANGE):[ \t]*(.*)$")
FOOTER_TOKEN = re.compile(r"^[A-Za-z][A-Za-z0-9-]*(?:: | #)")
# A routine sync squash of main into a delivery branch (Issue #1822).
SYNC_SUBJECT = re.compile(r"^chore\(sync\): merge main into \S")


def _footer_tail(lines: list[str]) -> list[bool]:
    """Mark each line that starts a run of footers to the paragraph end.

    A line is True when it and every later line up to a blank line or the
    next BREAKING CHANGE footer is a footer token or an indented
    continuation, as in a git trailer block. A token-looking line inside
    wrapped migration text, such as one that starts with an HTTP header
    name, is False, so the note keeps it (Issue #1819).
    """
    tail = [True] * len(lines)
    current = True
    for index in range(len(lines) - 1, -1, -1):
        line = lines[index]
        stripped = line.strip()
        if not stripped or BREAKING_FOOTER.match(stripped):
            current = True
        elif not FOOTER_TOKEN.match(stripped) and not line[0].isspace():
            current = False
        tail[index] = current
    return tail


ANSWER_COMMIT = re.compile(r"(?m)^_commit:[ \t]*['\"]?([^'\"\s]*)['\"]?[ \t]*$")
NOT_FOUND = re.compile(r"\(HTTP 404\)\s*$")
SUMMARY_MARKER = "csarc-merge-evidence: v1"
SUMMARY_MARKERS = {
    version: f"csarc-merge-evidence: v{version}"
    for version in ENVELOPE_VERSIONS
}
STATUS_PREFIX = "status: "
SUMMARY_STATUSES = ("attempt", "merged", "tree-mismatch", "trailer-mismatch")
ENVELOPE_PREFIX = "envelope: "
PAYLOAD_PREFIX = "payload: "
# Arrays whose order carries no meaning; producers sort them first.
SET_ARRAYS = frozenset({"labels", "runner_labels", "scopes", "toolchain"})
TIME_FIELDS = frozenset({"completed_at", "started_at"})
TRUST_VALUES = (
    "github-hosted",
    "self-attested-local",
    "self-hosted-registered",
)
MERGE_FINDINGS = (
    "traced",
    "untraced",
    "tree-mismatch",
    "evidence-missing",
    "evidence-digest-mismatch",
    "trailer-invalid",
    "inconclusive",
)
BLOCKING_FINDINGS = frozenset(MERGE_FINDINGS) - {"traced", "untraced"}


class EvidenceError(ValueError):
    """A payload, record, or trailer violates the documented contract."""


class RecordUnavailableError(RuntimeError):
    """GitHub could not be read, so a durable record is inconclusive."""


# A tuple keeps the handler valid under the Python 3.12 grammar.
CONTRACT_READ_ERRORS = (json.JSONDecodeError, EvidenceError)
UNEXPECTED_ANSWER = (LookupError, TypeError)


def _validate_string(value: str, where: str) -> None:
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as error:
        raise EvidenceError(
            f"{where}: not valid Unicode. Encode the value as UTF-8."
        ) from error
    if not unicodedata.is_normalized("NFC", value):
        raise EvidenceError(
            f"{where}: not NFC-normalized. Normalize the value to NFC."
        )


def _validate(value: object, where: str, key: str = "") -> None:  # noqa: C901
    if value is None or isinstance(value, bool):
        return
    if isinstance(value, int):
        if not -MAX_SAFE_INTEGER <= value <= MAX_SAFE_INTEGER:
            raise EvidenceError(
                f"{where}: outside safe integer range. Store it as a string."
            )
        return
    if isinstance(value, float):
        raise EvidenceError(
            f"{where}: floating-point number. Use an integer or a string."
        )
    if isinstance(value, str):
        _validate_string(value, where)
        if key in TIME_FIELDS and TIMESTAMP.fullmatch(value) is None:
            raise EvidenceError(
                f"{where}: bad time format. Write it as 'YYYY-MM-DDTHH:MM:SSZ'."
            )
        return
    if isinstance(value, list):
        if key in SET_ARRAYS and value != sorted(value):
            raise EvidenceError(
                f"{where}: set-like array is unsorted. Sort the array."
            )
        for index, item in enumerate(value):
            _validate(item, f"{where}[{index}]")
        return
    if isinstance(value, dict):
        for item_key, item in value.items():
            if not isinstance(item_key, str) or not item_key.isascii():
                raise EvidenceError(
                    f"{where}: non-ASCII key. Use ASCII keys only."
                )
            _validate(item, f"{where}.{item_key}", item_key)
        return
    raise EvidenceError(
        f"{where}: unsupported JSON type. Use an object, array, string, "
        "integer, boolean or null."
    )


def canonical_bytes(payload: Mapping[str, object]) -> bytes:
    """Serialize one payload with the documented JCS subset, or refuse."""
    if not isinstance(payload, Mapping):
        raise EvidenceError(
            "Payload: not a JSON object. Write one JSON object."
        )
    _validate(dict(payload), "payload")
    return json.dumps(
        dict(payload),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def payload_digest(data: bytes) -> str:
    """Return the `sha256:` digest of canonical payload bytes."""
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _unique_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise EvidenceError(
                f"Payload: repeats key {key!r}. Remove the duplicate key."
            )
        result[key] = value
    return result


def _reject_float(text: str) -> object:
    raise EvidenceError(f"Payload: non-integer number {text}. Use an integer.")


def parse_canonical(data: bytes) -> dict[str, Any]:
    """Parse stored bytes and require that they are already canonical."""
    if data.startswith(b"\xef\xbb\xbf"):
        raise EvidenceError(
            "Payload: starts with a byte-order mark. Remove the mark."
        )
    try:
        text = data.decode("utf-8")
        value = json.loads(
            text,
            object_pairs_hook=_unique_pairs,
            parse_float=_reject_float,
            parse_constant=_reject_float,
        )
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise EvidenceError(
            "Payload: not valid JSON. Write it with canonical_bytes()."
        ) from error
    if not isinstance(value, dict):
        raise EvidenceError(
            "Payload: not a JSON object. Write one JSON object."
        )
    if canonical_bytes(value) != data:
        raise EvidenceError(
            "Payload: bytes are not canonical. Write it with canonical_bytes()."
        )
    return value


def payload_schema(payload: Mapping[str, object]) -> int:
    """Return the payload's own schema version, or refuse a payload without.

    Readers accept any positive version: later payloads (for example the K1
    risk fields) add keys, and the digest covers every byte regardless.
    """
    version = payload.get("schema_version")
    if type(version) is not int or version < 1:
        raise EvidenceError(
            "Payload: no positive schema_version. Set 'schema_version' to 1 "
            "or more."
        )
    return version


def delivery_record_errors(payload: Mapping[str, object]) -> list[str]:
    """Return why a v2 payload lacks a complete delivery record (#1596)."""
    record = payload.get("delivery_record")
    if not isinstance(record, dict):
        return ["no delivery_record object"]
    errors = [
        f"delivery_record has no {field}"
        for field in DELIVERY_RECORD_FIELDS
        if field not in record
    ]
    if not errors and (
        record["head_sha"] != payload.get("head_sha")
        or record["tree_sha"] != payload.get("tree_sha")
    ):
        errors.append("delivery_record head or tree differs from the payload")
    return errors


def envelope(
    data: bytes, *, trust: str, route: str, version: int = ENVELOPE_VERSION
) -> dict[str, object]:
    """Return the unhashed envelope stored beside one canonical payload."""
    payload = parse_canonical(data)
    payload_schema(payload)
    if version not in ENVELOPE_VERSIONS:
        raise EvidenceError(f"Envelope version: unknown {version}. Use 1 or 2.")
    if version == DELIVERY_RECORD_VERSION and (
        errors := delivery_record_errors(payload)
    ):
        raise EvidenceError(
            f"Delivery record: {'; '.join(errors)}. Rebuild the record."
        )
    if trust not in TRUST_VALUES or payload.get("trust") != trust:
        raise EvidenceError(
            "Trust: does not match the payload. Pass the payload's 'trust' "
            "value."
        )
    return {
        "digest": payload_digest(data),
        "envelope_version": version,
        "route": route,
        "trust": trust,
    }


@dataclass(frozen=True)
class Summary:
    """The one durable merge-evidence comment of a pull request."""

    status: str
    lines: tuple[str, ...]
    record: dict[str, Any]
    data: bytes
    version: int = ENVELOPE_VERSION


def summary_comment(
    record: Mapping[str, object],
    data: bytes,
    status: str = "attempt",
    lines: Iterable[str] = (),
) -> str:
    """Render the single durable summary comment for one pull request.

    The comment's own URL is the `locator`, carried in the `CSARC-Evidence`
    trailer. Only the status section may change after the merge.
    """
    version = record.get("envelope_version")
    marker = SUMMARY_MARKERS.get(version) if type(version) is int else None
    if marker is None:
        raise EvidenceError("Envelope version: unknown. Use 1 or 2.")
    if status not in SUMMARY_STATUSES:
        raise EvidenceError(
            f"Summary status: unknown {status!r}. Use one of "
            f"{', '.join(SUMMARY_STATUSES)}."
        )
    status_lines = [line for line in lines if line]
    if any("\n" in line or "\r" in line for line in status_lines):
        raise EvidenceError(
            "Status lines: not single lines. Remove the line breaks."
        )
    return "\n".join(
        (
            marker,
            STATUS_PREFIX + status,
            *status_lines,
            "",
            "Durable CSARC merge evidence, one per pull request. Only an "
            "`attempt` payload is replaced; the CSARC-Evidence-SHA256 "
            "trailer detects any later edit.",
            "",
            "```text",
            ENVELOPE_PREFIX + canonical_bytes(record).decode("utf-8"),
            PAYLOAD_PREFIX + data.decode("utf-8"),
            "```",
        )
    )


def is_summary(body: str) -> bool:
    """Return whether one comment body claims to be the summary."""
    first = body.split("\n", 1)[0].removesuffix("\r")
    return first in SUMMARY_MARKERS.values()


def parse_summary(body: str) -> Summary:
    """Return the status, envelope, and exact payload bytes of a summary."""
    lines = [line.removesuffix("\r") for line in body.split("\n")]
    versions = {marker: key for key, marker in SUMMARY_MARKERS.items()}
    if len(lines) < 2 or lines[0] not in versions:
        raise EvidenceError(
            "Comment: not a merge evidence summary. Read the next comment."
        )
    status = lines[1].removeprefix(STATUS_PREFIX)
    if not lines[1].startswith(STATUS_PREFIX) or status not in (
        SUMMARY_STATUSES
    ):
        raise EvidenceError(
            "Summary: no valid status. Restore the comment from its edit "
            "history."
        )
    end = lines.index("", 2) if "" in lines[2:] else len(lines)
    records = [line for line in lines if line.startswith(ENVELOPE_PREFIX)]
    payloads = [line for line in lines if line.startswith(PAYLOAD_PREFIX)]
    if len(records) != 1 or len(payloads) != 1:
        raise EvidenceError(
            "Summary: malformed. Restore the comment from its edit history."
        )
    record = parse_canonical(
        records[0].removeprefix(ENVELOPE_PREFIX).encode("utf-8")
    )
    data = payloads[0].removeprefix(PAYLOAD_PREFIX).encode("utf-8")
    parse_canonical(data)
    return Summary(
        status, tuple(lines[2:end]), record, data, versions[lines[0]]
    )


def default_contract_path() -> Path:
    """Return the contract shipped beside this module's scripts directory."""
    return Path(__file__).resolve().parents[1] / CONTRACT_RELATIVE


def load_contract(path: Path | None = None) -> dict[str, Any]:
    """Read the machine-readable trailer contract, failing closed."""
    target = path or default_contract_path()
    try:
        contract = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise EvidenceError(
            f"Trailer contract {target} is missing or invalid: merge needs it. "
            f"{RESTORE_IT}."
        ) from error
    return validate_contract(contract)


def validate_contract(contract: object) -> dict[str, Any]:  # noqa: C901
    """Require the exact contract shape this module knows how to apply."""
    if not isinstance(contract, dict):
        raise EvidenceError(f"Trailer contract: not an object. {RESTORE_IT}.")
    if contract.get("schema_version") != CONTRACT_SCHEMA:
        raise EvidenceError(
            f"Trailer contract: unsupported schema. {RESTORE_IT}."
        )
    keys = contract.get("keys")
    order = contract.get("order")
    if not isinstance(keys, dict) or not isinstance(order, list):
        raise EvidenceError(
            f"Trailer contract: no keys or order. {RESTORE_IT}."
        )
    if sorted(order) != sorted(keys) or len(order) != len(set(order)):
        raise EvidenceError(
            f"Trailer contract: inconsistent order. {RESTORE_IT}."
        )
    for name, rule in keys.items():
        if (
            not isinstance(name, str)
            or TRAILER_LINE.fullmatch(f"{name}: x") is None
        ):
            raise EvidenceError(
                f"Trailer key {name!r}: invalid. {RESTORE_CONTRACT}."
            )
        if not isinstance(rule, dict) or not isinstance(
            rule.get("required"), bool
        ):
            raise EvidenceError(
                f"Trailer rule {name}: invalid. {RESTORE_CONTRACT}."
            )
        kind = rule.get("value")
        if kind == "enum":
            values = rule.get("values")
            if not isinstance(values, list) or not values:
                raise EvidenceError(
                    f"Trailer {name}: no values. {RESTORE_CONTRACT}."
                )
        elif kind not in {"digest", "security", "sha", "url"}:
            raise EvidenceError(
                f"Trailer {name}: unknown value. Use a value the contract "
                "lists."
            )
    return contract


def _value_valid(rule: Mapping[str, Any], value: str) -> bool:
    kind = rule["value"]
    if kind == "enum":
        return value in rule["values"]
    pattern = {
        "digest": DIGEST,
        "security": SECURITY_RISKS,
        "sha": SHA,
        "url": GITHUB_URL,
    }[kind]
    return pattern.fullmatch(value) is not None


def trailer_errors(
    contract: Mapping[str, Any], pairs: list[tuple[str, str]]
) -> list[str]:
    """Return every contract violation in one ordered trailer list."""
    keys: Mapping[str, Any] = contract["keys"]
    errors: list[str] = []
    seen: dict[str, int] = {}
    for name, value in pairs:
        rule = keys.get(name)
        if rule is None:
            errors.append(f"unknown key {name}")
            continue
        seen[name] = seen.get(name, 0) + 1
        if seen[name] > 1 and not rule.get("repeatable", False):
            errors.append(f"repeated key {name}")
        if not _value_valid(rule, value):
            errors.append(f"value of {name} is outside its domain")
    errors.extend(
        f"missing key {name}"
        for name, rule in keys.items()
        if rule["required"] and name not in seen
    )
    return errors


def build_trailers(
    contract: Mapping[str, Any], values: Mapping[str, str | list[str]]
) -> list[tuple[str, str]]:
    """Return contract-ordered trailers, refusing any invalid value."""
    pairs: list[tuple[str, str]] = []
    for name in contract["order"]:
        value = values.get(name)
        if value is None:
            continue
        for item in value if isinstance(value, list) else [value]:
            pairs.append((name, item))
    unknown = sorted(set(values) - set(contract["keys"]))
    errors = [f"unknown key {name}" for name in unknown]
    errors.extend(trailer_errors(contract, pairs))
    if errors:
        raise EvidenceError(
            f"Bad trailers: {'; '.join(errors)}. Correct them in the squash "
            "message."
        )
    return pairs


def breaking_footers(messages: Iterable[str]) -> list[str]:
    """Collect each `BREAKING CHANGE:` footer from the PR commits.

    A footer keeps its continuation lines until a blank line, the next
    BREAKING CHANGE footer, or a trailer block that runs to the paragraph
    end, joined into one line, so a multi-line migration note survives the
    squash whole (Issues #1104 and #1819).
    """
    footers: list[str] = []
    for message in messages:
        current: list[str] | None = None
        lines = [*message.splitlines(), ""]
        tail = _footer_tail(lines)
        for index, line in enumerate(lines):
            stripped = line.strip()
            match = BREAKING_FOOTER.match(stripped)
            if current is not None and (
                not stripped
                or match
                or (FOOTER_TOKEN.match(stripped) and tail[index])
            ):
                footer = " ".join(" ".join(current).split())
                if footer not in footers:
                    footers.append(footer)
                current = None
            if match:
                current = [f"{match.group(1)}:", match.group(2)]
            elif current is not None:
                current.append(stripped)
    return footers


def branch_messages(
    commits: Iterable[Mapping[str, Any]], source: str | None = None
) -> list[str]:
    """Return the PR commit messages that `source` does not contain.

    `commits` are GitHub pull-request commit objects. A routine sync PR
    brings in main commits whose BREAKING CHANGE footers main has already
    released, so its squash names main's parent as `source` and leaves
    those commits out (Issue #1822). A routine sync squash on the branch
    only repeats footers that main released, so no route keeps its message,
    a promotion included (Issue #1870). Without a source, every other
    message stays.
    """
    items = [item for item in commits if isinstance(item, Mapping)]
    parents: dict[str, list[str]] = {}
    for item in items:
        sha = item.get("sha")
        if isinstance(sha, str):
            parents[sha] = [
                parent["sha"]
                for parent in item.get("parents") or []
                if isinstance(parent, Mapping)
                and isinstance(parent.get("sha"), str)
            ]
    contained: set[str] = set()
    pending = [source] if source else []
    while pending:
        sha = pending.pop()
        if sha in parents and sha not in contained:
            contained.add(sha)
            pending.extend(parents[sha])
    messages = [
        str((item.get("commit") or {}).get("message") or "")
        for item in items
        if item.get("sha") not in contained
    ]
    return [message for message in messages if not routine_sync(message)]


def routine_sync(message: str) -> bool:
    """Return whether one commit message is a routine sync squash of main."""
    subject, _, body = message.partition("\n")
    return bool(SYNC_SUBJECT.match(subject)) and (
        "CSARC-Route: sync" in body.splitlines()
    )


def squash_message(footers: list[str], trailers: list[tuple[str, str]]) -> str:
    """Build the squash body: kept footers, a blank line, then trailers.

    Keeping the trailers in their own final paragraph leaves the text that
    `release_policy.py` reads after a BREAKING CHANGE footer unchanged.
    """
    paragraphs = []
    if footers:
        paragraphs.append("\n".join(footers))
    paragraphs.append("\n".join(f"{name}: {value}" for name, value in trailers))
    return "\n\n".join(paragraphs)


def parse_trailers(message: str) -> list[tuple[str, str]]:
    """Return every `CSARC-*` trailer line in one commit message."""
    pairs: list[tuple[str, str]] = []
    for line in message.splitlines():
        match = TRAILER_LINE.fullmatch(line.strip())
        if match is not None:
            pairs.append((match.group(1), match.group(2)))
    return pairs


def trailer_map(pairs: list[tuple[str, str]]) -> dict[str, list[str]]:
    """Group trailer values by key, keeping their order."""
    result: dict[str, list[str]] = {}
    for name, value in pairs:
        result.setdefault(name, []).append(value)
    return result


def record_findings(trailers: Mapping[str, list[str]], record_body: str) -> str:
    """Compare one durable summary with the trailers that cite it."""
    try:
        summary = parse_summary(record_body)
        payload = parse_canonical(summary.data)
        payload_schema(payload)
    except EvidenceError:
        return "evidence-digest-mismatch"
    record = summary.record
    digest = trailers["CSARC-Evidence-SHA256"][0]
    trust = trailers["CSARC-Trust"][0]
    if (
        payload_digest(summary.data) != digest
        or record.get("digest") != digest
        or record.get("envelope_version") != summary.version
        or (
            summary.version == DELIVERY_RECORD_VERSION
            and delivery_record_errors(payload)
        )
        or record.get("trust") != trust
        or payload.get("trust") != trust
        or record.get("route") != trailers["CSARC-Route"][0]
        or payload.get("tree_sha") != trailers["CSARC-Evidence-Tree"][0]
    ):
        return "evidence-digest-mismatch"
    return "traced"


FALLBACK_TRACE = "self-hosted-fallback-trace: "


def fallback_trace(body: str | None) -> str:
    """Return the self-hosted fallback line of one summary, or ''.

    Issue #1665: `csarc status` lists every merge that rested on local
    evidence while the registered VM was down.
    """
    try:
        lines = parse_summary(body).lines if body else ()
    except EvidenceError:
        return ""
    return next((line for line in lines if line.startswith(FALLBACK_TRACE)), "")


def classify_merge(
    tree_sha: str,
    message: str,
    contract: Mapping[str, Any],
    read_record: Callable[[str], str | None],
) -> tuple[str, str]:
    """Classify one first-parent merge for the post-merge audit.

    `read_record` returns the record body, None when the record no longer
    exists, or raises `RecordUnavailableError` when GitHub cannot be read.
    """
    pairs = parse_trailers(message)
    if not pairs:
        return "untraced", "no CSARC-* trailer"
    errors = trailer_errors(contract, pairs)
    if errors:
        return "trailer-invalid", "; ".join(errors)
    trailers = trailer_map(pairs)
    if trailers["CSARC-Evidence-Tree"][0] != tree_sha:
        return "tree-mismatch", "commit tree differs from CSARC-Evidence-Tree"
    locator = trailers["CSARC-Evidence"][0]
    if COMMENT_LOCATOR.fullmatch(locator) is None:
        return "trailer-invalid", "CSARC-Evidence is not a PR comment URL"
    try:
        body = read_record(locator)
    except RecordUnavailableError as error:
        return "inconclusive", str(error)
    if body is None:
        return "evidence-missing", f"record {locator} is unavailable"
    finding = record_findings(trailers, body)
    if finding != "traced":
        return finding, f"record {locator} does not match the trailers"
    return "traced", locator


def trusted_provenance(
    provenance: object,
    commit: object,
    repository: str,
    repository_id: int,
) -> str:
    """Return why saved provenance is untrusted, or "" when it is trusted."""
    if not isinstance(commit, str) or SHA.fullmatch(commit) is None:
        return "_commit is not a full SHA"
    if not isinstance(provenance, dict):
        return "no .csarc/provenance.json"
    if provenance.get("verification") != "verified":
        return f"provenance verification is {provenance.get('verification')!r}"
    tag = provenance.get("release_tag")
    if (
        provenance.get("schema_version") != 1
        or provenance.get("repository") != repository
        or provenance.get("repository_id") != repository_id
        or not isinstance(tag, str)
        or not tag
    ):
        return "provenance fields are not trusted"
    if provenance.get("commit_sha") != commit:
        return "updated-outside-csarc: provenance commit differs from _commit"
    return ""


def commit_state(
    *,
    has_contract: bool,
    canonical_source: bool,
    provenance: object,
    commit: object,
    repository: str = CANONICAL_REPOSITORY,
    repository_id: int = CANONICAL_REPOSITORY_ID,
) -> tuple[str, str]:
    """Apply the ordered governance-baseline rules to one commit."""
    if not has_contract:
        return "absent", "no merge trailer contract in the tree"
    if canonical_source:
        return "contains", "template source repository"
    reason = trusted_provenance(provenance, commit, repository, repository_id)
    if not reason:
        return "contains", "trusted installation provenance"
    return "unresolved", reason


def derive_baseline(
    start_state: str, commits: list[tuple[str, str, str]]
) -> dict[str, object]:
    """Derive the baseline over one first-parent range.

    `commits` lists `(sha, state, reason)` oldest first, excluding the
    start. Only commits that change the contract, answers, or provenance can
    change the state, so callers may pass just those commits.
    """
    if start_state == "contains":
        return {
            "result": "resolved",
            "baseline": None,
            "reason": "the range starts after the baseline",
            "unresolved": [],
            "candidates": [],
        }
    unresolved: list[dict[str, str]] = []
    for sha, state, reason in commits:
        if state == "unresolved":
            unresolved.append({"sha": sha, "reason": reason})
        if state != "contains":
            continue
        if unresolved:
            return {
                "result": "inconclusive",
                "baseline": None,
                "reason": "unresolved commits precede the first trusted one",
                "unresolved": unresolved,
                "candidates": [item["sha"] for item in unresolved] + [sha],
            }
        return {
            "result": "resolved",
            "baseline": sha,
            "reason": reason,
            "unresolved": [],
            "candidates": [],
        }
    if unresolved:
        return {
            "result": "inconclusive",
            "baseline": None,
            "reason": "no commit proves an installed trailer writer",
            "unresolved": unresolved,
            "candidates": [item["sha"] for item in unresolved],
        }
    return {
        "result": "not-installed",
        "baseline": None,
        "reason": "no commit contains the merge trailer writer",
        "unresolved": [],
        "candidates": [],
    }


def confirm_baseline(
    derived: Mapping[str, object], sha: str
) -> dict[str, object]:
    """Accept an explicit confirmation only for a listed candidate."""
    candidates = derived.get("candidates")
    if derived.get("result") != "inconclusive" or not isinstance(
        candidates, list
    ):
        raise EvidenceError(
            "Cannot confirm: not inconclusive. Run 'audit' without "
            "'--confirm-baseline'."
        )
    if sha not in candidates:
        raise EvidenceError(
            f"{sha}: not a candidate governance baseline. Choose one of "
            + ", ".join(str(item) for item in candidates)
            + "."
        )
    return {
        **derived,
        "result": "confirmed",
        "baseline": sha,
        "reason": "explicitly confirmed candidate",
    }


@dataclass(frozen=True)
class Identity:
    """The repository identity GitHub reports, when it can be read."""

    full_name: str
    repository_id: int


GitRunner = Callable[[list[str]], tuple[int, str]]
ApiReader = Callable[[str], tuple[int, str]]
CANONICAL_IDENTITY = Identity(CANONICAL_REPOSITORY, CANONICAL_REPOSITORY_ID)

# Issue #1900: one transient GitHub failure must not stop a release. A read
# retries after each wait below, so it makes at most three attempts; one
# reader retries at most API_RETRY_BUDGET times in all, so an outage cannot
# multiply the wait over every merge of an audit.
API_RETRY_SECONDS = (2.0, 8.0)
API_RETRY_BUDGET = 6
API_DETAIL_LIMIT = 240
HTTP_STATUS = re.compile(r"\(HTTP ([1-5][0-9][0-9])\)")
SECONDARY_LIMIT = re.compile(r"secondary rate limit|abuse detection", re.I)
PRIMARY_LIMIT = re.compile(r"API rate limit exceeded", re.I)
# Transport errors that `gh` reports without any HTTP answer.
CONNECTION_ERROR = re.compile(
    r"error connecting to|connection (?:reset|refused|closed)|timed out|"
    r"timeout|deadline exceeded|no such host|name resolution|\bEOF\b|"
    r"TLS handshake|broken pipe|network is unreachable",
    re.I,
)
READ_STEPS = {
    "not-found": "Check that the record still exists",
    "permission": "Run 'gh auth status' and check access to the repository",
    "rate-limit": "Wait until the GitHub API rate limit resets",
    "transient": "Wait a few minutes or check www.githubstatus.com",
    "other": "Fix the cause that gh reports",
}


def api_error_kind(detail: str) -> str:
    """Classify one failed `gh api` read by the error text gh reports.

    Only `transient` (HTTP 5xx or 429, the secondary rate limit, or a
    connection error) is retried. A 404, a 401 or 403 permission error,
    the exhausted primary rate limit, and any other error are final.
    """
    if SECONDARY_LIMIT.search(detail):
        return "transient"
    if PRIMARY_LIMIT.search(detail):
        return "rate-limit"
    statuses = HTTP_STATUS.findall(detail)
    if statuses:
        status = int(statuses[-1])
        if status == 404:
            return "not-found"
        if status in {401, 403}:
            return "permission"
        if status == 429 or status >= 500:
            return "transient"
        return "other"
    return "transient" if CONNECTION_ERROR.search(detail) else "other"


def read_failure(subject: str, detail: str, again: str) -> str:
    """Return one read failure with gh's own error and the next step."""
    text = " ".join(detail.split()).rstrip(".") or "gh reported no error"
    if len(text) > API_DETAIL_LIMIT:
        text = text[: API_DETAIL_LIMIT - 3].rstrip() + "..."
    step = READ_STEPS[api_error_kind(detail)]
    return f"{subject}: GitHub read failed: {text}. {step}, then {again}."


class ApiRetry:
    """Retry transient GitHub reads within one bounded budget (#1900)."""

    def __init__(
        self,
        budget: int = API_RETRY_BUDGET,
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        """Set how many retries every read of this reader may share."""
        self.left = budget
        self._sleep = sleep

    def read(self, attempt: Callable[[], tuple[int, str]]) -> tuple[int, str]:
        """Return the first success, or the last failure and its gh text."""
        code, text = attempt()
        for wait in API_RETRY_SECONDS:
            if code == 0 or self.left <= 0:
                break
            if api_error_kind(text) != "transient":
                break
            self.left -= 1
            (self._sleep or time.sleep)(wait)
            code, text = attempt()
        return code, text

    def reader(self, api: ApiReader) -> ApiReader:
        """Wrap one `gh api` reader so its transient failures retry."""
        return lambda endpoint: self.read(lambda: api(endpoint))


class AuditContext:
    """Read one repository's history and its GitHub records."""

    def __init__(
        self,
        git: GitRunner,
        api: ApiReader,
        identity: Callable[[], Identity | None],
    ) -> None:
        """Bind the Git and GitHub readers used by one audit."""
        self.git = git
        self.api = api
        self._identity = identity
        self._identity_loaded = False
        self._identity_value: Identity | None = None

    def identity(self) -> Identity | None:
        """Return the repository identity, read once and only when needed."""
        if not self._identity_loaded:
            self._identity_value = self._identity()
            self._identity_loaded = True
        return self._identity_value

    def output(self, *args: str) -> str | None:
        """Return Git output, or None when the command fails."""
        code, text = self.git(list(args))
        return text if code == 0 else None

    def show(self, sha: str, path: str) -> str | None:
        """Return one file at one commit, or None when it does not exist."""
        return self.output("show", f"{sha}:{path}")


def _answers_commit(context: AuditContext, sha: str) -> object:
    for path in ANSWERS_PATHS:
        text = context.show(sha, path)
        if text is not None:
            match = ANSWER_COMMIT.search(text)
            return match.group(1).lower() if match else None
    return None


def history_state(context: AuditContext, sha: str) -> tuple[str, str]:
    """Apply the baseline rules to the tree of one commit in history."""
    has_contract = any(
        context.show(sha, path) is not None for path in CONTRACT_TREE_PATHS
    )
    commit = _answers_commit(context, sha)
    canonical_source = False
    if has_contract and commit is None:
        identity = context.identity()
        if identity is None:
            return "unresolved", "repository identity is unavailable"
        canonical_source = identity == CANONICAL_IDENTITY
    raw = context.show(sha, PROVENANCE_PATH)
    provenance: object = None
    if raw is not None:
        try:
            provenance = json.loads(raw)
        except json.JSONDecodeError:
            provenance = "invalid"
    return commit_state(
        has_contract=has_contract,
        canonical_source=canonical_source,
        provenance=provenance,
        commit=commit,
    )


def governance_baseline(
    context: AuditContext, ref: str, confirm: str | None = None
) -> dict[str, object]:
    """Derive, and optionally confirm, the baseline over all of `ref`."""
    listed = context.output(
        "log",
        "--first-parent",
        "--reverse",
        "--format=%H",
        ref,
        "--",
        *WATCHED_PATHS,
    )
    if listed is None:
        derived: dict[str, object] = {
            "result": "not-installed",
            "baseline": None,
            "reason": "the default branch history is unavailable",
            "unresolved": [],
            "candidates": [],
        }
    else:
        commits = [
            (sha, *history_state(context, sha)) for sha in listed.split() if sha
        ]
        derived = derive_baseline("absent", commits)
    if confirm:
        return confirm_baseline(derived, confirm.lower())
    return derived


def read_record(context: AuditContext, locator: str) -> str | None:
    """Read one durable PR-comment record through the GitHub API."""
    match = COMMENT_LOCATOR.fullmatch(locator)
    if match is None:
        return None
    code, text = context.api(
        f"repos/{match.group('repo')}/issues/comments/{match.group('comment')}"
    )
    if code != 0:
        if NOT_FOUND.search(text):
            return None
        raise RecordUnavailableError(read_failure(locator, text, "audit again"))
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as error:
        raise RecordUnavailableError(
            f"Cannot read {locator}: invalid JSON. Run the audit again."
        ) from error
    body = payload.get("body") if isinstance(payload, dict) else None
    return body if isinstance(body, str) else None


def _contract_at(
    context: AuditContext, *revisions: str
) -> dict[str, Any] | None:
    for revision in revisions:
        for path in CONTRACT_TREE_PATHS:
            text = context.show(revision, path)
            if text is None:
                continue
            try:
                return validate_contract(json.loads(text))
            except CONTRACT_READ_ERRORS:
                return None
    return None


def merge_audit(
    context: AuditContext,
    ref: str,
    baseline: Mapping[str, object],
    *,
    strict: bool = False,
) -> dict[str, object]:
    """Classify each first-parent merge after a resolved baseline.

    `strict` (the release path) also blocks on an untraced merge.
    """
    start = baseline.get("baseline")
    if baseline.get("result") not in {"resolved", "confirmed"} or not start:
        return {"merges": [], "blocking": [], "untraced": []}
    listed = context.output(
        "rev-list", "--first-parent", "--reverse", f"{start}..{ref}"
    )
    contract = _contract_at(context, ref, str(start))
    blocking_findings = (
        BLOCKING_FINDINGS | {"untraced"} if strict else BLOCKING_FINDINGS
    )
    merges: list[dict[str, str]] = []
    bodies: dict[str, str | None] = {}

    def read(locator: str) -> str | None:
        bodies[locator] = read_record(context, locator)
        return bodies[locator]

    for sha in (listed or "").split():
        tree = (context.output("rev-parse", f"{sha}^{{tree}}") or "").strip()
        message = context.output("log", "-1", "--format=%B", sha) or ""
        if contract is None:
            finding, detail = "trailer-invalid", "no merge trailer contract"
        else:
            finding, detail = classify_merge(tree, message, contract, read)
        merges.append({"sha": sha, "finding": finding, "detail": detail})
        if finding == "traced" and (line := fallback_trace(bodies.get(detail))):
            merges[-1]["self_hosted_fallback"] = line
    return {
        "merges": merges,
        "blocking": [
            item for item in merges if item["finding"] in blocking_findings
        ],
        "untraced": [
            item["sha"] for item in merges if item["finding"] == "untraced"
        ],
    }


def audit(
    context: AuditContext,
    ref: str,
    confirm: str | None = None,
    *,
    strict: bool = False,
) -> dict[str, object]:
    """Return the baseline, the merge findings, and whether either blocks."""
    baseline = governance_baseline(context, ref, confirm)
    merges = merge_audit(context, ref, baseline, strict=strict)
    # An inconclusive baseline audits no merge, so it is a missing proof
    # rather than a bad merge: a notice in `csarc status`, and blocking only
    # on the strict release path.
    blocking = (strict and baseline["result"] == "inconclusive") or bool(
        merges["blocking"]
    )
    return {"baseline": baseline, "merges": merges, "blocking": blocking}


STABLE_TAG = re.compile(r"v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")
UNTRACED_RECORD = "csarc-untraced-merge"
UNTRACED_LINE = re.compile(
    r"^csarc-untraced-merge: ([0-9a-f]{40})[ \t]*$", re.M
)
RECORD_ISSUE = re.compile(r"^issue: #([1-9][0-9]*)[ \t]*$", re.M)
RECORD_REASON = re.compile(r"^reason: *(\S.*)$", re.M)
# Only people who can write to the repository may record a reason.
RECORD_AUTHORS = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})
COMMENT_PAGES = 10


def last_stable(context: AuditContext, ref: str) -> str | None:
    """Return the commit of the newest stable tag reachable from `ref`."""
    listed = context.output("tag", "--merged", ref, "--list", "v*")
    best: tuple[tuple[int, ...], str] | None = None
    for name in (listed or "").split():
        match = STABLE_TAG.fullmatch(name)
        if match is None:
            continue
        key = tuple(int(part) for part in match.groups())
        if best is None or key > best[0]:
            best = (key, name)
    if best is None:
        return None
    sha = context.output("rev-parse", f"{best[1]}^{{commit}}")
    return sha.strip() if sha and SHA.fullmatch(sha.strip()) else None


def since_stable(
    context: AuditContext, ref: str, shas: Iterable[str]
) -> list[str]:
    """Keep the merges the newest stable tag before `ref` does not contain.

    A merge that a stable release already shipped is not blocked again
    (ADR template-self-hosted-verification D4 G7). Without a stable tag,
    or when Git cannot answer, every merge stays.
    """
    stable = last_stable(context, ref)
    if stable is None:
        return list(shas)
    return [
        sha
        for sha in shas
        if context.git(["merge-base", "--is-ancestor", sha, stable])[0] != 0
    ]


def _read_json(context: AuditContext, endpoint: str) -> object:
    code, text = context.api(endpoint)
    if code != 0:
        raise RecordUnavailableError(
            read_failure(endpoint, text, "audit again")
        )
    try:
        return json.loads(text)
    except json.JSONDecodeError as error:
        raise RecordUnavailableError(
            f"Cannot read {endpoint}: invalid JSON. Run the audit again."
        ) from error


def _recorded(
    context: AuditContext, repo: str, number: int, sha: str
) -> tuple[int | None, str] | None:
    """Return (issue, reason) of a writer's record for `sha`, or None."""
    for page in range(1, COMMENT_PAGES + 1):
        comments = _read_json(
            context,
            f"repos/{repo}/issues/{number}/comments?per_page=100&page={page}",
        )
        if not isinstance(comments, list):
            raise RecordUnavailableError(
                f"Comments of #{number}: not a list. Run the audit again."
            )
        for comment in comments:
            if not isinstance(comment, dict):
                continue
            body = comment.get("body")
            if (
                comment.get("author_association") not in RECORD_AUTHORS
                or not isinstance(body, str)
                or sha not in UNTRACED_LINE.findall(body)
            ):
                continue
            reason = RECORD_REASON.search(body)
            if reason is None:
                continue
            issue = RECORD_ISSUE.search(body)
            return (int(issue.group(1)) if issue else None), reason.group(
                1
            ).strip()
        if len(comments) < 100:
            break
    return None


def record_step(sha: str) -> str:
    """Name the comments that record why one merge is untraced."""
    return (
        f"Comment '{UNTRACED_RECORD}: {sha}', 'issue: #<N>', and "
        "'reason: <why>' on the pull request, and the same first and last "
        "lines on Issue #<N>"
    )


def untraced_record(context: AuditContext, sha: str) -> dict[str, object]:
    """Return whether the PR and an Issue record why `sha` is untraced.

    The pull request whose merge commit is `sha` needs a comment from a
    repository writer with `csarc-untraced-merge: <sha>`, `issue: #<N>`,
    and `reason: <why>`; Issue #N needs a writer's comment with the same
    marker and a reason (ADR template-self-hosted-verification D4 G7).
    Raises `RecordUnavailableError` when GitHub cannot be read.
    """
    item: dict[str, object] = {
        "sha": sha,
        "pull_request": None,
        "issue": None,
        "reason": None,
        "recorded": False,
    }
    identity = context.identity()
    if identity is None:
        raise RecordUnavailableError(
            "Repository identity: unavailable. Run 'gh auth status', then "
            "audit again."
        )
    repo = identity.full_name
    pulls = _read_json(context, f"repos/{repo}/commits/{sha}/pulls")
    numbers: list[int] = []
    for pull in pulls if isinstance(pulls, list) else []:
        if (
            isinstance(pull, dict)
            and pull.get("merge_commit_sha") == sha
            and pull.get("merged_at")
        ):
            number = pull.get("number")
            if isinstance(number, int) and not isinstance(number, bool):
                numbers.append(number)
    if len(numbers) != 1:
        item["detail"] = "no merged pull request has this merge commit"
        return item
    number = numbers[0]
    item["pull_request"] = number
    found = _recorded(context, repo, number, sha)
    if found is None or found[0] is None:
        item["detail"] = f"PR #{number} records no reason and Issue"
        return item
    issue = found[0]
    item["issue"] = issue
    if _recorded(context, repo, issue, sha) is None:
        item["detail"] = f"Issue #{issue} records no reason"
        return item
    item["reason"] = found[1]
    item["recorded"] = True
    item["detail"] = f"PR #{number} and Issue #{issue} record the reason"
    return item


def _subprocess_reader(command: list[str]) -> tuple[int, str]:
    try:
        result = subprocess.run(  # noqa: S603
            command,
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
    except OSError as error:
        return 1, str(error)
    if result.returncode:
        return result.returncode, result.stderr.strip()
    return 0, result.stdout


# Issue #1882: every release re-reads the evidence comment of each merge
# since the baseline. A conditional request (`If-None-Match`) answered 304
# costs no rate limit, so the last ETag and body of each comment are kept
# in an owner-only store outside the checkout. Only GitHub's 304 lets a
# stored body stand in; the audit still checks every merge on every run.
COMMENT_ENDPOINT = re.compile(
    r"repos/(?P<repo>[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)"
    r"/issues/comments/(?P<comment>[1-9][0-9]*)"
)
ETAG = re.compile(r'(?:W/)?"[!#-~]*"')
EVIDENCE_STORE = "evidence-etags"
HTTP_STATUS_LINE = re.compile(r"HTTP/[0-9.]+ ([1-5][0-9][0-9])")
HTTP_ETAG = re.compile(r"(?im)^etag:[ \t]*(\S.*?)[ \t]*$")


@dataclass(frozen=True)
class Response:
    """One conditional GET: HTTP status (0 when unknown), ETag, and text."""

    status: int
    etag: str | None
    text: str
    error: str = ""


ConditionalFetch = Callable[[str, str | None], Response]


def evidence_store_root(checkout: Path) -> Path | None:
    """Return the per-user evidence store, or None to read in full.

    It follows `scripts/resolve-cache-root` without its repo-local
    fallback: a store inside the checkout is refused.
    """
    configured = os.environ.get("CSARC_CACHE_ROOT", "")
    home = os.environ.get("HOME", "")
    xdg = os.environ.get("XDG_CACHE_HOME", "")
    if configured:
        base = Path(configured)
    elif not home.startswith("/"):
        return None
    elif sys.platform == "darwin":
        base = Path(home, "Library", "Caches", "csarc")
    else:
        base = Path(xdg if xdg.startswith("/") else Path(home, ".cache"))
        base /= "csarc"
    if not base.is_absolute():
        return None
    store = base / EVIDENCE_STORE
    try:
        resolved = store.resolve()
        inside = checkout.resolve() in (resolved, *resolved.parents)
    except OSError:
        return None
    return None if inside else store


def _owner_only(info: os.stat_result) -> bool:
    uid = os.getuid() if hasattr(os, "getuid") else None
    return info.st_uid == uid and not info.st_mode & 0o077


class EvidenceStore:
    """ETags and bodies of evidence comments, by repository and comment."""

    def __init__(self, root: Path) -> None:
        """Keep entries below `root`, which only the user may read."""
        self.root = root

    def path(self, repo: str, comment: str) -> Path | None:
        """Return the entry of one comment, or None for an unsafe key."""
        owner, _, name = repo.lower().partition("/")
        if not comment.isdigit() or {owner, name} & {"", ".", ".."}:
            return None
        return self.root / owner / name / f"{comment}.json"

    def load(self, repo: str, comment: str) -> tuple[str, str] | None:
        """Return the stored ETag and text; None when missing or untrusted."""
        path = self.path(repo, comment)
        if path is None:
            return None
        try:
            flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
            with os.fdopen(os.open(path, flags), encoding="utf-8") as handle:
                info = os.fstat(handle.fileno())
                if not stat.S_ISREG(info.st_mode) or not _owner_only(info):
                    return None
                entry = json.load(handle)
        # Two clauses keep this file identical under the py312 and py314
        # formatter targets (a bare tuple loses its parentheses on py314).
        except OSError:
            return None
        except ValueError:
            return None
        etag = entry.get("etag") if isinstance(entry, dict) else None
        text = entry.get("text") if isinstance(entry, dict) else None
        if not isinstance(etag, str) or not ETAG.fullmatch(etag):
            return None
        return (etag, text) if isinstance(text, str) else None

    def save(self, repo: str, comment: str, etag: str, text: str) -> None:
        """Replace one entry atomically; a failed write only costs a read."""
        path = self.path(repo, comment)
        if path is None or not ETAG.fullmatch(etag):
            return
        temporary = None
        try:
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            for directory in (self.root, path.parent.parent, path.parent):
                os.chmod(directory, 0o700)
            descriptor, temporary = tempfile.mkstemp(dir=path.parent)
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump({"etag": etag, "text": text}, handle)
            os.replace(temporary, path)
            temporary = None
        except OSError:
            return
        finally:
            if temporary is not None:
                Path(temporary).unlink(missing_ok=True)

    def drop(self, repo: str, comment: str) -> None:
        """Forget one entry, as after GitHub reports the comment deleted."""
        path = self.path(repo, comment)
        if path is not None:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                return


def stored_comment_api(
    api: ApiReader, fetch: ConditionalFetch, store: EvidenceStore | None
) -> ApiReader:
    """Read single comments conditionally and anything else through `api`.

    A 304 reuses the stored text, a 200 replaces it, and a 404 forgets it
    and reports the deletion as before. Without a usable entry the request
    carries no ETag, so it is the same full read as without a store; an
    answer without an HTTP status is read again through `api`.
    """

    def read(endpoint: str) -> tuple[int, str]:
        match = COMMENT_ENDPOINT.fullmatch(endpoint)
        if match is None or store is None:
            return api(endpoint)
        repo, comment = match.group("repo"), match.group("comment")
        stored = store.load(repo, comment)
        answer = fetch(endpoint, stored[0] if stored else None)
        if answer.status == 0:
            # No HTTP status line: read exactly as without a store.
            return api(endpoint)
        if answer.status == 304 and stored is not None:
            return 0, stored[1]
        if answer.status == 200:
            if answer.etag is not None:
                store.save(repo, comment, answer.etag, answer.text)
            return 0, answer.text
        if answer.status == 404:
            store.drop(repo, comment)
            return 1, "gh: Not Found (HTTP 404)"
        return 1, answer.error or f"gh: HTTP {answer.status}"

    return read


def gh_conditional(endpoint: str, etag: str | None) -> Response:
    """GET one endpoint through `gh api --include`, with an optional ETag.

    `gh` exits non-zero on 304 but still prints the status line.
    """
    header = ["-H", f"If-None-Match: {etag}"] if etag else []
    command = ["gh", "api", "--include", "--method", "GET", *header, endpoint]
    try:
        result = subprocess.run(  # noqa: S603
            command,
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
    except OSError as error:
        return Response(0, None, "", str(error))
    head, *rest = re.split(r"\r?\n\r?\n", result.stdout, maxsplit=1)
    text = rest[0] if rest else ""
    status = HTTP_STATUS_LINE.match(head)
    found = HTTP_ETAG.search(head)
    return Response(
        int(status.group(1)) if status else 0,
        found.group(1) if found else None,
        text,
        result.stderr.strip(),
    )


def local_context(root: Path) -> AuditContext:
    """Build an audit context over one local checkout and `gh api`."""

    def git(arguments: list[str]) -> tuple[int, str]:
        return _subprocess_reader(["git", "-C", str(root), *arguments])

    def gh_api(endpoint: str) -> tuple[int, str]:
        return _subprocess_reader(["gh", "api", "--method", "GET", endpoint])

    # One retry budget covers every read, the conditional comment reads
    # included (#1882 store inside the #1900 retry).
    store_root = evidence_store_root(root)
    api = ApiRetry().reader(
        stored_comment_api(
            gh_api,
            gh_conditional,
            EvidenceStore(store_root) if store_root else None,
        )
    )

    def identity() -> Identity | None:
        code, remote = git(["remote", "get-url", "origin"])
        match = re.search(
            r"github\.com[:/]([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?$",
            remote.strip(),
        )
        if code or match is None:
            return None
        code, text = api(f"repos/{match.group(1)}")
        try:
            payload = json.loads(text) if code == 0 else None
        except json.JSONDecodeError:
            return None
        if not isinstance(payload, dict):
            return None
        name, number = payload.get("full_name"), payload.get("id")
        if not isinstance(name, str) or type(number) is not int:
            return None
        return Identity(name, number)

    return AuditContext(git, api, identity)


def retire_warning(
    repo: str,
    private: object,
    read: Callable[[str], Any],
) -> str:
    """Return the public self-hosted log WARNING text, or "" (#1287).

    ADR self-hosted-verification D9: a public repository whose
    csarc-verify.yml ran went public without `csarc self-hosted retire`.
    Settings alone never warn (#1841): a public repository created with a
    self-hosted private mode has no runs, so no logs to retire.
    `csarc self-hosted status`, `csarc update`, and lifecycle `check` and
    `merge` share this one check. `read` GETs one path below
    `repos/<repo>/`. An unknown visibility or an unreadable answer is never
    silent: the text says it was not checked.
    """
    if private is True:
        return ""
    reason = "visibility is unknown"
    try:
        if private is False:
            ids = [
                flow["id"]
                for flow in read("actions/workflows?per_page=100")["workflows"]
                if flow["path"] == ".github/workflows/csarc-verify.yml"
            ]
            path = f"actions/workflows/{ids[0]}/runs?per_page=1" if ids else ""
            if not path or not read(path)["total_count"]:
                return ""
    except UNEXPECTED_ANSWER:
        reason = "GitHub answered unexpectedly"
    except (RuntimeError, ValueError) as error:
        reason = str(error).rstrip(".")
    else:
        if private is False:
            return (
                f"Self-hosted logs on '{repo}' are public: the repository is "
                "public and csarc-verify.yml has runs. Run "
                "'csarc self-hosted retire', then review its inventory."
            )
    return (
        f"Self-hosted logs on '{repo}': not checked ({reason}). Run "
        "'csarc self-hosted status' when GitHub answers."
    )


# Issue #1628: `report` lists the merged pull requests of one Milestone or
# period, with leaf PRs merged into a `dev/m*` delivery branch that reach
# the default branch only through a promotion squash. It reads GitHub with
# GET requests and Git with read-only commands only.
REPORT_SCHEMA = 1
REPORT_FILE = "merged-pull-requests"
REPORT_PAGES = 50
TAIPEI = timezone(timedelta(hours=8))
UNKNOWN = "unknown"
DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
CLOSING_ISSUE = re.compile(
    r"(?<!\w)(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)[ \t]+#([1-9][0-9]*)"
    r"(?!\w)",
    re.IGNORECASE,
)
AC_HEADINGS = ("### 完成條件", "### Acceptance criteria")
CHECKBOX = re.compile(r"- \[([ xX])\] \S")
VERIFICATION_KINDS = {
    "self-hosted-registered": "vm",
    "github-hosted": "hosted",
    "self-attested-local": "local",
}
DIGEST_RESULTS = {
    "traced": "match",
    "evidence-digest-mismatch": "mismatch",
    "evidence-missing": "missing",
    "untraced": "not-applicable",
}


def report_period(since: str, until: str | None) -> tuple[datetime, datetime]:
    """Return the UTC bounds of the Asia/Taipei dates `since` to `until`."""
    days: list[datetime] = []
    for value in (since, until or datetime.now(TAIPEI).strftime("%Y-%m-%d")):
        try:
            if DATE.fullmatch(value) is None:
                raise ValueError(value)
            day = datetime.strptime(value, "%Y-%m-%d")
        except ValueError as error:
            raise EvidenceError(
                f"Date {value!r}: not a real date. Write it as 'YYYY-MM-DD'."
            ) from error
        days.append(day.replace(tzinfo=TAIPEI))
    if days[0] > days[1]:
        raise EvidenceError(
            "Period: '--since' is after '--until'. Swap the two dates."
        )
    end = days[1] + timedelta(days=1)
    return days[0].astimezone(UTC), end.astimezone(UTC)


def _time(value: object) -> datetime | None:
    if not isinstance(value, str) or TIMESTAMP.fullmatch(value) is None:
        return None
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)


def _paged(context: AuditContext, endpoint: str) -> Iterator[dict[str, Any]]:
    for page in range(1, REPORT_PAGES + 1):
        batch = _read_json(context, f"{endpoint}&per_page=100&page={page}")
        if not isinstance(batch, list):
            raise RecordUnavailableError(
                f"{endpoint}: not a list. Run the report again."
            )
        yield from (item for item in batch if isinstance(item, dict))
        if len(batch) < 100:
            return
    raise RecordUnavailableError(
        f"{endpoint}: more than {REPORT_PAGES} pages. Choose a shorter period."
    )


def merged_numbers(
    context: AuditContext,
    repo: str,
    milestone: int | None,
    bounds: tuple[datetime, datetime],
) -> list[int]:
    """Return the numbers of the merged pull requests in the selection.

    GitHub lists every base, so a leaf PR merged into a delivery branch is
    listed even when the default branch has only its promotion squash.
    """
    numbers: set[int] = set()
    if milestone is not None:
        endpoint = f"repos/{repo}/issues?milestone={milestone}&state=closed"
        for item in _paged(context, endpoint):
            pull = item.get("pull_request")
            if isinstance(pull, dict) and pull.get("merged_at"):
                numbers.add(int(item["number"]))
        return sorted(numbers)
    start, end = bounds
    endpoint = f"repos/{repo}/pulls?state=closed&sort=updated&direction=desc"
    for pull in _paged(context, endpoint):
        updated = _time(pull.get("updated_at"))
        # A merge never follows the last update, so older pages hold none.
        if updated is not None and updated < start:
            break
        merged = _time(pull.get("merged_at"))
        if merged is not None and start <= merged < end:
            numbers.add(int(pull["number"]))
    return sorted(numbers)


def _optional(context: AuditContext, endpoint: str) -> object:
    try:
        return _read_json(context, endpoint)
    except RecordUnavailableError:
        return None


def _login(user: object) -> str:
    login = user.get("login") if isinstance(user, dict) else None
    return login if isinstance(login, str) and login else UNKNOWN


def issue_criteria(body: str) -> dict[str, int] | str:
    """Count the checked and all top-level acceptance checkboxes."""
    checked = total = 0
    inside = fenced = False
    for line in body.splitlines():
        text = line.rstrip()
        if text.lstrip().startswith(("```", "~~~")):
            fenced = not fenced
        elif fenced:
            continue
        elif text.startswith("#"):
            inside = text in AC_HEADINGS
        elif inside and (match := CHECKBOX.match(text)):
            total += 1
            checked += match.group(1) != " "
    return {"checked": checked, "total": total} if total else UNKNOWN


def _issue(
    context: AuditContext, repo: str, body: str
) -> tuple[int | None, object]:
    numbers = sorted({int(item) for item in CLOSING_ISSUE.findall(body)})
    if not numbers:
        return None, None
    issue = _optional(context, f"repos/{repo}/issues/{numbers[0]}")
    text = issue.get("body") if isinstance(issue, dict) else None
    if not isinstance(text, str):
        return numbers[0], UNKNOWN
    return numbers[0], issue_criteria(text)


def exact_head_reviewer(
    context: AuditContext, repo: str, number: int, head: object
) -> str | None:
    """Return an approver of the exact head, None, or 'unknown'."""
    reviews = _optional(
        context, f"repos/{repo}/pulls/{number}/reviews?per_page=100"
    )
    if not isinstance(reviews, list):
        return UNKNOWN
    approvers = sorted(
        _login(item.get("user"))
        for item in reviews
        if isinstance(item, dict)
        and item.get("state") == "APPROVED"
        and item.get("commit_id") == head
    )
    return approvers[0] if approvers else None


def _merge_commit(
    context: AuditContext, repo: str, sha: object, ref: str
) -> tuple[str, str, str | None]:
    """Return where `sha` is in Git, its tree, and its message or None."""
    if not isinstance(sha, str) or SHA.fullmatch(sha) is None:
        return UNKNOWN, "", None
    if context.git(["cat-file", "-e", f"{sha}^{{commit}}"])[0] == 0:
        code = context.git(["merge-base", "--is-ancestor", sha, ref])[0]
        tree = context.output("rev-parse", f"{sha}^{{tree}}") or ""
        message = context.output("log", "-1", "--format=%B", sha)
        return ("off-ref" if code else "on-ref"), tree.strip(), message
    commit = _optional(context, f"repos/{repo}/commits/{sha}")
    data = commit.get("commit") if isinstance(commit, dict) else None
    if not isinstance(data, dict) or not isinstance(data.get("message"), str):
        return "absent", "", None
    tree = data.get("tree")
    tree_sha = tree.get("sha") if isinstance(tree, dict) else ""
    return "absent", str(tree_sha), data["message"]


def _run_url(payload: Mapping[str, Any]) -> str:
    executor = payload.get("executor")
    executor = executor if isinstance(executor, dict) else {}
    if isinstance(executor.get("run_url"), str):
        return executor["run_url"]
    repository = payload.get("repository")
    name = repository.get("full_name") if isinstance(repository, dict) else 0
    run = executor.get("run_id")
    if isinstance(name, str) and type(run) is int:
        return f"https://github.com/{name}/actions/runs/{run}"
    return UNKNOWN


def _trace(
    context: AuditContext,
    contract: Mapping[str, Any] | None,
    tree: str,
    message: str | None,
) -> tuple[str, str, dict[str, list[str]], dict[str, Any], int]:
    """Return the finding, trailer state, trailers, payload, and version.

    The payload is read only from a record whose digest matches.
    """
    if message is None:
        return "inconclusive", UNKNOWN, {}, {}, 0
    pairs = parse_trailers(message)
    if not pairs:
        return "untraced", "missing", {}, {}, 0
    if contract is None or trailer_errors(contract, pairs):
        return "trailer-invalid", "invalid", {}, {}, 0
    bodies: dict[str, str | None] = {}

    def read(locator: str) -> str | None:
        bodies[locator] = read_record(context, locator)
        return bodies[locator]

    values = trailer_map(pairs)
    finding = classify_merge(tree, message, contract, read)[0]
    if finding != "traced":
        return finding, "complete", values, {}, 0
    summary = parse_summary(bodies[values["CSARC-Evidence"][0]] or "")
    payload = parse_canonical(summary.data)
    return finding, "complete", values, payload, summary.version


# Issue #1629: exception flags, their summary, and the rule-change table.
# The rules are the `audit_exceptions` object of the change-level rule file
# at the report's reference. The report only presents them: no exit status,
# merge, or release depends on a flag.
CHANGE_LEVEL_PATHS = (
    ".csarc/policies/change-levels.json",
    "policies/change-levels.json",
)
LEVEL_RANK = ("docs", "normal", "governance")
PATH_LISTS = ("security_docs", "governance", "docs", "docs_exclude")
EXCEPTION_KEYS = (
    "untraced",
    "missing-verification",
    "governance-without-authorization",
    "self-merge-without-review",
    "governance-without-independent-review",
    "adr-without-independent-review",
)
AUTHORIZATION_KINDS = ("standing-rule", "exact-head", "none")
LOCAL_HISTORY = frozenset({"on-ref", "off-ref"})
CONFIG_LINE = re.compile(r"([A-Za-z_][A-Za-z0-9_]*):[ \t]*(.*)")
# GitHub lists at most 3,000 files of one pull request.
FILE_PAGES = 30


def _rule_file(context: AuditContext, revision: str) -> dict[str, Any] | None:
    for path in CHANGE_LEVEL_PATHS:
        text = context.show(revision, path)
        if text is None:
            continue
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            return None
        return data if isinstance(data, dict) else None
    return None


def _strings(value: object) -> bool:
    return isinstance(value, list) and all(isinstance(v, str) for v in value)


def path_rules(data: Mapping[str, Any] | None) -> dict[str, list[str]] | None:
    """Return the change-level path lists, or None when one is malformed."""
    if data is None or data.get("schema_version") != 1:
        return None
    if not all(_strings(data.get(key)) for key in PATH_LISTS):
        return None
    return {key: list(data[key]) for key in PATH_LISTS}


def exception_rules(data: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """Return the `audit_exceptions` rules, or None when malformed."""
    rules = data.get("audit_exceptions") if data else None
    if not isinstance(rules, dict):
        return None
    config, texts = rules.get("config"), rules.get("exceptions")
    lists = (
        "verified_kinds",
        "exact_head_authorization",
        "standing_rule_authorization",
        "adr_paths",
    )
    valid = (
        all(_strings(rules.get(key)) for key in lists)
        and isinstance(texts, dict)
        and sorted(texts) == sorted(EXCEPTION_KEYS)
        and all(isinstance(text, str) for text in texts.values())
        and isinstance(config, dict)
        and isinstance(config.get("path"), str)
        and isinstance(config.get("orders"), dict)
        and all(_strings(v) and v for v in config["orders"].values())
        and _strings(config.get("enables"))
        and _strings(config.get("grants"))
    )
    return rules if valid else None


def _matches(path: str, patterns: Iterable[str]) -> bool:
    """Match one path: `**` spans segments, `*` stays in one (#1595)."""
    for pattern in patterns:
        parts = re.split(r"(\*\*/|\*\*|\*|\?)", pattern)
        regex = "".join(
            {"**/": "(?:.*/)?", "**": ".*", "*": "[^/]*", "?": "[^/]"}.get(
                part, re.escape(part)
            )
            for part in parts
        )
        if re.fullmatch(regex, path):
            return True
    return False


def path_level(path: str, rules: Mapping[str, list[str]]) -> str:
    """Return one path's change level by the path rules alone."""
    if (
        path in CHANGE_LEVEL_PATHS
        or path in rules["security_docs"]
        or _matches(path, rules["governance"])
    ):
        return "governance"
    if _matches(path, rules["docs"]) and not _matches(
        path, rules["docs_exclude"]
    ):
        return "docs"
    return "normal"


def changed_paths(
    context: AuditContext, repo: str, row: Mapping[str, Any]
) -> list[str] | None:
    """Return the paths one merge changed, or None when unreadable."""
    sha = str(row["merge_commit"])
    if row["history"] in LOCAL_HISTORY:
        code, text = context.git(
            ["diff-tree", "-r", "-z", "--name-only", f"{sha}^1", sha]
        )
        if code == 0:
            return sorted({path for path in text.split("\0") if path})
    paths: set[str] = set()
    endpoint = f"repos/{repo}/pulls/{row['number']}/files?per_page=100"
    for page in range(1, FILE_PAGES + 1):
        batch = _optional(context, f"{endpoint}&page={page}")
        if not isinstance(batch, list):
            return None
        paths.update(
            item["filename"]
            for item in batch
            if isinstance(item, dict) and isinstance(item.get("filename"), str)
        )
        if len(batch) < 100:
            return sorted(paths)
    return None


def config_values(text: str | None) -> dict[str, str]:
    """Return the top-level scalar settings of one `.csarc/config.yml`."""
    values: dict[str, str] = {}
    for line in (text or "").splitlines():
        match = CONFIG_LINE.fullmatch(line)
        if match is None:
            continue
        value = match.group(2).strip()
        if value[:1] in {"'", '"'}:
            end = value.find(value[0], 1)
            value = value[1:end] if end > 0 else value[1:]
        else:
            value = value.split(" #")[0].strip()
        values[match.group(1)] = value
    return values


def config_relaxations(
    context: AuditContext,
    row: Mapping[str, Any],
    config: Mapping[str, Any],
    paths: list[str] | None,
) -> list[str] | str:
    """List the governance settings one merge relaxed, or 'unknown'."""
    path = config["path"]
    if paths is None:
        return UNKNOWN
    if path not in paths:
        return []
    if row["history"] not in LOCAL_HISTORY:
        return UNKNOWN
    sha = str(row["merge_commit"])
    before = config_values(context.show(f"{sha}^1", path))
    after = config_values(context.show(sha, path))
    relaxed: list[str] = []
    for key, order in config["orders"].items():
        # An omitted key takes the strictest value.
        old, new = before.get(key, order[0]), after.get(key, order[0])
        if old != new and (
            old not in order
            or new not in order
            or order.index(new) > order.index(old)
        ):
            relaxed.append(f"{key}: {old} -> {new}")
    for key in config["enables"]:
        if after.get(key) == "true" and before.get(key) != "true":
            relaxed.append(f"{key}: {before.get(key, 'false')} -> true")
    for key in config["grants"]:
        if after.get(key) and after.get(key) != before.get(key):
            relaxed.append(f"{key}: {before.get(key) or '-'} -> {after[key]}")
    return relaxed


def authorization_kind(mode: object, rules: Mapping[str, Any]) -> str:
    """Return 'exact-head', 'standing-rule', or 'none' for one mode."""
    if mode in rules["exact_head_authorization"]:
        return "exact-head"
    if mode in rules["standing_rule_authorization"]:
        return "standing-rule"
    return "none"


def _all(*conditions: bool | None) -> bool | None:
    """Return False if any is False, else None if any is unknown."""
    if any(condition is False for condition in conditions):
        return False
    return None if None in conditions else True


def row_exceptions(
    row: Mapping[str, Any], rules: Mapping[str, Any], adr: list[str] | None
) -> dict[str, bool | None]:
    """Return each exception of one row: True, False, or None if unknown."""
    level = row["change_level"]
    governance = None if level == UNKNOWN else level == "governance"
    independent = row["independent"]
    unreviewed = None if independent == UNKNOWN else independent is not True
    author, merger = row["author"], row["merger"]
    self_merge = None if UNKNOWN in (author, merger) else author == merger
    read = row["finding"] != "inconclusive"
    kind = authorization_kind(row["authorization"]["mode"], rules)
    return {
        "untraced": row["finding"] == "untraced" if read else None,
        "missing-verification": (
            row["verification"]["kind"] not in rules["verified_kinds"]
            if read
            else None
        ),
        "governance-without-authorization": _all(
            governance, kind != "exact-head"
        ),
        "self-merge-without-review": _all(self_merge, unreviewed),
        "governance-without-independent-review": _all(governance, unreviewed),
        "adr-without-independent-review": _all(
            None if adr is None else bool(adr), unreviewed
        ),
    }


def comment_author(
    context: AuditContext, repo: str, row: Mapping[str, Any]
) -> str:
    """Return who wrote a v1 trailer's authorization comment, or 'unknown'."""
    message = None
    if row["history"] in LOCAL_HISTORY:
        message = context.output(
            "log", "-1", "--format=%B", row["merge_commit"]
        )
    values = trailer_map(parse_trailers(message or ""))
    url = values.get("CSARC-Authorization", [""])[0]
    match = COMMENT_LOCATOR.fullmatch(url)
    if match is None:
        return UNKNOWN
    comment = _optional(
        context,
        f"repos/{repo}/issues/comments/{match.group('comment')}",
    )
    return _login(comment.get("user")) if isinstance(comment, dict) else UNKNOWN


def rule_change(
    row: Mapping[str, Any],
    kind: str,
    governance_paths: list[str] | str,
    relaxed: list[str] | str,
    by: str,
) -> dict[str, object]:
    """Return one rule-change table entry; the approver authorized it."""
    approver = None
    if kind == "exact-head":
        approver = by
        if by == UNKNOWN and row["authorization"]["mode"] == "review":
            approver = row["reviewer"]
    return {
        "number": row["number"],
        "url": row["url"],
        "change_level": row["change_level"],
        "governance_paths": governance_paths,
        "proposer": row["author"],
        "approver": approver,
        "approver_independent": (
            UNKNOWN
            if approver == UNKNOWN
            else approver is not None and approver != row["author"]
        ),
        "merger": row["merger"],
        "authorization": row["authorization"]["mode"],
        "config_relaxations": relaxed,
    }


def report_exceptions(
    context: AuditContext, repo: str, ref: str, rows: list[dict[str, Any]]
) -> dict[str, object]:
    """Flag every row; return the summary and the rule-change table.

    A v1 or untraced row without a change level takes the level of its
    paths under the merge base's rules; without them it stays 'unknown'.
    Without exception rules at `ref`, the counts that need no rule still
    hold: self-merges, independent reviews, and recorded governance levels.
    """
    data = _rule_file(context, ref)
    rules, ref_paths = exception_rules(data), path_rules(data)
    counts = dict.fromkeys(EXCEPTION_KEYS, 0)
    undetermined = dict.fromkeys(EXCEPTION_KEYS, 0)
    by_kind = dict.fromkeys(AUTHORIZATION_KINDS, 0)
    totals = dict.fromkeys(
        ("self_merged", "independently_reviewed", "governance", "adr"), 0
    )
    changes: list[dict[str, object]] = []
    for row in rows:
        totals["self_merged"] += row["author"] == row["merger"] != UNKNOWN
        totals["independently_reviewed"] += row["independent"] is True
        if rules is None:
            totals["governance"] += row["change_level"] == "governance"
            row["exceptions"] = []
            row["audit"] = {"undetermined": list(EXCEPTION_KEYS)}
            for key in EXCEPTION_KEYS:
                undetermined[key] += 1
            continue
        paths = changed_paths(context, repo, row)
        base = None
        if row["history"] in LOCAL_HISTORY:
            parent = f"{row['merge_commit']}^1"
            base = path_rules(_rule_file(context, parent))
        if row["change_level"] == UNKNOWN and base and paths is not None:
            levels = [path_level(path, base) for path in paths] or ["normal"]
            row["change_level"] = max(levels, key=LEVEL_RANK.index)
            row["sources"]["change_level"] = "merge-base-rules"
        classify = base or ref_paths
        governance_paths: list[str] | str = (
            UNKNOWN
            if paths is None or classify is None
            else [p for p in paths if path_level(p, classify) == "governance"]
        )
        adr = (
            None
            if paths is None
            else [p for p in paths if _matches(p, rules["adr_paths"])]
        )
        checks = row_exceptions(row, rules, adr)
        kind = authorization_kind(row["authorization"]["mode"], rules)
        row["exceptions"] = [key for key in EXCEPTION_KEYS if checks[key]]
        row["audit"] = {
            "undetermined": [k for k in EXCEPTION_KEYS if checks[k] is None],
            "authorization_kind": kind,
            "adr_paths": UNKNOWN if adr is None else adr,
            "governance_paths": governance_paths,
        }
        for key in EXCEPTION_KEYS:
            counts[key] += checks[key] is True
            undetermined[key] += checks[key] is None
        if checks["self-merge-without-review"]:
            by_kind[kind] += 1
        totals["adr"] += bool(adr)
        level = row["change_level"]
        totals["governance"] += level == "governance"
        if level == "governance" or (
            level == UNKNOWN
            and isinstance(governance_paths, list)
            and governance_paths
        ):
            relaxed = config_relaxations(context, row, rules["config"], paths)
            by = row["authorization"]["by"]
            if by == UNKNOWN and row["authorization"]["mode"] == "comment":
                by = comment_author(context, repo, row)
            changes.append(
                rule_change(row, kind, governance_paths, relaxed, by)
            )
    return {
        "summary": {
            "pull_requests": len(rows),
            "exception_rules": "unavailable" if rules is None else ref,
            "rules": {} if rules is None else rules["exceptions"],
            "exceptions": counts,
            "undetermined": undetermined,
            "self_merge_without_review_by_authorization": by_kind,
            **totals,
            # Only the rules name the ADR paths.
            "adr": UNKNOWN if rules is None else totals["adr"],
        },
        "rule_changes": "unavailable" if rules is None else changes,
    }


def report_row(
    context: AuditContext,
    repo: str,
    contract: Mapping[str, Any] | None,
    ref: str,
    pull: Mapping[str, Any],
) -> dict[str, object]:
    """Return one report row; a value no record holds is 'unknown'."""
    number = int(pull["number"])
    author = _login(pull.get("user"))
    sha = pull.get("merge_commit_sha")
    history, tree, message = _merge_commit(context, repo, sha, ref)
    finding, trailers, values, payload, version = _trace(
        context, contract, tree, message
    )
    record = payload.get("delivery_record") if version > 1 else None
    if isinstance(record, dict):
        auth = record.get("authorization") or {}
        reviewer = (record.get("review") or {}).get("reviewer")
        verification = record.get("verification") or {}
        trust, run_url = verification.get("trust"), verification.get("run_url")
        route, level = record.get("route"), record.get("change_level")
        mode, by = auth.get("mode"), auth.get("by")
        sources = dict.fromkeys(
            ("route", "change_level", "authorization", "review"),
            "delivery_record",
        )
    else:
        head = (pull.get("head") or {}).get("sha")
        reviewer = exact_head_reviewer(context, repo, number, head)
        trust, run_url = payload.get("trust"), _run_url(payload)
        route = values.get("CSARC-Route", [UNKNOWN])[0]
        mode, level, by = values.get("CSARC-Approval", [UNKNOWN])[0], None, None
        source = "trailer" if values else UNKNOWN
        sources = {
            "route": source,
            "change_level": UNKNOWN,
            "authorization": source,
            "review": "reviews-api",
        }
    sources["verification"] = "payload" if payload else UNKNOWN
    reviewer = UNKNOWN if reviewer == "" else reviewer
    issue, criteria = _issue(context, repo, str(pull.get("body") or ""))
    return {
        "number": number,
        "title": str(pull.get("title") or ""),
        "url": str(pull.get("html_url") or UNKNOWN),
        "issue": issue,
        "criteria": criteria,
        "author": author,
        "merger": _login(pull.get("merged_by")),
        "merged_at": str(pull.get("merged_at") or UNKNOWN),
        "base": str((pull.get("base") or {}).get("ref") or UNKNOWN),
        "merge_commit": str(sha or UNKNOWN),
        "history": history,
        "record": f"v{version}" if version else "none",
        "route": route or UNKNOWN,
        "change_level": level or UNKNOWN,
        "authorization": {"mode": mode or UNKNOWN, "by": by or UNKNOWN},
        "reviewer": reviewer,
        "independent": (
            UNKNOWN
            if reviewer == UNKNOWN
            else reviewer is not None and reviewer != author
        ),
        "verification": {
            "kind": VERIFICATION_KINDS.get(str(trust), UNKNOWN),
            "run_url": run_url if isinstance(run_url, str) else UNKNOWN,
        },
        "trailers": trailers,
        "digest": DIGEST_RESULTS.get(finding, UNKNOWN),
        "finding": finding,
        "sources": sources,
    }


def merged_report(
    context: AuditContext,
    *,
    milestone: int | None = None,
    since: str | None = None,
    until: str | None = None,
    ref: str = "HEAD",
    records: RecordsReader | None = None,
) -> dict[str, object]:
    """Return the report of one Milestone, or of one Asia/Taipei period.

    `records` downloads and verifies one release's records; it defaults
    to `gh release download` and `gh release verify-asset` (#1630).
    """
    identity = context.identity()
    if identity is None:
        raise RecordUnavailableError(
            "Repository identity: unavailable. Run 'gh auth status', then "
            "report again."
        )
    repo = identity.full_name
    selection: dict[str, object] = {"milestone": milestone}
    now = datetime.now(UTC)
    bounds = (now, now)
    if milestone is None:
        bounds = report_period(since or "", until)
        last = (bounds[1] - timedelta(days=1)).astimezone(TAIPEI)
        selection = {
            "since": since,
            "until": last.strftime("%Y-%m-%d"),
            "timezone": "Asia/Taipei",
        }
    contract = _contract_at(context, ref)
    rows = []
    for number in merged_numbers(context, repo, milestone, bounds):
        pull = _read_json(context, f"repos/{repo}/pulls/{number}")
        if isinstance(pull, dict) and pull.get("merged_at"):
            rows.append(report_row(context, repo, contract, ref, pull))
    rows.sort(key=lambda row: (str(row["merged_at"]), str(row["url"])))
    return {
        "schema_version": REPORT_SCHEMA,
        "repository": repo,
        "ref": ref,
        "selection": selection,
        "pull_requests": rows,
        "releases": release_versions(
            context,
            repo,
            rows,
            None if milestone is not None else bounds,
            ref,
            records or gh_release_records,
        ),
        **report_exceptions(context, repo, ref, rows),
    }


REPORT_COLUMNS = (
    "PR",
    "Issue",
    "AC",
    "Author",
    "Merger",
    "Merged (UTC)",
    "Base",
    "History",
    "Route",
    "Level",
    "Authorization",
    "Reviewer",
    "Independent",
    "Verification",
    "Run",
    "Trailers",
    "Digest",
    "Record",
    "Exceptions",
)


def _cell(value: object) -> str:
    if value is None:
        return "none"
    if isinstance(value, bool):
        return "yes" if value else "no"
    return str(value).replace("|", "\\|").replace("\n", " ")


def render_markdown(report: Mapping[str, Any]) -> str:
    """Render the Markdown report from the JSON report alone."""
    selection = report["selection"]
    scope = (
        f"Milestone {selection['milestone']}"
        if "milestone" in selection
        else f"{selection['since']} to {selection['until']} (Asia/Taipei)"
    )
    rows = report["pull_requests"]
    lines = [
        f"# Merged pull requests of {report['repository']}",
        "",
        f"Selection: {scope}. Git reference: `{report['ref']}`. "
        f"Schema: {report['schema_version']}. Pull requests: {len(rows)}.",
        "",
        *render_summary(report),
        "`unknown` means that no record holds the value.",
        "",
        "| " + " | ".join(REPORT_COLUMNS) + " |",
        "|" + " --- |" * len(REPORT_COLUMNS),
    ]
    for row in rows:
        criteria = row["criteria"]
        if isinstance(criteria, dict):
            criteria = f"{criteria['checked']}/{criteria['total']}"
        authorization = row["authorization"]
        cells = (
            f"#{row['number']}",
            f"#{row['issue']}" if row["issue"] else None,
            criteria,
            row["author"],
            row["merger"],
            row["merged_at"],
            row["base"],
            row["history"],
            row["route"],
            row["change_level"],
            f"{authorization['mode']} by {authorization['by']}",
            row["reviewer"],
            row["independent"],
            row["verification"]["kind"],
            row["verification"]["run_url"],
            row["trailers"],
            row["digest"],
            row["record"],
            ", ".join(row.get("exceptions") or ["none"]),
        )
        lines.append("| " + " | ".join(_cell(cell) for cell in cells) + " |")
    lines.extend(render_rule_changes(report))
    return "\n".join(lines) + "\n" + render_releases(report)


# Issue #1630: the release table. Each version in the selection lists its
# tag, commit, GitHub Release, CHANGELOG section, and #1602 security
# section. A release with `delivery-records.json` maps to the PRs those
# records list, read only after `gh release verify-asset` passes; any other
# release maps through its tag range on the first-parent history.
RECORDS_ASSET = "delivery-records.json"
VERSION_TAG = re.compile(r"v\d+\.\d+\.\d+(?:-([a-z]+)\.\d+)?")
TAG_FORMAT = (
    "--format=%(refname:short)%09%(objectname)%09%(*objectname)"
    "%09%(creatordate:iso-strict)"
)
PULL_SUFFIX = re.compile(r"\(#([1-9][0-9]*)\)$")
PULL_LOCATOR = re.compile(r"/pull/([1-9][0-9]*)#")
PROMOTION_HEAD = re.compile(r"(?:dev|promote)/m([1-9][0-9]*)-")
SECURITY_SECTION = "### Security Changes"
# One first-parent commit of a tag range: SHA, commit time, and PR number.
Span = list[tuple[str, datetime | None, int | None]]
# (repository, tag) -> (verification result, downloaded bytes or None).
RecordsReader = Callable[[str, str], tuple[str, bytes | None]]


def gh_release_records(repo: str, tag: str) -> tuple[str, bytes | None]:
    """Download one release's records, then verify their attestation.

    Returns `verified`, `failed`, or `unavailable` with the bytes. The
    temporary download folder is gone when this returns.
    """
    with tempfile.TemporaryDirectory(prefix="csarc-report-") as folder:
        path = Path(folder) / RECORDS_ASSET
        code, _ = _subprocess_reader(
            ["gh", "release", "download", tag, "--repo", repo,
             "--pattern", RECORDS_ASSET, "--dir", folder]
        )  # fmt: skip
        if code or not path.is_file():
            return "unavailable", None
        data = path.read_bytes()
        code, _ = _subprocess_reader(
            ["gh", "release", "verify-asset", tag, str(path), "--repo", repo]
        )
        return ("failed" if code else "verified"), data


def _utc(value: str) -> datetime | None:
    try:
        return datetime.fromisoformat(value).astimezone(UTC)
    except ValueError:
        return None


def version_tags(context: AuditContext) -> dict[str, tuple[str, datetime]]:
    """Return each local version tag's commit and creation time (UTC)."""
    tags: dict[str, tuple[str, datetime]] = {}
    listed = context.output("for-each-ref", TAG_FORMAT, "refs/tags/v*")
    for line in (listed or "").splitlines():
        name, target, peeled, created = [*line.split("\t"), "", "", ""][:4]
        when = _utc(created)
        if VERSION_TAG.fullmatch(name) and when is not None:
            tags[name] = (peeled or target, when)
    return tags


def previous_tag(
    context: AuditContext, tags: Mapping[str, tuple[str, datetime]], tag: str
) -> str | None:
    """Return the newest other version tag on `tag`'s first-parent history.

    This is the range rule of the release records (#1599).
    """
    commit = tags[tag][0]
    tagged: dict[str, str] = {}
    for name, (sha, _) in sorted(tags.items()):
        if name != tag and sha != commit:
            tagged.setdefault(sha, name)
    history = context.output("rev-list", "--first-parent", commit) or ""
    return next((tagged[sha] for sha in history.split() if sha in tagged), None)


def first_parent(context: AuditContext, start: str | None, end: str) -> Span:
    """Return each first-parent commit of one tag range, newest first.

    The PR number comes from the subject's `(#N)` suffix, or else from the
    pull request in the `CSARC-Evidence` trailer.
    """
    text = context.output(
        "log",
        "--first-parent",
        "--format=%H%x09%cI%x09"
        "%(trailers:key=CSARC-Evidence,valueonly,separator=%x20)%x09%s",
        f"{start}..{end}" if start else end,
    )
    span: Span = []
    for line in (text or "").splitlines():
        sha, when, evidence, subject = [*line.split("\t", 3), "", "", ""][:4]
        match = PULL_SUFFIX.search(subject) or PULL_LOCATOR.search(evidence)
        span.append((sha, _utc(when), int(match.group(1)) if match else None))
    return span


def changelog_entry(
    text: str, version: str
) -> tuple[dict[str, object] | None, dict[str, object]]:
    """Return one version's CHANGELOG heading and its security section.

    The section is `not-recorded` before #1602 and `none` for `* None.`.
    """
    lines = text.splitlines()
    heading = re.compile(rf"## \[?v?{re.escape(version)}(?:\]|\s|\(|$)")
    entries: list[str] = []
    security: dict[str, object] = {"state": "not-recorded", "entries": entries}
    for index, line in enumerate(lines):
        if heading.match(line) is None:
            continue
        inside = False
        for item in lines[index + 1 :]:
            if item.startswith("## "):
                break
            if item.startswith("### "):
                inside = item.strip() == SECURITY_SECTION
                security["state"] = "none" if inside else security["state"]
            elif inside and item.startswith("* ") and item != "* None.":
                entries.append(item[2:].strip())
        security["state"] = "listed" if entries else security["state"]
        return {"title": line[3:].strip(), "line": index + 1}, security
    return None, security


def _record_number(entry: Mapping[str, Any]) -> int | None:
    untraced = entry.get("untraced")
    for value in (
        entry.get("pull_request"),
        untraced.get("pull_request") if isinstance(untraced, dict) else None,
    ):
        if type(value) is int:
            return value
    record = entry.get("record")
    locator = record.get("locator") if isinstance(record, dict) else None
    match = PULL_LOCATOR.search(locator) if isinstance(locator, str) else None
    match = match or PULL_SUFFIX.search(str(entry.get("subject") or ""))
    return int(match.group(1)) if match else None


def record_entries(
    data: bytes, tag: str, commit: str
) -> list[dict[str, Any]] | None:
    """Return the merges and promotion leaves of verified records.

    Records that do not parse, or that name another tag or commit, are None.
    """
    try:
        bundle = json.loads(data)
    # UnicodeDecodeError and JSONDecodeError are both ValueError; one name
    # keeps the Python 3.12 and 3.14 formatting of all three copies equal.
    except ValueError:
        return None
    if not isinstance(bundle, dict) or bundle.get("tag") != tag:
        return None
    if commit != UNKNOWN and bundle.get("commit") != commit:
        return None
    entries: list[dict[str, Any]] = []
    for merge in bundle.get("merges") or []:
        if not isinstance(merge, dict):
            continue
        entries.append(merge)
        promotion = merge.get("promotion")
        leaves = promotion.get("leaves") if isinstance(promotion, dict) else 0
        entries.extend(item for item in leaves or [] if isinstance(item, dict))
    return entries


def promoted_leaves(
    context: AuditContext,
    repo: str,
    rows: list[dict[str, Any]],
    promoted: list[dict[str, Any]],
) -> set[int]:
    """Return the report's leaf PRs that one stable release promoted.

    A promotion PR's head is `dev/m<N>-*` or `promote/m<N>-*`; its leaves
    are the report's PRs merged into `dev/m<N>-*` before it.
    """
    if not any(str(row["base"]).startswith("dev/m") for row in rows):
        return set()
    leaves: set[int] = set()
    for row in promoted:
        pull = _optional(context, f"repos/{repo}/pulls/{row['number']}")
        head = pull.get("head") if isinstance(pull, dict) else None
        ref = head.get("ref") if isinstance(head, dict) else None
        match = PROMOTION_HEAD.match(ref) if isinstance(ref, str) else None
        if match is None:
            continue
        leaves |= {
            int(item["number"])
            for item in rows
            if str(item["base"]).startswith(f"dev/m{match.group(1)}-")
            and str(item["merged_at"]) <= str(row["merged_at"])
        }
    return leaves


def compare_records(
    entries: list[dict[str, Any]],
    span: Span,
    rows: list[dict[str, Any]],
    leaves: set[int],
    bounds: tuple[datetime, datetime] | None,
) -> dict[str, list[int]]:
    """Return the PRs that only the records list, and only the report.

    The report side is each report PR merged on the tag range's
    first-parent history, plus the promoted leaves. A records PR that the
    report lacks counts only when it merged inside the period.
    """
    numbers = {int(row["number"]) for row in rows}
    commits = {str(row["merge_commit"]): int(row["number"]) for row in rows}
    expected = {commits[sha] for sha, _, _ in span if sha in commits} | leaves
    times = {sha: when for sha, when, _ in span}
    listed: set[int] = set()
    selected: set[int] = set()
    for entry in entries:
        number = _record_number(entry)
        if number is None:
            continue
        listed.add(number)
        when = _time(entry.get("merged_at")) or times.get(str(entry.get("sha")))
        inside = bool(bounds and when and bounds[0] <= when < bounds[1])
        if number in numbers or inside:
            selected.add(number)
    return {
        "records_only": sorted(selected - expected),
        "report_only": sorted(expected - listed),
    }


def release_entry(
    context: AuditContext,
    tags: Mapping[str, tuple[str, datetime]],
    tag: str,
    release: Mapping[str, Any] | None,
    changelog: str,
    merged: Mapping[str, int],
) -> tuple[dict[str, Any], Span]:
    """Return one version's row from Git, the Release, and the CHANGELOG.

    A commit whose message names no PR takes the report PR with that merge
    commit, from `merged`.
    """
    local = tags.get(tag)
    commit = local[0] if local else UNKNOWN
    heading, security = changelog_entry(changelog, tag[1:])
    previous = previous_tag(context, tags, tag) if local else None
    span = (
        first_parent(context, tags[previous][0] if previous else None, commit)
        if local
        else []
    )
    span = [
        (sha, when, number or merged.get(sha)) for sha, when, number in span
    ]
    missing = (
        ("release-missing", release is None),
        ("tag-missing", local is None),
        ("changelog-missing", heading is None),
    )
    version = VERSION_TAG.fullmatch(tag)
    entry: dict[str, Any] = {
        "tag": tag,
        "commit": commit,
        "kind": (version.group(1) if version else None) or "stable",
        "release_url": release.get("html_url") if release else None,
        "changelog": heading,
        "security_changes": security,
        "previous_release": previous,
        "records": None,
        "pull_requests": {
            "source": "git-derived",
            "numbers": sorted({number for _, _, number in span if number}),
        },
        "comparison": None,
        "exceptions": [name for name, found in missing if found],
    }
    return entry, span


def read_records(
    entry: dict[str, Any],
    release: Mapping[str, Any] | None,
    repo: str,
    records: RecordsReader,
) -> list[dict[str, Any]] | None:
    """Verify one release's records, then read them; None when unread.

    A failed or unavailable verification adds an exception, and the
    records stay unread (#1630 R1).
    """
    assets = (release or {}).get("assets") or []
    names = {item.get("name") for item in assets if isinstance(item, dict)}
    if RECORDS_ASSET not in names:
        return None
    verification, data = records(repo, entry["tag"])
    entry["records"] = {
        "asset": RECORDS_ASSET,
        "sha256": hashlib.sha256(data).hexdigest() if data else None,
        "verification": verification,
    }
    if verification != "verified" or data is None:
        failed = verification == "failed"
        entry["exceptions"].append(
            "records-unverified" if failed else "records-unavailable"
        )
        return None
    listed = record_entries(data, entry["tag"], entry["commit"])
    if listed is None:
        entry["exceptions"].append("records-invalid")
    return listed


def release_versions(
    context: AuditContext,
    repo: str,
    rows: list[dict[str, Any]],
    bounds: tuple[datetime, datetime] | None,
    ref: str,
    records: RecordsReader,
) -> list[dict[str, Any]]:
    """Return the release table of one period, or of one Milestone.

    `bounds` is None for a Milestone: its releases are those tagged from
    its first to its last merge whose tag range holds one of its PRs.
    """
    merged = [when for row in rows if (when := _time(row["merged_at"]))]
    if bounds is None and not merged:
        return []
    # A tag's commit time can precede the API merge time by a second.
    pad = timedelta(minutes=1)
    window = bounds or (min(merged) - pad, max(merged) + pad)
    tags = version_tags(context)
    releases = {
        str(item.get("tag_name")): item
        for item in _paged(context, f"repos/{repo}/releases?")
        if not item.get("draft")
    }
    times = {name: when for name, (_, when) in tags.items()}
    for name, item in releases.items():
        when = _time(item.get("published_at"))
        if name not in times and VERSION_TAG.fullmatch(name) and when:
            times[name] = when
    changelog = context.show(ref, "CHANGELOG.md") or ""
    numbers = {int(row["number"]) for row in rows}
    commits = {str(row["merge_commit"]): int(row["number"]) for row in rows}
    table = []
    for tag in sorted(
        (name for name, when in times.items() if window[0] <= when < window[1]),
        key=lambda name: (times[name], name),
    ):
        entry, span = release_entry(
            context, tags, tag, releases.get(tag), changelog, commits
        )
        if bounds is None and not numbers & set(
            entry["pull_requests"]["numbers"]
        ):
            continue
        entry["tagged_at"] = times[tag].strftime("%Y-%m-%dT%H:%M:%SZ")
        listed = read_records(entry, releases.get(tag), repo, records)
        if listed is not None:
            shas = {sha for sha, _, _ in span}
            promoted = [row for row in rows if row["merge_commit"] in shas]
            leaves = (
                promoted_leaves(context, repo, rows, promoted)
                if entry["kind"] == "stable"
                else set()
            )
            comparison = compare_records(listed, span, rows, leaves, bounds)
            entry["comparison"] = comparison
            entry["pull_requests"] = {
                "source": "signed-records",
                "numbers": sorted(
                    {
                        number
                        for item in listed
                        if (number := _record_number(item))
                    }
                ),
            }
            if comparison["records_only"] or comparison["report_only"]:
                entry["exceptions"].append("pull-requests-differ")
        table.append(entry)
    return table


RELEASE_COLUMNS = (
    "Tag",
    "Kind",
    "Commit",
    "Tagged (UTC)",
    "Release",
    "CHANGELOG",
    "Security changes",
    "Source",
    "Records",
    "Pull requests",
    "Exceptions",
)


def _release_cells(item: Mapping[str, Any]) -> tuple[object, ...]:
    changelog, records = item["changelog"], item["records"]
    security = item["security_changes"]
    comparison = item["comparison"] or {}
    exceptions = [
        f"{name} (records only: {_numbers(comparison['records_only'])}; "
        f"report only: {_numbers(comparison['report_only'])})"
        if name == "pull-requests-differ"
        else name
        for name in item["exceptions"]
    ]
    return (
        item["tag"],
        item["kind"],
        str(item["commit"])[:12],
        item["tagged_at"],
        item["release_url"],
        f"line {changelog['line']}: {changelog['title']}"
        if changelog
        else None,
        f"{len(security['entries'])} listed"
        if security["state"] == "listed"
        else security["state"],
        item["pull_requests"]["source"],
        f"{records['verification']} sha256:{records['sha256']}"
        if records
        else None,
        _numbers(item["pull_requests"]["numbers"]),
        ", ".join(exceptions) or None,
    )


def _numbers(numbers: Iterable[int]) -> str:
    return ", ".join(f"#{number}" for number in numbers) or "none"


def render_releases(report: Mapping[str, Any]) -> str:
    """Render the release table of the Markdown report (#1630)."""
    releases = report.get("releases") or []
    lines = [
        "",
        "## Releases",
        "",
        f"Releases: {len(releases)}. `signed-records` lists the pull "
        "requests of verified release records; `git-derived` lists the "
        "first-parent pull requests of the tag range instead.",
        "",
        "| " + " | ".join(RELEASE_COLUMNS) + " |",
        "|" + " --- |" * len(RELEASE_COLUMNS),
    ]
    for item in releases:
        cells = _release_cells(item)
        lines.append("| " + " | ".join(_cell(cell) for cell in cells) + " |")
    return "\n".join(lines) + "\n"


def _paths_cell(paths: object) -> object:
    if not isinstance(paths, list):
        return paths
    extra = f" and {len(paths) - 5} more" if len(paths) > 5 else ""
    return ", ".join(paths[:5]) + extra if paths else None


def render_summary(report: Mapping[str, Any]) -> list[str]:
    """Render the exception counts that open the Markdown report."""
    summary = report.get("summary")
    if not isinstance(summary, dict):
        return []
    lines = ["## Summary", ""]
    if summary["exception_rules"] == "unavailable":
        lines += [
            "Exception rules: unavailable at the Git reference, so every "
            "exception is undetermined. Restore "
            "`.csarc/policies/change-levels.json` with 'csarc update'.",
            "",
        ]
    lines += [
        "| Exception | Rule | Pull requests | Undetermined |",
        "| --- | --- | --- | --- |",
    ]
    for key in EXCEPTION_KEYS:
        cells = (
            f"`{key}`",
            summary["rules"].get(key, UNKNOWN),
            summary["exceptions"][key],
            summary["undetermined"][key],
        )
        lines.append("| " + " | ".join(_cell(cell) for cell in cells) + " |")
    kinds = summary["self_merge_without_review_by_authorization"]
    lines += [
        "",
        "Self-merges without independent review, by authorization: "
        f"standing rule {kinds['standing-rule']}, exact-head authorization "
        f"{kinds['exact-head']}, none {kinds['none']}. Self-merged: "
        f"{summary['self_merged']}. Independently reviewed: "
        f"{summary['independently_reviewed']}. Governance-level changes: "
        f"{summary['governance']}. ADR changes: {summary['adr']}. The "
        "report only presents these exceptions; it stops no merge or "
        "release.",
        "",
    ]
    return lines


RULE_CHANGE_COLUMNS = (
    "PR",
    "Level",
    "Governance paths",
    "Proposer",
    "Approver",
    "Independent",
    "Merger",
    "Authorization",
    "Relaxed settings",
)


def render_rule_changes(report: Mapping[str, Any]) -> list[str]:
    """Render the governance-level pull requests and their approvers."""
    if "rule_changes" not in report:
        return []
    lines = ["", "## Rule changes", ""]
    if report["rule_changes"] == "unavailable":
        return [
            *lines,
            "Rule changes: unavailable, because the exception rules are "
            "missing at the Git reference.",
        ]
    if not report["rule_changes"]:
        return [*lines, "No governance-level change in the selection."]
    lines += [
        "| " + " | ".join(RULE_CHANGE_COLUMNS) + " |",
        "|" + " --- |" * len(RULE_CHANGE_COLUMNS),
    ]
    for change in report["rule_changes"]:
        relaxed = change["config_relaxations"]
        cells = (
            f"#{change['number']}",
            change["change_level"],
            _paths_cell(change["governance_paths"]),
            change["proposer"],
            change["approver"],
            change["approver_independent"],
            change["merger"],
            change["authorization"],
            ("; ".join(relaxed) or None)
            if isinstance(relaxed, list)
            else relaxed,
        )
        lines.append("| " + " | ".join(_cell(cell) for cell in cells) + " |")
    return lines


def report_main(args: argparse.Namespace) -> int:
    """Print or write the merged pull request report; exit 2 on errors."""
    try:
        result = merged_report(
            local_context(args.root),
            milestone=args.milestone,
            since=args.since,
            until=args.until,
            ref=args.ref,
        )
    except (EvidenceError, RecordUnavailableError) as error:
        sys.stderr.write(f"ERROR: {error}\n")
        return 2
    texts = {
        "json": json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True)
        + "\n",
        "md": render_markdown(result),
    }
    if args.out_dir is None:
        # message-pattern: allow X1 the report that another program reads
        sys.stdout.write(texts[args.format])
        return 0
    args.out_dir.mkdir(parents=True, exist_ok=True)
    for suffix, text in texts.items():
        (args.out_dir / f"{REPORT_FILE}.{suffix}").write_text(
            text, encoding="utf-8"
        )
    sys.stdout.write(f"OK: Wrote the report to '{args.out_dir}'.\n")
    return 0


def main(arguments: list[str] | None = None) -> int:
    """Audit default-branch merges; exit 1 when a finding blocks."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    audit_parser = commands.add_parser("audit")
    audit_parser.add_argument("--root", type=Path, default=Path.cwd())
    audit_parser.add_argument("--ref", default="HEAD")
    audit_parser.add_argument("--confirm-baseline", metavar="FULL_SHA")
    audit_parser.add_argument(
        "--strict",
        action="store_true",
        help="release path: an untraced merge after the baseline blocks",
    )
    report = commands.add_parser("report", help="list merged pull requests")
    report.add_argument("--root", type=Path, default=Path.cwd())
    report.add_argument("--ref", default="HEAD")
    selection = report.add_mutually_exclusive_group(required=True)
    selection.add_argument("--milestone", type=int, metavar="NUMBER")
    selection.add_argument("--since", metavar="YYYY-MM-DD")
    report.add_argument("--until", metavar="YYYY-MM-DD")
    report.add_argument("--format", choices=("md", "json"), default="md")
    report.add_argument("--out-dir", type=Path)
    args = parser.parse_args(arguments)
    if args.command == "report":
        if args.milestone is not None and args.until:
            parser.error("--until needs --since, not --milestone")
        return report_main(args)
    try:
        result = audit(
            local_context(args.root),
            args.ref,
            args.confirm_baseline,
            strict=args.strict,
        )
    except EvidenceError as error:
        sys.stderr.write(f"ERROR: {error}\n")
        return 2
    # message-pattern: allow X1 JSON result
    sys.stdout.write(json.dumps(result, sort_keys=True) + "\n")
    return 1 if result["blocking"] else 0


if __name__ == "__main__":
    # Issue #1407: stop on native Windows before any Git or GitHub call.
    if sys.platform == "win32":
        raise SystemExit("ERROR: Native Windows: unsupported. Run in WSL2.")
    raise SystemExit(main())
