"""Tests for the public filter and ``export-public --dry-run`` (Issue #180).

Every rule denies by default; each allow and deny combination has a test.
"""

import io
import json
import random
from pathlib import Path

import pytest
import yaml

from csarc_skypiea.cards import (
    CardRepository,
    DistributionBasis,
    SourceCard,
    Version,
)
from csarc_skypiea.cli import main
from csarc_skypiea.islands import (
    Claim,
    Evidence,
    Island,
    IslandSource,
    Revision,
    dump_island,
    parse_island,
)
from csarc_skypiea.net import Response
from csarc_skypiea.notes import Citation, Note
from csarc_skypiea.public_filter import (
    Decision,
    FilterResult,
    filter_content,
    public_filter,
)

BASIS = DistributionBasis(
    license="CC-BY-4.0",
    url="https://example.org/license",
    date="2026-12-01",
    decided_by="reviewer",
)
CAPTURE_BASIS = DistributionBasis(
    url="https://example.org/capture",
    date="2026-12-01",
    decided_by="reviewer",
)


def make_card(
    short: str,
    *versions: str | None,
    classification: str = "public",
    tlp: str = "TLP:CLEAR",
    basis: DistributionBasis | None = None,
) -> SourceCard:
    """Return a card with one version per distribution given."""
    values = versions or (None,)
    return SourceCard(
        id=f"w:{short}",
        title="A Study of Example Systems",
        status="candidate",
        classification=classification,
        tlp=tlp,
        added="2026-12-01",
        versions=[
            Version(
                f"v:{short}@v{index}",
                "published",
                f"v{index}",
                distribution=value,
                distribution_basis=basis,
            )
            for index, value in enumerate(values)
        ],
    )


def make_note(
    path: str,
    *cites: str,
    classification: str | None = "public",
    tlp: str | None = "TLP:CLEAR",
) -> Note:
    return Note(
        path,
        classification,
        tlp,
        [Citation(c, line) for line, c in enumerate(cites, 1)],
    )


def make_island(
    code: str = "isle",
    *,
    public: bool = True,
    sources: tuple[str, ...] = ("w:ok",),
    notes: tuple[str, ...] = ("notes/ok.md",),
    builds_on: tuple[str, ...] = (),
    conclusion: str | None = None,
) -> Island:
    return Island(
        code=code,
        title="An island",
        question="Why?",
        kind="once",
        status="active",
        created="2026-12-01",
        sources=[IslandSource(s) for s in sources],
        notes=list(notes),
        builds_on=list(builds_on),
        conclusion=conclusion,
        public=public,
    )


def base_cards() -> list[SourceCard]:
    return [make_card("ok", "note-only")]


def base_notes() -> list[Note]:
    return [make_note("notes/ok.md", "w:ok")]


def verdicts(result: FilterResult) -> dict[tuple[str, str], bool]:
    return {
        **{(d.kind, d.id): True for d in result.allowed},
        **{(d.kind, d.id): False for d in result.rejected},
    }


def decision(result: FilterResult, kind: str, item: str) -> Decision:
    found = [
        d
        for d in (*result.allowed, *result.rejected)
        if (d.kind, d.id) == (kind, item)
    ]
    assert len(found) == 1, f"{kind} {item} is not decided exactly once"
    return found[0]


def check(
    kind: str,
    item: str,
    *,
    cards: list[SourceCard] | None = None,
    notes: list[Note] | None = None,
    islands: list[Island] | None = None,
    note_problems: list[str] | None = None,
) -> Decision:
    result = filter_content(
        base_cards() if cards is None else cards,
        base_notes() if notes is None else notes,
        [] if islands is None else islands,
        note_problems=note_problems or (),
    )
    chosen = decision(result, kind, item)
    assert chosen.reasons, "every decision carries a reason"
    return chosen


# Default deny.


def test_default_denies() -> None:
    assert filter_content([], [], []) == FilterResult()
    # Nothing is allowed without an explicit sign: a bare card, a bare note,
    # a bare island.
    bare_card = SourceCard("w:x", "T", "candidate", "", "", "2026-12-01")
    bare_note = Note("notes/x.md")
    bare_island = Island("x", "T", "Q", "once", "active", "2026-12-01")
    result = filter_content([bare_card], [bare_note], [bare_island])
    assert result.allowed == []
    assert {(d.kind, d.id) for d in result.rejected} == {
        ("card", "w:x"),
        ("note", "notes/x.md"),
        ("island", "x"),
    }
    assert all(d.reasons for d in result.rejected)


