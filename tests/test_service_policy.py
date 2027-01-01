"""Tests for the one visibility rule of the login service (Issue #225).

``visible(user, item)`` is the only place that decides what a signed-in user
may see. Threats T3, T4, T5 and T7 of ``docs/threat-models/hosted-service.md``:
default deny, a ceiling per workspace, levels the service computes itself,
and a roster that is read again within 60 seconds and denies when unreadable.
Every test uses temporary folders and invented names.
"""

from collections.abc import Mapping
from pathlib import Path

import pytest
from test_service import config_with

from csarc_skypiea.cards import SourceCard
from csarc_skypiea.config import ConfigError, ServiceConfig, load_config
from csarc_skypiea.islands import (
    Claim,
    Evidence,
    Island,
    IslandSource,
    Revision,
)
from csarc_skypiea.notes import Citation, Note
from csarc_skypiea.service_policy import (
    MAX_CACHE_SECONDS,
    Ceiling,
    Content,
    FileRoster,
    Item,
    Roster,
    RosterData,
    RosterError,
    User,
    effective_level,
    items,
    roster_from_config,
    visible,
)

LEVELS = ("public", "personal", "private", "secret")
WORKSPACE = "team"


def card(name: str, classification: str = "public") -> SourceCard:
    return SourceCard(
        f"w:{name}", name, "ok", classification, "TLP:CLEAR", "2026-12-30"
    )


def note(path: str, classification: str | None, *cited: str) -> Note:
    return Note(
        path,
        classification,
        None,
        [Citation(c.removeprefix("@"), n) for n, c in enumerate(cited, 1)],
    )


def island(code: str, **fields: object) -> Island:
    base = Island(code, code, "A question?", "short", "open", "2026-12-30")
    for key, value in fields.items():
        setattr(base, key, value)
    return base


def user_at(level: str | None, workspace: str = WORKSPACE) -> User:
    grants = {workspace: Ceiling(LEVELS, level)} if level else {}
    return User("someone", ("reader",), grants)


def level_of(listed: list[Item], kind: str, ident: str) -> str:
    (found,) = [i for i in listed if i.kind == kind and i.id == ident]
    return found.level


def compute(content: Content) -> list[Item]:
    return items(WORKSPACE, LEVELS, content)


# The rule: a ceiling per workspace, default deny.


@pytest.mark.parametrize("ceiling", LEVELS)
@pytest.mark.parametrize("level", LEVELS)
def test_a_user_never_sees_a_level_above_the_ceiling(
    ceiling: str, level: str
) -> None:
    item = Item("card", "w:x", WORKSPACE, level)
    expected = LEVELS.index(level) <= LEVELS.index(ceiling)
    expected = expected and level != "personal"
    assert visible(user_at(ceiling), item) is expected


@pytest.mark.parametrize("level", LEVELS)
def test_a_user_without_a_grant_sees_nothing(level: str) -> None:
    assert not visible(user_at(None), Item("card", "w:x", WORKSPACE, level))


def test_a_grant_on_another_workspace_gives_nothing_here() -> None:
    user = user_at("secret", workspace="mine")
    assert not visible(user, Item("card", "w:x", WORKSPACE, "public"))
    assert visible(user, Item("card", "w:x", "mine", "public"))


def test_an_item_level_the_workspace_does_not_have_is_never_visible() -> None:
    item = Item("card", "w:x", WORKSPACE, "unheard-of")
    assert not visible(user_at("secret"), item)


def test_a_ceiling_must_be_a_level_of_the_workspace() -> None:
    with pytest.raises(ValueError, match="not a level"):
        Ceiling(LEVELS, "top-secret")


# The level of a card.


@pytest.mark.parametrize("label", ["", "unheard-of", "SECRET"])
def test_a_card_without_or_with_an_unknown_level_counts_as_the_top(
    label: str,
) -> None:
    listed = compute(Content(cards=[card("a", label)]))
    assert level_of(listed, "card", "w:a") == "secret"
    assert not visible(user_at("private"), listed[0])
    assert visible(user_at("secret"), listed[0])


