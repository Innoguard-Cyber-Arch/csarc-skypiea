"""Decide what may go to the public tier, and why.

The rules are those of decision 3 of the hosted-service-and-public-demo ADR.
Everything is denied unless a rule lets it through; each decision carries
its reasons. The functions read the notes repository and write nothing.

* A card is allowed only with the classification ``public``, the label
  ``TLP:CLEAR``, and no version with ``distribution: none``.
* The original file of a version is allowed only when its card is allowed,
  its ``distribution`` is ``open-license`` or ``capture-public``, and its
  ``distribution_basis`` is complete.
* A note is allowed only with ``classification: public``, ``tlp: TLP:CLEAR``,
  citations that all resolve, and no cited version with ``distribution:
  none``.
* An island is allowed only when it sets ``public: true``, every note it
  lists and every card it cites is allowed, and every island it builds on
  is allowed. One failure rejects the whole island.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from csarc_skypiea.cards import (
    DEFAULT_DISTRIBUTION,
    CardRepository,
    SourceCard,
    Version,
)
from csarc_skypiea.islands import (
    Island,
    IslandRepository,
    cited_work,
    island_notes,
    resolve_conclusion,
)
from csarc_skypiea.notes import Note, load_notes

PUBLIC_CLASSIFICATION = "public"
PUBLIC_TLP = "TLP:CLEAR"
# The values of ``distribution`` that let the original file go public.
ORIGINAL_ALLOWED = ("open-license", "capture-public")
HIDDEN = "none"
KIND_ORDER = ("card", "original", "note", "island", "invalid")


@dataclass(frozen=True)
class Decision:
    """The outcome for one item.

    Attributes:
        kind: ``card``, ``original``, ``note``, ``island`` or ``invalid``.
        id: The work ID, version ID, note path, island code, or the file of
            an item that could not be read.
        allowed: Whether the item may go to the public tier.
        reasons: Why. An allowed item lists what it satisfied; a rejected
            item lists every rule it broke.
    """

    kind: str
    id: str
    allowed: bool
    reasons: list[str]


@dataclass(frozen=True)
class FilterResult:
    """Every decision, split in two lists and sorted by kind and ID."""

    allowed: list[Decision] = field(default_factory=list)
    rejected: list[Decision] = field(default_factory=list)


def public_filter(root: Path) -> FilterResult:
    """Read the notes repository at ``root`` and filter its content."""
    cards, card_problems = CardRepository(root).load_valid()
    notes, note_problems = load_notes(root)
    islands, island_problems = IslandRepository(root).load_valid()
    return filter_content(
        cards,
        notes,
        islands,
        card_problems=card_problems,
        note_problems=note_problems,
        island_problems=island_problems,
    )


def filter_content(
    cards: Sequence[SourceCard],
    notes: Sequence[Note],
    islands: Sequence[Island],
    *,
    card_problems: Sequence[str] = (),
    note_problems: Sequence[str] = (),
    island_problems: Sequence[str] = (),
) -> FilterResult:
    """Return the allowed and rejected items.

    A problem found while reading cards or islands rejects the file it
    names. A problem in a note rejects that note, because its citations may
    be incomplete.
    """
    by_work = {card.id: card for card in cards}
    card_decisions = {card.id: _card(card) for card in cards}
    decisions = list(card_decisions.values())
    for card in cards:
        decisions.extend(_originals(card, card_decisions[card.id].allowed))
    note_decisions = {
        note.path: _note(note, by_work, _problems_of(note.path, note_problems))
        for note in notes
    }
    decisions.extend(note_decisions.values())
    decisions.extend(_islands(islands, notes, note_decisions, card_decisions))
    for problems in (card_problems, island_problems):
        decisions.extend(_invalid(problems))
    return _split(decisions)


def _split(decisions: Iterable[Decision]) -> FilterResult:
    ordered = sorted(
        decisions, key=lambda d: (KIND_ORDER.index(d.kind), d.id, d.allowed)
    )
    return FilterResult(
        [d for d in ordered if d.allowed], [d for d in ordered if not d.allowed]
    )


def _decision(kind: str, item: str, ok: list[str], bad: list[str]) -> Decision:
    if bad:
        return Decision(kind, item, False, bad)
    return Decision(kind, item, True, ok)


def _problems_of(path: str, problems: Sequence[str]) -> list[str]:
    return [p for p in problems if p.startswith(f"{path}:")]


def _invalid(problems: Sequence[str]) -> list[Decision]:
    found: dict[str, list[str]] = {}
    for problem in problems:
        name, _, rest = problem.partition(": ")
        found.setdefault(name, []).append(f"not valid, so not read: {rest}")
    return [Decision("invalid", n, False, r) for n, r in sorted(found.items())]


# Cards.


def _card(card: SourceCard) -> Decision:
    bad: list[str] = []
    if card.classification != PUBLIC_CLASSIFICATION:
        shown = card.classification or "(none)"
        bad.append(
            f"classification is '{shown}'; the public tier needs "
            f"'{PUBLIC_CLASSIFICATION}'"
        )
    if card.tlp != PUBLIC_TLP:
        shown = card.tlp or "(none)"
        bad.append(f"tlp is '{shown}'; the public tier needs '{PUBLIC_TLP}'")
    bad.extend(
        f"version '{v.label}' has distribution '{HIDDEN}'"
        for v in card.versions
        if v.effective_distribution == HIDDEN
    )
    return _decision(
        "card",
        card.id,
        [
            f"classification '{PUBLIC_CLASSIFICATION}', tlp '{PUBLIC_TLP}', "
            f"and no version with distribution '{HIDDEN}'"
        ],
        bad,
    )


def _originals(card: SourceCard, card_allowed: bool) -> list[Decision]:
    return [_original(v, card_allowed) for v in card.versions]


def _original(version: Version, card_allowed: bool) -> Decision:
    bad: list[str] = []
    value = version.effective_distribution
    if not card_allowed:
        bad.append("the card is rejected")
    if value not in ORIGINAL_ALLOWED:
        shown = (
            value
            if version.distribution
            else f"{DEFAULT_DISTRIBUTION} (default)"
        )
        bad.append(
            f"distribution is '{shown}'; the original needs "
            f"'{ORIGINAL_ALLOWED[0]}' or '{ORIGINAL_ALLOWED[1]}'"
        )
    else:
        basis = version.distribution_basis
        missing = [] if basis is None else basis.missing(value)
        if basis is None or missing:
            keys = ", ".join(
                missing or ["license", "url", "date", "decided_by"]
            )
            bad.append(f"distribution_basis is incomplete; it lacks {keys}")
    return _decision(
        "original",
        version.id,
        [f"distribution '{value}' with a complete distribution_basis"],
        bad,
    )


# Notes.


def _note(
    note: Note, by_work: dict[str, SourceCard], problems: list[str]
) -> Decision:
    bad: list[str] = []
    if note.classification != PUBLIC_CLASSIFICATION:
        shown = note.classification or "(none)"
        bad.append(
            f"classification is '{shown}'; the public tier needs "
            f"'{PUBLIC_CLASSIFICATION}'"
        )
    if note.tlp != PUBLIC_TLP:
        shown = note.tlp or "(none)"
        bad.append(f"tlp is '{shown}'; the public tier needs '{PUBLIC_TLP}'")
    bad.extend(f"has a problem: {p.partition(': ')[2]}" for p in problems)
    for cited in sorted({c.id for c in note.citations}):
        bad.extend(_citation(cited, by_work))
    return _decision(
        "note",
        note.path,
        [
            f"classification '{PUBLIC_CLASSIFICATION}', tlp '{PUBLIC_TLP}', "
            f"and no cited version with distribution '{HIDDEN}'"
        ],
        bad,
    )


def _citation(cited: str, by_work: dict[str, SourceCard]) -> list[str]:
    card = by_work.get(cited_work(cited))
    if card is None:
        return [f"cites '{cited}', which has no readable source card"]
    if cited.startswith("v:"):
        version = next((v for v in card.versions if v.id == cited), None)
        if version is None:
            return [f"cites '{cited}', which is not a version of its card"]
        versions = [version]
    else:
        versions = card.versions
    return [
        f"cites version '{v.id}' with distribution '{HIDDEN}'"
        for v in versions
        if v.effective_distribution == HIDDEN
    ]


# Islands.


def _islands(
    islands: Sequence[Island],
    notes: Sequence[Note],
    note_decisions: dict[str, Decision],
    card_decisions: dict[str, Decision],
) -> list[Decision]:
    note_paths = {n.path for n in notes}
    own = {
        i.code: _island(i, notes, note_paths, note_decisions, card_decisions)
        for i in islands
    }
    by_code = {i.code: i for i in islands}
    # An island that builds on a rejected or unknown island is rejected too;
    # repeat until nothing changes, so a chain of islands settles.
    changed = True
    while changed:
        changed = False
        for code, island in by_code.items():
            if not own[code].allowed:
                continue
            bad = [
                f"builds on island '{older}', which is not allowed"
                for older in island.builds_on
                if older not in own or not own[older].allowed
            ]
            if bad:
                own[code] = Decision("island", code, False, bad)
                changed = True
    return list(own.values())


def _island(
    island: Island,
    notes: Sequence[Note],
    note_paths: set[str],
    note_decisions: dict[str, Decision],
    card_decisions: dict[str, Decision],
) -> Decision:
    bad: list[str] = []
    if not island.public:
        bad.append("the island is not marked public: true")
    listed = [n.path for n in island_notes(island, notes)]
    listed += [p for p in island.notes if p not in note_paths]
    conclusion = resolve_conclusion(island, note_paths)
    if island.conclusion is not None:
        if conclusion is None:
            bad.append(f"conclusion '{island.conclusion}' is not a note")
        else:
            listed.append(conclusion[0])
    for path in sorted(set(listed)):
        decision = note_decisions.get(path)
        if decision is None:
            bad.append(f"lists note '{path}', which does not exist")
        elif not decision.allowed:
            bad.append(f"its note '{path}' is rejected")
    for work in _cited_works(island):
        decision = card_decisions.get(work)
        if decision is None:
            bad.append(f"cites card '{work}', which has no readable card")
        elif not decision.allowed:
            bad.append(f"cites card '{work}', which is rejected")
    return _decision(
        "island",
        island.code,
        [
            "marked public: true; every note and card it uses is allowed "
            "and no card it cites has distribution 'none'"
        ],
        bad,
    )


def _cited_works(island: Island) -> list[str]:
    ids = [s.id for s in island.sources]
    ids += [e.id for c in island.claims for e in c.evidence]
    for revision in island.revisions:
        ids += [e.id for e in (*revision.added, *revision.removed)]
    return sorted({cited_work(i) for i in ids})
