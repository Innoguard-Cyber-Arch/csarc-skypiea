"""Checks of the container files that need no container engine."""

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


def test_base_image_is_pinned_by_digest() -> None:
    lines = (ROOT / "Dockerfile").read_text(encoding="utf-8").splitlines()
    images = [line.split()[1] for line in lines if line.startswith("FROM ")]
    assert images
    for image in images:
        assert image == "base" or re.search(r"@sha256:[0-9a-f]{64}$", image)


def test_service_listens_on_host_loopback_only() -> None:
    text = (ROOT / "compose.yaml").read_text(encoding="utf-8")
    service = yaml.safe_load(text)["services"]["login"]
    command = service["command"]
    assert command[command.index("--listen") + 1] == "127.0.0.1"
    assert service["network_mode"] == "host"
    assert "ports" not in service
    assert "env_file" not in service