def test_island_default_is_not_public() -> None:
    assert Island("x", "T", "Q", "once", "active", "2026-12-01").public is False
    island = parse_island(
        yaml.safe_dump(
            {
                "title": "T",
                "question": "Q",
                "kind": "once",
                "status": "active",
                "created": "2026-12-01",
            }
        ),
        "x",
    )
    assert island.public is False
    assert "public" not in dump_island(island)


def test_island_public_field_reads_and_writes() -> None:
    data = {
        "title": "T",
        "question": "Q",
        "kind": "once",
        "status": "active",
        "created": "2026-12-01",
        "public": True,
    }
    island = parse_island(yaml.safe_dump(data), "x")
    assert island.public is True
    assert parse_island(dump_island(island), "x").public is True


@pytest.mark.parametrize("value", ["yes", "true", 1, [], {}])
def test_island_public_must_be_a_boolean(value: object) -> None:
    from csarc_skypiea.islands import IslandError

    data = {
        "title": "T",
        "question": "Q",
        "kind": "once",
        "status": "active",
        "created": "2026-12-01",
        "public": value,
    }
    with pytest.raises(IslandError) as raised:
        parse_island(yaml.safe_dump(data), "x")
    assert "public: must be true or false" in "\n".join(raised.value.problems)


# Cards.


def test_card_allowed_when_public_clear_and_no_none() -> None:
    for values in [
        (None,),
        ("note-only",),
        ("open-license",),
        ("capture-public",),
    ]:
        got = check("card", "w:c", cards=[make_card("c", *values, basis=BASIS)])
        assert got.allowed, values


def test_card_distribution_none_rejected() -> None:
    got = check("card", "w:c", cards=[make_card("c", "none")])
    assert not got.allowed
    assert "distribution 'none'" in got.reasons[0]


def test_card_with_one_none_version_among_others_rejected() -> None:
    cards = [make_card("c", "open-license", "none", basis=BASIS)]
    assert not check("card", "w:c", cards=cards).allowed


@pytest.mark.parametrize(
    "level", ["", "personal", "private", "secret", "Public"]
)
def test_card_without_public_classification_rejected(level: str) -> None:
    got = check("card", "w:c", cards=[make_card("c", classification=level)])
    assert not got.allowed
    assert "classification" in got.reasons[0]


@pytest.mark.parametrize(
    "tlp", ["", "TLP:GREEN", "TLP:AMBER", "TLP:AMBER+STRICT", "TLP:RED"]
)
def test_card_without_tlp_clear_rejected(tlp: str) -> None:
    got = check("card", "w:c", cards=[make_card("c", tlp=tlp)])
    assert not got.allowed
    assert "tlp" in got.reasons[0]


def test_card_rejection_lists_every_broken_rule() -> None:
    cards = [make_card("c", "none", classification="", tlp="TLP:RED")]
    assert len(check("card", "w:c", cards=cards).reasons) == 3


# Originals: only open-license and capture-public, with a basis.


@pytest.mark.parametrize("value", ["open-license", "capture-public"])
def test_original_allowed_for_open_license_and_capture_public(
    value: str,
) -> None:
    card = make_card("c", value, basis=BASIS)
    assert check("original", "v:c@v0", cards=[card]).allowed


@pytest.mark.parametrize("value", [None, "note-only", "none"])
def test_original_rejected_for_every_other_distribution(
    value: str | None,
) -> None:
    card = make_card("c", value, basis=BASIS)
    got = check("original", "v:c@v0", cards=[card])
    assert not got.allowed


def test_original_rejected_without_a_complete_basis() -> None:
    for basis in (None, DistributionBasis(), CAPTURE_BASIS):
        # CAPTURE_BASIS lacks the license that open-license needs.
        card = make_card("c", "open-license", basis=basis)
        got = check("original", "v:c@v0", cards=[card])
        assert not got.allowed
        assert "distribution_basis" in got.reasons[0]
    assert check(
        "original",
        "v:c@v0",
        cards=[make_card("c", "capture-public", basis=CAPTURE_BASIS)],
    ).allowed


