"""Tests for routing files to the stores that accept their level (Issue #216).

The workspace has levels public < personal < private and these stores:

- ``vault`` accepts up to private, ``mid`` up to personal, ``low`` up to
  public; all three are primary and local.
- ``shelf`` accepts up to private but is not primary, so it is only read.

Every file here is made up.
"""

import hashlib
import io
from collections.abc import Callable
from pathlib import Path

import pytest
import yaml
from conftest import ARXIV_PDF, FakeHttp, make_pdf

from csarc_skypiea.cards import CardRepository
from csarc_skypiea.cli import main
from csarc_skypiea.config import load_config
from csarc_skypiea.gui.data import GuiData
from csarc_skypiea.gui.files import sync, take_in
from csarc_skypiea.gui.write import WriteError

LEVELS = ["public", "personal", "private"]
LIMITS = {"vault": "private", "mid": "personal", "low": "public"}
PDF = make_pdf("Routing paper", info_title="A Routing Paper")
SHORT = "greshake-2023-not-what-youve-signed"
Run = Callable[..., tuple[int, str, str]]


def digest(data: bytes) -> str:
    """Return the bare sha256 of ``data``."""
    return hashlib.sha256(data).hexdigest()


def store_block(name: str, folder: Path, limit: str, primary: bool) -> str:
    """Return the TOML of one local store."""
    return (
        f'[stores.{name}]\nkind = "local"\npath = "{folder}"\n'
        f'max_level = "{limit}"\nprimary = {str(primary).lower()}\n\n'
    )


class Lab:
    """A config, three primary stores, a shelf, and an empty notes folder."""

    def __init__(
        self, tmp_path: Path, *, extra: str = "", extra_names: str = ""
    ) -> None:
        self.tmp = tmp_path
        self.folders = {n: tmp_path / f"store-{n}" for n in (*LIMITS, "shelf")}
        for folder in self.folders.values():
            folder.mkdir()
        self.notes = tmp_path / "notes"
        (self.notes / "sources").mkdir(parents=True)
        text = (
            'default_workspace = "w"\n\n[workspaces.w]\n'
            f"classification = {LEVELS!r}\n"
            'notes = ["git@example.invalid:o/n.git"]\n'
            f'stores = ["vault", "mid", "low", "shelf"{extra_names}]\n\n'
        ).replace("'", '"')
        for name, limit in LIMITS.items():
            text += store_block(name, self.folders[name], limit, True)
        text += store_block("shelf", self.folders["shelf"], "private", False)
        text += extra
        self.config = tmp_path / "config.toml"
        self.config.write_text(text, encoding="utf-8")

    def run(
        self, *argv: str, http: FakeHttp | None = None
    ) -> tuple[int, str, str]:
        """Run the command line; return status, standard out and error."""
        out, err = io.StringIO(), io.StringIO()
        status = main(
            ["--config", str(self.config), "--notes", str(self.notes), *argv],
            stdout=out,
            stderr=err,
            http=http,
        )
        return status, out.getvalue(), err.getvalue()

    def holds(self, name: str, data: bytes) -> bool:
        """Return whether the store folder ``name`` has a blob of ``data``."""
        key = digest(data)
        blob = self.folders[name] / "blobs" / "sha256" / key[:2] / key
        return blob.is_file()

    def holders(self, data: bytes) -> set[str]:
        """Return the names of the stores that hold ``data``."""
        return {n for n in self.folders if self.holds(n, data)}

    def gui(self) -> GuiData:
        """Return the GUI data over the same config."""
        loaded = load_config(self.config)
        return GuiData(
            loaded, loaded.select_workspace(None), self.notes, lambda _: None
        )


@pytest.fixture
def lab(tmp_path: Path) -> Lab:
    return Lab(tmp_path)


def accepting(level: str) -> set[str]:
    """Return the primary stores whose limit is at or above ``level``."""
    return {
        n for n, m in LIMITS.items() if LEVELS.index(level) <= LEVELS.index(m)
    }


# store put.


@pytest.mark.parametrize("level", LEVELS)
def test_put_writes_only_to_accepting_stores(lab: Lab, level: str) -> None:
    source = lab.tmp / "paper.pdf"
    source.write_bytes(PDF)
    status, out, err = lab.run("store", "put", str(source), "--level", level)
    assert status == 0, err
    assert lab.holders(PDF) == accepting(level)
    assert {n for n in accepting(level) if f"in '{n}'" in out} == accepting(
        level
    )


def test_high_level_goes_only_to_the_accepting_store(lab: Lab) -> None:
    source = lab.tmp / "paper.pdf"
    source.write_bytes(PDF)
    assert lab.run("store", "put", str(source), "--level", "private")[0] == 0
    assert lab.holders(PDF) == {"vault"}


def test_low_level_goes_to_every_primary_store(lab: Lab) -> None:
    source = lab.tmp / "paper.pdf"
    source.write_bytes(PDF)
    assert lab.run("store", "put", str(source), "--level", "public")[0] == 0
    assert lab.holders(PDF) == {"vault", "mid", "low"}


