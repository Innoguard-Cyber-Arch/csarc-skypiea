import dataclasses
import hashlib
import io
import urllib.request
from collections.abc import Callable
from pathlib import Path

import pytest
import yaml
from conftest import (
    ACM_PDF,
    ARXIV_PDF,
    CLOSED_DOI,
    OPENALEX,
    PUBLISHED_DOI,
    FakeHttp,
    make_pdf,
)

from csarc_skypiea.cards import CardRepository
from csarc_skypiea.cli import main
from csarc_skypiea.net import (
    USER_AGENT,
    NetworkError,
    Response,
    UrllibClient,
    check_url,
    request_headers,
)

Run = Callable[..., tuple[int, str, str]]
SHORT = "greshake-2023-not-what-youve-signed"
WORK = f"w:{SHORT}"


@pytest.fixture
def notes(tmp_path: Path) -> Path:
    path = tmp_path / "notes"
    path.mkdir()
    return path


@pytest.fixture
def cli(example_config: Path, notes: Path, fake_http: FakeHttp) -> Run:
    del example_config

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


def card_data(notes: Path, short: str = SHORT) -> dict:
    return yaml.safe_load((notes / "sources" / f"{short}.yaml").read_text())


def card_files(notes: Path) -> list[str]:
    return sorted(p.name for p in (notes / "sources").glob("*.yaml"))


# AC1 and AC2: intake writes one card per work.


def test_intake_arxiv_writes_card(cli: Run, notes: Path) -> None:
    status, out, err = cli(
        "intake", "2302.12173", "--level", "public", "--tlp", "TLP:CLEAR"
    )
    assert status == 0, err
    assert out.splitlines()[0] == "workspace: solo"
    assert f"OK: Added card '{WORK}'" in out
    data = card_data(notes)
    assert data["id"] == WORK
    assert data["status"] == "candidate"
    assert (data["classification"], data["tlp"]) == ("public", "TLP:CLEAR")
    assert data["identifiers"] == {
        "openalex": "W4388886073",
        "doi": PUBLISHED_DOI,
        "arxiv": "2302.12173",
    }
    assert data["title"].startswith("Not What You've Signed Up For")
    assert data["year"] == 2023
    assert [(v["id"], v["type"]) for v in data["versions"]] == [
        (f"v:{SHORT}@published", "published"),
        (f"v:{SHORT}@arxiv-v2", "preprint"),
    ]


def test_same_identifier_never_adds_a_second_card(
    cli: Run, notes: Path
) -> None:
    cli("intake", "2302.12173")
    status, out, _ = cli(
        "intake", PUBLISHED_DOI, "https://arxiv.org/abs/2302.12173v1"
    )
    assert status == 0
    assert out.count(f"NOTICE: Card '{WORK}' already has this identifier") == 2
    assert card_files(notes) == [f"{SHORT}.yaml"]


def test_existing_card_keeps_its_short_code(cli: Run, notes: Path) -> None:
    # A card made before apostrophes were dropped keeps its short code.
    old = "greshake-2023-not-what-you-ve"
    cli("intake", "2302.12173")
    text = (notes / "sources" / f"{SHORT}.yaml").read_text()
    (notes / "sources" / f"{SHORT}.yaml").unlink()
    (notes / "sources" / f"{old}.yaml").write_text(text.replace(SHORT, old))
    status, out, err = cli("intake", PUBLISHED_DOI)
    assert status == 0, err
    assert f"NOTICE: Card 'w:{old}' already has this identifier" in out
    assert card_files(notes) == [f"{old}.yaml"]
    assert card_data(notes, old)["id"] == f"w:{old}"


def test_unlabeled_intake_uses_highest_level_and_red(
    cli: Run, notes: Path
) -> None:
    cli("intake", "2302.12173")
    data = card_data(notes)
    assert (data["classification"], data["tlp"]) == ("secret", "TLP:RED")