def test_original_rejected_when_its_card_is_rejected() -> None:
    cards = [make_card("c", "open-license", basis=BASIS, classification="")]
    got = check("original", "v:c@v0", cards=cards)
    assert not got.allowed
    assert "the card is rejected" in got.reasons


def test_original_of_a_none_card_stays_rejected_for_open_sibling() -> None:
    cards = [make_card("c", "open-license", "none", basis=BASIS)]
    assert not check("original", "v:c@v0", cards=cards).allowed


# Notes.


def test_note_allowed_when_public_clear_and_versions_not_none() -> None:
    for value in (None, "note-only", "capture-public", "open-license"):
        cards = [make_card("c", value, basis=BASIS)]
        notes = [make_note("notes/n.md", "w:c", "v:c@v0")]
        assert check("note", "notes/n.md", cards=cards, notes=notes).allowed


def test_note_without_citations_allowed_when_labelled() -> None:
    assert check("note", "notes/n.md", notes=[make_note("notes/n.md")]).allowed


@pytest.mark.parametrize("level", [None, "personal", "private", "secret"])
def test_note_without_public_classification_rejected(
    level: str | None,
) -> None:
    notes = [make_note("notes/n.md", classification=level)]
    got = check("note", "notes/n.md", notes=notes)
    assert not got.allowed
    assert "classification" in got.reasons[0]


@pytest.mark.parametrize(
    "tlp", [None, "TLP:GREEN", "TLP:AMBER", "TLP:AMBER+STRICT", "TLP:RED"]
)
def test_note_without_tlp_clear_rejected(tlp: str | None) -> None:
    notes = [make_note("notes/n.md", tlp=tlp)]
    got = check("note", "notes/n.md", notes=notes)
    assert not got.allowed
    assert "tlp" in got.reasons[0]


def test_note_citing_a_none_version_rejected() -> None:
    cards = [make_card("c", "open-license", "none", basis=BASIS)]
    notes = [make_note("notes/n.md", "v:c@v1")]
    got = check("note", "notes/n.md", cards=cards, notes=notes)
    assert not got.allowed
    assert "v:c@v1" in got.reasons[0]


def test_note_citing_an_open_version_of_a_card_with_none_elsewhere() -> None:
    cards = [make_card("c", "open-license", "none", basis=BASIS)]
    notes = [make_note("notes/n.md", "v:c@v0")]
    assert check("note", "notes/n.md", cards=cards, notes=notes).allowed


def test_note_citing_a_work_with_a_none_version_rejected() -> None:
    cards = [make_card("c", "note-only", "none")]
    notes = [make_note("notes/n.md", "w:c")]
    assert not check("note", "notes/n.md", cards=cards, notes=notes).allowed


def test_note_citing_an_unknown_card_or_version_rejected() -> None:
    for cited in ("w:ghost", "v:ghost@v0", "v:ok@ghost"):
        notes = [make_note("notes/n.md", cited)]
        got = check("note", "notes/n.md", notes=notes)
        assert not got.allowed, cited


def test_note_with_a_problem_rejected() -> None:
    notes = [make_note("notes/n.md")]
    got = check(
        "note",
        "notes/n.md",
        notes=notes,
        note_problems=["notes/n.md:3: citation 'x' is not valid"],
    )
    assert not got.allowed
    assert "citation" in got.reasons[0]


def test_note_rejection_lists_every_broken_rule() -> None:
    cards = [make_card("c", "none")]
    notes = [make_note("notes/n.md", "w:c", classification=None, tlp="TLP:RED")]
    assert (
        len(check("note", "notes/n.md", cards=cards, notes=notes).reasons) == 3
    )


# Islands.


def island_case(
    *,
    cards: list[SourceCard] | None = None,
    notes: list[Note] | None = None,
    islands: list[Island] | None = None,
) -> Decision:
    return check(
        "island",
        "isle",
        cards=cards,
        notes=notes,
        islands=islands if islands is not None else [make_island()],
    )


def test_island_allowed_when_public_notes_and_cards_allowed() -> None:
    assert island_case().allowed


def test_island_not_marked_public_rejected() -> None:
    got = island_case(islands=[make_island(public=False)])
    assert not got.allowed
    assert "public: true" in got.reasons[0]


def test_island_with_a_rejected_note_rejected() -> None:
    notes = [make_note("notes/ok.md", "w:ok", tlp="TLP:GREEN")]
    got = island_case(notes=notes)
    assert not got.allowed
    assert "notes/ok.md" in got.reasons[0]


