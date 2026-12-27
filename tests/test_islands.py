import io
import json
import re
from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml
from conftest import FakeHttp, make_pages_pdf

from csarc_skypiea.cards import (
    CardRepository,
    FileRecord,
    SourceCard,
    Version,
    is_short_code,
)
from csarc_skypiea.cli import main
from csarc_skypiea.commands import islands as island_command
from csarc_skypiea.commands.base import json_document
from csarc_skypiea.islands import (
    CARD_ID,
    DATE,
    NOTE_PATH,
    TOPIC_NAME,
    TOPIC_PATH,
    Island,
    IslandError,
    IslandRepository,
    IslandSource,
    is_island_code,
    list_islands,
    parse_island,
    schema_text,
    show_island,
    topic_paths,
    visible_cards,
)
from csarc_skypiea.notes import load_notes
from csarc_skypiea.stale import IslandStaleness, island_staleness
from csarc_skypiea.store import Classification, ContentStore, LocalBackend
from csarc_skypiea.topics import load_topics

Run = Callable[..., tuple[int, str, str]]
LEVELS = ("public", "personal", "private", "secret")
PDF = make_pages_pdf(["first page", "second page", "third page"])
TODAY = date(2026, 12, 9)
LABELS = '---\nclassification: "personal"\ntlp: "TLP:GREEN"\n---\n'
README = Path(__file__).parent.parent / "README.md"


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
def cli(
    example_config: Path, notes: Path, monkeypatch: pytest.MonkeyPatch
) -> Run:
    del example_config
    fixed = datetime(2026, 12, 9, 8, 0, tzinfo=UTC)
    monkeypatch.setattr(island_command, "utc_now", lambda: fixed)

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
    *,
    level: str = "personal",
    tlp: str = "TLP:GREEN",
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
        title=f"Title of {short}",
        status=status or ("downloaded" if digest else "candidate"),
        classification=level,
        tlp=tlp,
        added="2026-12-07",
        identifiers={"doi": f"10.5555/{short}"},
        versions=versions,
        manual_reason=manual_reason,
    )


def save_cards(notes: Path, *cards: SourceCard) -> None:
    for card in cards:
        CardRepository(notes).save(card)


def write(notes: Path, relative: str, text: str) -> Path:
    path = notes / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def island_data(notes: Path, code: str) -> dict[str, Any]:
    text = (notes / "islands" / code / "island.yaml").read_text()
    return yaml.safe_load(text)


def write_island(notes: Path, code: str, data: dict[str, Any]) -> None:
    write(notes, f"islands/{code}/island.yaml", yaml.safe_dump(data))


BASE = {
    "title": "Injection",
    "question": "How do indirect prompt injections work?",
    "kind": "once",
    "status": "active",
    "created": "2026-12-01",
}


# AC1: the lifecycle reads and writes islands/<code>/island.yaml.


def test_new_once_island(cli: Run, notes: Path) -> None:
    status, out, err = cli(
        "island", "new", "pi", "--kind", "once", "--question", "Why?"
    )
    assert status == 0, err
    assert out.splitlines()[1] == (
        "OK: Created once island 'pi' in 'islands/pi/island.yaml'."
    )
    assert island_data(notes, "pi") == {
        "title": "pi",
        "question": "Why?",
        "kind": "once",
        "status": "active",
        "created": "2026-12-09",
        "sources": [],
    }


def test_new_long_island_has_a_review_cycle(cli: Run, notes: Path) -> None:
    cli(
        "island",
        "new",
        "watch",
        "--kind",
        "long",
        "--title",
        "Watch list",
        "--question",
        "What is new?",
        "--review-every",
        "14",
    )
    data = island_data(notes, "watch")
    assert data["title"] == "Watch list"
    assert (data["review_every"], data["last_reviewed"]) == (14, "2026-12-09")
    cli("island", "new", "dflt", "--kind", "long", "--question", "Q?")
    assert island_data(notes, "dflt")["review_every"] == 30


def test_new_refuses_an_existing_island(cli: Run) -> None:
    cli("island", "new", "pi", "--kind", "once", "--question", "Q?")
    status, _, err = cli(
        "island", "new", "pi", "--kind", "long", "--question", "Q?"
    )
    assert status == 1
    assert "ERROR: Island 'pi' was not created: " in err


@pytest.mark.parametrize(
    "code",
    [
        "ok-1",
        "a.b_c",
        "x" * 120,
        "Bad",
        "-x",
        ".hidden",
        "a/b",
        "..",
        "x" * 121,
    ],
)
def test_island_code_rule_is_the_card_short_code_rule(code: str) -> None:
    assert is_island_code(code) == is_short_code(code)


@pytest.mark.parametrize("code", ["Bad", "../escape", "a/b", ".x"])
def test_new_refuses_a_code_that_is_not_a_short_code(
    cli: Run, notes: Path, code: str
) -> None:
    status, _, err = cli(
        "island", "new", code, "--kind", "once", "--question", "Q?"
    )
    assert status == 1
    assert f"ERROR: Island code '{code}' is not valid: " in err
    assert not (notes / "islands").exists()
    assert not (notes / "escape").exists()


def test_add_puts_cards_on_an_island_with_a_topic(
    cli: Run, notes: Path
) -> None:
    save_cards(notes, make_card("alpha-2024"), make_card("beta-2024"))
    cli("island", "new", "pi", "--kind", "once", "--question", "Q?")
    status, out, err = cli(
        "island", "add", "pi", "alpha-2024", "w:beta-2024", "--topic", "a/b"
    )
    assert status == 0, err
    assert out.splitlines()[1:] == [
        "OK: Added 'w:alpha-2024' to island 'pi' under topic 'a/b'.",
        "OK: Added 'w:beta-2024' to island 'pi' under topic 'a/b'.",
    ]
    status, out, _ = cli("island", "add", "pi", "alpha-2024")
    assert out.splitlines()[1] == (
        "NOTICE: Card 'w:alpha-2024' is already on island 'pi'."
    )
    status, out, _ = cli("island", "add", "pi", "beta-2024", "--topic", "c")
    assert out.splitlines()[1] == (
        "OK: Moved 'w:beta-2024' to topic 'c' on island 'pi'."
    )
    assert island_data(notes, "pi")["sources"] == [
        {"id": "w:alpha-2024", "topic": "a/b"},
        {"id": "w:beta-2024", "topic": "c"},
    ]


def test_add_without_topic_writes_the_plain_id(cli: Run, notes: Path) -> None:
    save_cards(notes, make_card("alpha-2024"))
    cli("island", "new", "pi", "--kind", "once", "--question", "Q?")
    cli("island", "add", "pi", "alpha-2024")
    assert island_data(notes, "pi")["sources"] == ["w:alpha-2024"]


def test_add_refuses_an_unknown_card_and_writes_nothing(
    cli: Run, notes: Path
) -> None:
    save_cards(notes, make_card("alpha-2024"))
    cli("island", "new", "pi", "--kind", "once", "--question", "Q?")
    status, _, err = cli("island", "add", "pi", "alpha-2024", "ghost")
    assert status == 1
    assert "ERROR: Cards 'ghost' were not found: " in err
    assert island_data(notes, "pi")["sources"] == []


@pytest.mark.parametrize("topic", ["/a", "a/", "a//b", " a"])
def test_add_refuses_a_bad_topic(cli: Run, notes: Path, topic: str) -> None:
    save_cards(notes, make_card("alpha-2024"))
    cli("island", "new", "pi", "--kind", "once", "--question", "Q?")
    status, _, err = cli("island", "add", "pi", "alpha-2024", "--topic", topic)
    assert status == 1
    assert f"ERROR: Topic '{topic}' is not valid: " in err


def test_add_to_an_unknown_island(cli: Run) -> None:
    status, _, err = cli("island", "add", "nope", "alpha-2024")
    assert status == 1
    assert "ERROR: Island 'nope' was not found: " in err


def test_review_updates_last_reviewed(cli: Run, notes: Path) -> None:
    write_island(
        notes,
        "watch",
        BASE
        | {"kind": "long", "review_every": 7, "last_reviewed": "2026-11-01"},
    )
    status, out, err = cli("island", "review", "watch")
    assert status == 0, err
    assert out.splitlines()[1] == (
        "OK: Recorded a review of island 'watch'; the next review is due by "
        "2026-12-16."
    )
    assert island_data(notes, "watch")["last_reviewed"] == "2026-12-09"


def test_review_refuses_a_once_island(cli: Run, notes: Path) -> None:
    write_island(notes, "pi", BASE)
    status, _, err = cli("island", "review", "pi")
    assert status == 1
    assert "only 'long' islands have a review cycle" in err


def test_conclude_archive_and_reopen(cli: Run, notes: Path) -> None:
    write_island(notes, "pi", BASE)
    status, _, err = cli("island", "conclude", "pi", "answer.md")
    assert status == 1
    assert "note 'answer.md' does not exist" in err
    write(notes, "notes/answer.md", LABELS + "Answer.\n")
    status, out, err = cli("island", "conclude", "pi", "notes/answer.md")
    assert status == 0, err
    assert "OK: Concluded island 'pi' with 'notes/answer.md'." in out
    data = island_data(notes, "pi")
    assert (data["status"], data["conclusion"]) == (
        "concluded",
        "notes/answer.md",
    )
    status, _, err = cli("island", "conclude", "pi", "answer.md")
    assert status == 1
    assert "its status is 'concluded', not 'active'" in err
    status, out, _ = cli("island", "archive", "pi")
    assert status == 0
    assert "OK: Archived island 'pi'; its folder stays in place." in out
    assert island_data(notes, "pi")["status"] == "archived"
    assert (notes / "notes/answer.md").is_file()
    status, out, _ = cli("island", "archive", "pi")
    assert "NOTICE: Island 'pi' is already archived." in out
    status, out, _ = cli("island", "reopen", "pi")
    assert status == 0
    assert island_data(notes, "pi")["status"] == "active"
    status, _, err = cli("island", "reopen", "pi")
    assert status == 1
    assert "its status is 'active'" in err