def test_unlabeled_file_counts_as_the_highest_level(lab: Lab) -> None:
    source = lab.tmp / "paper.pdf"
    source.write_bytes(PDF)
    assert lab.run("store", "put", str(source))[0] == 0
    assert lab.holders(PDF) == {"vault"}


def test_a_level_no_store_accepts_is_refused_with_every_limit(
    tmp_path: Path,
) -> None:
    lab = Lab(tmp_path)
    text = lab.config.read_text(encoding="utf-8").replace(
        'max_level = "private"\nprimary = true',
        'max_level = "personal"\nprimary = true',
    )
    lab.config.write_text(text, encoding="utf-8")
    source = tmp_path / "paper.pdf"
    source.write_bytes(PDF)
    status, _, err = lab.run("store", "put", str(source), "--level", "private")
    assert status == 1
    for name, limit in (
        ("vault", "personal"),
        ("mid", "personal"),
        ("low", "public"),
    ):
        assert f"'{name}' (up to '{limit}')" in err
    assert "'shelf'" not in err
    assert lab.holders(PDF) == set()


def test_an_unopenable_store_that_accepts_the_level_fails_the_write(
    tmp_path: Path,
) -> None:
    block = (
        '[stores.cloud]\nkind = "s3"\nendpoint = "https://s3.example.invalid"\n'
        'bucket = "example-bucket"\ncredentials = "env:ROUTING_TEST_NO_SUCH"\n'
        'max_level = "private"\nprimary = true\n\n'
    )
    lab = Lab(tmp_path, extra=block, extra_names=', "cloud"')
    source = tmp_path / "paper.pdf"
    source.write_bytes(PDF)
    status, _, err = lab.run("store", "put", str(source), "--level", "private")
    assert status == 1
    assert "'cloud'" in err
    assert lab.holders(PDF) == set()


def test_an_unopenable_store_that_refuses_the_level_does_not_block(
    tmp_path: Path,
) -> None:
    block = (
        '[stores.cloud]\nkind = "s3"\nendpoint = "https://s3.example.invalid"\n'
        'bucket = "example-bucket"\ncredentials = "env:ROUTING_TEST_NO_SUCH"\n'
        'max_level = "public"\nprimary = true\n\n'
    )
    lab = Lab(tmp_path, extra=block, extra_names=', "cloud"')
    source = tmp_path / "paper.pdf"
    source.write_bytes(PDF)
    status, _, err = lab.run("store", "put", str(source), "--level", "private")
    assert status == 0, err
    assert lab.holders(PDF) == {"vault"}


# fetch, scan, restore.


def intake(lab: Lab, http: FakeHttp, level: str) -> None:
    status, _, err = lab.run(
        "intake", "2302.12173", "--level", level, http=http
    )
    assert status == 0, err


@pytest.mark.parametrize("level", LEVELS)
def test_fetch_writes_only_to_accepting_stores(
    lab: Lab, fake_http: FakeHttp, level: str
) -> None:
    intake(lab, fake_http, level)
    status, _, err = lab.run("fetch", http=fake_http)
    assert status == 0, err
    pdf = make_pdf("Not what you have signed up for")
    assert lab.holders(pdf) == accepting(level)


@pytest.mark.parametrize("level", LEVELS)
def test_scan_writes_only_to_accepting_stores(
    lab: Lab, fake_http: FakeHttp, level: str
) -> None:
    intake(lab, fake_http, level)
    fake_http.routes[ARXIV_PDF] = 404
    lab.run("fetch", http=fake_http)
    drop = lab.tmp / "drop"
    drop.mkdir()
    data = make_pdf("Scanned copy")
    (drop / f"{SHORT}@arxiv-v2.pdf").write_bytes(data)
    status, _, err = lab.run("scan", str(drop), http=fake_http)
    assert status == 0, err
    assert lab.holders(data) == accepting(level)


def test_fetch_with_a_level_no_store_accepts_changes_nothing(
    tmp_path: Path, fake_http: FakeHttp
) -> None:
    lab = Lab(tmp_path)
    text = lab.config.read_text(encoding="utf-8").replace(
        'max_level = "private"\nprimary = true',
        'max_level = "personal"\nprimary = true',
    )
    lab.config.write_text(text, encoding="utf-8")
    intake(lab, fake_http, "private")
    status, _, err = lab.run("fetch", http=fake_http)
    assert status == 1
    assert "accepts level 'private'" in err
    assert lab.holders(make_pdf("Not what you have signed up for")) == set()
    card = yaml.safe_load((lab.notes / "sources" / f"{SHORT}.yaml").read_text())
    assert card["status"] == "candidate"