def test_island_listing_a_missing_note_rejected() -> None:
    got = island_case(
        islands=[make_island(notes=("notes/ok.md", "notes/x.md"))]
    )
    assert not got.allowed
    assert "notes/x.md" in got.reasons[0]


def test_island_with_one_rejected_note_among_allowed_rejected() -> None:
    notes = [*base_notes(), make_note("notes/b.md", classification=None)]
    islands = [make_island(notes=("notes/ok.md", "notes/b.md"))]
    assert not island_case(notes=notes, islands=islands).allowed


def test_island_citing_a_none_card_rejected() -> None:
    cards = [*base_cards(), make_card("bad", "none")]
    got = island_case(
        cards=cards, islands=[make_island(sources=("w:ok", "w:bad"))]
    )
    assert not got.allowed
    assert "w:bad" in got.reasons[0]


def test_island_citing_a_rejected_card_rejected() -> None:
    for card in (
        make_card("bad", classification=""),
        make_card("bad", classification="personal"),
        make_card("bad", tlp="TLP:RED"),
        make_card("bad", "none"),
    ):
        cards = [*base_cards(), card]
        islands = [make_island(sources=("w:ok", "w:bad"))]
        got = island_case(cards=cards, islands=islands)
        assert not got.allowed, card
        assert "rejected" in got.reasons[0]


def test_island_citing_an_unknown_card_rejected() -> None:
    got = island_case(islands=[make_island(sources=("w:ok", "w:ghost"))])
    assert not got.allowed


def test_island_evidence_of_a_rejected_card_rejects_the_island() -> None:
    cards = [*base_cards(), make_card("bad", "none")]
    island = make_island()
    island.claims = [
        Claim("c1", "A.", "open", [Evidence("v:bad@v0")]),
    ]
    assert not island_case(cards=cards, islands=[island]).allowed
    again = make_island()
    again.revisions = [Revision("2026-12-02", added=[Evidence("v:bad@v0")])]
    assert not island_case(cards=cards, islands=[again]).allowed
    last = make_island()
    last.revisions = [Revision("2026-12-02", removed=[Evidence("v:bad@v0")])]
    assert not island_case(cards=cards, islands=[last]).allowed


def test_island_conclusion_must_be_an_allowed_note() -> None:
    notes = [*base_notes(), make_note("notes/c.md", classification=None)]
    islands = [make_island(conclusion="notes/c.md")]
    assert not island_case(notes=notes, islands=islands).allowed
    assert not island_case(
        islands=[make_island(conclusion="notes/x.md")]
    ).allowed
    notes = [*base_notes(), make_note("notes/c.md")]
    assert island_case(notes=notes, islands=islands).allowed


def test_island_folder_notes_count_like_listed_notes() -> None:
    notes = [*base_notes(), make_note("islands/isle/draft.md", tlp=None)]
    assert not island_case(notes=notes).allowed
    notes = [*base_notes(), make_note("islands/isle/draft.md")]
    assert island_case(notes=notes).allowed


def test_island_building_on_a_private_island_rejected() -> None:
    older = make_island("older", public=False)
    newer = make_island("isle", builds_on=("older",))
    result = filter_content(base_cards(), base_notes(), [older, newer])
    assert not decision(result, "island", "isle").allowed
    assert "older" in decision(result, "island", "isle").reasons[0]


def test_island_building_on_a_public_island_allowed_and_chains_settle() -> None:
    cards, notes = base_cards(), base_notes()
    older = make_island("older")
    newer = make_island("isle", builds_on=("older",))
    result = filter_content(cards, notes, [older, newer])
    assert decision(result, "island", "isle").allowed
    # The oldest island is private, so the whole chain is rejected.
    oldest = make_island("oldest", public=False)
    older = make_island("older", builds_on=("oldest",))
    result = filter_content(cards, notes, [oldest, older, newer])
    assert not decision(result, "island", "older").allowed
    assert not decision(result, "island", "isle").allowed


def test_island_building_on_an_unknown_island_rejected() -> None:
    islands = [make_island(builds_on=("ghost",))]
    assert not island_case(islands=islands).allowed


# Reasons, order, and unreadable files.