def test_a_repeated_card_id_counts_as_its_highest_copy() -> None:
    cards = [card("a", "public"), card("a", "private")]
    assert level_of(compute(Content(cards=cards)), "card", "w:a") == "private"


def test_effective_level_of_nothing_is_the_top() -> None:
    assert effective_level(LEVELS, []) == "secret"
    assert effective_level(LEVELS, [None]) == "secret"
    assert effective_level(LEVELS, ["public", "personal"]) == "personal"


def test_a_workspace_needs_a_level() -> None:
    with pytest.raises(ValueError, match="at least one level"):
        items(WORKSPACE, [], Content())


# The level of a note: computed from the cards it cites (T7).


def test_a_note_that_labels_itself_low_takes_the_level_of_its_cards() -> None:
    content = Content(
        cards=[card("low"), card("high", "secret")],
        notes=[note("notes/a.md", "public", "@w:low", "@v:high@arxiv-v1")],
    )
    listed = compute(content)
    assert level_of(listed, "note", "notes/a.md") == "secret"
    note_item = next(i for i in listed if i.kind == "note")
    assert not visible(user_at("private"), note_item)


def test_a_note_hides_whole_when_one_cited_card_is_above_the_ceiling() -> None:
    content = Content(
        cards=[card("low"), card("mid", "private")],
        notes=[note("notes/a.md", "public", "@w:low", "@w:mid")],
    )
    item = next(i for i in compute(content) if i.kind == "note")
    assert visible(user_at("private"), item)
    assert not visible(user_at("personal"), item)


def test_a_note_label_can_raise_the_level_but_not_lower_it() -> None:
    content = Content(
        cards=[card("low")],
        notes=[note("notes/a.md", "private", "@w:low")],
    )
    assert level_of(compute(content), "note", "notes/a.md") == "private"


@pytest.mark.parametrize("label", [None, "unheard-of"])
def test_a_note_without_or_with_an_unknown_label_counts_as_the_top(
    label: str | None,
) -> None:
    content = Content(
        cards=[card("low")], notes=[note("n.md", label, "@w:low")]
    )
    assert level_of(compute(content), "note", "n.md") == "secret"


def test_a_note_that_cites_a_missing_card_counts_as_the_top() -> None:
    content = Content(notes=[note("n.md", "public", "@w:nobody-has-this")])
    assert level_of(compute(content), "note", "n.md") == "secret"


def test_a_note_without_citations_has_the_level_it_gives_itself() -> None:
    content = Content(notes=[note("n.md", "personal")])
    assert level_of(compute(content), "note", "n.md") == "personal"


# The level of an island: cards, notes, conclusion and older islands.


def test_an_island_takes_the_level_of_the_cards_it_cites() -> None:
    low = card("low")
    high = card("high", "private")
    sources = island("i1", sources=[IslandSource("w:low")])
    claimed = island(
        "i2",
        sources=[IslandSource("w:low")],
        claims=[Claim("c1", "t", "open", [Evidence("v:high@arxiv-v1")])],
    )
    revised = island(
        "i3",
        sources=[IslandSource("w:low")],
        revisions=[Revision("2026-12-30", added=[Evidence("v:high@arxiv-v1")])],
    )
    removed = island(
        "i4",
        sources=[IslandSource("w:low")],
        revisions=[
            Revision("2026-12-30", removed=[Evidence("v:high@arxiv-v1")])
        ],
    )
    listed = compute(
        Content(cards=[low, high], islands=[sources, claimed, revised, removed])
    )
    assert level_of(listed, "island", "i1") == "public"
    assert level_of(listed, "island", "i2") == "private"
    assert level_of(listed, "island", "i3") == "private"
    assert level_of(listed, "island", "i4") == "private"


def test_an_island_that_cites_one_hidden_card_is_hidden_as_a_whole() -> None:
    content = Content(
        cards=[card("low"), card("high", "secret")],
        islands=[
            island(
                "i1", sources=[IslandSource("w:low"), IslandSource("w:high")]
            )
        ],
    )
    item = next(i for i in compute(content) if i.kind == "island")
    assert not visible(user_at("private"), item)
    assert visible(user_at("secret"), item)


