"""Build the RAG sync manifest of one workspace.

Each workspace has two knowledge bases in the RAG service (see the
rag-interface ADR): ``<workspace>-notes`` holds the notes and
``<workspace>-sources`` holds the full text of each source version. The
manifest lists every document that each knowledge base should hold, with
its file hash, and the documents to add, update, and delete. The RAG
service pulls the changes; this package never pushes.

A document is left out when its level is above the ``max_level`` of the
workspace ``rag`` settings. Each listed document also carries its own
``level``, so that a reader can apply a stricter limit of its own. Deletions
come from a comparison with the previous manifest: a document in the
previous manifest that is missing now, for example because its level was
raised, is listed as deleted.

The JSON Schema of the manifest is ``schemas/rag-manifest.schema.json`` in
this package.
"""

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path
from typing import Any

from csarc_skypiea.cards import SourceCard
from csarc_skypiea.config import Workspace
from csarc_skypiea.notes import NOTE_SUFFIX, Note

SCHEMA = 2
# Schema 1 had no per-document level; it is still read as a previous manifest.
READABLE_SCHEMAS = (1, 2)
SCHEMA_FILE = "rag-manifest.schema.json"
DOC_ID_MAX = 200
DOC_ID = re.compile(r"[A-Za-z0-9._:@-]{1,200}")
COLLECTION = re.compile(r"[a-z0-9._-]+")
KINDS = ("notes", "sources")
PDF = "application/pdf"


class ManifestError(Exception):
    """The manifest cannot be built. ``problems`` lists every cause."""

    def __init__(self, problems: Sequence[str]) -> None:
        """Store every problem."""
        self.problems = tuple(problems)
        count = len(self.problems)
        noun = "problem" if count == 1 else "problems"
        super().__init__(
            f"RAG manifest was not written: {count} {noun} found. Fix each "
            "listed problem."
        )


@dataclass(frozen=True)
class Document:
    """One document of a knowledge base.

    Attributes:
        doc_id: The RAG document ID.
        sha256: The ``sha256:<hex>`` hash of the file to index.
        level: The classification level of the document.
        path: The note path in the notes repository; None for a source.
    """

    doc_id: str
    sha256: str
    level: str
    path: str | None = None

    def as_dict(self) -> dict[str, str]:
        """Return the document as manifest data."""
        data = {
            "doc_id": self.doc_id,
            "sha256": self.sha256,
            "level": self.level,
        }
        if self.path is not None:
            data["path"] = self.path
        return data


def schema_text() -> str:
    """Return the manifest JSON Schema that ships in this package."""
    return (
        files("csarc_skypiea")
        .joinpath("schemas", SCHEMA_FILE)
        .read_text(encoding="utf-8")
    )


def collection_names(workspace: Workspace) -> dict[str, str]:
    """Return the knowledge base name of each kind that the workspace syncs.

    The ``rag.collections`` setting selects kinds by name; an empty list
    selects both.

    Raises:
        ManifestError: A name does not fit the RAG rules, or the setting
            names another knowledge base.
    """
    names = {kind: f"{workspace.name}-{kind}" for kind in KINDS}
    problems = [
        f"knowledge base '{name}': the name must match '[a-z0-9._-]'; "
        "rename the workspace"
        for name in names.values()
        if not COLLECTION.fullmatch(name)
    ]
    rag = workspace.rag
    chosen = list(rag.collections) if rag and rag.collections else []
    problems += [
        f"rag.collections: '{name}' is not "
        f"'{names['notes']}' or '{names['sources']}'"
        for name in chosen
        if name not in names.values()
    ]
    if problems:
        raise ManifestError(problems)
    if chosen:
        return {k: n for k, n in names.items() if n in chosen}
    return names


def note_doc_id(workspace: str, path: str) -> str:
    """Return the document ID of a note: ``note:<workspace>.<path>``.

    The path loses its ``.md`` suffix and each ``/`` becomes ``.``.
    """
    stem = path.removesuffix(NOTE_SUFFIX).replace("/", ".")
    return f"note:{workspace}.{stem}"


def _allowed(level: str, levels: Sequence[str], limit: str) -> bool:
    return levels.index(level) <= levels.index(limit)


def note_documents(
    workspace: Workspace, notes: Sequence[Note], root: Path, limit: str
) -> tuple[list[Document], list[str]]:
    """Return the notes at or below ``limit``, and the problems found.

    A note without a classification has the highest level of the workspace.
    """
    levels = workspace.classification
    documents: list[Document] = []
    problems: list[str] = []
    owners: dict[str, str] = {}
    for note in notes:
        level = note.classification or levels[-1]
        if level not in levels:
            problems.append(
                f"{note.path}: classification: '{level}' is not a level of "
                "this workspace"
            )
            continue
        if not _allowed(level, levels, limit):
            continue
        doc_id = note_doc_id(workspace.name, note.path)
        if not DOC_ID.fullmatch(doc_id):
            problems.append(
                f"{note.path}: document ID '{doc_id}' must match "
                f"'[A-Za-z0-9._:@-]' and have at most {DOC_ID_MAX} "
                "characters; rename the note"
            )
            continue
        if (other := owners.setdefault(doc_id, note.path)) != note.path:
            problems.append(
                f"{note.path}: document ID '{doc_id}' is also the ID of "
                f"'{other}'; rename one of the notes"
            )
            continue
        digest = hashlib.sha256((root / note.path).read_bytes()).hexdigest()
        documents.append(Document(doc_id, f"sha256:{digest}", level, note.path))
    return documents, problems