@pytest.mark.parametrize("note", ["../escape.md", "/abs.md", "a.txt", ".x.md"])
def test_conclude_refuses_an_invalid_path(
    cli: Run, notes: Path, note: str
) -> None:
    write_island(notes, "pi", BASE)
    status, _, err = cli("island", "conclude", "pi", note)
    assert status == 1
    assert f"ERROR: Conclusion '{note}' is not valid: " in err


def test_add_refuses_an_archived_island(cli: Run, notes: Path) -> None:
    save_cards(notes, make_card("alpha-2024"))
    write_island(notes, "pi", BASE | {"status": "archived"})
    status, _, err = cli("island", "add", "pi", "alpha-2024")
    assert status == 1
    assert "it is archived. Run 'csarc-skypiea island reopen pi' first." in err


# AC2: island.yaml has a JSON Schema, and check checks islands.


def schema() -> dict[str, Any]:
    return json.loads(schema_text())


TYPES = {
    "object": dict,
    "array": list,
    "string": str,
    "integer": int,
}


def valid(value: object, rule: dict[str, Any], root: dict[str, Any]) -> bool:
    """Return whether ``value`` matches the keywords the island schema uses."""
    if "$ref" in rule:
        name = rule["$ref"].removeprefix("#/$defs/")
        if not valid(value, root["$defs"][name], root):
            return False
    if "type" in rule and (
        not isinstance(value, TYPES[rule["type"]]) or isinstance(value, bool)
    ):
        return False
    checks = [
        "const" not in rule or value == rule["const"],
        "enum" not in rule or value in rule["enum"],
        all(valid(value, r, root) for r in rule.get("allOf", [])),
        "anyOf" not in rule
        or any(valid(value, r, root) for r in rule["anyOf"]),
    ]
    if "if" in rule and valid(value, rule["if"], root):
        checks.append(valid(value, rule["then"], root))
    if isinstance(value, str):
        checks += [
            len(value) >= rule.get("minLength", 0),
            "pattern" not in rule or bool(re.search(rule["pattern"], value)),
        ]
    if isinstance(value, int):
        checks.append(value >= rule.get("minimum", value))
    if isinstance(value, list):
        checks += [valid(item, rule.get("items", {}), root) for item in value]
    if isinstance(value, dict):
        checks.append(valid_object(value, rule, root))
    return all(checks)


def valid_object(
    value: dict[str, Any], rule: dict[str, Any], root: dict[str, Any]
) -> bool:
    properties = rule.get("properties", {})
    extra = rule.get("additionalProperties", {})
    checks = [
        set(rule.get("required", ())) <= value.keys(),
        len(value) >= rule.get("minProperties", 0),
        len(value) <= rule.get("maxProperties", len(value)),
    ]
    for key, item in value.items():
        checks.append(valid(key, rule.get("propertyNames", {}), root))
        if key in properties:
            checks.append(valid(item, properties[key], root))
        elif extra is False:
            checks.append(False)
        else:
            checks.append(valid(item, extra, root))
    return all(checks)


VALIDATOR_KEYWORDS = {
    "$ref",
    "type",
    "const",
    "enum",
    "allOf",
    "anyOf",
    "if",
    "then",
    "minLength",
    "pattern",
    "minimum",
    "items",
    "required",
    "properties",
    "additionalProperties",
    "propertyNames",
    "minProperties",
    "maxProperties",
}
ANNOTATIONS = {"$schema", "$id", "$defs", "title", "description"}


def keywords(rule: object) -> set[str]:
    """Return every keyword that a schema and its subschemas use."""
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


def test_schema_is_draft_2020_12() -> None:
    assert schema()["$schema"] == (
        "https://json-schema.org/draft/2020-12/schema"
    )


def test_schema_patterns_match_the_code() -> None:
    root = schema()
    defs = root["$defs"]
    assert defs["card_id"]["pattern"] == f"^{CARD_ID.pattern}$"
    assert defs["date"]["pattern"] == f"^{DATE.pattern}$"
    assert defs["topic_name"]["pattern"] == f"^{TOPIC_NAME.pattern}$"
    assert defs["topic_path"]["pattern"] == f"^{TOPIC_PATH.pattern}$"
    conclusion = root["properties"]["conclusion"]["pattern"]
    assert conclusion == f"^{NOTE_PATH.pattern}$"


FULL = BASE | {
    "kind": "long",
    "status": "concluded",
    "sources": ["w:alpha-2024", {"id": "w:beta-2024", "topic": "a/b"}],
    "topics": [{"a": ["b", {"c": ["d"]}]}, "e"],
    "review_every": 30,
    "last_reviewed": "2026-12-05",
    "conclusion": "answer.md",
}


def test_written_islands_match_the_schema(cli: Run, notes: Path) -> None:
    save_cards(notes, make_card("alpha-2024"))
    cli("island", "new", "pi", "--kind", "once", "--question", "Q?")
    cli("island", "add", "pi", "alpha-2024", "--topic", "a/b")
    cli("island", "new", "watch", "--kind", "long", "--question", "Q?")
    for code in ("pi", "watch"):
        assert valid(island_data(notes, code), schema(), schema())
    assert valid(FULL, schema(), schema())
    island = parse_island(yaml.safe_dump(FULL), "full")
    assert topic_paths(island.topics or []) == ["a", "a/b", "a/c", "a/c/d", "e"]


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        ({"kind": "long"}, "review_every: is required when kind is 'long'"),
        (
            {"status": "concluded"},
            "conclusion: is required when status is 'concluded'",
        ),
        ({"kind": "sometimes"}, "kind: 'sometimes' is not one of once, long"),
        ({"sources": ["alpha"]}, "sources[0]: must be 'w:' and a lower-case"),
        ({"sources": [{"id": "w:a", "topic": "/x"}]}, "sources[0].topic:"),
        ({"topics": [{"a": "b"}]}, "topics[0].a: must be a list"),
        ({"topics": ["a/b"]}, "topics[0]: must be a topic name"),
        ({"review_every": 0}, "review_every: must be a positive number"),
        ({"created": "2026-13-40"}, "created: must be a date"),
        ({"conclusion": "../x.md"}, "conclusion: must be the path of a"),
        ({"color": "blue"}, "color: unknown field"),
        ({"notes": "notes/a.md"}, "notes: must be a list"),
        ({"notes": ["islands/pi/a.md"]}, "notes[0]: must be the path"),
        ({"notes": ["../a.md"]}, "notes[0]: must be the path"),
        ({"notes": ["notes/a.txt"]}, "notes[0]: must be the path"),
        ({"notes": [3]}, "notes[0]: must be the path"),
    ],
)
def test_parser_and_schema_refuse_the_same_island(
    change: dict[str, Any], problem: str
) -> None:
    data = BASE | change
    if change.keys() != {"created"}:
        assert not valid(data, schema(), schema())
    with pytest.raises(IslandError) as raised:
        parse_island(yaml.safe_dump(data), "pi")
    assert any(problem in p for p in raised.value.problems), (
        raised.value.problems
    )


def test_unquoted_dates_are_read(notes: Path) -> None:
    write(
        notes,
        "islands/pi/island.yaml",
        "title: T\nquestion: Q\nkind: once\nstatus: active\n"
        "created: 2026-12-01\n",
    )
    assert IslandRepository(notes).load("pi").created == "2026-12-01"


def check_lines(cli: Run) -> tuple[int, list[str], list[str]]:
    status, out, err = cli("check", "--store-check", "skip")
    return status, out.splitlines(), err.splitlines()


def test_check_passes_a_clean_island(cli: Run, notes: Path) -> None:
    save_cards(notes, make_card("alpha-2024"))
    write_island(notes, "pi", BASE | {"sources": ["w:alpha-2024"]})
    write(notes, "islands/pi/a.md", LABELS + "Claim [@w:alpha-2024].\n")
    status, out, err = check_lines(cli)
    assert status == 0, err
    assert out[1] == "OK: Checked 1 source card, 1 note, and 1 island."


def test_check_lists_every_island_problem(cli: Run, notes: Path) -> None:
    save_cards(notes, make_card("alpha-2024"))
    write_island(
        notes,
        "ghosts",
        BASE | {"sources": ["w:alpha-2024", "w:renamed-2024"]},
    )
    write_island(notes, "long", BASE | {"kind": "long"})
    write_island(notes, "done", BASE | {"status": "concluded"})
    write_island(
        notes,
        "gone",
        BASE | {"status": "concluded", "conclusion": "answer.md"},
    )
    write(notes, "islands/empty/a.md", LABELS + "Text.\n")
    write(notes, "islands/Bad/island.yaml", yaml.safe_dump(BASE))
    status, _, err = check_lines(cli)
    assert status == 1
    problems = [line.strip() for line in err if line.startswith("  ")]
    assert problems == [
        "islands/Bad: folder name: must be a short code",
        "islands/done/island.yaml: conclusion: is required when status is "
        "'concluded'",
        "islands/empty: 'island.yaml' is missing",
        "islands/long/island.yaml: review_every: is required when kind is "
        "'long'",
        "islands/ghosts/island.yaml: sources[1]: 'w:renamed-2024' has no "
        "source card; add the card or remove the ID",
        "islands/gone/island.yaml: conclusion: note 'answer.md' does not exist",
    ]


