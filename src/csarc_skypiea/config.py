"""Load and validate the csarc-skypiea configuration file.

The configuration lives outside every repository, by default at
``~/.config/csarc-skypiea/config.toml``. The ``CSARC_SKYPIEA_CONFIG``
environment variable replaces that path. Validation collects every problem
and reports all of them at once, each with its location.
"""

import os
import re
import tomllib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from csarc_skypiea.service_content import (
    DEFAULT_BRANCH as DEFAULT_CONTENT_BRANCH,
)
from csarc_skypiea.service_content import (
    ContentError,
    check_branch,
    check_interval,
)
from csarc_skypiea.service_limits import Limits, check_limits

CONFIG_ENV = "CSARC_SKYPIEA_CONFIG"
DEFAULT_CONFIG_PATH = "~/.config/csarc-skypiea/config.toml"
STORE_KINDS = ("local", "s3")
SECRET_PREFIXES = ("keychain:", "env:")
TLP_LABELS = (
    "TLP:CLEAR",
    "TLP:GREEN",
    "TLP:AMBER",
    "TLP:AMBER+STRICT",
    "TLP:RED",
)
DEFAULT_CACHE_PATH = "~/.cache/csarc-skypiea"
DEFAULT_SERVICE_LISTEN = "127.0.0.1"
SERVICE_IDENTITY_HEADERS = "trusted-headers"
# The same headers, and the Cloudflare Access token must verify as well.
SERVICE_IDENTITY_ACCESS = "cloudflare-access"
SERVICE_IDENTITIES = (SERVICE_IDENTITY_HEADERS, SERVICE_IDENTITY_ACCESS)
# Only a team domain of the provider: the keys are fetched from this host.
_TEAM_DOMAIN = re.compile(r"[a-z0-9-]+\.cloudflareaccess\.com")
_AUDIENCE = re.compile(r"[A-Za-z0-9_-]{1,128}")
DEFAULT_SERVICE_PORT = 8080
# A ``Host`` header value: a name or a bracketed address, and maybe a port.
_HOST_VALUE = re.compile(
    r"(?:\[[0-9A-Fa-f:.]+\]|[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*)(?::\d{1,5})?"
)
MAX_PORT = 65535
DEFAULT_CACHE_BYTES = 5 * 1024**3
_BARE_KEY = re.compile(r"[A-Za-z0-9_-]+")
# A level name; it cannot hold a path, a setting, or a credential reference.
_LEVEL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,39}")


@dataclass(frozen=True)
class ConfigIssue:
    """One problem in the configuration file.

    Attributes:
        location: The TOML key path, or ``line N, column M`` for a syntax
            error.
        message: What is wrong at that location.
    """

    location: str
    message: str

    def __str__(self) -> str:
        """Return the issue as ``location: message``."""
        return f"{self.location}: {self.message}"


class ConfigError(Exception):
    """The configuration file is missing or invalid."""

    def __init__(self, path: Path, issues: Sequence[ConfigIssue]) -> None:
        """Store every issue found in ``path``."""
        self.path = path
        self.issues = tuple(issues)
        count = len(self.issues)
        noun = "problem" if count == 1 else "problems"
        super().__init__(
            f"Configuration '{path}' is not valid: {count} {noun} found. "
            "Fix each listed problem."
        )


class WorkspaceError(Exception):
    """The requested workspace cannot be selected."""


@dataclass(frozen=True)
class CacheConfig:
    """The local cache for blobs read from remote stores.

    Attributes:
        path: The cache folder.
        max_bytes: The most bytes the cache keeps; older blobs go first.
    """

    path: Path = field(
        default_factory=lambda: Path(DEFAULT_CACHE_PATH).expanduser()
    )
    max_bytes: int = DEFAULT_CACHE_BYTES


