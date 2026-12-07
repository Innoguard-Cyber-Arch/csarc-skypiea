"""Metadata sources: arXiv and OpenAlex.

Each source turns an API response into a :class:`Record`. Records from
several sources merge into one work before a card is written.
"""

from dataclasses import dataclass, field


class SourceError(Exception):
    """A metadata source returned an unusable response."""


@dataclass
class VersionRecord:
    """One version that a source reports."""

    type: str
    label: str
    identifiers: dict[str, str] = field(default_factory=dict)
    pdf_url: str | None = None


@dataclass
class Record:
    """The bibliographic data of one work from one or more sources."""

    title: str
    authors: list[str] = field(default_factory=list)
    year: int | None = None
    identifiers: dict[str, str] = field(default_factory=dict)
    versions: list[VersionRecord] = field(default_factory=list)

    def merge(self, other: Record) -> None:
        """Add what ``other`` knows and this record does not."""
        self.title = self.title or other.title
        self.authors = self.authors or other.authors
        self.year = self.year or other.year
        for key, value in other.identifiers.items():
            self.identifiers.setdefault(key, value)
        labels = {v.label for v in self.versions}
        for version in other.versions:
            if version.label not in labels:
                self.versions.append(version)
                labels.add(version.label)
