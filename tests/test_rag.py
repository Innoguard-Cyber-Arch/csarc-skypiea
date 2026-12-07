import hashlib
import io
import json
import re
from pathlib import Path
from typing import Any

import pytest
from conftest import FakeHttp

from csarc_skypiea.cards import CardRepository, FileRecord, SourceCard, Version
from csarc_skypiea.cli import main
from csarc_skypiea.config import RagConfig, Workspace
from csarc_skypiea.notes import load_notes
from csarc_skypiea.rag import (
    COLLECTION,
    DOC_ID,
    Document,
    ManifestError,
    build_manifest,
    collection_names,
    diff,
    note_doc_id,
    read_previous,
    schema_text,
)

LEVELS = ("public", "personal", "private", "secret")
PDF_HASH = "sha256:" + "a" * 64
TEXT_HASH = "sha256:" + "b" * 64
NEW_HASH = "sha256:" + "c" * 64


def workspace(
    name: str = "solo",
    max_level: str = "personal",
    collections: tuple[str, ...] = (),
) -> Workspace:
    return Workspace(name, LEVELS, rag=RagConfig(collections, max_level))


def record(digest: str, media_type: str = "application/pdf") -> FileRecord:
    return FileRecord(digest, 10, media_type, "scan:x", "2026-12-07T00:00:00Z")


def card(
    short: str,
    level: str = "personal",
    files: list[FileRecord] | None = None,
    status: str = "downloaded",
) -> SourceCard:
    return SourceCard(
        id=f"w:{short}",
        title=f"Title of {short}",
        status=status,
        classification=level,
        tlp="TLP:GREEN",
        added="2026-12-07",
        identifiers={"doi": f"10.5555/{short}"},
        versions=[
            Version(
                f"v:{short}@published",
                "published",
                "published",
                files=[record(PDF_HASH)] if files is None else files,
            ),
            Version(f"v:{short}@arxiv-v1", "preprint", "arxiv-v1"),
        ],
    )


def write_note(root: Path, path: str, level: str | None = "personal") -> str:
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    front = f'---\nclassification: "{level}"\n---\n' if level else ""
    text = f"{front}A note at {path}.\n"
    target.write_text(text, encoding="utf-8")
    return "sha256:" + hashlib.sha256(text.encode()).hexdigest()


def build(
    root: Path,
    cards: list[SourceCard],
    space: Workspace | None = None,
    previous: dict[str, list[Document]] | None = None,
) -> dict[str, Any]:
    notes, problems = load_notes(root)
    assert problems == []
    return build_manifest(space or workspace(), notes, cards, root, previous)


