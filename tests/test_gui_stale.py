"""Tests for the stale-island marker and the new revision of the GUI (#174)."""

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any, cast

import pytest
import test_gui
import test_islands
from test_gui import STATIC, api_json, cli_json, login

from csarc_skypiea.gui.server import GuiServer

loopback_only = test_gui.loopback_only
store = test_gui.store
notes = test_gui.notes
server = test_gui.server

needs_node = pytest.mark.skipif(
    shutil.which("node") is None, reason="node is not installed"
)
STALE_JS = STATIC / "stale.js"
REVISE = {"workspace": "solo", "code": "pi-defense"}


@pytest.fixture
def stale_server(server: GuiServer, notes: Path) -> GuiServer:
    """The GUI server of ``notes`` with a stale island added."""
    for card in test_islands.STALE_CARDS:
        test_islands.CardRepository(notes).save(test_islands.stale_card(*card))
    test_islands.write(notes, "topics.yaml", test_islands.TOPICS)
    test_islands.write_island(notes, "pi-defense", test_islands.STALE_ISLAND)
    return server


def run_node(body: str, payload: Any) -> Any:  # noqa: ANN401
    script = (
        f"import * as m from {json.dumps(STALE_JS.as_uri())};\n"
        "import { readFileSync } from 'node:fs';\n"
        "const data = JSON.parse(readFileSync(0, 'utf8'));\n"
        f"const out = (() => {{ {body} }})();\n"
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
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def test_stale_api_equals_cli_json(
    stale_server: GuiServer, notes: Path
) -> None:
    cookie = login(stale_server)
    gui = api_json(stale_server, cookie, "/api/stale")
    cli = cli_json(notes, "island", "stale", "--json")
    assert gui == cli
    rows = {row["code"]: row for row in gui["islands"]}
    assert [c["id"] for c in rows["pi-defense"]["cards"]] == [
        "w:child-card",
        "w:fresh-card",
    ]


@needs_node
def test_stale_marker_text_names_the_revision_and_count() -> None:
    doc = {
        "islands": [
            {
                "code": "pi-defense",
                "revision": 2,
                "cards": [
                    {"id": "w:a", "evidence": "v:a@published"},
                    {"id": "w:b", "evidence": None},
                ],
            },
            {"code": "quiet", "revision": 0, "cards": []},
        ]
    }
    out = run_node(
        """
        const row = m.staleOf(data, 'pi-defense');
        return {
          label: m.staleLabel(row),
          evidence: m.staleEvidence(row),
          none: m.staleOf(data, 'nowhere'),
          quiet: m.staleCount(m.staleOf(data, 'quiet')),
          sky: m.markSky(
            { islands: [{ code: 'pi-defense' }, { code: 'quiet' }] }, data),
        };
        """,
        doc,
    )
    assert out["label"] == "自 r2 以來有 2 張新文獻"
    assert out["evidence"] == ["v:a@published"]
    assert out["none"] is None
    assert out["quiet"] == 0
    labels = [i["label"] for i in out["sky"]["islands"]]
    assert labels == ["● pi-defense（2 張新文獻）", "quiet"]  # noqa: RUF001


def test_new_revision_writes_through_island_revise(
    stale_server: GuiServer, notes: Path
) -> None:
    """The prefilled evidence is a normal revision: same question, new date."""
    from test_gui_write import post

    cookie = login(stale_server)
    rows = api_json(stale_server, cookie, "/api/stale")["islands"]
    row = next(r for r in rows if r["code"] == "pi-defense")
    evidence = [c["evidence"] for c in row["cards"]]
    before = test_islands.island_data(notes, "pi-defense")
    status, body = post(
        stale_server,
        "/api/write/island-revise",
        REVISE | {"add": evidence},
        cookie=cookie,
    )
    assert status == 200, body
    after = test_islands.island_data(notes, "pi-defense")
    assert after["question"] == before["question"]
    assert after.get("claims") == before.get("claims")
    assert len(after["revisions"]) == len(before["revisions"]) + 1
    assert after["as_of"] > before["as_of"]
    added = after["revisions"][-1]["added"]
    assert [e["id"] for e in added] == evidence


def test_new_revision_has_no_model_call_in_the_front_end() -> None:
    text = (STATIC / "reports.js").read_text(encoding="utf-8")
    start = text.index("export function staleBox")
    box = text[start:]
    assert "data-new-revision" in box
    assert "innerHTML" not in box
    assert "fetch(" not in box
