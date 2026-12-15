# csarc-skypiea agent entry point

csarc-skypiea is a public repository (Apache-2.0). Never put internal
names, hosts, addresses, local paths or personal email addresses in code,
docs, commits, Issues or pull requests.

## Workflow

- Branch from `origin/main`, open a pull request back to `main`, and merge it
  when the `ci` check is green.
- Run `uv sync --locked --all-extras`, then `uv run ruff check`,
  `uv run ruff format --check` and `uv run pytest` before you push.
- Run `scripts/scrub_gate.py --pre-push` as a pre-push hook; see the
  "推送前檢查內部資訊" section of `README.md`. Once per clone, run
  `git config core.hooksPath .githooks` (relative only).
- Never commit a machine-local path or edit another repository's Git config.
