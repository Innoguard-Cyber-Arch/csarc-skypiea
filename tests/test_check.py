import io
import sys
from collections.abc import Callable
from pathlib import Path

import pytest
from conftest import FakeHttp, make_pages_pdf

from csarc_skypiea.cards import CardRepository, FileRecord, SourceCard, Version
from csarc_skypiea.cli import main
from csarc_skypiea.config import CONFIG_ENV
from csarc_skypiea.notes import Citation, parse_note
from csarc_skypiea.store import Classification, ContentStore, LocalBackend

Run = Callable[..., tuple[int, str, str]]
LEVELS = ("public", "personal", "private", "secret")
PDF = make_pages_pdf(["first page", "second page", "third page"])


@pytest.fixture
def notes(tmp_path: Path) -> Path:
    path = tmp_path / "notes-repo"
    path.mkdir()
    return path


@pytest.fixture
def store(isolated_home: Path) -> ContentStore:
    """The 'solo-local' store of the example configuration."""
    root = isolated_home / "stores" / "solo"
    return ContentStore(
        "solo-local", LocalBackend(root), Classification(LEVELS), "secret"
    )


@pytest.fixture
def cli(example_config: Path, notes: Path) -> Run:
    del example_config

    def run(*argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        status = main(
            ["--notes", str(notes), *argv],
            stdout=out,
            stderr=err,
            http=FakeHttp(),
        )
        return status, out.getvalue(), err.getvalue()

    return run


def make_card(
    short: str,
    *,
    title: str = "A Study of Example Systems",
    level: str = "personal",
    tlp: str = "TLP:GREEN",
    doi: str | None = None,
    digest: str | None = None,
) -> SourceCard:
    files = []
    if digest:
        files.append(
            FileRecord(
                digest,
                len(PDF),
                "application/pdf",
                "scan:x.pdf",
                "2026-12-07T00:00:00Z",
            )
        )
    return SourceCard(
        id=f"w:{short}",
        title=title,
        status="downloaded" if digest else "candidate",
        classification=level,
        tlp=tlp,
        added="2026-12-07",
        identifiers={"doi": doi or f"10.5555/{short}"},
        versions=[
            Version(
                f"v:{short}@published", "published", "published", files=files
            )
        ],
    )


def write_note(notes: Path, name: str, text: str) -> None:
    path = notes / "notes" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


LABELS = '---\nclassification: "personal"\ntlp: "TLP:GREEN"\n---\n'


@pytest.fixture
def clean(notes: Path, store: ContentStore) -> SourceCard:
    digest = store.put_bytes(PDF, level="personal").address
    card = make_card("alpha-2024", digest=digest)
    CardRepository(notes).save(card)
    write_note(
        notes,
        "alpha.md",
        LABELS
        + "Claim [@w:alpha-2024, p.2].\n"
        + "Range [see @v:alpha-2024@published, pp. 1-3; @w:alpha-2024].\n",
    )
    return card


# Citations.


def test_parse_note_citations() -> None:
    note, problems = parse_note(
        "notes/a.md",
        LABELS + "x [@w:a, p.12] y [@v:a@published, p. 3\u20135; @w:b]\n"
        "bad [@w:a, page 2]\n",
    )
    assert (note.classification, note.tlp) == ("personal", "TLP:GREEN")
    assert note.citations == [
        Citation("w:a", 5, 12, 12),
        Citation("v:a@published", 5, 3, 5),
        Citation("w:b", 5),
    ]
    assert problems == [
        "notes/a.md:6: citation '@w:a, page 2' is not '@<id>' or "
        "'@<id>, p.<page>'"
    ]


def test_note_without_front_matter_is_unlabeled() -> None:
    note, problems = parse_note("notes/a.md", "[@w:a]\n")
    assert (note.classification, note.tlp, problems) == (None, None, [])
    assert note.citations == [Citation("w:a", 1)]


# AC1: a clean repository passes; every problem is listed at once.


@pytest.mark.usefixtures("clean")
def test_clean_repository_passes(cli: Run) -> None:
    status, out, err = cli("check")
    assert status == 0, err
    assert out.splitlines() == [
        "workspace: solo",
        "OK: Checked 1 source card and 1 note.",
    ]


@pytest.mark.usefixtures("clean")
def test_check_summary_uses_plurals(cli: Run, notes: Path) -> None:
    CardRepository(notes).save(make_card("beta-2024", title="Beta"))
    write_note(notes, "beta.md", LABELS + "No citations.\n")
    status, out, err = cli("check")
    assert status == 0, err
    assert out.splitlines()[-1] == "OK: Checked 2 source cards and 2 notes."
    for path in (notes / "sources").glob("*.yaml"):
        path.unlink()
    for path in (notes / "notes").glob("*.md"):
        path.unlink()
    status, out, err = cli("check")
    assert status == 0, err
    assert out.splitlines()[-1] == "OK: Checked 0 source cards and 0 notes."


def test_every_problem_is_listed(
    cli: Run, notes: Path, store: ContentStore
) -> None:
    repository = CardRepository(notes)
    stored = store.put_bytes(PDF, level="public").address
    repository.save(make_card("alpha-2024", digest=stored))
    repository.save(
        make_card("beta-2024", title="Other", doi="10.5555/alpha-2024")
    )
    repository.save(
        make_card("gamma-2024", title="Third", digest="sha256:" + "0" * 64)
    )
    repository.save(make_card("delta-2024", title="Fourth", level="cosmic"))
    (notes / "sources" / "broken.yaml").write_text("schema: 1\nid: 3\n")
    write_note(
        notes,
        "bad.md",
        LABELS
        + "[@w:missing-2020] [@v:alpha-2024@arxiv-v1] [@w:Bad_ID]\n"
        + "[@v:alpha-2024@published, p.9]\n",
    )
    write_note(notes, "frontmatter.md", "---\n- not a mapping\n---\n")
    status, out, err = cli("check")
    assert status == 1
    assert out == "workspace: solo\n"
    report = [
        line for line in err.splitlines() if not line.startswith("WARNING")
    ]
    problems = [line.strip() for line in report if line.startswith("  ")]
    assert (
        report[0] == f"ERROR: Check failed: {len(problems)} problems found. "
        "Fix each listed problem."
    )
    expected = [
        "sources/broken.yaml: id: must be a non-empty string",
        "notes/frontmatter.md: front matter: must be a YAML mapping",
        "sources/beta-2024.yaml: identifiers: doi '10.5555/alpha-2024' is "
        "also on 'w:alpha-2024'",
        "sources/delta-2024.yaml: classification: 'cosmic' is not a level",
        "notes/bad.md:5: 'w:missing-2020' has no source card or version",
        "notes/bad.md:5: 'v:alpha-2024@arxiv-v1' has no source card",
        "notes/bad.md:5: 'w:Bad_ID' is not a work or version ID",
        f"sources/gamma-2024.yaml: v:gamma-2024@published: file "
        f"'sha256:{'0' * 64}' is in no store",
    ]
    for fragment in expected:
        assert any(fragment in p for p in problems), fragment


# AC2: labels.


@pytest.mark.usefixtures("clean")
def test_note_lower_than_source_is_refused(cli: Run, notes: Path) -> None:
    write_note(
        notes,
        "leak.md",
        '---\nclassification: "public"\ntlp: "TLP:CLEAR"\n---\n'
        "[@w:alpha-2024]\n",
    )
    status, _, err = cli("check")
    assert status == 1
    assert (
        "notes/leak.md:5: note level 'public' is lower than 'personal' of "
        "'w:alpha-2024'; raise the note level" in err
    )
    assert (
        "notes/leak.md:5: note TLP 'TLP:CLEAR' is less restricted than "
        "'TLP:GREEN'" in err
    )


def test_unlabeled_note_counts_as_highest_and_red(
    cli: Run, notes: Path, store: ContentStore
) -> None:
    digest = store.put_bytes(PDF, level="secret").address
    secret = make_card("top-2024", level="secret", tlp="TLP:RED", digest=digest)
    CardRepository(notes).save(secret)
    write_note(notes, "unlabeled.md", "[@w:top-2024, p.1]\n")
    assert cli("check")[0] == 0
    write_note(notes, "labeled.md", LABELS + "[@w:top-2024]\n")
    status, _, err = cli("check")
    assert status == 1
    assert (
        "notes/labeled.md:5: note level 'personal' is lower than 'secret'"
        in err
    )
    assert "notes/unlabeled.md" not in err


# AC3: possible duplicates.


@pytest.mark.usefixtures("clean")
def test_similar_titles_are_listed_not_merged(cli: Run, notes: Path) -> None:
    twin = make_card("alpha-2024-2", title="A Study of Example System")
    CardRepository(notes).save(twin)
    status, _, err = cli("check")
    assert status == 0
    assert (
        "WARNING: 'w:alpha-2024' and 'w:alpha-2024-2' may be the same work: "
        "the titles are similar and no identifier is shared." in err
    )
    assert len(CardRepository(notes).load_all()) == 2


# Store modes for CI.


@pytest.mark.usefixtures("clean")
@pytest.mark.parametrize(
    ("mode", "status", "warned"), [("warn", 0, True), ("skip", 0, False)]
)
def test_store_check_modes(
    cli: Run, notes: Path, mode: str, status: int, warned: bool
) -> None:
    CardRepository(notes).save(
        make_card("ghost-2024", title="Ghost", digest="sha256:" + "1" * 64)
    )
    assert cli("check")[0] == 1
    result, _, err = cli("check", "--store-check", mode)
    assert result == status
    assert ("is in no store" in err) is warned


# Check in CI without a configuration file.


def run_without_config(notes: Path, *argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    status = main(
        ["--notes", str(notes), *argv], stdout=out, stderr=err, http=FakeHttp()
    )
    return status, out.getvalue(), err.getvalue()


SKIP_WITH_LEVELS = ("--store-check", "skip", "--levels", ",".join(LEVELS))


@pytest.mark.usefixtures("clean")
def test_check_runs_without_config(
    notes: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(CONFIG_ENV, str(tmp_path / "absent.toml"))
    status, out, err = run_without_config(notes, "check", *SKIP_WITH_LEVELS)
    assert status == 0, err
    lines = out.splitlines()
    assert lines[0] == "workspace: -"
    assert lines[1].startswith("OK: Checked 1 source")
    status, out, err = run_without_config(
        notes, "--workspace", "solo", "check", *SKIP_WITH_LEVELS
    )
    assert status == 0, err
    assert out.splitlines()[0] == "workspace: solo"


@pytest.mark.usefixtures("clean")
def test_check_uses_the_given_levels(notes: Path) -> None:
    status, _, err = run_without_config(
        notes, "check", "--store-check", "skip", "--levels", "public,private"
    )
    assert status == 1
    assert (
        "sources/alpha-2024.yaml: classification: 'personal' is not a level "
        "of this workspace" in err
    )


@pytest.mark.parametrize("mode", ["error", "warn"])
def test_levels_needs_store_check_skip(notes: Path, mode: str) -> None:
    status, out, err = run_without_config(
        notes, "check", "--store-check", mode, "--levels", "public"
    )
    assert status == 1
    assert out == "workspace: -\n"
    assert err.startswith("ERROR: Option '--levels' needs '--store-check skip'")


@pytest.mark.parametrize(
    "levels",
    [
        "public,keychain:item",
        "public,env:TOKEN",
        "public,store=solo",
        "~/stores",
        "public,,secret",
        "public,public",
        "",
    ],
)
def test_levels_accepts_only_level_names(
    notes: Path, levels: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as caught:
        run_without_config(
            notes, "check", "--store-check", "skip", "--levels", levels
        )
    assert caught.value.code == 2
    assert "argument --levels:" in capsys.readouterr().err


# AC4: inventory.


@pytest.mark.usefixtures("clean")
def test_inventory(cli: Run, notes: Path) -> None:
    CardRepository(notes).save(
        make_card("ghost-2024", title="Ghost", digest="sha256:" + "1" * 64)
    )
    CardRepository(notes).save(make_card("open-2024", title="Open"))
    status, out, _ = cli("inventory")
    assert status == 0
    assert out.splitlines() == [
        "workspace: solo",
        "w:alpha-2024  downloaded  personal  versions 1  files 1/1 in store",
        "w:ghost-2024  downloaded  personal  versions 1  files 0/1 in store",
        "w:open-2024  candidate  personal  versions 1  files 0/0 in store",
    ]
    status, out, _ = cli("inventory", "--skip-store")
    assert (
        "w:ghost-2024  downloaded  personal  versions 1  files 1 not checked"
        in out
    )


def test_inventory_empty(cli: Run) -> None:
    assert cli("inventory")[1].endswith("NOTICE: No source cards found.\n")


# AC5: extract.


def test_extract_keeps_pages_and_tool(
    cli: Run, clean: SourceCard, isolated_home: Path
) -> None:
    import pypdf

    digest = clean.versions[0].files[0].sha256
    status, out, err = cli("extract")
    assert status == 0, err
    assert (
        f"OK: Extracted 3 pages of '{digest}' for 'v:alpha-2024@published'."
        in out
    )
    folder = (
        isolated_home
        / "stores"
        / "solo"
        / "derived"
        / digest.removeprefix("sha256:")
        / "text"
    )
    assert sorted(p.name for p in folder.iterdir()) == [
        "page-0001.txt",
        "page-0002.txt",
        "page-0003.txt",
        "provenance.json",
    ]
    assert (folder / "page-0002.txt").read_text() == "second page"
    provenance = (folder / "provenance.json").read_text()
    assert '"name": "pypdf"' in provenance
    assert f'"version": "{pypdf.__version__}"' in provenance
    status, out, _ = cli("extract", "w:alpha-2024")
    assert status == 0
    assert "already exists (3 pages)" in out


def test_check_finds_page_past_the_end(
    cli: Run, clean: SourceCard, notes: Path
) -> None:
    del clean
    cli("extract")
    write_note(notes, "pages.md", LABELS + "[@v:alpha-2024@published, p. 4]\n")
    status, _, err = cli("check")
    assert status == 1
    assert "notes/pages.md:5: page 4 is past the last page 3" in err


@pytest.mark.usefixtures("clean")
def test_extract_without_pdf_extra(
    cli: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(sys.modules, "pypdf", None)
    status, _, err = cli("extract")
    assert status == 1
    assert "the 'pdf' extra is not installed" in err


def test_extract_unknown_card(cli: Run) -> None:
    status, _, err = cli("extract", "w:none")
    assert status == 1
    assert "were not found" in err


def test_extract_nothing(cli: Run) -> None:
    assert cli("extract")[1].endswith("NOTICE: No stored files to extract.\n")


def test_extract_missing_blob(cli: Run, notes: Path) -> None:
    CardRepository(notes).save(
        make_card("ghost-2024", digest="sha256:" + "1" * 64)
    )
    status, _, err = cli("extract")
    assert status == 1
    assert "no primary store has it" in err
