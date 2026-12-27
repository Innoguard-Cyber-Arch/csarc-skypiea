"""Issue #74: ``--json`` for rag-manifest, store, intake, fetch, and scan.

Each command runs twice from the same starting state, once with
``--json`` and once without. The text output is rebuilt from the JSON
document, so the JSON holds what the text shows and the text is
unchanged.
"""

import hashlib
import io
import json
import re
import shutil
from collections.abc import Callable
from pathlib import Path

import pytest
from conftest import ACM_PDF, ARXIV_PDF, CLOSED_DOI, FakeHttp, make_pdf
from test_check import LABELS, write_note
from test_s3 import fake, s3_cli  # noqa: F401 (pytest fixtures)

from csarc_skypiea.cli import main
from csarc_skypiea.commands.base import JSON_SCHEMA, Context, json_document
from csarc_skypiea.commands.rag import write_manifest
from csarc_skypiea.commands.store import get_copies, verify
from csarc_skypiea.config import load_config
from csarc_skypiea.net import NetworkError

DATA = b"example source file\n"
DIGEST = hashlib.sha256(DATA).hexdigest()
ADDRESS = f"sha256:{DIGEST}"
SHORT = "greshake-2023-not-what-youve-signed"
WORK = f"w:{SHORT}"

Run = Callable[..., tuple[int, str, str]]


@pytest.fixture
def notes(tmp_path: Path) -> Path:
    path = tmp_path / "notes"
    path.mkdir()
    return path


@pytest.fixture
def source(tmp_path: Path) -> Path:
    path = tmp_path / "paper.pdf"
    path.write_bytes(DATA)
    return path


@pytest.fixture
def cli(notes: Path, fake_http: FakeHttp) -> Run:
    def run(*argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        status = main(
            ["--notes", str(notes), *argv],
            stdout=out,
            stderr=err,
            http=fake_http,
        )
        return status, out.getvalue(), err.getvalue()

    return run


def snapshot(paths: list[Path], into: Path) -> Callable[[], None]:
    """Copy ``paths`` now; the returned function puts the copies back."""
    copies = []
    for index, path in enumerate(paths):
        copy = into / f"snapshot-{index}"
        shutil.copytree(path, copy)
        copies.append((path, copy))

    def restore() -> None:
        for path, copy in copies:
            shutil.rmtree(path)
            shutil.copytree(copy, path)

    return restore


@pytest.fixture
def both(
    cli: Run,
    notes: Path,
    isolated_home: Path,
    tmp_path_factory: pytest.TempPathFactory,
) -> Callable[..., tuple[tuple[int, str, str], tuple[int, dict, str]]]:
    """Run a command as text and as JSON from the same starting state."""

    def run(*argv: str) -> tuple[tuple[int, str, str], tuple[int, dict, str]]:
        restore = snapshot(
            [notes, isolated_home], tmp_path_factory.mktemp("state")
        )
        text = cli(*argv)
        restore()
        status, out, err = cli(*argv, "--json")
        document = json.loads(out)
        assert out == (
            json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True)
            + "\n"
        )
        assert document["schema"] == JSON_SCHEMA == 1
        assert not out.startswith("workspace:")
        return text, (status, document, err)

    return run


def context(config: Path, notes: Path, workspace: str = "solo") -> Context:
    loaded = load_config(config)
    return Context(
        loaded,
        loaded.select_workspace(workspace),
        io.StringIO(),
        io.StringIO(),
        notes=notes,
    )


# rag-manifest.


