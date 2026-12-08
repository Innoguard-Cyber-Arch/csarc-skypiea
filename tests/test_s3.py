import hashlib
import io
import json
import sys
import urllib.request
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from http.client import HTTPMessage
from pathlib import Path
from typing import BinaryIO

import pytest
from conftest import FakeHttp
from fake_s3 import Clock, FakeS3
from test_cli import run

from csarc_skypiea.config import CONFIG_ENV, S3StoreConfig, Workspace
from csarc_skypiea.store import (
    BlobNotFoundError,
    Classification,
    ContentStore,
    CredentialError,
    DigestMismatchError,
    LocalBackend,
    ObjectExistsError,
    RemoteStoreError,
    S3Backend,
    UnsupportedStoreError,
    blob_key,
    open_store,
    s3,
    sigv4,
)
from csarc_skypiea.store.credentials import (
    KEYCHAIN_ACCOUNT,
    resolve,
    s3_credentials,
)
from csarc_skypiea.store.s3 import Reply

DATA = bytes(range(256)) * 40
DIGEST = hashlib.sha256(DATA).hexdigest()
KEYS = sigv4.Credentials("EXAMPLEKEYID", "example/secret+key")
ENDPOINT = "https://s3.example.invalid"
WORKSPACE = Workspace("solo", ("public", "personal"), stores=("remote",))


def make_store(
    fake: FakeS3, clock: Clock | None = None
) -> tuple[ContentStore, S3Backend]:
    backend = S3Backend(
        ENDPOINT,
        fake.bucket,
        KEYS,
        transport=fake,
        clock=clock or Clock(),
    )
    store = ContentStore(
        "remote",
        backend,
        Classification(WORKSPACE.classification),
        "personal",
    )
    return store, backend


@pytest.fixture
def fake() -> FakeS3:
    return FakeS3(KEYS)


# Signature Version 4: the published AWS examples.

AWS_KEYS = sigv4.Credentials(
    "AKIAIOSFODNN7EXAMPLE", "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"
)
AWS_DATE = "20130524T000000Z"
AWS_HOST = "examplebucket.s3.amazonaws.com"


def test_sigv4_matches_the_aws_get_object_example() -> None:
    request = sigv4.Request(
        "GET",
        AWS_HOST,
        "/test.txt",
        (),
        (
            ("Range", "bytes=0-9"),
            ("x-amz-content-sha256", sigv4.EMPTY_SHA256),
            ("x-amz-date", AWS_DATE),
        ),
    )
    sig, signed = sigv4.signature(
        request, sigv4.EMPTY_SHA256, AWS_KEYS, "us-east-1", AWS_DATE
    )
    assert signed == "host;range;x-amz-content-sha256;x-amz-date"
    assert sig == (
        "f0e8bdb87c964420e857bd35b5d6ed310bd44f0170aba48dd91039c6036bdb41"
    )


def test_sigv4_matches_the_aws_put_object_example() -> None:
    payload = hashlib.sha256(b"Welcome to Amazon S3.").hexdigest()
    request = sigv4.Request(
        "PUT",
        AWS_HOST,
        "/test$file.text",
        (),
        (
            ("Date", "Fri, 24 May 2013 00:00:00 GMT"),
            ("x-amz-date", AWS_DATE),
            ("x-amz-storage-class", "REDUCED_REDUNDANCY"),
            ("x-amz-content-sha256", payload),
        ),
    )
    sig, _ = sigv4.signature(request, payload, AWS_KEYS, "us-east-1", AWS_DATE)
    assert sig == (
        "98ad721746da40c64f1a55b78f14c238d841ea1380cd77a1b5971af0ece108bd"
    )


def test_sigv4_matches_the_aws_presigned_url_example() -> None:
    request = sigv4.Request("GET", AWS_HOST, "/test.txt")
    query = sigv4.presigned_query(
        request, AWS_KEYS, "us-east-1", AWS_DATE, 86400
    )
    assert query.endswith(
        "X-Amz-Signature="
        "aeeed9bbccd4d02ee5c0109b86d86835f995330da4c265957d157751f604d404"
        "&X-Amz-SignedHeaders=host"
    )


