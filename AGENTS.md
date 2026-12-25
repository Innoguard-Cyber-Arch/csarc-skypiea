# csarc-skypiea agent entry point

csarc-skypiea is a public repository (Apache-2.0). Never put internal
names, hosts, addresses, local paths or personal email addresses in code,
docs, commits, Issues or pull requests.

## Repository-specific rules

- Branch from `origin/main`, open a pull request back to `main`, and merge it
  when the `verify` check is green and a maintainer has approved the exact head.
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

Read and follow [`.csarc/docs/agent-workflow.md`](.csarc/docs/agent-workflow.md)
before any change.
Add project-specific rules outside this managed block.
Once per clone, run `git config core.hooksPath .githooks` (relative only).
Never edit another repository's Git config, `config.worktree` included, or
commit a machine-local path; remove it, never swap in another.

Write new or changed English text, including script messages, by
[`.csarc/docs/writing-guide.en.md`](.csarc/docs/writing-guide.en.md).
Write new or changed Traditional Chinese text by
[`.csarc/docs/writing-guide.md`](.csarc/docs/writing-guide.md).
<!-- END CSARC MANAGED BLOCK -->
