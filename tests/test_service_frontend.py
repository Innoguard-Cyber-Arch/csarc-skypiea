"""Tests for the read-only front end of the login service (Issue #245).

Threats T6 and T15 of ``docs/threat-models/hosted-service.md``: the page has
no write control and no call that writes, it holds the policy of the local
GUI or a stricter one, the service sets no cookie, and the page draws only
what the server answered, so what is hidden leaves no trace on the screen.
Every test uses temporary folders, invented names and the loopback address.
The screen tests run the real page script in node with a small fake page,
fed with the real answers of a running service.
"""

import json
import re
import shutil
import subprocess
from collections.abc import Callable, Iterator
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, cast

import pytest
from test_gui import FAKE_DOM, loopback_only, needs_node
from test_service_view import (
    HIDDEN_WORDS,
    ROSTER_TEXT,
    WORKSPACE,
    Running,
    build_content,
    start,
)

from csarc_skypiea import service_page
from csarc_skypiea.gui.server import content_security_policy
from csarc_skypiea.service_limits import Limiter, Limits
from csarc_skypiea.service_page import PAGES, POLICY
from csarc_skypiea.service_policy import FileRoster, Roster
from csarc_skypiea.service_view import Catalog, find

_ = loopback_only
GUI = Path(__file__).parent.parent / "src" / "csarc_skypiea" / "gui"
LOGIN = GUI / "login"
LOGIN_FILES = ("index.html", "login.js", "login.css")


def source(name: str) -> str:
    return (LOGIN / name).read_text("utf-8")


@pytest.fixture
def notes(tmp_path: Path) -> Path:
    root = tmp_path / "notes"
    build_content(root, with_hidden=True)
    return root


@pytest.fixture
def roster(tmp_path: Path) -> Roster:
    path = tmp_path / "roles.toml"
    path.write_text(ROSTER_TEXT)
    levels = WORKSPACE.classification
    return Roster(FileRoster(path), {"team": levels, "other": levels})


@pytest.fixture
def running(roster: Roster, notes: Path) -> Iterator[Running]:
    yield from start(roster, Catalog([(WORKSPACE, notes)]))


# The page and its files.


def test_the_page_and_its_files_come_with_the_strict_headers(
    running: Running,
) -> None:
    for path, (_, _, media_type) in PAGES.items():
        answer = running.get(path)
        assert answer.status == 200, path
        assert answer.headers["content-type"] == media_type
        assert answer.headers["content-security-policy"] == POLICY
        assert answer.headers["x-content-type-options"] == "nosniff"
        assert answer.headers["cache-control"] == "no-store"
        assert answer.headers["referrer-policy"] == "no-referrer"
        assert answer.body


def test_the_service_sets_no_cookie_on_any_answer(
    running: Running,
) -> None:
    paths = [*PAGES, "/api/me", "/api/workspaces", "/api/w/team/layout"]
    for path in paths:
        assert "set-cookie" not in running.get(path).headers, path
    assert "set-cookie" not in running.get("/nothing").headers


def test_a_head_gets_the_headers_and_no_body(
    running: Running,
) -> None:
    answer = running.get("/", method="HEAD")
    assert answer.status == 200
    assert answer.body == b""
    assert answer.headers["content-security-policy"] == POLICY


def test_the_page_needs_the_identity_like_every_other_path(
    running: Running,
) -> None:
    for path in PAGES:
        assert running.get(path, None).status == 401, path


def test_only_the_table_names_a_file(running: Running) -> None:
    for path in (
        "/static/",
        "/static/login.js/",
        "/static/../service.py",
        "/static/%2e%2e/service.py",
        "/static/other.js",
        "/index.html/",
        "/login.html",
    ):
        answer = running.get(path)
        assert answer.status == 404, path
        assert b"service" not in answer.body
    assert running.get("/static/login.js?x=1").status == 200


def test_the_page_accepts_no_write_method(
    running: Running,
) -> None:
    for method in ("POST", "PUT", "DELETE", "PATCH"):
        answer = running.get("/", method=method)
        assert answer.status == 405
        assert answer.headers["allow"] == "GET, HEAD"


