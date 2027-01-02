"""Tests for ``scripts/acceptance_fixtures.py`` (Issue #246).

The invented content is served by a real service behind the stand-in gateway
of the acceptance check tests, and the acceptance check runs against it.
"""

from pathlib import Path

import pytest
from test_acceptance_check import (
    EMAILS,
    TOKENS,
    Verifier,
    gateway_for,
    serve,
)
from test_gui import loopback_only
from test_service_originals import local_store
from test_service_view import LEVELS

from csarc_skypiea.cards import CardRepository
from csarc_skypiea.check import check
from csarc_skypiea.config import Workspace
from csarc_skypiea.islands import IslandRepository
from csarc_skypiea.notes import load_notes
from csarc_skypiea.service import ServiceServer, ServiceSettings
from csarc_skypiea.service_audit import AuditLog
from csarc_skypiea.service_limits import Limiter, Limits
from csarc_skypiea.service_original import Stores
from csarc_skypiea.service_policy import FileRoster, Roster
from csarc_skypiea.service_view import Catalog
from scripts import acceptance_check, acceptance_fixtures

_ = loopback_only


def test_the_content_leaves_nothing_for_the_check_to_skip(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "fixtures"
    assert acceptance_fixtures.main(["--out", str(out)]) == 0
    original = out / acceptance_fixtures.ORIGINAL_NAME
    store = local_store(tmp_path / "store")
    store.put_bytes(original.read_bytes(), level="private")
    audit = AuditLog(tmp_path / "audit.jsonl")
    service = ServiceServer(
        ServiceSettings("127.0.0.1", 0, "cloudflare-access"),
        audit,
        Roster(FileRoster(out / "roster.toml"), {"acceptance": LEVELS}),
        Catalog([(Workspace("acceptance", LEVELS), out / "content")]),
        Limiter(Limits(), log=audit),
        lambda: False,
        Stores(lambda _: [store]),
        verifier=Verifier(),  # ty: ignore[invalid-argument-type]
    )
    service_log = tmp_path / "service.log"
    service_log.write_text("GET /api/me 200\n")
    capsys.readouterr()
    for url in serve(service):
        for front in serve(gateway_for(url)):
            settings = {
                "URL": front,
                "DIRECT_URL": url,
                "ROSTER": str(out / "roster.toml"),
                "AUDIT_LOG": str(audit.path),
                "SERVICE_LOG": str(service_log),
                "EXPECT_STALE": "false",
                "RATE_REQUESTS": "200",
                **{f"TOKEN_{r.upper()}": t for r, t in TOKENS.items()},
            }
            acceptance_check.main(
                {f"CSARC_ACCEPTANCE_{k}": v for k, v in settings.items()}
            )
    lines = capsys.readouterr().out.splitlines()
    assert [s for s in lines if s.startswith("FAIL")] == []
    assert [s for s in lines if s.startswith("SKIP")] == [
        "SKIP hidden admins: no other account sees more, so nothing is proven"
    ]
    for role in ("developers", "testers", "users"):
        assert any(s.startswith(f"PASS hidden {role}") for s in lines)
    assert EMAILS["users"] in (out / "roster.toml").read_text()


def test_the_content_passes_the_content_check(tmp_path: Path) -> None:
    out = tmp_path / "fixtures"
    assert acceptance_fixtures.main(["--out", str(out)]) == 0
    content = out / "content"
    cards, card_problems = CardRepository(content).load_valid()
    notes, note_problems = load_notes(content)
    islands, island_problems = IslandRepository(content).load_valid()
    report = check(
        cards,
        notes,
        LEVELS,
        [],
        store_mode="skip",
        problems=[*card_problems, *note_problems, *island_problems],
        islands=islands,
    )
    assert report.errors == []
    assert len(cards) == len(notes) == len(islands) == 3


def test_a_member_address_replaces_the_invented_one(tmp_path: Path) -> None:
    out = tmp_path / "fixtures"
    pair = "users=tester@example.org"
    assert acceptance_fixtures.main(["--out", str(out), "--member", pair]) == 0
    roster = (out / "roster.toml").read_text()
    assert '[users."tester@example.org"]' in roster
    assert "users@example.test" not in roster


@pytest.mark.parametrize(
    "extra",
    [
        ["--member", "root=a@example.org"],
        ["--member", 'users=a"@example.org'],
        ["--member", "users=admins@example.test"],
        ["--workspace", "Bad Name"],
    ],
)
def test_wrong_arguments_write_nothing(
    tmp_path: Path, extra: list[str]
) -> None:
    out = tmp_path / "fixtures"
    assert acceptance_fixtures.main(["--out", str(out), *extra]) == 2
    assert not out.exists()


def test_a_folder_with_files_is_not_touched(tmp_path: Path) -> None:
    (tmp_path / "keep.txt").write_text("keep")
    assert acceptance_fixtures.main(["--out", str(tmp_path)]) == 2
    assert [p.name for p in tmp_path.iterdir()] == ["keep.txt"]
