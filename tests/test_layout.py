import hashlib
import io
import itertools
import json
import math
import re
import time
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
from csarc_skypiea.islands import (
    CARD_ID,
    Evidence,
    Island,
    IslandSource,
    Revision,
)
from csarc_skypiea.land import COAST, build_land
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
from csarc_skypiea.sky import AsOf, build_sky, parse_as_of
from csarc_skypiea.store import Classification, ContentStore, LocalBackend
from csarc_skypiea.topics import Topic, TopicTree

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


# The land layout of a workspace (Issue 151, decisions 3a and 3b).

LAND_TREE = TopicTree(
    (
        Topic("attacks", "Attacks", (Topic("injection", "Injection"),)),
        Topic("defenses", "Defenses"),
        Topic("evaluation", "Evaluation"),
    ),
    {},
)


def land_cards(count: int, *, days: int = 28) -> list[SourceCard]:
    """``count`` cards that arrive one after another, one per day or less."""
    cards = []
    for n in range(count):
        card = make_card(f"c{n:04d}", "Title")
        card.added = f"2026-11-{1 + n * days // max(count, 1):02d}"
        cards.append(card)
    return cards


def land_tree(cards: list[SourceCard]) -> TopicTree:
    """Put the cards in the topics of LAND_TREE; every sixth stays out."""
    names = ("attacks", "injection", "defenses", "evaluation")
    assign = {
        card.id: (names[n % len(names)],)
        for n, card in enumerate(cards)
        if n % 6 != 5
    }
    return TopicTree(LAND_TREE.topics, assign)


def lay_out_land(
    cards: list[SourceCard],
    tree: TopicTree | None,
    *,
    max_level: str | None = None,
    upto: int | None = None,
) -> dict[str, Any]:
    return build_land(
        cards,
        [],
        tree,
        workspace="solo",
        levels=LEVELS,
        stored=lambda _: False,
        marks={},
        max_level=max_level,
        upto=upto,
    )


def spots(document: dict[str, Any]) -> dict[str, tuple[float, float]]:
    return {h["id"]: (h["x"], h["z"]) for h in document["houses"]}


def test_adding_a_card_moves_nothing() -> None:
    cards = land_cards(60)
    tree = land_tree(cards)
    before = spots(lay_out_land(cards[:40], tree))
    after = spots(lay_out_land(cards, tree))
    assert len(after) == 60
    assert all(after[card] == place for card, place in before.items())


def test_adding_a_card_to_a_copy_keeps_every_other_position() -> None:
    cards = land_cards(30)
    tree = land_tree(cards)
    extra = make_card("c9999", "Late")
    extra.added = "2026-12-20"
    grown = TopicTree(
        tree.topics, {**tree.assign, extra.id: ("injection",)}, tree.uses
    )
    before = spots(lay_out_land(cards, tree))
    after = spots(lay_out_land([*cards, extra], grown))
    assert after[extra.id] not in before.values()
    assert {k: after[k] for k in before} == before


def test_prefix_of_arrival_has_the_same_positions() -> None:
    cards = land_cards(50)
    tree = land_tree(cards)
    full = lay_out_land(cards, tree)
    for count in (0, 1, 7, 33):
        part = lay_out_land(cards, tree, upto=count)
        assert [h["id"] for h in part["houses"]] == [
            h["id"] for h in full["houses"][:count]
        ]
        assert part["houses"] == full["houses"][:count]


def test_arrival_order_is_date_added_then_id() -> None:
    first, second, third = (make_card(s, s) for s in ("a", "b", "c"))
    first.added, second.added, third.added = (
        "2026-12-02",
        "2026-12-01",
        "2026-12-02",
    )
    document = lay_out_land([third, first, second], None)
    assert [h["id"] for h in document["houses"]] == ["w:b", "w:a", "w:c"]
    assert [h["order"] for h in document["houses"]] == [0, 1, 2]


def test_level_filter_keeps_the_other_houses_in_place() -> None:
    cards = land_cards(30)
    for n in range(0, 30, 4):
        cards[n].classification = "secret"
    tree = land_tree(cards)
    full = spots(lay_out_land(cards, tree))
    low = lay_out_land(cards, tree, max_level="personal")
    assert 0 < len(low["houses"]) < 30
    assert {
        h["id"]: (h["x"], h["z"]) for h in low["houses"]
    }.items() <= full.items()
    with pytest.raises(ValueError, match="Level 'top' is unknown"):
        lay_out_land(cards, tree, max_level="top")