def test_check_warns_about_a_topic_outside_the_tree(
    cli: Run, notes: Path
) -> None:
    save_cards(notes, make_card("alpha-2024"))
    write_island(
        notes,
        "pi",
        BASE
        | {
            "sources": [{"id": "w:alpha-2024", "topic": "x/y"}],
            "topics": [{"a": ["b"]}],
        },
    )
    status, _, err = check_lines(cli)
    assert status == 0
    assert err == [
        "WARNING: islands/pi/island.yaml: sources[0]: topic 'x/y' is not in "
        "'topics'."
    ]


def test_island_notes_are_checked_like_notes(cli: Run, notes: Path) -> None:
    write_island(notes, "pi", BASE)
    write(
        notes,
        "islands/pi/a.md",
        LABELS + "Claim [@w:missing-2024].\nBad [@w:x, page 2].\n",
    )
    status, _, err = check_lines(cli)
    assert status == 1
    assert "  islands/pi/a.md:6: citation '@w:x, page 2' is not" in "\n".join(
        err
    )
    assert (
        "  islands/pi/a.md:5: 'w:missing-2024' has no source card or version"
        in err
    )


# R2: island notes follow the same level rules as other notes.


def test_island_note_lower_than_its_source_is_refused(
    cli: Run, notes: Path
) -> None:
    save_cards(notes, make_card("secret-2024", level="secret", tlp="TLP:RED"))
    write_island(notes, "pi", BASE | {"sources": ["w:secret-2024"]})
    write(notes, "islands/pi/a.md", LABELS + "Claim [@w:secret-2024].\n")
    write(notes, "islands/pi/top.md", "---\nclassification: top\n---\nText.\n")
    status, _, err = check_lines(cli)
    assert status == 1
    assert (
        "  islands/pi/a.md:5: note level 'personal' is lower than 'secret' "
        "of 'w:secret-2024'; raise the note level"
    ) in err
    assert (
        "  islands/pi/a.md:5: note TLP 'TLP:GREEN' is less restricted than "
        "'TLP:RED' of 'w:secret-2024'; restrict the note"
    ) in err
    assert (
        "  islands/pi/top.md: classification: 'top' is not a level of this "
        "workspace"
    ) in err


def test_unlabeled_island_note_counts_as_highest(notes: Path) -> None:
    write(notes, "islands/pi/a.md", "Text.\n")
    loaded, problems = load_notes(notes)
    assert problems == []
    assert [(n.path, n.classification) for n in loaded] == [
        ("islands/pi/a.md", None)
    ]


# AC3: island show, inventory --island, and queue --island.


@pytest.fixture
def busy(notes: Path, store: ContentStore) -> Path:
    """An island with stored, queued, missing, and cited cards."""
    digest = store.put_bytes(PDF, level="personal").address
    save_cards(
        notes,
        make_card("alpha-2024", digest=digest),
        make_card("beta-2024"),
        make_card(
            "gamma-2024",
            status="manual-download",
            manual_reason="paywall",
        ),
        make_card("delta-2024", digest=digest, fetch_status="fetch-blocked"),
        make_card("outside-2024"),
    )
    write_island(
        notes,
        "pi",
        BASE
        | {
            "kind": "long",
            "review_every": 7,
            "last_reviewed": "2026-11-01",
            "sources": [
                {"id": "w:alpha-2024", "topic": "attacks/injection"},
                "w:beta-2024",
                "w:gamma-2024",
                "w:delta-2024",
                "w:renamed-2024",
            ],
        },
    )
    write(
        notes,
        "islands/pi/a.md",
        LABELS
        + "Claim [@v:alpha-2024@published, pp. 2-3].\n\n"
        + "Other [@w:outside-2024].\n\nNo citation here.\n",
    )
    write(notes, "notes/b.md", LABELS + "Elsewhere [@w:beta-2024].\n")
    return notes


@pytest.mark.usefixtures("busy")
def test_show_reports_cards_queue_citations_and_progress(cli: Run) -> None:
    assert cli("extract", "w:alpha-2024")[0] == 0
    status, out, err = cli("island", "show", "pi")
    assert status == 0, err
    assert out.splitlines()[1:] == [
        "island: pi",
        "title: Injection",
        "question: How do indirect prompt injections work?",
        "kind: long  status: active",
        "created: 2026-12-01",
        "review: every 7 days  last 2026-11-01  next 2026-11-08  review due",
        "progress: cards 5  stored 2  extracted 2  cited 1  notes 1  "
        "uncited paragraphs 1",
        "cards: 5",
        "  w:alpha-2024  downloaded  personal  topic attacks/injection  "
        "files 1/1 in store  text yes  cited by 1  Title of alpha-2024",
        "  w:beta-2024  candidate  personal  files 0/0 in store  text no  "
        "cited by 0  Title of beta-2024",
        "  w:gamma-2024  manual-download  personal  files 0/0 in store  "
        "text no  cited by 0  Title of gamma-2024",
        "  w:delta-2024  downloaded  personal  files 1/1 in store  text yes  "
        "cited by 0  Title of delta-2024",
        "  w:renamed-2024  missing: no source card",
        "topics: 2",
        "  attacks",
        "  attacks/injection",
        "queue: 2",
        "  w:gamma-2024  paywall  Title of gamma-2024",
        "  v:delta-2024@preprint  blocked-version: fetch-blocked  "
        "Title of delta-2024",
        "citations: 2",
        "  islands/pi/a.md:5  v:alpha-2024@published  p.2-3",
        "  islands/pi/a.md:7  w:outside-2024  not on island",
    ]


def test_show_returns_data_for_other_front_ends(busy: Path) -> None:
    island = IslandRepository(busy).load("pi")
    cards = CardRepository(busy).load_all()
    loaded, _ = load_notes(busy)
    view = show_island(island, cards, loaded, None, TODAY)
    progress = view.progress
    assert (progress.cards, progress.stored, progress.extracted) == (
        5,
        None,
        None,
    )
    assert (progress.cited, progress.uncited_paragraphs) == (1, 1)
    assert (progress.review_due, progress.next_review) == (True, "2026-11-08")
    assert [c.id for c in view.cards if c.missing] == ["w:renamed-2024"]
    assert view.cards[0].cited_by == ["islands/pi/a.md"]
    on_time = show_island(island, cards, loaded, None, date(2026, 11, 8))
    assert on_time.progress.review_due is False


def test_show_of_a_once_island_has_no_review(cli: Run, notes: Path) -> None:
    write_island(notes, "pi", BASE)
    status, out, _ = cli("island", "show", "pi", "--skip-store")
    assert status == 0
    lines = out.splitlines()
    assert not any(line.startswith("review:") for line in lines)
    assert (
        "progress: cards 0  stored not checked  extracted not checked  "
        "cited 0  notes 0  uncited paragraphs 0"
    ) in lines


def test_show_uses_the_topic_tree_when_given(notes: Path) -> None:
    island = Island(
        "pi",
        "T",
        "Q",
        "once",
        "active",
        "2026-12-01",
        [IslandSource("w:a", "x")],
        topics=[{"x": ["y"]}],
    )
    view = show_island(island, [], [], None, TODAY)
    assert view.topics == ["x", "x/y"]


@pytest.mark.usefixtures("busy")
def test_inventory_island(cli: Run) -> None:
    status, out, err = cli("inventory", "--island", "pi", "--skip-store")
    assert status == 0, err
    assert [line.split()[0] for line in out.splitlines()[1:]] == [
        "w:alpha-2024",
        "w:beta-2024",
        "w:delta-2024",
        "w:gamma-2024",
    ]
    status, _, err = cli("inventory", "--island", "nope")
    assert status == 1
    assert "ERROR: Island 'nope' was not found: " in err


@pytest.mark.usefixtures("busy")
def test_queue_island(cli: Run, notes: Path) -> None:
    save_cards(
        notes,
        make_card(
            "other-2024", status="manual-download", manual_reason="not-found"
        ),
    )
    status, out, _ = cli("queue")
    assert "w:other-2024" in out
    status, out, err = cli("queue", "--island", "pi")
    assert status == 0, err
    assert "w:gamma-2024" in out
    assert "v:delta-2024@preprint" in out
    assert "w:other-2024" not in out


# AC4: archived islands are hidden by default; --all lists them.


def test_list_hides_archived_islands(cli: Run, notes: Path) -> None:
    write_island(notes, "active", BASE | {"sources": ["w:a", "w:b"]})
    write_island(
        notes,
        "due",
        BASE
        | {"kind": "long", "review_every": 1, "last_reviewed": "2026-12-01"},
    )
    write_island(notes, "old", BASE | {"status": "archived"})
    status, out, _ = cli("island", "list")
    assert status == 0
    assert out.splitlines()[1:] == [
        "active  active  once  cards 2  Injection",
        "due  active  long  cards 0  review due  Injection",
        "NOTICE: Left out 1 archived island. Add '--all' to list them.",
    ]
    status, out, _ = cli("island", "list", "--all")
    assert "old  archived  once  cards 0  Injection" in out
    assert "Left out" not in out
    assert (notes / "islands/old/island.yaml").is_file()


