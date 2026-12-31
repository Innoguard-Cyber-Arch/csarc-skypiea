"""Tests for the original files of the login service (Issue #244).

Threats T8, T9, T11 and T13 of ``docs/threat-models/hosted-service.md``: an
original is asked for by a digest of a file that a visible card holds, the
audit record comes first, a link lives 60 seconds, and no key, bucket,
endpoint or full link shows up where it should not. Every test uses
temporary folders, an in-memory S3 service, invented names and the loopback
address.
"""

import hashlib
import http.client
import re
import threading
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO
from urllib.parse import parse_qs, urlsplit

import pytest
from fake_s3 import Clock, FakeS3
from test_gui import loopback_only
from test_s3 import ENDPOINT, KEYS, make_store
from test_service_view import (
    FRONT,
    LEVELS,
    WORKSPACE,
    Answer,
    make_card,
    roster,
    write,
)

from csarc_skypiea.cards import CardRepository
from csarc_skypiea.service import ServiceServer, ServiceSettings
from csarc_skypiea.service_audit import AuditLog, Entry, iter_records
from csarc_skypiea.service_limits import (
    REASON_DAILY,
    Limiter,
    Limits,
)
from csarc_skypiea.service_original import (
    LINK_SECONDS,
    Stores,
    Stream,
    chunks,
)
from csarc_skypiea.service_policy import Roster
from csarc_skypiea.service_view import Catalog
from csarc_skypiea.store import (
    Classification,
    ContentStore,
    DigestMismatchError,
    LocalBackend,
    StoreUnavailableError,
    blob_key,
)

_ = (loopback_only, roster)

PUBLIC = b"The public original, 1\n" * 40
PRIVATE = b"The private original, 2\n" * 40
SECRET = b"The secret original, 3\n" * 40
ORPHAN = b"A blob that no card holds, 4\n" * 40
SHARED = b"Bytes that two cards hold, 5\n" * 40


def hexdigest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def original_path(data: bytes, workspace: str = "team") -> str:
    return f"/api/w/{workspace}/original/{hexdigest(data)}"


def local_store(root: Path) -> ContentStore:
    return ContentStore(
        "local", LocalBackend(root), Classification(LEVELS), "secret"
    )


def build_cards(root: Path) -> None:
    """Three cards with a file each, and two cards that share bytes."""
    for short, level, data in (
        ("open-2024", "public", PUBLIC),
        ("deep-2022", "private", PRIVATE),
        ("vault-2021", "secret", SECRET),
    ):
        CardRepository(root).save(
            make_card(short, level, "sha256:" + hexdigest(data))
        )
    # A hidden card and a visible card with the same bytes.
    for short, level in (("twin-hidden", "secret"), ("twin-open", "public")):
        CardRepository(root).save(
            make_card(short, level, "sha256:" + hexdigest(SHARED))
        )
    write(
        root,
        "notes/open.md",
        FRONT.format(level="public") + "Fact [@w:open-2024].\n",
    )


def fill(store: ContentStore) -> None:
    for data, level in (
        (PUBLIC, "public"),
        (PRIVATE, "private"),
        (SECRET, "secret"),
        (ORPHAN, "public"),
        (SHARED, "public"),
    ):
        store.put_bytes(data, level=level)


@pytest.fixture
def notes(tmp_path: Path) -> Path:
    root = tmp_path / "notes"
    build_cards(root)
    return root


@pytest.fixture
def store(tmp_path: Path) -> ContentStore:
    made = local_store(tmp_path / "store")
    fill(made)
    return made


@pytest.fixture
def audit(tmp_path: Path) -> AuditLog:
    return AuditLog(tmp_path / "audit.jsonl")