def test_backfill_never_puts_a_high_level_into_a_low_limit_store(
    lab: Lab, fake_http: FakeHttp
) -> None:
    intake(lab, fake_http, "private")
    assert lab.run("fetch", http=fake_http)[0] == 0
    pdf = make_pdf("Not what you have signed up for")
    assert lab.holders(pdf) == {"vault"}
    # The file is missing from 'mid' and 'low', but they refuse the level,
    # so it is not missing there: nothing is restored.
    status, out, err = lab.run("fetch", "--missing", http=fake_http)
    assert status == 0, err
    assert lab.holders(pdf) == {"vault"}
    assert "Restored" not in out


def test_backfill_fills_an_accepting_store_and_skips_the_others(
    lab: Lab, fake_http: FakeHttp
) -> None:
    intake(lab, fake_http, "personal")
    assert lab.run("fetch", http=fake_http)[0] == 0
    pdf = make_pdf("Not what you have signed up for")
    key = digest(pdf)
    (lab.folders["mid"] / "blobs" / "sha256" / key[:2] / key).unlink()
    status, _, err = lab.run("fetch", "--missing", http=fake_http)
    assert status == 0, err
    assert lab.holders(pdf) == {"vault", "mid"}


# GUI take-in and sync.


def test_take_in_writes_only_to_accepting_stores(lab: Lab) -> None:
    (lab.folders["vault"] / "x.pdf").write_bytes(PDF)
    data = lab.gui()
    take_in(
        data,
        {
            "sha256": digest(PDF),
            "title": "A Routing Paper",
            "level": "personal",
        },
    )
    assert lab.holders(PDF) == {"vault", "mid"}
    assert CardRepository(lab.notes).load_all()[0].classification == "personal"


def test_take_in_of_the_highest_level_stays_in_the_accepting_store(
    lab: Lab,
) -> None:
    (lab.folders["vault"] / "x.pdf").write_bytes(PDF)
    take_in(
        lab.gui(),
        {"sha256": digest(PDF), "title": "A Routing Paper", "level": "private"},
    )
    assert lab.holders(PDF) == {"vault"}


def test_take_in_with_an_unopenable_accepting_store_names_it(
    tmp_path: Path,
) -> None:
    block = (
        '[stores.cloud]\nkind = "s3"\nendpoint = "https://s3.example.invalid"\n'
        'bucket = "example-bucket"\ncredentials = "env:ROUTING_TEST_NO_SUCH"\n'
        'max_level = "private"\nprimary = true\n\n'
    )
    lab = Lab(tmp_path, extra=block, extra_names=', "cloud"')
    (lab.folders["vault"] / "x.pdf").write_bytes(PDF)
    with pytest.raises(WriteError, match="cloud"):
        take_in(
            lab.gui(),
            {"sha256": digest(PDF), "title": "A Paper", "level": "private"},
        )
    # Nothing was written: the dropped file is not a blob, and no card exists.
    assert lab.holders(PDF) == set()
    assert not list((lab.notes / "sources").glob("*.yaml"))


def test_sync_never_puts_a_high_level_into_a_low_limit_store(lab: Lab) -> None:
    (lab.folders["vault"] / "x.pdf").write_bytes(PDF)
    data = lab.gui()
    take_in(
        data,
        {"sha256": digest(PDF), "title": "A Routing Paper", "level": "private"},
    )
    with pytest.raises(WriteError, match="already in every"):
        sync(lab.gui(), {"sha256": digest(PDF)})
    assert lab.holders(PDF) == {"vault"}


# The invariant, over every write path and level.


def put_path(lab: Lab, level: str, http: FakeHttp) -> bytes:
    source = lab.tmp / "paper.pdf"
    source.write_bytes(PDF)
    assert lab.run("store", "put", str(source), "--level", level)[0] == 0
    return PDF


def fetch_path(lab: Lab, level: str, http: FakeHttp) -> bytes:
    intake(lab, http, level)
    assert lab.run("fetch", http=http)[0] == 0
    return make_pdf("Not what you have signed up for")


def gui_path(lab: Lab, level: str, http: FakeHttp) -> bytes:
    (lab.folders["vault"] / "x.pdf").write_bytes(PDF)
    take_in(
        lab.gui(),
        {"sha256": digest(PDF), "title": "A Routing Paper", "level": level},
    )
    return PDF


PATHS: dict[str, Callable[[Lab, str, FakeHttp], bytes]] = {
    "put": put_path,
    "fetch": fetch_path,
    "take-in": gui_path,
}


@pytest.mark.parametrize("path", sorted(PATHS))
@pytest.mark.parametrize("level", LEVELS)
def test_a_store_never_receives_a_level_above_its_limit(
    lab: Lab, fake_http: FakeHttp, path: str, level: str
) -> None:
    data = PATHS[path](lab, level, fake_http)
    rank = LEVELS.index(level)
    for name in lab.holders(data):
        if name == "shelf":
            pytest.fail("a store that is not primary received a write")
        assert rank <= LEVELS.index(LIMITS[name]), (path, level, name)
    assert lab.holders(data) == accepting(level)


def test_the_stores_differ_so_the_invariant_test_has_teeth() -> None:
    assert accepting("private") == {"vault"}
    assert accepting("public") == {"vault", "mid", "low"}