def test_the_table_holds_only_files_of_the_package() -> None:
    for path in PAGES:
        found = service_page.page(path)
        assert found is not None
        assert found.body.startswith(
            (b"<!doctype", b"// ", b":root", b".stale")
        )
    assert service_page.page("/static/service_page.py") is None


def test_the_page_files_go_through_the_same_limits(
    roster: Roster, notes: Path
) -> None:
    limiter = Limiter(Limits(user_per_minute=8, global_per_minute=100))
    for running in start(
        roster, Catalog([(WORKSPACE, notes)]), limiter=limiter
    ):
        statuses = [running.get("/static/login.js").status for _ in range(6)]
        assert 429 in statuses
        refused = running.get("/")
        assert refused.status == 429
        assert int(refused.headers["retry-after"]) >= 1
        assert b"function" not in refused.body


def test_a_place_is_given_back_after_every_page_file(
    roster: Roster, notes: Path
) -> None:
    limiter = Limiter(Limits(user_concurrent=1, user_per_minute=6000))
    for running in start(
        roster, Catalog([(WORKSPACE, notes)]), limiter=limiter
    ):
        statuses = {running.get(p).status for p in PAGES for _ in range(3)}
        assert statuses == {200}


def test_a_server_without_content_still_sends_the_page(
    roster: Roster,
) -> None:
    for running in start(roster, None):
        assert running.get("/").status == 200
        assert running.get("/api/w/team/cards").status == 404


# The policy.


def directives(policy: str) -> dict[str, set[str]]:
    found: dict[str, set[str]] = {}
    for part in policy.split(";"):
        name, *values = part.split()
        found[name] = set(values)
    return found


def test_the_policy_is_as_strict_as_the_local_gui_or_stricter() -> None:
    local = directives(
        content_security_policy((GUI / "static" / "index.html").read_bytes())
    )
    mine = directives(POLICY)
    # Nothing that is not named is allowed here, so every source that the
    # local policy lets through may be allowed here at most.
    assert mine["default-src"] == {"'none'"}
    for name, values in mine.items():
        if name == "default-src":
            continue
        assert name in local, name
        assert values <= local[name], name
    for name in ("object-src", "base-uri", "form-action", "frame-ancestors"):
        assert mine[name] == local[name] == {"'none'"}
    # Scripts come from this origin only; there is no inline script.
    assert mine["script-src"] == {"'self'"}
    assert not [v for v in mine["script-src"] if v.startswith("'sha256-")]
    assert "'unsafe-inline'" not in POLICY
    assert "'unsafe-eval'" not in POLICY


class Tags(HTMLParser):
    """Collect the tags of a page: each tag with its attributes, and the
    text that sits inside a script or style element."""

    def __init__(self) -> None:
        super().__init__()
        self.tags: list[tuple[str, dict[str, str | None]]] = []
        self.inside: str | None = None
        self.inline: list[str] = []

    def handle_starttag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        self.tags.append((tag, dict(attrs)))
        if tag in ("script", "style"):
            self.inside = tag

    def handle_endtag(self, tag: str) -> None:
        if tag == self.inside:
            self.inside = None

    def handle_data(self, data: str) -> None:
        if self.inside and data.strip():
            self.inline.append(self.inside)


def test_the_page_has_no_inline_script_or_style() -> None:
    parsed = Tags()
    parsed.feed(source("index.html"))
    scripts = [attrs for tag, attrs in parsed.tags if tag == "script"]
    assert scripts
    assert all(attrs.get("src") for attrs in scripts)
    assert parsed.inline == []
    assert "style" not in [tag for tag, _ in parsed.tags]
    for _, attrs in parsed.tags:
        assert "style" not in attrs
        assert not [name for name in attrs if name.startswith("on")]


# No write control, no write call, nothing kept.


