# csarc-skypiea agent entry point

csarc-skypiea is a public repository (Apache-2.0). Never put internal
names, hosts, addresses, local paths or personal email addresses in code,
docs, commits, Issues or pull requests.

## Repository-specific rules

- Branch from `origin/main`, open a pull request back to `main`, and merge it
  when the required checks (`verify`, `pr-policy`, `merge-check` and
  `scrub-gate`) are green and a maintainer has approved the exact head.
- Run `uv sync --locked --all-extras`, then `uv run ruff check`,
  `uv run ruff format --check` and `uv run pytest` before you push.
- Run `scripts/scrub_gate.py --pre-push` as a pre-push hook; see the
  "推送前檢查內部資訊" section of `README.md`. Once per clone, run
  `git config core.hooksPath .githooks` (relative only).
- Never commit a machine-local path or edit another repository's Git config.
- Keep `scripts/scrub_gate.py`, `.githooks/pre-commit`, `.github/SECURITY.md`
  and the `actions/notes-check/` path as they are; another repository pins
  the action path.
- `scripts/verify-product` runs the scrub gate for the template verification;
  the `scrub-gate` workflow runs it on every pull request.

<!-- BEGIN CSARC MANAGED BLOCK -->
# csarc-skypiea agent entry point

This repository uses the base SDLC. One workflow, `.github/workflows/ci.yml`, runs on every pull request, in a merge queue (`merge_group`), on a manual run (`workflow_dispatch`) and on every push to `main`. Only `verify` runs in a merge queue or a manual run; a manual run is never merge evidence.

1. Every change has an Issue with acceptance criteria. The pull request links it with `Closes #N` or `Refs #N`.
2. `main` changes only through a pull request. Never force push.
3. The product's own tests live behind one executable, `scripts/ci`, at the repository root. The `verify` job runs it from a clean checkout with no arguments and `CI=true`. Exit 0 passes. Its first output line is `csarc-ci: start`, each step prints `csarc-ci: step <name>`, and the last line is `csarc-ci: pass` or `csarc-ci: fail <reason>`. The job fails while the file is missing or not executable.
4. The `merge-check` job runs a pinned merge checker. Authorization is bound to the exact head commit: any later push voids it. Rules and the risk path list (`.csarc/risk-paths.json`) are read from the target branch, never from the pull request.
5. The `audit` job opens a recognition Issue for every commit on `main` that has no merge record.
6. Low-risk changes (docs, tests, patch and minor) self-merge. High-risk paths, governance changes, x and y releases need an admin. z releases do not. Production needs an admin.
7. A repository can declare its own low-risk code in `.csarc/risk-paths.json`: `low_risk_prefixes` lists directories (for example `app/`, `lib/`), and `low_risk_paths` lists single files by full path. A directory prefix is low risk even when a path contains a word such as risk, role, audit, verif or permission. Limits: a prefix never covers the governance files (`.csarc/config.yml`, `.csarc/risk-paths.json`, anything under `.github/workflows` or `.githooks/`, `CODEOWNERS`, and any path containing `security`). Only a full path in `low_risk_paths` can allow one of them, one file per line, and the pull request that adds it is still high risk. `low_risk_paths` takes full file paths only: no directory ending in `/`, no wildcard, no empty string; a wrong entry makes the checker ignore both keys. Declaring the lists does not make every pull request self-mergeable: workflow files, root dependency manifests, lockfiles and other root config files stay high risk, and the wider the declaration, the more directories leave the check. The lists are read from the target branch, so a pull request cannot change how it is judged.
8. A release is one pull request from `release/vX.Y.Z`, titled `chore(release): vX.Y.Z`, that changes only the version files and the changelog named in `.csarc/release.json` (default `version.txt` and `CHANGELOG.md`). Make it with the pinned checker: `release plan`, `release prepare --version X.Y.Z` and `release notes --version X.Y.Z` (run `python3 -m csarc_merge_check` from the unpacked tarball); the `merge-check` job runs `release check` on its head. The tag and the GitHub Release stay a separate step that the owner authorizes.

Once per clone, run `git config core.hooksPath .githooks` (relative only).
Never edit another repository's Git config or commit a machine-local path.
<!-- END CSARC MANAGED BLOCK -->
