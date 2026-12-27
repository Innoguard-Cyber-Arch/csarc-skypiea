"""Local state: which version PDFs a server refused.

The refusal of a download is a fact about this machine and this moment,
so it lives in a state file in the user's home folder and not in the
source cards, which are under version control. A lost file is harmless:
the next ``fetch`` writes it again, and ``check`` never reads it.
"""

import hashlib
import json
import os
import tempfile
from collections.abc import Iterable
from pathlib import Path

from csarc_skypiea.cards import FETCH_STATUSES, SourceCard

STATE_DIR = "~/.local/state/csarc-skypiea/blocked"


class BlockedState:
    """The refused versions of one notes repository, as a state file."""

    def __init__(self, path: Path) -> None:
        """Use the state file at ``path``; it need not exist."""
        self.path = path

    @classmethod
    def for_notes(cls, notes: Path) -> BlockedState:
        """Return the state of the notes repository at ``notes``."""
        key = hashlib.sha256(str(notes.resolve()).encode()).hexdigest()[:16]
        return cls(Path(STATE_DIR).expanduser() / f"{key}.json")

    def read(self) -> dict[str, str]:
        """Return the ``version ID -> fetch status`` map; empty if unusable."""
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except OSError, ValueError:
            return {}
        versions = data.get("versions") if isinstance(data, dict) else None
        if not isinstance(versions, dict):
            return {}
        return {
            k: v
            for k, v in versions.items()
            if isinstance(k, str) and v in FETCH_STATUSES
        }

    def apply(self, cards: Iterable[SourceCard]) -> None:
        """Set ``fetch_status`` on the stored refusals of ``cards``."""
        state = self.read()
        if not state:
            return
        for card in cards:
            for version in card.versions:
                status = state.get(version.id)
                if status and not version.files:
                    version.fetch_status = status

    def record(self, card: SourceCard) -> None:
        """Make the state match ``fetch_status`` on the versions of ``card``."""
        state = self.read()
        before = dict(state)
        for version in card.versions:
            if version.fetch_status and not version.files:
                state[version.id] = version.fetch_status
            else:
                state.pop(version.id, None)
        if state != before:
            self._write(state)

    def _write(self, state: dict[str, str]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        text = json.dumps({"schema": 1, "versions": state}, sort_keys=True)
        handle, temporary = tempfile.mkstemp(
            dir=self.path.parent, prefix=".tmp-"
        )
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as out:
                out.write(text + "\n")
            os.replace(temporary, self.path)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise
