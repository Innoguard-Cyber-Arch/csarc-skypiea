"""Package, check and apply the read-only demo of the public tier.

This implements the publish-the-public-demo ADR on top of
:func:`~csarc_skypiea.public_export.export_public`:

* ``preview`` exports the commit of a clean, current notes checkout into a
  new folder outside any git work tree;
* ``pack`` turns that export into one tar with ``manifest.json``;
* ``check`` downloads the immutable release and verifies it;
* ``publish`` runs the same check, asks the owner again and hands the
  verified folder to a program that the owner keeps outside this repository.

Every failure raises before the apply program runs. Nothing here creates a
release, holds a deploy setting or reads a deploy token, and no function
takes an argument that skips a check.
"""

import hashlib
import io
import json
import os
import re
import subprocess
import tarfile
import tempfile
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from csarc_skypiea.cards import CardRepository
from csarc_skypiea.config import Workspace
from csarc_skypiea.islands import IslandRepository
from csarc_skypiea.public_export import (
    MANIFEST,
    ExportError,
    build_boundary,
    check_boundary,
    check_read_only,
    export_public,
    front_end,
)
from csarc_skypiea.public_filter import public_filter

PACK_MANIFEST = "manifest.json"
PACK_SCHEMA = 1
ISLANDS = "data/islands/"
NOTE_KEYS = (
    "content-commit",
    "tool-commit",
    "export-date",
    "export-manifest-sha256",
)
_COMMIT = re.compile(r"[0-9a-f]{40}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_ORIGIN = re.compile(
    r"(?:https://github\.com/|ssh://git@github\.com/|git@github\.com:)"
    r"([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?/?"
)
# Variables that would point git at another repository, for example in a hook.
_GIT_LOCATION = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_COMMON_DIR",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_NAMESPACE",
)


class DemoError(ExportError):
    """The demo cannot go on; the message says why and what to do."""


@dataclass(frozen=True)
class Notes:
    """The notes checkout that the demo is made from."""

    root: Path
    workspace: Workspace
    local_paths: tuple[str, ...] = ()


@dataclass(frozen=True)
class Release:
    """The three values that name one published version."""

    tag: str
    sha256: str
    repository_id: int


# git and gh.


def _run(argv: list[str], what: str) -> bytes:
    env = {k: v for k, v in os.environ.items() if k not in _GIT_LOCATION}
    env["GIT_NO_REPLACE_OBJECTS"] = "1"
    try:
        done = subprocess.run(  # noqa: S603 - argument list, no shell
            argv, capture_output=True, check=False, env=env
        )
    except OSError as error:
        raise DemoError(
            f"ERROR: Cannot {what}: '{argv[0]}' did not start. Install it."
        ) from error
    if done.returncode != 0:
        lines = done.stderr.decode("utf-8", "replace").strip().splitlines()
        why = lines[-1] if lines else f"exit status {done.returncode}"
        raise DemoError(
            f"ERROR: Cannot {what}: {why}. Fix this, then run the command "
            "again."
        )
    return done.stdout


def git(root: Path, what: str, *args: str) -> str:
    """Run git in ``root`` and return its output."""
    return _run(["git", "-C", str(root), *args], what).decode("utf-8").strip()


def gh(what: str, *args: str) -> bytes:
    """Run the GitHub CLI and return its output."""
    return _run(["gh", *args], what)


def head_commit(root: Path) -> str:
    """Return the commit of a clean checkout at the remote default branch.

    Raises:
        DemoError: ``root`` is not the top of a checkout, has uncommitted or
            untracked files, tracks a link or a submodule, cannot read the
            remote, or is not at the latest commit of the default branch.
    """
    top = git(root, "read the notes checkout", "rev-parse", "--show-toplevel")
    if Path(top).resolve() != root.resolve():
        raise DemoError(
            "ERROR: The notes folder is not the top of a git checkout. Pass "
            "the checkout with '--notes'."
        )
    if git(
        root,
        "read the notes status",
        "status",
        "--porcelain",
        "--untracked-files=all",
    ):
        raise DemoError(
            "ERROR: The notes checkout has uncommitted or untracked files. "
            "Commit or remove them."
        )
    head = git(root, "read the notes commit", "rev-parse", "HEAD")
    listed = git(root, "list the notes files", "ls-tree", "-r", head)
    if any(
        line.startswith(("120000", "160000")) for line in listed.split("\n")
    ):
        raise DemoError(
            "ERROR: The notes commit tracks a link or a submodule, which can "
            "reach files outside the checkout. Replace it with a real file."
        )
    check_latest(root, head)
    return head