@dataclass
class Running:
    server: ServiceServer

    def get(
        self,
        path: str,
        role: str | None = "users",
        method: str = "GET",
        extra: dict[str, str] | None = None,
    ) -> Answer:
        host, port = self.server.server_address[:2]
        connection = http.client.HTTPConnection(str(host), port, timeout=5)
        try:
            connection.putrequest(method, path)
            if role is not None:
                connection.putheader("X-CSARC-Email", "reader@example.test")
                connection.putheader("X-CSARC-Role", role)
            for name, value in (extra or {}).items():
                connection.putheader(name, value)
            connection.endheaders()
            response = connection.getresponse()
            try:
                body = response.read()
            except http.client.IncompleteRead as error:
                body = error.partial
            headers = {
                k.lower(): v
                for k, v in response.getheaders()
                if k.lower() != "date"
            }
            return Answer(response.status, headers, body)
        finally:
            connection.close()


def serve(
    roster: Roster,
    notes: Path,
    stores: Stores | None,
    audit: AuditLog | None,
    limits: Limits | None = None,
) -> Iterator[Running]:
    limiter = Limiter(limits or Limits(), log=audit)
    server = ServiceServer(
        ServiceSettings("127.0.0.1", 0, "trusted-headers"),
        audit,
        roster,
        Catalog([(WORKSPACE, notes)]),
        limiter,
        None,
        stores,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield Running(server)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.fixture
def running(
    roster: Roster, notes: Path, store: ContentStore, audit: AuditLog
) -> Iterator[Running]:
    yield from serve(roster, notes, Stores(lambda _: [store]), audit)


def records(audit: AuditLog) -> list[tuple[str, str, str, str, str]]:
    if not audit.path.exists():
        return []
    return [
        (r.action, r.item, r.level, r.result, r.reason)
        for r in iter_records(audit.path)
    ]


# AC1: only a 64-digit hex digest; no path.


def test_a_visible_original_is_streamed_whole(
    running: Running, audit: AuditLog
) -> None:
    answer = running.get(original_path(PUBLIC))
    assert answer.status == 200
    assert answer.body == PUBLIC
    assert answer.headers["content-length"] == str(len(PUBLIC))
    assert records(audit) == [
        ("original", hexdigest(PUBLIC), "public", "served", "")
    ]


@pytest.mark.parametrize(
    "tail",
    [
        "ab" * 31,
        "ab" * 33,
        ("AB" * 32),
        "g" * 64,
        "sha256:" + "ab" * 32,
        "../" + "ab" * 32,
        "..%2f" + "ab" * 32,
        "%2e%2e/%2e%2e/etc/passwd",
        "ab" * 32 + "/extra",
        "ab" * 32 + ".pdf",
        "open-2024",
        "w:open-2024",
        "",
    ],
)
def test_anything_but_a_64_digit_digest_is_the_one_404(
    running: Running, tail: str
) -> None:
    missing = running.get("/api/w/team/original/" + "00" * 32)
    odd = running.get("/api/w/team/original/" + tail)
    assert odd.status == 404
    assert (odd.status, odd.headers, odd.body) == (
        missing.status,
        missing.headers,
        missing.body,
    )


def test_a_query_changes_nothing(running: Running, audit: AuditLog) -> None:
    other = hexdigest(PRIVATE)
    answer = running.get(original_path(PUBLIC) + f"?file={other}&path=/etc")
    assert answer.body == PUBLIC
    assert [r[1] for r in records(audit)] == [hexdigest(PUBLIC)]


# R2: a hidden, missing or orphan digest looks alike.


def test_hidden_missing_and_orphan_digests_answer_alike(
    running: Running, audit: AuditLog
) -> None:
    missing = running.get("/api/w/team/original/" + "00" * 32)
    for data in (PRIVATE, SECRET, ORPHAN):
        answer = running.get(original_path(data))
        assert (answer.status, answer.headers, answer.body) == (
            missing.status,
            missing.headers,
            missing.body,
        )
    assert records(audit) == []


def test_a_workspace_without_a_grant_is_as_unknown_as_a_missing_one(
    running: Running,
) -> None:
    unknown = running.get(original_path(PUBLIC, "nowhere"))
    no_grant = running.get(original_path(PUBLIC, "other"))
    assert unknown.status == no_grant.status == 404
    assert unknown.body == no_grant.body


def test_the_ceiling_decides_which_original_a_role_may_take(
    running: Running,
) -> None:
    assert running.get(original_path(PRIVATE), "testers").status == 404
    assert running.get(original_path(PRIVATE), "developers").body == PRIVATE
    assert running.get(original_path(SECRET), "developers").status == 404
    assert running.get(original_path(SECRET), "admins").body == SECRET


def test_an_orphan_blob_is_not_served_to_anyone(running: Running) -> None:
    for role in ("users", "developers", "admins"):
        assert running.get(original_path(ORPHAN), role).status == 404


def test_the_same_bytes_in_a_hidden_card_are_served_through_the_visible_one(
    running: Running, audit: AuditLog
) -> None:
    answer = running.get(original_path(SHARED), "users")
    assert answer.body == SHARED
    assert records(audit)[0][2] == "public"


def test_a_request_without_identity_gets_nothing(running: Running) -> None:
    assert running.get(original_path(PUBLIC), None).status == 401


def test_head_says_the_same_for_a_visible_and_a_hidden_original(
    running: Running, audit: AuditLog
) -> None:
    seen = running.get(original_path(PUBLIC), method="HEAD")
    hidden = running.get(original_path(SECRET), method="HEAD")
    assert (seen.status, seen.headers, seen.body) == (
        hidden.status,
        hidden.headers,
        hidden.body,
    )
    assert seen.status == 405
    assert records(audit) == []


# AC2, R3: the record first; no record, no original.


class SpyLog(AuditLog):
    def __init__(self, path: Path, events: list[str]) -> None:
        super().__init__(path)
        self.events = events

    def record(self, entry: Entry):  # noqa: ANN201
        self.events.append("audit")
        return super().record(entry)


class SpyStore(ContentStore):
    """Notes when its blob is opened or a link is made."""

    events: list[str]
    checking = False

    def verify(self, digest: str) -> int:
        self.checking = True
        try:
            return super().verify(digest)
        finally:
            self.checking = False

    def open(self, digest: str) -> BinaryIO:
        # The check before the record reads the blob too; that is not a send.
        if not self.checking:
            self.events.append("open")
        return super().open(digest)

    def link(self, digest: str, expires: int) -> str:
        self.events.append("link")
        return super().link(digest, expires)


def spy_store(base: ContentStore, events: list[str]) -> SpyStore:
    spy = SpyStore(base.name, base.backend, base.classification, base.max_level)
    spy.events = events
    return spy


def test_the_audit_record_comes_before_the_first_byte(
    roster: Roster, notes: Path, store: ContentStore, tmp_path: Path
) -> None:
    events: list[str] = []
    log = SpyLog(tmp_path / "spy.jsonl", events)
    spy = spy_store(store, events)
    for running in serve(roster, notes, Stores(lambda _: [spy]), log):
        assert running.get(original_path(PUBLIC)).body == PUBLIC
    assert "open" in events
    assert events.index("audit") < events.index("open")


def test_an_unwritable_audit_provides_nothing(
    roster: Roster, notes: Path, store: ContentStore, tmp_path: Path
) -> None:
    # A folder where the audit file should be: nothing can be appended.
    broken = tmp_path / "broken.jsonl"
    broken.mkdir()
    events: list[str] = []
    spy = spy_store(store, events)
    for running in serve(
        roster, notes, Stores(lambda _: [spy]), AuditLog(broken)
    ):
        answer = running.get(original_path(PUBLIC))
    assert answer.status == 503
    assert PUBLIC[:20] not in answer.body
    assert "open" not in events
    assert "location" not in answer.headers


def make_linking(
    tmp_path: Path, events: list[str]
) -> tuple[SpyStore, FakeS3, Clock]:
    clock = Clock()
    fake = FakeS3(KEYS, clock=clock)
    base, _ = make_store(fake, clock)
    for data, level in (
        (PUBLIC, "public"),
        (PRIVATE, "personal"),
        (SHARED, "public"),
    ):
        base.put_bytes(data, level=level)
    return spy_store(base, events), fake, clock


def test_an_unwritable_audit_makes_no_link(
    roster: Roster, notes: Path, tmp_path: Path
) -> None:
    events: list[str] = []
    spy, _, _ = make_linking(tmp_path, events)
    broken = tmp_path / "broken.jsonl"
    broken.mkdir()
    for running in serve(
        roster, notes, Stores(lambda _: [spy]), AuditLog(broken)
    ):
        answer = running.get(original_path(PUBLIC))
    assert answer.status == 503
    assert "link" not in events
    assert "location" not in answer.headers


# AC3: a store with links gives a 60 second link to one object.


def test_a_store_with_links_sends_the_member_to_a_60_second_link(
    roster: Roster, notes: Path, tmp_path: Path
) -> None:
    events: list[str] = []
    log = SpyLog(tmp_path / "audit.jsonl", events)
    spy, fake, clock = make_linking(tmp_path, events)
    for running in serve(roster, notes, Stores(lambda _: [spy]), log):
        answer = running.get(original_path(PUBLIC))
    assert answer.status == 302
    assert answer.body == b""
    assert events.index("audit") < events.index("link")
    link = answer.headers["location"]
    query = parse_qs(urlsplit(link).query)
    assert int(query["X-Amz-Expires"][0]) == LINK_SECONDS <= 60
    assert fake.send("GET", link, {}).body.read() == PUBLIC
    # Another object, another method and a later time are all refused.
    other_key = blob_key(hexdigest(PRIVATE))
    swapped = link.replace(blob_key(hexdigest(PUBLIC)), other_key)
    assert fake.send("GET", swapped, {}).status == 403
    assert fake.send("PUT", link, {}, None).status == 403
    clock.advance(LINK_SECONDS + 1)
    assert fake.send("GET", link, {}).status == 403
    assert records(log) == [
        ("original", hexdigest(PUBLIC), "public", "served", "")
    ]


def test_a_link_answer_is_not_kept_or_shown_elsewhere(
    roster: Roster, notes: Path, tmp_path: Path
) -> None:
    spy, _, _ = make_linking(tmp_path, [])
    log = AuditLog(tmp_path / "audit.jsonl")
    for running in serve(roster, notes, Stores(lambda _: [spy]), log):
        answer = running.get(original_path(PUBLIC))
    assert answer.headers["cache-control"] == "no-store"
    assert answer.headers["referrer-policy"] == "no-referrer"
    assert answer.headers["content-length"] == "0"
    text = log.path.read_text()
    assert "X-Amz" not in text
    assert "example-bucket" not in text


# AC4: the service streams and checks; the limits hold.


def test_a_streamed_original_is_not_cached_and_not_run(
    running: Running,
) -> None:
    headers = running.get(original_path(PUBLIC)).headers
    assert headers["cache-control"] == "no-store"
    assert headers["content-type"] == "application/octet-stream"
    assert headers["x-content-type-options"] == "nosniff"
    assert headers["content-disposition"].startswith("attachment")
    assert "sandbox" in headers["content-security-policy"]


def test_a_range_request_still_gets_the_whole_original_within_limits(
    running: Running,
) -> None:
    answer = running.get(original_path(PUBLIC), extra={"Range": "bytes=0-9"})
    assert answer.status == 200
    assert answer.body == PUBLIC


def tamper(store: ContentStore, data: bytes) -> None:
    assert isinstance(store.backend, LocalBackend)
    path = store.backend.path(blob_key(hexdigest(data)))
    path.chmod(0o600)
    path.write_bytes(b"X" * len(data))


def test_a_damaged_blob_is_refused_before_it_is_recorded(
    running: Running, audit: AuditLog, store: ContentStore
) -> None:
    tamper(store, PUBLIC)
    missing = running.get("/api/w/team/original/" + "00" * 32)
    answer = running.get(original_path(PUBLIC))
    assert (answer.status, answer.body) == (missing.status, missing.body)
    assert records(audit) == []


class BlindStore(ContentStore):
    """Says the blob is fine, as if it changed after the check."""

    def verify(self, digest: str) -> int:
        return len(PUBLIC)


def test_a_blob_that_changes_after_the_check_is_cut_and_recorded(
    roster: Roster, notes: Path, store: ContentStore, audit: AuditLog
) -> None:
    blind = BlindStore(
        store.name, store.backend, store.classification, store.max_level
    )
    tamper(store, PUBLIC)
    for running in serve(roster, notes, Stores(lambda _: [blind]), audit):
        running.get(original_path(PUBLIC))
    assert [r[3:] for r in records(audit)] == [
        ("served", ""),
        ("refused", "digest-changed"),
    ]


def test_chunks_check_the_digest_after_the_last_piece(
    store: ContentStore,
) -> None:
    digest = hexdigest(PUBLIC)
    good = list(chunks(Stream(store, digest, len(PUBLIC))))
    assert b"".join(good) == PUBLIC
    tamper(store, PUBLIC)
    seen: list[bytes] = []
    with pytest.raises(DigestMismatchError):
        for piece in chunks(Stream(store, digest, len(PUBLIC))):
            seen.append(piece)
    assert b"".join(seen) != PUBLIC


def test_an_original_over_the_size_limit_is_refused_before_the_record(
    roster: Roster, notes: Path, store: ContentStore, audit: AuditLog
) -> None:
    for running in serve(
        roster,
        notes,
        Stores(lambda _: [store]),
        audit,
        Limits(max_bytes=len(PUBLIC) - 1),
    ):
        answer = running.get(original_path(PUBLIC))
    assert answer.status == 413
    assert PUBLIC[:20] not in answer.body
    assert records(audit) == []


class SmallStore(ContentStore):
    """Reports a size below the real one, as if the blob grew."""

    def verify(self, digest: str) -> int:
        return 1


def test_sending_stops_when_the_blob_is_bigger_than_the_limit(
    roster: Roster, notes: Path, store: ContentStore, audit: AuditLog
) -> None:
    small = SmallStore(
        store.name, store.backend, store.classification, store.max_level
    )
    for running in serve(
        roster,
        notes,
        Stores(lambda _: [small]),
        audit,
        Limits(max_bytes=100),
    ):
        answer = running.get(original_path(PUBLIC))
    assert len(answer.body) < len(PUBLIC)
    assert [r[3] for r in records(audit)] == ["served", "refused"]
    assert records(audit)[1][4] == "too-large"


def test_the_daily_allowance_counts_originals_and_gives_a_retry_time(
    roster: Roster, notes: Path, store: ContentStore, audit: AuditLog
) -> None:
    for running in serve(
        roster,
        notes,
        Stores(lambda _: [store]),
        audit,
        Limits(original_daily=2),
    ):
        assert running.get(original_path(PUBLIC)).status == 200
        assert running.get(original_path(PUBLIC)).status == 200
        third = running.get(original_path(PUBLIC))
        # A read is not an original: lists still answer.
        assert running.get("/api/w/team/cards").status == 200
    assert third.status == 429
    assert int(third.headers["retry-after"]) > 0
    assert records(audit)[-1][3:] == ("refused", REASON_DAILY)


def test_the_place_is_given_back_after_every_original(
    roster: Roster, notes: Path, store: ContentStore, audit: AuditLog
) -> None:
    for running in serve(
        roster,
        notes,
        Stores(lambda _: [store]),
        audit,
        Limits(user_concurrent=1, user_per_minute=6000),
    ):
        for _ in range(4):
            assert running.get(original_path(PUBLIC)).status == 200
            assert running.get(original_path(SECRET), "admins").status == 200


# Stores that fail, or are missing.


def test_no_store_means_the_original_cannot_be_provided(
    roster: Roster, notes: Path, audit: AuditLog
) -> None:
    for running in serve(roster, notes, None, audit):
        visible = running.get(original_path(PUBLIC))
        hidden = running.get(original_path(SECRET))
    assert visible.status == 503
    assert hidden.status == 404
    assert records(audit) == []


def test_a_store_that_cannot_be_opened_answers_503_and_names_nothing(
    roster: Roster, notes: Path, audit: AuditLog
) -> None:
    def broken(_: str) -> list[ContentStore]:
        raise StoreUnavailableError(
            "Store 'remote' is not available: secret 'keychain:item'."
        )

    for running in serve(roster, notes, Stores(broken), audit):
        answer = running.get(original_path(PUBLIC))
    assert answer.status == 503
    assert b"remote" not in answer.body
    assert b"keychain" not in answer.body
    assert records(audit) == []


def test_a_blob_that_no_store_has_is_the_one_404(
    roster: Roster, notes: Path, tmp_path: Path, audit: AuditLog
) -> None:
    empty = local_store(tmp_path / "empty")
    for running in serve(roster, notes, Stores(lambda _: [empty]), audit):
        answer = running.get(original_path(PUBLIC))
        missing = running.get("/api/w/team/original/" + "00" * 32)
    assert (answer.status, answer.body) == (missing.status, missing.body)
    assert records(audit) == []


def test_the_second_store_is_asked_when_the_first_has_no_blob(
    roster: Roster,
    notes: Path,
    store: ContentStore,
    tmp_path: Path,
    audit: AuditLog,
) -> None:
    empty = local_store(tmp_path / "empty")
    for running in serve(
        roster, notes, Stores(lambda _: [empty, store]), audit
    ):
        assert running.get(original_path(PUBLIC)).body == PUBLIC


# AC5, AC6, R1: nothing that must stay secret shows up.

SECRETS = (
    KEYS.access_key_id,
    KEYS.secret_access_key,
    "example-bucket",
    "s3.example.invalid",
    "X-Amz-Signature",
    "X-Amz-Credential",
)


PUBLIC_PATH = original_path(PUBLIC)


def test_no_key_bucket_endpoint_or_link_is_in_any_answer_or_log(
    roster: Roster,
    notes: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    local = local_store(tmp_path / "store")
    fill(local)
    link, _, _ = make_linking(tmp_path, [])

    def dead(_: str) -> list[ContentStore]:
        raise StoreUnavailableError(
            f"Store 'remote' at {ENDPOINT}: bucket example-bucket refused "
            f"{KEYS.access_key_id}:{KEYS.secret_access_key}."
        )

    broken = tmp_path / "broken.jsonl"
    broken.mkdir()
    cases = [
        (
            Stores(lambda _: [local]),
            AuditLog(tmp_path / "a1.jsonl"),
            PUBLIC_PATH,
        ),
        (
            Stores(lambda _: [link]),
            AuditLog(tmp_path / "a2.jsonl"),
            PUBLIC_PATH,
        ),
        (
            Stores(lambda _: [local]),
            AuditLog(tmp_path / "a3.jsonl"),
            original_path(SECRET),
        ),
        (Stores(dead), AuditLog(tmp_path / "a4.jsonl"), PUBLIC_PATH),
        (Stores(lambda _: [link]), AuditLog(broken), PUBLIC_PATH),
        (None, AuditLog(tmp_path / "a5.jsonl"), PUBLIC_PATH),
    ]
    for stores, log, path in cases:
        for running in serve(roster, notes, stores, log):
            capsys.readouterr()
            answer = running.get(path)
            logged = capsys.readouterr().err
        shown = "".join(f"{k}: {v}\n" for k, v in answer.headers.items())
        # The one place a link may be is the Location of a redirect.
        shown = re.sub(r"(?m)^location: .*\n", "", shown)
        text = shown + answer.body.decode("latin-1") + logged
        if log.path.is_file():
            text += log.path.read_text()
        for secret in SECRETS:
            assert secret not in text, (path, secret)
        assert str(tmp_path) not in text
        assert all(
            re.fullmatch(r"[A-Z]+ /\S* \d{3}|refused (?:\d{3}|-)", line)
            for line in logged.splitlines()
        )
