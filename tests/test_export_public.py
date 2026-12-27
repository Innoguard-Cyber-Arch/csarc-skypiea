"""Tests for ``export-public --out`` (Issue #181).

The fixtures hold fake data only. A rejected item is given a title and an ID
that no allowed item shares, so a leak can be found by searching the output.
"""

import hashlib
import io
import json
from pathlib import Path

import pytest
import yaml

from csarc_skypiea.cards import SourceCard
from csarc_skypiea.cli import main
from csarc_skypiea.islands import Island, IslandSource
from csarc_skypiea.land import build_land, workspace_land
from csarc_skypiea.net import Response
from csarc_skypiea.public_export import (
    MANIFEST,
    keep_topics,
    public_land,
    public_sky,
    text,
)
from csarc_skypiea.topics import Topic, TopicTree

FRONT = '---\nclassification: "public"\ntlp: "TLP:CLEAR"\n---\n'
DIGEST = "sha256:" + "ab" * 32
REJECTED_WORDS = (
    "w:hidden",
    "v:hidden@published",
    "Hidden Work Title",
    "w:secret",
    "v:secret@published",
    "Secret Work Title",
    "notes/leaky.md",
    "notes/bare.md",
    "Private Island Title",
    "Leaky Island Title",
    "islands/broken",
)


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def card_yaml(
    short: str,
    title: str,
    *,
    added: str = "2026-12-01",
    classification: str = "public",
    tlp: str = "TLP:CLEAR",
    distribution: str | None = None,
    original: bool = False,
) -> str:
    version: dict[str, object] = {
        "id": f"v:{short}@published",
        "type": "published",
        "label": "published",
    }
    if distribution is not None:
        version["distribution"] = distribution
    if original:
        version["pdf_url"] = f"https://example.org/{short}.pdf"
        version["distribution_basis"] = {
            "license": "CC-BY-4.0",
            "url": "https://example.org/license",
            "date": "2026-12-01",
            "decided_by": "reviewer",
        }
        version["files"] = [
            {
                "sha256": DIGEST,
                "size": 123456,
                "media_type": "application/pdf",
                "source": "https://example.org/origin.pdf",
                "retrieved": "2026-12-01",
            }
        ]
    return yaml.safe_dump(
        {
            "schema": 1,
            "id": f"w:{short}",
            "title": title,
            "status": "candidate",
            "classification": classification,
            "tlp": tlp,
            "added": added,
            "versions": [version],
        }
    )


def island_yaml(title: str, sources: list[str], **extra: object) -> str:
    return yaml.safe_dump(
        {
            "title": title,
            "question": "Why?",
            "kind": "once",
            "status": "active",
            "created": "2026-12-01",
            "sources": sources,
            **extra,
        }
    )


def fill(root: Path, *, with_hidden: bool = True) -> None:
    write(
        root / "sources" / "ok.yaml",
        card_yaml(
            "ok", "Open Work Title", original=True, distribution="open-license"
        ),
    )
    write(
        root / "sources" / "two.yaml",
        card_yaml("two", "Second Open Title", added="2026-12-02"),
    )
    if with_hidden:
        write(
            root / "sources" / "hidden.yaml",
            card_yaml(
                "hidden",
                "Hidden Work Title",
                added="2026-12-03",
                distribution="none",
            ),
        )
        write(
            root / "sources" / "secret.yaml",
            card_yaml(
                "secret",
                "Secret Work Title",
                added="2026-12-04",
                classification="secret",
                tlp="TLP:RED",
            ),
        )
    write(root / "notes" / "open.md", FRONT + "A claim [@w:ok, p.1].\n")
    write(root / "notes" / "bare.md", "No labels [@w:ok].\n")
    write(root / "notes" / "leaky.md", FRONT + "A claim [@w:hidden].\n")
    write(
        root / "islands" / "shown" / "island.yaml",
        island_yaml(
            "Shown Island Title", ["w:ok"], notes=["notes/open.md"], public=True
        ),
    )
    write(
        root / "islands" / "private" / "island.yaml",
        island_yaml("Private Island Title", ["w:ok"], notes=["notes/open.md"]),
    )
    write(
        root / "islands" / "leaky" / "island.yaml",
        island_yaml(
            "Leaky Island Title",
            ["w:hidden"],
            notes=["notes/open.md"],
            public=True,
        ),
    )
    write(root / "islands" / "broken" / "island.yaml", "title: [unclosed\n")


