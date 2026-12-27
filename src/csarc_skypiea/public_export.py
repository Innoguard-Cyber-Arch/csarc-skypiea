"""Write the public tier as static files, behind a public-boundary check.

The export reads the notes repository through :func:`public_filter` and
writes only what the filter allows (decision 4 of the
hosted-service-and-public-demo ADR). It never decides what is allowed.

What it writes, under the output folder:

* the read-only front end: the small bundle in ``gui/public`` (a page, a
  script and a style). It is not the GUI: it has no write control and no
  call to a server, and it reads only the JSON below. The GUI files are never
  copied. The export checks the bundle again, before and after writing;
* ``data/land.json`` and ``data/sky.json``: the full land and sky layouts
  with every rejected item cut out. A house keeps its place; nothing is laid
  out again. What the layouts derive from the whole land (the order number,
  the length of a road, the radius, the name of the workspace and of its
  levels) is reduced to what the allowed houses alone give;
* ``data/index.json`` (with the date the data was generated),
  ``data/cards/``, ``data/notes/``, ``data/islands/``: the allowed cards,
  notes and islands;
* ``export-manifest.json``: what was allowed and why, and the SHA-256 of
  each other file. ``--replace`` removes exactly the files it lists.

Nothing about a rejected item is written: not its ID, title, count,
position, nor a field. No local path, store path or file size is written;
an original appears only as a hash, a link, and its basis, and only when
the filter allows that original. The export uses no network.

The last step reads every file back and fails when a rejected ID or title,
or a local path, is in it. A failed check deletes everything written.
"""

import hashlib
import json
import math
import re
import shutil
from collections import Counter
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import date
from importlib.resources import files
from pathlib import Path
from typing import Any

from csarc_skypiea.cards import CardRepository, SourceCard, Version
from csarc_skypiea.config import Workspace
from csarc_skypiea.islands import (
    Island,
    IslandRepository,
    cited_work,
    island_notes,
)
from csarc_skypiea.land import COAST, FIRST_ROW, workspace_land
from csarc_skypiea.layout import (
    CELL,
    HOUSE,
    ROAD,
    _polar,
    _round,
    _row,
    dump_layout,
)
from csarc_skypiea.notes import Note, load_notes
from csarc_skypiea.public_filter import FilterResult, public_filter
from csarc_skypiea.sky import build_sky

MANIFEST = "export-manifest.json"
MANIFEST_SCHEMA = 1
PUBLIC_NAME = "public"
_SAFE_PART = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@-]*$")


class ExportError(Exception):
    """The export cannot be written; the message says what to do."""


class BoundaryError(ExportError):
    """The public-boundary check found content that must not be public."""


@dataclass(frozen=True)
class Boundary:
    """What must never appear in an output file."""

    ids: frozenset[str]
    titles: frozenset[str]
    paths: frozenset[str]


# The public tier.


def export_public(
    root: Path,
    workspace: Workspace,
    out: Path,
    *,
    replace: bool = False,
    local_paths: Iterable[str] = (),
    generated: str | None = None,
) -> list[str]:
    """Write the public tier of the notes repository at ``root`` to ``out``.

    Args:
        root: The notes repository checkout.
        workspace: The current workspace.
        out: The output folder.
        replace: Remove the files that an earlier export listed in its
            manifest, then write again.
        local_paths: Local paths that must not appear in the output, such as
            store folders, besides ``root`` and the home folder.
        generated: The date to show as the data generation date, as
            ``YYYY-MM-DD``; today when missing.

    Returns:
        The relative paths written, sorted, the manifest last.

    Raises:
        ExportError: ``out`` is not usable, or no file can be written.
        BoundaryError: An output file holds a rejected item or a local path;
            everything written is deleted.
    """
    result = public_filter(root)
    cards, _ = CardRepository(root).load_valid()
    notes, _ = load_notes(root)
    islands, _ = IslandRepository(root).load_valid()
    boundary = build_boundary(result, cards, islands, root, local_paths)
    content = build_files(
        root,
        workspace,
        result,
        cards,
        notes,
        islands,
        generated or date.today().isoformat(),
    )
    shell = front_end()
    check_read_only(shell)
    content.update(shell)
    content[MANIFEST] = manifest_bytes(result, content)
    prepare(out, replace, content)
    created = not out.exists()
    out.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    try:
        for name in sorted(content):
            target = out / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content[name])
            written.append(target)
        check_boundary(out, sorted(content), boundary, skip=set(shell))
        check_read_only({n: (out / n).read_bytes() for n in shell})
    except BaseException:
        discard(out, written, created)
        raise
    return sorted(content, key=lambda n: (n == MANIFEST, n))


