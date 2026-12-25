"""Read lifecycle merge roles from organization child teams (Issue #1651).

The `role_team` setting names `<org>/<parent>`. Its fixed child teams
nest as parent -> testers -> developers -> admins, and GitHub counts a
child team's members in every parent team, so the deepest team that lists
a person is that person's role. The lookup order is admins, developers,
testers, then the parent (`users`); the first active membership wins.

Only team membership counts. Repository roles, organization roles, and
organization ownership never give a role. Every read failure fails
closed: a membership 404 means "not a member" only after the team itself
was read, so a hidden or missing team never looks like an empty one.
Without `role_team` (a repository outside the organization), only
`project_owner` and `backup_owner` are admins and nobody else has a role.
Results are cached per instance only; no roster is ever saved (#900).
"""

from __future__ import annotations

import argparse
import json
import runpy
import subprocess
import sys
import urllib.parse
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path

CHILD_TEAMS = ("admins", "developers", "testers")
ROLES = (*CHILD_TEAMS, "users", "none")
NOT_FOUND = "gh: Not Found (HTTP 404)"
# Issue #1902: the owner keys every repository names, and the roles under
# role_team that a development owner needs.
OWNER_KEYS = ("owner_team", "product_owner", "project_owner")
DEVELOPER_ROLES = frozenset({"admins", "developers"})


class TeamReadError(RuntimeError):
    """One failed `gh api` read that keeps the first line of its output."""

    def __init__(self, detail: str) -> None:
        """Keep the first output line, which carries the HTTP status."""
        self.detail = detail.splitlines()[0] if detail else "no output"
        super().__init__(self.detail)


# gh 2.106.0 prints this hint on stderr for `gh pr view` and similar reads:
# a `hint:` line, then indented lines that start with `gh event listen`.
# Only that block is dropped (Issue #1851), so a real stderr error still
# wins; stdout is the detail when stderr held only the hint.
GH_HINT = "hint: "
GH_HINT_COMMAND = "gh event listen"


def command_detail(stdout: str, stderr: str) -> str:
    """Return a failed command's detail without the gh event-listen hint."""
    lines = stderr.splitlines()
    kept: list[str] = []
    index = 0
    while index < len(lines):
        end = index + 1
        while end < len(lines) and lines[end][:1].isspace():
            end += 1
        if (
            lines[index].startswith(GH_HINT)
            and end > index + 1
            and lines[index + 1].lstrip().startswith(GH_HINT_COMMAND)
        ):
            index = end
            continue
        kept.append(lines[index])
        index += 1
    return "\n".join(kept).strip() or stdout.strip() or stderr.strip()


def gh_api(endpoint: str) -> object:
    """Read one REST resource with the caller's own `gh` login."""
    result = subprocess.run(  # noqa: S603
        ["gh", "api", endpoint],  # noqa: S607
        text=True,
        encoding="utf-8",
        capture_output=True,
        check=False,
    )
    if result.returncode:
        raise TeamReadError(command_detail(result.stdout, result.stderr))
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as error:
        # message-pattern: allow X4 gh-style detail that _failure() classifies
        raise TeamReadError("invalid JSON") from error


def _quote(value: str) -> str:
    return urllib.parse.quote(value, safe="")


def _failure(team: str, detail: str) -> RuntimeError:
    """Name what is missing for one failed team read."""
    if detail == NOT_FOUND:
        return RuntimeError(
            f"Team role: team {team} is missing or hidden from the gh login. "
            "Create it, or give the gh login read:org as an organization "
            "member."
        )
    if "(HTTP 403)" in detail:
        return RuntimeError(
            f"Team role: GitHub refused to read {team} (HTTP 403). Run 'gh "
            "auth refresh -s read:org' and authorize SSO for the organization."
        )
    if "(HTTP 401)" in detail:
        return RuntimeError(
            "Team role: the gh login is not authenticated. Run 'gh auth login'."
        )
    return RuntimeError(
        f"Team role: cannot read {team}: {detail}. Retry when GitHub is "
        "reachable."
    )