def test_list_with_only_archived_islands(cli: Run, notes: Path) -> None:
    write_island(notes, "old", BASE | {"status": "archived"})
    _, out, _ = cli("island", "list")
    assert out.splitlines()[1] == (
        "NOTICE: No islands to list (1 archived; add '--all' to list them)."
    )


def test_list_warns_about_invalid_islands(cli: Run, notes: Path) -> None:
    write(notes, "islands/broken/island.yaml", "title: 3\n")
    status, _, err = cli("island", "list")
    assert status == 0
    assert err.startswith(
        "WARNING: The list leaves out islands that are not valid: 5 problems "
        "found. Run 'csarc-skypiea check'."
    )


def test_queue_hides_cards_only_on_archived_islands(
    cli: Run, notes: Path
) -> None:
    def waiting(short: str) -> SourceCard:
        return make_card(
            short, status="manual-download", manual_reason="paywall"
        )

    save_cards(
        notes, waiting("loose-2024"), waiting("both-2024"), waiting("old-2024")
    )
    write_island(
        notes,
        "old",
        BASE | {"status": "archived", "sources": ["w:old-2024", "w:both-2024"]},
    )
    write_island(notes, "new", BASE | {"sources": ["w:both-2024"]})
    status, out, _ = cli("queue")
    assert status == 0
    assert "w:loose-2024" in out
    assert "w:both-2024" in out
    assert "w:old-2024" not in out
    status, out, _ = cli("queue", "--all")
    assert "w:old-2024" in out
    status, out, _ = cli("queue", "--island", "old")
    assert "NOTICE: Island 'old' is archived." in out
    assert "w:old-2024" in out


def test_visible_cards() -> None:
    cards = [make_card(s) for s in ("a", "b", "c")]
    islands = [
        Island(
            "x",
            "T",
            "Q",
            "once",
            "archived",
            "2026-12-01",
            [IslandSource("w:a")],
        ),
        Island(
            "y",
            "T",
            "Q",
            "once",
            "concluded",
            "2026-12-01",
            [IslandSource("w:b")],
        ),
    ]
    assert [c.id for c in visible_cards(cards, islands)] == ["w:b", "w:c"]
    every = visible_cards(cards, islands, include_archived=True)
    assert [c.id for c in every] == ["w:a", "w:b", "w:c"]


# AC6: island list and island show print the data function as JSON.


def test_island_json_matches_data(
    cli: Run, busy: Path, store: ContentStore
) -> None:
    write_island(busy, "old", BASE | {"status": "archived"})
    repository = IslandRepository(busy)
    islands, _ = repository.load_valid()
    cards = CardRepository(busy).load_all()
    found, _ = load_notes(busy)
    cases = {
        ("list",): list_islands(islands, TODAY),
        ("list", "--all"): list_islands(islands, TODAY, include_archived=True),
        ("show", "pi"): show_island(
            repository.load("pi"), cards, found, [store], TODAY
        ),
        ("show", "pi", "--skip-store"): show_island(
            repository.load("pi"), cards, found, None, TODAY
        ),
    }
    for argv, data in cases.items():
        status, out, _ = cli("island", *argv, "--json")
        assert status == 0
        document = json.loads(out)
        assert (
            out
            == json.dumps(
                document, ensure_ascii=False, indent=2, sort_keys=True
            )
            + "\n"
        )
        assert document == json_document("solo", data)
        assert document["schema"] == 1
    listed = json.loads(cli("island", "list", "--json")[1])
    assert [row["code"] for row in listed["islands"]] == ["pi"]
    assert (listed["archived_hidden"], listed["islands"][0]["review_due"]) == (
        1,
        True,
    )
    shown = json.loads(cli("island", "show", "pi", "--json")[1])
    assert set(shown) == {
        "schema",
        "workspace",
        "island",
        "cards",
        "queue",
        "citations",
        "progress",
        "topics",
    }
    assert "sources" not in shown["island"]
    checked = json.loads(cli("check", "--store-check", "skip", "--json")[1])
    assert checked["islands"] == 2


# AC5: the README explains how to use islands.


def test_readme_documents_every_island_action() -> None:
    text = README.read_text(encoding="utf-8")
    for action in ("new", "add", "review", "conclude", "archive", "reopen"):
        assert f"island {action}" in text
    for usage in (
        "island list --all",
        "island show",
        "inventory --island",
        "queue --island",
        "--topic",
        "island.yaml",
    ):
        assert usage in text


# #138: as_of, revisions, claims, and builds-on (research-islands-as-reports
# decisions 2, 2a, 2b, 3). Every new field is optional.

CLAIMS: list[dict[str, Any]] = [
    {
        "id": "c1",
        "text": "Injection works through retrieved text.",
        "status": "supported",
        "evidence": [
            {"id": "v:alpha-2024@published", "page": 2, "stance": "for"},
            {"id": "v:beta-2024@published", "stance": "against"},
        ],
    },
    {"id": "c2", "text": "Filters are enough.", "status": "open"},
]


REPORT = BASE | {
    "sources": ["w:alpha-2024"],
    "as_of": "2026-12-20",
    "builds-on": ["base"],
    "claims": CLAIMS,
    "revisions": [
        {
            "date": "2026-12-10",
            "added": [{"id": "v:alpha-2024@published", "page": 2}],
            "claims": {"added": ["c1"]},
        },
        {
            "date": "2026-12-20",
            "added": [{"id": "v:beta-2024@published"}],
            "removed": [{"id": "v:old-2020@published"}],
            "claims": {"added": ["c2"], "changed": ["c1"], "withdrawn": ["c0"]},
        },
    ],
}


def report_island(notes: Path, change: dict[str, Any] | None = None) -> None:
    save_cards(notes, make_card("alpha-2024"), make_card("beta-2024"))
    write_island(notes, "base", BASE)
    write_island(notes, "pi", REPORT | (change or {}))


def test_old_format_still_valid(cli: Run, notes: Path) -> None:
    save_cards(notes, make_card("alpha-2024"))
    write_island(notes, "pi", FULL | {"sources": ["w:alpha-2024"]})
    write(notes, "islands/pi/answer.md", LABELS + "Answer [@w:alpha-2024].\n")
    status, _, err = check_lines(cli)
    assert status == 0, err
    island = IslandRepository(notes).load("pi")
    assert island.as_of is None
    assert island.builds_on == []
    assert island.claims == []
    assert island.revisions == []
    assert not {"as_of", "builds-on", "claims", "revisions"} & set(
        island_data(notes, "pi")
    )
    assert valid(FULL, schema(), schema())
    view = json.loads(cli("island", "show", "pi", "--json")[1])
    assert view["island"]["as_of"] is None
    assert view["island"]["claims"] == []


def test_new_fields_are_read_and_match_the_schema(
    cli: Run, notes: Path
) -> None:
    report_island(notes)
    assert valid(REPORT, schema(), schema())
    island = IslandRepository(notes).load("pi")
    assert island.as_of == "2026-12-20"
    assert island.builds_on == ["base"]
    assert [c.id for c in island.claims] == ["c1", "c2"]
    assert island.claims[0].evidence[0].page == 2
    assert island.claims[0].evidence[1].stance == "against"
    assert island.revisions[1].removed[0].id == "v:old-2020@published"
    assert island.revisions[1].claims["withdrawn"] == ["c0"]
    # Saving keeps every new field.
    IslandRepository(notes).save(island)
    assert island_data(notes, "pi")["claims"] == REPORT["claims"]
    assert island_data(notes, "pi")["builds-on"] == ["base"]
    status, _, err = check_lines(cli)
    assert status == 0, err


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        ({"as_of": "yesterday"}, "as_of: must be a date"),
        ({"builds-on": "base"}, "builds-on: must be a list"),
        ({"builds-on": ["Bad Code"]}, "builds-on[0]: must be a short code"),
        ({"builds-on": ["a", "a"]}, "builds-on[1]: 'a' is listed more than"),
        ({"builds-on": ["pi"]}, "builds-on[0]: an island cannot build on"),
        ({"claims": {}}, "claims: must be a list"),
        (
            {"claims": [{"id": "c1", "text": "T", "status": "maybe"}]},
            "claims[0].status: 'maybe' is not one of supported, contested, "
            "open",
        ),
        (
            {"claims": [{"id": "C 1", "text": "T", "status": "open"}]},
            "claims[0].id: must be a lower-case claim ID",
        ),
        (
            {"claims": [{"id": "c1", "status": "open"}]},
            "claims[0].text: must be a non-empty string",
        ),
        (
            {"claims": [{"id": "c1", "text": "T", "status": "open", "x": 1}]},
            "claims[0]: unknown fields x",
        ),
        (
            {"claims": [{"id": "c1", "text": "T", "status": "open"}] * 2},
            "claims[1].id: 'c1' is used more than once",
        ),
        (
            {
                "claims": [
                    {
                        "id": "c1",
                        "text": "T",
                        "status": "open",
                        "evidence": [{"id": "w:a", "stance": "for"}],
                    }
                ]
            },
            "claims[0].evidence[0].id: must be a version ID",
        ),
        (
            {
                "claims": [
                    {
                        "id": "c1",
                        "text": "T",
                        "status": "open",
                        "evidence": [{"id": "v:a@b", "stance": "maybe"}],
                    }
                ]
            },
            "claims[0].evidence[0].stance: 'maybe' is not one of for, against",
        ),
        (
            {
                "claims": [
                    {
                        "id": "c1",
                        "text": "T",
                        "status": "open",
                        "evidence": [
                            {"id": "v:a@b", "stance": "for", "page": 0}
                        ],
                    }
                ]
            },
            "claims[0].evidence[0].page: must be a page number",
        ),
        ({"revisions": [{"added": []}]}, "revisions[0].date: must be a date"),
        (
            {
                "revisions": [
                    {"date": "2026-12-01", "claims": {"added": ["X Y"]}}
                ]
            },
            "revisions[0].claims.added[0]: must be a lower-case claim ID",
        ),
        (
            {"revisions": [{"date": "2026-12-01", "claims": {"gone": []}}]},
            "revisions[0].claims: unknown fields gone",
        ),
        (
            {"revisions": [{"date": "2026-12-01", "added": [{"id": "w:a"}]}]},
            "revisions[0].added[0].id: must be a version ID",
        ),
    ],
)
def test_parser_and_schema_refuse_bad_new_fields(
    change: dict[str, Any], problem: str
) -> None:
    data = BASE | change
    # The schema cannot say "no duplicates" or "not itself"; the parser does.
    semantic = ("is listed more than", "cannot build on", "used more than")
    if not any(word in problem for word in semantic):
        assert not valid(data, schema(), schema())
    with pytest.raises(IslandError) as raised:
        parse_island(yaml.safe_dump(data), "pi")
    assert any(problem in p for p in raised.value.problems), (
        raised.value.problems
    )


