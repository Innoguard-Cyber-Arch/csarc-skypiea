import hashlib
import io
import itertools
import json
import math
import re
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from conftest import FIXTURES, FakeHttp, make_pages_pdf

from csarc_skypiea.cards import CardRepository, FileRecord, SourceCard, Version
from csarc_skypiea.check import Report
from csarc_skypiea.cli import main
from csarc_skypiea.config import _LEVEL_NAME
from csarc_skypiea.islands import CARD_ID, Island, IslandSource
from csarc_skypiea.layout import (
    CELL,
    HOUSE,
    ROAD,
    SCHEMA,
    TOWN_HALL,
    build_layout,
    check_marks,
    dump_layout,
    schema_text,
)
from csarc_skypiea.notes import Citation, Note
from csarc_skypiea.store import Classification, ContentStore, LocalBackend

Run = Callable[..., tuple[int, str, str]]
LEVELS = ("public", "personal", "private", "secret")
PDF = make_pages_pdf(["first page", "second page"])
LABELS = '---\nclassification: "secret"\ntlp: "TLP:RED"\n---\n'
GOLDEN = FIXTURES / "layout" / "workspace.json"
# The sha256 of the golden files. Change them only with a reviewed change
# of the layout, never to make a test pass.
GOLDEN_SHA256 = (
    "ce1d5fb6221afaff98fe1ee14d33009257b56499e438857ce1be6e2ccf114b0a"
)
LARGE_SHA256 = (
    "1a9066a31825a16a73dadc91c7fbd548173202880b6a8272383431a37ee78d1b"
)
README = Path(__file__).parent.parent / "README.md"
TOPICS = (
    "attacks",
    "attacks/injection",
    "attacks/jailbreak",
    "defenses",
    "defenses/filters",
    "evaluation",
    "governance",
    "datasets",
    "models",
)


# Synthetic data.


@pytest.fixture
def notes(tmp_path: Path) -> Path:
    path = tmp_path / "notes-repo"
    path.mkdir()
    return path


@pytest.fixture
def store(isolated_home: Path) -> ContentStore:
    """The 'solo-local' store of the example configuration."""
    root = isolated_home / "stores" / "solo"
    return ContentStore(
        "solo-local", LocalBackend(root), Classification(LEVELS), "secret"
    )


