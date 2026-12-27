import io
import json
from collections.abc import Callable
from pathlib import Path

import pytest
from conftest import FakeHttp
from test_islands import make_card

from csarc_skypiea.cards import CardRepository
from csarc_skypiea.cli import main
from csarc_skypiea.topics import (
    MAX_DEPTH,
    TOPICS_FILE,
    TopicsError,
    TopicTree,
    add_topic,
    assign_card,
    load_topics,
    parse_topics,
    resolve_topics,
    validate_topics,
)

Run = Callable[..., tuple[int, str, str]]
README = Path(__file__).parent.parent / "README.md"
CARDS = {"w:a", "w:b", "w:c"}

TREE = """\
topics:
  - id: attacks
    name: Attacks
    children:
      - id: injection
        name: Injection
  - id: defenses
    name: Defenses
assign:
  w:a: [injection]
  w:b: [attacks, defenses]
"""


@pytest.fixture
def notes(tmp_path: Path) -> Path:
    path = tmp_path / "notes-repo"
    path.mkdir()
    CardRepository(path).save(make_card("a"))
    CardRepository(path).save(make_card("b"))
    CardRepository(path).save(make_card("c"))
    return path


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


def problems_of(text: str) -> list[str]:
    try:
        tree = parse_topics(text)
    except TopicsError as error:
        return list(error.problems)
    return validate_topics(tree, CARDS, None)


def nested(depth: int) -> str:
    lines = ["topics:"]
    for level in range(depth):
        pad = "  " * (level * 2 + 1)
        lines.append(f"{pad}- id: t{level}")
        lines.append(f"{pad}  name: T{level}")
        if level < depth - 1:
            lines.append(f"{pad}  children:")
    return "\n".join(lines) + "\n"


# AC1: the file loads.


def test_load_tree_and_assign(notes: Path) -> None:
    (notes / TOPICS_FILE).write_text(TREE, encoding="utf-8")
    tree = load_topics(notes)
    assert isinstance(tree, TopicTree)
    assert [t.id for t in tree.topics] == ["attacks", "defenses"]
    assert tree.topics[0].children[0].name == "Injection"
    assert tree.assign == {
        "w:a": ("injection",),
        "w:b": ("attacks", "defenses"),
    }
    assert validate_topics(tree, CARDS, None) == []


def test_not_valid_yaml_or_shape() -> None:
    with pytest.raises(TopicsError):
        parse_topics("topics: [unclosed")
    with pytest.raises(TopicsError) as info:
        parse_topics("topics: nope\nassign: []\nextra: 1\n")
    assert len(info.value.problems) == 3


# AC2: one test per rule.


def test_duplicate_id_rejected() -> None:
    text = (
        "topics:\n  - id: x\n    name: X\n"
        "  - id: y\n    name: Y\n    children:\n"
        "      - id: x\n        name: Z\n"
    )
    found = problems_of(text)
    assert any("'x'" in p and "more than once" in p for p in found)


def test_assign_unknown_card_rejected() -> None:
    found = problems_of(
        "topics:\n  - id: x\n    name: X\nassign:\n  w:zzz: [x]\n"
    )
    assert any("w:zzz" in p and "no source card" in p for p in found)


def test_assign_unknown_topic_rejected() -> None:
    found = problems_of(
        "topics:\n  - id: x\n    name: X\nassign:\n  w:a: [x, nope]\n"
    )
    assert any("'nope'" in p and "not a topic" in p for p in found)


def test_cycle_rejected() -> None:
    text = (
        "topics:\n  - &a\n    id: x\n    name: X\n    children:\n      - *a\n"
    )
    tree_problems = problems_of(text)
    assert any("cycle" in p for p in tree_problems)


def test_depth_limit_rejected() -> None:
    assert MAX_DEPTH == 6
    assert problems_of(nested(6)) == []
    found = problems_of(nested(7))
    assert any("deeper than 6" in p for p in found)


# AC3: uses.


def fake_resolver(
    trees: dict[str, TopicTree],
) -> Callable[[str], TopicTree | None]:
    return trees.get


def team_tree() -> TopicTree:
    return parse_topics(TREE)


def test_uses_parsed_and_validated() -> None:
    with pytest.raises(TopicsError):
        parse_topics("uses: ''\n")
    with pytest.raises(TopicsError):
        parse_topics("uses: [a]\n")
    assert parse_topics("uses: team\n").uses == "team"


