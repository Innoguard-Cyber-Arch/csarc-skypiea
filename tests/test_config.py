from pathlib import Path

import pytest

from csarc_skypiea.config import (
    CONFIG_ENV,
    ConfigError,
    LocalStoreConfig,
    S3StoreConfig,
    WorkspaceError,
    config_path,
    load_config,
)


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "config.toml"
    path.write_text(text, encoding="utf-8")
    return path


def test_default_path_is_under_home(isolated_home: Path) -> None:
    assert config_path({}) == (
        isolated_home / ".config" / "csarc-skypiea" / "config.toml"
    )


def test_environment_variable_replaces_path(tmp_path: Path) -> None:
    other = tmp_path / "elsewhere.toml"
    assert config_path({CONFIG_ENV: str(other)}) == other


def test_load_reads_environment_path(example_config: Path) -> None:
    config = load_config()
    assert config.path == example_config
    assert config.default_workspace == "solo"


def test_example_config_loads(
    example_config: Path, isolated_home: Path
) -> None:
    config = load_config(example_config)
    solo = config.workspaces["solo"]
    assert solo.classification == ("public", "personal", "private", "secret")
    assert solo.stores == ("solo-local", "solo-archive", "solo-s3")
    assert solo.rag is not None
    assert solo.rag.max_level == "personal"
    local = config.stores["solo-local"]
    assert isinstance(local, LocalStoreConfig)
    assert local.path == isolated_home / "stores" / "solo"
    assert local.primary
    remote = config.stores["solo-s3"]
    assert isinstance(remote, S3StoreConfig)
    assert remote.credentials == "env:EXAMPLE_S3_TOKEN"
    assert config.policies["solo"].send_manifest_to == ("team",)
    assert [s.name for s in config.stores_for(solo)] == list(solo.stores)


def test_missing_file_is_one_issue(tmp_path: Path) -> None:
    with pytest.raises(ConfigError) as caught:
        load_config(tmp_path / "absent.toml")
    assert [i.location for i in caught.value.issues] == ["file"]
    assert CONFIG_ENV in caught.value.issues[0].message


def test_syntax_error_reports_line_and_column(tmp_path: Path) -> None:
    path = write(tmp_path, 'default_workspace = "solo"\n[workspaces\n')
    with pytest.raises(ConfigError) as caught:
        load_config(path)
    (issue,) = caught.value.issues
    assert issue.location.startswith("line 2, column ")


BROKEN = """
default_workspace = "missing"
colour = "blue"

[workspaces.solo]
classification = ["public", "secret", "public"]
stores = ["solo-local", "nowhere", "too-high"]
rag = { collections = ["c"], max_level = "top" }

[workspaces."odd.name"]
classification = "public"

[stores.solo-local]
kind = "local"
path = "relative/folder"
max_level = "secret"
primary = "yes"

[stores.too-high]
kind = "local"
path = "~/stores/high"
max_level = "beyond"

[stores.leaky]
kind = "s3"
endpoint = "https://s3.example.invalid"
bucket = "b"
credentials = "plain-text-value"
max_level = "public"
region = ""
token = "x"

[stores.odd]
kind = "ftp"

[policy.solo.allow]
send_manifest_to = ["ghost"]
send_tlp = ["TLP:WHITE"]

[policy.ghost]
allow = {}
"""


def test_every_problem_is_listed_with_its_location(tmp_path: Path) -> None:
    with pytest.raises(ConfigError) as caught:
        load_config(write(tmp_path, BROKEN))
    issues = {i.location: i.message for i in caught.value.issues}
    expected = {
        "colour": "unknown key",
        "stores.solo-local.path": "absolute path",
        "stores.solo-local.primary": "true or false",
        "stores.leaky.credentials": "reference",
        "stores.leaky.region": "non-empty string",
        "stores.leaky.token": "unknown key",
        "stores.odd.kind": "must be one of",
        "workspaces.solo.classification[2]": "duplicate",
        "workspaces.solo.stores[1]": "'nowhere' is not defined",
        "workspaces.solo.stores[2]": "not a level of this workspace",
        "workspaces.solo.rag.max_level": "'top' is not one of",
        'workspaces."odd.name".classification': "list of strings",
        "default_workspace": "'missing' is not defined",
        "policy.solo.allow.send_manifest_to[0]": "'ghost' is not defined",
        "policy.solo.allow.send_tlp[0]": "'TLP:WHITE'",
        "policy.ghost": "'ghost' is not defined",
    }
    for location, fragment in expected.items():
        assert location in issues, location
        assert fragment in issues[location], (location, issues[location])
    assert len(caught.value.issues) == len(expected)
    assert f"{len(expected)} problems found" in str(caught.value)


def test_secret_value_is_not_echoed(tmp_path: Path) -> None:
    with pytest.raises(ConfigError) as caught:
        load_config(write(tmp_path, BROKEN))
    report = "\n".join(str(i) for i in caught.value.issues)
    assert "plain-text-value" not in report