@dataclass(frozen=True)
class ServiceConfig:
    """The read-only login service started by ``serve``.

    Attributes:
        listen: The address to listen on. Only a loopback address by
            default; any other address needs an explicit flag on ``serve``.
        port: The port to listen on.
        hosts: The ``Host`` values the service answers. Empty means the
            loopback names with the port it listens on.
        identity: How the service learns who asks. ``trusted-headers``: the
            gateway on this machine sends the verified email and role in
            headers. ``cloudflare-access``: the same, and the Access token of
            the request must verify too. ``None`` while it is not set; the
            service does not start without it.
        access_team_domain: The Access team domain; set only with
            ``cloudflare-access``.
        access_audience: The audience tag of the Access application; set
            only with ``cloudflare-access``.
        roster: The file with the users, their roles and the ceiling each
            role grants per workspace. ``None`` while it is not set; a user
            then sees nothing.
        audit_log: The append-only file of the audit chain. ``None`` while
            it is not set; the service then provides no original.
        content_branch: The branch of the content repository the service
            follows; only that branch is fetched.
        content_interval: Seconds between content updates, 60 to 86400.
            ``None`` means ``serve`` does not update content by itself.
        limits: How much one user and all users may take; the cautious
            defaults when ``[service.limits]`` is not set.
    """

    listen: str = DEFAULT_SERVICE_LISTEN
    port: int = DEFAULT_SERVICE_PORT
    identity: str | None = None
    roster: Path | None = None
    audit_log: Path | None = None
    content_branch: str = DEFAULT_CONTENT_BRANCH
    content_interval: int | None = None
    limits: Limits = field(default_factory=Limits)
    hosts: tuple[str, ...] = ()
    access_team_domain: str = ""
    access_audience: str = ""


@dataclass(frozen=True)
class LocalStoreConfig:
    """A content store in a local folder."""

    name: str
    max_level: str
    path: Path
    primary: bool = False
    kind: str = field(default="local", init=False)


@dataclass(frozen=True)
class S3StoreConfig:
    """A content store in S3-compatible storage."""

    name: str
    max_level: str
    endpoint: str
    bucket: str
    credentials: str
    primary: bool = False
    region: str = "auto"
    kind: str = field(default="s3", init=False)


type StoreConfig = LocalStoreConfig | S3StoreConfig


@dataclass(frozen=True)
class RagConfig:
    """The RAG collections of one workspace and their level limit."""

    collections: tuple[str, ...]
    max_level: str


@dataclass(frozen=True)
class Workspace:
    """One workspace: an identity or a team.

    Attributes:
        name: The workspace name from ``[workspaces.<name>]``.
        classification: The ordered levels, lowest first.
        notes: The note repositories.
        stores: The store names, in read order.
        rag: The RAG settings, if any.
        path: The local folder of the workspace, if any. A personal folder
            needs no Git repository.
    """

    name: str
    classification: tuple[str, ...]
    notes: tuple[str, ...] = ()
    stores: tuple[str, ...] = ()
    rag: RagConfig | None = None
    path: Path | None = None


@dataclass(frozen=True)
class WorkspacePolicy:
    """What a workspace allows across workspaces. Anything else is denied."""

    read_manifest_from: tuple[str, ...] = ()
    send_manifest_to: tuple[str, ...] = ()
    send_tlp: tuple[str, ...] = ()