def test_the_front_end_has_no_write_control() -> None:
    parsed = Tags()
    parsed.feed(source("index.html"))
    found = {tag for tag, _ in parsed.tags}
    assert not found & {
        "form",
        "input",
        "textarea",
        "select",
        "button",
        "iframe",
    }
    script = source("login.js")
    # The buttons are navigation (list rows); there is no submit or input.
    for word in ("'input'", "'textarea'", "'form'", "'select'", "submit"):
        assert word not in script, word


def test_the_front_end_calls_the_service_with_get_only() -> None:
    script = source("login.js")
    assert not re.search(r"\b(POST|PUT|DELETE|PATCH)\b", script, re.I)
    assert script.count("method:") == 1
    assert "method: 'GET'" in script
    assert script.count("await fetchFn(") == 1
    assert "XMLHttpRequest" not in script
    assert "sendBeacon" not in script
    assert "WebSocket" not in script
    assert "/api/write" not in script


def test_the_front_end_keeps_nothing_in_the_browser() -> None:
    for name in LOGIN_FILES:
        text = source(name)
        for word in (
            "localStorage",
            "sessionStorage",
            "indexedDB",
            "document.cookie",
            "caches.",
            "serviceWorker",
            "history.pushState",
            "location.hash",
        ):
            assert word not in text, (name, word)


def test_the_front_end_never_turns_data_into_markup() -> None:
    script = source("login.js")
    for word in (
        "innerHTML",
        "outerHTML",
        "insertAdjacentHTML",
        "document.write",
        "eval(",
        "new Function",
        "setAttribute('href'",
        "setAttribute('src'",
        "srcdoc",
    ):
        assert word not in script, word


def test_the_page_script_runs_only_in_a_browser() -> None:
    script = source("login.js")
    assert script.rstrip().endswith(
        "if (typeof document !== 'undefined') "
        "start(document, (path, init) => fetch(path, init));"
    )


# The screen: the real page script, the real answers.

ASKS = (
    "/api/me",
    "/api/workspaces",
    "/api/w/team/layout",
    "/api/w/team/cards",
    "/api/w/team/notes",
    "/api/w/team/islands",
)


def answers(
    running: Running, role: str, email: str = "reader@example.test"
) -> dict[str, Any]:
    """Ask every path that the page may read, as ``role``; keep the bodies."""
    kept: dict[str, Any] = {}
    paths = list(ASKS)
    listed: dict[str, Any] = {}
    for path in paths:
        answer = running.get(path, role, email)
        assert answer.status == 200, path
        kept[path] = answer.json
        listed[path] = answer.json
    for card in listed["/api/w/team/cards"]["cards"]:
        path = f"/api/w/team/card/{card['id']}"
        kept[path] = running.get(path, role, email).json
    for island in listed["/api/w/team/islands"]["islands"]:
        path = f"/api/w/team/island/{island['code']}"
        kept[path] = running.get(path, role, email).json
    for note in listed["/api/w/team/notes"]["notes"]:
        path = f"/api/w/team/note/{note['path']}"
        kept[path] = running.get(path, role, email).json
    return kept


def run_page(tmp_path: Path, payload: dict[str, Any], body: str) -> Any:  # noqa: ANN401
    """Run ``body`` in node with the page script and a fake page.

    The files are copied side by side, the way the service sends them, so
    ``login.js`` finds ``public.js`` next to it.
    """
    folder = tmp_path / "site"
    folder.mkdir(exist_ok=True)
    shutil.copy(LOGIN / "login.js", folder / "login.js")
    shutil.copy(GUI / "public" / "public.js", folder / "public.js")
    script = (
        f"import * as m from {json.dumps((folder / 'login.js').as_uri())};\n"
        f"{FAKE_DOM}\n"
        "const data = JSON.parse(readFileSync(0, 'utf8'));\n"
        "const calls = [];\n"
        "const fetchFn = async (path, init) => {\n"
        "  calls.push({ path, method: init?.method });\n"
        "  const status = data.status?.[path] ?? 200;\n"
        "  const found = data.answers[decodeURIComponent(path)];\n"
        "  if (status !== 200 || found === undefined) {\n"
        "    const code = found === undefined ? 404 : status;\n"
        "    return { ok: false, status: code,\n"
        "      headers: { get: (n) => data.headers?.[n] ?? null },\n"
        "      json: async () => ({ error: 'secret-server-words' }) };\n"
        "  }\n"
        "  return { ok: true, status: 200, headers: { get: () => null },\n"
        "    json: async () => found };\n"
        "};\n"
        "const everything = () => ({\n"
        "  text: Object.values(ids).map(text).join('|'),\n"
        "  attrs: Object.values(ids).flatMap(all)\n"
        "    .flatMap((x) => Object.values(x.attrs ?? {})).map(String),\n"
        "});\n"
        f"const out = await (async () => {{ {body} }})();\n"
        "process.stdout.write(JSON.stringify(out));\n"
    )
    done = subprocess.run(  # noqa: S603
        [
            cast("str", shutil.which("node")),
            "--input-type=module",
            "-e",
            script,
        ],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-800:]
    return json.loads(done.stdout)