class TeamRoles:
    """Resolve the merge role of GitHub logins for one repository."""

    def __init__(
        self,
        repo: str,
        role_team: str,
        owners: Iterable[str] = (),
        read: Callable[[str], object] = gh_api,
    ) -> None:
        """Bind the trusted-base `role_team` and owners to one repository."""
        self.repo = repo
        self.role_team = role_team
        self.owners = {owner.casefold() for owner in owners if owner}
        self._read = read
        self._teams: dict[str, int] = {}
        self._roles: dict[str, str] = {}

    def role(self, login: str) -> str:
        """Return admins, developers, testers, users, or none; else raise."""
        key = login.casefold()
        if key not in self._roles:
            self._roles[key] = self._lookup(login)
        return self._roles[key]

    def _lookup(self, login: str) -> str:
        if not self.role_team:
            return "admins" if login.casefold() in self.owners else "none"
        org, parent = self._check_teams()
        for slug in (*CHILD_TEAMS, parent):
            if self._active(org, slug, login):
                return slug if slug in CHILD_TEAMS else "users"
        return "none"

    def _check_teams(self) -> tuple[str, str]:
        """Read the parent and child teams and require the nesting (Q2)."""
        org, _, parent = self.role_team.partition("/")
        owner = self.repo.split("/", 1)[0]
        if not parent or org.casefold() != owner.casefold():
            raise RuntimeError(
                f"Team role: role_team {self.role_team} is not a team of "
                f"{owner}, the repository owner. Fix role_team in "
                ".csarc/config.yml."
            )
        if self._teams:
            return org, parent
        expected = {
            "testers": parent,
            "developers": "testers",
            "admins": "developers",
        }
        teams: dict[str, int] = {}
        for slug in (parent, *reversed(CHILD_TEAMS)):
            team = f"{org}/{slug}"
            try:
                payload = self._read(f"orgs/{_quote(org)}/teams/{_quote(slug)}")
            except TeamReadError as error:
                raise _failure(team, error.detail) from error
            if (
                not isinstance(payload, dict)
                or payload.get("slug") != slug
                or type(payload.get("id")) is not int
            ):
                raise _failure(team, "invalid team response")
            if slug in expected:
                above = payload.get("parent")
                if not isinstance(above, dict) or (
                    above.get("slug") != expected[slug]
                ):
                    raise RuntimeError(
                        f"Team role: team {team} is not nested under "
                        f"{org}/{expected[slug]}. Fix the team parent in the "
                        "organization settings."
                    )
            teams[slug] = payload["id"]
        self._teams = teams
        return org, parent

    def _active(self, org: str, slug: str, login: str) -> bool:
        """Return whether `login` is an active member of one read team."""
        team = f"{org}/{slug}"
        try:
            payload = self._read(
                f"orgs/{_quote(org)}/teams/{_quote(slug)}/memberships/"
                f"{_quote(login)}"
            )
        except TeamReadError as error:
            # Safe only because _check_teams() read this team first.
            if error.detail == NOT_FOUND:
                return False
            raise _failure(team, error.detail) from error
        url = payload.get("url") if isinstance(payload, dict) else None
        state = payload.get("state") if isinstance(payload, dict) else None
        suffix = f"/team/{self._teams[slug]}/memberships/{login}".casefold()
        if (
            not isinstance(url, str)
            or not url.casefold().endswith(suffix)
            or state not in {"active", "pending"}
        ):
            raise _failure(team, f"invalid membership response for {login}")
        # The membership `role` is the team-maintainer flag: never read it.
        return state == "active"


def team_member(
    team: str, login: str, read: Callable[[str], object] = gh_api
) -> bool:
    """Return whether `login` is an active member of `team`; else raise.

    The team is read first, so a membership 404 means "not a member" and a
    hidden or missing team never looks like an empty one.
    """
    org, _, slug = team.partition("/")
    try:
        payload = read(f"orgs/{_quote(org)}/teams/{_quote(slug)}")
    except TeamReadError as error:
        raise _failure(team, error.detail) from error
    if (
        not isinstance(payload, dict)
        or payload.get("slug") != slug
        or type(payload.get("id")) is not int
    ):
        raise _failure(team, "invalid team response")
    try:
        membership = read(
            f"orgs/{_quote(org)}/teams/{_quote(slug)}/memberships/"
            f"{_quote(login)}"
        )
    except TeamReadError as error:
        if error.detail == NOT_FOUND:
            return False
        raise _failure(team, error.detail) from error
    url = membership.get("url") if isinstance(membership, dict) else None
    state = membership.get("state") if isinstance(membership, dict) else None
    suffix = f"/team/{payload['id']}/memberships/{login}".casefold()
    if (
        not isinstance(url, str)
        or not url.casefold().endswith(suffix)
        or state not in {"active", "pending"}
    ):
        raise _failure(team, f"invalid membership response for {login}")
    return state == "active"


