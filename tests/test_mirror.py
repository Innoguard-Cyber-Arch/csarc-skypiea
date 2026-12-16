"""Issue #73: ``store mirror`` copies manifest blobs into a local folder."""

import hashlib
import io
import json
import stat
from pathlib import Path

import pytest
from conftest import FakeHttp
from fake_s3 import FakeS3
from test_s3 import KEYS

from csarc_skypiea.cli import main
from csarc_skypiea.config import CONFIG_ENV
from csarc_skypiea.store import blob_key, s3

CONFIG = """\
default_workspace = "team"

[workspaces.team]
classification = ["public", "personal", "secret"]
notes = []
stores = ["remote"]
rag = { max_level = "personal" }

[workspaces.other]
classification = ["public"]
notes = []
stores = []

[stores.remote]
kind = "s3"
endpoint = "https://s3.example.invalid"
bucket = "example-bucket"
credentials = "env:EXAMPLE_STORE_KEYS"
max_level = "secret"
primary = true
"""

PAPERS = {
    "a": b"%PDF-1.7 first paper\n",
    "b": b"%PDF-1.7 second paper\n",
    "c": b"%PDF-1.7 third paper\n",
}


def address(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def bare(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@pytest.fixture
def fake(isolated_home: Path, monkeypatch: pytest.MonkeyPatch) -> FakeS3:
    path = isolated_home / "mirror.toml"
    path.write_text(CONFIG, encoding="utf-8")
    monkeypatch.setenv(CONFIG_ENV, str(path))
    monkeypatch.setenv("EXAMPLE_STORE_KEYS", "EXAMPLEKEYID:example/secret+key")
    service = FakeS3(KEYS)
    monkeypatch.setattr(s3, "UrllibTransport", lambda: service)
    for data in PAPERS.values():
        service.objects[blob_key(bare(data))] = data
    return service


def manifest(
    tmp_path: Path,
    sources: list[tuple[bytes, str]],
    *,
    schema: int = 2,
    workspace: str = "team",
) -> Path:
    """Write a manifest with one notes and one sources knowledge base."""

    def document(doc_id: str, data: bytes, level: str) -> dict:
        item = {"doc_id": doc_id, "sha256": address(data), "level": level}
        if schema == 1:
            del item["level"]
        return item

    documents = [
        document(f"v:paper-{index}@published", data, level)
        for index, (data, level) in enumerate(sources)
    ]
    note = document("note:team.notes.a", b"a note, not a blob", "public")
    note["path"] = "notes/a.md"
    data = {
        "schema": schema,
        "workspace": workspace,
        "max_level": "personal",
        "collections": [
            {
                "name": "team-notes",
                "kind": "notes",
                "documents": [note],
                "changes": {"add": [note], "update": [], "delete": []},
            },
            {
                "name": "team-sources",
                "kind": "sources",
                "documents": documents,
                "changes": {"add": documents, "update": [], "delete": []},
            },
        ],
    }
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def run(*argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    status = main(list(argv), stdout=out, stderr=err, http=FakeHttp())
    return status, out.getvalue(), err.getvalue()


def mirror(path: Path, folder: Path, *extra: str) -> tuple[int, str, str]:
    return run("store", "mirror", "--manifest", str(path), str(folder), *extra)


def gets(service: FakeS3) -> list[str]:
    return [key for method, key, _ in service.requests if method == "GET"]


def rag_reads(folder: Path, data: bytes) -> bytes:
    """Read a full text the way the RAG sync reads a local store folder."""
    digest = bare(data)
    path = folder / "blobs" / "sha256" / digest[:2] / digest
    content = path.read_bytes()
    assert hashlib.sha256(content).hexdigest() == digest
    return content


# AC1 and AC2: listed blobs land in the local store layout.


def test_mirror_copies_listed_blobs(fake: FakeS3, tmp_path: Path) -> None:
    path = manifest(
        tmp_path, [(PAPERS["a"], "public"), (PAPERS["b"], "personal")]
    )
    folder = tmp_path / "mirror"
    status, out, err = mirror(path, folder)
    assert status == 0, err
    assert out.splitlines() == [
        "workspace: team",
        f"OK: Copied '{address(PAPERS['a'])}' from 'remote'.",
        f"OK: Copied '{address(PAPERS['b'])}' from 'remote'.",
        "OK: The manifest lists 2 full-text blobs: 2 copied, 0 already in "
        f"'{folder}', 0 failed.",
    ]
    for key in ("a", "b"):
        assert rag_reads(folder, PAPERS[key]) == PAPERS[key]
    blob = folder / blob_key(bare(PAPERS["a"]))
    assert stat.S_IMODE(blob.stat().st_mode) == 0o444
    # Notes are not blobs; the third paper is not listed.
    assert sorted(p.name for p in folder.rglob("*") if p.is_file()) == sorted(
        [bare(PAPERS["a"]), bare(PAPERS["b"])]
    )
    assert blob_key(bare(PAPERS["c"])) not in gets(fake)


def test_mirror_skips_blobs_already_there(fake: FakeS3, tmp_path: Path) -> None:
    path = manifest(tmp_path, [(PAPERS["a"], "public")])
    folder = tmp_path / "mirror"
    mirror(path, folder)
    fake.requests.clear()
    status, out, _ = mirror(path, folder)
    assert status == 0
    assert "0 copied, 1 already in" in out
    assert gets(fake) == []


def test_mirror_reads_a_schema_1_manifest(fake: FakeS3, tmp_path: Path) -> None:
    path = manifest(tmp_path, [(PAPERS["a"], "public")], schema=1)
    status, _, err = mirror(path, tmp_path / "mirror")
    assert status == 0, err
    assert rag_reads(tmp_path / "mirror", PAPERS["a"]) == PAPERS["a"]


def test_mirror_lists_one_blob_once(fake: FakeS3, tmp_path: Path) -> None:
    # Two versions with the same file are one blob.
    path = manifest(
        tmp_path, [(PAPERS["a"], "public"), (PAPERS["a"], "public")]
    )
    status, out, _ = mirror(path, tmp_path / "mirror")
    assert status == 0
    assert "lists 1 full-text blobs: 1 copied" in out


# AC3: one failure does not stop the others; a rerun fills the gap.


def test_mirror_partial_failure_then_rerun(
    fake: FakeS3, tmp_path: Path
) -> None:
    good, bad = PAPERS["a"], PAPERS["b"]
    fake.objects[blob_key(bare(bad))] = b"changed in the bucket"
    path = manifest(tmp_path, [(bad, "public"), (good, "public")])
    folder = tmp_path / "mirror"
    status, out, err = mirror(path, folder)
    assert status == 1
    assert f"OK: Copied '{address(good)}' from 'remote'." in out
    assert "1 copied, 0 already in" in out
    assert "1 failed." in out
    lines = err.splitlines()
    assert address(bad)[7:] in lines[0]
    assert lines[0].startswith("ERROR: ")
    assert lines[-1].startswith("ERROR: 1 blobs were not copied")
    assert not (folder / blob_key(bare(bad))).exists()
    # No half-written or temporary file is left behind.
    assert [p.name for p in folder.rglob(".tmp-*")] == []
    fake.objects[blob_key(bare(bad))] = bad
    fake.requests.clear()
    status, out, err = mirror(path, folder)
    assert status == 0, err
    assert "1 copied, 1 already in" in out
    assert gets(fake) == [blob_key(bare(bad))]
    assert rag_reads(folder, bad) == bad


def test_mirror_reports_a_blob_missing_from_every_store(
    fake: FakeS3, tmp_path: Path
) -> None:
    missing = b"%PDF-1.7 never stored\n"
    path = manifest(tmp_path, [(missing, "public"), (PAPERS["a"], "public")])
    status, out, err = mirror(path, tmp_path / "mirror")
    assert status == 1
    assert f"Blob '{address(missing)}' is missing" in err
    assert "1 copied" in out


def test_mirror_keeps_a_damaged_copy_and_says_so(
    fake: FakeS3, tmp_path: Path
) -> None:
    path = manifest(tmp_path, [(PAPERS["a"], "public")])
    folder = tmp_path / "mirror"
    damaged = folder / blob_key(bare(PAPERS["a"]))
    damaged.parent.mkdir(parents=True)
    damaged.write_bytes(b"not the paper")
    status, _, err = mirror(path, folder)
    assert status == 1
    assert "does not match its digest" in err
    assert damaged.read_bytes() == b"not the paper"


def test_mirror_never_reads_a_blob_above_the_rag_limit(
    fake: FakeS3, tmp_path: Path
) -> None:
    path = manifest(
        tmp_path, [(PAPERS["c"], "secret"), (PAPERS["a"], "public")]
    )
    folder = tmp_path / "mirror"
    status, out, err = mirror(path, folder)
    assert status == 1
    assert "is above the RAG limit 'personal'" in err
    assert blob_key(bare(PAPERS["c"])) not in gets(fake)
    assert not (folder / blob_key(bare(PAPERS["c"]))).exists()
    assert "1 copied" in out


# AC4: only listed blobs are read; other files stay.


def test_mirror_keeps_and_counts_unlisted_files(
    fake: FakeS3, tmp_path: Path
) -> None:
    folder = tmp_path / "mirror"
    old = folder / blob_key("f" * 64)
    old.parent.mkdir(parents=True)
    old.write_bytes(b"from an earlier manifest")
    path = manifest(tmp_path, [(PAPERS["a"], "public")])
    status, out, _ = mirror(path, folder)
    assert status == 0
    assert (
        f"NOTICE: Folder '{folder}' has 1 blobs that the manifest does not "
        "list; they were kept." in out
    )
    assert old.read_bytes() == b"from an earlier manifest"
    # The bucket is never listed: every request names one blob.
    assert all(key.startswith("blobs/sha256/") for _, key, _ in fake.requests)


# AC5: --json, and no secret in any output.


def test_mirror_json(fake: FakeS3, tmp_path: Path) -> None:
    fake.objects[blob_key(bare(PAPERS["b"]))] = b"changed"
    path = manifest(
        tmp_path, [(PAPERS["a"], "public"), (PAPERS["b"], "public")]
    )
    folder = tmp_path / "mirror"
    status, out, err = mirror(path, folder, "--json")
    assert status == 1
    assert err == ""
    document = json.loads(out)
    assert document["schema"] == 1
    assert document["workspace"] == "team"
    assert document["folder"] == str(folder)
    assert (document["listed"], document["present"], document["unlisted"]) == (
        2,
        0,
        0,
    )
    assert document["copied"] == [
        {"address": address(PAPERS["a"]), "store": "remote"}
    ]
    (failure,) = document["failed"]
    assert set(failure) == {"address", "error"}
    assert failure["address"] == address(PAPERS["b"])
    for text in (out, *mirror(path, folder)[1:]):
        assert "example/secret" not in text
        assert "EXAMPLEKEYID" not in text


# Refused manifests.


def test_mirror_refuses_another_workspace(fake: FakeS3, tmp_path: Path) -> None:
    path = manifest(tmp_path, [(PAPERS["a"], "public")], workspace="other")
    status, out, err = mirror(path, tmp_path / "mirror")
    assert status == 1
    assert "it is for workspace 'other', not 'team'" in err
    assert out == "workspace: team\n"
    assert not (tmp_path / "mirror").exists()


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("not json", "not JSON"),
        ('{"schema": 3}', "must be a schema 1 or 2 RAG manifest"),
        (
            '{"schema": 2, "workspace": "team", "max_level": "public", '
            '"collections": [{"kind": "sources", "documents": '
            '[{"sha256": "sha256:12"}]}]}',
            "needs a 'sha256' of the form",
        ),
    ],
)
def test_mirror_refuses_a_bad_manifest(
    fake: FakeS3, tmp_path: Path, text: str, message: str
) -> None:
    path = tmp_path / "manifest.json"
    path.write_text(text, encoding="utf-8")
    status, _, err = mirror(path, tmp_path / "mirror")
    assert status == 1
    assert message in err
    assert fake.requests == []