def check_latest(root: Path, commit: str) -> None:
    """Fail unless ``commit`` is the latest of the remote default branch."""
    remote = git(
        root, "read the remote default branch", "ls-remote", "origin", "HEAD"
    )
    if remote.split("\t")[0] != commit:
        raise DemoError(
            f"ERROR: The commit '{commit}' is not the latest commit of the "
            "remote default branch. Update the checkout and export again."
        )


# The export.


def export_commit(notes: Notes, commit: str, out: Path, date: str) -> None:
    """Export ``commit`` of the notes checkout into ``out``.

    The export reads a fresh clone, so an ignored or hidden local file of the
    checkout cannot reach the output.
    """
    with tempfile.TemporaryDirectory(prefix="skypiea-notes-") as scratch:
        clone = Path(scratch) / "notes"
        _run(
            [
                "git",
                "clone",
                "--quiet",
                "--no-checkout",
                "--no-hardlinks",
                str(notes.root.resolve()),
                str(clone),
            ],
            "copy the notes checkout",
        )
        git(clone, "check out the notes commit", "checkout", "-q", commit)
        export_public(
            clone,
            notes.workspace,
            out,
            generated=date or None,
            local_paths=_local_paths(notes),
        )
        require_island(clone, out_files(out))


def _local_paths(notes: Notes) -> tuple[str, ...]:
    return (str(notes.root), str(notes.root.resolve()), *notes.local_paths)


def require_island(root: Path, files: Iterable[str]) -> None:
    """Refuse a public tier without a released public island.

    Raises:
        DemoError: No island file is in ``files``.
    """
    if any(name.startswith(ISLANDS) for name in files):
        return
    result = public_filter(root)
    rejected = sum(1 for d in result.rejected if d.kind == "island")
    raise DemoError(
        f"ERROR: No public island is released ({rejected} rejected), so the "
        "demo would be an empty page. Run 'export-public --dry-run' for the "
        "reasons."
    )


def out_files(folder: Path) -> dict[str, bytes]:
    """Return the files of an export folder by relative path.

    Raises:
        DemoError: The folder holds a link, a hidden entry or a special file.
    """
    if not folder.is_dir() or folder.is_symlink():
        raise DemoError(
            f"ERROR: '{folder.name}' is not an export folder. Run 'demo "
            "preview'."
        )
    found: dict[str, bytes] = {}
    for path in sorted(folder.rglob("*")):
        name = path.relative_to(folder).as_posix()
        if path.is_symlink() or path.name.startswith("."):
            raise DemoError(
                f"ERROR: '{name}' is a link or a hidden entry. Export again "
                "into a new folder."
            )
        if path.is_dir():
            continue
        if not path.is_file():
            raise DemoError(
                f"ERROR: '{name}' is not a regular file. Export again into a "
                "new folder."
            )
        found[name] = path.read_bytes()
    return found


def inside_work_tree(path: Path) -> bool:
    """Tell whether ``path`` is in a git work tree or git folder."""
    resolved = path.resolve()
    return any(
        (folder / ".git").exists() or folder.name == ".git"
        for folder in (resolved, *resolved.parents)
    )


def require_outside(path: Path) -> None:
    """Refuse an output path inside a git work tree."""
    if inside_work_tree(path):
        raise DemoError(
            f"ERROR: '{path.name}' is inside a git work tree, where the "
            "export could be committed. Use a folder outside any repository."
        )


def preview(notes: Notes, out: Path, date: str = "") -> dict[str, Any]:
    """Export the latest notes commit to ``out`` and describe the result."""
    require_outside(out)
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        raise DemoError(
            f"ERROR: '{out.name}' is not a new or empty folder. Use another "
            "folder."
        )
    commit = head_commit(notes.root)
    created = not out.exists()
    try:
        export_commit(notes, commit, out, date)
    except DemoError:
        _remove_export(out, created)
        raise
    data = (out / MANIFEST).read_bytes()
    return {
        "content_commit": commit,
        "allowed": json.loads(data)["allowed"],
        "export_manifest_sha256": _digest(data),
    }


def _remove_export(out: Path, created: bool) -> None:
    for path in sorted(out.rglob("*"), reverse=True):
        path.rmdir() if path.is_dir() else path.unlink()
    if created and out.exists():
        out.rmdir()


# The package.


