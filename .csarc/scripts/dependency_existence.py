#!/usr/bin/env python3
"""Check that each newly added dependency exists in its public registry.

The check compares the root manifests at the merge base with the working
tree. Only names that are new count; a version change or a removal does not.
Git, path, URL, workspace, and private-registry sources are listed and
skipped. A missing package fails the check. A registry that cannot answer
also fails it, because an unknown answer is not a pass. Without a changed
manifest, the check makes no network request.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from fnmatch import fnmatchcase
from pathlib import Path

REGISTRIES = {
    "pyproject.toml": ("PyPI", "https://pypi.org/pypi/{}/json"),
    "package.json": ("npm", "https://registry.npmjs.org/{}"),
    "go.mod": ("Go module proxy", "https://proxy.golang.org/{}/@latest"),
    "Cargo.toml": ("crates.io", "https://index.crates.io/{}"),
}
NPM_SECTIONS = (
    "dependencies",
    "devDependencies",
    "optionalDependencies",
    "peerDependencies",
)
NPM_LOCAL = (
    "file:",
    "link:",
    "workspace:",
    "git",
    "http",
    "github:",
    "portal:",
)
PEP508 = re.compile(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)\s*(\[[^]]*\])?\s*(@)?")
# Registry name -> skip reason; an empty reason means the name is checked.
Deps = dict[str, str]


def python_deps(text: str) -> Deps:
    """Return the PEP 508 requirements that pyproject.toml declares."""
    data = tomllib.loads(text)
    project = data.get("project", {})
    lines = [*project.get("dependencies", [])]
    lines += data.get("build-system", {}).get("requires", [])
    for group in project.get("optional-dependencies", {}).values():
        lines += group
    for group in data.get("dependency-groups", {}).values():
        # An include-group entry is a table, not a requirement.
        lines += [item for item in group if isinstance(item, str)]
    sources = data.get("tool", {}).get("uv", {}).get("sources", {})
    deps: Deps = {}
    for line in lines:
        match = PEP508.match(line)
        if not match:
            continue
        name = re.sub(r"[-_.]+", "-", match[1]).lower()
        source = sources.get(match[1]) or sources.get(name) or {}
        if isinstance(source, list):
            source = source[0] if source else {}
        if match[3]:
            deps[name] = "direct URL"
        elif source:
            deps[name] = f"{next(iter(source))} source"
        else:
            deps[name] = ""
    return deps


def npm_deps(text: str, npmrc: str = "") -> Deps:
    """Return package.json dependencies; a scoped private registry skips."""
    private = set(re.findall(r"^\s*(@[^:\s]+):registry\s*=", npmrc, re.M))
    data = json.loads(text)
    deps: Deps = {}
    for section in NPM_SECTIONS:
        for key, spec in data.get(section, {}).items():
            spec, name = str(spec), key
            if spec.startswith("npm:"):
                # An alias installs the package named after "npm:".
                target = spec[4:]
                at = target.rfind("@")
                name = target[:at] if at > 0 else target
            if spec.startswith(NPM_LOCAL) or re.match(
                r"[\w.-]+/[\w.-]+$", spec
            ):
                deps[name] = "non-registry source"
            elif name.split("/")[0] in private:
                deps[name] = "private registry"
            else:
                deps[name] = ""
    return deps


def go_deps(text: str, goprivate: str = "") -> Deps:
    """Return go.mod requirements; a local replace or GOPRIVATE skips."""
    text = re.sub(r"//.*", "", text)
    required = re.findall(
        r"^\s*(?:require\s+)?([\w.~/-]+\.[\w.~/-]+)\s+v\S+\s*$", text, re.M
    )
    local = re.findall(
        r"^\s*(?:replace\s+)?([\w.~/-]+)[^=\n]*=>\s*\.", text, re.M
    )
    patterns = [p for p in goprivate.split(",") if p]
    deps: Deps = {}
    for module in required:
        if module in local:
            deps[module] = "path source"
        elif any(
            fnmatchcase("/".join(module.split("/")[: p.count("/") + 1]), p)
            for p in patterns
        ):
            deps[module] = "private registry"
        else:
            deps[module] = ""
    return deps


def rust_deps(text: str) -> Deps:
    """Return Cargo.toml dependencies from every dependency table."""
    data = tomllib.loads(text)
    tables = [data, data.get("workspace", {}), *data.get("target", {}).values()]
    deps: Deps = {}
    for table in tables:
        for section in (
            "dependencies",
            "dev-dependencies",
            "build-dependencies",
        ):
            for key, spec in table.get(section, {}).items():
                spec = spec if isinstance(spec, dict) else {}
                if spec.get("workspace"):
                    continue
                name = spec.get("package", key)
                source = next((s for s in ("git", "path") if s in spec), "")
                if source:
                    deps[name] = f"{source} source"
                elif spec.get("registry", "crates-io") != "crates-io":
                    deps[name] = "private registry"
                else:
                    deps[name] = ""
    return deps


def parse(manifest: str, text: str | None) -> Deps:
    """Parse one manifest text; an absent manifest has no dependencies."""
    if text is None:
        return {}
    if manifest == "pyproject.toml":
        return python_deps(text)
    if manifest == "package.json":
        npmrc = Path(".npmrc")
        return npm_deps(
            text, npmrc.read_text(encoding="utf-8") if npmrc.is_file() else ""
        )
    if manifest == "go.mod":
        return go_deps(text, os.environ.get("GOPRIVATE", ""))
    return rust_deps(text)


def registry_path(manifest: str, name: str) -> str:
    """Return the URL path that names one package in its registry."""
    if manifest == "package.json":
        return urllib.parse.quote(name, safe="@")
    if manifest == "go.mod":
        # The module proxy escapes each upper-case letter as "!" + lower case.
        return re.sub(r"[A-Z]", lambda m: "!" + m[0].lower(), name)
    if manifest == "Cargo.toml":
        # The crates.io sparse index layout.
        name = name.lower()
        size = len(name)
        if size < 3:
            return f"{size}/{name}"
        if size == 3:
            return f"3/{name[0]}/{name}"
        return f"{name[:2]}/{name[2:4]}/{name}"
    return name


def fetch(url: str) -> int:
    """Return the HTTP status of one registry URL."""
    request = urllib.request.Request(  # noqa: S310
        url, headers={"User-Agent": "csarc"}
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:  # noqa: S310
            return response.status
    except urllib.error.HTTPError as error:
        return error.code


def git(*args: str) -> str | None:
    """Return git stdout, or None on failure."""
    done = subprocess.run(  # noqa: S603
        ["git", *args],  # noqa: S607
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return done.stdout if done.returncode == 0 else None


def merge_base(base: str) -> str | None:
    """Resolve the base branch or commit to its merge base with HEAD."""
    base = base or os.environ.get("CSARC_CI_BASE", "")
    if not base:
        head = git(
            "symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD"
        )
        base = (head or "").strip()
    if not base:
        return None
    for ref in (f"refs/remotes/origin/{base}", base):
        found = git("merge-base", ref, "HEAD")
        if found:
            return found.strip()
    raise SystemExit(
        f"ERROR: Unknown base: '{base}' has no merge base with HEAD. "
        "Fetch it or set CSARC_CI_BASE."
    )


def check(base: str, get: Callable[[str], int] = fetch) -> int:
    """Check every newly added dependency; return the exit status."""
    failed = 0
    for manifest, (registry, url) in REGISTRIES.items():
        path = Path(manifest)
        head = path.read_text(encoding="utf-8") if path.is_file() else None
        old = git("show", f"{base}:{manifest}")
        if head == old:
            continue
        try:
            before = parse(manifest, old)
            added = {
                k: v
                for k, v in parse(manifest, head).items()
                if k not in before
            }
        except ValueError as error:
            sys.stderr.write(
                f"ERROR: Cannot read '{manifest}': {error}. Fix its syntax.\n"
            )
            failed = 1
            continue
        for name, reason in sorted(added.items()):
            if reason:
                sys.stdout.write(
                    f"NOTICE: Skipped '{name}' in '{manifest}': {reason}.\n"
                )
                continue
            try:
                status = get(url.format(registry_path(manifest, name)))
                detail = f"HTTP {status}"
            except (OSError, ValueError) as error:
                status, detail = 0, str(error)
            if status in (404, 410):
                sys.stderr.write(
                    f"ERROR: '{name}' in '{manifest}' is not on {registry}: "
                    "the name may be wrong or invented. "
                    "Correct the name or remove the dependency.\n"
                )
                failed = 1
            elif not 200 <= status < 300:
                sys.stderr.write(
                    f"ERROR: {registry} did not answer for '{name}': "
                    f"registry unreachable or failing ({detail}). "
                    "Check the network, then run verification again.\n"
                )
                failed = 1
            else:
                sys.stdout.write(
                    f"OK: '{name}' in '{manifest}' exists on {registry}.\n"
                )
    return failed


def main(argv: list[str] | None = None) -> int:
    """Run the check against the base branch or commit."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base", default="")
    args = parser.parse_args(argv)
    os.chdir(os.environ.get("CSARC_VERIFICATION_SUBJECT_ROOT") or ".")
    found = merge_base(args.base)
    if found is None:
        sys.stdout.write(
            "NOTICE: Dependency existence check skipped: no base branch.\n"
        )
        return 0
    return check(found)


if __name__ == "__main__":
    # Issue #1407: stop on native Windows before any Git or network call.
    if sys.platform == "win32":
        raise SystemExit("ERROR: Native Windows: unsupported. Run in WSL2.")
    raise SystemExit(main())
