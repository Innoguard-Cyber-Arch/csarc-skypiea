import hashlib
import io
import os
from pathlib import Path

import pytest
from fake_s3 import FakeS3
from test_cli import run
from test_s3 import KEYS, S3_CONFIG, make_store

from csarc_skypiea.config import CONFIG_ENV, load_config
from csarc_skypiea.store import (
    BlobCache,
    BlobNotFoundError,
    CacheLimitError,
    Classification,
    ContentStore,
    DigestMismatchError,
    LocalBackend,
    local_copy,
    s3,
)

BLOBS = [bytes([n]) * 100 for n in range(4)]
DIGESTS = [hashlib.sha256(b).hexdigest() for b in BLOBS]


def opener(data: bytes, calls: list[int] | None = None):  # noqa: ANN201
    def open_() -> io.BytesIO:
        if calls is not None:
            calls.append(1)
        return io.BytesIO(data)

    return open_


# AC4: the cache has a size limit and checks sha256 on every read.


def test_cached_copy_is_reused_after_a_check(tmp_path: Path) -> None:
    cache = BlobCache(tmp_path, 1000)
    calls: list[int] = []
    first = cache.get(DIGESTS[0], opener(BLOBS[0], calls))
    second = cache.get(DIGESTS[0], opener(BLOBS[0], calls))
    assert first == second
    assert first.read_bytes() == BLOBS[0]
    assert len(calls) == 1


def test_damaged_copy_is_fetched_again(tmp_path: Path) -> None:
    cache = BlobCache(tmp_path, 1000)
    path = cache.get(DIGESTS[0], opener(BLOBS[0]))
    path.chmod(0o644)
    path.write_bytes(b"damaged")
    calls: list[int] = []
    again = cache.get(DIGESTS[0], opener(BLOBS[0], calls))
    assert again.read_bytes() == BLOBS[0]
    assert calls == [1]


def test_wrong_bytes_are_not_cached(tmp_path: Path) -> None:
    cache = BlobCache(tmp_path, 1000)
    with pytest.raises(DigestMismatchError, match="not cached"):
        cache.get(DIGESTS[0], opener(BLOBS[1]))
    assert cache.entries() == []
    assert not any(p.is_file() for p in tmp_path.rglob("*"))


def test_oldest_blobs_go_first(tmp_path: Path) -> None:
    cache = BlobCache(tmp_path, 250)
    paths = []
    for n in range(2):
        paths.append(cache.get(DIGESTS[n], opener(BLOBS[n])))
        os.utime(paths[-1], (1000 + n, 1000 + n))
    cache.get(DIGESTS[0], opener(BLOBS[0]))  # reading refreshes blob 0
    third = cache.get(DIGESTS[2], opener(BLOBS[2]))
    assert not paths[1].exists()
    assert paths[0].exists()
    assert third.exists()
    assert cache.usage() <= 250


def test_blob_larger_than_the_cache_is_refused(tmp_path: Path) -> None:
    cache = BlobCache(tmp_path, 50)
    with pytest.raises(CacheLimitError, match="max_bytes"):
        cache.get(DIGESTS[0], opener(BLOBS[0]))
    assert cache.entries() == []


def test_cache_limit_must_be_positive(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="not valid"):
        BlobCache(tmp_path, 0)


# AC2: several stores; reads follow the configured order.


def test_reads_follow_the_store_order(tmp_path: Path) -> None:
    fake = FakeS3(KEYS)
    remote, _ = make_store(fake)
    local = ContentStore(
        "local",
        LocalBackend(tmp_path / "local"),
        Classification(("public", "personal")),
        "personal",
    )
    cache = BlobCache(tmp_path / "cache", 1000)
    remote.put_bytes(BLOBS[0], level="public")
    path, store = local_copy([local, remote], cache, DIGESTS[0])
    assert store is remote
    assert path.is_relative_to(tmp_path / "cache")
    local.put_bytes(BLOBS[0], level="public")
    path, store = local_copy([local, remote], cache, DIGESTS[0])
    assert store is local
    assert path.is_relative_to(tmp_path / "local")
    with pytest.raises(BlobNotFoundError):
        local_copy([local, remote], cache, DIGESTS[1])


TWO_PRIMARIES = S3_CONFIG.replace(
    'stores = ["remote"]', 'stores = ["here", "remote"]'
) + (
    '\n[stores.here]\nkind = "local"\npath = "~/stores/here"\n'
    'max_level = "personal"\nprimary = true\n'
    '\n[cache]\npath = "~/cache"\nmax_bytes = 1000\n'
)


@pytest.fixture
def two_stores(isolated_home: Path, monkeypatch: pytest.MonkeyPatch) -> FakeS3:
    fake = FakeS3(KEYS)
    path = isolated_home / "two.toml"
    path.write_text(TWO_PRIMARIES, encoding="utf-8")
    monkeypatch.setenv(CONFIG_ENV, str(path))
    monkeypatch.setenv("EXAMPLE_STORE_KEYS", "EXAMPLEKEYID:example/secret+key")
    monkeypatch.setattr(s3, "UrllibTransport", lambda: fake)
    return fake


def test_put_writes_every_primary_store(
    two_stores: FakeS3, isolated_home: Path, tmp_path: Path
) -> None:
    source = tmp_path / "a.bin"
    source.write_bytes(BLOBS[0])
    status, out, err = run("store", "put", str(source), "--level", "public")
    assert status == 0, err
    assert "in 'here'" in out
    assert "in 'remote'" in out
    assert len(two_stores.objects) == 1
    status, out, err = run("store", "get", DIGESTS[0])
    assert status == 0, err
    assert "from 'here'" in out


def test_get_goes_through_the_cache(
    two_stores: FakeS3, isolated_home: Path
) -> None:
    remote, _ = make_store(two_stores)
    remote.put_bytes(BLOBS[1], level="public")
    status, out, err = run("store", "get", DIGESTS[1])
    assert status == 0, err
    assert "from 'remote'" in out
    assert str(isolated_home / "cache") in out
    config = load_config()
    assert config.cache.max_bytes == 1000
    assert config.cache.path == isolated_home / "cache"