def pack_manifest(files: Mapping[str, bytes]) -> bytes:
    """Return ``manifest.json`` for an export, built from its export list.

    Raises:
        DemoError: The files are not exactly the ones that the export list
            names, or a hash does not match.
    """
    try:
        listed = {
            f["path"]: f["sha256"] for f in json.loads(files[MANIFEST])["files"]
        }
    except (KeyError, ValueError, TypeError) as error:
        raise DemoError(
            f"ERROR: The export has no valid {MANIFEST}. Run 'demo preview'."
        ) from error
    listed[MANIFEST] = _digest(files[MANIFEST])
    wrong = sorted(
        set(files) ^ set(listed)
        | {
            n
            for n in set(files) & set(listed)
            if _digest(files[n]) != listed[n]
        }
    )
    if wrong:
        raise DemoError(
            f"ERROR: '{wrong[0]}' does not match the export list. Export "
            "again into a new folder."
        )
    document = {"schema_version": PACK_SCHEMA, "static_assets": listed}
    return (
        json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True)
        + "\n"
    ).encode("utf-8")


def tar_bytes(files: Mapping[str, bytes]) -> bytes:
    """Return a tar that depends only on the names and contents."""
    buffer = io.BytesIO()
    with tarfile.open(
        fileobj=buffer, mode="w", format=tarfile.PAX_FORMAT
    ) as tar:
        for name in sorted(files):
            info = tarfile.TarInfo(name)
            info.size = len(files[name])
            info.mode = 0o644
            tar.addfile(info, io.BytesIO(files[name]))
    return buffer.getvalue()


def pack(
    notes: Notes, export: Path, out: Path, tool_commit: str
) -> tuple[str, str]:
    """Write the tar of a reviewed export.

    Args:
        notes: The notes checkout that the export came from.
        export: The folder that ``preview`` wrote.
        out: The new tar file, outside any git work tree.
        tool_commit: The full commit of the tool that wrote the export.

    Returns:
        The SHA-256 of the tar and the text of the release notes.

    Raises:
        DemoError: The export no longer matches the latest notes commit, or
            the input or output is not usable. No tar is written.
    """
    if not _COMMIT.fullmatch(tool_commit):
        raise DemoError(
            "ERROR: '--tool-commit' is not a full commit SHA. Pass all 40 "
            "characters."
        )
    require_outside(out)
    if out.exists():
        raise DemoError(f"ERROR: '{out.name}' exists. Use a new file name.")
    files = out_files(export)
    manifest = pack_manifest(files)
    commit = head_commit(notes.root)
    date = _generated(files)
    require_same(notes, commit, date, files)
    data = tar_bytes({**files, PACK_MANIFEST: manifest})
    out.write_bytes(data)
    values = (commit, tool_commit, date, _digest(files[MANIFEST]))
    body = "".join(
        f"{k}: {v}\n" for k, v in zip(NOTE_KEYS, values, strict=True)
    )
    return _digest(data), body


def _generated(files: Mapping[str, bytes]) -> str:
    try:
        return str(json.loads(files["data/index.json"])["generated"])
    except (KeyError, ValueError, TypeError) as error:
        raise DemoError(
            "ERROR: The export has no generation date. Run 'demo preview'."
        ) from error


def require_same(
    notes: Notes, commit: str, date: str, files: Mapping[str, bytes]
) -> None:
    """Fail unless ``files`` are the export of ``commit``, byte for byte."""
    with tempfile.TemporaryDirectory(prefix="skypiea-demo-") as scratch:
        again = Path(scratch) / "site"
        export_commit(notes, commit, again, date)
        if out_files(again) != dict(files):
            raise DemoError(
                f"ERROR: The files are not what this tool exports from "
                f"'{commit}'. Run 'demo preview' again and review it."
            )


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# The check before publishing.


def _safe_member(name: str) -> bool:
    path = PurePosixPath(name)
    return (
        bool(path.parts)
        and not path.is_absolute()
        and path.as_posix() == name
        and "\\" not in name
        and "\0" not in name
        and not any(part.startswith(".") for part in path.parts)
    )


def read_tar(data: bytes) -> dict[str, bytes]:
    """Return the static files of a package, without ``manifest.json``.

    Nothing is extracted by :mod:`tarfile`.

    Raises:
        DemoError: The tar cannot be read, or holds anything but the regular
            files that ``manifest.json`` lists with matching hashes.
    """
    found: dict[str, bytes] = {}
    folded: set[str] = set()
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as tar:
            for member in tar:
                name = member.name
                if not member.isreg() or not _safe_member(name):
                    raise DemoError(
                        f"ERROR: The tar entry '{name}' is a link, a hidden "
                        "or special file, or leaves the folder. Do not "
                        "publish it."
                    )
                if name.casefold() in folded:
                    raise DemoError(
                        f"ERROR: The tar holds '{name}' twice. Do not publish "
                        "it."
                    )
                folded.add(name.casefold())
                stream = tar.extractfile(member)
                found[name] = stream.read() if stream else b""
    except tarfile.TarError as error:
        raise DemoError(
            "ERROR: The asset is not a readable tar. Do not publish it."
        ) from error
    return _listed_only(found)


