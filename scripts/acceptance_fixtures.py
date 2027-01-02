#!/usr/bin/env python3
"""Write invented content for an acceptance run (Issue #246).

A test deployment needs something to hide from every role except the highest,
or ``scripts/acceptance_check.py`` proves nothing. This writes, into a new
folder, a small content tree, a roster and one private original. Every name,
address and text is invented.

``content/`` is the content folder of the workspace, ``roster.toml`` the
roster, and ``original-private.txt`` the file that one private card holds; add
it to the store with ``csarc-skypiea store put --level private``.

Exit status: 0 the files were written, 2 the arguments are wrong.
"""

import argparse
import hashlib
import re
import sys
from collections.abc import Sequence
from pathlib import Path

import yaml

from csarc_skypiea.cards import CardRepository, FileRecord, SourceCard, Version

# The highest level of each role, as docs/deployment/login-service.md allows.
CEILINGS = {
    "admins": "secret",
    "developers": "private",
    "testers": "public",
    "users": "public",
}
LEVELS = ("public", "private", "secret")
ADDED = "2027-01-01"
ORIGINAL_NAME = "original-private.txt"
ORIGINAL = b"An invented original for an acceptance run.\n"
_WORKSPACE = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")


def card(level: str) -> SourceCard:
    """Return the invented card of ``level``; the private one has a file."""
    files = []
    if level == "private":
        files = [
            FileRecord(
                "sha256:" + hashlib.sha256(ORIGINAL).hexdigest(),
                len(ORIGINAL),
                "text/plain",
                "https://example.test/invented.txt",
                f"{ADDED}T00:00:00Z",
            )
        ]
    short = f"invented-{level}"
    return SourceCard(
        id=f"w:{short}",
        title=f"Invented {level} source",
        # A downloaded card must hold a file.
        status="downloaded" if files else "candidate",
        classification=level,
        tlp="TLP:GREEN",
        added=ADDED,
        authors=["Ada Example"],
        year=2026,
        identifiers={},
        versions=[
            Version(
                f"v:{short}@published", "published", "published", files=files
            )
        ],
    )


def write(path: Path, text: str) -> None:
    """Write one text file and its folders."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def build(out: Path, workspace: str, members: dict[str, str]) -> None:
    """Write the content, the roster and the original into ``out``."""
    content = out / "content"
    for level in LEVELS:
        CardRepository(content).save(card(level))
        write(
            content / "notes" / f"{level}.md",
            f'---\nclassification: "{level}"\ntlp: "TLP:GREEN"\n---\n'
            f"An invented {level} claim [@w:invented-{level}].\n",
        )
        island = {
            "title": f"Invented {level} island",
            "question": f"What is on the {level} island?",
            "kind": "once",
            "status": "active",
            "created": ADDED,
            "sources": [{"id": f"w:invented-{level}", "topic": "main"}],
            "topics": ["main"],
        }
        write(
            content / "islands" / level / "island.yaml",
            yaml.safe_dump(island, sort_keys=False),
        )
    roster = [
        f'[roles.{role}]\n{workspace} = "{ceiling}"\n'
        for role, ceiling in CEILINGS.items()
    ]
    roster += [
        f'[users."{email}"]\nroles = ["{role}"]\n'
        for role, email in members.items()
    ]
    write(out / "roster.toml", "\n".join(roster))
    (out / ORIGINAL_NAME).write_bytes(ORIGINAL)


def read_members(pairs: Sequence[str]) -> dict[str, str]:
    """Return one address per role; ``ROLE=EMAIL`` replaces the invented one.

    Raises:
        ValueError: A pair is wrong or two roles share an address. No address
            is repeated in the message.
    """
    members = {role: f"{role}@example.test" for role in CEILINGS}
    for pair in pairs:
        role, _, email = pair.partition("=")
        if role not in CEILINGS or not _EMAIL.fullmatch(email):
            raise ValueError(
                "--member is ROLE=EMAIL, with ROLE one of "
                f"{', '.join(CEILINGS)}."
            )
        members[role] = email
    if len({email.lower() for email in members.values()}) != len(members):
        raise ValueError("Each role needs its own address.")
    return members


def main(argv: Sequence[str] | None = None) -> int:
    """Read the arguments and write the files."""
    parser = argparse.ArgumentParser(
        description="Write invented content for an acceptance run."
    )
    parser.add_argument(
        "--out", type=Path, required=True, help="a new or empty folder"
    )
    parser.add_argument(
        "--workspace",
        default="acceptance",
        help="workspace name in the roster (default: %(default)s)",
    )
    parser.add_argument(
        "--member",
        action="append",
        default=[],
        metavar="ROLE=EMAIL",
        help="address of the test account of a role; may be repeated",
    )
    args = parser.parse_args(argv)
    try:
        members = read_members(args.member)
        if not _WORKSPACE.fullmatch(args.workspace):
            raise ValueError("--workspace is lower-case letters, digits, '-'.")
        if args.out.exists() and (
            not args.out.is_dir() or any(args.out.iterdir())
        ):
            raise ValueError("--out must be a new or empty folder.")
    except ValueError as error:
        sys.stderr.write(f"ERROR: {error}\n")
        return 2
    build(args.out, args.workspace, members)
    sys.stdout.write(
        f"OK: wrote {len(LEVELS)} cards, notes and islands, a roster and "
        f"{ORIGINAL_NAME}.\n"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