def source_documents(
    workspace: Workspace, cards: Sequence[SourceCard], limit: str
) -> tuple[list[Document], list[str]]:
    """Return one document per stored version at or below ``limit``.

    A rejected card is left out. The hash is the first PDF of the version,
    or its first file when it has no PDF.
    """
    levels = workspace.classification
    documents: list[Document] = []
    problems: list[str] = []
    for card in cards:
        if card.classification not in levels:
            problems.append(
                f"sources/{card.short}.yaml: classification: "
                f"'{card.classification}' is not a level of this workspace"
            )
            continue
        if card.status == "rejected" or not _allowed(
            card.classification, levels, limit
        ):
            continue
        for version in card.versions:
            if not version.files:
                continue
            if not DOC_ID.fullmatch(version.id):
                problems.append(
                    f"sources/{card.short}.yaml: document ID '{version.id}' "
                    "must match '[A-Za-z0-9._:@-]' and have at most "
                    f"{DOC_ID_MAX} characters"
                )
                continue
            pdfs = [f for f in version.files if f.media_type == PDF]
            record = (pdfs or version.files)[0]
            documents.append(
                Document(version.id, record.sha256, card.classification)
            )
    return documents, problems


def diff(
    current: Sequence[Document], previous: Sequence[Document]
) -> dict[str, list[dict[str, str]]]:
    """Return the documents to add, update, and delete, sorted by ID.

    A document is updated when its hash or its level changed. A deleted
    document keeps the level that the previous manifest gave it.
    """
    before = {d.doc_id: d for d in previous}
    now = {d.doc_id: d for d in current}
    add = [now[i].as_dict() for i in sorted(now.keys() - before.keys())]
    update = [
        now[i].as_dict() | {"previous_sha256": before[i].sha256}
        for i in sorted(now.keys() & before.keys())
        if (now[i].sha256, now[i].level) != (before[i].sha256, before[i].level)
    ]
    delete = [before[i].as_dict() for i in sorted(before.keys() - now.keys())]
    return {"add": add, "update": update, "delete": delete}


def read_previous(data: object, workspace: str) -> dict[str, list[Document]]:
    """Return the documents of each knowledge base in a previous manifest.

    A schema 1 manifest has no per-document level. Each of its documents
    gets the manifest ``max_level``, as the schema compatibility rules say.

    Raises:
        ManifestError: The data is not a manifest of this workspace.
    """
    if not (
        isinstance(data, dict)
        and data.get("schema") in READABLE_SCHEMAS
        and isinstance(data.get("max_level"), str)
        and isinstance(data.get("collections"), list)
    ):
        raise ManifestError(
            [
                "previous manifest: must be a schema "
                f"{' or '.join(map(str, READABLE_SCHEMAS))} RAG manifest"
            ]
        )
    if data.get("workspace") != workspace:
        raise ManifestError(
            [
                f"previous manifest: it is for workspace "
                f"'{data.get('workspace')}', not '{workspace}'"
            ]
        )
    fallback = data["max_level"] if data["schema"] == 1 else None
    result: dict[str, list[Document]] = {}
    problems: list[str] = []
    for index, entry in enumerate(data["collections"]):
        where = f"previous manifest: collections[{index}]"
        name = entry.get("name") if isinstance(entry, dict) else None
        listed = entry.get("documents") if isinstance(entry, dict) else None
        if not isinstance(name, str) or not isinstance(listed, list):
            problems.append(f"{where}: must have 'name' and 'documents'")
            continue
        documents = []
        for item in listed:
            level = (
                item.get("level", fallback) if isinstance(item, dict) else None
            )
            if not (
                isinstance(item, dict)
                and isinstance(item.get("doc_id"), str)
                and isinstance(item.get("sha256"), str)
                and isinstance(level, str)
            ):
                problems.append(
                    f"{where}: each document needs 'doc_id', 'sha256', and "
                    "'level'"
                )
                break
            path = item.get("path")
            documents.append(
                Document(
                    item["doc_id"],
                    item["sha256"],
                    level,
                    path if isinstance(path, str) else None,
                )
            )
        result[name] = documents
    if problems:
        raise ManifestError(problems)
    return result


def build_manifest(
    workspace: Workspace,
    notes: Sequence[Note],
    cards: Sequence[SourceCard],
    root: Path,
    previous: Mapping[str, Sequence[Document]] | None = None,
) -> dict[str, Any]:
    """Return the manifest of ``workspace`` as JSON-ready data.

    Args:
        workspace: The workspace; it must have ``rag`` settings.
        notes: The notes of the notes repository.
        cards: The valid source cards.
        root: The notes repository checkout that holds the note files.
        previous: The documents of each knowledge base in the previous
            manifest. None lists every document as added.

    Raises:
        ManifestError: The workspace has no ``rag`` settings, or a note, a
            card, or a name breaks a rule. The error lists every problem.
    """
    if workspace.rag is None:
        raise ManifestError(
            [f"workspace '{workspace.name}' has no 'rag' settings"]
        )
    limit = workspace.rag.max_level
    names = collection_names(workspace)
    found = {
        "notes": note_documents(workspace, notes, root, limit),
        "sources": source_documents(workspace, cards, limit),
    }
    problems = [p for kind in names for p in found[kind][1]]
    if problems:
        raise ManifestError(problems)
    collections = []
    for kind, name in names.items():
        documents = sorted(found[kind][0], key=lambda d: d.doc_id)
        before = (previous or {}).get(name, [])
        collections.append(
            {
                "name": name,
                "kind": kind,
                "documents": [d.as_dict() for d in documents],
                "changes": diff(documents, before),
            }
        )
    return {
        "schema": SCHEMA,
        "workspace": workspace.name,
        "max_level": limit,
        "collections": collections,
    }


def dump_manifest(manifest: Mapping[str, Any]) -> str:
    """Return the manifest as stable JSON text."""
    return json.dumps(manifest, indent=2, ensure_ascii=False) + "\n"