def test_every_decision_carries_a_reason() -> None:
    cards = [
        make_card("a", "open-license", basis=BASIS),
        make_card("b", "none"),
        make_card("c", classification=""),
    ]
    notes = [make_note("notes/x.md", "w:a"), make_note("notes/y.md", "w:b")]
    islands = [make_island(sources=("w:a",), notes=("notes/x.md",))]
    result = filter_content(cards, notes, islands)
    everything = [*result.allowed, *result.rejected]
    assert everything
    assert all(d.reasons and all(d.reasons) for d in everything)


def test_result_is_deterministic_and_independent_of_input_order() -> None:
    cards = [
        make_card(s, v)
        for s, v in zip("abcde", (None, "none") * 3, strict=False)
    ]
    notes = [make_note(f"notes/{s}.md", f"w:{s}") for s in "abcde"]
    islands = [
        make_island(f"i{s}", sources=(f"w:{s}",), notes=()) for s in "abc"
    ]
    expected = filter_content(cards, notes, islands)
    rng = random.Random(7)  # noqa: S311 (a fixed shuffle in a test)
    for _ in range(5):
        rng.shuffle(cards)
        rng.shuffle(notes)
        rng.shuffle(islands)
        assert filter_content(cards, notes, islands) == expected


# From files.


PUBLIC_FRONT = '---\nclassification: "public"\ntlp: "TLP:CLEAR"\n---\n'


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def card_yaml(
    short: str,
    *,
    classification: str = "public",
    tlp: str = "TLP:CLEAR",
    distribution: str | None = None,
) -> str:
    version: dict[str, object] = {
        "id": f"v:{short}@published",
        "type": "published",
        "label": "published",
    }
    if distribution is not None:
        version["distribution"] = distribution
    return yaml.safe_dump(
        {
            "schema": 1,
            "id": f"w:{short}",
            "title": "A Study of Example Systems",
            "status": "candidate",
            "classification": classification,
            "tlp": tlp,
            "added": "2026-12-01",
            "versions": [version],
        }
    )


def island_yaml(sources: list[str], **extra: object) -> str:
    return yaml.safe_dump(
        {
            "title": "An island",
            "question": "Why?",
            "kind": "once",
            "status": "active",
            "created": "2026-12-01",
            "sources": sources,
            **extra,
        }
    )


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "notes-repo"
    write(root / "sources" / "ok.yaml", card_yaml("ok"))
    write(
        root / "sources" / "hidden.yaml",
        card_yaml("hidden", distribution="none"),
    )
    write(
        root / "sources" / "secret.yaml",
        card_yaml("secret", classification="secret", tlp="TLP:RED"),
    )
    write(
        root / "notes" / "open.md",
        PUBLIC_FRONT + "A claim [@w:ok, p.1].\n",
    )
    write(root / "notes" / "bare.md", "No labels [@w:ok].\n")
    write(
        root / "notes" / "leaky.md",
        PUBLIC_FRONT + "A claim [@w:hidden].\n",
    )
    write(
        root / "islands" / "shown" / "island.yaml",
        island_yaml(["w:ok"], notes=["notes/open.md"], public=True),
    )
    write(
        root / "islands" / "private" / "island.yaml",
        island_yaml(["w:ok"], notes=["notes/open.md"]),
    )
    write(
        root / "islands" / "leaky" / "island.yaml",
        island_yaml(["w:hidden"], notes=["notes/open.md"], public=True),
    )
    return root


def test_public_filter_reads_a_notes_repository(repo: Path) -> None:
    result = public_filter(repo)
    got = verdicts(result)
    assert got == {
        ("card", "w:ok"): True,
        ("card", "w:hidden"): False,
        ("card", "w:secret"): False,
        ("original", "v:ok@published"): False,
        ("original", "v:hidden@published"): False,
        ("original", "v:secret@published"): False,
        ("note", "notes/open.md"): True,
        ("note", "notes/bare.md"): False,
        ("note", "notes/leaky.md"): False,
        ("island", "shown"): True,
        ("island", "private"): False,
        ("island", "leaky"): False,
    }


def test_unreadable_files_are_rejected_not_skipped(repo: Path) -> None:
    write(repo / "sources" / "broken.yaml", "id: [unclosed\n")
    write(
        repo / "islands" / "bad" / "island.yaml", island_yaml([], public="yes")
    )
    result = public_filter(repo)
    invalid = {d.id for d in result.rejected if d.kind == "invalid"}
    assert invalid == {"sources/broken.yaml", "islands/bad/island.yaml"}
    assert not any(d.id == "bad" for d in result.allowed)