# Content.


def build_files(
    root: Path,
    workspace: Workspace,
    result: FilterResult,
    cards: Sequence[SourceCard],
    notes: Sequence[Note],
    islands: Sequence[Island],
    generated: str,
) -> dict[str, bytes]:
    """Return the data files of the allowed items, by relative path."""
    allowed = {(d.kind, d.id) for d in result.allowed}
    ok_cards = [c for c in cards if ("card", c.id) in allowed]
    ok_notes = [n for n in notes if ("note", n.path) in allowed]
    ok_islands = [i for i in islands if ("island", i.code) in allowed]
    originals = {d.id for d in result.allowed if d.kind == "original"}
    land = workspace_land(root, workspace, [])
    public = public_land(land, {c.id for c in ok_cards}, ok_notes)
    files_: dict[str, bytes] = {
        "data/land.json": text(public),
        "data/sky.json": text(public_sky(ok_islands, ok_notes, public)),
    }
    for card in ok_cards:
        files_[f"data/cards/{part(card.id)}.json"] = text(
            card_data(card, ok_notes, originals)
        )
    for note in ok_notes:
        files_[f"data/notes/{relative(note.path)}.json"] = text(
            note_data(root, note)
        )
    for island in ok_islands:
        files_[f"data/islands/{part(island.code)}.json"] = text(
            island_data(island, notes)
        )
    files_["data/index.json"] = text(
        {
            "schema": MANIFEST_SCHEMA,
            "workspace": PUBLIC_NAME,
            "generated": generated,
            "cards": sorted(c.id for c in ok_cards),
            "notes": sorted(n.path for n in ok_notes),
            "islands": [
                {"code": i.code, "title": i.title}
                for i in sorted(ok_islands, key=lambda i: i.code)
            ],
        }
    )
    return files_


def text(document: Mapping[str, Any]) -> bytes:
    """Return a JSON document as bytes: sorted keys, one newline at the end."""
    return dump_layout(document).encode("utf-8")


def part(identifier: str) -> str:
    """Return a file name for an ID such as ``w:name``; refuse odd ones."""
    name = identifier.replace(":", "_")
    if not _SAFE_PART.match(name) or ".." in name:
        raise ExportError(
            f"ERROR: The ID '{identifier}' cannot name a file. Rename it."
        )
    return name


def relative(path: str) -> str:
    """Return a relative path of a note, refusing any that leaves the folder."""
    parts = path.split("/")
    if path.startswith("/") or not all(_SAFE_PART.match(p) for p in parts):
        raise ExportError(
            f"ERROR: The note path '{path}' cannot be written. Rename it."
        )
    return path


def public_land(
    land: Mapping[str, Any], card_ids: set[str], notes: Sequence[Note]
) -> dict[str, Any]:
    """Return the land with only the allowed houses, none moved.

    The order numbers follow the allowed houses in their arrival order. A
    road ends at the farthest allowed house of its topic, not at a hidden one.
    The radius comes from the allowed houses and roads.
    """
    citing = Counter(
        work
        for _, work in {
            (n.path, cited_work(c.id)) for n in notes for c in n.citations
        }
    )
    houses: list[dict[str, Any]] = [
        {
            "id": h["id"],
            "level": "public",
            "missing": False,
            "citing_notes": citing[h["id"]],
            "order": order,
            "x": h["x"],
            "z": h["z"],
            "angle": h["angle"],
            "topic": h["topic"],
        }
        for order, h in enumerate(
            sorted(
                (h for h in land["houses"] if h["id"] in card_ids),
                key=lambda h: h["order"],
            )
        )
    ]
    roads = trimmed_roads(land["roads"], houses)
    topics, roads, houses = keep_topics(land["topics"], roads, houses)
    ring = land["ring_road"]
    reach = max(
        [ring + ROAD / 2]
        + [
            math.hypot(float(h["x"]), float(h["z"])) + HOUSE / math.sqrt(2)
            for h in houses
        ]
        + [_end_radius(r) + ROAD / 2 for r in roads]
    )
    return {
        **{k: land[k] for k in ("schema", "kind", "sizes", "ring_road")},
        "workspace": PUBLIC_NAME,
        "max_level": "public",
        "level": "public" if houses else None,
        "radius": _round(reach + COAST),
        "topics": topics,
        "roads": roads,
        "houses": houses,
    }