@pytest.fixture
def cli(example_config: Path, notes: Path) -> Run:
    del example_config

    def run(*argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        status = main(
            ["--notes", str(notes), *argv],
            stdout=out,
            stderr=err,
            http=FakeHttp(),
        )
        return status, out.getvalue(), err.getvalue()

    return run


def make_card(
    short: str,
    title: str,
    *,
    level: str = "personal",
    digest: str | None = None,
    status: str | None = None,
    manual_reason: str | None = None,
    fetch_status: str | None = None,
) -> SourceCard:
    files = []
    if digest:
        files.append(
            FileRecord(
                digest,
                len(PDF),
                "application/pdf",
                "scan:x.pdf",
                "2026-12-07T00:00:00Z",
            )
        )
    versions = [
        Version(f"v:{short}@published", "published", "published", files=files)
    ]
    if fetch_status:
        versions.append(
            Version(
                f"v:{short}@preprint",
                "preprint",
                "preprint",
                fetch_status=fetch_status,
            )
        )
    return SourceCard(
        id=f"w:{short}",
        title=title,
        status=status or ("downloaded" if digest else "candidate"),
        classification=level,
        tlp="TLP:GREEN",
        added="2026-12-07",
        identifiers={"doi": f"10.5555/{short}"},
        versions=versions,
        manual_reason=manual_reason,
    )


def write(notes: Path, relative: str, text: str) -> None:
    path = notes / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def write_island(notes: Path, code: str, data: dict[str, Any]) -> None:
    write(notes, f"islands/{code}/island.yaml", yaml.safe_dump(data))


ISLAND = {
    "title": "Secret island title",
    "question": "What is the secret research question?",
    "kind": "once",
    "status": "active",
    "created": "2026-12-01",
}
SECRET_TEXT = (
    "Secret island title",
    "What is the secret research question?",
    "Secret work title",
    "Hidden topic",
)


@pytest.fixture
def workspace(notes: Path, store: ContentStore) -> Path:
    """Three islands with every house state, a bridge, and notes."""
    digest = store.put_bytes(PDF, level="secret").address
    cards = [
        make_card("alpha-2024", "Secret work title one", digest=digest),
        make_card("beta-2023", "Another secret work title"),
        make_card(
            "gamma-2022",
            "Paywalled secret work title",
            status="manual-download",
            manual_reason="paywall",
        ),
        make_card(
            "delta-2021",
            "Blocked secret work title",
            digest=digest,
            fetch_status="fetch-blocked",
        ),
        make_card("eps-2020", "Top secret work title", level="secret"),
        make_card("zeta-2019", "Wrong level work title", level="unknown"),
    ]
    for card in cards:
        CardRepository(notes).save(card)
    write_island(
        notes,
        "pi",
        ISLAND
        | {
            "kind": "long",
            "review_every": 30,
            "topics": [{"Hidden topic": ["injection"]}, "defenses"],
            "sources": [
                {"id": "w:alpha-2024", "topic": "Hidden topic/injection"},
                {"id": "w:beta-2023", "topic": "Hidden topic"},
                "w:gamma-2022",
                {"id": "w:delta-2021", "topic": "defenses"},
                {"id": "w:eps-2020", "topic": "defenses"},
                {"id": "w:zeta-2019", "topic": "not in the tree"},
                "w:renamed-2024",
            ],
        },
    )
    write_island(
        notes,
        "jb",
        ISLAND
        | {
            "sources": [
                {"id": "w:alpha-2024", "topic": "attacks/jailbreak"},
                {"id": "w:beta-2023", "topic": "attacks"},
                "w:delta-2021",
            ]
        },
    )
    write_island(
        notes,
        "old",
        ISLAND
        | {
            "status": "archived",
            "topics": ["surveys"],
            "sources": [{"id": "w:beta-2023", "topic": "not in the tree"}],
        },
    )
    write(
        notes,
        "islands/pi/a.md",
        LABELS + "Claim [@w:alpha-2024; @v:alpha-2024@published, p.1].\n",
    )
    write(
        notes,
        "islands/pi/b.md",
        LABELS + "Claim [@v:alpha-2024@published; @w:delta-2021].\n",
    )
    write(notes, "notes/c.md", LABELS + "Elsewhere [@w:beta-2023].\n")
    return notes


def layout_of(cli: Run, *argv: str) -> dict[str, Any]:
    status, out, err = cli("layout", *argv)
    assert status == 0, err
    return json.loads(out)


def island(document: dict[str, Any], code: str) -> dict[str, Any]:
    return next(i for i in document["islands"] if i["code"] == code)


def houses(document: dict[str, Any], code: str) -> dict[str, dict[str, Any]]:
    return {h["id"]: h for h in island(document, code)["houses"]}


def synthetic(code: str, count: int, topics: tuple[str, ...]) -> Island:
    """An island of ``count`` cards; every tenth card has no topic."""
    sources = [
        IslandSource(
            f"w:{code}-{n:04d}",
            None if n % 10 == 0 else topics[n * 7 % len(topics)],
        )
        for n in range(count)
    ]
    return Island(
        code, "T", "Q", "long", "active", "2026-12-01", sources, None, 30
    )


def lay_out(*islands: Island, max_level: str | None = None) -> dict[str, Any]:
    return build_layout(
        islands,
        [],
        [],
        workspace="solo",
        levels=LEVELS,
        stored=lambda _: False,
        marks={},
        max_level=max_level,
    )


# AC1: islands, roads, forks, the ring road, the archipelago, and bridges.


@pytest.mark.usefixtures("workspace")
def test_island_has_a_town_hall_roads_forks_and_a_ring_road(cli: Run) -> None:
    pi = island(layout_of(cli), "pi")
    roads = {road["topic"]: road for road in pi["roads"]}
    # Topics in the order of 'island show': Hidden topic, its injection
    # subtopic, defenses.
    assert sorted(roads) == [0, 1, 2]
    for root in (roads[0], roads[2]):
        assert root["parent"] is None
        start = root["points"][0]
        assert math.hypot(*start) == pytest.approx(TOWN_HALL, abs=1e-3)
    fork = roads[1]
    assert fork["parent"] == 0
    assert fork["points"][0] == roads[0]["points"][-1]
    by_id = {h["id"]: h for h in pi["houses"]}
    ring = pi["ring_road"]
    for card in ("w:gamma-2022", "w:zeta-2019", "w:renamed-2024"):
        assert by_id[card]["topic"] is None
        assert TOWN_HALL < math.hypot(by_id[card]["x"], by_id[card]["z"]) < ring
    assert by_id["w:alpha-2024"]["topic"] == 1
    assert by_id["w:beta-2023"]["topic"] == 0
    assert by_id["w:delta-2021"]["topic"] == 2
    for house in pi["houses"]:
        if house["topic"] is not None:
            assert math.hypot(house["x"], house["z"]) > ring
        assert math.hypot(house["x"], house["z"]) < pi["radius"]


def test_topics_grow_from_the_cards_without_a_tree() -> None:
    document = lay_out(synthetic("a", 40, ("b/c", "a")))
    roads = {r["topic"]: r for r in document["islands"][0]["roads"]}
    # Sorted paths: a, b, b/c.
    assert {t: r["parent"] for t, r in roads.items()} == {
        0: None,
        1: None,
        2: 1,
    }


def test_island_size_grows_with_its_cards() -> None:
    small = lay_out(synthetic("a", 20, TOPICS))["islands"][0]
    large = lay_out(synthetic("a", 200, TOPICS))["islands"][0]
    assert small["cards"] == 20
    assert large["cards"] == 200
    assert small["radius"] < large["radius"]


@pytest.mark.usefixtures("workspace")
def test_shared_cards_make_a_bridge(cli: Run) -> None:
    document = layout_of(cli)
    assert [i["code"] for i in document["islands"]] == ["jb", "pi"]
    (bridge,) = document["bridges"]
    assert bridge["islands"] == ["jb", "pi"]
    assert bridge["cards"] == ["w:alpha-2024", "w:beta-2023", "w:delta-2021"]
    first, second = island(document, "jb"), island(document, "pi")
    for end, owner in ((bridge["from"], first), (bridge["to"], second)):
        distance = math.dist(end, owner["center"])
        assert distance == pytest.approx(owner["radius"], abs=1e-2)


def test_islands_do_not_touch() -> None:
    document = lay_out(
        *(synthetic(f"i{n}", 10 + 40 * n, TOPICS) for n in range(6))
    )
    islands = document["islands"]
    for n, first in enumerate(islands):
        for second in islands[n + 1 :]:
            gap = math.dist(first["center"], second["center"])
            assert gap >= first["radius"] + second["radius"]


def segments(road: dict[str, Any]) -> Iterator[tuple[list[float], ...]]:
    points = road["points"]
    yield from itertools.pairwise(points)


def to_segment(p: list[float], a: list[float], b: list[float]) -> float:
    (px, pz), (ax, az), (bx, bz) = p, a, b
    dx, dz = bx - ax, bz - az
    length = dx * dx + dz * dz
    t = 0.0 if length == 0 else ((px - ax) * dx + (pz - az) * dz) / length
    t = max(0.0, min(1.0, t))
    return math.hypot(px - ax - t * dx, pz - az - t * dz)


def test_houses_stay_off_each_other_and_off_the_roads() -> None:
    pi = lay_out(synthetic("a", 320, TOPICS))["islands"][0]
    places = [[h["x"], h["z"]] for h in pi["houses"]]
    nearest = min(
        math.dist(a, b) for n, a in enumerate(places) for b in places[n + 1 :]
    )
    assert nearest >= 0.99 * CELL
    clearance = ROAD / 2 + HOUSE * math.sqrt(2) / 2
    for place in places:
        assert abs(math.hypot(*place) - pi["ring_road"]) >= clearance
        for road in pi["roads"]:
            for a, b in segments(road):
                assert to_segment(place, a, b) >= clearance - 0.01


# AC2: house states, rooms, and citing notes; no titles in the layout.


@pytest.mark.usefixtures("workspace")
def test_houses_carry_state_rooms_and_citing_notes(cli: Run) -> None:
    pi = houses(layout_of(cli), "pi")
    alpha = pi["w:alpha-2024"]
    assert (alpha["state"], alpha["files"], alpha["stored"]) == ("stored", 1, 1)
    assert alpha["citing_notes"] == 2
    assert alpha["rooms"] == [
        {"id": "v:alpha-2024@published", "state": "stored", "reason": None}
    ]
    beta = pi["w:beta-2023"]
    # notes/c.md cites beta, but it is not a note of the island.
    assert (beta["state"], beta["citing_notes"]) == ("empty", 0)
    gamma = pi["w:gamma-2022"]
    assert (gamma["state"], gamma["queue"]) == ("queued", "paywall")
    delta = pi["w:delta-2021"]
    assert (delta["state"], delta["citing_notes"]) == ("stored", 1)
    assert delta["rooms"] == [
        {"id": "v:delta-2021@published", "state": "stored", "reason": None},
        {
            "id": "v:delta-2021@preprint",
            "state": "queued",
            "reason": "fetch-blocked",
        },
    ]
    missing = pi["w:renamed-2024"]
    assert (missing["state"], missing["missing"], missing["rooms"]) == (
        "warning",
        True,
        [],
    )
    # check: the level is unknown, and the topic is not in the tree.
    zeta = pi["w:zeta-2019"]
    assert (zeta["state"], zeta["warnings"]) == ("warning", 2)


@pytest.mark.usefixtures("workspace")
def test_check_problems_count_only_on_their_island(cli: Run) -> None:
    document = layout_of(cli, "--all")
    # The topic warning is about the entry of beta on 'old' only.
    assert houses(document, "old")["w:beta-2023"]["warnings"] == 1
    assert houses(document, "pi")["w:beta-2023"]["warnings"] == 0
    assert houses(document, "jb")["w:beta-2023"]["warnings"] == 0
    assert houses(document, "pi")["w:renamed-2024"]["warnings"] == 1


def test_check_marks_read_every_kind_of_card_problem() -> None:
    islands = [
        Island(
            "pi",
            "T",
            "Q",
            "once",
            "active",
            "2026-12-01",
            [IslandSource("w:a"), IslandSource("w:b"), IslandSource("w:c")],
        ),
        Island(
            "jb",
            "T",
            "Q",
            "once",
            "active",
            "2026-12-01",
            [IslandSource("w:a")],
        ),
    ]
    report = Report(
        errors=[
            "sources/a.yaml: classification: 'x' is not a level",
            "islands/pi/island.yaml: sources[2]: 'w:c' has no source card",
            "islands/pi/island.yaml: sources[9]: out of range",
            "notes/n.md:3: 'w:a' has no source card or version",
        ],
        warnings=[
            "'w:a' and 'w:b' may be the same work: the titles are similar",
        ],
    )
    assert check_marks(report, islands) == {
        ("pi", "w:a"): 2,
        ("pi", "w:b"): 1,
        ("pi", "w:c"): 1,
        ("jb", "w:a"): 2,
    }


def strings(value: object) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield key
            yield from strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from strings(item)


@pytest.mark.usefixtures("workspace")
def test_layout_has_no_titles_or_other_text(cli: Run) -> None:
    status, out, _ = cli("layout", "--all")
    assert status == 0
    document = json.loads(out)
    keys = {"title", "question", "name", "path", "topic_name", "note"}
    allowed_value = re.compile(r"(w|v):[a-z0-9@._-]+|[a-z0-9._-]+|TLP:[A-Z+]+")
    for text in strings(document):
        assert text not in keys
        assert allowed_value.fullmatch(text), text
    for secret in (*SECRET_TEXT, "injection", "defenses", "notes/", ".md"):
        assert secret not in out


@pytest.mark.usefixtures("workspace")
def test_max_level_leaves_out_higher_cards(cli: Run) -> None:
    document = layout_of(cli)
    pi = houses(document, "pi")
    assert pi["w:eps-2020"]["level"] == "secret"
    # A level the workspace does not know, or a missing card, counts as
    # the highest level.
    assert pi["w:zeta-2019"]["level"] == "secret"
    assert pi["w:renamed-2024"]["level"] == "secret"
    assert (document["max_level"], document["level"]) == ("secret", "secret")
    assert island(document, "pi")["level"] == "secret"
    limited = layout_of(cli, "--max-level", "personal")
    assert limited["max_level"] == "personal"
    assert limited["level"] == "personal"
    assert set(houses(limited, "pi")) == {
        "w:alpha-2024",
        "w:beta-2023",
        "w:gamma-2022",
        "w:delta-2021",
    }
    assert island(limited, "pi")["cards"] == 4
    public = layout_of(cli, "--max-level", "public")
    assert public["level"] is None
    assert public["bridges"] == []
    assert all(i["houses"] == [] for i in public["islands"])


@pytest.mark.usefixtures("workspace")
def test_unknown_max_level_is_refused(cli: Run) -> None:
    status, out, err = cli("layout", "--max-level", "top")
    assert status == 1
    assert out == ""
    assert err.startswith("ERROR: Level 'top' is unknown:")


def test_build_layout_refuses_an_unknown_level() -> None:
    with pytest.raises(ValueError, match="Level 'top' is unknown"):
        lay_out(max_level="top")


# AC3: JSON Schema, schema version, and byte-identical output.


def schema() -> dict[str, Any]:
    return json.loads(schema_text())


TYPES: dict[str, tuple[type, ...]] = {
    "object": (dict,),
    "array": (list,),
    "string": (str,),
    "integer": (int,),
    "number": (int, float),
    "boolean": (bool,),
    "null": (type(None),),
}


def valid(value: object, rule: dict[str, Any], root: dict[str, Any]) -> bool:
    """Return whether ``value`` matches the keywords the schema uses."""
    if "$ref" in rule:
        name = rule["$ref"].removeprefix("#/$defs/")
        if not valid(value, root["$defs"][name], root):
            return False
    if "type" in rule:
        kind = rule["type"]
        if not isinstance(value, TYPES[kind]):
            return False
        if isinstance(value, bool) and kind != "boolean":
            return False
    checks = [
        "const" not in rule or value == rule["const"],
        "enum" not in rule or value in rule["enum"],
        "anyOf" not in rule
        or any(valid(value, r, root) for r in rule["anyOf"]),
    ]
    if isinstance(value, str):
        checks += [
            len(value) >= rule.get("minLength", 0),
            "pattern" not in rule or bool(re.search(rule["pattern"], value)),
        ]
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        checks.append(value >= rule.get("minimum", value))
    if isinstance(value, (list, dict)):
        checks.append(valid_container(value, rule, root))
    return all(checks)


def valid_container(
    value: list[Any] | dict[str, Any],
    rule: dict[str, Any],
    root: dict[str, Any],
) -> bool:
    if isinstance(value, list):
        return (
            rule.get("minItems", 0) <= len(value)
            and len(value) <= rule.get("maxItems", len(value))
            and all(valid(item, rule.get("items", {}), root) for item in value)
        )
    properties = rule.get("properties", {})
    checks = [set(rule.get("required", ())) <= value.keys()]
    for key, item in value.items():
        if key in properties:
            checks.append(valid(item, properties[key], root))
        elif rule.get("additionalProperties") is False:
            checks.append(False)
    return all(checks)


VALIDATOR_KEYWORDS = {
    "$ref",
    "type",
    "const",
    "enum",
    "anyOf",
    "minLength",
    "pattern",
    "minimum",
    "minItems",
    "maxItems",
    "items",
    "required",
    "properties",
    "additionalProperties",
}
ANNOTATIONS = {"$schema", "$id", "$defs", "title", "description"}


def keywords(rule: object) -> set[str]:
    if isinstance(rule, list):
        return set().union(*(keywords(r) for r in rule))
    if not isinstance(rule, dict):
        return set()
    found = set(rule)
    for key, value in rule.items():
        if key in ("properties", "$defs"):
            for child in value.values():
                found |= keywords(child)
        elif isinstance(value, (dict, list)) and key not in (
            "enum",
            "required",
        ):
            found |= keywords(value)
    return found


def test_validator_checks_every_schema_keyword() -> None:
    assert keywords(schema()) <= VALIDATOR_KEYWORDS | ANNOTATIONS


def test_schema_has_a_version_and_matches_the_code() -> None:
    root = schema()
    assert root["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert root["properties"]["schema"]["const"] == SCHEMA == 1
    defs = root["$defs"]
    assert defs["card_id"]["pattern"] == f"^{CARD_ID.pattern}$"
    assert defs["level"]["pattern"] == f"^{_LEVEL_NAME.pattern}$"


@pytest.mark.usefixtures("workspace")
def test_layouts_match_the_schema(cli: Run) -> None:
    for argv in (
        (),
        ("--all",),
        ("--island", "old"),
        ("--max-level", "public"),
    ):
        assert valid(layout_of(cli, *argv), schema(), schema()), argv
    assert valid(lay_out(synthetic("a", 320, TOPICS)), schema(), schema())
    broken = layout_of(cli)
    broken["islands"][0]["houses"][0]["title"] = "A title"
    assert not valid(broken, schema(), schema())


@pytest.mark.usefixtures("workspace")
def test_layout_matches_the_golden_file(cli: Run) -> None:
    status, out, _ = cli("layout", "--all")
    assert status == 0
    data = out.encode("utf-8")
    assert data == GOLDEN.read_bytes()
    assert hashlib.sha256(data).hexdigest() == GOLDEN_SHA256


def test_large_layout_matches_its_sha256() -> None:
    text = dump_layout(
        lay_out(
            synthetic("long", 320, TOPICS),
            synthetic("once", 24, ("attacks", "defenses")),
        )
    )
    assert hashlib.sha256(text.encode("utf-8")).hexdigest() == LARGE_SHA256


@pytest.mark.usefixtures("workspace")
def test_same_input_gives_the_same_bytes(cli: Run, notes: Path) -> None:
    first = cli("layout", "--all")[1]
    assert cli("layout", "--all")[1] == first
    # The order of the inputs does not matter.
    islands = [synthetic("b", 30, TOPICS), synthetic("a", 50, TOPICS)]
    cards = [make_card(f"a-{n:04d}", f"Work {n}") for n in range(0, 50, 3)]
    notes_in = [
        Note("islands/a/x.md", citations=[Citation("w:a-0003", 1)]),
        Note("islands/a/y.md", citations=[Citation("w:a-0006", 1)]),
    ]
    options: dict[str, Any] = {
        "workspace": "solo",
        "levels": LEVELS,
        "stored": lambda _: False,
        "marks": {},
    }
    forward = dump_layout(build_layout(islands, cards, notes_in, **options))
    backward = dump_layout(
        build_layout(islands[::-1], cards[::-1], notes_in[::-1], **options)
    )
    assert forward == backward
    del notes


# AC4: the layout command.


@pytest.mark.usefixtures("workspace")
def test_layout_prints_one_json_document(cli: Run) -> None:
    status, out, err = cli("layout")
    assert status == 0, err
    assert not out.startswith("workspace:")
    document = json.loads(out)
    assert document["schema"] == 1
    assert document["workspace"] == "solo"
    assert out == dump_layout(document)
    # '--json' is accepted like on other commands and changes nothing.
    assert cli("layout", "--json")[1] == out


@pytest.mark.usefixtures("workspace")
def test_archived_islands_need_all(cli: Run) -> None:
    assert [i["code"] for i in layout_of(cli)["islands"]] == ["jb", "pi"]
    every = layout_of(cli, "--all")
    assert [i["code"] for i in every["islands"]] == ["jb", "old", "pi"]
    assert island(every, "old")["status"] == "archived"
    assert [b["islands"] for b in every["bridges"]] == [
        ["jb", "old"],
        ["jb", "pi"],
        ["old", "pi"],
    ]


@pytest.mark.usefixtures("workspace")
def test_island_option_lays_out_one_island(cli: Run) -> None:
    document = layout_of(cli, "--island", "pi")
    assert [i["code"] for i in document["islands"]] == ["pi"]
    assert document["islands"][0]["center"] == [0.0, 0.0]
    assert document["bridges"] == []
    archived = layout_of(cli, "--island", "old")
    assert [i["code"] for i in archived["islands"]] == ["old"]


@pytest.mark.usefixtures("workspace")
def test_island_option_refuses_an_unknown_island(cli: Run) -> None:
    status, out, err = cli("layout", "--island", "nowhere")
    assert status == 1
    assert out == ""
    assert any(
        line.startswith("ERROR: Island 'nowhere' was not found:")
        for line in err.splitlines()
    )


def test_layout_of_an_empty_workspace(cli: Run) -> None:
    document = layout_of(cli)
    assert (document["islands"], document["bridges"]) == ([], [])
    assert document["level"] is None


# AC5: a large island stays compact.


def rows(island_layout: dict[str, Any], topic: int) -> dict[float, int]:
    """Count the houses of ``topic`` in each row, by distance."""
    found: dict[float, int] = {}
    for house in island_layout["houses"]:
        if house["topic"] == topic:
            row = round(math.hypot(house["x"], house["z"]))
            found[row] = found.get(row, 0) + 1
    return found


def test_large_island_stays_compact() -> None:
    large = lay_out(synthetic("a", 320, TOPICS))["islands"][0]
    # About 32 cards per topic: in a single row on both sides of each road,
    # each road would be about 16 cells longer than the ring road. Blocks
    # keep the whole island within 16 cells of the town hall.
    assert large["radius"] <= 16
    longest = max(math.hypot(*road["points"][-1]) for road in large["roads"])
    assert longest <= 15
    # Four times the cards make the island about twice as wide.
    huge = lay_out(synthetic("a", 1280, TOPICS))["islands"][0]
    assert huge["radius"] <= 2.2 * large["radius"]


def test_one_topic_fills_a_block_of_several_rows() -> None:
    single = lay_out(synthetic("a", 330, ("attacks",)))["islands"][0]
    assert single["radius"] <= 20
    block = rows(single, 0)
    assert sum(block.values()) == 297
    assert len(block) >= 5
    assert max(block.values()) >= 5
    # The block stays on one side of the island along its road.
    angles = [h["angle"] for h in single["houses"] if h["topic"] == 0]
    assert max(angles) - min(angles) <= 2 * math.pi / 3


def test_ring_road_rows_stay_compact() -> None:
    sources = [IslandSource(f"w:r-{n:04d}") for n in range(300)]
    ring = lay_out(
        Island("r", "T", "Q", "once", "active", "2026-12-01", sources)
    )["islands"][0]
    assert ring["roads"] == []
    assert ring["ring_road"] <= 14
    assert all(h["topic"] is None for h in ring["houses"])


# AC6 and R2: the README section and the stated origin of the design.


def test_readme_documents_layout() -> None:
    text = README.read_text(encoding="utf-8")
    for usage in (
        "csarc-skypiea layout",
        "layout --island",
        "--all",
        "--max-level",
        "layout.schema.json",
    ):
        assert usage in text


def test_module_states_its_own_design() -> None:
    import csarc_skypiea.layout as module

    doc = module.__doc__ or ""
    assert "designed for this package" in doc
    assert "no code, format, algorithm, or number" in doc