@pytest.mark.usefixtures("example_config")
def test_rag_manifest_json(
    both: Callable, notes: Path, example_config: Path, tmp_path: Path
) -> None:
    write_note(notes, "a.md", LABELS + "Claim.\n")
    output = tmp_path / "manifest.json"
    (status, text, text_err), (json_status, document, err) = both(
        "rag-manifest", "--output", str(output)
    )
    assert (status, json_status, text_err, err) == (0, 0, "", "")
    assert document["written"] is True
    assert document["output"] == str(output)
    lines = [f"workspace: {document['workspace']}"]
    for entry in document["collections"]:
        assert set(entry) == {"name", "documents", "add", "update", "delete"}
        lines.append(
            f"OK: Knowledge base '{entry['name']}' has "
            f"{entry['documents']} documents: {entry['add']} to add, "
            f"{entry['update']} to update, {entry['delete']} to delete."
        )
    lines.append(f"OK: Wrote the RAG manifest to '{output}'.")
    assert text.splitlines() == lines
    data = write_manifest(context(example_config, notes), output, None)
    assert document == json_document("solo", data)


@pytest.mark.usefixtures("example_config")
def test_rag_manifest_json_without_rag_settings(
    both: Callable, tmp_path: Path
) -> None:
    output = tmp_path / "manifest.json"
    (_, text, _), (status, document, _) = both(
        "--workspace", "team", "rag-manifest", "--output", str(output)
    )
    assert status == 0
    assert (document["written"], document["output"]) == (False, None)
    assert document["collections"] == []
    assert "no manifest was written" in text
    assert not output.exists()


@pytest.mark.usefixtures("example_config")
def test_rag_manifest_json_error_keeps_the_status(
    cli: Run, tmp_path: Path
) -> None:
    previous = tmp_path / "previous.json"
    previous.write_text("not json", encoding="utf-8")
    argv = ("rag-manifest", "--output", str(tmp_path / "m.json"))
    text = cli(*argv, "--previous", str(previous))
    status, out, err = cli(*argv, "--previous", str(previous), "--json")
    assert (status, out) == (text[0], "") == (1, "")
    assert err == text[2]


# store put, verify, get, and range.


@pytest.mark.usefixtures("example_config")
def test_store_put_json(both: Callable, source: Path) -> None:
    (status, text, _), (json_status, document, _) = both(
        "store", "put", str(source), "--level", "public"
    )
    assert (status, json_status) == (0, 0)
    assert document["stored"] == [
        {"store": "solo-local", "address": ADDRESS, "created": True}
    ]
    assert text.splitlines()[1:] == [f"OK: Stored '{ADDRESS}' in 'solo-local'."]


@pytest.mark.usefixtures("example_config")
def test_store_put_json_existing_copy(
    both: Callable, cli: Run, source: Path
) -> None:
    cli("store", "put", str(source), "--level", "public")
    (_, text, _), (_, document, _) = both(
        "store", "put", str(source), "--level", "public"
    )
    assert document["stored"][0]["created"] is False
    assert text.splitlines()[1:] == [
        f"NOTICE: Store 'solo-local' already has '{ADDRESS}'; its copy is "
        "verified."
    ]


@pytest.mark.usefixtures("example_config")
def test_store_verify_json(
    both: Callable, cli: Run, source: Path, example_config: Path, notes: Path
) -> None:
    cli("store", "put", str(source), "--level", "public")
    (status, text, text_err), (json_status, document, err) = both(
        "store", "verify", DIGEST
    )
    assert (status, json_status) == (0, 0)
    # The unavailable S3 store stays a warning on standard error.
    assert err == text_err
    lines = [f"workspace: {document['workspace']}"]
    for check in document["stores"]:
        assert set(check) == {"store", "found", "size"}
        if check["found"]:
            lines.append(
                f"OK: Store '{check['store']}' has '{ADDRESS}' "
                f"({check['size']} bytes)."
            )
        else:
            lines.append(
                f"NOTICE: Store '{check['store']}' has no '{ADDRESS}'."
            )
    assert text.splitlines() == lines
    assert [c["found"] for c in document["stores"]] == [True, False]
    data = verify(context(example_config, notes), DIGEST)
    assert document == json_document("solo", data)