START = "await m.start(doc, fetchFn); return { ...everything(), calls };"


@needs_node
@pytest.mark.parametrize("role", ["users", "testers", "developers", "admins"])
def test_the_screen_shows_the_user_the_roles_and_only_their_part(
    running: Running,
    tmp_path: Path,
    role: str,
) -> None:
    data = answers(running, role, email="me@example.test")
    seen = run_page(tmp_path, {"answers": data}, START)
    assert "me@example.test" in seen["text"]
    assert role in seen["text"]
    # The hidden items leave no trace in text, names or any attribute.
    shown = seen["text"] + "|".join(seen["attrs"])
    visible = {c["id"] for c in data["/api/w/team/cards"]["cards"]}
    blob = json.dumps(data)
    for word in HIDDEN_WORDS:
        # What the server did not send must not be on the screen.
        if word not in blob:
            assert word not in shown, (role, word)
    for card in visible:
        assert card in shown
    assert all(call["method"] == "GET" for call in seen["calls"])
    assert all(call["path"].startswith("/api/") for call in seen["calls"])


@needs_node
def test_a_reader_screen_has_nothing_that_belongs_to_a_higher_role(
    running: Running,
    tmp_path: Path,
) -> None:
    data = answers(running, "users")
    seen = run_page(tmp_path, {"answers": data}, START)
    shown = seen["text"] + "|".join(seen["attrs"])
    for word in HIDDEN_WORDS:
        assert word not in shown, word
    assert "w:open-2024" in shown
    assert "w:mid-2023" not in shown
    # No count and no placeholder where something is hidden.
    assert not re.search(
        r"共\s*\d+|[\uff08(]\d+[)\uff09]|\d+\s*(張卡|份文獻|則)", seen["text"]
    )
    assert "隱藏" not in shown
    assert "權限不足" not in shown


@needs_node
def test_the_screen_gives_a_higher_role_more_not_a_different_page(
    running: Running,
    tmp_path: Path,
) -> None:
    low = run_page(tmp_path, {"answers": answers(running, "users")}, START)
    high = run_page(tmp_path, {"answers": answers(running, "admins")}, START)
    assert "w:vault-2021" in high["text"] + "|".join(high["attrs"])
    assert "w:vault-2021" not in low["text"] + "|".join(low["attrs"])


@needs_node
def test_the_screen_says_when_the_content_may_be_old(
    tmp_path: Path,
    notes: Path,
    roster: Roster,
) -> None:
    texts = {}
    for label, stale in (("old", True), ("fresh", False), ("unknown", None)):
        flag: Callable[[], bool] | None = (
            None if stale is None else (lambda value=stale: value)
        )
        server = start(roster, Catalog([(WORKSPACE, notes)]), stale=flag)
        running_now = next(server)
        try:
            data = answers(running_now, "users")
        finally:
            next(server, None)
        seen = run_page(
            tmp_path,
            {"answers": data},
            "await m.start(doc, fetchFn);"
            " return { shown: !ids.stale.hidden, text: text(ids.stale) };",
        )
        texts[label] = seen
    assert texts["old"]["shown"] is True
    assert "過期" in texts["old"]["text"]
    assert texts["fresh"] == {"shown": False, "text": ""}
    assert texts["unknown"] == {"shown": False, "text": ""}


