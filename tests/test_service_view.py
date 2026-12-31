"""Tests for the filtered read endpoints of the login service (Issue #243).

Threats T5, T6 and T7 of ``docs/threat-models/hosted-service.md``: every
answer is made from what ``visible`` allows, hidden and missing look alike,
and nothing in an answer names or counts what is hidden. Every test uses
temporary folders, invented names and the loopback address.
"""

import http.client
import json
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
import yaml
from test_gui import loopback_only

from csarc_skypiea import service_view
from csarc_skypiea.cards import CardRepository, FileRecord, SourceCard, Version
from csarc_skypiea.config import Workspace
from csarc_skypiea.service import ServiceServer, ServiceSettings
from csarc_skypiea.service_audit import AuditLog
from csarc_skypiea.service_limits import Limiter, Limits
from csarc_skypiea.service_policy import FileRoster, Roster, User
from csarc_skypiea.service_view import (
    ROUTES,
    Catalog,
    CatalogError,
    Loaded,
    find,
    layout_view,
    load,
)

_ = loopback_only

LEVELS = ("public", "personal", "private", "secret")
WORKSPACE = Workspace("team", LEVELS)
OTHER = Workspace("other", LEVELS)
ROSTER_TEXT = (
    '[roles.users]\nteam = "public"\n'
    '[roles.testers]\nteam = "personal"\n'
    '[roles.developers]\nteam = "private"\n'
    '[roles.admins]\nteam = "secret"\n'
)
HIDDEN_DIGEST = "sha256:" + "ab" * 32
FRONT = '---\nclassification: "{level}"\ntlp: "TLP:GREEN"\n---\n'


def make_card(short: str, level: str, digest: str | None = None) -> SourceCard:
    files = []
    if digest:
        files = [
            FileRecord(
                digest,
                10,
                "application/pdf",
                "scan:private-folder/x.pdf",
                "2026-12-07T00:00:00Z",
            )
        ]
    return SourceCard(
        id=f"w:{short}",
        title=f"Title of {short}",
        status="downloaded",
        classification=level,
        tlp="TLP:GREEN",
        added="2026-12-07",
        authors=["Ada Example"],
        year=2024,
        identifiers={"doi": f"10.5555/{short}"},
        versions=[
            Version(
                f"v:{short}@published", "published", "published", files=files
            )
        ],
    )


def write(root: Path, relative: str, text: str) -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def write_island(
    root: Path, code: str, sources: list[str], **extra: object
) -> None:
    data = {
        "title": f"Island {code}",
        "question": f"What is {code}?",
        "kind": "once",
        "status": "active",
        "created": "2026-12-01",
        "sources": [{"id": s, "topic": "main"} for s in sources],
        "topics": ["main"],
    } | extra
    write(root, f"islands/{code}/island.yaml", yaml.safe_dump(data))


def build_content(root: Path, *, with_hidden: bool) -> None:
    """Write the world; without the hidden part, only what a reader sees."""
    cards = [
        make_card("open-2024", "public"),
        make_card("mid-2023", "personal"),
    ]
    if with_hidden:
        cards += [
            make_card("deep-2022", "private", HIDDEN_DIGEST),
            make_card("vault-2021", "secret"),
        ]
    for card in cards:
        CardRepository(root).save(card)
    write(
        root,
        "notes/open.md",
        FRONT.format(level="public") + "Fact [@w:open-2024].\n",
    )
    write(
        root,
        "notes/mid.md",
        FRONT.format(level="personal") + "Fact [@w:mid-2023].\n",
    )
    write_island(root, "pub", ["w:open-2024"])
    write_island(root, "mid", ["w:open-2024", "w:mid-2023"])
    if with_hidden:
        # Labels itself public but cites a private card: its level is private.
        write(
            root,
            "notes/low.md",
            FRONT.format(level="public") + "Claim [@w:deep-2022].\n",
        )
        write(
            root,
            "notes/vault.md",
            FRONT.format(level="secret") + "Claim [@w:open-2024].\n",
        )
        write_island(root, "deep", ["w:open-2024", "w:deep-2022"])
        write_island(root, "vault", ["w:vault-2021"])


