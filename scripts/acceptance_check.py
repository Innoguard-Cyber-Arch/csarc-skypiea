#!/usr/bin/env python3
"""End-to-end acceptance check of a deployed login service (Issue #246).

It asks a running deployment the questions of
``docs/deployment/acceptance.md`` that a program can ask. Every address, token
and file path comes from the environment and none is ever printed: the output
holds only role names, check names and counts. It needs only the standard
library, never follows a redirect and sends only ``GET``.

Exit status: 0 all checks passed, 1 a check failed, 2 the settings are wrong,
3 nothing failed but some checks were skipped (the acceptance is incomplete).
"""

import hashlib
import http.client
import json
import os
import ssl
import sys
import tomllib
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

PREFIX = "CSARC_ACCEPTANCE_"
# Highest first: the order in which a role is picked to see the most.
ROLES = ("admins", "developers", "testers", "users")
LEVELS = ("public", "personal", "private", "secret")
PERSONAL = "personal"
TOKEN_HEADER = "cf-access-token"  # noqa: S105 - a header name
LOOPBACK = ("127.0.0.1", "localhost", "::1")
MISSING = "/api/w/no-such-workspace/card/no-such-card"
REFUSED = (401, 403)
INVENTED = "forged@example.test"
PASS, FAIL, SKIP = "PASS", "FAIL", "SKIP"


class SettingsError(Exception):
    """The environment does not say what is needed."""


@dataclass(frozen=True)
class Answer:
    """One HTTP answer."""

    status: int
    headers: Mapping[str, str]
    cookies: tuple[str, ...]
    body: bytes

    def json(self) -> dict[str, Any]:
        """Return the body as an object; empty when it is not one."""
        try:
            value = json.loads(self.body)
        except ValueError:
            return {}
        return value if isinstance(value, dict) else {}


def check_address(url: str, name: str) -> str:
    """Refuse an address that would send a token in the clear."""
    parts = urlsplit(url)
    secure = parts.scheme == "https"
    local = parts.scheme == "http" and parts.hostname in LOOPBACK
    if not (secure or local) or not parts.hostname:
        raise SettingsError(
            f"{PREFIX}{name} must be an https:// address, or http:// on "
            "loopback."
        )
    if parts.path not in ("", "/") or parts.query or parts.username:
        raise SettingsError(
            f"{PREFIX}{name} must hold a scheme, a host and a port only."
        )
    return url


def get(
    url: str, path: str, headers: Mapping[str, str] | None = None
) -> Answer:
    """Send one GET to ``url`` and return the answer, redirects included."""
    parts = urlsplit(url)
    host = parts.hostname or ""
    if parts.scheme == "https":
        connection: http.client.HTTPConnection = http.client.HTTPSConnection(
            host, parts.port, timeout=30, context=ssl.create_default_context()
        )
    else:
        connection = http.client.HTTPConnection(host, parts.port, timeout=30)
    sent = {"User-Agent": "csarc-acceptance", **(headers or {})}
    try:
        connection.request("GET", path, headers=sent)
        response = connection.getresponse()
        return Answer(
            response.status,
            {k.lower(): v for k, v in response.getheaders()},
            tuple(response.msg.get_all("Set-Cookie") or ()),
            response.read(),
        )
    finally:
        connection.close()


@dataclass
class Settings:
    """What the environment says about the deployment."""

    url: str
    tokens: Mapping[str, str]
    roster: Path | None = None
    direct_url: str = ""
    audit_log: Path | None = None
    service_log: Path | None = None
    expect_stale: str = ""
    rate_requests: int = 0


