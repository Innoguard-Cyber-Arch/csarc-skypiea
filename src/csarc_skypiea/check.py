"""Check notes against source cards and the content stores.

:func:`check` collects every problem at once. Errors make the check fail;
warnings, such as possible duplicates, do not.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from difflib import SequenceMatcher

from csarc_skypiea.cards import (
    NEEDS_BASIS,
    DistributionBasis,
    SourceCard,
    Version,
    normalize_title,
)
from csarc_skypiea.config import TLP_LABELS
from csarc_skypiea.islands import (
    ISLAND_FILE,
    Evidence,
    Island,
    resolve_conclusion,
    topic_paths,
)
from csarc_skypiea.notes import Note
from csarc_skypiea.store import ContentStore
from csarc_skypiea.topics import (
    TOPICS_FILE,
    TopicTree,
    UsesResolver,
    validate_topics,
)

STORE_MODES = ("error", "warn", "skip")
UNLABELED_TLP = "TLP:RED"
# Normalized titles at least this similar are possible duplicates.
SIMILAR_TITLE_RATIO = 0.9
_WORK_ID = re.compile(r"w:[a-z0-9][a-z0-9._-]{0,119}")
_VERSION_ID = re.compile(
    r"v:([a-z0-9][a-z0-9._-]{0,119})@([a-z0-9][a-z0-9._-]{0,39})"
)
_PAGE_FILE = re.compile(r"page-(\d+)\.txt")


@dataclass
class Report:
    """The outcome of a check: errors fail it, warnings do not."""

    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        """Return whether the check found no errors."""
        return not self.errors


def tlp_rank(label: str) -> int:
    """Return the position of a TLP label; higher is more restricted."""
    return TLP_LABELS.index(label)


def check(
    cards: Sequence[SourceCard],
    notes: Sequence[Note],
    levels: Sequence[str],
    stores: Sequence[ContentStore],
    *,
    store_mode: str = "error",
    problems: Sequence[str] = (),
    warn_uncited: bool = False,
    islands: Sequence[Island] = (),
    topics: TopicTree | None = None,
    uses_resolver: UsesResolver | None = None,
) -> Report:
    """Check cards, notes, citations, labels, and stored files.

    Args:
        cards: The valid source cards.
        notes: The notes with their citations.
        levels: The workspace levels, lowest first.
        stores: The stores to look for files in.
        store_mode: ``error`` or ``warn`` for a file missing from every
            store, or ``skip`` to not look in stores, for example in CI.
        problems: Problems already found while loading cards and notes.
        warn_uncited: Warn about each paragraph that has no citation.
        islands: The valid research islands. Their notes are in ``notes``.
        topics: The topic tree of the workspace, or None without a
            ``topics.yaml``.
        uses_resolver: Returns the tree of the workspace that ``uses``
            names; without it, ``uses`` is reported as a warning.
    """
    report = Report(errors=list(problems))
    _check_cards(cards, levels, report)
    _check_duplicates(cards, report)
    _check_notes(cards, notes, levels, stores, report)
    _check_islands(cards, notes, islands, report)
    if topics is not None:
        _check_topics(cards, topics, uses_resolver, report)
    page_stores = () if store_mode == "skip" else stores
    _check_island_reports(cards, islands, page_stores, report)
    if store_mode != "skip":
        _check_files(cards, stores, store_mode, report)
    if warn_uncited:
        report.warnings.extend(
            f"{note.path}:{line}: paragraph has no citation"
            for note in notes
            for line in note.uncited
        )
    return report


def _check_topics(
    cards: Sequence[SourceCard],
    topics: TopicTree,
    resolver: UsesResolver | None,
    report: Report,
) -> None:
    report.errors.extend(
        validate_topics(topics, {card.id for card in cards}, resolver)
    )
    if topics.uses is not None and resolver is None:
        report.warnings.append(
            f"{TOPICS_FILE}: uses: workspace '{topics.uses}' is not read "
            "here, so topic IDs from it are not checked"
        )


def _check_cards(
    cards: Sequence[SourceCard], levels: Sequence[str], report: Report
) -> None:
    owners: dict[tuple[str, str], str] = {}
    for card in cards:
        where = f"sources/{card.short}.yaml"
        if card.classification not in levels:
            report.errors.append(
                f"{where}: classification: '{card.classification}' is not a "
                "level of this workspace"
            )
        if card.status in ("downloaded", "noted") and not any(
            v.files for v in card.versions
        ):
            report.errors.append(
                f"{where}: status: '{card.status}' needs at least one file"
            )
        _check_distribution(card, where, report)
        for pair in sorted(card.identity()):
            other = owners.setdefault(pair, card.id)
            if other != card.id:
                kind, value = pair
                report.errors.append(
                    f"{where}: identifiers: {kind} '{value}' is also on "
                    f"'{other}'; merge the cards by hand"
                )


def _check_distribution(card: SourceCard, where: str, report: Report) -> None:
    for version in card.versions:
        value = version.effective_distribution
        if value not in NEEDS_BASIS:
            continue
        basis = version.distribution_basis or DistributionBasis()
        if missing := basis.missing(value):
            report.errors.append(
                f"{where}: version '{version.label}': distribution "
                f"'{value}' needs distribution_basis with "
                f"{', '.join(missing)}"
            )


def _check_duplicates(cards: Sequence[SourceCard], report: Report) -> None:
    titles = [(c, normalize_title(c.title)) for c in cards]
    for index, (card, title) in enumerate(titles):
        for other, other_title in titles[index + 1 :]:
            if not title or not other_title:
                continue
            if card.identity() & other.identity():
                continue
            ratio = SequenceMatcher(None, title, other_title).ratio()
            if ratio >= SIMILAR_TITLE_RATIO:
                report.warnings.append(
                    f"'{card.id}' and '{other.id}' may be the same work: the "
                    "titles are similar and no identifier is shared"
                )


def _check_notes(
    cards: Sequence[SourceCard],
    notes: Sequence[Note],
    levels: Sequence[str],
    stores: Sequence[ContentStore],
    report: Report,
) -> None:
    by_id: dict[str, tuple[SourceCard, Version | None]] = {
        c.id: (c, None) for c in cards
    }
    by_id |= {v.id: (c, v) for c in cards for v in c.versions}
    page_counts: dict[str, int | None] = {}
    for note in notes:
        level = note.classification or levels[-1]
        tlp = note.tlp or UNLABELED_TLP
        if level not in levels:
            report.errors.append(
                f"{note.path}: classification: '{level}' is not a level of "
                "this workspace"
            )
            continue
        if tlp not in TLP_LABELS:
            report.errors.append(
                f"{note.path}: tlp: '{tlp}' is not a TLP label"
            )
            continue
        for citation in note.citations:
            where = f"{note.path}:{citation.line}"
            pattern = _WORK_ID if citation.id.startswith("w:") else _VERSION_ID
            if not pattern.fullmatch(citation.id):
                report.errors.append(
                    f"{where}: '{citation.id}' is not a work or version ID"
                )
                continue
            target = by_id.get(citation.id)
            if target is None:
                report.errors.append(
                    f"{where}: '{citation.id}' has no source card or version"
                )
                continue
            _check_labels(
                where, citation.id, level, tlp, target[0], levels, report
            )
            version = target[1]
            if version is not None and citation.last_page is not None:
                pages = _page_count(version, stores, page_counts)
                if pages is not None and citation.last_page > pages:
                    report.errors.append(
                        f"{where}: page {citation.last_page} is past the "
                        f"last page {pages} of '{citation.id}'"
                    )


def _check_islands(
    cards: Sequence[SourceCard],
    notes: Sequence[Note],
    islands: Sequence[Island],
    report: Report,
) -> None:
    """Refuse island cards without a source card and missing conclusions."""
    known = {card.id for card in cards}
    note_paths = {note.path for note in notes}
    for island in islands:
        where = f"{island.folder}/{ISLAND_FILE}"
        for index, source in enumerate(island.sources):
            if source.id not in known:
                report.errors.append(
                    f"{where}: sources[{index}]: '{source.id}' has no source "
                    "card; add the card or remove the ID"
                )
        _check_island_notes(island, note_paths, report)
        if island.topics is None:
            continue
        tree = set(topic_paths(island.topics))
        for index, source in enumerate(island.sources):
            if source.topic is not None and source.topic not in tree:
                report.warnings.append(
                    f"{where}: sources[{index}]: topic '{source.topic}' is "
                    "not in 'topics'"
                )


def _check_island_notes(
    island: Island, note_paths: set[str], report: Report
) -> None:
    """Check the listed notes, the old note location, and the conclusion."""
    where = f"{island.folder}/{ISLAND_FILE}"
    for index, path in enumerate(island.notes):
        if path not in note_paths:
            report.errors.append(
                f"{where}: notes[{index}]: note '{path}' does not exist"
            )
    prefix = island.folder + "/"
    for path in sorted(p for p in note_paths if p.startswith(prefix)):
        report.warnings.append(
            f"{path}: note is inside the island folder; move it to "
            f"'notes/' and list it under 'notes:' in {where}. This "
            "location is read for one more version"
        )
    if island.conclusion is None or island.status != "concluded":
        return
    found = resolve_conclusion(island, note_paths)
    if found is None:
        report.errors.append(
            f"{where}: conclusion: note '{island.conclusion}' does not exist"
        )
    elif found[1]:
        report.warnings.append(
            f"{where}: conclusion: '{island.conclusion}' is relative to the "
            f"island folder; write '{found[0]}', relative to the notes "
            "repository. The old form is read for one more version"
        )


def _check_island_reports(
    cards: Sequence[SourceCard],
    islands: Sequence[Island],
    stores: Sequence[ContentStore],
    report: Report,
) -> None:
    """Check claim evidence, revision evidence, and builds-on of islands."""
    versions = {v.id: v for c in cards for v in c.versions}
    page_counts: dict[str, int | None] = {}
    for island in islands:
        where = f"{island.folder}/{ISLAND_FILE}"
        for index, claim in enumerate(island.claims):
            for number, item in enumerate(claim.evidence):
                at = f"claims[{index}].evidence[{number}]"
                _check_evidence(
                    f"{where}: {at}",
                    item,
                    versions,
                    stores,
                    page_counts,
                    report,
                )
        for index, revision in enumerate(island.revisions):
            for number, item in enumerate(revision.added):
                at = f"revisions[{index}].added[{number}]"
                _check_evidence(
                    f"{where}: {at}",
                    item,
                    versions,
                    stores,
                    page_counts,
                    report,
                )
    _check_builds_on(islands, report)


def _check_evidence(
    where: str,
    item: Evidence,
    versions: dict[str, Version],
    stores: Sequence[ContentStore],
    page_counts: dict[str, int | None],
    report: Report,
) -> None:
    version = versions.get(item.id)
    if version is None:
        report.errors.append(
            f"{where}: '{item.id}' has no source card version; add the "
            "version or remove the evidence."
        )
        return
    if item.page is None:
        return
    pages = _page_count(version, stores, page_counts)
    if pages is not None and item.page > pages:
        report.errors.append(
            f"{where}: page {item.page} is past the last page {pages} of "
            f"'{item.id}'"
        )


def _check_builds_on(islands: Sequence[Island], report: Report) -> None:
    """Refuse a builds-on target that does not exist and any cycle."""
    by_code = {island.code: island for island in islands}
    for island in islands:
        for index, target in enumerate(island.builds_on):
            if target not in by_code:
                report.errors.append(
                    f"{island.folder}/{ISLAND_FILE}: builds-on[{index}]: "
                    f"island '{target}' does not exist; build on an "
                    "existing island or remove it."
                )
    done: set[str] = set()
    for code in sorted(by_code):
        stack: list[str] = []
        _find_cycle(code, by_code, stack, done, report)


def _find_cycle(
    code: str,
    by_code: dict[str, Island],
    stack: list[str],
    done: set[str],
    report: Report,
) -> None:
    if code in stack:
        loop = stack[stack.index(code) :]
        # Report each cycle once, at its smallest code.
        if code == min(loop):
            path = " -> ".join([*loop, code])
            report.errors.append(
                f"{by_code[code].folder}/{ISLAND_FILE}: builds-on: islands "
                f"build on each other in a cycle: {path}; remove one "
                "builds-on entry."
            )
        return
    if code in done or code not in by_code:
        return
    stack.append(code)
    for target in by_code[code].builds_on:
        _find_cycle(target, by_code, stack, done, report)
    stack.pop()
    done.add(code)


def _check_labels(
    where: str,
    cited: str,
    level: str,
    tlp: str,
    card: SourceCard,
    levels: Sequence[str],
    report: Report,
) -> None:
    """Refuse a note labeled lower than a source it cites."""
    if card.classification in levels and levels.index(
        card.classification
    ) > levels.index(level):
        report.errors.append(
            f"{where}: note level '{level}' is lower than "
            f"'{card.classification}' of '{cited}'; raise the note level"
        )
    if tlp_rank(card.tlp) > tlp_rank(tlp):
        report.errors.append(
            f"{where}: note TLP '{tlp}' is less restricted than "
            f"'{card.tlp}' of '{cited}'; restrict the note"
        )


def _page_count(
    version: Version,
    stores: Sequence[ContentStore],
    cache: dict[str, int | None],
) -> int | None:
    """Return the page count from extracted text, or None if unknown."""
    if version.id in cache:
        return cache[version.id]
    count = None
    for record in version.files:
        for store in stores:
            derived = store.get_derived(record.sha256, "text")
            if derived is not None:
                count = sum(
                    1 for f in derived.files if _PAGE_FILE.fullmatch(f.name)
                )
                break
        if count is not None:
            break
    cache[version.id] = count
    return count


def _check_files(
    cards: Sequence[SourceCard],
    stores: Sequence[ContentStore],
    mode: str,
    report: Report,
) -> None:
    target = report.errors if mode == "error" else report.warnings
    for card in cards:
        for version in card.versions:
            for record in version.files:
                if not any(store.has(record.sha256) for store in stores):
                    target.append(
                        f"sources/{card.short}.yaml: {version.id}: file "
                        f"'{record.sha256}' is in no store of this workspace"
                    )