def test_claim_status_values_are_the_three_in_the_adr() -> None:
    for value in ("supported", "contested", "open"):
        claim = {"id": "c1", "text": "T", "status": value}
        assert valid(BASE | {"claims": [claim]}, schema(), schema())
        parse_island(yaml.safe_dump(BASE | {"claims": [claim]}), "pi")


def test_evidence_with_missing_version_is_refused(
    cli: Run, notes: Path
) -> None:
    report_island(notes)
    claim = dict(CLAIMS[1])
    claim["evidence"] = [{"id": "v:alpha-2024@preprint", "stance": "for"}]
    write_island(notes, "pi", REPORT | {"claims": [CLAIMS[0], claim]})
    status, _, err = check_lines(cli)
    assert status == 1
    assert (
        "  islands/pi/island.yaml: claims[1].evidence[0]: "
        "'v:alpha-2024@preprint' has no source card version; add the "
        "version or remove the evidence." in err
    )


def test_evidence_with_missing_card_is_refused(cli: Run, notes: Path) -> None:
    report_island(notes)
    claim = dict(CLAIMS[1])
    claim["evidence"] = [{"id": "v:ghost-2024@published", "stance": "for"}]
    write_island(notes, "pi", REPORT | {"claims": [claim]})
    status, _, err = check_lines(cli)
    assert status == 1
    assert any(
        "claims[0].evidence[0]: 'v:ghost-2024@published'" in e for e in err
    )


def test_evidence_page_past_the_last_page_is_refused(
    cli: Run, notes: Path, store: ContentStore
) -> None:
    digest = store.put_bytes(PDF, level="personal").address
    save_cards(notes, make_card("alpha-2024", digest=digest))
    assert cli("extract", "w:alpha-2024")[0] == 0

    def claim(page: int) -> dict[str, Any]:
        return {
            "id": "c1",
            "text": "T",
            "status": "open",
            "evidence": [
                {"id": "v:alpha-2024@published", "page": page, "stance": "for"}
            ],
        }

    write_island(notes, "pi", BASE | {"claims": [claim(3)]})
    assert cli("check")[0] == 0
    write_island(notes, "pi", BASE | {"claims": [claim(4)]})
    status, _, err = cli("check")[0], None, cli("check")[2]
    assert status == 1
    assert (
        "islands/pi/island.yaml: claims[0].evidence[0]: page 4 is past the "
        "last page 3 of 'v:alpha-2024@published'" in err
    )


def test_revision_added_evidence_must_exist(cli: Run, notes: Path) -> None:
    report_island(notes)
    revision = {
        "date": "2026-12-01",
        "added": [{"id": "v:alpha-2024@nope"}],
    }
    write_island(notes, "pi", REPORT | {"revisions": [revision]})
    status, _, err = check_lines(cli)
    assert status == 1
    assert any("revisions[0].added[0]: 'v:alpha-2024@nope'" in e for e in err)


def test_builds_on_missing_island_is_refused(cli: Run, notes: Path) -> None:
    report_island(notes, {"builds-on": ["nowhere"]})
    status, _, err = check_lines(cli)
    assert status == 1
    assert (
        "  islands/pi/island.yaml: builds-on[0]: island 'nowhere' does not "
        "exist; build on an existing island or remove it." in err
    )


def test_builds_on_cycle_rejected(cli: Run, notes: Path) -> None:
    save_cards(notes, make_card("alpha-2024"))
    write_island(notes, "a", BASE | {"builds-on": ["b"]})
    write_island(notes, "b", BASE | {"builds-on": ["c"]})
    write_island(notes, "c", BASE | {"builds-on": ["a"]})
    write_island(notes, "d", BASE | {"builds-on": ["a"]})
    status, _, err = check_lines(cli)
    assert status == 1
    cycles = [line for line in err if "cycle" in line]
    assert cycles == [
        "  islands/a/island.yaml: builds-on: islands build on each other in "
        "a cycle: a -> b -> c -> a; remove one builds-on entry."
    ]


def test_builds_on_chain_without_a_cycle_passes(cli: Run, notes: Path) -> None:
    write_island(notes, "a", BASE)
    write_island(notes, "b", BASE | {"builds-on": ["a"]})
    write_island(notes, "c", BASE | {"builds-on": ["a", "b"]})
    status, _, err = check_lines(cli)
    assert status == 0, err


def test_duplicate_claim_ids_are_refused_on_load(notes: Path) -> None:
    claim = {"id": "c1", "text": "T", "status": "open"}
    with pytest.raises(IslandError) as raised:
        parse_island(yaml.safe_dump(BASE | {"claims": [claim, claim]}), "pi")
    assert any(
        "'c1' is used more than once" in p for p in raised.value.problems
    )


def test_island_show_json_has_the_new_fields(cli: Run, notes: Path) -> None:
    report_island(notes)
    status, out, err = cli("island", "show", "pi", "--json", "--skip-store")
    assert status == 0, err
    header = json.loads(out)["island"]
    assert header["as_of"] == "2026-12-20"
    assert header["builds_on"] == ["base"]
    assert header["claims"][0] == {
        "id": "c1",
        "text": "Injection works through retrieved text.",
        "status": "supported",
        "evidence": [
            {"id": "v:alpha-2024@published", "page": 2, "stance": "for"},
            {"id": "v:beta-2024@published", "page": None, "stance": "against"},
        ],
    }
    assert header["revisions"][1]["date"] == "2026-12-20"
    assert header["revisions"][1]["claims"] == {
        "added": ["c2"],
        "changed": ["c1"],
        "withdrawn": ["c0"],
    }
    assert header["revisions"][0]["removed"] == []


def test_island_show_text_prints_the_new_fields(cli: Run, notes: Path) -> None:
    report_island(notes)
    status, out, _ = cli("island", "show", "pi", "--skip-store")
    assert status == 0
    assert "as of: 2026-12-20" in out
    assert "builds on: base" in out
    assert "  c1  supported  Injection works through retrieved text." in out
    assert "revisions: 2" in out


def test_readme_documents_the_new_island_fields() -> None:
    text = README.read_text(encoding="utf-8")
    for word in ("as_of", "revisions", "claims", "builds-on", "supported"):
        assert word in text


# #139: notes stay in notes/ and the island lists them under `notes:`.


def note_island(**extra: object) -> dict[str, Any]:
    return BASE | {"sources": ["w:alpha-2024"]} | extra


def test_notes_field_is_read_written_and_matches_the_schema(
    cli: Run, notes: Path
) -> None:
    data = note_island(notes=["notes/a.md", "projects/b.md"])
    assert valid(data, schema(), schema())
    island = parse_island(yaml.safe_dump(data), "pi")
    assert island.notes == ["notes/a.md", "projects/b.md"]
    write_island(notes, "pi", data)
    assert island_data(notes, "pi")["notes"] == ["notes/a.md", "projects/b.md"]
    assert not valid(note_island(notes=["islands/pi/a.md"]), schema(), schema())


def test_duplicate_listed_note_is_refused() -> None:
    data = note_island(notes=["notes/a.md", "notes/a.md"])
    with pytest.raises(IslandError) as raised:
        parse_island(yaml.safe_dump(data), "pi")
    assert any(
        "notes[1]: 'notes/a.md' is listed twice" in p
        for p in raised.value.problems
    )


def test_old_island_without_notes_field_still_valid() -> None:
    island = parse_island(yaml.safe_dump(note_island()), "pi")
    assert island.notes == []


