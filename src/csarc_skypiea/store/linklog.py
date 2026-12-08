"""A local record of each short-lived link: which blob went to whom.

``store link`` appends one JSON line per link. A line holds the time, the
blob digest, the expiry, and the recipient that the user gives. It never
holds the URL, its signature, or a credential, so a leaked record cannot
open a blob.
"""

import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

DEFAULT_LINK_LOG = "~/.local/state/csarc-skypiea/links.jsonl"


def default_link_log() -> Path:
    """Return the path of the link record in the user's home folder."""
    return Path(DEFAULT_LINK_LOG).expanduser()


def _timestamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def record_link(
    path: Path,
    *,
    workspace: str,
    store: str,
    address: str,
    expires: int,
    to: str | None,
    now: datetime | None = None,
) -> dict[str, object]:
    """Append one link to the record at ``path`` and return the entry.

    The file is created with owner-only permissions.
    """
    issued = (now or datetime.now(UTC)).replace(microsecond=0)
    entry: dict[str, object] = {
        "issued": _timestamp(issued),
        "expires": _timestamp(issued + timedelta(seconds=expires)),
        "expires_seconds": expires,
        "workspace": workspace,
        "store": store,
        "sha256": address,
        "to": to,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(handle, "a", encoding="utf-8") as out:
        out.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return entry