def test_note_with_a_bad_citation_is_rejected(repo: Path) -> None:
    write(
        repo / "notes" / "odd.md",
        PUBLIC_FRONT + "[@w:ok, p.x]\n",
    )
    result = public_filter(repo)
    assert not decision(result, "note", "notes/odd.md").allowed


# The command.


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


def snapshot(*folders: Path) -> dict[Path, bytes]:
    return {
        p: p.read_bytes()
        for folder in folders
        for p in sorted(folder.rglob("*"))
        if p.is_file()
    }


@pytest.mark.usefixtures("example_config")
def test_export_public_dry_run_lists_allowed_and_rejected(repo: Path) -> None:
    status, out, err = run(repo, "export-public", "--dry-run")
    assert status == 0, err
    lines = out.splitlines()
    assert lines[0] == "workspace: solo"
    assert "allowed (3):" in lines
    assert "rejected (9):" in lines
    assert any(
        line.startswith("  card w:ok:")
        for line in lines[: lines.index("rejected (9):")]
    )
    leaky = next(line for line in lines if line.startswith("  island leaky:"))
    assert "w:hidden" in leaky and "rejected" in leaky
    hidden = next(line for line in lines if line.startswith("  card w:hidden:"))
    assert "distribution 'none'" in hidden


@pytest.mark.usefixtures("example_config")
def test_export_public_dry_run_writes_no_file(
    repo: Path, tmp_path: Path
) -> None:
    before = snapshot(tmp_path)
    folders_before = sorted(p for p in tmp_path.rglob("*"))
    status, _, err = run(repo, "export-public", "--dry-run")
    assert status == 0, err
    assert snapshot(tmp_path) == before
    assert sorted(p for p in tmp_path.rglob("*")) == folders_before


@pytest.mark.usefixtures("example_config")
def test_export_public_dry_run_output_has_no_local_path(
    repo: Path, tmp_path: Path
) -> None:
    for argv in (
        ["export-public", "--dry-run"],
        ["export-public", "--dry-run", "--json"],
    ):
        status, out, err = run(repo, *argv)
        assert status == 0, err
        assert str(tmp_path) not in out + err
        assert str(repo) not in out + err
        assert str(Path.home()) not in out + err
        assert "notes-repo" not in out + err


@pytest.mark.usefixtures("example_config")
def test_export_public_dry_run_json_matches_the_filter(repo: Path) -> None:
    status, out, err = run(repo, "export-public", "--dry-run", "--json")
    assert status == 0, err
    document = json.loads(out)
    assert document["schema"] == 1
    assert document["workspace"] == "solo"
    result = public_filter(repo)
    assert [(d["kind"], d["id"]) for d in document["allowed"]] == [
        (d.kind, d.id) for d in result.allowed
    ]
    assert [(d["kind"], d["id"]) for d in document["rejected"]] == [
        (d.kind, d.id) for d in result.rejected
    ]
    assert all(d["reasons"] for d in document["allowed"] + document["rejected"])


@pytest.mark.usefixtures("example_config")
def test_export_public_dry_run_is_deterministic(repo: Path) -> None:
    first = run(repo, "export-public", "--dry-run")
    second = run(repo, "export-public", "--dry-run")
    assert first == second
    assert run(repo, "export-public", "--dry-run", "--json") == run(
        repo, "export-public", "--dry-run", "--json"
    )


@pytest.mark.usefixtures("example_config")
def test_export_public_without_dry_run_refuses_and_writes_nothing(
    repo: Path, tmp_path: Path
) -> None:
    before = snapshot(tmp_path)
    status, out, err = run(repo, "export-public")
    assert status == 1
    assert "--dry-run" in err
    assert snapshot(tmp_path) == before
    assert "allowed" not in out


@pytest.mark.usefixtures("example_config")
def test_export_public_dry_run_leaves_cards_unchanged(repo: Path) -> None:
    before = {c.id: c for c in CardRepository(repo).load_all()}
    run(repo, "export-public", "--dry-run")
    assert {c.id: c for c in CardRepository(repo).load_all()} == before


@pytest.mark.usefixtures("example_config")
def test_island_public_field_passes_check(repo: Path) -> None:
    status, out, err = run(repo, "check", "--store-check", "skip")
    assert status == 0, out + err