def test_equal_title_without_shared_id_is_only_flagged(
    cli: Run,
    notes: Path,
    fake_http: FakeHttp,
) -> None:
    cli("intake", "2302.12173")
    url = "https://example.org/copy.pdf"
    status, out, err = cli("intake", url)
    assert status == 0
    data = yaml.safe_load(
        next(
            p for p in (notes / "sources").glob("*.yaml") if SHORT not in p.name
        ).read_text()
    )
    assert data["identifiers"] == {"url": url}
    assert "possible_duplicates" not in data
    # A work with the same title but no shared identifier is flagged only.
    fake_http.routes[OPENALEX + "10.5555/twin"] = (
        (
            Path(__file__).parent
            / "fixtures"
            / "http"
            / "openalex-W4388886073.json"
        )
        .read_text()
        .replace("W4388886073", "W1")
        .replace(PUBLISHED_DOI, "10.5555/twin")
        .replace("arxiv.org/abs/2302.12173", "example.org/none")
        .encode()
    )
    status, out, err = cli("intake", "10.5555/twin")
    assert status == 0
    assert "OK: Added card" in out
    assert f"may duplicate '{WORK}'" in err
    assert len(card_files(notes)) == 3


def test_unknown_doi_fails_without_card(cli: Run, notes: Path) -> None:
    status, _, err = cli("intake", "10.5555/unknown")
    assert status == 1
    assert "was not found" in err
    assert not (notes / "sources").exists()


def test_bad_input_fails(cli: Run) -> None:
    status, _, err = cli("intake", "hello")
    assert status == 1
    assert "is not recognized" in err


def test_search_lists_and_adds(cli: Run, notes: Path) -> None:
    status, out, _ = cli(
        "search", "indirect", "prompt", "injection", "--limit", "2"
    )
    assert status == 0
    assert "arXiv:2403.14720  2024  Defending Against Indirect" in out
    assert not (notes / "sources").exists()


# AC3: fetch.


def test_fetch_stores_open_pdf(
    cli: Run, notes: Path, isolated_home: Path
) -> None:
    cli("intake", "2302.12173", "--level", "public")
    status, out, err = cli("fetch")
    assert status == 0, err
    pdf = make_pdf("Not what you have signed up for")
    digest = hashlib.sha256(pdf).hexdigest()
    assert f"OK: Stored 'sha256:{digest}' for '{WORK}'." in out
    assert f"'{ACM_PDF}' returned HTTP 403." in out
    blob = (
        isolated_home
        / "stores"
        / "solo"
        / "blobs"
        / "sha256"
        / digest[:2]
        / digest
    )
    assert blob.read_bytes() == pdf
    data = card_data(notes)
    assert data["status"] == "downloaded"
    preprint = data["versions"][1]
    assert preprint["files"][0]["sha256"] == f"sha256:{digest}"
    assert preprint["files"][0]["source"] == ARXIV_PDF
    assert preprint["files"][0]["media_type"] == "application/pdf"


def test_fetch_without_open_pdf_needs_manual_download(
    cli: Run, notes: Path
) -> None:
    cli("intake", CLOSED_DOI)
    status, out, _ = cli("fetch")
    assert status == 0
    assert "needs a manual download" in out
    data = card_data(notes, "example-2024-closed-access-example-model")
    assert data["status"] == "manual-download"
    status, out, _ = cli("queue")
    assert status == 0
    assert (
        "w:example-2024-closed-access-example-model  "
        "example-2024-closed-access-example-model.pdf  "
        f"https://doi.org/{CLOSED_DOI}" in out
    )


def test_fetch_refuses_non_pdf(
    cli: Run, notes: Path, fake_http: FakeHttp, isolated_home: Path
) -> None:
    cli("intake", "2302.12173")
    fake_http.routes[ARXIV_PDF] = b"<html>%PDF-1.7 trick</html>"
    status, out, _ = cli("fetch")
    assert status == 0
    assert f"'{ARXIV_PDF}' did not return a PDF file." in out
    assert card_data(notes)["status"] == "manual-download"
    assert not (isolated_home / "stores" / "solo").exists()


