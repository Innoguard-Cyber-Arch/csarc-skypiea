"""Read one content file: a regular file of a limited size, as UTF-8 text."""

import io
from pathlib import Path

# The largest card, note or island file that is parsed.
MAX_CONTENT_BYTES = 1024 * 1024


def read_content(path: Path) -> str:
    """Return the text of ``path``.

    Raises:
        OSError: The file cannot be read.
        ValueError: It is not a regular file, is larger than
            ``MAX_CONTENT_BYTES`` or is not UTF-8.
    """
    if not path.is_file():
        raise ValueError("is not a regular file")
    with path.open("rb") as handle:
        data = handle.read(MAX_CONTENT_BYTES + 1)
    if len(data) > MAX_CONTENT_BYTES:
        raise ValueError(f"is larger than {MAX_CONTENT_BYTES} bytes")
    return io.TextIOWrapper(io.BytesIO(data), encoding="utf-8").read()