def test_uses_resolves_topic_ids_of_other_tree() -> None:
    mine = parse_topics("uses: team\nassign:\n  w:c: [injection]\n")
    resolver = fake_resolver({"team": team_tree()})
    assert validate_topics(mine, CARDS, resolver) == []
    broken = parse_topics("uses: team\nassign:\n  w:c: [nope]\n")
    assert any("'nope'" in p for p in validate_topics(broken, CARDS, resolver))


def test_uses_unknown_workspace_rejected() -> None:
    mine = parse_topics("uses: ghost\n")
    found = validate_topics(mine, CARDS, fake_resolver({}))
    assert any("'ghost'" in p and "not available" in p for p in found)


def test_uses_is_read_only() -> None:
    theirs = team_tree()
    before = repr(theirs)
    mine = parse_topics(
        "topics:\n  - id: mine\n    name: Mine\nuses: team\n"
        "assign:\n  w:c: [injection, mine]\n"
    )
    merged = resolve_topics(mine, fake_resolver({"team": theirs}))
    assert repr(theirs) == before
    assert theirs.assign == {
        "w:a": ("injection",),
        "w:b": ("attacks", "defenses"),
    }
    assert [t.id for t in merged.topics] == ["attacks", "defenses", "mine"]
    assert merged.assign["w:c"] == ("injection", "mine")
    # the other tree's own assignments are not part of my view
    assert "w:a" not in merged.assign


# AC4: missing file.


def test_missing_file_passes_check(cli: Run, notes: Path) -> None:
    assert load_topics(notes) is None
    status, out, err = cli("check", "--store-check", "skip")
    assert status == 0, err
    status, out, err = cli("topics", "--json")
    assert status == 0, err
    document = json.loads(out)
    assert document["topics"] == []
    assert document["unclassified"] == ["w:a", "w:b", "w:c"]


# AC5: topics command.


def test_topics_command_lists_tree_and_cards(cli: Run, notes: Path) -> None:
    (notes / TOPICS_FILE).write_text(TREE, encoding="utf-8")
    status, out, err = cli("topics")
    assert status == 0, err
    lines = out.splitlines()
    assert lines[0].startswith("workspace: ")
    assert "attacks  Attacks" in out
    assert "  injection  Injection" in out
    assert "w:a" in out
    assert "unclassified" in out
    assert "w:c" in out


def test_topics_json_includes_unclassified(cli: Run, notes: Path) -> None:
    (notes / TOPICS_FILE).write_text(TREE, encoding="utf-8")
    status, out, err = cli("topics", "--json")
    assert status == 0, err
    document = json.loads(out)
    assert document["schema"] == 1
    assert document["unclassified"] == ["w:c"]
    top = {t["id"]: t for t in document["topics"]}
    assert top["attacks"]["cards"] == ["w:b"]
    assert top["attacks"]["children"][0]["cards"] == ["w:a"]
    assert top["defenses"]["cards"] == ["w:b"]
    assert document["uses"] is None


def test_topics_command_does_not_write(cli: Run, notes: Path) -> None:
    path = notes / TOPICS_FILE
    path.write_text(TREE, encoding="utf-8")
    cli("topics", "--json")
    assert path.read_text(encoding="utf-8") == TREE


def test_topics_command_error_on_bad_file(cli: Run, notes: Path) -> None:
    (notes / TOPICS_FILE).write_text("topics: nope\n", encoding="utf-8")
    status, _out, err = cli("topics")
    assert status == 1
    assert TOPICS_FILE in err


# check wiring: a wrong id is blocked.


def test_check_blocks_wrong_id(cli: Run, notes: Path) -> None:
    (notes / TOPICS_FILE).write_text(TREE, encoding="utf-8")
    assert cli("check", "--store-check", "skip")[0] == 0
    (notes / TOPICS_FILE).write_text(
        TREE.replace("[injection]", "[wrong]"), encoding="utf-8"
    )
    status, _out, err = cli("check", "--store-check", "skip")
    assert status == 1
    assert "'wrong'" in err
    assert TOPICS_FILE in err


def test_check_reports_unreadable_file(cli: Run, notes: Path) -> None:
    (notes / TOPICS_FILE).write_text("topics: [", encoding="utf-8")
    status, _out, err = cli("check", "--store-check", "skip")
    assert status == 1
    assert TOPICS_FILE in err