def keep_topics(
    topics: Sequence[Mapping[str, Any]],
    roads: Sequence[dict[str, Any]],
    houses: Sequence[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Drop the topics without an allowed card, and number the rest again.

    A topic stays when an allowed house is in it or in a topic below it, so
    the parent of a kept topic stays too. Topic numbers are indexes into the
    list, so the topics, roads and houses all take the new numbers.
    """
    parent = {i: t["parent"] for i, t in enumerate(topics)}
    kept: set[int] = set()
    for house in houses:
        found = house["topic"]
        while found is not None and found not in kept:
            kept.add(found)
            found = parent[found]
    number = {old: new for new, old in enumerate(sorted(kept))}

    def renumber(old: int | None) -> int | None:
        return None if old is None else number[old]

    return (
        [
            {**topics[old], "parent": renumber(topics[old]["parent"])}
            for old in sorted(kept)
        ],
        [
            {
                **r,
                "topic": number[r["topic"]],
                "parent": renumber(r["parent"]),
            }
            for r in roads
            if r["topic"] in kept
        ],
        [{**h, "topic": renumber(h["topic"])} for h in houses],
    )


def _end_radius(road: Mapping[str, Any]) -> float:
    x, z = road["points"][-1]
    return math.hypot(x, z)


def trimmed_roads(
    roads: Sequence[Mapping[str, Any]], houses: Sequence[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    """Return the roads, each ending at its farthest allowed house.

    A road never ends nearer than one cell past the fork, as in the land.
    """
    fork = _row(FIRST_ROW) - CELL / 2
    reach: dict[int, float] = {}
    for house in houses:
        topic = house["topic"]
        if topic is not None:
            seen = math.hypot(float(house["x"]), float(house["z"])) + CELL / 2
            reach[topic] = max(reach.get(topic, 0.0), seen)
    result = []
    for road in roads:
        points = [list(p) for p in road["points"]]
        x, z = points[-1]
        angle = math.atan2(z, x)
        length = max(reach.get(road["topic"], 0.0), fork + CELL)
        points[-1] = [_round(c) for c in _polar(length, angle)]
        result.append({**road, "points": points})
    return result


def public_sky(
    islands: Sequence[Island], notes: Sequence[Note], land: Mapping[str, Any]
) -> dict[str, Any]:
    """Return the sky of the allowed islands over the public land.

    The sky is drawn again from the allowed islands, notes and houses only,
    with the radius of the public land. A rejected card or island therefore
    cannot move a public island.
    """
    places = {h["id"]: (h["x"], h["z"]) for h in land["houses"]}
    return build_sky(
        islands,
        notes,
        places,
        workspace=PUBLIC_NAME,
        radius=land["radius"],
    )


def card_data(
    card: SourceCard, notes: Sequence[Note], originals: set[str]
) -> dict[str, Any]:
    """Return the data of an allowed card: bibliography, no file info."""
    return {
        "id": card.id,
        "title": card.title,
        "authors": list(card.authors),
        "year": card.year,
        "status": card.status,
        "classification": card.classification,
        "tlp": card.tlp,
        "identifiers": dict(sorted(card.identifiers.items())),
        "versions": [_version(v, v.id in originals) for v in card.versions],
        "cited_by": [
            {
                "note": n.path,
                "line": c.line,
                "id": c.id,
                "first_page": c.first_page,
                "last_page": c.last_page,
            }
            for n in notes
            for c in n.citations
            if cited_work(c.id) == card.id
        ],
    }


def _version(version: Version, original: bool) -> dict[str, Any]:
    document: dict[str, Any] = {
        "id": version.id,
        "type": version.type,
        "label": version.label,
        "distribution": version.effective_distribution,
        "original": None,
    }
    if original and version.distribution_basis is not None:
        document["original"] = {
            "sha256": [f.sha256 for f in version.files],
            "link": version.pdf_url,
            "basis": asdict(version.distribution_basis),
        }
    return document


def note_data(root: Path, note: Note) -> dict[str, Any]:
    """Return an allowed note with its text."""
    body = (root / note.path).read_text(encoding="utf-8")
    return {
        "path": note.path,
        "classification": note.classification,
        "tlp": note.tlp,
        "citations": [
            {
                "line": c.line,
                "id": c.id,
                "first_page": c.first_page,
                "last_page": c.last_page,
            }
            for c in note.citations
        ],
        "text": body,
    }


def island_data(island: Island, notes: Sequence[Note]) -> dict[str, Any]:
    """Return an allowed island, with the notes it lists."""
    document = asdict(island)
    document["notes"] = sorted(n.path for n in island_notes(island, notes))
    return document


# The front end.


def front_end() -> dict[str, bytes]:
    """Return the read-only front-end bundle, by relative path."""
    found: dict[str, bytes] = {}
    folder = files("csarc_skypiea").joinpath("gui", "public")
    for entry in sorted(folder.iterdir(), key=lambda e: e.name):
        if entry.is_file() and not entry.name.startswith("."):
            found[entry.name] = entry.read_bytes()
    return found


# What the read-only front end must never hold: a call to a server, a way to
# write, or a way to turn data into markup.
FORBIDDEN = (
    (re.compile(r"/api/"), "a server endpoint"),
    (
        re.compile(r"\bPOST\b|\bPUT\b|\bDELETE\b|\bPATCH\b", re.I),
        "a write call",
    ),
    (
        re.compile(r"XMLHttpRequest|sendBeacon|WebSocket|EventSource"),
        "a server call",
    ),
    (
        re.compile(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write"),
        "markup from data",
    ),
    (re.compile(r"\beval\s*\(|new\s+Function"), "code from data"),
    (re.compile(r"<(form|input|textarea|select)\b", re.I), "a write control"),
    (re.compile(r"contenteditable", re.I), "a write control"),
)


def check_read_only(shell: Mapping[str, bytes]) -> None:
    """Fail when the front-end bundle has a write control or a server call.

    Raises:
        BoundaryError: A file of the bundle matches :data:`FORBIDDEN`.
    """
    for name, data in sorted(shell.items()):
        body = data.decode("utf-8", errors="replace")
        for pattern, what in FORBIDDEN:
            if pattern.search(body):
                raise BoundaryError(
                    f"ERROR: The front end '{name}' holds {what}. The public "
                    "front end must be read-only. Nothing was kept."
                )


# The manifest.


def manifest_bytes(result: FilterResult, content: Mapping[str, bytes]) -> bytes:
    """Return the export manifest: what is allowed, why, and each file hash.

    Only allowed items are listed: a rejected item must leave no trace.
    """
    return text(
        {
            "schema": MANIFEST_SCHEMA,
            "allowed": [
                {
                    "kind": d.kind,
                    "id": d.id,
                    "reasons": list(d.reasons),
                }
                for d in result.allowed
            ],
            "files": [
                {"path": name, "sha256": hashlib.sha256(data).hexdigest()}
                for name, data in sorted(content.items())
            ],
        }
    )


def own_files(out: Path) -> dict[str, str]:
    """Return the files an earlier export listed in ``out``, with hashes.

    Raises:
        ExportError: There is no valid manifest, or it names a path that
            leaves the folder.
    """
    manifest = out / MANIFEST
    try:
        document = json.loads(manifest.read_text(encoding="utf-8"))
        listed = {f["path"]: f["sha256"] for f in document["files"]}
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise ExportError(
            f"ERROR: '{out.name}' has no valid {MANIFEST}, so it is not an "
            "earlier export. Use an empty folder."
        ) from error
    for name in listed:
        target = Path(name)
        if target.is_absolute() or ".." in target.parts or not target.parts:
            raise ExportError(
                f"ERROR: The {MANIFEST} in '{out.name}' lists a path outside "
                "the folder. Use an empty folder."
            )
    return listed


def prepare(out: Path, replace: bool, content: Mapping[str, bytes]) -> None:
    """Check that ``out`` can take the files; remove old own files on replace.

    Raises:
        ExportError: ``out`` is a file, or is not empty and ``--replace`` is
            missing or cannot be done safely.
    """
    if out.exists() and not out.is_dir():
        raise ExportError(f"ERROR: '{out.name}' is not a folder. Use a folder.")
    if not out.exists() or not any(out.iterdir()):
        return
    if not replace:
        raise ExportError(
            f"ERROR: The folder '{out.name}' is not empty. Use an empty "
            "folder, or add '--replace' to replace an earlier export."
        )
    own = own_files(out)
    verify_own(out, own)
    for name in sorted(own):
        (out / name).unlink(missing_ok=True)
    (out / MANIFEST).unlink(missing_ok=True)
    for folder in sorted(
        (p for p in out.rglob("*") if p.is_dir()),
        key=lambda p: len(p.parts),
        reverse=True,
    ):
        if not any(folder.iterdir()):
            folder.rmdir()
    clash = sorted(n for n in content if (out / n).exists())
    if clash:
        raise ExportError(
            f"ERROR: '{clash[0]}' in '{out.name}' is not from an earlier "
            "export. Move it away or use an empty folder."
        )


def verify_own(out: Path, own: Mapping[str, str]) -> None:
    """Refuse to remove a listed file that is a link or has changed."""
    for name, digest in sorted(own.items()):
        target = out / name
        if target.is_symlink():
            raise ExportError(
                f"ERROR: '{name}' in '{out.name}' is a link, not an export "
                "file. Remove it first."
            )
        if target.is_file() and _sha(target) != digest:
            raise ExportError(
                f"ERROR: '{name}' in '{out.name}' changed after the export. "
                "Remove it yourself, or use an empty folder."
            )


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def discard(out: Path, written: Sequence[Path], created: bool) -> None:
    """Delete what a failed export wrote."""
    for path in written:
        path.unlink(missing_ok=True)
    if created:
        shutil.rmtree(out, ignore_errors=True)
        return
    for folder in sorted(
        (p for p in out.rglob("*") if p.is_dir()),
        key=lambda p: len(p.parts),
        reverse=True,
    ):
        if not any(folder.iterdir()):
            folder.rmdir()


# The public-boundary check.


def build_boundary(
    result: FilterResult,
    cards: Sequence[SourceCard],
    islands: Sequence[Island],
    root: Path,
    local_paths: Iterable[str] = (),
) -> Boundary:
    """Return what no output file may hold.

    A rejected card, note, island or unreadable file contributes its ID, its
    note path, island code or file name, and its title. A rejected version
    of an allowed card does not: its ID is part of the allowed card. A title
    that an allowed card or island also has is left out, as the same words
    are already public.
    """
    allowed = {(d.kind, d.id) for d in result.allowed}
    ids: set[str] = set()
    for decision in result.rejected:
        if decision.kind in ("card", "note", "island", "invalid"):
            ids.add(decision.id)
    for card in cards:
        if ("card", card.id) not in allowed:
            ids.update(v.id for v in card.versions)
    # A rejected original of an allowed card is still the allowed card's.
    ids -= {i for k, i in allowed}
    public_titles = {c.title for c in cards if ("card", c.id) in allowed}
    public_titles |= {i.title for i in islands if ("island", i.code) in allowed}
    titles = {c.title for c in cards if ("card", c.id) not in allowed}
    titles |= {i.title for i in islands if ("island", i.code) not in allowed}
    paths = {str(root), str(root.resolve()), str(Path.home()), *local_paths}
    return Boundary(
        frozenset(i for i in ids if i),
        frozenset(t for t in titles - public_titles if t),
        frozenset(p for p in paths if p and p != "/"),
    )


def check_boundary(
    out: Path,
    names: Iterable[str],
    boundary: Boundary,
    skip: Collection[str] = (),
) -> None:
    """Read every written file back and fail on a rejected item or a path.

    The files in ``skip`` are the copied front end. They hold no content, so
    only the local-path check reads them; an ID or a title is matched in the
    content files as a whole word, not inside a longer name.

    Raises:
        BoundaryError: A file holds a rejected ID or title, or a local path.
    """
    for name in names:
        data = (out / name).read_bytes()
        try:
            body = data.decode("utf-8")
        except UnicodeDecodeError:
            continue
        content = name not in skip
        for kind, hit in (
            ("a rejected ID", content and _has_word(body, boundary.ids)),
            ("a rejected title", content and _has(body, boundary.titles)),
            ("a local path", _has(body, boundary.paths)),
        ):
            if hit:
                raise BoundaryError(
                    f"ERROR: The public boundary check failed: '{name}' holds "
                    f"{kind}. Nothing was kept. Fix the allowed content, then "
                    "export again."
                )


def _has(body: str, found: Iterable[str]) -> bool:
    return any(item in body for item in found)


def _has_word(body: str, found: Iterable[str]) -> bool:
    return any(
        re.search(rf"(?<![\w:@-]){re.escape(item)}(?![\w-])", body)
        for item in found
    )


__all__ = [
    "MANIFEST",
    "BoundaryError",
    "ExportError",
    "export_public",
]
