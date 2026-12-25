# csarc-skypiea agent workflow

## Responsibility map

- GitHub Issues and pull requests define work, progress, and evidence. Approved specs and ADRs preserve durable context; add a plan only for cross-session, high-risk, or hard-to-recover work, and never store raw chat transcripts. Follow the [`.csarc/docs/csarc.md` workflow](csarc.md#工作流程) for work items.
- This file is the single detailed CSARC workflow; `.claude/CLAUDE.md` only imports the root entry point.
- One writable task uses one Git branch and one worktree.
- Run focused checks for the owners you touched. The required hosted `verify` check selects the tier from trusted base code and runs it once on the exact candidate; local full is reserved for a documented fallback or explicit diagnostic and never substitutes for hosted evidence. See [`.csarc/docs/ci-policy.md`](ci-policy.md#驗證分級).
- [`.csarc/docs/ci-policy.md`](ci-policy.md#審查與合併資格) owns review requirements, merge eligibility, and the merge rules by team role and target branch; its [failure section](ci-policy.md#failure-與-fallback) owns the Actions-outage governance-switch route; the former quota fallback is retired. Do not restate or invent exceptions here.
- Template updates follow the [`.csarc/docs/csarc.md` update contract](csarc.md#公版更新).

## Scope and sources of truth

- `.csarc/config.yml` holds the saved CSARC settings; change them only with `csarc update --data KEY=VALUE`.
- Use the linked Issue or `docs/specs/` SDD contract for scope; `docs/README.md` maps durable project memory. Use `docs/adr/` for decisions; also search a project-owned `docs/decisions/` and never move it.
- Follow [`.csarc/docs/documentation-policy.md`](documentation-policy.md). Before a non-Draft pull request is delivered, compare changed behavior and configuration with project documentation; if a non-docs change edits no documentation, write one `文件影響:` line. Fix known drift first.
- In an adopt or update pull request, copy every `Policy documentation` report row into the documentation-review reason, keep `drift` or `inconclusive` until each blocking row is resolved, and never rewrite project-owned text without owner approval.
- Root `SECURITY.md` is scanner policy; `.github/SECURITY.md` is the human vulnerability-disclosure policy. [`.csarc/docs/security-scanner-readiness.md`](security-scanner-readiness.md) lists AI security scanner commands and limits.


## Working loop

1. Once per clone, run `git config core.hooksPath .githooks` (relative only); in a private repository, `pr_lifecycle.py check`/`merge` stop without it; `csarc status` reports it. At task start, run only `git worktree list --porcelain`. Before planning, list open Milestones and Issues. Search open and closed Issues with two to four concrete terms (at most 20 candidates each); read the body, comments, and linked PRs of credible matches.
2. Before creating a work item, record each relevant prior `#N` as preserved, superseded, or rejected, or the bounded queries if none exist. Update `docs/adr/` when a user confirms a durable constraint; never promote an inference or silently reverse an earlier decision.
3. Use the checked-in Issue forms and PR template. Open or select one Issue before editing; its acceptance criteria are the scope. Titles use 12-80 ASCII characters, at least three words, no type prefix, and no trailing period. Set one native Type and an assignee (`--assignee @me`) and the Milestone; every resolving PR inherits the Issue's Milestone; [`ci-policy.md`](ci-policy.md#work-item-規則) says which of these rules block merge here. Edit Issue bodies with `.csarc/scripts/gh-issue-edit`. Repository Projects stay disabled.
4. If new work exceeds the Issue, open a separate Issue; do not widen the branch; work found in a Milestone stays there unless it spans Milestones, is an urgent production fix, or comes from an unrelated external report. Only such independent work is standalone; a missing due date is no reason. If a batch ships together without one, ask the owner to choose a date (multiple choice), then create the Milestone and Issues.
5. Every work Issue carries the `#### 風險與控制` block. Before Ready, the PR's `## Requirement evidence` maps every AC1..ACn and risk ID to evidence as [`ci-policy.md`](ci-policy.md#requirement-evidence) defines; never invent evidence or use `R0` or `accepted:` to hide a real risk.
6. Start from the Milestone's `dev/m<milestone>-short-slug` branch, or current `main`. Use `.csarc/scripts/gh-issue-develop <issue> --base <base> --name <feat|fix|docs|refactor|test|build|ci|chore|revert>/<issue>-short-slug`; its `--repair-from` works only before a PR exists. GitHub closes a PR whose head is renamed or base deleted, so never rename or delete an open PR's head and retarget a stacked PR before its base merges.
7. Make the smallest coherent change, preserve unrelated work, and add the narrowest regression test for non-trivial behavior.
8. Do not rerun the aggregate suite solely because the hosted plan selects `fast` or `full`.
9. Check each Issue acceptance box only with real evidence, all before the closing-keyword push. Stay Draft while your own work remains; when only someone else's approval or authorization is missing, mark it Ready to notify the reviewer. Before a Milestone promotion PR becomes Ready, record the batch-level ADR and documentation review required by [`.csarc/docs/ci-policy.md`](ci-policy.md#milestone-promotion-的-adr-與文件對齊).
10. Serialize finalization per base: a worker reports `READY_TO_FINALIZE` (Issue, branch, head, base) and yields; others run `.csarc/scripts/finalization-queue announce --issue <N> --base <branch>` and wait for `ready`. A coordinator runs `leave --issue <N>` unasked for a `stale-head` entry whose session ended and PR is idle, then records it. The advisory queue never grants or clears authorizations or remote leases.
11. Release only through the recorded route: the owner's release decision; CSARC writes no release.
12. Create the PR as Draft with `.csarc/scripts/pr_lifecycle.py create`. Before any later Ready/Draft, authorization, metadata, or merge write, acquire the remote lease and use it; otherwise stay read-only. Pull request titles use `type(scope): summary` in ASCII: type is one of `feat`, `fix`, `docs`, `refactor`, `test`, `build`, `ci`, `chore`, or `revert`; the scope is optional lowercase `[a-z0-9._/-]`; `!` before the colon marks a breaking change; the `title` check enforces this. The squash commit and any release notes take this title, and release intent reads its type (`!` major, `feat` minor, `fix` or `revert` patch, others none).
13. After merge, confirm the exact head merged, the Issue state, the release decision, and the removed branch and lease. Then, unasked, run `./.csarc/scripts/cleanup-worktrees --apply --worktree <path> origin/<base>` from another checkout and `.csarc/scripts/finalization-queue leave --issue <N>`; report removals. It keeps dirty, unmerged, locked, open, or unknown ones. Never touch another task's worktree or anything outside the checkout.
14. Report `WAITING` naming who must act, on what, with its link; `BLOCKED` only when no safe progress remains; `DONE` only after step 13. A worker then reports `ARCHIVE_READY` and yields.

Never push directly to an integration branch, create release tags by hand, or bypass the linked governance policy. Keep worktrees on local storage; move off a cloud-synced path, preserving changes.

## Commands

- Windows: use WSL2 Ubuntu only. Clone with its `git` to `~`, not `/mnt/c`; run `gh auth login` and step 1 there; keep `core.autocrlf` unset or `input`. Install `git curl python3` (apt), `gh` (GitHub's apt repository), `uv`.
- Python setup: `uv sync --locked`; iterate with `uv run ruff check <paths>`, `uv run ty check`, and `uv run pytest <test-path>`.
- Final verification: the hosted `verify` check; `./.csarc/scripts/check-trusted-verification <head-sha> --github-repo <owner/repo>` reads its evidence.
- Copilot review: `python3 .csarc/scripts/review_gate.py status --repo <owner/repo> --pr <N>` lists findings and unresolved threads on the current head; fix, push, resolve, and repeat until clean, or obtain a maintainer approval of the exact head.
- Milestone preflight: see `.csarc/docs/milestone-description.md`.

## Boundaries and safety

- Product code and tests belong to this project; template updates must not overwrite them. Do not hand-edit lockfiles.
- Keep third-party GitHub Actions pinned to full commit SHAs. Never create a separate GitHub repository for testing. Write source-code comments in English.
- Never extract or persist `gh auth token`, treat a permission error as proof of capability, or claim a skipped control succeeded.
- Never commit secrets, tokens, private keys, populated `.env` files, or a machine-local path (remove it, never swap in another), or edit another repository's Git config, `config.worktree` included. Review `.csarc/scripts/apply-repository-settings.sh plan` before `apply`; do not operate production or external infrastructure without explicit authorization.
- Treat dependency, workflow-permission, secret-handling, and public-interface changes as security-sensitive.
- Add a nested `AGENTS.md` only when a subtree has different commands, ownership, or safety rules.