def test_check_uses_without_mount_is_warning(cli: Run, notes: Path) -> None:
    (notes / TOPICS_FILE).write_text(
        "uses: team\nassign:\n  w:a: [anything]\n", encoding="utf-8"
    )
    status, _out, err = cli("check", "--store-check", "skip", "--json")
    assert status == 0, err
    document = json.loads(_out)
    assert any("'team'" in w for w in document["warnings"])


# README.


def test_readme_documents_topics() -> None:
    text = README.read_text(encoding="utf-8")
    assert "topics.yaml" in text
    assert "csarc-skypiea topics" in text
    assert "uses:" in text
    assert "6 層" in text


# #156: assign and add keep the comments of the file.

COMMENTED = """\
# Team tree: edit with care.
topics:
  - id: attacks  # the attacks
    name: Attacks
    children:
      - id: injection
        name: Injection
  # defenses come last
  - id: defenses
    name: Defenses
assign:
  # classified by hand
  w:a: [injection]  # first card
  w:b: [attacks, defenses]
"""


def test_assign_keeps_comments(tmp_path: Path) -> None:
    (tmp_path / TOPICS_FILE).write_text(COMMENTED, encoding="utf-8")
    assert assign_card(tmp_path, "w:a", ["defenses"], CARDS) is not None
    text = (tmp_path / TOPICS_FILE).read_text(encoding="utf-8")
    expected = COMMENTED.replace(
        "w:a: [injection]  # first card", "w:a: [defenses]  # first card"
    )
    assert text == expected
    assert assign_card(tmp_path, "w:c", ["attacks"], CARDS) is not None
    assign_card(tmp_path, "w:b", [], CARDS)
    text = (tmp_path / TOPICS_FILE).read_text(encoding="utf-8")
    assert "# Team tree: edit with care." in text
    assert "# defenses come last" in text
    assert "# classified by hand" in text
    assert "# first card" in text
    assert "w:b" not in text
    assert "w:c: [attacks]" in text
    tree = load_topics(tmp_path)
    assert tree is not None
    assert dict(tree.assign) == {"w:a": ("defenses",), "w:c": ("attacks",)}


def test_assign_refuses_to_drop_comments(tmp_path: Path) -> None:
    block = COMMENTED.replace(
        "  w:b: [attacks, defenses]\n", "  w:b:\n    - attacks\n"
    )
    (tmp_path / TOPICS_FILE).write_text(block, encoding="utf-8")
    with pytest.raises(TopicsError, match="has comments"):
        assign_card(tmp_path, "w:b", ["defenses"], CARDS)
    assert (tmp_path / TOPICS_FILE).read_text(encoding="utf-8") == block


def test_assign_without_comments_still_writes(tmp_path: Path) -> None:
    (tmp_path / TOPICS_FILE).write_text(TREE, encoding="utf-8")
    assign_card(tmp_path, "w:c", ["defenses"], CARDS)
    tree = load_topics(tmp_path)
    assert tree is not None
    assert tree.assign["w:c"] == ("defenses",)


def test_add_topic_keeps_comments(tmp_path: Path) -> None:
    (tmp_path / TOPICS_FILE).write_text(COMMENTED, encoding="utf-8")
    add_topic(tmp_path, "attacks", "jailbreak", "Jailbreak", CARDS)
    add_topic(tmp_path, "defenses", "filters", "Filters", CARDS)
    add_topic(tmp_path, None, "misc", "Misc", CARDS)
    text = (tmp_path / TOPICS_FILE).read_text(encoding="utf-8")
    for note in ("# Team tree", "# the attacks", "# defenses come last"):
        assert note in text
    tree = load_topics(tmp_path)
    assert tree is not None
    by_id = {t.id: t for t in tree.topics}
    assert [c.id for c in by_id["attacks"].children] == [
        "injection",
        "jailbreak",
    ]
    assert [c.id for c in by_id["defenses"].children] == ["filters"]
    assert "misc" in by_id


def test_add_topic_refuses_bad_input(tmp_path: Path) -> None:
    (tmp_path / TOPICS_FILE).write_text(COMMENTED, encoding="utf-8")
    with pytest.raises(TopicsError) as used:
        add_topic(tmp_path, None, "attacks", "Again", CARDS)
    assert "more than once" in " ".join(used.value.problems)
    with pytest.raises(TopicsError) as missing:
        add_topic(tmp_path, "nope", "x", "X", CARDS)
    assert "not a topic" in " ".join(missing.value.problems)
    assert (tmp_path / TOPICS_FILE).read_text(encoding="utf-8") == COMMENTED