@pytest.mark.usefixtures("example_config")
def test_store_verify_missing_blob_prints_notices_then_fails(cli: Run) -> None:
    status, out, err = cli("store", "verify", DIGEST)
    assert status == 1
    assert out.splitlines()[1:] == [
        f"NOTICE: Store 'solo-local' has no '{ADDRESS}'.",
        f"NOTICE: Store 'solo-archive' has no '{ADDRESS}'.",
    ]
    assert "is missing" in err
    status, out, _ = cli("store", "verify", DIGEST, "--json")
    assert (status, out) == (1, "")


@pytest.mark.usefixtures("example_config")
def test_store_get_json(
    both: Callable, cli: Run, source: Path, example_config: Path, notes: Path
) -> None:
    cli("store", "put", str(source), "--level", "public")
    (status, text, _), (json_status, document, _) = both("store", "get", DIGEST)
    assert (status, json_status) == (0, 0)
    (copy,) = document["copies"]
    assert set(copy) == {"address", "store", "path"}
    assert (copy["address"], copy["store"]) == (ADDRESS, "solo-local")
    assert Path(copy["path"]).read_bytes() == DATA
    assert text.splitlines()[1:] == [
        f"OK: '{ADDRESS}' from 'solo-local' is at '{copy['path']}'."
    ]
    data = get_copies(context(example_config, notes), [DIGEST])
    assert document == json_document("solo", data)


@pytest.mark.usefixtures("example_config")
def test_store_range_json(
    both: Callable, cli: Run, source: Path, tmp_path: Path
) -> None:
    cli("store", "put", str(source), "--level", "public")
    part = tmp_path / "part.bin"
    (status, text, _), (json_status, document, _) = both(
        "store", "range", DIGEST, "--start", "8", "--length", "8",
        "--out", str(part),
    )  # fmt: skip
    assert (status, json_status) == (0, 0)
    assert set(document) - {"schema", "workspace"} == {
        "address", "store", "missing", "start", "length", "seconds", "out",
    }  # fmt: skip
    assert document["missing"] == []
    assert (document["start"], document["length"]) == (8, 8)
    assert document["out"] == str(part)
    assert part.read_bytes() == DATA[8:16]
    timing = re.compile(r"in \d+\.\d{3} s\.$")
    (line,) = text.splitlines()[1:]
    assert timing.sub("", line) == (
        f"OK: Read {document['length']} bytes at offset {document['start']} "
        f"of '{document['address']}' from '{document['store']}' "
    )


# store link, against a fake S3 store.