def test_select_default_and_explicit_workspace(example_config: Path) -> None:
    config = load_config(example_config)
    assert config.select_workspace().name == "solo"
    assert config.select_workspace("team").name == "team"


def test_select_unknown_workspace(example_config: Path) -> None:
    config = load_config(example_config)
    with pytest.raises(WorkspaceError, match="'nobody' is unknown"):
        config.select_workspace("nobody")


def test_select_without_default(tmp_path: Path) -> None:
    config = load_config(
        write(tmp_path, '[workspaces.solo]\nclassification = ["public"]\n')
    )
    with pytest.raises(WorkspaceError, match="No workspace selected"):
        config.select_workspace()
    assert config.select_workspace("solo").name == "solo"


def test_cache_defaults_and_errors(tmp_path: Path) -> None:
    from csarc_skypiea.config import DEFAULT_CACHE_BYTES, parse_config

    config = parse_config({}, tmp_path / "c.toml")
    assert config.cache.max_bytes == DEFAULT_CACHE_BYTES
    assert config.cache.path.is_absolute()
    with pytest.raises(ConfigError) as caught:
        parse_config(
            {"cache": {"path": "relative", "max_bytes": 0, "size": 1}},
            tmp_path / "c.toml",
        )
    issues = {i.location: i.message for i in caught.value.issues}
    assert "absolute path" in issues["cache.path"]
    assert "positive integer" in issues["cache.max_bytes"]
    assert "unknown key" in issues["cache.size"]


MOUNT = """
{defaults}
[workspaces.me]
classification = ["public", "private"]
path = "{me}"

[workspaces.team]
classification = ["public", "internal"]
path = "{team}"

[policy.me.allow]
send_manifest_to = ["team"]
"""


def mount_config(tmp_path: Path, defaults: str) -> Path:
    text = MOUNT.format(
        defaults=defaults, me=tmp_path / "me", team=tmp_path / "team"
    )
    return write(tmp_path, text)


def test_workspace_path_needs_no_repository(tmp_path: Path) -> None:
    (tmp_path / "me").mkdir()
    config = load_config(mount_config(tmp_path, 'default_workspace = "me"'))
    assert config.workspaces["me"].path == tmp_path / "me"
    assert not (tmp_path / "me" / ".git").exists()


def test_workspace_path_must_be_absolute(tmp_path: Path) -> None:
    path = write(
        tmp_path,
        '[workspaces.me]\nclassification = ["public"]\npath = "notes"\n',
    )
    with pytest.raises(ConfigError) as caught:
        load_config(path)
    (issue,) = caught.value.issues
    assert issue.location == "workspaces.me.path"


def test_default_workspaces_mount_together(tmp_path: Path) -> None:
    config = load_config(
        mount_config(tmp_path, 'default_workspaces = ["me", "team"]')
    )
    assert config.default_workspaces == ("me", "team")
    names = [w.name for w in config.select_workspaces()]
    assert names == ["me", "team"]
    assert [w.name for w in config.select_workspaces(["team"])] == ["team"]


def test_old_single_default_is_unchanged(tmp_path: Path) -> None:
    config = load_config(mount_config(tmp_path, 'default_workspace = "me"'))
    assert config.default_workspaces == ()
    assert [w.name for w in config.select_workspaces()] == ["me"]
    assert config.select_workspace().name == "me"


def test_both_defaults_are_rejected(tmp_path: Path) -> None:
    path = mount_config(
        tmp_path,
        'default_workspace = "me"\ndefault_workspaces = ["me", "team"]',
    )
    with pytest.raises(ConfigError) as caught:
        load_config(path)
    (issue,) = caught.value.issues
    assert issue.location == "default_workspaces"
    assert "default_workspace'" in issue.message


def test_default_workspaces_names_are_checked(tmp_path: Path) -> None:
    path = mount_config(tmp_path, 'default_workspaces = ["me", "nobody", "me"]')
    with pytest.raises(ConfigError) as caught:
        load_config(path)
    locations = [i.location for i in caught.value.issues]
    assert locations == ["default_workspaces[1]", "default_workspaces[2]"]
    path = mount_config(tmp_path, "default_workspaces = []")
    with pytest.raises(ConfigError, match="1 problem"):
        load_config(path)


def test_mounting_a_workspace_twice_is_refused(tmp_path: Path) -> None:
    config = load_config(mount_config(tmp_path, 'default_workspace = "me"'))
    with pytest.raises(WorkspaceError, match="named twice"):
        config.select_workspaces(["me", "me"])


def test_mount_does_not_widen_exchange(tmp_path: Path) -> None:
    config = load_config(
        mount_config(tmp_path, 'default_workspaces = ["me", "team"]')
    )
    before = dict(config.policies)
    config.select_workspaces()
    assert config.policies == before
    # 'me' sends to 'team', but 'team' does not read from 'me': denied.
    assert not config.allows_manifest_read("team", "me")
    assert not config.allows_manifest_read("me", "team")
    assert config.allows_manifest_read("me", "me")