@needs_node
def test_a_click_reads_one_item_and_shows_it_as_text(
    running: Running,
    tmp_path: Path,
) -> None:
    data = answers(running, "users")
    note = "/api/w/team/note/notes/open.md"
    data[note]["text"] = "<script>alert(1)</script> Fact"
    seen = run_page(
        tmp_path,
        {"answers": data},
        """
        await m.start(doc, fetchFn);
        const rows = all(ids.list).filter((x) => x.tag === 'button');
        const pick = (label) => rows.find((r) => text(r).includes(label));
        await pick('w:open-2024').listeners.click();
        const card = text(ids.detail);
        await pick('notes/open.md').listeners.click();
        const noteText = text(ids.detail);
        const tags = all(ids.detail).map((x) => x.tag);
        return { card, noteText, tags, calls };
        """,
    )
    assert "w:open-2024" in seen["card"]
    assert "<script>alert(1)</script>" in seen["noteText"]
    assert "script" not in seen["tags"]
    assert seen["calls"][-1]["path"] == note
    assert all(c["method"] == "GET" for c in seen["calls"])


@needs_node
@pytest.mark.parametrize(
    ("status", "word"),
    [(401, "登入"), (403, "登入"), (503, "稍後"), (500, "失敗")],
)
def test_a_failure_shows_one_fixed_message_not_the_server_words(
    running: Running,
    tmp_path: Path,
    status: int,
    word: str,
) -> None:
    data = answers(running, "users")
    seen = run_page(
        tmp_path,
        {"answers": data, "status": {"/api/w/team/layout": status}},
        "await m.start(doc, fetchFn);"
        " return { shown: !ids.error.hidden, text: text(ids.error) };",
    )
    assert seen["shown"] is True
    assert word in seen["text"]
    assert "secret-server-words" not in seen["text"]


@needs_node
def test_a_busy_service_gives_the_wait_in_seconds(
    running: Running,
    tmp_path: Path,
) -> None:
    data = answers(running, "users")
    seen = run_page(
        tmp_path,
        {
            "answers": data,
            "status": {"/api/me": 429},
            "headers": {"Retry-After": "7"},
        },
        "await m.start(doc, fetchFn); return { text: text(ids.error) };",
    )
    assert "7" in seen["text"]
    assert "secret-server-words" not in seen["text"]


@needs_node
def test_an_empty_list_leaves_no_heading_and_no_word(tmp_path: Path) -> None:
    seen = run_page(
        tmp_path,
        {"answers": {}},
        """
        const on = {};
        const none = { islands: [], cards: [], notes: [] };
        const island = { code: 'a', title: 'T', claims: [], notes: [] };
        const card = { id: 'w:a', title: 'T', versions: [], cited_by: [] };
        const count = (nodes, tag) => nodes.filter((n) => n)
          .flatMap(all).filter((x) => x.tag === tag).length;
        const shown = [
          m.renderList(doc, none, on),
          m.renderIsland(doc, island, on),
          m.renderCard(doc, card, on),
        ];
        return {
          lists: shown.map((nodes) => count(nodes, 'ul')),
          headings: shown.map((nodes) => count(nodes, 'h2')),
        };
        """,
    )
    # Only the title heading of an island or a card stays; no empty list.
    assert seen["lists"] == [0, 0, 0]
    assert seen["headings"] == [0, 1, 1]


