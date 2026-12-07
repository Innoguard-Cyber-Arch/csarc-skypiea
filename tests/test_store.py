import hashlib
import json
import os
import stat
from pathlib import Path

import pytest

from csarc_skypiea.config import (
    LocalStoreConfig,
    S3StoreConfig,
    Workspace,
)
from csarc_skypiea.store import (
    BlobNotFoundError,
    Classification,
    ClassificationError,
    ContentStore,
    CredentialError,
    DerivedConflictError,
    DigestMismatchError,
    InvalidAddressError,
    LocalBackend,
    ObjectExistsError,
    ToolInfo,
    blob_key,
    derived_key,
    open_store,
    parse_digest,
)

LEVELS = Classification(("public", "personal", "private", "secret"))
DATA = b"%PDF-1.7 example content\n"
DIGEST = hashlib.sha256(DATA).hexdigest()
TOOL = ToolInfo("example-extractor", "1.2.3")


def make_store(root: Path, max_level: str = "secret") -> ContentStore:
    return ContentStore("test", LocalBackend(root), LEVELS, max_level)


def files_under(root: Path) -> list[str]:
    if not root.exists():
        return []
    return sorted(
        p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()
    )


# AC3: layout, write-once, digest checks.


def test_blob_key_layout() -> None:
    assert blob_key(DIGEST) == f"blobs/sha256/{DIGEST[:2]}/{DIGEST}"
    assert blob_key("sha256:" + DIGEST.upper()) == blob_key(DIGEST)


@pytest.mark.parametrize("text", ["", "abc", "g" * 64, "../" + "a" * 61])
def test_invalid_digest_is_refused(text: str) -> None:
    with pytest.raises(InvalidAddressError):
        parse_digest(text)


