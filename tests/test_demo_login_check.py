"""Tests for ``scripts/demo_login_check.py`` (Issue #217).

No test uses the network: the request is replaced, and every name is made up.
"""

from pathlib import Path

import pytest

from scripts import demo_login_check

HOST = "demo.example.test"
ENV_URL = f"https://{HOST}"


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    (tmp_path / "data" / "islands").mkdir(parents=True)
    (tmp_path / "data" / "index.json").write_text("{}")
    (tmp_path / "data" / "islands" / "a b.json").write_text("{}")
    return {"CSARC_DEMO_URL": ENV_URL, "CSARC_DEMO_EXPORT": str(tmp_path)}


def test_every_data_file_and_the_front_page_are_asked_for(
    env: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    asked: list[str] = []

    def closed(url: str, path: str) -> tuple[int, str]:
        asked.append(path)
        return 403, ""

    monkeypatch.setattr(demo_login_check, "ask", closed)
    assert demo_login_check.main(env) == 0
    assert asked == ["/", "/data/index.json", "/data/islands/a%20b.json"]
    assert capsys.readouterr().out == (
        "PASS demo login: 3 path(s), 0 open, 0 without an answer\n"
    )


def test_one_open_file_fails_and_is_not_named(
    env: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def leaky(url: str, path: str) -> tuple[int, str]:
        return (200, "") if path.endswith("index.json") else (403, "")

    monkeypatch.setattr(demo_login_check, "ask", leaky)
    assert demo_login_check.main(env) == 1
    output = capsys.readouterr().out
    assert "1 open" in output
    assert "index" not in output
    assert "example" not in output


def test_no_answer_is_not_a_pass(
    env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def gone(url: str, path: str) -> tuple[int, str]:
        raise ConnectionError

    monkeypatch.setattr(demo_login_check, "ask", gone)
    assert demo_login_check.main(env) == 1


@pytest.mark.parametrize(
    "change",
    [
        {"CSARC_DEMO_URL": f"http://{HOST}"},
        {"CSARC_DEMO_URL": ""},
        {"CSARC_DEMO_EXPORT": ""},
        {"CSARC_DEMO_EXPORT": "no-such-folder"},
    ],
)
def test_unusable_settings_stop_before_any_request(
    env: dict[str, str], change: dict[str, str]
) -> None:
    assert demo_login_check.main(env | change) == 2


@pytest.mark.parametrize(
    ("status", "location", "expected"),
    [
        (401, "", True),
        (302, "https://login.example.test/x", True),
        (302, "/cdn-cgi/access/login", True),
        (302, "/index.html", False),
        (302, "", False),
        (404, "", False),
        (200, "", False),
    ],
)
def test_only_a_refusal_or_a_login_redirect_is_closed(
    status: int, location: str, expected: bool
) -> None:
    assert demo_login_check.is_closed(HOST, status, location) is expected
