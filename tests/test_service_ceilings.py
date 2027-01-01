"""Tests for the organization's role ceilings (decision D1 of the plan).

One default per role; a workspace may only lower it, and ``personal`` is
visible to nobody. Every test uses temporary folders and invented names.
"""

from pathlib import Path

import pytest
from test_gui import loopback_only
from test_service_view import (
    LEVELS,
    SAMPLE,
    WORKSPACE,
    build_content,
    make_card,
    start,
    write,
    write_island,
)

from csarc_skypiea.cards import CardRepository
from csarc_skypiea.service_policy import (
    DEFAULT_CEILINGS,
    FileRoster,
    Item,
    Roster,
    RosterError,
    visible,
)
from csarc_skypiea.service_view import ROUTES, Catalog

_ = loopback_only

ROLES = ("admins", "developers", "testers", "users")
DEFAULTS = {
    "admins": {"public", "private", "secret"},
    "developers": {"public", "private"},
    "testers": {"public"},
    "users": {"public"},
}


def roster_of(
    tmp_path: Path,
    grants: dict[str, str],
    levels: tuple[str, ...] = LEVELS,
) -> Roster:
    text = "".join(
        f'[roles.{role}]\nteam = "{level}"\n' for role, level in grants.items()
    )
    path = tmp_path / "roles.toml"
    path.write_text(text, encoding="utf-8")
    return Roster(FileRoster(path), {"team": levels})


def seen(
    roster: Roster, role: str, levels: tuple[str, ...] = LEVELS
) -> set[str]:
    user = roster.asserted("u@example.test", role)
    return {
        level
        for level in levels
        if visible(user, Item("card", "w:x", "team", level))
    }


def test_the_default_ceilings_are_the_decided_ones() -> None:
    assert dict(DEFAULT_CEILINGS) == {
        "admins": "secret",
        "developers": "private",
        "testers": "public",
        "users": "public",
    }


@pytest.mark.parametrize("level", LEVELS)
@pytest.mark.parametrize("role", ROLES)
def test_each_role_against_each_level(
    tmp_path: Path, role: str, level: str
) -> None:
    roster = roster_of(tmp_path, dict(DEFAULT_CEILINGS))
    assert (level in seen(roster, role)) is (level in DEFAULTS[role])


@pytest.mark.parametrize(
    ("role", "grant", "expected"),
    [
        ("admins", "private", {"public", "private"}),
        ("admins", "personal", {"public"}),
        ("admins", "public", {"public"}),
        ("developers", "public", {"public"}),
    ],
)
def test_a_workspace_may_tighten_a_default(
    tmp_path: Path, role: str, grant: str, expected: set[str]
) -> None:
    roster = roster_of(tmp_path, {**DEFAULT_CEILINGS, role: grant})
    assert seen(roster, role) == expected


def test_a_default_is_not_a_grant(tmp_path: Path) -> None:
    roster = roster_of(tmp_path, {})
    for role in ROLES:
        assert seen(roster, role) == set()


def test_a_role_without_a_default_gets_nothing(tmp_path: Path) -> None:
    roster = roster_of(tmp_path, {"auditors": "public"})
    assert seen(roster, "auditors") == set()


@pytest.mark.parametrize(
    ("role", "grant"),
    [
        ("developers", "secret"),
        ("testers", "personal"),
        ("testers", "private"),
        ("users", "personal"),
        ("users", "secret"),
    ],
)
def test_a_roster_that_loosens_a_default_is_refused_as_a_whole(
    tmp_path: Path, role: str, grant: str
) -> None:
    roster = roster_of(tmp_path, {**DEFAULT_CEILINGS, role: grant})
    # Also for the roles whose own grant is fine.
    for who in ROLES:
        with pytest.raises(RosterError, match=f"roles.{role}.team"):
            roster.asserted("u@example.test", who)


OWN_NAMES = ("public", "internal", "secret")


def test_a_level_of_the_workspace_below_a_default_may_be_granted(
    tmp_path: Path,
) -> None:
    roster = roster_of(tmp_path, {"admins": "internal"}, OWN_NAMES)
    assert seen(roster, "admins", OWN_NAMES) == {"public", "internal"}


@pytest.mark.parametrize("role", ["developers", "testers", "users"])
def test_a_level_not_known_to_be_within_the_default_is_refused(
    tmp_path: Path, role: str
) -> None:
    roster = roster_of(tmp_path, {role: "internal"}, OWN_NAMES)
    with pytest.raises(RosterError):
        roster.asserted("u@example.test", role)


def test_the_order_of_a_workspace_cannot_lift_a_level(tmp_path: Path) -> None:
    levels = ("public", "secret", "private")
    roster = roster_of(tmp_path, {"developers": "private"}, levels)
    assert seen(roster, "developers", levels) == {"public", "private"}


# Personal is hidden from everyone, on every route that serves content.

PERSONAL_DIGEST = "sha256:" + "cd" * 32
SHARED_DIGEST = "sha256:" + "ef" * 32
PERSONAL_WORDS = (
    "mid-2023",
    "own-2020",
    "notes/mid.md",
    "notes/mixed.md",
    "Island mid",
    "Island mixed",
    "cd" * 32,
    "ef" * 32,
)
PERSONAL_PATHS = [
    "/api/w/team/card/w:mid-2023",
    "/api/w/team/card/w:own-2020",
    "/api/w/team/note/notes/mid.md",
    "/api/w/team/note/notes/mixed.md",
    "/api/w/team/island/mid",
    "/api/w/team/island/mixed",
    "/api/w/team/original/" + "cd" * 32,
    "/api/w/team/original/" + "ef" * 32,
]


@pytest.fixture
def personal_notes(tmp_path: Path) -> Path:
    root = tmp_path / "notes"
    build_content(root, with_hidden=True)
    cards = CardRepository(root)
    cards.save(make_card("own-2020", "personal", PERSONAL_DIGEST))
    cards.save(make_card("own-2019", "personal", SHARED_DIGEST))
    cards.save(make_card("same-2019", "public", SHARED_DIGEST))
    # Private cards beside a personal one must not lift it into view.
    front = '---\nclassification: "private"\ntlp: "TLP:GREEN"\n---\n'
    write(root, "notes/mixed.md", front + "A [@w:deep-2022; @w:mid-2023].\n")
    write_island(root, "mixed", ["w:deep-2022", "w:mid-2023"])
    return root


@pytest.mark.parametrize("role", ROLES)
def test_no_route_shows_anything_personal(
    tmp_path: Path, personal_notes: Path, role: str
) -> None:
    assert {r.name for r in ROUTES} == set(SAMPLE)
    roster = roster_of(tmp_path, dict(DEFAULT_CEILINGS))
    catalog = Catalog([(WORKSPACE, personal_notes)])
    for running in start(roster, catalog):
        for name, path in SAMPLE.items():
            body = running.get(path, role).body.decode()
            for word in PERSONAL_WORDS:
                assert word not in body, (name, word)
        for path in PERSONAL_PATHS:
            assert running.get(path, role).status == 404, path