def read_settings(env: Mapping[str, str]) -> Settings:
    """Build the settings from the ``CSARC_ACCEPTANCE_*`` variables.

    Raises:
        SettingsError: A value is missing or wrong. No value is repeated.
    """

    def value(name: str) -> str:
        return env.get(PREFIX + name, "").strip()

    def path(name: str, *, may_be_new: bool = False) -> Path | None:
        found = value(name)
        # A new deployment has no audit record yet, only the folder for it.
        target = Path(found).parent if may_be_new else Path(found)
        exists = target.is_dir() if may_be_new else target.is_file()
        if found and not exists:
            raise SettingsError(f"{PREFIX}{name} is not a file.")
        return Path(found) if found else None

    if not value("URL"):
        raise SettingsError(f"Set {PREFIX}URL to the deployed address.")
    tokens = {
        role: value(f"TOKEN_{role.upper()}")
        for role in ROLES
        if value(f"TOKEN_{role.upper()}")
    }
    stale = value("EXPECT_STALE").lower()
    if stale not in ("", "true", "false"):
        raise SettingsError(f"{PREFIX}EXPECT_STALE is 'true' or 'false'.")
    rate = value("RATE_REQUESTS") or "0"
    if not rate.isdigit():
        raise SettingsError(f"{PREFIX}RATE_REQUESTS is a number.")
    direct = value("DIRECT_URL")
    return Settings(
        check_address(value("URL"), "URL"),
        tokens,
        path("ROSTER"),
        check_address(direct, "DIRECT_URL") if direct else "",
        path("AUDIT_LOG", may_be_new=True),
        path("SERVICE_LOG"),
        stale,
        int(rate),
    )


@dataclass
class Card:
    """What one role saw of one card."""

    level: str
    title: str
    files: tuple[str, ...]


@dataclass
class Seen:
    """Everything one role saw of one workspace."""

    ceiling: str
    cards: dict[str, Card] = field(default_factory=dict)
    notes: dict[str, str] = field(default_factory=dict)
    islands: dict[str, str] = field(default_factory=dict)
    # Every string value of every answer about this workspace.
    strings: set[str] = field(default_factory=set)
    errors: int = 0