def test_fetch_network_failure_keeps_status(
    cli: Run, notes: Path, fake_http: FakeHttp
) -> None:
    cli("intake", "2302.12173")
    fake_http.routes[ARXIV_PDF] = NetworkError(
        "Request failed: offline. Retry."
    )
    status, _, err = cli("fetch", WORK)
    assert status == 1
    assert "was not fetched" in err
    assert card_data(notes)["status"] == "candidate"


def test_fetch_unknown_card(cli: Run) -> None:
    status, _, err = cli("fetch", "w:nothing")
    assert status == 1
    assert "were not found" in err


def test_fetch_respects_store_limit(cli: Run, notes: Path) -> None:
    cli("--workspace", "team", "intake", "2302.12173")
    status, _, err = cli("--workspace", "team", "fetch")
    assert status == 1
    assert "accepts level 'restricted'" in err
    assert card_data(notes)["status"] == "candidate"


# AC4: queue and scan.


@pytest.fixture
def waiting(cli: Run, notes: Path, fake_http: FakeHttp) -> None:
    cli("intake", "2302.12173", "--level", "public")
    fake_http.routes[ACM_PDF] = 404
    fake_http.routes[ARXIV_PDF] = 404
    cli("fetch")
    assert card_data(notes)["status"] == "manual-download"


@pytest.mark.usefixtures("waiting")
def test_scan_matches_by_file_name(
    cli: Run, notes: Path, tmp_path: Path
) -> None:
    drop = tmp_path / "drop"
    drop.mkdir()
    (drop / f"{SHORT}@arxiv-v2.pdf").write_bytes(make_pdf("anything"))
    status, out, err = cli("scan", str(drop))
    assert status == 0, err
    assert f"for '{WORK}'." in out
    data = card_data(notes)
    assert data["status"] == "downloaded"
    assert (
        data["versions"][1]["files"][0]["source"]
        == f"scan:{SHORT}@arxiv-v2.pdf"
    )


@pytest.mark.usefixtures("waiting")
def test_scan_matches_by_first_page_title(
    cli: Run, notes: Path, tmp_path: Path
) -> None:
    drop = tmp_path / "drop"
    drop.mkdir()
    title = card_data(notes)["title"]
    (drop / "download (3).pdf").write_bytes(make_pdf(title + " Kai Greshake"))
    status, _, _ = cli("scan", str(drop))
    assert status == 0
    data = card_data(notes)
    assert data["status"] == "downloaded"
    assert data["versions"][0]["files"][0]["source"] == "scan:download (3).pdf"


@pytest.mark.usefixtures("waiting")
def test_scan_lists_what_it_cannot_match(
    cli: Run, notes: Path, tmp_path: Path
) -> None:
    drop = tmp_path / "drop"
    drop.mkdir()
    (drop / "other.pdf").write_bytes(make_pdf("A Different Paper Entirely"))
    (drop / "fake.pdf").write_bytes(b"<html>not a pdf</html>")
    status, _, err = cli("scan", str(drop))
    assert status == 1
    assert (
        "WARNING: File 'fake.pdf' was not stored: it is not a PDF file." in err
    )
    assert "WARNING: File 'other.pdf' was not stored: no card has" in err
    assert card_data(notes)["status"] == "manual-download"


def test_scan_does_not_guess_between_equal_titles(
    cli: Run, notes: Path, tmp_path: Path
) -> None:
    repository = CardRepository(notes)
    cli("intake", "2302.12173")
    (card,) = repository.load_all()
    twin = dataclasses.replace(card, id="w:twin", identifiers={}, versions=[])
    repository.save(twin)
    drop = tmp_path / "drop"
    drop.mkdir()
    (drop / "paper.pdf").write_bytes(make_pdf(card.title))
    status, _, err = cli("scan", str(drop))
    assert status == 1
    assert f"it matches '{WORK}', 'w:twin'" in err


def test_scan_missing_folder(cli: Run, tmp_path: Path) -> None:
    status, _, err = cli("scan", str(tmp_path / "absent"))
    assert status == 1
    assert "was not found" in err