@pytest.mark.parametrize("expires", [0, sigv4.MAX_PRESIGN_SECONDS + 1])
def test_presigned_lifetime_is_limited(expires: int) -> None:
    request = sigv4.Request("GET", AWS_HOST, "/test.txt")
    with pytest.raises(ValueError, match="1 to 604800 seconds"):
        sigv4.presigned_query(request, AWS_KEYS, "auto", AWS_DATE, expires)


def test_credentials_repr_hides_the_secret() -> None:
    assert "secret" not in repr(KEYS)
    assert "EXAMPLEKEYID" in repr(KEYS)


# AC5: credentials come only from env: and keychain: references.


def test_env_reference_reads_the_variable() -> None:
    env = {"STORE_KEYS": "EXAMPLEKEYID:example/secret+key"}
    assert s3_credentials("env:STORE_KEYS", env=env) == KEYS


def test_keychain_reference_reads_the_item() -> None:
    asked: list[tuple[str, str]] = []

    def keychain(service: str, account: str) -> str | None:
        asked.append((service, account))
        return "EXAMPLEKEYID:example/secret+key"

    assert s3_credentials("keychain:research-store", keychain=keychain) == KEYS
    assert asked == [("research-store", KEYCHAIN_ACCOUNT)]


def test_keychain_without_keyring_names_the_extra(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(sys.modules, "keyring", None)
    with pytest.raises(CredentialError, match="--extra s3"):
        resolve("keychain:research-store")


@pytest.mark.parametrize(
    ("reference", "message"),
    [
        ("env:MISSING", "is missing or empty"),
        ("env:", "needs a name"),
        ("file:/keys", "must be 'env:' or 'keychain:'"),
        ("env:ONLY_ID", "not an S3 key pair"),
    ],
)
def test_bad_references_are_refused(reference: str, message: str) -> None:
    env = {"ONLY_ID": "EXAMPLEKEYID"}
    with pytest.raises(CredentialError, match=message):
        s3_credentials(reference, env=env)


def test_credential_errors_never_show_the_secret() -> None:
    env = {"ONLY_ID": "not-a-pair-secret"}
    with pytest.raises(CredentialError) as caught:
        s3_credentials("env:ONLY_ID", env=env)
    assert "not-a-pair-secret" not in str(caught.value)


def test_open_store_builds_an_s3_backend(fake: FakeS3) -> None:
    config = S3StoreConfig(
        "remote",
        "personal",
        ENDPOINT,
        fake.bucket,
        "env:STORE_KEYS",
        region="auto",
    )
    env = {"STORE_KEYS": "EXAMPLEKEYID:example/secret+key"}
    store = open_store(config, WORKSPACE, env=env, transport=fake)
    assert isinstance(store.backend, S3Backend)
    assert "secret" not in repr(store.backend)
    assert store.put_bytes(DATA, level="public").created


# AC1, AC2: write-once, digest-checked objects under the same keys.


def test_put_read_and_verify(fake: FakeS3) -> None:
    store, _ = make_store(fake)
    result = store.put_bytes(DATA, level="public")
    assert result.created
    assert fake.objects == {blob_key(DIGEST): DATA}
    assert store.has(DIGEST)
    assert store.read_bytes(DIGEST) == DATA
    assert store.verify(DIGEST) == len(DATA)
    put = [r for r in fake.requests if r[0] == "PUT"]
    assert put[0][2]["if-none-match"] == "*"
    assert put[0][2]["x-amz-content-sha256"] == DIGEST


def test_second_put_keeps_the_object(fake: FakeS3) -> None:
    store, _ = make_store(fake)
    store.put_bytes(DATA, level="public")
    again = store.put_bytes(DATA, level="public")
    assert not again.created
    assert [r[0] for r in fake.requests].count("PUT") == 1


def test_concurrent_writer_is_detected(fake: FakeS3) -> None:
    _, backend = make_store(fake)
    key = blob_key(DIGEST)
    fake.objects[key] = DATA
    fake.hide_from_head.add(key)
    with pytest.raises(ObjectExistsError, match="never change"):
        backend.create(key, [DATA], DIGEST)


def test_digest_mismatch_uploads_nothing(fake: FakeS3) -> None:
    _, backend = make_store(fake)
    with pytest.raises(DigestMismatchError):
        backend.create(blob_key(DIGEST), [DATA + b"x"], DIGEST)
    assert not fake.objects
    assert not fake.requests


def test_missing_object(fake: FakeS3) -> None:
    store, _ = make_store(fake)
    assert not store.has(DIGEST)
    with pytest.raises(BlobNotFoundError, match="example-bucket"):
        store.read_bytes(DIGEST)


def test_wrong_credentials_name_the_fix(fake: FakeS3) -> None:
    backend = S3Backend(
        ENDPOINT,
        fake.bucket,
        sigv4.Credentials("EXAMPLEKEYID", "wrong"),
        transport=fake,
    )
    with pytest.raises(RemoteStoreError, match="SignatureDoesNotMatch"):
        backend.open(blob_key(DIGEST))
    with pytest.raises(RemoteStoreError, match="Check the credentials"):
        backend.exists(blob_key(DIGEST))


def test_endpoint_must_be_http() -> None:
    with pytest.raises(Exception, match="only http and https"):
        S3Backend("file:///tmp", "b", KEYS)


# AC3: Range reads, from the backend and through a short-lived link.


def test_range_read_returns_only_the_part(fake: FakeS3) -> None:
    store, _ = make_store(fake)
    store.put_bytes(DATA, level="public")
    assert store.read_range(DIGEST, 1000, 16) == DATA[1000:1016]
    (_, _, headers) = fake.requests[-1]
    assert headers["range"] == "bytes=1000-1015"


def test_range_at_the_end_is_short(fake: FakeS3) -> None:
    store, _ = make_store(fake)
    store.put_bytes(DATA, level="public")
    assert store.read_range(DIGEST, len(DATA) - 4, 100) == DATA[-4:]


def test_range_past_the_end_is_an_error(fake: FakeS3) -> None:
    store, _ = make_store(fake)
    store.put_bytes(DATA, level="public")
    with pytest.raises(RemoteStoreError, match="416"):
        store.read_range(DIGEST, len(DATA), 1)


def test_server_without_range_support_is_reported(fake: FakeS3) -> None:
    store, _ = make_store(fake)
    store.put_bytes(DATA, level="public")
    fake.honor_range = False
    with pytest.raises(RemoteStoreError, match="whole object"):
        store.read_range(DIGEST, 0, 16)


@pytest.mark.parametrize(("start", "length"), [(-1, 4), (0, 0)])
def test_bad_ranges_are_refused(fake: FakeS3, start: int, length: int) -> None:
    store, _ = make_store(fake)
    with pytest.raises(ValueError, match="not valid"):
        store.read_range(DIGEST, start, length)


def test_link_reads_a_range_until_it_expires(fake: FakeS3) -> None:
    clock = Clock()
    fake.clock = clock
    store, _ = make_store(fake, clock)
    store.put_bytes(DATA, level="public")
    url = store.link(DIGEST, 900)
    assert url.startswith(f"{ENDPOINT}/example-bucket/blobs/sha256/")
    assert "secret" not in url
    reply = fake.send("GET", url, {"Range": "bytes=10-19"})
    assert reply.status == 206
    assert reply.body.read() == DATA[10:20]
    clock.advance(901)
    assert fake.send("GET", url, {}).status == 403


def test_tampered_link_is_refused(fake: FakeS3) -> None:
    store, _ = make_store(fake)
    store.put_bytes(DATA, level="public")
    url = store.link(DIGEST, 900)
    other = blob_key(hashlib.sha256(b"other").hexdigest())
    tampered = url.replace(blob_key(DIGEST), other)
    assert fake.send("GET", tampered, {}).status == 403


def test_local_store_cannot_make_links(tmp_path: Path) -> None:
    store = ContentStore(
        "local",
        LocalBackend(tmp_path),
        Classification(("public",)),
        "public",
    )
    store.put_bytes(DATA, level="public")
    assert store.read_range(DIGEST, 5, 3) == DATA[5:8]
    with pytest.raises(UnsupportedStoreError, match="only S3 stores"):
        store.link(DIGEST, 60)


# The urllib transport.


class _Opener:
    def __init__(self, error: Exception) -> None:
        self.error = error

    def open(self, request: object, timeout: float) -> object:
        raise self.error


def test_transport_returns_http_errors_as_replies(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import urllib.error
    from email.message import Message

    headers = Message()
    headers["Content-Type"] = "application/xml"
    error = urllib.error.HTTPError(
        "https://s3.example.invalid/b/k",
        404,
        "Not Found",
        headers,
        io.BytesIO(b"<Code>NoSuchKey</Code>"),
    )
    transport = s3.UrllibTransport()
    monkeypatch.setattr(transport, "_opener", _Opener(error))
    reply = transport.send("GET", "https://s3.example.invalid/b/k", {})
    assert reply.status == 404
    assert reply.headers["content-type"] == "application/xml"


def test_transport_reports_network_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import urllib.error

    from csarc_skypiea.net import NetworkError

    transport = s3.UrllibTransport()
    refused = _Opener(urllib.error.URLError("refused"))
    monkeypatch.setattr(transport, "_opener", refused)
    with pytest.raises(NetworkError, match=r"s3\.example\.invalid"):
        transport.send("GET", "https://s3.example.invalid/b/k", {})


# CLI: store put to an S3 primary store, link, and range.

S3_CONFIG = """\
default_workspace = "solo"

[workspaces.solo]
classification = ["public", "personal"]
notes = []
stores = ["remote"]

[stores.remote]
kind = "s3"
endpoint = "https://s3.example.invalid"
bucket = "example-bucket"
credentials = "env:EXAMPLE_STORE_KEYS"
max_level = "personal"
primary = true
"""


@pytest.fixture
def s3_cli(
    isolated_home: Path, monkeypatch: pytest.MonkeyPatch, fake: FakeS3
) -> FakeS3:
    path = isolated_home / "s3.toml"
    path.write_text(S3_CONFIG, encoding="utf-8")
    monkeypatch.setenv(CONFIG_ENV, str(path))
    monkeypatch.setenv("EXAMPLE_STORE_KEYS", "EXAMPLEKEYID:example/secret+key")
    monkeypatch.setattr(s3, "UrllibTransport", lambda: fake)
    return fake


def test_cli_put_link_and_range(s3_cli: FakeS3, tmp_path: Path) -> None:
    source = tmp_path / "paper.pdf"
    source.write_bytes(DATA)
    status, out, err = run("store", "put", str(source), "--level", "public")
    assert status == 0, err
    assert f"OK: Stored 'sha256:{DIGEST}' in 'remote'." in out
    status, out, err = run("store", "link", DIGEST, "--expires", "300")
    assert status == 0, err
    url = out.splitlines()[1]
    assert url.startswith("https://s3.example.invalid/example-bucket/")
    assert "works for 300 s" in err
    part = tmp_path / "part.bin"
    status, out, err = run(
        "store", "range", DIGEST, "--start", "8", "--length", "8",
        "--out", str(part),
    )  # fmt: skip
    assert status == 0, err
    assert "OK: Read 8 bytes at offset 8" in out
    assert part.read_bytes() == DATA[8:16]


def test_cli_missing_secret_names_the_store(
    s3_cli: FakeS3, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("EXAMPLE_STORE_KEYS")
    source = tmp_path / "paper.pdf"
    source.write_bytes(DATA)
    status, _, err = run(
        "store", "put", str(source), "--level", "public", http=FakeHttp()
    )
    assert status != 0
    assert "Store 'remote' is not available" in err
    assert "EXAMPLE_STORE_KEYS" in err


def test_keychain_uses_keyring_when_installed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Keyring:
        @staticmethod
        def get_password(service: str, account: str) -> str | None:
            return f"{service}:{account}"

    monkeypatch.setitem(sys.modules, "keyring", Keyring)
    assert resolve("keychain:item") == f"item:{KEYCHAIN_ACCOUNT}"


class _Broken(FakeS3):
    def send(
        self,
        method: str,
        url: str,
        headers: Mapping[str, str],
        body: BinaryIO | None = None,
    ) -> Reply:
        if method == "HEAD":
            return Reply(404, {}, io.BytesIO())
        return Reply(500, {}, io.BytesIO(b"<Code>InternalError</Code>"))


@pytest.mark.parametrize(
    "action",
    [
        lambda b: b.create(blob_key(DIGEST), [DATA], DIGEST),
        lambda b: b.read_range(blob_key(DIGEST), 0, 4),
        lambda b: b.open(blob_key(DIGEST)),
    ],
    ids=["write", "range", "read"],
)
def test_server_errors_carry_the_code(
    action: Callable[[S3Backend], object],
) -> None:
    backend = S3Backend(ENDPOINT, "b", KEYS, transport=_Broken(KEYS))
    with pytest.raises(RemoteStoreError, match=r"HTTP 500 \(InternalError\)"):
        action(backend)


def test_range_of_a_missing_object(fake: FakeS3) -> None:
    store, _ = make_store(fake)
    with pytest.raises(BlobNotFoundError):
        store.read_range(DIGEST, 0, 4)


def test_local_backend_refuses_bad_ranges(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="not valid"):
        LocalBackend(tmp_path).read_range("blobs/x", 0, 0)


def test_no_redirects_are_followed() -> None:
    handler = s3._NoRedirect()
    request = urllib.request.Request("https://s3.example.invalid/b/k")
    assert (
        handler.redirect_request(
            request, io.BytesIO(), 301, "Moved", HTTPMessage(), "https://x"
        )
        is None
    )


@pytest.mark.usefixtures("s3_cli")
def test_cli_link_and_range_report_a_missing_blob() -> None:
    status, _, err = run("store", "link", DIGEST)
    assert status != 0
    assert "NOTICE: Store 'remote' has no" in err
    assert "is missing" in err
    status, out, err = run("store", "range", DIGEST)
    assert status != 0
    assert "NOTICE: Store 'remote' has no" in out


@pytest.mark.usefixtures("s3_cli")
def test_cli_unknown_store_is_named() -> None:
    status, _, err = run("store", "link", DIGEST, "--store", "elsewhere")
    assert status != 0
    assert "has no store 'elsewhere'" in err


@pytest.mark.usefixtures("example_config")
def test_cli_link_needs_an_s3_store_with_a_secret() -> None:
    status, _, err = run("store", "link", DIGEST)
    assert status != 0
    assert "WARNING: Store 'solo-s3' is not available" in err
    status, _, err = run("store", "link", DIGEST, "--store", "solo-s3")
    assert status != 0
    assert "EXAMPLE_S3_TOKEN" in err
    status, _, err = run("--workspace", "team", "store", "link", DIGEST)
    assert status != 0
    assert "has no store of kind 's3'" in err


# Issue #44: each link is recorded locally, without the URL or a secret.


def link_log(home: Path) -> list[dict]:
    path = home / ".local" / "state" / "csarc-skypiea" / "links.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()]


def test_cli_link_records_time_digest_expiry_and_recipient(
    s3_cli: FakeS3, tmp_path: Path, isolated_home: Path
) -> None:
    source = tmp_path / "paper.pdf"
    source.write_bytes(DATA)
    run("store", "put", str(source), "--level", "public")
    status, _, err = run(
        "store", "link", DIGEST, "--expires", "300", "--to", "Reviewer A"
    )
    assert status == 0, err
    assert "WARNING" not in err
    (entry,) = link_log(isolated_home)
    issued = datetime.strptime(entry.pop("issued"), "%Y-%m-%dT%H:%M:%SZ")
    expires = datetime.strptime(entry.pop("expires"), "%Y-%m-%dT%H:%M:%SZ")
    assert expires - issued == timedelta(seconds=300)
    assert entry == {
        "expires_seconds": 300,
        "workspace": "solo",
        "store": "remote",
        "sha256": f"sha256:{DIGEST}",
        "to": "Reviewer A",
    }
    path = isolated_home / ".local" / "state" / "csarc-skypiea" / "links.jsonl"
    assert path.stat().st_mode & 0o777 == 0o600


def test_cli_link_record_holds_no_secret_or_signed_url(
    s3_cli: FakeS3, tmp_path: Path, isolated_home: Path
) -> None:
    source = tmp_path / "paper.pdf"
    source.write_bytes(DATA)
    run("store", "put", str(source), "--level", "public")
    status, out, err = run("store", "link", DIGEST)
    assert status == 0, err
    url = out.splitlines()[1]
    signature = url.partition("X-Amz-Signature=")[2]
    assert signature
    assert "WARNING: The record of the link" in err
    (entry,) = link_log(isolated_home)
    assert entry["to"] is None
    text = json.dumps(entry)
    for secret in (
        url,
        signature,
        "X-Amz-",
        "EXAMPLEKEYID",
        "example/secret+key",
        "s3.example.invalid",
        "example-bucket",
    ):
        assert secret not in text