@pytest.fixture
def notes(tmp_path: Path) -> Path:
    root = tmp_path / "notes"
    build_content(root, with_hidden=True)
    return root


@pytest.fixture
def roster(tmp_path: Path) -> Roster:
    path = tmp_path / "roles.toml"
    path.write_text(ROSTER_TEXT)
    return Roster(FileRoster(path), {"team": LEVELS, "other": LEVELS})


@dataclass
class Answer:
    status: int
    headers: dict[str, str]
    body: bytes

    @property
    def json(self) -> dict[str, Any]:
        return json.loads(self.body)


class Running:
    def __init__(self, server: ServiceServer) -> None:
        self.server = server

    def get(
        self,
        path: str,
        role: str | None = "users",
        email: str = "reader@example.test",
        method: str = "GET",
    ) -> Answer:
        host, port = self.server.server_address[:2]
        connection = http.client.HTTPConnection(str(host), port, timeout=5)
        try:
            connection.putrequest(method, path)
            if role is not None:
                connection.putheader("X-CSARC-Email", email)
                connection.putheader("X-CSARC-Role", role)
            connection.endheaders()
            response = connection.getresponse()
            body = response.read()
            headers = {
                k.lower(): v
                for k, v in response.getheaders()
                if k.lower() != "date"
            }
            return Answer(response.status, headers, body)
        finally:
            connection.close()