def test_queue_empty(cli: Run) -> None:
    status, out, _ = cli("queue")
    assert status == 0
    assert "No card needs a manual download" in out


# AC5 and R3: requests carry no personal data.


def test_request_headers_are_generic() -> None:
    headers = request_headers("application/json")
    assert headers == {"User-Agent": USER_AGENT, "Accept": "application/json"}
    assert "@" not in USER_AGENT


def test_urllib_client_sends_only_generic_headers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: list[urllib.request.Request] = []

    class Reply(io.BytesIO):
        status = 200
        headers: dict[str, str] = {"Content-Type": "application/json"}  # noqa: RUF012

        def geturl(self) -> str:
            return "https://api.example.invalid/x"

    def fake_open(
        self: object, request: urllib.request.Request, timeout: float
    ) -> Reply:
        sent.append(request)
        return Reply(b"{}")

    monkeypatch.setattr(urllib.request.OpenerDirector, "open", fake_open)
    response = UrllibClient().get(
        "https://api.example.invalid/x", accept="application/json"
    )
    assert response == Response(
        "https://api.example.invalid/x",
        200,
        b"{}",
        {"content-type": "application/json"},
    )
    (request,) = sent
    assert dict(request.header_items()) == {
        "User-agent": USER_AGENT,
        "Accept": "application/json",
    }


@pytest.mark.parametrize(
    "url", ["file:///etc/hosts", "ftp://example.invalid/x"]
)
def test_only_http_urls_are_allowed(url: str) -> None:
    with pytest.raises(NetworkError, match="only http and https"):
        check_url(url)


def test_size_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    class Reply(io.BytesIO):
        status = 200
        headers: dict[str, str] = {}  # noqa: RUF012

        def geturl(self) -> str:
            return "https://example.invalid/big"

    monkeypatch.setattr(
        urllib.request.OpenerDirector,
        "open",
        lambda self, request, timeout: Reply(b"x" * 11),
    )
    with pytest.raises(NetworkError, match="larger than 10 bytes"):
        UrllibClient(max_bytes=10).get("https://example.invalid/big")


def test_fake_http_records_every_request(cli: Run, fake_http: FakeHttp) -> None:
    cli("intake", "2302.12173")
    assert all(url.startswith("https://") for url, _ in fake_http.requests)
    assert not any(
        "mailto" in url or "@" in url for url, _ in fake_http.requests
    )


# Manual-download reasons.


@pytest.mark.parametrize(
    ("acm", "arxiv", "reason"),
    [
        (401, 404, "login-required"),
        (403, 404, "fetch-blocked"),
        (b"<html>sign in</html>", 404, "fetch-blocked"),
        (404, 404, "not-found"),
    ],
)
def test_fetch_records_a_reason(
    cli: Run,
    notes: Path,
    fake_http: FakeHttp,
    acm: object,
    arxiv: object,
    reason: str,
) -> None:
    cli("intake", "2302.12173")
    fake_http.routes[ACM_PDF] = acm
    fake_http.routes[ARXIV_PDF] = arxiv
    cli("fetch")
    data = card_data(notes)
    assert (data["status"], data["manual_reason"]) == (
        "manual-download",
        reason,
    )


def test_closed_work_is_a_paywall(cli: Run, notes: Path) -> None:
    cli("intake", CLOSED_DOI)
    cli("fetch")
    data = card_data(notes, "example-2024-closed-access-example-model")
    assert data["manual_reason"] == "paywall"