def _listed_only(found: dict[str, bytes]) -> dict[str, bytes]:
    try:
        document = json.loads(found.pop(PACK_MANIFEST))
        version = document["schema_version"]
        assets = dict(document["static_assets"])
    except (KeyError, ValueError, TypeError) as error:
        raise DemoError(
            f"ERROR: The tar has no valid {PACK_MANIFEST}. Do not publish it."
        ) from error
    if version != PACK_SCHEMA:
        raise DemoError(
            f"ERROR: The {PACK_MANIFEST} schema is not {PACK_SCHEMA}. Use the "
            "tool version that made the release."
        )
    wrong = sorted(
        set(found) ^ set(assets)
        | {
            n
            for n in set(found) & set(assets)
            if _digest(found[n]) != assets[n]
        }
    )
    if wrong:
        raise DemoError(
            f"ERROR: '{wrong[0]}' does not match {PACK_MANIFEST}. Do not "
            "publish it."
        )
    return found


def repository_slug(root: Path, repository_id: int) -> str:
    """Return ``owner/name`` of the private notes repository with this ID."""
    url = git(root, "read the notes origin", "config", "remote.origin.url")
    match = _ORIGIN.fullmatch(url)
    if match is None:
        raise DemoError(
            "ERROR: The notes origin is not a github.com repository. Set the "
            "origin to the content repository."
        )
    slug = match.group(1)
    found = _json(
        gh(
            "read the content repository",
            "api",
            "--hostname",
            "github.com",
            f"repos/{slug}",
        )
    )
    if found.get("id") != repository_id:
        raise DemoError(
            "ERROR: The repository ID does not match the notes origin. Check "
            "'--repository-id' and '--notes'."
        )
    if found.get("private") is not True:
        raise DemoError(
            "ERROR: The content repository is not private. A demo release "
            "belongs only in the private content repository."
        )
    return slug


def _json(data: bytes) -> dict[str, Any]:
    try:
        document = json.loads(data)
    except ValueError:
        document = None
    if not isinstance(document, dict):
        raise DemoError(
            "ERROR: GitHub did not return a JSON object. Run the command again."
        )
    return document


def release_data(slug: str, tag: str) -> tuple[str, dict[str, str]]:
    """Return the asset name and the note values of an immutable release."""
    found = _json(
        gh(
            "read the release",
            "api",
            "--hostname",
            "github.com",
            f"repos/{slug}/releases/tags/{tag}",
        )
    )
    if (
        found.get("tag_name") != tag
        or found.get("draft") is not False
        or found.get("prerelease") is not False
        or found.get("immutable") is not True
    ):
        raise DemoError(
            f"ERROR: The release '{tag}' is a draft or a prerelease, or is not "
            "immutable. Publish an immutable full release."
        )
    assets = found.get("assets") or []
    name = assets[0].get("name", "") if len(assets) == 1 else ""
    if not _NAME.fullmatch(name) or not name.endswith(".tar"):
        raise DemoError(
            f"ERROR: The release '{tag}' does not hold exactly one tar asset. "
            "Make a new release."
        )
    return name, _note_values(str(found.get("body") or ""))