def test_an_island_takes_the_level_of_the_notes_it_lists() -> None:
    content = Content(
        cards=[card("low"), card("high", "private")],
        notes=[
            note("notes/a.md", "public", "@w:high"),
            note("notes/b.md", "public", "@w:low"),
        ],
        islands=[
            island("i1", sources=[IslandSource("w:low")], notes=["notes/a.md"])
        ],
    )
    assert level_of(compute(content), "island", "i1") == "private"


def test_an_island_takes_the_level_of_its_conclusion() -> None:
    content = Content(
        cards=[card("low"), card("high", "private")],
        notes=[note("notes/c.md", "public", "@w:high")],
        islands=[
            island(
                "i1", sources=[IslandSource("w:low")], conclusion="notes/c.md"
            )
        ],
    )
    assert level_of(compute(content), "island", "i1") == "private"


@pytest.mark.parametrize("field", ["notes", "conclusion"])
def test_an_island_that_lists_a_missing_note_counts_as_the_top(
    field: str,
) -> None:
    value: object = ["notes/gone.md"] if field == "notes" else "notes/gone.md"
    content = Content(
        cards=[card("low")],
        islands=[
            island("i1", sources=[IslandSource("w:low")], **{field: value})
        ],
    )
    assert level_of(compute(content), "island", "i1") == "secret"


def test_an_island_takes_the_level_of_the_island_it_builds_on() -> None:
    content = Content(
        cards=[card("low"), card("high", "private")],
        islands=[
            island("old", sources=[IslandSource("w:high")]),
            island("new", sources=[IslandSource("w:low")], builds_on=["old"]),
        ],
    )
    assert level_of(compute(content), "island", "new") == "private"


def test_islands_that_build_on_each_other_count_as_the_top() -> None:
    content = Content(
        cards=[card("low")],
        islands=[
            island("a1", sources=[IslandSource("w:low")], builds_on=["b1"]),
            island("b1", sources=[IslandSource("w:low")], builds_on=["a1"]),
        ],
    )
    listed = compute(content)
    assert level_of(listed, "island", "a1") == "secret"
    assert level_of(listed, "island", "b1") == "secret"


def test_an_island_that_builds_on_a_missing_island_counts_as_the_top() -> None:
    content = Content(
        cards=[card("low")],
        islands=[
            island("a1", sources=[IslandSource("w:low")], builds_on=["gone"])
        ],
    )
    assert level_of(compute(content), "island", "a1") == "secret"


def test_an_island_that_cites_a_missing_card_counts_as_the_top() -> None:
    content = Content(islands=[island("a1", sources=[IslandSource("w:gone")])])
    assert level_of(compute(content), "island", "a1") == "secret"


def test_an_island_with_nothing_in_it_counts_as_the_top() -> None:
    assert level_of(
        compute(Content(islands=[island("a1")])), "island", "a1"
    ) == ("secret")


# The roster.


