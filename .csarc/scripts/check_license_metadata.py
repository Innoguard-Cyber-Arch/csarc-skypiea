#!/usr/bin/env python3
"""Check that project license declarations agree across package ecosystems.

LICENSE is the native source of the license and copyright holder (SPEC-009,
Issue #1071): they are one-time seeds, never saved settings. A LICENSE that
is not one of the CSARC starter texts is product-owned (``custom``), and only
the starter licenses are compared with package manifests.
"""

import json
import runpy
import sys
import tomllib
from pathlib import Path

Manifests = dict[str, dict]
LICENSE_KEYS = ("license", "license-file", "license-files")
READERS = (
    ("pyproject.toml", lambda text: tomllib.loads(text)["project"]),
    ("Cargo.toml", lambda text: tomllib.loads(text)["package"]),
    ("package.json", json.loads),
)


def validate_license_file(path: Path, kind: str, holder: str) -> None:
    """Validate the human-readable license file."""
    text = path.read_text(encoding="utf-8")
    if holder not in text:
        raise ValueError(
            "Bad LICENSE: it lacks copyright_holder. Add the holder to LICENSE."
        )
    if kind == "proprietary":
        if "All rights reserved" not in text:
            raise ValueError(
                "Bad LICENSE: it must reserve all rights. "
                "Add 'All rights reserved'."
            )
        return
    if not text.startswith(f"{kind.split('-')[0]} License"):
        raise ValueError(
            f"Bad LICENSE: it lacks {kind}. Run 'csarc update' to rewrite it."
        )


def manifests(root: Path) -> Manifests:
    """Return the license-bearing table of each present product manifest."""
    return {
        name: read((root / name).read_text(encoding="utf-8"))
        for name, read in READERS
        if (root / name).is_file()
    }


def require_custom(root: Path, found: Manifests) -> None:
    """Accept a missing LICENSE only for a recorded `custom` choice (#1078)."""
    try:
        text = (root / ".csarc/provenance.json").read_text(encoding="utf-8")
        context = json.loads(text)["settings"]["context"]
        custom = context["project_license"] == "custom"
    except (OSError, ValueError, KeyError, TypeError):
        # A raw Copier render: `custom` manifests declare no license.
        custom = bool(found) and not any(
            key in table for table in found.values() for key in LICENSE_KEYS
        )
    if not custom:
        raise ValueError(
            "LICENSE is missing: no custom license. "
            "Run 'csarc update' to add it."
        )


def validate_manifests(found: Manifests, project_license: str) -> None:
    """Validate Python, npm, and Cargo metadata against LICENSE."""
    proprietary = project_license == "proprietary"
    # The expected `license` value of each manifest, in reporting order.
    expected = {
        "pyproject.toml": "LicenseRef-Proprietary"
        if proprietary
        else project_license,
        "package.json": "UNLICENSED" if proprietary else project_license,
        "Cargo.toml": project_license,
    }
    for name, license_value in expected.items():
        table = found.get(name)
        if table is None:
            continue
        if name == "Cargo.toml" and proprietary:
            if table.get("license-file") != "LICENSE" or "license" in table:
                raise ValueError(
                    "Bad Cargo.toml: proprietary mismatch. "
                    "Use only 'license-file'."
                )
        elif table.get("license") != license_value:
            raise ValueError(
                f"Bad {name}: does not match LICENSE. Set 'license' to match."
            )
        if name == "pyproject.toml" and "LICENSE" not in table.get(
            "license-files", []
        ):
            raise ValueError(
                "Bad pyproject.toml: LICENSE unpackaged. "
                "Add it to 'license-files'."
            )
        if (
            name == "package.json"
            and proprietary
            and table.get("private") is not True
        ):
            raise ValueError(
                "Bad package.json: private is not true. Set 'private' to true."
            )


def validate(root: Path) -> None:
    """Reject a missing or contradictory project license declaration."""
    config = Path(__file__).resolve().parent / "csarc_config.py"
    license_facts = runpy.run_path(str(config))["license_facts"]
    if not (root / "LICENSE").is_file():
        return require_custom(root, manifests(root))
    project_license, holder = license_facts(root)
    if project_license == "custom":
        return  # A product-owned license text: CSARC does not interpret it.
    if not isinstance(holder, str) or not holder.strip():
        raise ValueError(
            "Bad LICENSE: it names no copyright holder. Add one to LICENSE."
        )
    validate_license_file(root / "LICENSE", project_license, holder)
    validate_manifests(manifests(root), project_license)


def main() -> int:
    """Validate the current repository."""
    try:
        validate(Path.cwd())
    except (KeyError, OSError, ValueError, tomllib.TOMLDecodeError) as error:
        sys.stderr.write(f"ERROR: {error}\n")
        return 1
    sys.stdout.write("OK: License metadata is synchronized.\n")
    return 0


if __name__ == "__main__":
    # Issue #1407: stop on native Windows before any Git or GitHub call.
    if sys.platform == "win32":
        raise SystemExit("ERROR: Native Windows: unsupported. Run in WSL2.")
    raise SystemExit(main())
