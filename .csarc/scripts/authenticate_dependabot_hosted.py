"""Hosted-only command line of `authenticate_dependabot_head.py` (#1177)."""

from __future__ import annotations

import argparse
import importlib
import json
import sys
from pathlib import Path
from typing import Any

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    library = importlib.import_module("authenticate_dependabot_head")
else:
    library = importlib.import_module(
        f"{__package__}.authenticate_dependabot_head"
    )

authenticated_dependabot_head = library.authenticated_dependabot_head
dependabot_sync_eligibility = library.dependabot_sync_eligibility
sync_child_candidate_from_base = library.sync_child_candidate_from_base
validated_dependabot_snapshot = library.validated_dependabot_snapshot


def _load_json(path: str) -> dict[str, Any]:
    with open(path, encoding="utf-8") as handle:
        value = json.load(handle)
    if not isinstance(value, dict):
        raise ValueError(
            f"{path} is invalid: not a JSON object. Re-run the workflow."
        )
    return value


def main(argv: list[str] | None = None) -> int:
    """Print the eligibility reason and write the GitHub Actions output."""
    arguments = sys.argv[1:] if argv is None else argv
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-repo", required=True)
    parser.add_argument("--expected-base-sha", required=True)
    documents = (
        "pull_request",
        "commit",
        "comparison",
        "parent_commit",
        "grandparent_commit",
        "grandparent_comparison",
    )
    for document in documents:
        flag = document.replace("_", "-")
        parser.add_argument(f"--{flag}-json", required=True)
    parser.add_argument(
        "--github-output",
        required=True,
        help="Append eligible=true|false to this file ($GITHUB_OUTPUT).",
    )
    args = parser.parse_args(arguments)
    sync_eligible = False
    sync_child_candidate = False
    sync_sha = ""
    dependabot_sha = ""
    try:
        (
            pull_request,
            commit,
            comparison,
            parent_commit,
            grandparent_commit,
            grandparent_comparison,
        ) = [_load_json(getattr(args, f"{name}_json")) for name in documents]
    except (OSError, ValueError, json.JSONDecodeError) as error:
        parser.error(str(error))
    snapshot_valid, _, base_sha, head_ref, head_sha = (
        validated_dependabot_snapshot(pull_request, args.base_repo)
    )
    eligible, reason = authenticated_dependabot_head(
        pull_request, commit, args.base_repo, args.expected_base_sha
    )
    if eligible:
        sync_eligible, sync_reason = dependabot_sync_eligibility(
            pull_request,
            commit,
            comparison,
            args.base_repo,
            args.expected_base_sha,
        )
        reason = f"{reason}; {sync_reason}"
    else:
        (
            sync_child_candidate,
            child_reason,
            sync_sha,
            dependabot_sha,
        ) = sync_child_candidate_from_base(
            pull_request,
            commit,
            parent_commit,
            grandparent_commit,
            grandparent_comparison,
            args.base_repo,
            args.expected_base_sha,
        )
        reason = f"{reason}; {child_reason}"
    # message-pattern: allow X1 reason that the step output repeats
    sys.stderr.write(reason + "\n")
    outputs = {
        "snapshot_valid": snapshot_valid,
        "eligible": eligible,
        "sync_eligible": sync_eligible,
        "base_sha": base_sha,
        "head_ref": head_ref,
        "head_sha": head_sha,
        "sync_child_candidate": sync_child_candidate,
        "sync_sha": sync_sha,
        "dependabot_sha": dependabot_sha,
    }
    with open(args.github_output, "a", encoding="utf-8") as handle:
        for name, value in outputs.items():
            if isinstance(value, bool):
                value = "true" if value else "false"
            handle.write(f"{name}={value}\n")
    return 0