def start(
    roster: Roster,
    catalog: Catalog,
    *,
    limiter: Limiter | None = None,
    stale: Callable[[], bool] | None = None,
    audit: AuditLog | None = None,
) -> Iterator[Running]:
    server = ServiceServer(
        ServiceSettings("127.0.0.1", 0, "trusted-headers"),
        audit,
        roster,
        catalog,
        limiter,
        stale,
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
def running(roster: Roster, notes: Path) -> Iterator[Running]:
    yield from start(roster, Catalog([(WORKSPACE, notes)]))


HIDDEN_WORDS = (
    "deep-2022",
    "vault-2021",
    "Title of deep",
    "Title of vault",
    "notes/low.md",
    "notes/vault.md",
    "Island deep",
    "Island vault",
    "What is deep",
    "What is vault",
    HIDDEN_DIGEST,
    "private-folder",
)
READER_PATHS = [
    "/api/workspaces",
    "/api/w/team/layout",
    "/api/w/team/cards",
    "/api/w/team/card/w:open-2024",
    "/api/w/team/card/w:mid-2023",
    "/api/w/team/notes",
    "/api/w/team/note/notes/open.md",
    "/api/w/team/islands",
    "/api/w/team/island/pub",
]


# What each role sees.


def test_a_reader_sees_only_what_the_ceiling_allows(running: Running) -> None:
    cards = running.get("/api/w/team/cards", "users").json["cards"]
    assert [c["id"] for c in cards] == ["w:open-2024"]
    notes = running.get("/api/w/team/notes", "users").json["notes"]
    assert [n["path"] for n in notes] == ["notes/open.md"]
    islands = running.get("/api/w/team/islands", "users").json["islands"]
    assert [i["code"] for i in islands] == ["pub"]


@pytest.mark.parametrize(
    ("role", "cards", "note_paths", "islands"),
    [
        ("users", ["w:open-2024"], ["notes/open.md"], ["pub"]),
        (
            "testers",
            ["w:mid-2023", "w:open-2024"],
            ["notes/mid.md", "notes/open.md"],
            ["mid", "pub"],
        ),
        (
            "developers",
            ["w:deep-2022", "w:mid-2023", "w:open-2024"],
            ["notes/low.md", "notes/mid.md", "notes/open.md"],
            ["deep", "mid", "pub"],
        ),
        (
            "admins",
            ["w:deep-2022", "w:mid-2023", "w:open-2024", "w:vault-2021"],
            [
                "notes/low.md",
                "notes/mid.md",
                "notes/open.md",
                "notes/vault.md",
            ],
            ["deep", "mid", "pub", "vault"],
        ),
    ],
)
def test_each_role_sees_its_own_part(
    running: Running,
    role: str,
    cards: list[str],
    note_paths: list[str],
    islands: list[str],
) -> None:
    got = running.get("/api/w/team/cards", role).json["cards"]
    assert [c["id"] for c in got] == cards
    got = running.get("/api/w/team/notes", role).json["notes"]
    assert [n["path"] for n in got] == note_paths
    got = running.get("/api/w/team/islands", role).json["islands"]
    assert [i["code"] for i in got] == islands


def test_a_note_that_labels_itself_low_is_hidden_with_its_private_card(
    running: Running,
) -> None:
    # notes/low.md says "public" but cites a private card.
    assert running.get("/api/w/team/note/notes/low.md", "testers").status == 404
    assert (
        running.get("/api/w/team/note/notes/low.md", "developers").status == 200
    )


def test_a_card_lists_only_the_notes_the_user_may_see(running: Running) -> None:
    # w:open-2024 is cited by open.md, mid.md is not; vault.md cites it too.
    seen = running.get("/api/w/team/card/w:open-2024", "users").json
    assert [c["path"] for c in seen["cited_by"]] == ["notes/open.md"]
    full = running.get("/api/w/team/card/w:open-2024", "admins").json
    assert [c["path"] for c in full["cited_by"]] == [
        "notes/open.md",
        "notes/vault.md",
    ]


# Hidden is the same as missing.


@pytest.mark.parametrize(
    ("hidden", "missing"),
    [
        ("/api/w/team/card/w:deep-2022", "/api/w/team/card/w:none-1999"),
        ("/api/w/team/card/w:vault-2021", "/api/w/team/card/w:none-1999"),
        ("/api/w/team/note/notes/low.md", "/api/w/team/note/notes/none.md"),
        ("/api/w/team/note/notes/vault.md", "/api/w/team/note/notes/none.md"),
        ("/api/w/team/island/deep", "/api/w/team/island/nope"),
        ("/api/w/team/island/vault", "/api/w/team/island/nope"),
    ],
)
def test_hidden_missing_and_unknown_answer_alike(
    running: Running, hidden: str, missing: str
) -> None:
    first = running.get(hidden, "users")
    second = running.get(missing, "users")
    assert first.status == second.status == 404
    assert first.headers == second.headers
    assert first.body == second.body


@pytest.mark.parametrize("what", ["cards", "layout", "notes", "islands"])
def test_a_workspace_without_a_grant_answers_like_an_unknown_one(
    roster: Roster, notes: Path, tmp_path: Path, what: str
) -> None:
    elsewhere = tmp_path / "elsewhere"
    build_content(elsewhere, with_hidden=False)
    catalog = Catalog([(WORKSPACE, notes), (OTHER, elsewhere)])
    for running in start(roster, catalog):
        held = running.get(f"/api/w/other/{what}", "users")
        absent = running.get(f"/api/w/absent/{what}", "users")
        assert held.status == absent.status == 404
        assert held.headers == absent.headers
        assert held.body == absent.body


def test_a_path_that_is_no_route_answers_like_a_hidden_item(
    running: Running,
) -> None:
    hidden = running.get("/api/w/team/card/w:deep-2022")
    unknown = running.get("/api/nothing/here")
    assert (hidden.status, hidden.body) == (unknown.status, unknown.body)


# Nothing in an answer names or counts what is hidden.


def test_no_answer_names_a_hidden_item(running: Running) -> None:
    for path in READER_PATHS:
        text = running.get(path, "users").body.decode()
        for word in HIDDEN_WORDS:
            assert word not in text, (path, word)


def test_no_answer_to_a_tester_names_what_is_above_its_ceiling(
    running: Running,
) -> None:
    for path in [*READER_PATHS, "/api/w/team/card/w:mid-2023"]:
        text = running.get(path, "testers").body.decode()
        for word in HIDDEN_WORDS:
            assert word not in text, (path, word)


def test_lists_hold_only_what_is_visible_and_state_no_total(
    running: Running,
) -> None:
    for key in ("cards", "notes", "islands"):
        document = running.get(f"/api/w/team/{key}", "users").json
        assert set(document) == {key, "stale"}


def test_the_layout_is_the_layout_of_a_world_without_the_hidden_part(
    roster: Roster, notes: Path, tmp_path: Path
) -> None:
    bare = tmp_path / "bare"
    build_content(bare, with_hidden=False)
    user = User(
        "u@example.test",
        ("users",),
        roster.asserted("u@example.test", "testers").grants,
    )
    mine = Catalog([(WORKSPACE, notes)]).scope(user).workspace("team")
    other = Catalog([(WORKSPACE, bare)]).scope(user).workspace("team")
    assert mine is not None and other is not None
    # Positions depend on what the tester sees, not on what is above it.
    assert layout_view(mine) == layout_view(other)


def test_the_layout_has_no_store_or_file_detail(running: Running) -> None:
    document = running.get("/api/w/team/layout", "testers").json
    assert document["max_level"] == "personal"
    houses = [h for i in document["islands"] for h in i["houses"]]
    assert houses
    for house in houses:
        assert not {"rooms", "stored", "files", "state", "queue"} & set(house)


def test_a_card_view_names_no_store_and_no_local_path(running: Running) -> None:
    card = running.get("/api/w/team/card/w:deep-2022", "developers").json
    text = json.dumps(card)
    assert "private-folder" not in text
    assert "scan:" not in text
    assert set(card["versions"][0]["files"][0]) == {
        "sha256",
        "size",
        "media_type",
    }


def test_a_note_is_served_by_the_path_the_catalog_knows(
    running: Running,
) -> None:
    note = running.get("/api/w/team/note/notes/open.md", "users").json
    assert "Fact [@w:open-2024]" in note["text"]
    assert note["cites"] == ["w:open-2024"]


@pytest.mark.parametrize(
    "path",
    [
        "/api/w/team/note/../../etc/passwd",
        "/api/w/team/note/%2e%2e/%2e%2e/etc/passwd",
        "/api/w/team/note/notes/../notes/open.md",
        "/api/w/team/note//etc/passwd",
        "/api/w/team/note/notes/open.md%00",
    ],
)
def test_a_note_path_cannot_leave_the_loaded_notes(
    running: Running, path: str
) -> None:
    assert running.get(path, "admins").status == 404


def opened_for(roster: Roster, notes: Path) -> service_view.Opened:
    user = User(
        "u@example.test",
        ("admins",),
        roster.asserted("u@example.test", "admins").grants,
    )
    opened = Catalog([(WORKSPACE, notes)]).scope(user).workspace("team")
    assert opened is not None
    return opened


def test_a_linked_note_file_is_not_read(
    roster: Roster, notes: Path, tmp_path: Path
) -> None:
    outside = tmp_path / "outside.md"
    outside.write_text(
        FRONT.format(level="public") + "Outside [@w:open-2024].\n"
    )
    (notes / "notes" / "link.md").symlink_to(outside)
    view = service_view.note_view(opened_for(roster, notes), "notes/link.md")
    assert view is None or view["text"] is None


def test_a_note_in_a_linked_folder_is_not_read(
    notes: Path, tmp_path: Path
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "x.md").write_text(
        FRONT.format(level="public") + "Outside [@w:open-2024].\n"
    )
    (notes / "notes" / "linked").symlink_to(outside)
    # The note loader may already skip a linked folder; the reader must not
    # rely on that.
    assert service_view._read_note(notes, "notes/linked/x.md") is None
    assert service_view._read_note(notes, "notes/open.md")


# Who may ask at all.


def test_a_request_without_headers_gets_401_not_content(
    running: Running,
) -> None:
    assert running.get("/api/w/team/cards", None).status == 401


def test_the_workspace_list_holds_only_workspaces_with_a_grant(
    roster: Roster, notes: Path, tmp_path: Path
) -> None:
    elsewhere = tmp_path / "elsewhere"
    build_content(elsewhere, with_hidden=False)
    catalog = Catalog([(WORKSPACE, notes), (OTHER, elsewhere)])
    for running in start(roster, catalog):
        listed = running.get("/api/workspaces", "users").json["workspaces"]
        assert listed == [{"name": "team", "ceiling": "public"}]
        assert running.get("/api/w/other/cards", "users").status == 404
        assert running.get("/api/w/other/layout", "users").status == 404


# Every route goes through the one filter.

SAMPLE = {
    "workspaces": "/api/workspaces",
    "layout": "/api/w/team/layout",
    "cards": "/api/w/team/cards",
    "card": "/api/w/team/card/w:open-2024",
    "notes": "/api/w/team/notes",
    "note": "/api/w/team/note/notes/open.md",
    "islands": "/api/w/team/islands",
    "island": "/api/w/team/island/pub",
    "original": "/api/w/team/original/" + "ab" * 32,
}


def test_every_route_has_a_sample_and_every_sample_finds_its_route() -> None:
    assert {r.name for r in ROUTES} == set(SAMPLE)
    for name, path in SAMPLE.items():
        found = find(path)
        assert found is not None
        assert found[0].name == name


@pytest.mark.parametrize("name", sorted(SAMPLE))
def test_every_route_asks_visible_and_shows_nothing_when_it_says_no(
    name: str,
    notes: Path,
    roster: Roster,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[object] = []

    def refuse(user: User, item: object) -> bool:
        asked.append(item)
        return False

    monkeypatch.setattr(service_view, "visible", refuse)
    catalog = Catalog([(WORKSPACE, notes)])
    user = User(
        "u@example.test",
        ("admins",),
        roster.asserted("u@example.test", "admins").grants,
    )
    found = find(SAMPLE[name])
    assert found is not None
    route, parts = found
    document = route.answer(catalog.scope(user), *parts)
    assert asked, "the route did not ask visible"
    if name == "workspaces":
        # The grant itself is not an item; the lists are still filtered.
        return
    if name in ("cards", "notes", "islands", "layout"):
        assert document is not None
        body = json.dumps(document)
        for word in ("open-2024", "mid-2023", "notes/open.md", "pub"):
            assert word not in body
    else:
        assert document is None


def test_no_route_is_added_without_a_pattern_in_the_table() -> None:
    # The handler finds a route only through ROUTES; a path outside the
    # table has no answer.
    assert find("/api/w/team/export") is None
    assert find("/api/w/team/cards/extra") is None
    assert find("/files/abc") is None


# The service around the routes.


def test_head_answers_like_get_without_a_body(running: Running) -> None:
    got = running.get("/api/w/team/cards", "users")
    head = running.get("/api/w/team/cards", "users", method="HEAD")
    assert head.status == got.status == 200
    assert head.body == b""
    assert head.headers["content-length"] == str(len(got.body))
    assert head.headers["cache-control"] == "no-store"


def test_the_answer_says_whether_the_content_may_be_old(
    roster: Roster, notes: Path
) -> None:
    catalog = Catalog([(WORKSPACE, notes)])
    for running in start(roster, catalog):
        assert running.get("/api/w/team/cards").json["stale"] is None
    for running in start(roster, catalog, stale=lambda: True):
        assert running.get("/api/w/team/cards").json["stale"] is True
    for running in start(roster, catalog, stale=lambda: False):
        assert running.get("/api/w/team/cards").json["stale"] is False


def test_a_server_without_a_catalog_has_no_content_routes(
    roster: Roster,
) -> None:
    for running in start(roster, None):  # ty: ignore[invalid-argument-type]
        assert running.get("/api/w/team/cards").status == 404


def test_a_user_over_the_rate_gets_429_with_a_wait(
    roster: Roster, notes: Path, tmp_path: Path
) -> None:
    audit = AuditLog(tmp_path / "audit.jsonl")
    limiter = Limiter(
        Limits(user_per_minute=8, global_per_minute=100), log=audit
    )
    for running in start(
        roster, Catalog([(WORKSPACE, notes)]), limiter=limiter, audit=audit
    ):
        statuses = [running.get("/api/w/team/cards").status for _ in range(4)]
        assert statuses[:2] == [200, 200]
        assert 429 in statuses
        refused = running.get("/api/w/team/cards")
        assert refused.status == 429
        assert int(refused.headers["retry-after"]) >= 1
        # Another user is not held back by the first one.
        assert (
            running.get("/api/w/team/cards", email="other@example.test").status
            == 200
        )
    assert "user-rate" in (tmp_path / "audit.jsonl").read_text()


def test_an_answer_over_the_size_limit_gets_413(
    roster: Roster, notes: Path
) -> None:
    limiter = Limiter(Limits(max_bytes=10))
    for running in start(
        roster, Catalog([(WORKSPACE, notes)]), limiter=limiter
    ):
        answer = running.get("/api/w/team/cards")
        assert answer.status == 413
        assert "open-2024" not in answer.body.decode()


def test_a_place_is_given_back_after_every_answer(
    roster: Roster, notes: Path
) -> None:
    limiter = Limiter(Limits(user_concurrent=1, user_per_minute=6000))
    paths = ("/api/w/team/cards", "/api/w/team/none", "/api/nothing")
    for running in start(
        roster, Catalog([(WORKSPACE, notes)]), limiter=limiter
    ):
        # One place only: a place that was not given back would make the
        # second request of the same user a 429.
        statuses = {running.get(p).status for p in paths for _ in range(3)}
        assert statuses == {200, 404}


# The catalog.


def test_the_catalog_reads_again_only_after_its_cache_runs_out(
    notes: Path,
) -> None:
    now = [0.0]
    reads: list[str] = []

    def loader(workspace: Workspace, root: Path) -> Loaded:
        reads.append(workspace.name)
        return load(workspace, root)

    catalog = Catalog(
        [(WORKSPACE, notes)],
        loader=loader,
        cache_seconds=30,
        clock=lambda: now[0],
    )
    catalog.snapshot()
    now[0] = 29
    catalog.snapshot()
    assert reads == ["team"]
    now[0] = 31
    catalog.snapshot()
    assert reads == ["team", "team"]


def test_a_failed_read_keeps_the_last_good_content(notes: Path) -> None:
    now = [0.0]
    broken = [False]

    def loader(workspace: Workspace, root: Path) -> Loaded:
        if broken[0]:
            raise OSError("disk went away")
        return load(workspace, root)

    catalog = Catalog(
        [(WORKSPACE, notes)],
        loader=loader,
        cache_seconds=30,
        clock=lambda: now[0],
    )
    first = catalog.snapshot()
    broken[0] = True
    now[0] = 100
    assert catalog.snapshot().keys() == first.keys()


def test_content_that_was_never_read_is_an_error_not_an_empty_answer(
    notes: Path,
) -> None:
    def loader(workspace: Workspace, root: Path) -> Loaded:
        raise OSError("disk went away")

    catalog = Catalog([(WORKSPACE, notes)], loader=loader)
    with pytest.raises(CatalogError):
        catalog.snapshot()


def test_unreadable_content_answers_503_and_names_nothing(
    roster: Roster, notes: Path
) -> None:
    def loader(workspace: Workspace, root: Path) -> Loaded:
        raise OSError(f"cannot read {root}")

    for running in start(roster, Catalog([(WORKSPACE, notes)], loader=loader)):
        answer = running.get("/api/w/team/cards")
        assert answer.status == 503
        assert str(notes) not in answer.body.decode()