@pytest.mark.usefixtures("s3_cli")
def test_store_link_json(source: Path, isolated_home: Path) -> None:
    def run(*argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        status = main(list(argv), stdout=out, stderr=err, http=FakeHttp())
        return status, out.getvalue(), err.getvalue()

    run("store", "put", str(source), "--level", "public")
    argv = ("store", "link", DIGEST, "--expires", "300", "--to", "Reviewer A")
    status, text, text_err = run(*argv)
    json_status, out, err = run(*argv, "--json")
    assert (status, json_status) == (0, 0)
    document = json.loads(out)
    assert set(document) - {"schema", "workspace"} == {
        "address", "store", "url", "expires", "recipient", "log",
    }  # fmt: skip
    assert document["url"].startswith("https://s3.example.invalid/")
    assert (document["expires"], document["recipient"]) == (300, "Reviewer A")
    assert text.splitlines()[1].startswith("https://s3.example.invalid/")
    assert text_err.splitlines() == [
        f"OK: Link to '{document['address']}' in '{document['store']}' works "
        f"for {document['expires']} s; recorded in '{document['log']}'."
    ]
    # Like the text output, the JSON holds the signed URL, never the
    # secret key.
    assert err == ""
    assert "example/secret" not in out
    assert "secret%2Bkey" not in out


@pytest.mark.usefixtures("s3_cli")
def test_store_link_json_without_recipient_warns(source: Path) -> None:
    out, err = io.StringIO(), io.StringIO()
    main(["store", "put", str(source), "--level", "public"], stdout=out,
         stderr=err, http=FakeHttp())  # fmt: skip
    out, err = io.StringIO(), io.StringIO()
    status = main(
        ["store", "link", DIGEST, "--json"],
        stdout=out,
        stderr=err,
        http=FakeHttp(),
    )
    assert status == 0
    assert json.loads(out.getvalue())["recipient"] is None
    assert err.getvalue().startswith("WARNING: The record of the link")


# intake, fetch, and scan.


def intake_lines(document: dict) -> tuple[list[str], list[str]]:
    """Rebuild the text standard output and error of intake."""
    out = [f"workspace: {document['workspace']}"]
    err = []
    for item in document["cards"]:
        assert set(item) == {
            "input", "id", "title", "created", "possible_duplicates", "error",
        }  # fmt: skip
        if item["error"] is not None:
            err.append(f"ERROR: {item['error']}")
            continue
        if item["created"]:
            out.append(f"OK: Added card '{item['id']}': {item['title']}.")
        else:
            out.append(
                f"NOTICE: Card '{item['id']}' already has this identifier; "
                "no new card was added."
            )
        err.extend(
            f"WARNING: Card '{item['id']}' may duplicate '{other}': the "
            "titles are equal but no identifier is shared. Review both cards."
            for other in item["possible_duplicates"]
        )
    return out, err


@pytest.mark.usefixtures("example_config")
def test_intake_json(both: Callable) -> None:
    (status, text, text_err), (json_status, document, err) = both(
        "intake", "2302.12173", "10.5555/unknown", "--level", "public"
    )
    assert status == json_status == 1
    assert err == ""
    assert [item["input"] for item in document["cards"]] == [
        "arxiv:2302.12173",
        "doi:10.5555/unknown",
    ]
    assert document["cards"][0]["id"] == WORK
    assert document["cards"][1]["error"] is not None
    assert intake_lines(document) == (
        text.splitlines(),
        text_err.splitlines(),
    )


@pytest.mark.usefixtures("example_config")
def test_intake_json_existing_card(both: Callable, cli: Run) -> None:
    cli("intake", "2302.12173")
    (status, text, text_err), (_, document, _) = both("intake", "2302.12173")
    assert status == 0
    assert document["cards"][0]["created"] is False
    assert intake_lines(document) == (text.splitlines(), text_err.splitlines())


def fetch_lines(document: dict) -> tuple[list[str], list[str]]:
    """Rebuild the text standard output and error of fetch."""
    out = [f"workspace: {document['workspace']}"]
    err = []
    if not document["cards"]:
        out.append("NOTICE: No candidate cards to fetch.")
    for item in document["cards"]:
        assert set(item) == {
            "id",
            "outcome",
            "address",
            "notes",
            "old_addresses",
            "new_address",
        }
        notes = [f"  {note}" for note in item["notes"]]
        if item["outcome"] == "retry":
            err.append(
                f"WARNING: Card '{item['id']}' was not fetched: a request "
                "failed. Run 'csarc-skypiea fetch' again later."
            )
            err.extend(notes)
            continue
        if item["address"] is not None:
            out.append(f"OK: Stored '{item['address']}' for '{item['id']}'.")
        else:
            out.append(
                f"NOTICE: Card '{item['id']}' needs a manual download: no "
                "open PDF was found."
            )
        out.extend(notes)
    return out, err


@pytest.mark.usefixtures("example_config")
def test_fetch_json(both: Callable, cli: Run) -> None:
    cli("intake", "2302.12173", "--level", "public")
    cli("intake", CLOSED_DOI, "--level", "public")
    (status, text, text_err), (json_status, document, _) = both("fetch")
    assert status == json_status == 0
    pdf = make_pdf("Not what you have signed up for")
    stored = next(i for i in document["cards"] if i["id"] == WORK)
    assert stored["outcome"] == "downloaded"
    assert stored["address"] == "sha256:" + hashlib.sha256(pdf).hexdigest()
    assert f"'{ACM_PDF}' returned HTTP 403." in stored["notes"]
    outcomes = sorted(i["outcome"] for i in document["cards"])
    assert outcomes == ["downloaded", "manual-download"]
    assert fetch_lines(document) == (text.splitlines(), text_err.splitlines())


@pytest.mark.usefixtures("example_config")
def test_fetch_json_retry_keeps_the_status(
    both: Callable, cli: Run, fake_http: FakeHttp
) -> None:
    cli("intake", "2302.12173")
    fake_http.routes[ARXIV_PDF] = NetworkError(
        "Request failed: offline. Retry."
    )
    (status, text, text_err), (json_status, document, _) = both("fetch", WORK)
    assert status == json_status == 1
    assert document["cards"][0]["outcome"] == "retry"
    assert fetch_lines(document) == (text.splitlines(), text_err.splitlines())


@pytest.mark.usefixtures("example_config")
def test_fetch_json_nothing_to_fetch(both: Callable) -> None:
    (status, text, _), (_, document, _) = both("fetch")
    assert (status, document["cards"]) == (0, [])
    assert fetch_lines(document)[0] == text.splitlines()


def scan_lines(document: dict, folder: Path) -> tuple[list[str], list[str]]:
    """Rebuild the text standard output and error of scan."""
    out = [f"workspace: {document['workspace']}"]
    err = []
    if not document["files"]:
        out.append(f"NOTICE: Folder '{folder}' has no PDF files.")
    for item in document["files"]:
        assert set(item) == {"file", "outcome", "card", "address", "candidates"}
        if item["outcome"] == "stored":
            out.append(
                f"OK: Stored '{item['file']}' as '{item['address']}' for "
                f"'{item['card']}'."
            )
            continue
        if item["outcome"] == "not-pdf":
            reason = "it is not a PDF file"
        elif item["outcome"] == "ambiguous":
            reason = "it matches " + ", ".join(
                f"'{c}'" for c in item["candidates"]
            )
        else:
            reason = "no card has its file name or first-page title"
        err.append(
            f"WARNING: File '{item['file']}' was not stored: {reason}. Rename "
            "it to a name from 'csarc-skypiea queue'."
        )
    return out, err


@pytest.mark.usefixtures("example_config")
def test_scan_json(
    both: Callable, cli: Run, fake_http: FakeHttp, tmp_path: Path
) -> None:
    cli("intake", "2302.12173", "--level", "public")
    fake_http.routes[ACM_PDF] = 404
    fake_http.routes[ARXIV_PDF] = 404
    cli("fetch")
    drop = tmp_path / "drop"
    drop.mkdir()
    (drop / f"{SHORT}@arxiv-v2.pdf").write_bytes(make_pdf("anything"))
    (drop / "other.pdf").write_bytes(make_pdf("A Different Paper Entirely"))
    (drop / "fake.pdf").write_bytes(b"<html>not a pdf</html>")
    (status, text, text_err), (json_status, document, _) = both(
        "scan", str(drop)
    )
    assert status == json_status == 1
    assert [(i["file"], i["outcome"]) for i in document["files"]] == [
        ("fake.pdf", "not-pdf"),
        (f"{SHORT}@arxiv-v2.pdf", "stored"),
        ("other.pdf", "unmatched"),
    ]
    assert scan_lines(document, drop) == (
        text.splitlines(),
        text_err.splitlines(),
    )
    # The JSON names files, not the folder they were dropped in.
    assert str(drop) not in json.dumps(document)


@pytest.mark.usefixtures("example_config")
def test_scan_json_empty_folder(both: Callable, tmp_path: Path) -> None:
    drop = tmp_path / "drop"
    drop.mkdir()
    (status, text, _), (_, document, _) = both("scan", str(drop))
    assert (status, document["files"]) == (0, [])
    assert scan_lines(document, drop)[0] == text.splitlines()
