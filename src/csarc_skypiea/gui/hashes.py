"""Hashes of the files in the store folder, kept between page loads."""

import threading
from dataclasses import dataclass
from pathlib import Path

from csarc_skypiea.net import MAX_BYTES
from csarc_skypiea.pdf import is_pdf, title_candidates
from csarc_skypiea.store.addressing import hash_chunks, read_chunks


@dataclass
class _Seen:
    """A scanned file, kept by modification time so a refresh is cheap."""

    sha256: str
    size: int
    pdf: bool
    title: str | None


class HashCache:
    """Hashes of scanned files; a changed size or time forces a re-read."""

    def __init__(self) -> None:
        """Start empty."""
        self._seen: dict[tuple[str, int, int], _Seen] = {}
        self._lock = threading.Lock()

    def read(self, path: Path, name: str) -> _Seen:
        """Return the hash, size and title of the file at ``path``."""
        stat = path.stat()
        key = (name, stat.st_mtime_ns, stat.st_size)
        with self._lock:
            seen = self._seen.get(key)
        if seen is not None:
            return seen
        with path.open("rb") as handle:
            digest, size = hash_chunks(read_chunks(handle))
        pdf, title = False, None
        if size <= MAX_BYTES:
            data = path.read_bytes()
            pdf = is_pdf(data)
            titles = title_candidates(data) if pdf else []
            title = titles[0][:200] if titles else None
        seen = _Seen(digest, size, pdf, title)
        with self._lock:
            self._seen[key] = seen
        return seen