@dataclass(frozen=True)
class Config:
    """A validated configuration."""

    path: Path
    default_workspace: str | None
    workspaces: Mapping[str, Workspace]
    stores: Mapping[str, StoreConfig]
    policies: Mapping[str, WorkspacePolicy]
    cache: CacheConfig = field(default_factory=CacheConfig)
    default_workspaces: tuple[str, ...] = ()
    service: ServiceConfig = field(default_factory=ServiceConfig)

    def select_workspaces(
        self, requested: Sequence[str] | None = None
    ) -> tuple[Workspace, ...]:
        """Return the workspaces to mount, in the order given.

        ``requested`` is the repeated ``--workspace``. Without it, the
        ``default_workspaces`` list mounts together; without that list, the
        one :meth:`select_workspace` returns. Mounting only lets commands
        look at several workspaces; it adds no exchange permission.

        Raises:
            WorkspaceError: No workspace is selected, one is unknown, or one
                is named twice.
        """
        if requested:
            names = tuple(requested)
        elif self.default_workspaces:
            names = self.default_workspaces
        else:
            return (self.select_workspace(None),)
        for index, name in enumerate(names):
            if name in names[:index]:
                raise WorkspaceError(
                    f"Workspace '{name}' is named twice: mount each "
                    "workspace once. Remove the duplicate."
                )
        return tuple(self.select_workspace(name) for name in names)

    def allows_manifest_read(self, reader: str, source: str) -> bool:
        """Return whether ``reader`` may read the manifest of ``source``.

        Both policies must allow it. A workspace without a policy allows
        nothing. Mounting two workspaces together never changes the answer.
        """
        if reader == source:
            return True
        mine = self.policies.get(reader, WorkspacePolicy())
        theirs = self.policies.get(source, WorkspacePolicy())
        return (
            source in mine.read_manifest_from
            and reader in theirs.send_manifest_to
        )

    def select_workspace(self, requested: str | None = None) -> Workspace:
        """Return the requested workspace, or the default one.

        Raises:
            WorkspaceError: No workspace is selected, or it is unknown.
        """
        name = requested or self.default_workspace
        if name is None:
            raise WorkspaceError(
                "No workspace selected: the configuration has no "
                "'default_workspace'. Pass '--workspace NAME' or set "
                "'default_workspace'."
            )
        if name not in self.workspaces:
            known = ", ".join(f"'{n}'" for n in self.workspaces) or "none"
            raise WorkspaceError(
                f"Workspace '{name}' is unknown: the configuration does not "
                f"define it. Use one of these workspaces: {known}."
            )
        return self.workspaces[name]

    def stores_for(self, workspace: Workspace) -> tuple[StoreConfig, ...]:
        """Return the stores of ``workspace`` in read order."""
        return tuple(self.stores[name] for name in workspace.stores)


def config_path(env: Mapping[str, str] | None = None) -> Path:
    """Return the configuration path from the environment or the default."""
    env = os.environ if env is None else env
    raw = env.get(CONFIG_ENV) or DEFAULT_CONFIG_PATH
    return Path(raw).expanduser()


def parse_levels(text: str) -> tuple[str, ...]:
    """Return the levels of a comma-separated list, lowest first.

    The list accepts only level names: letters, digits, ``.``, ``_``, and
    ``-``. A path, a ``key=value`` setting, or a credential reference is
    refused.

    Raises:
        ValueError: An item is empty, is not a level name, or repeats.
    """
    levels = tuple(item.strip() for item in text.split(","))
    for index, level in enumerate(levels):
        if not _LEVEL_NAME.fullmatch(level):
            raise ValueError(
                f"'{level}' is not a level name: a level has only letters, "
                "digits, '.', '_', and '-'. List only level names."
            )
        if level in levels[:index]:
            raise ValueError(
                f"level '{level}' is listed twice: each level is listed "
                "once. Remove the duplicate."
            )
    return levels


def levels_config(levels: Sequence[str], name: str) -> Config:
    """Return a configuration that has only one workspace and its levels.

    The workspace has no store, no notes repository, and no policy.
    ``check --levels`` uses it, so CI needs no configuration file.
    """
    workspace = Workspace(name, tuple(levels))
    return Config(Path(), name, {name: workspace}, {}, {})


def load_config(path: Path | None = None) -> Config:
    """Read and validate the configuration file.

    Args:
        path: The file to read. ``None`` means :func:`config_path`.

    Raises:
        ConfigError: The file is missing, is not TOML, or is not valid. The
            error lists every problem.
    """
    path = config_path() if path is None else path
    try:
        with path.open("rb") as handle:
            data = tomllib.load(handle)
    except FileNotFoundError:
        issue = ConfigIssue(
            "file",
            f"not found. Create it or set '{CONFIG_ENV}' to its path",
        )
        raise ConfigError(path, [issue]) from None
    except tomllib.TOMLDecodeError as error:
        issue = ConfigIssue(
            f"line {error.lineno}, column {error.colno}", error.msg
        )
        raise ConfigError(path, [issue]) from None
    return parse_config(data, path)