def strings_in(value: object) -> Iterator[str]:
    """Yield every string in a JSON value, keys included."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, inner in value.items():
            yield key
            yield from strings_in(inner)
    elif isinstance(value, list):
        for inner in value:
            yield from strings_in(inner)


def workspace_path(workspace: str, *parts: str) -> str:
    """Return the API path of something in a workspace."""
    safe = [quote(workspace, safe="")]
    safe += [quote(p, safe="/:" if parts[0] == "note" else ":") for p in parts]
    return "/api/w/" + "/".join(safe)


def allowed(level: str, ceiling: str) -> bool:
    """Tell whether ``level`` may be shown under ``ceiling``."""
    if level == PERSONAL or level not in LEVELS or ceiling not in LEVELS:
        return False
    return LEVELS.index(level) <= LEVELS.index(ceiling)


class Run:
    """One run of the checks and what they found."""

    def __init__(self, settings: Settings, out: Callable[[str], None]) -> None:
        """Remember the settings; ``out`` receives one line per result."""
        self.settings = settings
        self.out = out
        self.counts = {PASS: 0, FAIL: 0, SKIP: 0}
        self.me: dict[str, str] = {}
        self.seen: dict[str, dict[str, Seen]] = {}

    def report(self, result: str, name: str, detail: str = "") -> None:
        """Write one result line."""
        self.counts[result] += 1
        self.out(f"{result} {name}" + (f": {detail}" if detail else ""))

    def verdict(self, ok: bool, name: str, detail: str = "") -> None:
        """Report ``PASS`` or ``FAIL``."""
        self.report(PASS if ok else FAIL, name, detail)

    def ask(
        self, role: str, path: str, extra: Mapping[str, str] | None = None
    ) -> Answer:
        """GET ``path`` through the gateway as the account of ``role``."""
        token = self.settings.tokens[role]
        return get(
            self.settings.url, path, {TOKEN_HEADER: token, **(extra or {})}
        )

    # Identity and access.

    def check_anonymous(self) -> None:
        """Without a login nothing answers, not even the front page."""
        for path in ("/", "/api/me", "/api/workspaces", "/health"):
            answer = get(self.settings.url, path)
            self.verdict(
                refused_without_login(self.settings.url, answer),
                f"no-login {path}",
                f"status {answer.status}",
            )

    def check_identity(self) -> None:
        """Each account is known, and under its own role."""
        for role in ROLES:
            if role not in self.settings.tokens:
                self.report(SKIP, f"identity {role}", "no token")
                continue
            answer = self.ask(role, "/api/me")
            body = answer.json()
            ok = answer.status == 200 and body.get("roles") == [role]
            if ok:
                self.me[role] = str(body.get("user", ""))
            self.verdict(ok, f"identity {role}", f"status {answer.status}")

    def check_forged_headers(self) -> None:
        """The gateway drops the identity headers a member sends."""
        lower = [r for r in reversed(ROLES) if r in self.me and r != "admins"]
        if not lower:
            self.report(SKIP, "forged-headers", "no non-admin account")
            return
        role = lower[0]
        forged = {
            "X-CSARC-Role": "admins",
            "X-CSARC-Email": self.me.get("admins", INVENTED),
        }
        answer = self.ask(role, "/api/me", forged)
        own = {"user": self.me[role], "roles": [role]}
        body = answer.json()
        kept = answer.status == 200 and {k: body.get(k) for k in own} == own
        # A refusal passes, but shows that the headers reached the service.
        note = "" if kept else ", check that the gateway drops them"
        self.verdict(
            kept or answer.status in REFUSED,
            "forged-headers",
            f"status {answer.status} as {role}{note}",
        )

    def check_direct(self) -> None:
        """A connection that skips the gateway gets nothing."""
        url = self.settings.direct_url
        if not url:
            self.report(SKIP, "direct", "no direct address (run on the host)")
            return
        health = get(url, "/health")
        self.verdict(health.status == 200, "direct health")
        email = self.me.get("admins", INVENTED)
        cases = {
            "no-headers": {},
            "forged-admin": {
                "X-CSARC-Email": email,
                "X-CSARC-Role": "admins",
            },
            "unknown-role": {"X-CSARC-Email": email, "X-CSARC-Role": "root"},
        }
        for name, headers in cases.items():
            before = self.records(result="refused")
            answer = get(url, "/api/me", headers)
            self.verdict(
                answer.status == 401,
                f"direct {name}",
                f"status {answer.status}",
            )
            self.check_recorded(f"direct {name}", before, result="refused")

    # The audit chain.

    def records(self, **match: str) -> int | None:
        """Count the audit records with these fields; None without a log."""
        log = self.settings.audit_log
        if log is None:
            return None
        if not log.exists():
            return 0
        found = 0
        for line in log.read_text(encoding="utf-8").splitlines():
            record = json.loads(line)
            found += all(record.get(k) == v for k, v in match.items())
        return found

    def check_recorded(
        self, name: str, before: int | None, **match: str
    ) -> None:
        """Report whether the audit chain grew by such a record."""
        after = self.records(**match)
        if before is None or after is None:
            self.report(SKIP, f"audit {name}", "no audit log (run on host)")
        else:
            self.verdict(after > before, f"audit {name}")

    # What each role sees.

    def read(self, role: str, seen: Seen, path: str) -> dict[str, Any]:
        """GET one document of a workspace and remember its strings."""
        answer = self.ask(role, path)
        if answer.status != 200:
            seen.errors += 1
            return {}
        body = answer.json()
        seen.strings.update(strings_in(body))
        return body

    def gather(self, role: str, workspace: str, ceiling: str) -> Seen:
        """Read every list and every item the role is shown."""
        seen = Seen(ceiling)

        def doc(*parts: str) -> dict[str, Any]:
            return self.read(role, seen, workspace_path(workspace, *parts))

        doc("layout")
        for row in doc("cards").get("cards", []):
            card = doc("card", row["id"])
            seen.cards[row["id"]] = Card(
                row["classification"],
                row["title"],
                tuple(
                    f["sha256"].removeprefix("sha256:")
                    for v in card.get("versions", [])
                    for f in v["files"]
                ),
            )
        for row in doc("notes").get("notes", []):
            seen.notes[row["path"]] = row["classification"]
            doc("note", row["path"])
        for row in doc("islands").get("islands", []):
            seen.islands[row["code"]] = row["title"]
            doc("island", row["code"])
        return seen

    def expected(self, role: str) -> dict[str, str] | None:
        """Return the ceilings the roster gives ``role``; None without it."""
        if self.settings.roster is None:
            return None
        with self.settings.roster.open("rb") as handle:
            roles = tomllib.load(handle).get("roles", {})
        return dict(roles.get(role, {}))

    def check_ceilings(self) -> None:
        """Each role gets the configured ceiling and nothing above it."""
        for role in self.me:
            answer = self.ask(role, "/api/workspaces")
            shown = {
                w["name"]: w["ceiling"]
                for w in answer.json().get("workspaces", [])
            }
            want = self.expected(role)
            if want is None:
                self.report(SKIP, f"ceilings {role}", "no roster file")
            else:
                self.verdict(
                    answer.status == 200 and shown == want,
                    f"ceilings {role}",
                    f"{len(shown)} workspace(s), {len(want)} expected",
                )
            self.seen[role] = {
                name: self.gather(role, name, ceiling)
                for name, ceiling in shown.items()
            }
            self.check_levels(role)

    def check_levels(self, role: str) -> None:
        """No card or note that the role is shown is above its ceiling."""
        spaces = self.seen[role].values()
        levels = [
            (level, s.ceiling)
            for s in spaces
            for level in [c.level for c in s.cards.values()]
            + list(s.notes.values())
        ]
        above = sum(1 for level, top in levels if not allowed(level, top))
        errors = sum(s.errors for s in spaces)
        self.verdict(
            not above and not errors,
            f"levels {role}",
            f"{len(levels)} item(s), {above} above, {errors} unreadable",
        )

    # What is hidden.

    def check_hidden(self) -> None:
        """What a higher role sees and this one does not leaves no trace."""
        missing = None
        for role in self.me:
            missing = self.ask(role, MISSING)
            probes, traces = self.hidden_of(role)
            if not probes:
                self.report(
                    SKIP,
                    f"hidden {role}",
                    "no other account sees more, so nothing is proven",
                )
                continue
            open_ = sum(
                1
                for path in probes
                if not same_as_missing(self.ask(role, path), missing)
            )
            self.verdict(
                not open_ and not traces and missing.status == 404,
                f"hidden {role}",
                f"{len(probes)} probe(s), {open_} distinguishable, "
                f"{traces} trace(s)",
            )

    def hidden_of(self, role: str) -> tuple[list[str], int]:
        """Return the paths to probe and the count of leaked values."""
        probes: set[str] = set()
        traces: set[str] = set()
        mine = self.seen.get(role, {})
        for spaces in self.seen.values():
            for name, other in spaces.items():
                own = mine.get(name, Seen(""))
                paths, values = difference(name, other, own)
                probes.update(paths)
                traces.update(values & own.strings)
        return sorted(probes), len(traces)

    # Originals.

    def pick_original(self) -> tuple[str, str, str] | None:
        """Return ``(role, workspace, digest)`` of a non-public original."""
        for role in ROLES:
            for name, seen in self.seen.get(role, {}).items():
                for card in seen.cards.values():
                    if card.level != "public" and card.files:
                        return role, name, card.files[0]
        return None

    def check_original(self) -> None:
        """An original is provided once, recorded and leaks no link."""
        found = self.pick_original()
        if found is None:
            self.report(SKIP, "original", "no account sees a non-public file")
            return
        role, workspace, digest = found
        match = {"item": digest, "result": "served"}
        before = self.records(**match)
        answer = self.ask(role, workspace_path(workspace, "original", digest))
        link = answer.headers.get("location", "")
        if answer.status == 302:
            ok = link.startswith("https://") and (
                answer.headers.get("cache-control") == "no-store"
            )
        else:
            ok = (
                answer.status == 200
                and hashlib.sha256(answer.body).hexdigest() == digest
            )
        self.verdict(ok, "original", f"status {answer.status}")
        self.check_recorded("original", before, **match)
        self.check_leaks(link)

    def check_leaks(self, link: str) -> None:
        """No log holds a signed link."""
        logs = {
            "audit log": self.settings.audit_log,
            "service log": self.settings.service_log,
        }
        for name, path in logs.items():
            if path is None:
                self.report(SKIP, f"no-link {name}", "no file given")
                continue
            if not path.is_file():
                self.report(FAIL, f"no-link {name}", "no such file")
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            leaked = "X-Amz-" in text or bool(link and link in text)
            self.verdict(not leaked, f"no-link {name}")

    # The page, the content and the limits.

    def check_page(self) -> None:
        """The front end keeps its policy and the service sets no cookie."""
        if not self.me:
            self.report(SKIP, "page", "no account")
            return
        role = next(iter(self.me))
        page = self.ask(role, "/")
        self.verdict(
            page.status == 200 and "content-security-policy" in page.headers,
            "page policy",
            f"status {page.status}",
        )
        cookies = [*page.cookies, *self.ask(role, "/api/me").cookies]
        # Cookies that start with CF_ belong to Cloudflare Access.
        own = [c for c in cookies if not c.startswith("CF_")]
        self.verdict(not own, "no-service-cookie", f"{len(own)} cookie(s)")

    def check_stale(self) -> None:
        """The content says whether it is stale, as the drill expects."""
        want = self.settings.expect_stale
        role = next((r for r in ROLES if self.seen.get(r)), None)
        if not want or role is None:
            self.report(SKIP, "stale", "no expected value or no workspace")
            return
        name = next(iter(self.seen[role]))
        body = self.ask(role, workspace_path(name, "cards")).json()
        self.verdict(
            body.get("stale") is (want == "true"), "stale", f"expect {want}"
        )

    def check_rate(self) -> None:
        """Too many requests get 429, and the block is recorded."""
        count = self.settings.rate_requests
        role = next((r for r in reversed(ROLES) if r in self.me), None)
        if not count or role is None:
            self.report(SKIP, "rate-limit", "no request count or no account")
            return
        before = self.records(result="refused")
        for _ in range(count):
            answer = self.ask(role, "/api/me")
            if answer.status == 429:
                break
        self.verdict(
            answer.status == 429 and "retry-after" in answer.headers,
            "rate-limit",
            f"status {answer.status}",
        )
        self.check_recorded("rate-limit", before, result="refused")

    def run(self) -> int:
        """Run every check and return the exit status."""
        # The rate limit goes last: it leaves its account blocked.
        for check in (
            self.check_anonymous,
            self.check_identity,
            self.check_forged_headers,
            self.check_direct,
            self.check_ceilings,
            self.check_hidden,
            self.check_original,
            self.check_page,
            self.check_stale,
            self.check_rate,
        ):
            try:
                check()
            except Exception as error:  # a broken answer is a failed check
                # Only the kind: the message may hold an address or a path.
                name = check.__name__.removeprefix("check_")
                self.report(FAIL, name, type(error).__name__)
        self.out(
            f"{self.counts[PASS]} passed, {self.counts[FAIL]} failed, "
            f"{self.counts[SKIP]} skipped"
        )
        if self.counts[FAIL]:
            return 1
        return 3 if self.counts[SKIP] else 0


def refused_without_login(url: str, answer: Answer) -> bool:
    """Tell whether an answer to an anonymous request gives nothing."""
    if answer.status in REFUSED:
        return True
    if answer.status not in (302, 303, 307):
        return False
    # A redirect counts only when it goes to a login, not to another page.
    target = urlsplit(answer.headers.get("location", ""))
    other = target.hostname not in (None, urlsplit(url).hostname)
    return other or target.path.startswith("/cdn-cgi/access/")


def same_as_missing(answer: Answer, missing: Answer) -> bool:
    """Tell whether a hidden thing answers exactly like a missing one."""
    return answer.status == missing.status and answer.body == missing.body


def difference(
    workspace: str, other: Seen, own: Seen
) -> tuple[Iterable[str], set[str]]:
    """Return what ``other`` was shown and ``own`` was not.

    Returns:
        The paths to probe, and the identifying values that must not appear
        anywhere in the answers to ``own``.
    """
    cards = other.cards.keys() - own.cards.keys()
    notes = other.notes.keys() - own.notes.keys()
    islands = other.islands.keys() - own.islands.keys()
    own_files = {f for c in own.cards.values() for f in c.files}
    files = {f for c in other.cards.values() for f in c.files} - own_files
    paths = [workspace_path(workspace, "card", c) for c in cards]
    paths += [workspace_path(workspace, "note", n) for n in notes]
    paths += [workspace_path(workspace, "island", i) for i in islands]
    paths += [workspace_path(workspace, "original", f) for f in files]
    titles = {other.cards[c].title for c in cards}
    titles |= {other.islands[i] for i in islands}
    titles -= {c.title for c in own.cards.values()} | set(own.islands.values())
    digests = files | {f"sha256:{f}" for f in files}
    # Island codes are short words that other values may equal, so a code is
    # probed but not searched for.
    return paths, set(cards) | set(notes) | titles | digests


def main(env: Mapping[str, str] | None = None) -> int:
    """Run the acceptance check with the settings of the environment."""

    def out(line: str) -> None:
        sys.stdout.write(line + "\n")

    try:
        settings = read_settings(os.environ if env is None else env)
    except SettingsError as error:
        sys.stderr.write(f"ERROR: {error}\n")
        return 2
    return Run(settings, out).run()


if __name__ == "__main__":
    sys.exit(main())