def test_put_bytes_writes_read_only_blob(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    result = store.put_bytes(DATA, level="public")
    assert result.created
    assert result.digest == DIGEST
    assert result.address == "sha256:" + DIGEST
    assert result.size == len(DATA)
    path = tmp_path / "blobs" / "sha256" / DIGEST[:2] / DIGEST
    assert files_under(tmp_path) == [path.relative_to(tmp_path).as_posix()]
    assert path.read_bytes() == DATA
    assert not path.stat().st_mode & (
        stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH
    )
    assert store.read_bytes(DIGEST) == DATA
    assert store.verify(DIGEST) == len(DATA)


def test_put_file_streams_from_disk(tmp_path: Path) -> None:
    source = tmp_path / "paper.pdf"
    source.write_bytes(DATA)
    store = make_store(tmp_path / "store")
    result = store.put_file(source, level="private", sha256=DIGEST)
    assert result.created
    assert store.has(DIGEST)


def test_second_put_keeps_existing_blob(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    store.put_bytes(DATA, level="public")
    path = tmp_path / blob_key(DIGEST)
    before = path.stat()
    again = store.put_bytes(DATA, level="public")
    assert not again.created
    after = path.stat()
    assert (after.st_ino, after.st_mtime_ns) == (
        before.st_ino,
        before.st_mtime_ns,
    )


def test_expected_digest_mismatch_writes_nothing(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    with pytest.raises(DigestMismatchError, match="was refused"):
        store.put_bytes(DATA, level="public", sha256="0" * 64)
    assert files_under(tmp_path) == []


def test_corrupt_existing_blob_is_never_overwritten(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    store.put_bytes(DATA, level="public")
    path = tmp_path / blob_key(DIGEST)
    path.chmod(0o644)
    path.write_bytes(b"tampered")
    with pytest.raises(DigestMismatchError, match="corrupt"):
        store.put_bytes(DATA, level="public")
    assert path.read_bytes() == b"tampered"
    with pytest.raises(DigestMismatchError):
        store.verify(DIGEST)
    with pytest.raises(DigestMismatchError):
        store.read_bytes(DIGEST)


def test_missing_blob(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    assert not store.has(DIGEST)
    with pytest.raises(BlobNotFoundError):
        store.verify(DIGEST)


def test_backend_refuses_wrong_bytes_and_leaves_nothing(tmp_path: Path) -> None:
    backend = LocalBackend(tmp_path)
    key = blob_key(DIGEST)
    with pytest.raises(DigestMismatchError):
        backend.create(key, [b"other bytes"], DIGEST)
    assert files_under(tmp_path) == []
    assert not any(p.name.startswith(".tmp-") for p in tmp_path.rglob("*"))


def test_backend_never_replaces_an_object(tmp_path: Path) -> None:
    backend = LocalBackend(tmp_path)
    key = blob_key(DIGEST)
    backend.create(key, [DATA], DIGEST)
    with pytest.raises(ObjectExistsError):
        backend.create(key, [DATA], DIGEST)
    assert (tmp_path / key).read_bytes() == DATA


@pytest.mark.parametrize("key", ["../outside", "blobs//x", "blobs/.hidden", ""])
def test_backend_refuses_unsafe_keys(tmp_path: Path, key: str) -> None:
    with pytest.raises(InvalidAddressError):
        LocalBackend(tmp_path).path(key)


def test_derived_set_records_tool_and_version(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    store.put_bytes(DATA, level="personal")
    derived = store.put_derived(
        DIGEST,
        "text",
        {"content.txt": b"example content\n"},
        tool=TOOL,
        level="personal",
    )
    assert derived.created
    folder = tmp_path / "derived" / DIGEST / "text"
    assert sorted(p.name for p in folder.iterdir()) == [
        "content.txt",
        "provenance.json",
    ]
    record = json.loads((folder / "provenance.json").read_text())
    assert record["source"] == "sha256:" + DIGEST
    assert record["kind"] == "text"
    assert record["tool"] == {"name": "example-extractor", "version": "1.2.3"}
    assert (
        record["files"]["content.txt"]["sha256"]
        == hashlib.sha256(b"example content\n").hexdigest()
    )
    assert store.read_derived(DIGEST, "text", "content.txt") == (
        b"example content\n"
    )
    assert store.get_derived(DIGEST, "text") == derived.__class__(
        DIGEST, "text", "personal", TOOL, derived.files
    )


def test_derived_set_never_changes(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    store.put_bytes(DATA, level="public")
    files = {"content.txt": b"one"}
    store.put_derived(DIGEST, "text", files, tool=TOOL, level="public")
    again = store.put_derived(DIGEST, "text", files, tool=TOOL, level="public")
    assert not again.created
    with pytest.raises(DerivedConflictError):
        store.put_derived(
            DIGEST, "text", {"content.txt": b"two"}, tool=TOOL, level="public"
        )
    with pytest.raises(DerivedConflictError):
        store.put_derived(
            DIGEST,
            "text",
            files,
            tool=ToolInfo("example-extractor", "2.0.0"),
            level="public",
        )
    assert store.read_derived(DIGEST, "text", "content.txt") == b"one"


def test_derived_needs_source_blob(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    with pytest.raises(BlobNotFoundError):
        store.put_derived(
            DIGEST, "text", {"a.txt": b"x"}, tool=TOOL, level=None
        )
    assert files_under(tmp_path) == []


@pytest.mark.parametrize(
    ("kind", "name"),
    [("../text", "a.txt"), ("text", "../a.txt"), ("text", "provenance.json")],
)
def test_derived_refuses_unsafe_names(
    tmp_path: Path, kind: str, name: str
) -> None:
    store = make_store(tmp_path)
    store.put_bytes(DATA, level="public")
    with pytest.raises(InvalidAddressError):
        store.put_derived(DIGEST, kind, {name: b"x"}, tool=TOOL, level="public")


def test_corrupt_derived_file_is_detected(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    store.put_bytes(DATA, level="public")
    store.put_derived(
        DIGEST, "text", {"a.txt": b"x"}, tool=TOOL, level="public"
    )
    path = tmp_path / derived_key(DIGEST, "text", "a.txt")
    path.chmod(0o644)
    path.write_bytes(b"y")
    with pytest.raises(DigestMismatchError):
        store.read_derived(DIGEST, "text", "a.txt")
    with pytest.raises(BlobNotFoundError):
        store.read_derived(DIGEST, "text", "b.txt")


def test_tool_info_needs_name_and_version() -> None:
    with pytest.raises(ValueError, match="incomplete"):
        ToolInfo("tool", "")


# AC4: classification limits.


def test_level_above_limit_writes_nothing(tmp_path: Path) -> None:
    store = make_store(tmp_path, max_level="personal")
    with pytest.raises(ClassificationError, match="limit is 'personal'"):
        store.put_bytes(DATA, level="private")
    assert files_under(tmp_path) == []


def test_level_at_limit_is_accepted(tmp_path: Path) -> None:
    store = make_store(tmp_path, max_level="personal")
    assert store.put_bytes(DATA, level="personal").created
    assert store.put_bytes(b"other", level="public").created


def test_unlabeled_content_counts_as_highest_level(tmp_path: Path) -> None:
    limited = make_store(tmp_path / "limited", max_level="private")
    with pytest.raises(ClassificationError, match="level 'secret'"):
        limited.put_bytes(DATA, level=None)
    assert files_under(tmp_path) == []
    assert make_store(tmp_path / "open").put_bytes(DATA, level=None).created


def test_unknown_level_is_refused(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    with pytest.raises(ClassificationError, match="'top-secret' is unknown"):
        store.put_bytes(DATA, level="top-secret")


def test_derived_level_above_limit_writes_nothing(tmp_path: Path) -> None:
    store = make_store(tmp_path, max_level="personal")
    store.put_bytes(DATA, level="public")
    with pytest.raises(ClassificationError):
        store.put_derived(
            DIGEST, "text", {"a.txt": b"x"}, tool=TOOL, level="secret"
        )
    assert not (tmp_path / "derived").exists()


def test_store_limit_must_be_a_level(tmp_path: Path) -> None:
    with pytest.raises(ClassificationError):
        make_store(tmp_path, max_level="cosmic")


def test_open_store_uses_workspace_levels(tmp_path: Path) -> None:
    workspace = Workspace("solo", ("public", "secret"), stores=("local",))
    store = open_store(LocalStoreConfig("local", "public", tmp_path), workspace)
    assert store.name == "local"
    with pytest.raises(ClassificationError):
        store.put_bytes(DATA, level="secret")


def test_open_store_names_the_store_when_a_secret_is_missing() -> None:
    workspace = Workspace("solo", ("public",), stores=("remote",))
    config = S3StoreConfig(
        "remote", "public", "https://s3.example.invalid", "b", "env:X"
    )
    with pytest.raises(
        CredentialError, match=r"Store 'remote' is not available: secret"
    ):
        open_store(config, workspace, env={})


def test_store_files_stay_in_root(tmp_path: Path) -> None:
    store = make_store(tmp_path / "root")
    store.put_bytes(DATA, level="public")
    store.put_derived(
        DIGEST, "text", {"a.txt": b"x"}, tool=TOOL, level="public"
    )
    outside = [p for p in tmp_path.rglob("*") if p.is_file()]
    assert all(
        os.path.commonpath([p, tmp_path / "root"]) == str(tmp_path / "root")
        for p in outside
    )


def test_corrupt_provenance_is_detected(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    store.put_bytes(DATA, level="public")
    store.put_derived(
        DIGEST, "text", {"a.txt": b"x"}, tool=TOOL, level="public"
    )
    path = tmp_path / derived_key(DIGEST, "text", "provenance.json")
    path.chmod(0o644)
    path.write_text("{}")
    with pytest.raises(DigestMismatchError, match="Provenance record"):
        store.get_derived(DIGEST, "text")