def parse_config(data: Mapping[str, Any], path: Path) -> Config:
    """Validate parsed TOML data and build a :class:`Config`.

    Raises:
        ConfigError: The data is not valid. The error lists every problem.
    """
    return _Validator(path).run(data)


def _key(prefix: str, name: str) -> str:
    """Append ``name`` to a dotted TOML key path, quoted if needed."""
    part = name if _BARE_KEY.fullmatch(name) else f'"{name}"'
    return f"{prefix}.{part}" if prefix else part


class _Validator:
    """Collect every configuration problem before failing."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.issues: list[ConfigIssue] = []
        # Names of every store table, valid or not, so that one broken store
        # does not also produce "not defined" issues where it is used.
        self.declared_stores: set[str] = set()

    def add(self, where: str, message: str) -> None:
        self.issues.append(ConfigIssue(where, message))

    def run(self, data: Mapping[str, Any]) -> Config:
        self.known(
            data,
            "",
            (
                "default_workspace",
                "default_workspaces",
                "workspaces",
                "stores",
                "policy",
                "cache",
                "service",
            ),
        )
        cache = self.cache(self.table(data.get("cache", {}), "cache"))
        service = self.service(self.table(data.get("service", {}), "service"))
        stores = self.stores(self.table(data.get("stores", {}), "stores"))
        workspaces = self.workspaces(
            self.table(data.get("workspaces", {}), "workspaces"), stores
        )
        default = data.get("default_workspace")
        if default is not None:
            default = self.string(default, "default_workspace")
            if default is not None and default not in workspaces:
                self.add(
                    "default_workspace",
                    f"workspace '{default}' is not defined in [workspaces]",
                )
        defaults: tuple[str, ...] = ()
        if "default_workspaces" in data:
            defaults = self.strings(
                data["default_workspaces"],
                "default_workspaces",
                check=lambda name, at: self.workspace_listed(
                    name, at, workspaces
                ),
            )
            if not defaults and isinstance(data["default_workspaces"], list):
                self.add("default_workspaces", "must list at least one name")
            if "default_workspace" in data:
                self.add(
                    "default_workspaces",
                    "cannot be set together with 'default_workspace': "
                    "set only one of them",
                )
        policies = self.policies(
            self.table(data.get("policy", {}), "policy"), workspaces
        )
        if self.issues:
            raise ConfigError(self.path, self.issues)
        return Config(
            self.path,
            default,
            workspaces,
            stores,
            policies,
            cache,
            defaults,
            service,
        )

    def workspace_listed(
        self, name: str, where: str, workspaces: Mapping[str, Workspace]
    ) -> None:
        if name not in workspaces:
            self.add(
                where, f"workspace '{name}' is not defined in [workspaces]"
            )

    def cache(self, raw: Mapping[str, Any]) -> CacheConfig:
        self.known(raw, "cache", ("path", "max_bytes"))
        result = CacheConfig()
        if "path" in raw:
            text = self.string(raw["path"], "cache.path")
            path = Path(text).expanduser() if text else None
            if path is not None and not path.is_absolute():
                self.add(
                    "cache.path", "must be an absolute path or start with '~'"
                )
            elif path is not None:
                result = CacheConfig(path, result.max_bytes)
        if "max_bytes" in raw:
            size = raw["max_bytes"]
            if (
                isinstance(size, int)
                and not isinstance(size, bool)
                and size > 0
            ):
                result = CacheConfig(result.path, size)
            else:
                self.add("cache.max_bytes", "must be a positive integer")
        return result

    def service(self, raw: Mapping[str, Any]) -> ServiceConfig:
        self.known(
            raw,
            "service",
            (
                "listen",
                "port",
                "hosts",
                "identity",
                "access_team_domain",
                "access_audience",
                "roster",
                "audit_log",
                "content_branch",
                "content_interval",
                "limits",
            ),
        )
        listen = DEFAULT_SERVICE_LISTEN
        port = DEFAULT_SERVICE_PORT
        if "listen" in raw:
            listen = self.string(raw["listen"], "service.listen") or listen
        if "port" in raw:
            value = raw["port"]
            if (
                isinstance(value, int)
                and not isinstance(value, bool)
                and 1 <= value <= MAX_PORT
            ):
                port = value
            else:
                self.add("service.port", f"must be a port from 1 to {MAX_PORT}")
        identity = self.service_identity(raw)
        roster = self.service_path(raw, "roster")
        audit = self.service_path(raw, "audit_log")
        branch, interval = self.service_content(raw)
        limits = self.service_limits(raw)
        return ServiceConfig(
            listen,
            port,
            identity,
            roster,
            audit,
            branch,
            interval,
            limits,
            self.service_hosts(raw),
            *self.service_access(raw, identity),
        )

    def service_hosts(self, raw: Mapping[str, Any]) -> tuple[str, ...]:
        if "hosts" not in raw:
            return ()

        def check(text: str, at: str) -> None:
            if not _HOST_VALUE.fullmatch(text):
                self.add(at, "must be 'name' or 'name:port', without a scheme")

        hosts = self.strings(raw["hosts"], "service.hosts", check=check)
        if raw["hosts"] == []:
            self.add("service.hosts", "must list at least one host")
        return hosts

    def service_identity(self, raw: Mapping[str, Any]) -> str | None:
        if "identity" not in raw:
            return None
        text = self.string(raw["identity"], "service.identity")
        if text and text not in SERVICE_IDENTITIES:
            names = " or ".join(f"'{name}'" for name in SERVICE_IDENTITIES)
            self.add("service.identity", f"must be {names}")
            return None
        return text or None

    def service_access(
        self, raw: Mapping[str, Any], identity: str | None
    ) -> tuple[str, str]:
        found: list[str] = []
        for name, pattern, what in (
            ("access_team_domain", _TEAM_DOMAIN, "<team>.cloudflareaccess.com"),
            ("access_audience", _AUDIENCE, "the audience tag"),
        ):
            where = f"service.{name}"
            text = self.string(raw[name], where) if name in raw else None
            if identity != SERVICE_IDENTITY_ACCESS:
                # Set but unused would look like a check that is not made.
                if name in raw:
                    self.add(
                        where,
                        f"needs identity = '{SERVICE_IDENTITY_ACCESS}'",
                    )
            elif name not in raw:
                self.add(where, f"is required: {what}")
            elif text and not pattern.fullmatch(text):
                self.add(where, f"must be {what}")
            found.append(text or "")
        return found[0], found[1]

    def service_limits(self, raw: Mapping[str, Any]) -> Limits:
        if "limits" not in raw:
            return Limits()
        table = self.table(raw["limits"], "service.limits")
        limits, problems = check_limits(table)
        for name, message in problems:
            self.add(f"service.limits.{name}", message)
        return limits

    def service_content(self, raw: Mapping[str, Any]) -> tuple[str, int | None]:
        branch = DEFAULT_CONTENT_BRANCH
        interval: int | None = None
        if "content_branch" in raw:
            text = self.string(raw["content_branch"], "service.content_branch")
            if text:
                try:
                    branch = check_branch(text)
                except ContentError as error:
                    self.add("service.content_branch", str(error))
        if "content_interval" in raw:
            try:
                interval = check_interval(raw["content_interval"])
            except ContentError as error:
                self.add("service.content_interval", str(error))
        return branch, interval

    def service_path(self, raw: Mapping[str, Any], name: str) -> Path | None:
        if name not in raw:
            return None
        where = f"service.{name}"
        text = self.string(raw[name], where)
        path = Path(text).expanduser() if text else None
        if path is not None and not path.is_absolute():
            self.add(where, "must be an absolute path or start with '~'")
            return None
        return path

    # Value checks. Each returns None and records an issue on failure.

    def table(self, value: object, where: str) -> dict[str, Any]:
        if isinstance(value, dict):
            return value
        self.add(where or "top level", "must be a table")
        return {}

    def known(
        self, table: Mapping[str, Any], where: str, allowed: Sequence[str]
    ) -> None:
        for name in table:
            if name not in allowed:
                expected = ", ".join(f"'{a}'" for a in allowed)
                self.add(_key(where, name), f"unknown key; expected {expected}")

    def string(self, value: object, where: str) -> str | None:
        if isinstance(value, str) and value:
            return value
        self.add(where, "must be a non-empty string")
        return None

    def strings(
        self,
        value: object,
        where: str,
        *,
        check: Callable[[str, str], None] | None = None,
    ) -> tuple[str, ...]:
        if not isinstance(value, list):
            self.add(where, "must be a list of strings")
            return ()
        result: list[str] = []
        for index, item in enumerate(value):
            at = f"{where}[{index}]"
            text = self.string(item, at)
            if text is None:
                continue
            if text in result:
                self.add(at, f"duplicate value '{text}'")
                continue
            if check is not None:
                check(text, at)
            result.append(text)
        return tuple(result)

    def boolean(self, value: object, where: str) -> bool:
        if isinstance(value, bool):
            return value
        self.add(where, "must be true or false")
        return False

    def level(
        self, value: object, where: str, levels: Sequence[str]
    ) -> str | None:
        text = self.string(value, where)
        if text is not None and levels and text not in levels:
            expected = ", ".join(f"'{lv}'" for lv in levels)
            self.add(where, f"level '{text}' is not one of {expected}")
        return text

    # Sections.

    def stores(self, section: Mapping[str, Any]) -> dict[str, StoreConfig]:
        result: dict[str, StoreConfig] = {}
        self.declared_stores.update(section)
        for name, raw in section.items():
            where = _key("stores", name)
            store = self.store(name, self.table(raw, where), where)
            if store is not None:
                result[name] = store
        return result

    def store(
        self, name: str, raw: Mapping[str, Any], where: str
    ) -> StoreConfig | None:
        before = len(self.issues)
        kind = raw.get("kind")
        if kind not in STORE_KINDS:
            expected = ", ".join(f"'{k}'" for k in STORE_KINDS)
            self.add(_key(where, "kind"), f"must be one of {expected}")
            return None
        common = ("kind", "max_level", "primary")
        specific = (
            ("path",)
            if kind == "local"
            else (
                "endpoint",
                "bucket",
                "credentials",
            )
        )
        optional = ("region",) if kind == "s3" else ()
        self.known(raw, where, (*common, *specific, *optional))
        values = {
            key: self.string(raw.get(key), _key(where, key))
            for key in ("max_level", *specific)
        }
        primary = self.boolean(
            raw.get("primary", False), _key(where, "primary")
        )
        region = "auto"
        if kind == "s3" and "region" in raw:
            region = self.string(raw["region"], _key(where, "region")) or "auto"
        credentials = values.get("credentials")
        if credentials and not credentials.startswith(SECRET_PREFIXES):
            self.add(
                _key(where, "credentials"),
                "must be a reference such as 'keychain:<item>' or "
                "'env:<variable>', not the secret itself",
            )
            values["credentials"] = None
        path: Path | None = None
        raw_path = values.get("path")
        if kind == "local" and raw_path is not None:
            path = Path(raw_path).expanduser()
            if not path.is_absolute():
                self.add(
                    _key(where, "path"),
                    "must be an absolute path or start with '~'",
                )
                path = None
        if len(self.issues) > before:
            return None
        max_level = str(values["max_level"])
        if path is not None:
            return LocalStoreConfig(name, max_level, path, primary)
        return S3StoreConfig(
            name,
            max_level,
            str(values["endpoint"]),
            str(values["bucket"]),
            str(values["credentials"]),
            primary,
            region,
        )

    def workspaces(
        self, section: Mapping[str, Any], stores: Mapping[str, StoreConfig]
    ) -> dict[str, Workspace]:
        result: dict[str, Workspace] = {}
        for name, raw in section.items():
            where = _key("workspaces", name)
            workspace = self.workspace(
                name, self.table(raw, where), where, stores
            )
            if workspace is not None:
                result[name] = workspace
        return result

    def workspace(
        self,
        name: str,
        raw: Mapping[str, Any],
        where: str,
        stores: Mapping[str, StoreConfig],
    ) -> Workspace | None:
        self.known(
            raw, where, ("classification", "notes", "stores", "rag", "path")
        )
        path = self.folder(raw, where)
        at = _key(where, "classification")
        levels = self.strings(raw.get("classification"), at)
        if not levels and isinstance(raw.get("classification"), list):
            self.add(at, "must list at least one level")
        notes = self.strings(raw.get("notes", []), _key(where, "notes"))

        def store_exists(store: str, at: str) -> None:
            if store not in self.declared_stores:
                self.add(at, f"store '{store}' is not defined in [stores]")
            elif (
                levels
                and store in stores
                and stores[store].max_level not in levels
            ):
                self.add(
                    at,
                    f"store '{store}' has max_level "
                    f"'{stores[store].max_level}', which is not a level of "
                    f"this workspace",
                )

        names = self.strings(
            raw.get("stores", []), _key(where, "stores"), check=store_exists
        )
        rag = None
        if "rag" in raw:
            rag = self.rag(
                self.table(raw["rag"], _key(where, "rag")), where, levels
            )
        return Workspace(name, levels, notes, names, rag, path)

    def folder(self, raw: Mapping[str, Any], where: str) -> Path | None:
        if "path" not in raw:
            return None
        at = _key(where, "path")
        text = self.string(raw["path"], at)
        if text is None:
            return None
        path = Path(text).expanduser()
        if not path.is_absolute():
            self.add(at, "must be an absolute path or start with '~'")
            return None
        return path

    def rag(
        self, raw: Mapping[str, Any], parent: str, levels: Sequence[str]
    ) -> RagConfig | None:
        where = _key(parent, "rag")
        self.known(raw, where, ("collections", "max_level"))
        collections = self.strings(
            raw.get("collections", []), _key(where, "collections")
        )
        max_level = self.level(
            raw.get("max_level"), _key(where, "max_level"), levels
        )
        if max_level is None:
            return None
        return RagConfig(collections, max_level)

    def policies(
        self, section: Mapping[str, Any], workspaces: Mapping[str, Workspace]
    ) -> dict[str, WorkspacePolicy]:
        def workspace_exists(name: str, at: str) -> None:
            if name not in workspaces:
                self.add(at, f"workspace '{name}' is not defined")

        def tlp_known(label: str, at: str) -> None:
            if label not in TLP_LABELS:
                expected = ", ".join(f"'{t}'" for t in TLP_LABELS)
                self.add(at, f"'{label}' is not one of {expected}")

        result: dict[str, WorkspacePolicy] = {}
        for name, raw in section.items():
            where = _key("policy", name)
            workspace_exists(name, where)
            entry = self.table(raw, where)
            self.known(entry, where, ("allow",))
            at = _key(where, "allow")
            allow = self.table(entry.get("allow", {}), at)
            self.known(
                allow,
                at,
                ("read_manifest_from", "send_manifest_to", "send_tlp"),
            )
            result[name] = WorkspacePolicy(
                self.strings(
                    allow.get("read_manifest_from", []),
                    _key(at, "read_manifest_from"),
                    check=workspace_exists,
                ),
                self.strings(
                    allow.get("send_manifest_to", []),
                    _key(at, "send_manifest_to"),
                    check=workspace_exists,
                ),
                self.strings(
                    allow.get("send_tlp", []),
                    _key(at, "send_tlp"),
                    check=tlp_known,
                ),
            )
        return result
