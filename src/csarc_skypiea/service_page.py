"""The read-only front end that the login service serves.

The service sends one page and the few files it loads, from a fixed table.
Nothing in a request chooses a file: a path is either one key of the table or
the one 404 answer. The files are the login front end (``gui/login``) and
the helper script and style that it shares with the public demo
(``gui/public``); they are read once from the installed package.

The page runs under a policy that is as strict as the local GUI's and
stricter in one place: scripts come only from this origin, and nothing is
inline, so no hash is needed. The service sets no cookie and the page keeps
nothing (no cookie, no local storage), which the tests check.
"""

from dataclasses import dataclass
from functools import cache
from importlib.resources import files

# Everything that is not named is refused (``default-src 'none'``).
POLICY = "; ".join(
    (
        "default-src 'none'",
        "script-src 'self'",
        "style-src 'self'",
        "img-src 'self'",
        "connect-src 'self'",
        "object-src 'none'",
        "base-uri 'none'",
        "form-action 'none'",
        "frame-ancestors 'none'",
    )
)

HTML = "text/html; charset=utf-8"
SCRIPT = "text/javascript; charset=utf-8"
STYLE = "text/css; charset=utf-8"

# Path asked -> (folder in ``csarc_skypiea/gui``, file name, media type).
PAGES: dict[str, tuple[str, str, str]] = {
    "/": ("login", "index.html", HTML),
    "/index.html": ("login", "index.html", HTML),
    "/static/login.js": ("login", "login.js", SCRIPT),
    "/static/login.css": ("login", "login.css", STYLE),
    "/static/public.js": ("public", "public.js", SCRIPT),
    "/static/public.css": ("public", "public.css", STYLE),
}


@dataclass(frozen=True)
class Page:
    """One file to send.

    Attributes:
        body: The bytes of the file.
        media_type: The ``Content-Type`` to send with it.
    """

    body: bytes
    media_type: str


@cache
def _read(folder: str, name: str, media_type: str) -> Page:
    path = files("csarc_skypiea").joinpath("gui", folder, name)
    return Page(path.read_bytes(), media_type)


def page(path: str) -> Page | None:
    """Return the file for ``path``, or None when the table has no such path."""
    entry = PAGES.get(path)
    return None if entry is None else _read(*entry)
