#!/usr/bin/env python3
"""Check that the deployed demo opens nothing without a login (Issue #217).

Run it after every apply (``docs/adr/publish-the-public-demo.md``, decision
10). It asks for the front page and every ``data/`` file without any
credential. The address comes from ``CSARC_DEMO_URL`` and the file names from
the export folder in ``CSARC_DEMO_EXPORT``; neither is printed. It needs only
the standard library, sends only ``GET`` and never follows a redirect.

Exit status: 0 everything is closed, 1 something is open or did not answer,
2 the settings are wrong.
"""

import http.client
import os
import ssl
import sys
from collections.abc import Mapping
from pathlib import Path
from urllib.parse import quote, urlsplit

REFUSED = (401, 403)
REDIRECTS = (302, 303, 307)
LOGIN_PATH = "/cdn-cgi/access/"


def is_closed(host: str, status: int, location: str) -> bool:
    """Tell whether an answer to an anonymous request gives nothing.

    A redirect counts only when it goes to a login: another host, or the
    login path of Cloudflare Access.
    """
    if status in REFUSED:
        return True
    target = urlsplit(location)
    login = target.hostname not in (None, host) or target.path.startswith(
        LOGIN_PATH
    )
    return status in REDIRECTS and login


def ask(url: str, path: str) -> tuple[int, str]:
    """Send one anonymous GET; return the status and the ``Location``."""
    parts = urlsplit(url)
    connection = http.client.HTTPSConnection(
        parts.hostname or "",
        parts.port,
        timeout=30,
        context=ssl.create_default_context(),
    )
    try:
        connection.request(
            "GET", path, headers={"User-Agent": "csarc-acceptance"}
        )
        response = connection.getresponse()
        response.read()
        return response.status, response.getheader("Location", "")
    finally:
        connection.close()


def paths_of(export: Path) -> list[str]:
    """Return the front page and the path of every ``data/`` file."""
    files = sorted(p for p in (export / "data").rglob("*") if p.is_file())
    if not files:
        return []
    return ["/"] + [
        "/" + quote(p.relative_to(export).as_posix()) for p in files
    ]


def main(env: Mapping[str, str] | None = None) -> int:
    """Check the deployment that the environment names."""
    env = os.environ if env is None else env
    url = env.get("CSARC_DEMO_URL", "").strip()
    export = env.get("CSARC_DEMO_EXPORT", "").strip()
    if urlsplit(url).scheme != "https" or not urlsplit(url).hostname:
        sys.stderr.write("ERROR: Set CSARC_DEMO_URL to an https:// address.\n")
        return 2
    paths = paths_of(Path(export)) if export else []
    if not paths:
        sys.stderr.write(
            "ERROR: Set CSARC_DEMO_EXPORT to the folder that 'demo preview' "
            "wrote; it has no data/ files.\n"
        )
        return 2
    host = urlsplit(url).hostname or ""
    open_ = unanswered = 0
    for path in paths:
        try:
            closed = is_closed(host, *ask(url, path))
        except OSError, http.client.HTTPException:
            unanswered += 1
            continue
        open_ += not closed
    result = "FAIL" if open_ or unanswered else "PASS"
    sys.stdout.write(
        f"{result} demo login: {len(paths)} path(s), {open_} open, "
        f"{unanswered} without an answer\n"
    )
    return 1 if open_ or unanswered else 0


if __name__ == "__main__":
    sys.exit(main())