def owner_audit(
    repo: str,
    settings: Mapping[str, object],
    read: Callable[[str], object] = gh_api,
) -> tuple[list[str], list[str]]:
    """Return the owner findings and the checks GitHub left unconfirmed.

    Issue #1902: owner_team, product_owner, and project_owner are set; both
    owners are active members of owner_team; and project_owner holds
    developers or admins under role_team. A read that fails is never a
    pass: it is listed as unconfirmed with its reason.
    """
    values = {
        key: str(settings.get(key) or "")
        for key in (*OWNER_KEYS, "backup_owner", "role_team")
    }
    findings = [
        f"{key} is not set: every repository names it. Run 'csarc update "
        f"--data {key}=<value>'."
        for key in OWNER_KEYS
        if not values[key]
    ]
    unconfirmed: list[str] = []
    team = values["owner_team"]
    for key in ("product_owner", "project_owner"):
        login = values[key]
        if not (team and login):
            continue
        try:
            member = team_member(team, login, read)
        except RuntimeError as error:
            unconfirmed.append(
                f"{key} {login} in owner_team {team}: {str(error).rstrip('.')}"
            )
            continue
        if not member:
            findings.append(
                f"{key} {login} is not a member of owner_team {team}: the "
                "work team must include both owners. Add the account to the "
                f"team, or run 'csarc update --data {key}=<login>'."
            )
    owner = values["project_owner"]
    if owner:
        roles = TeamRoles(
            repo, values["role_team"], (owner, values["backup_owner"]), read
        )
        try:
            role = roles.role(owner)
        except RuntimeError as error:
            unconfirmed.append(
                f"project_owner {owner} role: {str(error).rstrip('.')}"
            )
        else:
            if role not in DEVELOPER_ROLES:
                findings.append(
                    f"project_owner {owner} has role {role} under role_team "
                    f"{values['role_team']}: a development owner needs "
                    "developers or admins. Add the account to one of those "
                    "teams, or run 'csarc update --data project_owner=<login>'."
                )
    return findings, unconfirmed


def main(argv: list[str] | None = None) -> int:
    """Print the owner audit of one repository (Issue #1902)."""
    parser = argparse.ArgumentParser(description=main.__doc__)
    parser.add_argument("command", choices=("owners",))
    parser.add_argument("--repo", required=True, metavar="OWNER/NAME")
    parser.add_argument(
        "--config", type=Path, default=Path(".csarc/config.yml")
    )
    args = parser.parse_args(argv)
    reader = runpy.run_path(str(Path(__file__).with_name("csarc_config.py")))
    try:
        settings = reader["load_config"](args.config)
    except reader["SettingsError"] as error:
        sys.stderr.write(f"ERROR: {error}\n")
        return 1
    findings, unconfirmed = owner_audit(args.repo, settings, gh_api)
    for line in findings:
        sys.stderr.write(f"ERROR: {line}\n")
    # A check GitHub left unconfirmed is never a pass (Issue #1902 R4).
    for line in unconfirmed:
        sys.stderr.write(
            f"WARNING: Owner audit is unconfirmed: {line}. Fix the read, then "
            "run the audit again.\n"
        )
    if findings:
        return 1
    if unconfirmed:
        return 2
    sys.stdout.write(
        "OK: owner_team, product_owner, and project_owner pass the owner "
        "audit.\n"
    )
    return 0


if __name__ == "__main__":
    # Issue #1407: stop on native Windows before any Git or GitHub call.
    if sys.platform == "win32":
        raise SystemExit("ERROR: Native Windows: unsupported. Run in WSL2.")
    raise SystemExit(main())