def test_ring_road_holds_cards_without_topics_yaml() -> None:
    cards = land_cards(25)
    document = lay_out_land(cards, None)
    ring = document["ring_road"]
    assert document["topics"] == [] and document["roads"] == []
    assert {h["topic"] for h in document["houses"]} == {None}
    inside = [
        h for h in document["houses"] if math.hypot(h["x"], h["z"]) < ring
    ]
    assert len(inside) == 25
    assert all(math.hypot(h["x"], h["z"]) > TOWN_HALL for h in inside)


def test_unclassified_cards_stay_on_the_ring_road_with_a_tree() -> None:
    cards = land_cards(24)
    tree = TopicTree(
        LAND_TREE.topics, {cards[0].id: ("attacks",), cards[1].id: ("nowhere",)}
    )
    document = lay_out_land(cards, tree)
    by_id = {h["id"]: h for h in document["houses"]}
    assert by_id[cards[0].id]["topic"] == 0
    assert by_id[cards[1].id]["topic"] is None
    assert (
        math.hypot(by_id[cards[1].id]["x"], by_id[cards[1].id]["z"])
        < document["ring_road"]
    )
    assert [t["id"] for t in document["topics"]] == [
        "attacks",
        "injection",
        "defenses",
        "evaluation",
    ]
    assert document["topics"][1]["parent"] == 0


def test_topic_streets_are_apart_from_each_other() -> None:
    cards = land_cards(120)
    document = lay_out_land(cards, land_tree(cards))
    points = [(h["x"], h["z"]) for h in document["houses"]]
    assert len(set(points)) == len(points)
    for (ax, az), (bx, bz) in itertools.combinations(points, 2):
        assert math.hypot(ax - bx, az - bz) >= HOUSE
    assert max(math.hypot(*p) for p in points) < document["radius"]


def test_another_topics_file_gives_another_layout() -> None:
    cards = land_cards(40)
    one = land_tree(cards)
    other = TopicTree(
        (Topic("x", "X"), Topic("y", "Y")),
        {card.id: ("x" if n % 2 else "y",) for n, card in enumerate(cards)},
    )
    assert spots(lay_out_land(cards, one)) != spots(lay_out_land(cards, other))
    assert dump_layout(lay_out_land(cards, one)) == dump_layout(
        lay_out_land(list(reversed(cards)), land_tree(cards))
    )


def test_same_land_gives_the_same_bytes() -> None:
    cards = land_cards(80)
    tree = land_tree(cards)
    first = dump_layout(lay_out_land(cards, tree))
    again = dump_layout(lay_out_land(cards, tree))
    assert first == again
    assert (
        hashlib.sha256(first.encode()).hexdigest()
        == hashlib.sha256(again.encode()).hexdigest()
    )


def test_large_workspace_is_fast() -> None:
    cards = land_cards(1000)
    tree = land_tree(cards)
    started = time.perf_counter()
    document = lay_out_land(cards, tree)
    assert time.perf_counter() - started < 2.0
    assert len(document["houses"]) == 1000


@pytest.mark.usefixtures("workspace")
def test_land_command_prints_a_version_2_document(
    cli: Run, notes: Path
) -> None:
    code, out, err = cli("layout", "--land")
    assert code == 0, err
    document = json.loads(out)
    assert document["schema"] == 2 and document["kind"] == "land"
    assert "islands" not in document
    assert document["houses"]
    assert valid(document, land_schema(), land_schema())
    assert dump_layout(document) == out
    # The island layout keeps its own version for the old front end.
    _, old, _ = cli("layout")
    assert json.loads(old)["schema"] == 1


@pytest.mark.usefixtures("workspace")
def test_land_command_reads_topics_yaml_and_upto(cli: Run, notes: Path) -> None:
    _, plain, _ = cli("layout", "--land")
    ids = [h["id"] for h in json.loads(plain)["houses"]]
    write(
        notes,
        "topics.yaml",
        yaml.safe_dump(
            {
                "topics": [{"id": "all", "name": "All"}],
                "assign": {ids[0]: ["all"]},
            }
        ),
    )
    _, shown, _ = cli("layout", "--land")
    document = json.loads(shown)
    assert [t["id"] for t in document["topics"]] == ["all"]
    assert shown != plain
    _, part, _ = cli("layout", "--land", "--upto", "1")
    assert [h["id"] for h in json.loads(part)["houses"]] == ids[:1]