def write_roster(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    return path


ROSTER = """
[roles.users]
team = "public"

[roles.developers]
team = "private"

[roles.admins]
team = "secret"
mine = "secret"

[users.alice]
roles = ["users"]

[users.bob]
roles = ["users", "developers"]

[users.carol]
roles = []
"""


class Clock:
    """A clock the test moves by hand."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def roster_at(
    path: Path, clock: Clock | None = None, **kwargs: float
) -> Roster:
    levels: Mapping[str, tuple[str, ...]] = {WORKSPACE: LEVELS, "mine": LEVELS}
    return Roster(FileRoster(path), levels, clock=clock or Clock(), **kwargs)


def test_a_user_gets_the_highest_ceiling_of_its_roles(tmp_path: Path) -> None:
    roster = roster_at(write_roster(tmp_path / "roster.toml", ROSTER))
    alice, bob = roster.user("alice"), roster.user("bob")
    assert alice is not None and bob is not None
    assert alice.grants[WORKSPACE].level == "public"
    assert bob.grants[WORKSPACE].level == "private"
    assert bob.roles == ("users", "developers")


def test_a_user_with_no_roles_sees_nothing(tmp_path: Path) -> None:
    roster = roster_at(write_roster(tmp_path / "roster.toml", ROSTER))
    carol = roster.user("carol")
    assert carol is not None
    assert carol.grants == {}
    assert not visible(carol, Item("card", "w:x", WORKSPACE, "public"))


def test_a_name_the_roster_does_not_know_gets_no_user(tmp_path: Path) -> None:
    roster = roster_at(write_roster(tmp_path / "roster.toml", ROSTER))
    assert roster.user("mallory") is None
    assert roster.user("") is None


def test_a_grant_on_an_unknown_workspace_level_or_role_gives_nothing(
    tmp_path: Path,
) -> None:
    text = """
[roles.odd]
team = "top-secret"
elsewhere = "secret"

[users.dave]
roles = ["odd", "no-such-role"]
"""
    roster = roster_at(write_roster(tmp_path / "roster.toml", text))
    dave = roster.user("dave")
    assert dave is not None
    assert dave.grants == {}


def test_the_roster_is_read_through_a_replaceable_source() -> None:
    class Fixed:
        def read(self) -> RosterData:
            return RosterData(
                {"users": {WORKSPACE: "public"}}, {"eve": ("users",)}
            )

    eve = Roster(Fixed(), {WORKSPACE: LEVELS}).user("eve")
    assert eve is not None
    assert visible(eve, Item("card", "w:x", WORKSPACE, "public"))
    assert not visible(eve, Item("card", "w:x", WORKSPACE, "personal"))


# The cache: at most 60 seconds (T4), and nothing stale when unreadable.


def test_a_change_in_the_roster_shows_after_the_cache_runs_out(
    tmp_path: Path,
) -> None:
    path = write_roster(tmp_path / "roster.toml", ROSTER)
    clock = Clock()
    roster = roster_at(path, clock)
    assert roster.user("alice") is not None
    write_roster(path, "")
    clock.now += MAX_CACHE_SECONDS - 1
    assert roster.user("alice") is not None
    clock.now += 1
    assert roster.user("alice") is None


def test_the_roster_is_read_once_within_the_limit(tmp_path: Path) -> None:
    reads: list[int] = []

    class Counting:
        def read(self) -> RosterData:
            reads.append(1)
            return RosterData({}, {"a": ()})

    clock = Clock()
    roster = Roster(Counting(), {}, clock=clock)
    for _ in range(5):
        roster.user("a")
    assert len(reads) == 1
    clock.now += MAX_CACHE_SECONDS
    roster.user("a")
    assert len(reads) == 2


def test_with_no_cache_the_roster_is_read_every_time(tmp_path: Path) -> None:
    path = write_roster(tmp_path / "roster.toml", ROSTER)
    roster = roster_at(path, cache_seconds=0)
    assert roster.user("alice") is not None
    write_roster(path, "")
    assert roster.user("alice") is None


@pytest.mark.parametrize("seconds", [-1, 60.5, 3600])
def test_the_cache_cannot_last_more_than_60_seconds(
    tmp_path: Path, seconds: float
) -> None:
    path = write_roster(tmp_path / "roster.toml", ROSTER)
    with pytest.raises(ValueError, match="0 to 60"):
        roster_at(path, cache_seconds=seconds)


def test_a_clock_that_goes_back_does_not_extend_the_cache(
    tmp_path: Path,
) -> None:
    path = write_roster(tmp_path / "roster.toml", ROSTER)
    clock = Clock()
    roster = roster_at(path, clock)
    assert roster.user("alice") is not None
    write_roster(path, "")
    clock.now -= 500
    assert roster.user("alice") is None


def test_an_unreadable_roster_denies(tmp_path: Path) -> None:
    path = tmp_path / "missing.toml"
    roster = roster_at(path)
    with pytest.raises(RosterError, match="Cannot read the roster") as caught:
        roster.user("alice")
    assert str(path) in str(caught.value)


def test_a_roster_that_breaks_later_denies_and_is_not_reused(
    tmp_path: Path,
) -> None:
    path = write_roster(tmp_path / "roster.toml", ROSTER)
    clock = Clock()
    roster = roster_at(path, clock)
    assert roster.user("alice") is not None
    write_roster(path, "this is = = not toml")
    clock.now += MAX_CACHE_SECONDS
    with pytest.raises(RosterError, match="not valid TOML"):
        roster.user("alice")
    # Still no answer without a new read, even with no time passing.
    with pytest.raises(RosterError):
        roster.user("alice")
    write_roster(path, ROSTER)
    assert roster.user("alice") is not None


def test_a_roster_that_vanishes_later_denies(tmp_path: Path) -> None:
    path = write_roster(tmp_path / "roster.toml", ROSTER)
    clock = Clock()
    roster = roster_at(path, clock)
    assert roster.user("alice") is not None
    path.unlink()
    clock.now += MAX_CACHE_SECONDS
    with pytest.raises(RosterError):
        roster.user("alice")


@pytest.mark.parametrize(
    ("text", "where"),
    [
        ('extra = "x"\n', "extra"),
        ('roles = "x"\n', "roles"),
        ("[roles]\nreader = 5\n", "roles.reader"),
        ("[roles.reader]\nteam = 5\n", "roles.reader.team"),
        ('[roles.reader]\nteam = ""\n', "roles.reader.team"),
        ('users = "x"\n', "users"),
        ('[users.a]\nname = "x"\n', "users.a.name"),
        ('[users.a]\nroles = "reader"\n', "users.a.roles"),
        ("[users.a]\nroles = [1]\n", "users.a.roles"),
        ('[users.a]\nroles = [""]\n', "users.a.roles"),
        ('[users]\na = "reader"\n', "users.a"),
    ],
)
def test_a_roster_of_the_wrong_shape_denies(
    tmp_path: Path, text: str, where: str
) -> None:
    roster = roster_at(write_roster(tmp_path / "roster.toml", text))
    with pytest.raises(RosterError) as caught:
        roster.user("a")
    assert f"'{where}'" in str(caught.value)


def test_a_roster_error_never_repeats_a_value(tmp_path: Path) -> None:
    path = write_roster(
        tmp_path / "roster.toml",
        '[users.a]\nroles = "hunter2-sentinel"\n',
    )
    with pytest.raises(RosterError) as caught:
        roster_at(path).user("a")
    assert "hunter2-sentinel" not in str(caught.value)


# The configuration.


def test_the_roster_path_is_read_from_the_service_section(
    tmp_path: Path,
) -> None:
    roster = tmp_path / "roster.toml"
    text = f'[service]\nroster = "{roster}"\n'
    config = load_config(config_with(tmp_path, text))
    assert config.service == ServiceConfig(roster=roster)


def test_the_roster_path_must_be_absolute(tmp_path: Path) -> None:
    text = '[service]\nroster = "roster.toml"\n'
    with pytest.raises(ConfigError) as caught:
        load_config(config_with(tmp_path, text))
    assert any(
        issue.location.startswith("service.roster")
        for issue in caught.value.issues
    )


def test_a_roster_comes_from_the_configuration(tmp_path: Path) -> None:
    path = tmp_path / "roster.toml"
    config_path = config_with(tmp_path, f'[service]\nroster = "{path}"\n')
    config = load_config(config_path)
    (workspace,) = config.workspaces
    levels = config.workspaces[workspace].classification
    write_roster(
        path,
        f'[roles.users]\n{workspace} = "{levels[0]}"\n'
        '[users.alice]\nroles = ["users"]\n',
    )
    alice = roster_from_config(config).user("alice")
    assert alice is not None
    assert alice.grants[workspace].level == levels[0]


def test_no_roster_in_the_configuration_is_an_error(tmp_path: Path) -> None:
    config = load_config(config_with(tmp_path, ""))
    with pytest.raises(RosterError, match="No roster is set"):
        roster_from_config(config)