class NoNetwork:
    """An HTTP client that fails the test on any call."""

    def get(self, url: str, *, accept: str = "*/*") -> Response:
        raise AssertionError("export-public must not use the network")


def run(root: Path, *argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    status = main(
        ["--notes", str(root), *argv],
        stdout=out,
        stderr=err,
        http=NoNetwork(),
    )
    return status, out.getvalue(), err.getvalue()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "notes-repo"
    fill(root)
    return root


def tree(folder: Path) -> dict[str, bytes]:
    return {
        p.relative_to(folder).as_posix(): p.read_bytes()
        for p in sorted(folder.rglob("*"))
        if p.is_file()
    }


def export(repo: Path, out: Path, *extra: str) -> tuple[int, str, str]:
    return run(repo, "export-public", "--out", str(out), *extra)


def data_files(out: Path) -> dict[str, bytes]:
    return {n: b for n, b in tree(out).items() if n.startswith("data/")}


def land_of(out: Path) -> dict:
    return json.loads((out / "data" / "land.json").read_text("utf-8"))


@pytest.mark.usefixtures("example_config")
def test_export_writes_the_allowed_content(repo: Path, tmp_path: Path) -> None:
    out = tmp_path / "site"
    status, stdout, err = export(repo, out)
    assert status == 0, err
    found = tree(out)
    assert "index.html" in found
    assert "data/land.json" in found
    assert "data/sky.json" in found
    assert "data/cards/w_ok.json" in found
    assert "data/cards/w_two.json" in found
    assert "data/notes/notes/open.md.json" in found
    assert "data/islands/shown.json" in found
    assert not any("hidden" in n or "secret" in n for n in found)
    assert str(tmp_path) not in stdout
    note = json.loads(found["data/notes/notes/open.md.json"])
    assert "A claim" in note["text"]


@pytest.mark.usefixtures("example_config")
def test_rejected_items_never_appear(repo: Path, tmp_path: Path) -> None:
    out = tmp_path / "site"
    status, stdout, err = export(repo, out)
    assert status == 0, err
    for name, data in tree(out).items():
        body = data.decode("utf-8", errors="ignore")
        for word in REJECTED_WORDS:
            assert word not in body, f"{word!r} is in {name}"
        for word in ("hidden", "secret", "leaky"):
            assert word not in name
    for word in REJECTED_WORDS:
        assert word not in stdout
    # The card that the filter rejected is not a house, an island card, or
    # a citation of any output.
    ids = {h["id"] for h in land_of(out)["houses"]}
    assert ids == {"w:ok", "w:two"}
    sky = json.loads((out / "data" / "sky.json").read_text("utf-8"))
    assert [i["code"] for i in sky["islands"]] == ["shown"]


@pytest.mark.usefixtures("example_config")
def test_layout_not_relaid(repo: Path, tmp_path: Path) -> None:
    from csarc_skypiea.config import load_config

    out = tmp_path / "site"
    assert export(repo, out)[0] == 0
    config = load_config()
    full = workspace_land(repo, config.select_workspace(), [])
    spots = {h["id"]: (h["x"], h["z"], h["angle"]) for h in full["houses"]}
    assert len(spots) == 4
    public = land_of(out)
    assert public["houses"]
    for house in public["houses"]:
        assert (house["x"], house["z"], house["angle"]) == spots[house["id"]]
    assert [h["order"] for h in public["houses"]] == [0, 1]


@pytest.mark.usefixtures("example_config")
def test_layout_leaks_no_hidden_count_or_position(
    repo: Path, tmp_path: Path
) -> None:
    """The land is the same with or without the rejected cards."""
    other = tmp_path / "other-repo"
    fill(other, with_hidden=False)
    # The hidden cards of the first repository only exist there; the other
    # has none, so its notes and islands that name them are not allowed.
    for name in ("leaky", "private", "broken"):
        shutil_rmtree(other / "islands" / name)
    (other / "notes" / "leaky.md").unlink()
    first, second = tmp_path / "a", tmp_path / "b"
    assert export(repo, first)[0] == 0
    assert run(other, "export-public", "--out", str(second))[0] == 0
    assert (first / "data" / "land.json").read_bytes() == (
        second / "data" / "land.json"
    ).read_bytes()


def shutil_rmtree(path: Path) -> None:
    import shutil

    shutil.rmtree(path)


@pytest.mark.usefixtures("example_config")
def test_path_leak(repo: Path, tmp_path: Path) -> None:
    out = tmp_path / "site"
    assert export(repo, out)[0] == 0
    for name, data in tree(out).items():
        body = data.decode("utf-8", errors="ignore")
        assert str(tmp_path) not in body, name
        assert str(repo) not in body, name
        assert str(Path.home()) not in body, name
        assert "notes-repo" not in body, name
    # Only the hash and the link of an allowed original are there.
    card = json.loads((out / "data/cards/w_ok.json").read_text("utf-8"))
    original = card["versions"][0]["original"]
    assert original["sha256"] == [DIGEST]
    assert original["link"] == "https://example.org/ok.pdf"
    blob = (out / "data/cards/w_ok.json").read_text("utf-8")
    for word in ("123456", "application/pdf", "origin.pdf", "retrieved"):
        assert word not in blob
    houses = {h["id"]: h for h in land_of(out)["houses"]}
    assert not {"files", "stored", "rooms", "queue", "warnings"} & set(
        houses["w:ok"]
    )


@pytest.mark.usefixtures("example_config")
def test_original_only_for_an_allowed_version(
    repo: Path, tmp_path: Path
) -> None:
    out = tmp_path / "site"
    assert export(repo, out)[0] == 0
    two = json.loads((out / "data/cards/w_two.json").read_text("utf-8"))
    assert two["versions"][0]["original"] is None
    assert two["versions"][0]["distribution"] == "note-only"


@pytest.mark.usefixtures("example_config")
def test_path_leak_in_an_allowed_note_fails(repo: Path, tmp_path: Path) -> None:
    write(
        repo / "notes" / "paths.md",
        FRONT + f"See {repo}/sources [@w:ok].\n",
    )
    out = tmp_path / "site"
    status, _, err = export(repo, out)
    assert status == 1
    assert "public boundary check failed" in err
    assert str(repo) not in err
    assert not out.exists()


@pytest.mark.usefixtures("example_config")
def test_non_empty_folder_refused(repo: Path, tmp_path: Path) -> None:
    out = tmp_path / "site"
    write(out / "mine.txt", "keep")
    status, _, err = export(repo, out)
    assert status == 1
    assert "not empty" in err
    assert tree(out) == {"mine.txt": b"keep"}
    # --replace does not help a folder that has no manifest.
    status, _, err = export(repo, out, "--replace")
    assert status == 1
    assert tree(out) == {"mine.txt": b"keep"}


@pytest.mark.usefixtures("example_config")
def test_empty_folder_is_used(repo: Path, tmp_path: Path) -> None:
    out = tmp_path / "site"
    out.mkdir()
    assert export(repo, out)[0] == 0
    assert (out / MANIFEST).is_file()


@pytest.mark.usefixtures("example_config")
def test_replace_only_own_files(repo: Path, tmp_path: Path) -> None:
    out = tmp_path / "site"
    assert export(repo, out)[0] == 0
    write(out / "mine.txt", "keep")
    write(out / "data" / "mine.json", "keep too")
    # Without --replace the folder is refused.
    assert export(repo, out)[0] == 1
    # Make the second export differ: a note goes away.
    (repo / "notes" / "open.md").unlink()
    write(repo / "notes" / "open.md", FRONT + "A new claim [@w:ok].\n")
    status, _, err = export(repo, out, "--replace")
    assert status == 0, err
    found = tree(out)
    assert found["mine.txt"] == b"keep"
    assert found["data/mine.json"] == b"keep too"
    note = json.loads(found["data/notes/notes/open.md.json"])
    assert "A new claim" in note["text"]
    listed = {f["path"] for f in json.loads(found[MANIFEST])["files"]}
    assert listed <= set(found)
    assert "mine.txt" not in listed


@pytest.mark.usefixtures("example_config")
def test_replace_removes_a_file_that_is_no_longer_exported(
    repo: Path, tmp_path: Path
) -> None:
    out = tmp_path / "site"
    assert export(repo, out)[0] == 0
    assert (out / "data/islands/shown.json").is_file()
    write(
        repo / "islands" / "shown" / "island.yaml",
        island_yaml("Shown Island Title", ["w:ok"], notes=["notes/open.md"]),
    )
    assert export(repo, out, "--replace")[0] == 0
    assert not (out / "data/islands/shown.json").exists()
    assert not (out / "data/islands").exists()


@pytest.mark.usefixtures("example_config")
def test_replace_refuses_a_changed_or_foreign_manifest_entry(
    repo: Path, tmp_path: Path
) -> None:
    out = tmp_path / "site"
    assert export(repo, out)[0] == 0
    (out / "data/land.json").write_text("edited", encoding="utf-8")
    before = tree(out)
    status, _, err = export(repo, out, "--replace")
    assert status == 1
    assert "changed after the export" in err
    assert tree(out) == before


@pytest.mark.usefixtures("example_config")
def test_replace_refuses_a_manifest_path_outside_the_folder(
    repo: Path, tmp_path: Path
) -> None:
    victim = tmp_path / "victim.txt"
    victim.write_text("keep", encoding="utf-8")
    out = tmp_path / "site"
    out.mkdir()
    sha = hashlib.sha256(b"keep").hexdigest()
    write(
        out / MANIFEST,
        json.dumps({"files": [{"path": "../victim.txt", "sha256": sha}]}),
    )
    status, _, err = export(repo, out, "--replace")
    assert status == 1
    assert "outside the folder" in err
    assert victim.read_text("utf-8") == "keep"


@pytest.mark.usefixtures("example_config")
def test_boundary_failure_removes_the_output(
    repo: Path, tmp_path: Path
) -> None:
    # An allowed note names a rejected card: the filter lets the note
    # through, but the boundary check finds the rejected ID in its text.
    write(repo / "notes" / "names.md", FRONT + "See [@w:secret].\n")
    out = tmp_path / "site"
    status, stdout, err = export(repo, out)
    assert status == 1
    assert "public boundary check failed" in err
    assert "w:secret" not in err + stdout
    assert not out.exists()


@pytest.mark.usefixtures("example_config")
def test_boundary_failure_keeps_an_existing_empty_folder(
    repo: Path, tmp_path: Path
) -> None:
    write(repo / "notes" / "names.md", FRONT + "See [@w:secret].\n")
    out = tmp_path / "site"
    out.mkdir()
    assert export(repo, out)[0] == 1
    assert tree(out) == {}
    assert out.is_dir()


@pytest.mark.usefixtures("example_config")
def test_boundary_failure_on_a_rejected_title(
    repo: Path, tmp_path: Path
) -> None:
    write(
        repo / "notes" / "names.md",
        FRONT + "The Secret Work Title is odd [@w:ok].\n",
    )
    out = tmp_path / "site"
    assert export(repo, out)[0] == 1
    assert not out.exists()


@pytest.mark.usefixtures("example_config")
def test_manifest_lists_what_was_allowed_and_why(
    repo: Path, tmp_path: Path
) -> None:
    out = tmp_path / "site"
    assert export(repo, out)[0] == 0
    manifest = json.loads((out / MANIFEST).read_text("utf-8"))
    allowed = {(a["kind"], a["id"]): a["reasons"] for a in manifest["allowed"]}
    assert ("card", "w:ok") in allowed
    assert ("island", "shown") in allowed
    assert ("note", "notes/open.md") in allowed
    assert all(reasons for reasons in allowed.values())
    for entry in manifest["files"]:
        data = (out / entry["path"]).read_bytes()
        assert entry["sha256"] == hashlib.sha256(data).hexdigest()
    assert MANIFEST not in {f["path"] for f in manifest["files"]}
    assert "rejected" not in json.dumps(manifest)


@pytest.mark.usefixtures("example_config")
def test_export_is_deterministic(repo: Path, tmp_path: Path) -> None:
    first, second = tmp_path / "a", tmp_path / "b"
    assert export(repo, first)[0] == 0
    assert export(repo, second)[0] == 0
    assert tree(first) == tree(second)


@pytest.mark.usefixtures("example_config")
def test_export_needs_no_network_and_writes_no_notes_file(
    repo: Path, tmp_path: Path
) -> None:
    before = tree(repo)
    out = tmp_path / "site"
    assert export(repo, out)[0] == 0  # NoNetwork raises on any call
    assert tree(repo) == before


@pytest.mark.usefixtures("example_config")
def test_options_are_checked(repo: Path, tmp_path: Path) -> None:
    out = tmp_path / "site"
    assert run(repo, "export-public")[0] == 1
    assert run(repo, "export-public", "--replace")[0] == 1
    assert export(repo, out, "--dry-run")[0] == 1
    assert not out.exists()
    assert run(repo, "export-public", "--dry-run")[0] == 0


@pytest.mark.usefixtures("example_config")
def test_roads_and_radius_stop_at_the_allowed_houses(
    repo: Path, tmp_path: Path
) -> None:
    """A topic's road and the radius do not reach out to a rejected card."""
    topics = {"topics": [{"id": "all", "name": "All"}]}
    other = tmp_path / "other-repo"
    fill(other, with_hidden=False)
    for name in ("leaky", "private", "broken"):
        shutil_rmtree(other / "islands" / name)
    (other / "notes" / "leaky.md").unlink()
    names = {
        repo: ["w:ok", "w:two", "w:hidden", "w:secret"],
        other: ["w:ok", "w:two"],
    }
    for root, ids in names.items():
        write(
            root / "topics.yaml",
            yaml.safe_dump({**topics, "assign": {i: ["all"] for i in ids}}),
        )
    first, second = tmp_path / "a", tmp_path / "b"
    assert export(repo, first)[0] == 0
    assert run(other, "export-public", "--out", str(second))[0] == 0
    assert land_of(first)["roads"], "the topic has a road"
    assert (first / "data/land.json").read_bytes() == (
        second / "data/land.json"
    ).read_bytes()


def _many_cards(count: int) -> list[SourceCard]:
    return [
        SourceCard(
            id=f"w:c{n:04d}",
            title="Fake Title",
            status="candidate",
            classification="public",
            tlp="TLP:CLEAR",
            added=f"2026-11-{1 + n * 28 // count:02d}",
        )
        for n in range(count)
    ]


def _land(cards: list[SourceCard]) -> dict:
    tree = TopicTree((Topic("all", "All"),), {c.id: ("all",) for c in cards})
    return build_land(
        cards,
        [],
        tree,
        workspace="solo",
        levels=("public", "secret"),
        stored=lambda _: False,
        marks={},
    )


def test_road_and_radius_stop_at_the_last_allowed_house() -> None:
    """Rejected cards far out leave no trace in the road or the radius."""
    cards = _many_cards(400)
    full = _land(cards)
    kept = cards[:200]
    alone = _land(kept)
    assert full["radius"] > alone["radius"], "the test needs far cards"
    ids = {c.id for c in kept}
    public = public_land(full, ids, [])
    expected = public_land(alone, ids, [])
    assert public == expected
    assert public["radius"] == alone["radius"]
    assert public["roads"] == alone["roads"]


def _island(code: str, source: str) -> Island:
    return Island(
        code=code,
        title="Fake Island",
        question="Why?",
        kind="once",
        status="active",
        created="2026-12-01",
        sources=[IslandSource(source)],
    )


def test_sky_ignores_rejected_far_cards() -> None:
    """The public sky is drawn from allowed items, not from the full land."""
    cards = _many_cards(400)
    kept = cards[:200]
    ids = {c.id for c in kept}
    islands = [_island("one", "w:c0000"), _island("two", "w:c0100")]
    with_far = public_land(_land(cards), ids, [])
    without = public_land(_land(kept), ids, [])
    assert with_far == without
    assert text(public_sky(islands, [], with_far)) == text(
        public_sky(islands, [], without)
    )
    # The full land is wider, so a sky drawn over it would differ.
    assert _land(cards)["radius"] > with_far["radius"]
    full = public_sky(islands, [], _land(cards))
    assert text(full) != text(public_sky(islands, [], with_far))


@pytest.mark.usefixtures("example_config")
def test_sky_is_the_same_without_rejected_items(
    repo: Path, tmp_path: Path
) -> None:
    other = tmp_path / "other-repo"
    fill(other, with_hidden=False)
    for name in ("leaky", "private", "broken"):
        shutil_rmtree(other / "islands" / name)
    (other / "notes" / "leaky.md").unlink()
    first, second = tmp_path / "a", tmp_path / "b"
    assert export(repo, first)[0] == 0
    assert run(other, "export-public", "--out", str(second))[0] == 0
    assert (first / "data/sky.json").read_bytes() == (
        second / "data/sky.json"
    ).read_bytes()


@pytest.mark.usefixtures("example_config")
def test_topic_with_only_rejected_cards_is_dropped(
    repo: Path, tmp_path: Path
) -> None:
    write(
        repo / "topics.yaml",
        yaml.safe_dump(
            {
                "topics": [
                    {"id": "lonelytopic", "name": "Lonely Hidden Name"},
                    {"id": "livetopic", "name": "Live Name"},
                ],
                "assign": {
                    "w:hidden": ["lonelytopic"],
                    "w:secret": ["lonelytopic"],
                    "w:ok": ["livetopic"],
                },
            }
        ),
    )
    out = tmp_path / "site"
    status, _, err = export(repo, out)
    assert status == 0, err
    for name, data in tree(out).items():
        body = data.decode("utf-8", errors="ignore")
        assert "lonelytopic" not in body, name
        assert "Lonely Hidden Name" not in body, name
    land = land_of(out)
    assert [t["id"] for t in land["topics"]] == ["livetopic"]
    assert [r["topic"] for r in land["roads"]] == [0]
    topics = {h["id"]: h["topic"] for h in land["houses"]}
    assert topics == {"w:ok": 0, "w:two": None}


def test_kept_topics_are_numbered_again() -> None:
    topics = [
        {"id": "dead", "parent": None},
        {"id": "live", "parent": None},
        {"id": "sub", "parent": 1},
        {"id": "deadsub", "parent": 1},
    ]
    roads = [
        {"topic": i, "parent": t["parent"], "points": [[0, 0], [1, 0]]}
        for i, t in enumerate(topics)
    ]
    houses = [{"id": "w:a", "topic": 2}, {"id": "w:b", "topic": None}]
    kept, new_roads, new_houses = keep_topics(topics, roads, houses)
    assert kept == [
        {"id": "live", "parent": None},
        {"id": "sub", "parent": 0},
    ]
    assert [(r["topic"], r["parent"]) for r in new_roads] == [
        (0, None),
        (1, 0),
    ]
    assert [h["topic"] for h in new_houses] == [1, None]


def _crowd(root: Path, rejected: int) -> None:
    for n in range(20):
        write(
            root / "sources" / f"a{n:03d}.yaml",
            card_yaml(f"a{n:03d}", f"Open Title {n}"),
        )
    for n in range(rejected):
        write(
            root / "sources" / f"r{n:03d}.yaml",
            card_yaml(
                f"r{n:03d}",
                f"Rejected Title {n}",
                added="2026-12-20",
                classification="secret",
                tlp="TLP:RED",
            ),
        )
    write(
        root / "topics.yaml",
        yaml.safe_dump(
            {
                "topics": [{"id": "far", "name": "Far Topic"}],
                "assign": {f"w:r{n:03d}": ["far"] for n in range(rejected)},
            }
        ),
    )
    write(root / "notes" / "open.md", FRONT + "A claim [@w:a000].\n")
    for code, source in (("one", "w:a000"), ("two", "w:a005")):
        write(
            root / "islands" / code / "island.yaml",
            island_yaml(
                f"Island {code}", [source], notes=["notes/open.md"], public=True
            ),
        )


@pytest.mark.usefixtures("example_config")
def test_export_of_a_crowded_land_ignores_far_rejected_cards(
    tmp_path: Path,
) -> None:
    from csarc_skypiea.config import load_config

    crowded, plain = tmp_path / "crowded", tmp_path / "plain"
    _crowd(crowded, 1500)
    _crowd(plain, 0)
    workspace = load_config().select_workspace()
    wide = workspace_land(crowded, workspace, [])["radius"]
    assert wide > workspace_land(plain, workspace, [])["radius"]
    first, second = tmp_path / "a", tmp_path / "b"
    assert export(crowded, first)[0] == 0
    assert export(plain, second)[0] == 0
    for name in ("data/sky.json", "data/land.json"):
        assert (first / name).read_bytes() == (second / name).read_bytes()