def by_name(manifest: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {c["name"]: c for c in manifest["collections"]}


# AC1: two knowledge bases with doc_id and file hash for each change.


def test_manifest_lists_notes_and_sources(tmp_path: Path) -> None:
    digest = write_note(tmp_path, "notes/topic/first-note.md")
    manifest = build(tmp_path, [card("alpha-2024")])
    assert manifest["workspace"] == "solo"
    assert manifest["max_level"] == "personal"
    collections = by_name(manifest)
    assert list(collections) == ["solo-notes", "solo-sources"]
    note = {
        "doc_id": "note:solo.notes.topic.first-note",
        "sha256": digest,
        "path": "notes/topic/first-note.md",
    }
    assert collections["solo-notes"]["documents"] == [note]
    assert collections["solo-notes"]["changes"] == {
        "add": [note],
        "update": [],
        "delete": [],
    }
    source = {"doc_id": "v:alpha-2024@published", "sha256": PDF_HASH}
    assert collections["solo-sources"]["kind"] == "sources"
    assert collections["solo-sources"]["documents"] == [source]


def test_diff_lists_add_update_delete() -> None:
    previous = [
        Document("v:kept@a", PDF_HASH),
        Document("v:changed@a", PDF_HASH),
        Document("v:gone@a", TEXT_HASH),
    ]
    current = [
        Document("v:kept@a", PDF_HASH),
        Document("v:changed@a", NEW_HASH),
        Document("v:new@a", NEW_HASH),
    ]
    assert diff(current, previous) == {
        "add": [{"doc_id": "v:new@a", "sha256": NEW_HASH}],
        "update": [
            {
                "doc_id": "v:changed@a",
                "sha256": NEW_HASH,
                "previous_sha256": PDF_HASH,
            }
        ],
        "delete": [{"doc_id": "v:gone@a", "sha256": TEXT_HASH}],
    }


def test_changed_note_is_an_update(tmp_path: Path) -> None:
    write_note(tmp_path, "notes/a.md")
    first = build(tmp_path, [])
    previous = read_previous(first, "solo")
    path = tmp_path / "notes/a.md"
    path.write_text(path.read_text() + "More.\n", encoding="utf-8")
    second = by_name(build(tmp_path, [], previous=previous))
    changes = second["solo-notes"]["changes"]
    assert changes["add"] == changes["delete"] == []
    assert [u["doc_id"] for u in changes["update"]] == ["note:solo.notes.a"]


def test_source_hash_prefers_the_pdf(tmp_path: Path) -> None:
    files = [record(TEXT_HASH, "text/html"), record(PDF_HASH)]
    manifest = build(tmp_path, [card("alpha-2024", files=files)])
    sources = by_name(manifest)["solo-sources"]["documents"]
    assert sources == [{"doc_id": "v:alpha-2024@published", "sha256": PDF_HASH}]


def test_rejected_cards_and_versions_without_files_are_left_out(
    tmp_path: Path,
) -> None:
    cards = [card("alpha-2024", status="rejected"), card("beta-2024", files=[])]
    manifest = build(tmp_path, cards)
    assert by_name(manifest)["solo-sources"]["documents"] == []


def test_collections_setting_selects_knowledge_bases(tmp_path: Path) -> None:
    space = workspace(collections=("solo-notes",))
    manifest = build(tmp_path, [card("alpha-2024")], space)
    assert list(by_name(manifest)) == ["solo-notes"]


# AC2: document IDs and knowledge base names follow the RAG rules.


def test_every_id_and_name_matches_the_rag_rules(tmp_path: Path) -> None:
    write_note(tmp_path, "notes/a/b-c_d.e.md")
    write_note(tmp_path, "projects/p1/Plan.md")
    manifest = build(tmp_path, [card("alpha-2024")])
    for entry in manifest["collections"]:
        assert COLLECTION.fullmatch(entry["name"])
        for document in entry["documents"]:
            assert DOC_ID.fullmatch(document["doc_id"])


def test_note_doc_id_format() -> None:
    assert note_doc_id("solo", "notes/x/y.md") == "note:solo.notes.x.y"


@pytest.mark.parametrize(
    ("path", "reason"),
    [
        ("notes/two words.md", "must match"),
        ("notes/" + "a" * 200 + ".md", "at most 200"),
        ("notes/café.md", "must match"),
    ],
)
def test_bad_note_doc_id_fails(tmp_path: Path, path: str, reason: str) -> None:
    write_note(tmp_path, path)
    with pytest.raises(ManifestError) as caught:
        build(tmp_path, [])
    (problem,) = caught.value.problems
    assert problem.startswith(f"{path}: document ID")
    assert reason in problem


def test_doc_id_collision_fails(tmp_path: Path) -> None:
    write_note(tmp_path, "notes/a/b.md")
    write_note(tmp_path, "notes/a.b.md")
    with pytest.raises(ManifestError, match="1 problem") as caught:
        build(tmp_path, [])
    assert "is also the ID of" in caught.value.problems[0]


@pytest.mark.parametrize("name", ["Solo", "solo team", "solo/team"])
def test_bad_knowledge_base_name_fails(name: str) -> None:
    with pytest.raises(ManifestError) as caught:
        collection_names(workspace(name))
    assert all("rename the workspace" in p for p in caught.value.problems)


def test_unknown_collection_setting_fails() -> None:
    with pytest.raises(ManifestError) as caught:
        collection_names(workspace(collections=("other-notes",)))
    assert "'other-notes' is not" in caught.value.problems[0]


# AC3: documents above the level limit are left out.


def test_documents_above_the_limit_are_left_out(tmp_path: Path) -> None:
    write_note(tmp_path, "notes/open.md", "public")
    write_note(tmp_path, "notes/limit.md", "personal")
    write_note(tmp_path, "notes/private.md", "private")
    write_note(tmp_path, "notes/unlabeled.md", None)
    cards = [card("low-2024", "public"), card("high-2024", "secret")]
    collections = by_name(build(tmp_path, cards))
    notes = [d["doc_id"] for d in collections["solo-notes"]["documents"]]
    assert notes == ["note:solo.notes.limit", "note:solo.notes.open"]
    sources = [d["doc_id"] for d in collections["solo-sources"]["documents"]]
    assert sources == ["v:low-2024@published"]


def test_raised_level_becomes_a_delete(tmp_path: Path) -> None:
    write_note(tmp_path, "notes/a.md", "personal")
    previous = read_previous(build(tmp_path, []), "solo")
    write_note(tmp_path, "notes/a.md", "private")
    collections = by_name(build(tmp_path, [], previous=previous))
    notes = collections["solo-notes"]
    assert notes["documents"] == []
    assert [d["doc_id"] for d in notes["changes"]["delete"]] == [
        "note:solo.notes.a"
    ]


def test_level_outside_the_workspace_fails(tmp_path: Path) -> None:
    write_note(tmp_path, "notes/a.md", "top-secret")
    with pytest.raises(ManifestError, match="1 problem"):
        build(tmp_path, [])


# AC4: the JSON Schema in the repository describes the output.


def schema() -> dict[str, Any]:
    return json.loads(schema_text())


def validate(value: object, rule: dict[str, Any], root: dict[str, Any]) -> None:
    """Check the JSON Schema keywords that the manifest schema uses."""
    if "$ref" in rule:
        name = rule["$ref"].removeprefix("#/$defs/")
        validate(value, root["$defs"][name], root)
        return
    kinds = {"object": dict, "array": list, "string": str}
    if "type" in rule:
        assert isinstance(value, kinds[rule["type"]]), (value, rule)
    if "const" in rule:
        assert value == rule["const"]
    if "enum" in rule:
        assert value in rule["enum"]
    if isinstance(value, str):
        validate_string(value, rule)
    if isinstance(value, list):
        assert len(value) <= rule.get("maxItems", len(value))
        for item in value:
            validate(item, rule.get("items", {}), root)
    if isinstance(value, dict):
        validate_object(value, rule, root)


def validate_string(value: str, rule: dict[str, Any]) -> None:
    assert len(value) >= rule.get("minLength", 0)
    assert len(value) <= rule.get("maxLength", len(value))
    if "pattern" in rule:
        assert re.search(rule["pattern"], value), (value, rule["pattern"])


def validate_object(
    value: dict[str, Any], rule: dict[str, Any], root: dict[str, Any]
) -> None:
    properties = rule.get("properties", {})
    assert set(rule.get("required", ())) <= value.keys()
    if rule.get("additionalProperties") is False:
        assert value.keys() <= properties.keys(), value.keys()
    for key, item in value.items():
        validate(item, properties.get(key, {}), root)


def test_schema_is_draft_2020_12() -> None:
    assert schema()["$schema"] == (
        "https://json-schema.org/draft/2020-12/schema"
    )


def test_schema_patterns_match_the_code() -> None:
    defs = schema()["$defs"]
    assert defs["doc_id"]["pattern"] == f"^{DOC_ID.pattern.split('{')[0]}+$"
    assert defs["doc_id"]["maxLength"] == 200
    collection = defs["collection"]["properties"]["name"]["pattern"]
    assert collection == f"^{COLLECTION.pattern}$"


def test_manifest_matches_the_schema(tmp_path: Path) -> None:
    write_note(tmp_path, "notes/a.md")
    write_note(tmp_path, "notes/b.md")
    first = build(tmp_path, [card("alpha-2024"), card("beta-2024")])
    (tmp_path / "notes/b.md").unlink()
    write_note(tmp_path, "notes/a.md", "public")
    cards = [card("alpha-2024", files=[record(NEW_HASH)])]
    second = build(tmp_path, cards, previous=read_previous(first, "solo"))
    for manifest in (first, second):
        validate(manifest, schema(), schema())
    changes = by_name(second)
    assert changes["solo-notes"]["changes"]["update"]
    assert changes["solo-notes"]["changes"]["delete"]
    assert changes["solo-sources"]["changes"]["update"]
    assert changes["solo-sources"]["changes"]["delete"]


def test_schema_rejects_a_bad_doc_id() -> None:
    bad = {"doc_id": "note:solo.two words", "sha256": PDF_HASH}
    with pytest.raises(AssertionError):
        validate(bad, schema()["$defs"]["document"], schema())


# Previous manifest checks.


def test_previous_manifest_of_another_workspace_fails(tmp_path: Path) -> None:
    other = build(tmp_path, [], workspace("team"))
    with pytest.raises(ManifestError, match="1 problem") as caught:
        read_previous(other, "solo")
    assert "workspace 'team', not 'solo'" in caught.value.problems[0]


@pytest.mark.parametrize(
    "data",
    [
        [],
        {"schema": 2, "workspace": "solo", "collections": []},
        {"schema": 1, "workspace": "solo", "collections": [{"name": "x"}]},
        {
            "schema": 1,
            "workspace": "solo",
            "collections": [{"name": "x", "documents": [{"doc_id": 1}]}],
        },
    ],
)
def test_malformed_previous_manifest_fails(data: object) -> None:
    with pytest.raises(ManifestError):
        read_previous(data, "solo")


def test_workspace_without_rag_settings_fails(tmp_path: Path) -> None:
    space = Workspace("team", LEVELS)
    with pytest.raises(ManifestError) as caught:
        build_manifest(space, [], [], tmp_path)
    assert caught.value.problems == ("workspace 'team' has no 'rag' settings",)


# AC5: the command writes the manifest and diffs against the last one.


def run_cli(notes: Path, *argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    status = main(
        ["--notes", str(notes), *argv], stdout=out, stderr=err, http=FakeHttp()
    )
    return status, out.getvalue(), err.getvalue()


@pytest.mark.usefixtures("example_config")
def test_command_writes_and_updates_the_manifest(tmp_path: Path) -> None:
    notes = tmp_path / "notes-repo"
    write_note(notes, "notes/a.md")
    write_note(notes, "notes/b.md")
    CardRepository(notes).save(card("alpha-2024"))
    output = tmp_path / "out" / "solo.json"
    status, out, err = run_cli(notes, "rag-manifest", "--output", str(output))
    assert status == 0, err
    assert out.splitlines()[1:] == [
        "OK: Knowledge base 'solo-notes' has 2 documents: 2 to add, 0 to "
        "update, 0 to delete.",
        f"OK: Wrote the RAG manifest to '{output}'.",
    ]
    (notes / "notes/b.md").unlink()
    status, out, err = run_cli(
        notes,
        "rag-manifest",
        "--previous",
        str(output),
        "--output",
        str(output),
    )
    assert status == 0, err
    assert "1 documents: 0 to add, 0 to update, 1 to delete." in out
    manifest = json.loads(output.read_text())
    validate(manifest, schema(), schema())
    deleted = manifest["collections"][0]["changes"]["delete"]
    assert [d["doc_id"] for d in deleted] == ["note:solo.notes.b"]


@pytest.mark.usefixtures("example_config")
def test_command_reports_problems_and_writes_nothing(tmp_path: Path) -> None:
    notes = tmp_path / "notes-repo"
    write_note(notes, "notes/two words.md")
    output = tmp_path / "solo.json"
    status, _, err = run_cli(notes, "rag-manifest", "--output", str(output))
    assert status == 1
    assert err.startswith("ERROR: RAG manifest was not written: 1 problem")
    assert "  notes/two words.md: document ID" in err
    assert not output.exists()


@pytest.mark.usefixtures("example_config")
def test_command_rejects_a_previous_file_that_is_not_json(
    tmp_path: Path,
) -> None:
    previous = tmp_path / "previous.json"
    previous.write_text("not json", encoding="utf-8")
    status, _, err = run_cli(
        tmp_path,
        "rag-manifest",
        "--previous",
        str(previous),
        "--output",
        str(tmp_path / "solo.json"),
    )
    assert status == 1
    assert "not JSON" in err


@pytest.mark.usefixtures("example_config")
def test_command_skips_a_workspace_without_rag(tmp_path: Path) -> None:
    output = tmp_path / "team.json"
    status, out, _ = run_cli(
        tmp_path, "--workspace", "team", "rag-manifest", "--output", str(output)
    )
    assert status == 0
    assert "has no 'rag' settings, so no manifest was written" in out
    assert not output.exists()