def test_check_refuses_a_listed_note_that_does_not_exist(
    cli: Run, notes: Path
) -> None:
    save_cards(notes, make_card("alpha-2024"))
    write(notes, "notes/here.md", LABELS + "Claim [@w:alpha-2024].\n")
    write_island(
        notes, "pi", note_island(notes=["notes/here.md", "notes/gone.md"])
    )
    status, _, err = check_lines(cli)
    assert status == 1
    assert (
        "  islands/pi/island.yaml: notes[1]: note 'notes/gone.md' does not "
        "exist"
    ) in err
    assert not any("notes[0]" in line for line in err)


def test_check_passes_when_listed_notes_exist(cli: Run, notes: Path) -> None:
    save_cards(notes, make_card("alpha-2024"))
    write(notes, "notes/a.md", LABELS + "Claim [@w:alpha-2024].\n")
    write(notes, "projects/b.md", LABELS + "Claim [@w:alpha-2024].\n")
    write_island(
        notes, "pi", note_island(notes=["notes/a.md", "projects/b.md"])
    )
    status, out, err = check_lines(cli)
    assert (status, err) == (0, [])
    assert out[1] == "OK: Checked 1 source card, 2 notes, and 1 island."


def test_notes_field_keeps_citations(cli: Run, notes: Path) -> None:
    """Moving a note out of the island folder keeps what the island shows."""
    save_cards(notes, make_card("alpha-2024"), make_card("beta-2024"))
    text = LABELS + "Claim [@w:alpha-2024, p.2].\n\nPlain.\n"
    data = note_island(sources=["w:alpha-2024", "w:beta-2024"])
    write_island(notes, "pi", data)
    write(notes, "islands/pi/a.md", text)
    before = cli("island", "show", "pi", "--skip-store", "--json")
    assert before[0] == 0
    assert cli("layout")[0] == 0
    layout_before = json.loads(cli("layout")[1])

    (notes / "islands/pi/a.md").unlink()
    write(notes, "notes/a.md", text)
    write_island(notes, "pi", data | {"notes": ["notes/a.md"]})
    after = cli("island", "show", "pi", "--skip-store", "--json")
    assert after[0] == 0
    first = json.loads(before[1])
    second = json.loads(after[1])
    assert second["progress"] == first["progress"]
    assert [c["id"] for c in second["cards"]] == [
        c["id"] for c in first["cards"]
    ]
    assert second["progress"]["cited"] == 1
    assert second["citations"][0]["note"] == "notes/a.md"
    assert json.loads(cli("layout")[1]) == layout_before
    status, _, err = check_lines(cli)
    assert (status, err) == (0, [])


def test_two_islands_cite_one_note(cli: Run, notes: Path) -> None:
    save_cards(notes, make_card("alpha-2024"), make_card("beta-2024"))
    write(
        notes,
        "notes/shared.md",
        LABELS + "Both [@w:alpha-2024].\n\nOnly one [@w:beta-2024].\n",
    )
    write_island(
        notes,
        "one",
        note_island(sources=["w:alpha-2024"], notes=["notes/shared.md"]),
    )
    write_island(
        notes,
        "two",
        note_island(
            sources=["w:alpha-2024", "w:beta-2024"], notes=["notes/shared.md"]
        ),
    )
    write_island(notes, "three", note_island(sources=["w:alpha-2024"]))
    for code, cited in (("one", 1), ("two", 2), ("three", 0)):
        status, out, err = cli("island", "show", code, "--skip-store", "--json")
        assert status == 0, err
        view = json.loads(out)
        assert view["progress"]["cited"] == cited
        assert view["progress"]["notes"] == (0 if code == "three" else 1)
    layout = json.loads(cli("layout")[1])
    counts = {
        i["code"]: {h["id"]: h["citing_notes"] for h in i["houses"]}
        for i in layout["islands"]
    }
    assert counts["one"]["w:alpha-2024"] == 1
    assert counts["two"] == {"w:alpha-2024": 1, "w:beta-2024": 1}
    assert counts["three"]["w:alpha-2024"] == 0
    status, _, err = check_lines(cli)
    assert (status, err) == (0, [])


def test_legacy_location_warns(cli: Run, notes: Path) -> None:
    """A note in the island folder is read and draws a warning."""
    save_cards(notes, make_card("alpha-2024"))
    write_island(notes, "pi", note_island())
    write(notes, "islands/pi/a.md", LABELS + "Claim [@w:alpha-2024].\n")
    status, out, err = check_lines(cli)
    assert status == 0
    assert err == [
        "WARNING: islands/pi/a.md: note is inside the island folder; move it "
        "to 'notes/' and list it under 'notes:' in "
        "islands/pi/island.yaml. This location is read for one more version."
    ]
    status, out, _ = cli("island", "show", "pi", "--skip-store", "--json")
    view = json.loads(out)
    assert view["progress"]["notes"] == 1
    assert view["progress"]["cited"] == 1


def test_legacy_note_is_still_checked_like_a_note(
    cli: Run, notes: Path
) -> None:
    write_island(notes, "pi", note_island())
    write(notes, "islands/pi/a.md", LABELS + "Claim [@w:missing-2024].\n")
    status, _, err = check_lines(cli)
    assert status == 1
    assert (
        "  islands/pi/a.md:5: 'w:missing-2024' has no source card or version"
        in err
    )


def test_conclusion_new_form_is_repository_relative(
    cli: Run, notes: Path
) -> None:
    write(notes, "notes/answer.md", LABELS + "Answer.\n")
    write_island(
        notes,
        "pi",
        note_island(status="concluded", conclusion="notes/answer.md"),
    )
    save_cards(notes, make_card("alpha-2024"))
    status, _, err = check_lines(cli)
    assert (status, err) == (0, [])
    status, out, _ = cli("island", "show", "pi", "--skip-store", "--json")
    assert json.loads(out)["island"]["conclusion"] == "notes/answer.md"


def test_conclusion_old_form_is_read_and_warns(cli: Run, notes: Path) -> None:
    write(notes, "islands/pi/answer.md", LABELS + "Answer.\n")
    write_island(
        notes, "pi", note_island(status="concluded", conclusion="answer.md")
    )
    save_cards(notes, make_card("alpha-2024"))
    status, _, err = check_lines(cli)
    assert status == 0
    assert (
        "WARNING: islands/pi/island.yaml: conclusion: 'answer.md' is "
        "relative to the island folder; write 'islands/pi/answer.md', "
        "relative to the notes repository. The old form is read for one "
        "more version."
    ) in err
    status, out, _ = cli("island", "show", "pi", "--skip-store", "--json")
    assert json.loads(out)["island"]["conclusion"] == "islands/pi/answer.md"


def test_conclude_accepts_the_old_form_and_stores_the_new_one(
    cli: Run, notes: Path
) -> None:
    write_island(notes, "pi", BASE)
    write(notes, "islands/pi/answer.md", LABELS + "Answer.\n")
    status, _, err = cli("island", "conclude", "pi", "answer.md")
    assert status == 0, err
    assert island_data(notes, "pi")["conclusion"] == "islands/pi/answer.md"


def test_readme_documents_the_notes_field() -> None:
    text = README.read_text(encoding="utf-8")
    assert "`notes`" in text
    assert "notes: [" in text
    assert "過渡期" in text


# #142: island commands to revise, claim, and build on islands.

HEADER = "workspace: solo\n"
ALPHA = "v:alpha-2024@published"
BETA = "v:beta-2024@published"


def command_island(notes: Path) -> None:
    save_cards(notes, make_card("alpha-2024"), make_card("beta-2024"))
    write_island(notes, "pi", BASE)


def tree(notes: Path) -> dict[str, bytes]:
    return {
        str(p.relative_to(notes)): p.read_bytes()
        for p in sorted(notes.rglob("*"))
        if p.is_file()
    }


def test_revise_adds_a_revision_and_updates_as_of(
    cli: Run, notes: Path
) -> None:
    command_island(notes)
    status, out, err = cli(
        "island", "revise", "pi", "--add", f"{ALPHA}#2", "--remove", BETA
    )
    assert status == 0, err
    assert out == HEADER + (
        "OK: Recorded a revision of island 'pi' dated 2026-12-09; it is "
        "now as of 2026-12-09.\n"
    )
    data = island_data(notes, "pi")
    assert data["as_of"] == "2026-12-09"
    assert data["revisions"] == [
        {
            "date": "2026-12-09",
            "added": [{"id": ALPHA, "page": 2}],
            "removed": [{"id": BETA}],
        }
    ]


def test_revise_needs_evidence_and_writes_nothing(
    cli: Run, notes: Path
) -> None:
    command_island(notes)
    before = tree(notes)
    status, out, err = cli("island", "revise", "pi")
    assert (status, out) == (1, HEADER)
    assert "no evidence was given" in err
    assert tree(notes) == before


def test_revise_json(cli: Run, notes: Path) -> None:
    command_island(notes)
    status, out, _ = cli("island", "revise", "pi", "--add", ALPHA, "--json")
    assert status == 0
    document = json.loads(out)
    assert document["schema"] == 1
    assert document["code"] == "pi"
    assert document["action"] == "revise"
    assert document["changed"] is True
    assert document["as_of"] == "2026-12-09"
    assert document["revisions"] == 1