@pytest.mark.usefixtures("workspace")
def test_land_command_refuses_island_options(cli: Run) -> None:
    for extra in (["--island", "x"], ["--all"]):
        code, _, err = cli("layout", "--land", *extra)
        assert code == 1 and "drop '--island' and '--all'" in err
    code, _, err = cli("layout", "--upto", "3")
    assert code == 1 and "needs '--land'" in err
    code, _, err = cli("layout", "--land", "--upto", "-1")
    assert code == 1 and "must not be negative" in err


def land_schema() -> dict[str, Any]:
    from csarc_skypiea.land import schema_text as land_schema_text

    return json.loads(land_schema_text())


def test_land_schema_matches_the_code() -> None:
    cards = land_cards(20)
    cards[3].versions.append(
        Version(
            "v:c0003@preprint", "preprint", "preprint", fetch_status="paywall"
        )
    )
    cards[3].status = "manual-download"
    cards[3].manual_reason = "paywall"
    document = lay_out_land(cards, land_tree(cards))
    assert valid(document, land_schema(), land_schema())
    assert land_schema()["properties"]["schema"]["const"] == document["schema"]
    broken = {**document, "islands": []}
    assert not valid(broken, land_schema(), land_schema())


def test_land_has_no_titles_or_other_text() -> None:
    card = make_card("secret", "Secret title of a card")
    document = lay_out_land(
        [card], TopicTree((Topic("t", "Secret topic name"),), {})
    )
    assert "Secret" not in dump_layout(document)


def test_module_states_the_land_design() -> None:
    import csarc_skypiea.land as module

    doc = module.__doc__ or ""
    assert "no code, format, algorithm, or number" in doc
    assert "arrived" in doc


# Islands float over the land and replay by revision (Issue 152).

SKY_CARDS = land_cards(40)
SKY_TREE = land_tree(SKY_CARDS)


def sky_land() -> dict[str, tuple[float, float]]:
    return spots(lay_out_land(SKY_CARDS, SKY_TREE))


def sky_island(
    code: str,
    cards: list[int],
    *,
    revisions: tuple[Revision, ...] = (),
    builds_on: tuple[str, ...] = (),
    created: str = "2026-11-01",
) -> Island:
    return Island(
        code,
        "T",
        "Q",
        "long",
        "active",
        created,
        [IslandSource(SKY_CARDS[n].id) for n in cards],
        None,
        30,
        builds_on=list(builds_on),
        revisions=list(revisions),
    )


def revision(date: str, added: list[int], removed: list[int] = []) -> Revision:  # noqa: B006
    return Revision(
        date,
        [Evidence(f"v:{SKY_CARDS[n].short}@published") for n in added],
        [Evidence(f"v:{SKY_CARDS[n].short}@published") for n in removed],
    )


def lay_sky(
    *islands: Island,
    notes: list[Note] | None = None,
    land: dict[str, tuple[float, float]] | None = None,
    as_of: AsOf | None = None,
) -> dict[str, Any]:
    return build_sky(
        islands,
        notes or [],
        sky_land() if land is None else land,
        workspace="solo",
        as_of=as_of,
    )


def sky_island_of(document: dict[str, Any], code: str) -> dict[str, Any]:
    return next(i for i in document["islands"] if i["code"] == code)


def test_island_floats_on_the_side_of_its_cards() -> None:
    land = sky_land()
    document = lay_sky(sky_island("a", [0, 1, 2, 3]))
    drawn = sky_island_of(document, "a")
    ids = [SKY_CARDS[n].id for n in range(4)]
    cx = sum(land[i][0] for i in ids) / 4
    cz = sum(land[i][1] for i in ids) / 4
    # The pull of the cards is the direction; the island floats outside the
    # edge of the land, so it covers no house.
    turn = math.atan2(drawn["center"][1], drawn["center"][0]) - math.atan2(
        cz, cx
    )
    assert abs(math.remainder(turn, math.tau)) < 0.01
    assert drawn["anchored"] is True
    rim = max(math.hypot(x, z) for x, z in land.values()) + COAST
    assert math.hypot(*drawn["center"]) == pytest.approx(
        rim + drawn["radius"], abs=0.01
    )