def _note_values(body: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in body.splitlines():
        key, _, value = line.partition(":")
        if key.strip() not in NOTE_KEYS:
            continue
        if key.strip() in values:
            raise DemoError(
                f"ERROR: The release notes give '{key.strip()}' twice. Make "
                "a new release."
            )
        values[key.strip()] = value.strip()
    missing = [k for k in NOTE_KEYS if not values.get(k)]
    if missing or not _COMMIT.fullmatch(values["content-commit"]):
        raise DemoError(
            "ERROR: The release notes lack the lines that 'demo pack' writes. "
            "Make a new release with them."
        )
    return values


def fetch(slug: str, tag: str, name: str, folder: Path) -> bytes:
    """Download the asset and verify the release attestation."""
    repo = f"github.com/{slug}"
    gh("verify the release attestation", "release", "verify", tag, "-R", repo)
    gh(
        "download the release asset",
        "release",
        "download",
        tag,
        "-R",
        repo,
        "--pattern",
        name,
        "--dir",
        str(folder),
    )
    asset = folder / name
    gh(
        "verify the asset attestation",
        "release",
        "verify-asset",
        tag,
        str(asset),
        "-R",
        repo,
    )
    try:
        return asset.read_bytes()
    except OSError as error:
        raise DemoError(
            "ERROR: The release asset was not downloaded. Run the command "
            "again."
        ) from error


def check(notes: Notes, release: Release, site: Path) -> str:
    """Verify a release and write its static files to the new folder ``site``.

    Args:
        notes: The notes checkout at the latest commit.
        release: The tag, tar SHA-256 and repository ID to publish.
        site: A folder that does not exist yet.

    Returns:
        The content commit of the release.

    Raises:
        DemoError: A check fails. ``site`` is not written.
        BoundaryError: The files hold a rejected item, a local path or a
            write control. ``site`` is not to be published.
    """
    if not _NAME.fullmatch(release.tag):
        raise DemoError("ERROR: The tag has unsafe characters. Check '--tag'.")
    if not _SHA256.fullmatch(release.sha256):
        raise DemoError(
            "ERROR: '--sha256' is not 64 lower-case hex characters. Copy the "
            "value that 'demo pack' printed."
        )
    slug = repository_slug(notes.root, release.repository_id)
    name, values = release_data(slug, release.tag)
    with tempfile.TemporaryDirectory(prefix="skypiea-asset-") as scratch:
        data = fetch(slug, release.tag, name, Path(scratch))
    if _digest(data) != release.sha256:
        raise DemoError(
            "ERROR: The asset SHA-256 is not the value of '--sha256'. Do not "
            "publish it."
        )
    files = read_tar(data)
    commit = head_commit(notes.root)
    if values["content-commit"] != commit:
        raise DemoError(
            "ERROR: The release was made from an older or another notes "
            "commit. Make a new release from the latest commit."
        )
    manifest = files.get(MANIFEST, b"")
    if values["export-manifest-sha256"] != _digest(manifest) or values[
        "export-date"
    ] != _generated(files):
        raise DemoError(
            "ERROR: The release notes do not match the export in the tar. "
            "Make a new release."
        )
    require_island(notes.root, files)
    _write(site, files)
    _boundary(notes, site, files)
    require_same(notes, commit, values["export-date"], files)
    return commit


def _write(site: Path, files: Mapping[str, bytes]) -> None:
    try:
        site.mkdir()
        for name, data in sorted(files.items()):
            target = site / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
    except OSError as error:
        raise DemoError(
            "ERROR: Cannot write the verified files. Check the temporary "
            "folder and the file names."
        ) from error


def _boundary(notes: Notes, site: Path, files: Mapping[str, bytes]) -> None:
    root = notes.root
    cards, _ = CardRepository(root).load_valid()
    islands, _ = IslandRepository(root).load_valid()
    boundary = build_boundary(
        public_filter(root), cards, islands, root, _local_paths(notes)
    )
    shell = set(front_end()) & set(files)
    check_boundary(site, sorted(files), boundary, skip=shell)
    check_read_only(
        {
            n: d
            for n, d in files.items()
            if n != MANIFEST and not n.startswith("data/")
        }
    )


# Publishing.


def publish(
    notes: Notes,
    release: Release,
    program: Path,
    confirm: Callable[[str], str],
) -> None:
    """Check a release, ask the owner, then run the apply program.

    Args:
        notes: The notes checkout at the latest commit.
        release: The version to publish.
        program: An executable outside this repository. It gets the verified
            folder as its only argument and holds every deploy setting.
        confirm: Show a question and return the answer.

    Raises:
        DemoError: A check fails, the owner does not type the tag, or the
            program fails.
    """
    if not program.is_file() or not os.access(program, os.X_OK):
        raise DemoError(
            f"ERROR: '{program.name}' is not an executable file. Pass your "
            "apply program with '--apply'."
        )
    with tempfile.TemporaryDirectory(prefix="skypiea-publish-") as scratch:
        site = Path(scratch) / "site"
        commit = check(notes, release, site)
        answer = confirm(
            f"Type the tag '{release.tag}' to publish it to the demo site: "
        )
        if answer.strip() != release.tag:
            raise DemoError(
                "ERROR: The answer is not the tag. Nothing was published."
            )
        # The notes can change while the question waits.
        check_latest(notes.root, commit)
        try:
            done = subprocess.run(  # noqa: S603 - the owner names the program
                [str(program.resolve()), str(site)], check=False
            )
        except OSError as error:
            raise DemoError(
                "ERROR: The apply program did not start. Check its first line "
                "and mode."
            ) from error
        if done.returncode != 0:
            raise DemoError(
                f"ERROR: The apply program failed with status "
                f"{done.returncode}. Check the site before you try again."
            )