def test_mark_manual_and_grouped_queue(
    cli: Run, notes: Path, tmp_path: Path
) -> None:
    cli("intake", CLOSED_DOI)
    cli("intake", "2302.12173")
    status, out, _ = cli(
        "mark-manual",
        "example-2024-closed-access-example-model",
        "--reason",
        "login-required",
        "--note",
        "Needs a library account | tried 2026-12-07",
    )
    assert status == 0
    assert "(login-required)" in out
    status, out, _ = cli("mark-manual", WORK)
    assert "(unspecified)" in out
    markdown = tmp_path / "queue.md"
    status, out, _ = cli("queue", "--markdown", str(markdown))
    assert status == 0
    lines = out.splitlines()
    assert lines[1] == (
        "[login-required] the file needs a login or an institution account"
    )
    assert lines[3] == "    note: Needs a library account | tried 2026-12-07"
    assert lines[4] == "[unspecified] no reason recorded"
    assert lines[-1] == f"OK: Wrote the Markdown list to '{markdown}'."
    text = markdown.read_text()
    assert text.startswith("## Manual downloads\n")
    assert (
        "### `login-required`: the file needs a login or an institution "
        "account (1)" in text
    )
    assert (
        "| `w:example-2024-closed-access-example-model` | "
        "`example-2024-closed-access-example-model.pdf` | "
        f"<https://doi.org/{CLOSED_DOI}> | "
        "A Closed Access Example on Model Evaluation | "
        "Needs a library account \\| tried 2026-12-07 |" in text
    )
    assert "### `unspecified`: no reason recorded (1)" in text


def test_mark_manual_refuses_downloaded_card(cli: Run) -> None:
    cli("intake", "2302.12173")
    cli("fetch")
    status, _, err = cli("mark-manual", WORK, "--reason", "paywall")
    assert status == 1
    assert "its status is 'downloaded'" in err


@pytest.mark.usefixtures("waiting")
def test_scan_clears_the_reason(cli: Run, notes: Path, tmp_path: Path) -> None:
    assert card_data(notes)["manual_reason"] == "not-found"
    drop = tmp_path / "drop"
    drop.mkdir()
    (drop / f"{SHORT}.pdf").write_bytes(make_pdf("x"))
    assert cli("scan", str(drop))[0] == 0
    data = card_data(notes)
    assert data["status"] == "downloaded"
    assert "manual_reason" not in data


# Issue #39: a refused version stays on the card and in the queue.


def test_fetch_keeps_the_blocked_published_version_off_the_card(
    cli: Run, notes: Path
) -> None:
    cli("intake", "2302.12173", "--level", "public")
    assert cli("fetch")[0] == 0
    data = card_data(notes)
    published, preprint = data["versions"]
    assert published["pdf_url"] == ACM_PDF
    # Issue #119: the refusal is local state, not part of the card.
    assert "fetch_status" not in published
    assert published["files"] == []
    assert "fetch_status" not in preprint
    assert preprint["files"]


def test_queue_lists_a_blocked_version_beside_the_preprint(
    cli: Run, notes: Path, tmp_path: Path
) -> None:
    cli("intake", "2302.12173", "--level", "public")
    cli("fetch")
    version = card_data(notes)["versions"][0]
    markdown = tmp_path / "queue.md"
    status, out, _ = cli("queue", "--markdown", str(markdown))
    assert status == 0
    lines = out.splitlines()
    assert lines[1] == (
        "[blocked-version] another version is stored; fetch could not get these"
    )
    assert lines[2].startswith(
        f"  {version['id']}  {SHORT}@{version['label']}.pdf  "
        f"https://doi.org/{PUBLISHED_DOI}  "
    )
    assert lines[3].startswith("    fetch_status: fetch-blocked: ")
    text = markdown.read_text()
    assert "### `blocked-version`: " in text
    assert f"| `{version['id']}` | `{SHORT}@{version['label']}.pdf` |" in text
    assert "| `fetch-blocked` |" in text


def test_scan_of_the_blocked_version_clears_its_status(
    cli: Run, notes: Path, tmp_path: Path
) -> None:
    cli("intake", "2302.12173", "--level", "public")
    cli("fetch")
    label = card_data(notes)["versions"][0]["label"]
    drop = tmp_path / "drop"
    drop.mkdir()
    (drop / f"{SHORT}@{label}.pdf").write_bytes(make_pdf("published"))
    assert cli("scan", str(drop))[0] == 0
    published = card_data(notes)["versions"][0]
    assert "fetch_status" not in published
    assert published["files"]
    status, out, _ = cli("queue")
    assert (status, out.splitlines()[1]) == (
        0,
        "NOTICE: No card needs a manual download.",
    )