def test_island_moves_with_its_citations() -> None:
    near = lay_sky(sky_island("a", [0, 1]))
    far = lay_sky(sky_island("a", [0, 1, 30, 31, 35]))
    assert (
        sky_island_of(near, "a")["center"] != sky_island_of(far, "a")["center"]
    )


def test_island_moves_smoothly() -> None:
    cards = list(range(12))
    base = lay_sky(sky_island("a", cards))
    plus = lay_sky(sky_island("a", [*cards, 13]))
    step = math.dist(
        sky_island_of(base, "a")["center"], sky_island_of(plus, "a")["center"]
    )
    size = sky_island_of(plus, "a")["radius"]
    # One more card of thirteen can move the island by less than its own
    # width, not across the land.
    assert step <= size
    # Replay: a revision that moves the center by less than MIN_MOVE leaves
    # the island where it was.
    held = lay_sky(
        sky_island("a", cards, revisions=(revision("2026-11-10", [13]),))
    )
    again = lay_sky(sky_island("a", cards))
    turn = math.atan2(
        *reversed(sky_island_of(held, "a")["center"])
    ) - math.atan2(*reversed(sky_island_of(again, "a")["center"]))
    assert abs(math.remainder(turn, math.tau)) < 0.01


def test_missing_card_is_marked() -> None:
    land = sky_land()
    del land[SKY_CARDS[1].id]
    document = lay_sky(sky_island("a", [0, 1, 2]), land=land)
    drawn = sky_island_of(document, "a")
    marks = {c["id"]: c["missing"] for c in drawn["cards"]}
    assert marks == {
        SKY_CARDS[0].id: False,
        SKY_CARDS[1].id: True,
        SKY_CARDS[2].id: False,
    }
    # No error, and the island does not pull towards the missing card.
    whole = sky_island_of(lay_sky(sky_island("a", [0, 2]), land=land), "a")
    assert drawn["center"] == whole["center"]
    empty = lay_sky(sky_island("b", [1]), land=land)
    assert sky_island_of(empty, "b")["anchored"] is False
    assert math.hypot(*sky_island_of(empty, "b")["center"]) > 0


def test_notes_add_weight_to_the_cards_they_cite() -> None:
    island = sky_island("a", [0, 1])
    island.notes = ["notes/x.md"]
    note = Note(
        "notes/x.md",
        citations=[Citation(SKY_CARDS[1].id, 1), Citation(SKY_CARDS[5].id, 2)],
    )
    plain = sky_island_of(lay_sky(island), "a")
    noted = sky_island_of(lay_sky(island, notes=[note]), "a")
    weights = {c["id"]: c["weight"] for c in noted["cards"]}
    assert weights == {SKY_CARDS[0].id: 1, SKY_CARDS[1].id: 2}
    assert noted["notes"] == 1 and plain["notes"] == 0
    assert plain["center"] != noted["center"]


def test_as_of_replays_a_revision_and_the_land_stays() -> None:
    revisions = (
        revision("2026-11-10", [30, 31]),
        revision("2026-11-20", [35], [0]),
    )
    island = sky_island("a", [0, 1, 2], revisions=revisions)
    land = sky_land()
    states = [
        lay_sky(island, as_of=AsOf("a", n, states_of(island)[n]))
        for n in range(3)
    ]
    cited = [[c["id"] for c in sky_island_of(s, "a")["cards"]] for s in states]
    assert cited[0] == sorted(SKY_CARDS[n].id for n in (0, 1, 2))
    assert cited[1] == sorted(SKY_CARDS[n].id for n in (0, 1, 2, 30, 31))
    assert cited[2] == sorted(SKY_CARDS[n].id for n in (1, 2, 30, 31, 35))
    latest = sky_island_of(lay_sky(island), "a")
    assert latest["revision"] == 2 and latest == sky_island_of(states[2], "a")
    assert len({tuple(sky_island_of(s, "a")["center"]) for s in states}) == 3
    # The land is a separate document that does not take the sky as input.
    assert sky_land() == land
    assert states[1]["as_of"] == {
        "island": "a",
        "revision": 1,
        "date": "2026-11-10",
    }