def test_claim_add_set_and_check_passes(cli: Run, notes: Path) -> None:
    command_island(notes)
    status, out, err = cli(
        "island",
        "claim",
        "add",
        "pi",
        "c1",
        "--text",
        "Injection works through retrieved text.",
        "--status",
        "supported",
        "--for",
        f"{ALPHA}#2",
        "--against",
        BETA,
    )
    assert status == 0, err
    assert out == HEADER + "OK: Added claim 'c1' to island 'pi'.\n"
    status, out, err = cli(
        "island", "claim", "set", "pi", "c1", "--status", "contested"
    )
    assert status == 0, err
    assert out == HEADER + "OK: Changed claim 'c1' of island 'pi'.\n"
    data = island_data(notes, "pi")
    assert data["claims"] == [
        {
            "id": "c1",
            "text": "Injection works through retrieved text.",
            "status": "contested",
            "evidence": [
                {"id": ALPHA, "page": 2, "stance": "for"},
                {"id": BETA, "stance": "against"},
            ],
        }
    ]
    # One revision for the day logs both changes by claim ID.
    assert data["revisions"] == [
        {
            "date": "2026-12-09",
            "claims": {"added": ["c1"], "changed": ["c1"]},
        }
    ]
    assert data["as_of"] == "2026-12-09"
    status, _, err = check_lines(cli)
    assert status == 0, err


def test_claim_set_changes_text_and_evidence(cli: Run, notes: Path) -> None:
    command_island(notes)
    cli("island", "claim", "add", "pi", "c1", "--text", "A.", "--for", ALPHA)
    status, _, err = cli(
        "island",
        "claim",
        "set",
        "pi",
        "c1",
        "--text",
        "B.",
        "--against",
        ALPHA,
    )
    assert status == 0, err
    claim = island_data(notes, "pi")["claims"][0]
    assert claim["text"] == "B."
    assert claim["status"] == "open"
    assert claim["evidence"] == [{"id": ALPHA, "stance": "against"}]


def test_claim_set_needs_a_change_and_a_known_claim(
    cli: Run, notes: Path
) -> None:
    command_island(notes)
    cli("island", "claim", "add", "pi", "c1", "--text", "A.")
    before = tree(notes)
    status, _, err = cli("island", "claim", "set", "pi", "c1")
    assert status == 1
    assert "nothing to set" in err
    status, _, err = cli("island", "claim", "set", "pi", "c9", "--text", "X.")
    assert status == 1
    assert "Claim 'c9' was not found on island 'pi'" in err
    assert tree(notes) == before


def test_claim_add_refuses_a_duplicate_id(cli: Run, notes: Path) -> None:
    command_island(notes)
    cli("island", "claim", "add", "pi", "c1", "--text", "A.")
    before = tree(notes)
    status, _, err = cli("island", "claim", "add", "pi", "c1", "--text", "B.")
    assert status == 1
    assert "island 'pi' already has it" in err
    assert tree(notes) == before


def test_retract_logs_withdrawn(cli: Run, notes: Path) -> None:
    command_island(notes)
    cli("island", "claim", "add", "pi", "c1", "--text", "A.", "--for", ALPHA)
    cli("island", "claim", "add", "pi", "c2", "--text", "B.")
    status, out, err = cli("island", "claim", "retract", "pi", "c1")
    assert status == 0, err
    assert out == HEADER + (
        "OK: Retracted claim 'c1' of island 'pi' and logged it as withdrawn.\n"
    )
    data = island_data(notes, "pi")
    assert [c["id"] for c in data["claims"]] == ["c2"]
    assert data["revisions"][-1]["claims"]["withdrawn"] == ["c1"]
    # The log keeps the ID; the status set stays three values.
    assert data["revisions"][-1]["claims"]["added"] == ["c1", "c2"]
    assert check_lines(cli)[0] == 0
    # A withdrawn ID is not reused: the log would mean two claims.
    status, _, err = cli("island", "claim", "add", "pi", "c1", "--text", "C.")
    assert status == 1
    assert "withdrew it earlier" in err
    assert [c["id"] for c in island_data(notes, "pi")["claims"]] == ["c2"]


def test_retract_of_an_unknown_claim_writes_nothing(
    cli: Run, notes: Path
) -> None:
    command_island(notes)
    before = tree(notes)
    status, _, err = cli("island", "claim", "retract", "pi", "c1")
    assert status == 1
    assert "Claim 'c1' was not found" in err
    assert tree(notes) == before


def test_claim_json(cli: Run, notes: Path) -> None:
    command_island(notes)
    status, out, _ = cli(
        "island", "claim", "add", "pi", "c1", "--text", "A.", "--json"
    )
    assert status == 0
    document = json.loads(out)
    assert document["action"] == "claim-add"
    assert document["subject"] == "c1"
    status, out, _ = cli("island", "claim", "retract", "pi", "c1", "--json")
    assert json.loads(out)["action"] == "claim-retract"


def test_build_on_sets_the_relation(cli: Run, notes: Path) -> None:
    command_island(notes)
    write_island(notes, "old", BASE)
    status, out, err = cli("island", "build-on", "pi", "old")
    assert status == 0, err
    assert out == HEADER + "OK: Island 'pi' now builds on 'old'.\n"
    assert island_data(notes, "pi")["builds-on"] == ["old"]
    status, out, _ = cli("island", "build-on", "pi", "old")
    assert status == 0
    assert out == HEADER + "NOTICE: Island 'pi' already has 'old'.\n"
    assert island_data(notes, "pi")["builds-on"] == ["old"]
    status, out, _ = cli("island", "build-on", "pi", "old", "--json")
    assert json.loads(out)["changed"] is False


def test_build_on_cycle_is_rejected_and_writes_nothing(
    cli: Run, notes: Path
) -> None:
    write_island(notes, "a", BASE | {"builds-on": ["b"]})
    write_island(notes, "b", BASE | {"builds-on": ["c"]})
    write_island(notes, "c", BASE)
    before = tree(notes)
    status, out, err = cli("island", "build-on", "c", "a")
    assert (status, out) == (1, HEADER)
    assert "build on each other in a cycle: c -> a -> b -> c" in err
    assert tree(notes) == before
    status, _, err = cli("island", "build-on", "c", "c")
    assert status == 1
    assert "cannot build on itself" in err
    assert tree(notes) == before


def test_build_on_unknown_island_is_rejected(cli: Run, notes: Path) -> None:
    command_island(notes)
    before = tree(notes)
    status, _, err = cli("island", "build-on", "pi", "nowhere")
    assert status == 1
    assert "island 'nowhere' does not exist" in err
    assert tree(notes) == before


def test_new_builds_on(cli: Run, notes: Path) -> None:
    write_island(notes, "old", BASE)
    write_island(notes, "older", BASE)
    status, _, err = cli(
        "island",
        "new",
        "fresh",
        "--kind",
        "once",
        "--question",
        "Why?",
        "--builds-on",
        "old",
        "--builds-on",
        "older",
    )
    assert status == 0, err
    assert island_data(notes, "fresh")["builds-on"] == ["old", "older"]
    assert check_lines(cli)[0] == 0


def test_new_builds_on_unknown_island_creates_nothing(
    cli: Run, notes: Path
) -> None:
    before = tree(notes)
    status, _, err = cli(
        "island",
        "new",
        "fresh",
        "--kind",
        "once",
        "--question",
        "Why?",
        "--builds-on",
        "nowhere",
    )
    assert status == 1
    assert "island 'nowhere' does not exist" in err
    assert tree(notes) == before
    assert not (notes / "islands" / "fresh").exists()


def test_new_builds_on_cycle_creates_nothing(cli: Run, notes: Path) -> None:
    # 'a' already names the island that is about to be created.
    write_island(notes, "a", BASE | {"builds-on": ["fresh"]})
    before = tree(notes)
    status, _, err = cli(
        "island",
        "new",
        "fresh",
        "--kind",
        "once",
        "--question",
        "Why?",
        "--builds-on",
        "a",
    )
    assert status == 1
    assert "cycle: fresh -> a -> fresh" in err
    assert tree(notes) == before


def test_new_json(cli: Run, notes: Path) -> None:
    status, out, _ = cli(
        "island", "new", "x", "--kind", "once", "--question", "Why?", "--json"
    )
    assert status == 0
    document = json.loads(out)
    assert (document["code"], document["action"]) == ("x", "new")


def test_cite_lists_the_note(cli: Run, notes: Path) -> None:
    command_island(notes)
    write(notes, "notes/overview.md", LABELS + "Text.\n")
    status, out, err = cli("island", "cite", "pi", "notes/overview.md")
    assert status == 0, err
    assert (
        out == HEADER + "OK: Listed note 'notes/overview.md' on island 'pi'.\n"
    )
    assert island_data(notes, "pi")["notes"] == ["notes/overview.md"]
    status, out, _ = cli("island", "cite", "pi", "notes/overview.md")
    assert out.removeprefix(HEADER).startswith(
        "NOTICE: Island 'pi' already has"
    )
    assert island_data(notes, "pi")["notes"] == ["notes/overview.md"]
    status, out, _ = cli("island", "cite", "pi", "notes/overview.md", "--json")
    assert json.loads(out)["changed"] is False


@pytest.mark.parametrize(
    ("note", "message"),
    [
        ("notes/missing.md", "note 'notes/missing.md' does not exist"),
        ("elsewhere/x.md", "under 'notes/' or 'projects/'"),
        ("notes/x.txt", "under 'notes/' or 'projects/'"),
    ],
)
def test_cite_refuses_a_bad_note_and_writes_nothing(
    cli: Run, notes: Path, note: str, message: str
) -> None:
    command_island(notes)
    before = tree(notes)
    status, out, err = cli("island", "cite", "pi", note)
    assert (status, out) == (1, HEADER)
    assert message in err
    assert tree(notes) == before


