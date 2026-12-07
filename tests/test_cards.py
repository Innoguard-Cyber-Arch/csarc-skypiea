from pathlib import Path

import pytest
import yaml

from csarc_skypiea.cards import (
    STATUSES,
    CardError,
    CardRepository,
    FileRecord,
    SourceCard,
    Version,
    dump_card,
    make_short,
    parse_card,
)


def sample() -> SourceCard:
    return SourceCard(
        id="w:example-2024-yes-no",
        title="no",
        status="downloaded",
        classification="public",
        tlp="TLP:CLEAR",
        added="2026-12-07",
        authors=["Ada Example"],
        year=2024,
        identifiers={"doi": "10.5555/1.10", "arxiv": "2401.01234"},
        versions=[
            Version(
                id="v:example-2024-yes-no@arxiv-v1",
                type="preprint",
                label="arxiv-v1",
                identifiers={"arxiv": "2401.01234v1"},
                pdf_url="https://arxiv.org/pdf/2401.01234v1",
                files=[
                    FileRecord(
                        "sha256:" + "a" * 64,
                        12,
                        "application/pdf",
                        "https://arxiv.org/pdf/2401.01234v1",
                        "2026-12-07T00:00:00Z",
                    )
                ],
            )
        ],
    )


def test_statuses_are_the_five_states() -> None:
    assert STATUSES == (
        "candidate",
        "manual-download",
        "downloaded",
        "noted",
        "rejected",
    )


def test_round_trip_keeps_every_field() -> None:
    card = sample()
    assert parse_card(dump_card(card)) == card


def test_strings_are_quoted_so_types_never_change() -> None:
    text = dump_card(sample())
    assert 'title: "no"' in text
    assert 'doi: "10.5555/1.10"' in text
    assert "year: 2024" in text
    data = yaml.safe_load(text)
    assert data["title"] == "no"
    assert data["identifiers"]["doi"] == "10.5555/1.10"


def test_card_records_three_layer_ids() -> None:
    data = yaml.safe_load(dump_card(sample()))
    assert data["id"].startswith("w:")
    assert data["versions"][0]["id"] == "v:example-2024-yes-no@arxiv-v1"
    assert data["versions"][0]["files"][0]["sha256"].startswith("sha256:")
    assert {"classification", "tlp", "status", "identifiers"} <= set(data)


def test_invalid_card_lists_every_problem() -> None:
    text = """
schema: 1
id: "w:Bad Id"
title: ""
status: "lost"
classification: "public"
tlp: "TLP:WHITE"
added: "2026-12-07"
year: "2024"
identifiers: {doi: 10.1, isbn13: "x"}
versions:
  - id: "v:other@v1"
    type: "draft"
    label: "v1"
    files:
      - {sha256: "abc", size: -1, media_type: "a", source: "b", retrieved: "c"}
"""
    with pytest.raises(CardError) as caught:
        parse_card(text, "sources/bad.yaml")
    locations = {p.split(": ")[1] for p in caught.value.problems}
    assert locations == {
        "id",
        "title",
        "status",
        "tlp",
        "year",
        "identifiers.doi",
        "identifiers.isbn13",
        "versions[0].id",
        "versions[0].type",
        "versions[0].files[0].sha256",
        "versions[0].files[0].size",
    }


def test_unsafe_yaml_tags_are_refused() -> None:
    with pytest.raises(CardError, match="not valid"):
        parse_card("!!python/object/apply:os.system ['true']\n")


def test_repository_saves_and_loads(tmp_path: Path) -> None:
    repository = CardRepository(tmp_path)
    path = repository.save(sample())
    assert path == tmp_path / "sources" / "example-2024-yes-no.yaml"
    assert repository.load_all() == [sample()]


def test_repository_reports_name_mismatch(tmp_path: Path) -> None:
    repository = CardRepository(tmp_path)
    repository.save(sample())
    (tmp_path / "sources" / "example-2024-yes-no.yaml").rename(
        tmp_path / "sources" / "renamed.yaml"
    )
    with pytest.raises(CardError) as caught:
        repository.load_all()
    assert caught.value.problems == (
        "sources/renamed.yaml: id: must match the file name",
    )


def test_make_short() -> None:
    assert (
        make_short(
            "Not what you've signed up for: Compromising LLM apps",
            ["Kai Greshake"],
            2023,
        )
        == "greshake-2023-not-what-youve-signed"
    )
    assert make_short("", [], None) == "untitled"


@pytest.mark.parametrize("apostrophe", ["'", "\u2019"])
def test_make_short_drops_apostrophes(apostrophe: str) -> None:
    assert (
        make_short(
            f"Not what you{apostrophe}ve signed up for",
            [f"Dana O{apostrophe}Brien"],
            2023,
        )
        == "obrien-2023-not-what-youve-signed"
    )


def test_manual_reason_vocabulary_and_status() -> None:
    card = sample()
    card.manual_reason = "paywall"
    with pytest.raises(CardError, match="1 problem"):
        parse_card(dump_card(card))
    card.status = "manual-download"
    card.manual_note = "Publisher charges"
    assert parse_card(dump_card(card)) == card
    card.manual_reason = "lost"
    with pytest.raises(CardError) as caught:
        parse_card(dump_card(card))
    assert "'lost' is not one of paywall" in caught.value.problems[0]


def test_fetch_status_is_optional_and_checked() -> None:
    card = sample()
    old = dump_card(card)
    assert "fetch_status" not in old
    assert parse_card(old).versions[0].fetch_status is None
    card.versions[0].fetch_status = "fetch-blocked"
    assert parse_card(dump_card(card)) == card
    card.versions[0].fetch_status = "lost"
    with pytest.raises(CardError) as caught:
        parse_card(dump_card(card))
    problem = caught.value.problems[0]
    assert "versions[0].fetch_status: 'lost' is not one of" in problem