def states_of(island: Island) -> list[str]:
    return [island.created, *(r.date for r in island.revisions)]


def test_as_of_shows_the_other_islands_at_that_date() -> None:
    old = sky_island("old", [0, 1], created="2026-11-01")
    new = sky_island(
        "new",
        [5, 6],
        created="2026-11-15",
        revisions=(revision("2026-11-18", [7]),),
    )
    early = lay_sky(old, new, as_of=AsOf("old", 0, "2026-11-01"))
    assert [i["code"] for i in early["islands"]] == ["old"]
    mid = lay_sky(old, new, as_of=AsOf("new", 0, "2026-11-15"))
    assert [i["code"] for i in mid["islands"]] == ["new", "old"]
    assert sky_island_of(mid, "new")["revision"] == 0
    late = lay_sky(old, new, as_of=AsOf("new", 1, "2026-11-18"))
    assert sky_island_of(late, "new")["revision"] == 1


def test_parse_as_of_reads_numbers_and_dates() -> None:
    island = sky_island("a", [0], revisions=(revision("2026-11-10", [1]),))
    assert parse_as_of("a@1", [island]) == AsOf("a", 1, "2026-11-10")
    assert parse_as_of("a@0", [island]) == AsOf("a", 0, "2026-11-01")
    assert parse_as_of("a@2026-11-30", [island]) == AsOf("a", 1, "2026-11-10")
    assert parse_as_of("a@2026-11-05", [island]) == AsOf("a", 0, "2026-11-01")
    for bad, message in (
        ("a", "is not valid"),
        ("zz@1", "was not found"),
        ("a@5", "does not exist"),
        ("a@x", "is not valid"),
        ("a@2026-10-01", "did not exist"),
    ):
        with pytest.raises(ValueError, match=message):
            parse_as_of(bad, [island])


def test_building_on_an_island_floats_above_it_with_a_bridge() -> None:
    old = sky_island("old", [0, 1, 2])
    new = sky_island("new", [3, 4], builds_on=("old",))
    document = lay_sky(old, new)
    older, newer = (
        sky_island_of(document, "old"),
        sky_island_of(document, "new"),
    )
    assert newer["builds_on"] == ["old"]
    assert newer["height"] > older["height"]
    alone = sky_island_of(lay_sky(sky_island("new", [3, 4])), "new")
    assert newer["center"] != alone["center"]
    (bridge,) = document["bridges"]
    assert (bridge["newer"], bridge["older"]) == ("new", "old")
    assert (
        math.dist(bridge["from"], newer["center"])
        == pytest.approx(newer["radius"], abs=0.01)
        or newer["center"] == older["center"]
    )


def test_building_on_a_cycle_does_not_loop() -> None:
    first = sky_island("a", [0, 1], builds_on=("b",))
    second = sky_island("b", [2, 3], builds_on=("c",))
    third = sky_island("c", [4, 5], builds_on=("a", "missing", "c"))
    document = lay_sky(first, second, third)
    assert [i["code"] for i in document["islands"]] == ["a", "b", "c"]
    assert dump_layout(document) == dump_layout(lay_sky(first, second, third))


def test_sky_is_deterministic() -> None:
    islands = (
        sky_island("a", [0, 1, 2], revisions=(revision("2026-11-10", [9]),)),
        sky_island("b", [3, 4], builds_on=("a",)),
    )
    first = dump_layout(lay_sky(*islands))
    assert first == dump_layout(lay_sky(*reversed(islands)))
    assert first == dump_layout(lay_sky(*islands))
    assert first.endswith("\n")


def test_sky_has_no_titles_or_other_text() -> None:
    document = lay_sky(sky_island("a", [0, 1]))
    assert "Title" not in dump_layout(document)
    assert {i["code"] for i in document["islands"]} == {"a"}


def sky_schema() -> dict[str, Any]:
    from csarc_skypiea.sky import schema_text as sky_schema_text

    return json.loads(sky_schema_text())