def test_command_validates_before_write(cli: Run, notes: Path) -> None:
    command_island(notes)
    before = tree(notes)
    unknown = "v:ghost-2024@published"
    for argv in (
        ["revise", "pi", "--add", unknown],
        ["claim", "add", "pi", "c1", "--text", "A.", "--for", unknown],
        ["claim", "add", "pi", "C 1", "--text", "A."],
    ):
        status, out, err = cli("island", *argv)
        assert (status, out) == (1, HEADER)
        assert "ERROR:" in err
        assert tree(notes) == before
    status, _, err = cli("island", "revise", "pi", "--add", unknown)
    assert (
        f"islands/pi/island.yaml: revisions[0].added[0]: '{unknown}' has no "
        "source card version" in err
    )
    # An evidence ID that is not a version ID is refused by the parser.
    with pytest.raises(SystemExit):
        cli("island", "revise", "pi", "--add", "alpha")
    assert tree(notes) == before
    # What the commands do write passes the whole-repository check.
    assert cli("island", "revise", "pi", "--add", ALPHA)[0] == 0
    assert check_lines(cli)[0] == 0


def test_command_failure_on_an_invalid_island_file_writes_nothing(
    cli: Run, notes: Path
) -> None:
    write_island(notes, "pi", BASE | {"kind": "bogus"})
    before = tree(notes)
    status, _, err = cli("island", "cite", "pi", "notes/x.md")
    assert status == 1
    assert "Island 'pi' is not valid" in err
    assert tree(notes) == before


def test_commands_refuse_an_archived_island(cli: Run, notes: Path) -> None:
    command_island(notes)
    cli("island", "archive", "pi")
    before = tree(notes)
    for argv in (
        ["revise", "pi", "--add", ALPHA],
        ["claim", "add", "pi", "c1", "--text", "A."],
        ["build-on", "pi", "pi2"],
        ["cite", "pi", "notes/x.md"],
    ):
        status, _, err = cli("island", *argv)
        assert status == 1
        assert "it is archived" in err
    assert tree(notes) == before


def test_empty_island_gets_a_report_from_commands_alone(
    cli: Run, notes: Path
) -> None:
    save_cards(notes, make_card("alpha-2024"), make_card("beta-2024"))
    assert (
        cli("island", "new", "base", "--kind", "once", "--question", "Q?")[0]
        == 0
    )
    cli(
        "island",
        "new",
        "pi",
        "--kind",
        "once",
        "--question",
        "Q?",
        "--builds-on",
        "base",
    )
    assert cli("island", "revise", "pi", "--add", ALPHA)[0] == 0
    assert cli("island", "claim", "add", "pi", "c1", "--text", "A.")[0] == 0
    assert (
        cli(
            "island", "claim", "add", "pi", "c2", "--text", "B.", "--for", BETA
        )[0]
        == 0
    )
    status, _, err = check_lines(cli)
    assert status == 0, err


def test_readme_documents_the_island_report_commands() -> None:
    text = README.read_text(encoding="utf-8")
    for usage in (
        "island revise",
        "island claim add",
        "island claim set",
        "island claim retract",
        "island build-on",
        "island cite",
        "--builds-on",
        "withdrawn",
    ):
        assert usage in text


# Issue 174: stale islands, new cards under the topics an island cites.

TOPICS = """\
topics:
  - id: prompt-isolation
    name: Prompt isolation
    children:
      - id: sandboxing
        name: Sandboxing
  - id: other
    name: Other
assign:
  w:old-card: [prompt-isolation]
  w:fresh-card: [prompt-isolation]
  w:child-card: [sandboxing]
  w:other-card: [other]
  w:early-card: [prompt-isolation]
"""


def stale_card(short: str, added: str) -> SourceCard:
    card = make_card(short)
    card.added = added
    return card


STALE_CARDS = (
    ("old-card", "2026-12-01"),
    ("early-card", "2026-12-04"),
    ("fresh-card", "2026-12-08"),
    ("child-card", "2026-12-07"),
    ("other-card", "2026-12-08"),
)
STALE_ISLAND = BASE | {
    "title": "Prompt isolation defense",
    "sources": ["w:old-card"],
    "as_of": "2026-12-05",
    "revisions": [
        {"date": "2026-12-03", "added": [{"id": "v:old-card@published"}]},
        {"date": "2026-12-05"},
    ],
}


@pytest.fixture
def stale_notes(notes: Path) -> Path:
    """An island revised on 2026-12-05 that cites prompt-isolation."""
    save_cards(notes, *(stale_card(*card) for card in STALE_CARDS))
    write(notes, "topics.yaml", TOPICS)
    write_island(notes, "pi-defense", STALE_ISLAND)
    return notes


def load_stale(notes: Path, code: str = "pi-defense") -> IslandStaleness:
    island = IslandRepository(notes).load(code)
    cards = CardRepository(notes).load_valid()[0]
    return island_staleness(island, cards, load_topics(notes))


def test_staleness_cases(stale_notes: Path) -> None:
    """New, old, same-day, other-topic, and already-listed cards."""
    result = load_stale(stale_notes)
    assert [c.id for c in result.cards] == ["w:child-card", "w:fresh-card"]
    assert result.as_of == "2026-12-05"
    assert result.revision == 2
    assert result.topics == ["prompt-isolation", "sandboxing"]
    fresh = result.cards[1]
    assert (fresh.title, fresh.added) == ("Title of fresh-card", "2026-12-08")
    assert fresh.evidence == "v:fresh-card@published"


def test_island_staleness_no_new_cards(stale_notes: Path) -> None:
    write_island(
        stale_notes,
        "quiet",
        BASE | {"sources": ["w:old-card"], "as_of": "2026-12-09"},
    )
    assert load_stale(stale_notes, "quiet").cards == []


def test_island_staleness_new_card_in_subtopic(stale_notes: Path) -> None:
    write(
        stale_notes,
        "topics.yaml",
        TOPICS.replace(
            "w:old-card: [prompt-isolation]", "w:old-card: [sandboxing]"
        ).replace("w:fresh-card: [prompt-isolation]", "w:fresh-card: [other]"),
    )
    # The island cites 'sandboxing' only; a card in the parent is not new.
    result = load_stale(stale_notes)
    assert [c.id for c in result.cards] == ["w:child-card"]
    write(
        stale_notes,
        "topics.yaml",
        TOPICS.replace(
            "w:child-card: [sandboxing]", "w:child-card: [sandboxing]"
        ),
    )
    # Citing the parent covers the subtopic.
    assert "w:child-card" in [c.id for c in load_stale(stale_notes).cards]


def test_island_staleness_without_topics_file(stale_notes: Path) -> None:
    (stale_notes / "topics.yaml").unlink()
    assert load_stale(stale_notes).cards == []


def test_island_staleness_uses_created_without_revisions(
    stale_notes: Path,
) -> None:
    write_island(stale_notes, "fresh", BASE | {"sources": ["w:old-card"]})
    result = load_stale(stale_notes, "fresh")
    assert result.as_of == "2026-12-01"
    assert result.revision == 0
    assert result.cards[0].id == "w:early-card"


def test_stale_list_leaves_out_archived_islands(
    cli: Run, stale_notes: Path
) -> None:
    write_island(
        stale_notes,
        "gone",
        BASE | {"status": "archived", "sources": ["w:old-card"]},
    )
    status, out, _ = cli("island", "stale", "--json")
    assert status == 0
    codes = [i["code"] for i in json.loads(out)["islands"]]
    assert codes == ["pi-defense"]
    status, out, _ = cli("island", "stale", "gone")
    assert (status, "No active islands" in out) == (0, True)


def test_island_stale_command_text(cli: Run, stale_notes: Path) -> None:
    write_island(
        stale_notes,
        "quiet",
        BASE | {"sources": ["w:old-card"], "as_of": "2026-12-09"},
    )
    status, out, err = cli("island", "stale")
    assert (status, err) == (0, "")
    assert out.splitlines()[1:] == [
        "pi-defense  r2  as of 2026-12-05  2 new cards",
        "  w:child-card  2026-12-07  Title of child-card",
        "  w:fresh-card  2026-12-08  Title of fresh-card",
        "quiet  r0  as of 2026-12-09  no new cards",
    ]
    assert str(stale_notes) not in out
    status, one, _ = cli("island", "stale", "quiet")
    assert one.splitlines()[1:] == ["quiet  r0  as of 2026-12-09  no new cards"]
    status, _, err = cli("island", "stale", "nowhere")
    assert status != 0


def test_island_stale_json_matches_text(cli: Run, stale_notes: Path) -> None:
    _, out, _ = cli("island", "stale", "--json")
    document = json.loads(out)
    row = document["islands"][0]
    _, text, _ = cli("island", "stale")
    lines = text.splitlines()[1:]
    assert lines[0] == (
        f"{row['code']}  r{row['revision']}  as of {row['as_of']}  "
        f"{len(row['cards'])} new cards"
    )
    assert lines[1:] == [
        f"  {c['id']}  {c['added']}  {c['title']}" for c in row["cards"]
    ]
    assert str(stale_notes) not in out


def test_island_stale_is_documented() -> None:
    text = README.read_text(encoding="utf-8")
    assert "island stale" in text
    assert "/api/stale" in text
