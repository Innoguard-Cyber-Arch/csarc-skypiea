## Purpose

<!-- Replace N with the Issue number used in the branch name. -->

Closes #N

<!-- Work PRs use type/N-short-slug and target the configured integration branch. -->

<!-- Before you use a closing keyword, check every acceptance criterion in the linked Issue; the PR body has no checklist. -->

## Requirement evidence

<!-- SPEC-010：Ready 前，依 Issue「完成條件」順序為每個 AC 與每個風險 ID 各填一列。證據形式：`path` 或 `path::name`（exact head 上的 regression）、`check:<name>`（exact-head check）、`manual: <https URL> <理由>`、`accepted: <理由>`（只限風險）、`scope:docs`（只限 R0）。`pr_lifecycle.py create` 與 `state --state ready` 會填入 Coverage；Issue 的 AC 或風險改變後要重新對應。 -->

Issue: #N
Coverage: sha256:filled-by-pr-lifecycle

| ID | 證據 |
| --- | --- |
| AC1 | replace-with-evidence |
| R1 | replace-with-evidence |

## 文件一致性

<!-- 文件級變更不用填。一般級或治理級變更沒有動到任何文件時，寫一行理由，說明為什麼文件不用改；這是作者自述。adopt/update PR 另把 lifecycle report 的每筆 Policy documentation（key、新值、status、file:line）逐列寫在下方。 -->

- 文件影響: Replace this text, or delete the line when the change edits documentation.

## 補充

<!-- 選填：風險、回退，或本 PR 對其他專案的額外影響。 -->