@needs_node
def test_a_stored_file_gets_a_link_to_the_original_endpoint(
    tmp_path: Path,
) -> None:
    hexa = "ab" * 32
    seen = run_page(
        tmp_path,
        {"answers": {}},
        """
        const hexa = 'ab'.repeat(32);
        const card = {
          id: 'w:a', title: 'T',
          versions: [{ id: 'v:a@x', label: 'x', type: 'x', files: [
            { sha256: `sha256:${hexa}`, size: 10,
              media_type: 'application/pdf' },
            { sha256: `sha256:${hexa.toUpperCase()}`, size: 1 },
            { sha256: 'sha256:zz', size: 1 },
            { sha256: `../${hexa}`, size: 1 },
          ] }],
        };
        const on = { originalPath: (h) => m.paths.original('team', h) };
        const links = (nodes) => nodes.filter((n) => n).flatMap(all)
          .filter((x) => x.tag === 'a');
        const withLink = m.renderCard(doc, card, on);
        const without = m.renderCard(doc, card, {});
        return {
          hrefs: links(withLink).map((x) => x.attrs),
          texts: links(withLink).map(text),
          page: withLink.map(text).join('|'),
          none: links(without).length,
        };
        """,
    )
    assert [a["href"] for a in seen["hrefs"]] == [
        f"/api/w/team/original/{hexa}"
    ]
    assert seen["hrefs"][0]["rel"] == "noopener noreferrer"
    assert seen["hrefs"][0]["target"] == "_blank"
    assert seen["texts"] == ["原文\uff08application/pdf\uff0c10 位元組\uff09"]
    assert hexa not in seen["page"]
    assert seen["none"] == 0


@needs_node
def test_a_privileged_screen_links_a_visible_original_and_never_names_it(
    running: Running,
    tmp_path: Path,
) -> None:
    data = answers(running, "admins")
    card = data["/api/w/team/card/w:deep-2022"]
    digest = card["versions"][0]["files"][0]["sha256"].removeprefix("sha256:")
    seen = run_page(
        tmp_path,
        {"answers": data},
        """
        await m.start(doc, fetchFn);
        const rows = all(ids.list).filter((x) => x.tag === 'button');
        await rows.find((r) => text(r).includes('w:deep-2022'))
          .listeners.click();
        const anchors = all(ids.detail).filter((x) => x.tag === 'a');
        return { hrefs: anchors.map((a) => a.attrs.href),
                 shown: text(ids.detail), calls };
        """,
    )
    assert seen["hrefs"] == [f"/api/w/team/original/{digest}"]
    assert digest not in seen["shown"]
    # Showing the link reads nothing: only a click of the member would.
    assert all(c["method"] == "GET" for c in seen["calls"])
    assert not any("/original/" in c["path"] for c in seen["calls"])


@needs_node
def test_every_path_the_page_builds_is_a_route_of_the_service(
    tmp_path: Path,
) -> None:
    built = run_page(
        tmp_path,
        {"answers": {}},
        """
        const w = 'team';
        return [
          m.paths.me(), m.paths.workspaces(), m.paths.layout(w),
          m.paths.cards(w), m.paths.notes(w), m.paths.islands(w),
          m.paths.card(w, 'w:open-2024'), m.paths.island(w, 'pub'),
          m.paths.note(w, 'notes/open.md'),
          m.paths.original(w, 'ab'.repeat(32)),
        ];
        """,
    )
    names = []
    for path in built:
        found = find(path)
        assert found is not None, path
        names.append(found[0].name)
    assert sorted(names) == sorted(
        [
            "me",
            "workspaces",
            "layout",
            "cards",
            "notes",
            "islands",
            "card",
            "island",
            "note",
            "original",
        ]
    )


@needs_node
def test_a_name_from_the_data_cannot_leave_its_segment(tmp_path: Path) -> None:
    built = run_page(
        tmp_path,
        {"answers": {}},
        "return [m.paths.card('team', '../x?y#z'), m.paths.layout('a/b')];",
    )
    assert "/../" not in built[0]
    assert "?" not in built[0]
    assert "#" not in built[0]
    assert built[1] == "/api/w/a%2Fb/layout"


def test_the_page_reads_nothing_that_the_service_does_not_serve() -> None:
    script = source("login.js")
    used = set(re.findall(r"`(/api/[^`]*)`|'(/api/[^']*)'", script))
    flat = {part for pair in used for part in pair if part}
    assert flat
    for path in flat:
        assert "write" not in path