def test_sky_matches_its_schema() -> None:
    land = sky_land()
    del land[SKY_CARDS[2].id]
    document = lay_sky(
        sky_island("a", [0, 1, 2], revisions=(revision("2026-11-10", [9]),)),
        sky_island("b", [3], builds_on=("a",)),
        land=land,
        as_of=AsOf("a", 1, "2026-11-10"),
    )
    schema = sky_schema()
    assert valid(document, schema, schema)
    assert schema["properties"]["schema"]["const"] == document["schema"] == 3
    assert not valid({**document, "extra": 1}, schema, schema)
    assert valid(lay_sky(sky_island("a", [0])), schema, schema)
    assert keywords(schema) <= VALIDATOR_KEYWORDS | ANNOTATIONS


@pytest.fixture
def sky_notes(workspace: Path, notes: Path) -> Path:
    data = yaml.safe_load((notes / "islands/pi/island.yaml").read_text())
    data["revisions"] = [
        {
            "date": "2026-12-10",
            "added": [{"id": "v:beta-2023@published"}],
        },
        {
            "date": "2026-12-12",
            "removed": [{"id": "v:alpha-2024@published"}],
        },
    ]
    write_island(notes, "pi", data)
    data = yaml.safe_load((notes / "islands/jb/island.yaml").read_text())
    data["builds-on"] = ["pi"]
    write_island(notes, "jb", data)
    return notes


def test_sky_command_prints_a_version_3_document(
    cli: Run, sky_notes: Path
) -> None:
    status, out, err = cli("layout", "--sky")
    assert status == 0, err
    document = json.loads(out)
    assert document["schema"] == 3 and document["kind"] == "sky"
    assert document["as_of"] is None
    assert {i["code"] for i in document["islands"]} == {"jb", "old", "pi"}
    assert [(b["newer"], b["older"]) for b in document["bridges"]] == [
        ("jb", "pi")
    ]
    assert valid(document, sky_schema(), sky_schema())
    assert dump_layout(document) == out
    assert out == cli("layout", "--sky")[1]
    # The other documents keep their own versions.
    assert json.loads(cli("layout")[1])["schema"] == 1
    assert json.loads(cli("layout", "--land")[1])["schema"] == 2


def test_sky_command_replays_an_island_by_revision(
    cli: Run, sky_notes: Path
) -> None:
    land = cli("layout", "--land")[1]
    ids = {}
    for number in ("0", "1", "2"):
        status, out, err = cli("layout", "--as-of", f"pi@{number}")
        assert status == 0, err
        document = json.loads(out)
        assert document["as_of"]["revision"] == int(number)
        ids[number] = {
            c["id"]
            for c in next(i for i in document["islands"] if i["code"] == "pi")[
                "cards"
            ]
        }
    assert ids["0"] <= ids["1"] and "w:alpha-2024" in ids["1"]
    assert "w:alpha-2024" not in ids["2"] and "w:beta-2023" in ids["2"]
    # '--as-of' implies '--sky'; by date it is the same document.
    assert (
        cli("layout", "--as-of", "pi@2026-12-12")[1]
        == cli("layout", "--sky", "--as-of", "pi@2")[1]
    )
    # The land does not move.
    assert cli("layout", "--land")[1] == land
    # One island and the islands it builds on.
    only = json.loads(cli("layout", "--sky", "--island", "jb")[1])
    assert {i["code"] for i in only["islands"]} == {"jb", "pi"}


def test_sky_command_refuses_bad_options(cli: Run, sky_notes: Path) -> None:
    for argv, message in (
        (["--sky", "--land"], "not both"),
        (["--sky", "--all"], "does not take"),
        (["--sky", "--max-level", "personal"], "does not take"),
        (["--sky", "--upto", "2"], "does not take"),
        (["--as-of", "pi@9"], "does not exist"),
        (["--as-of", "pi"], "is not valid"),
        (["--as-of", "nope@1"], "was not found"),
        (["--sky", "--island", "nope"], "was not found"),
    ):
        status, _, err = cli("layout", *argv)
        assert status == 1 and message in err, (argv, err)


def test_readme_documents_the_sky_layout() -> None:
    text = README.read_text(encoding="utf-8")
    for usage in ("layout --sky", "--as-of", "sky.schema.json"):
        assert usage in text


def test_sky_module_states_its_own_design() -> None:
    import csarc_skypiea.sky as module

    doc = module.__doc__ or ""
    assert "no code, format, algorithm, or number" in doc
    assert "No coordinate is stored" in doc
