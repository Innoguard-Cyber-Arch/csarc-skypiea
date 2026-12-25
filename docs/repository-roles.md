# Repository 角色

誰能開工、合併與擔任第二人，看團隊角色；誰接收弱點通報，看負責人與備援。兩件事都以這一頁為準。

## 角色

角色只看 `.csarc/config.yml` 的 `role_team` 寫的父團隊，與它底下固定的三個子團隊 `admins`、`developers`、`testers`。團隊巢狀是父團隊 → `testers` → `developers` → `admins`，同時在幾個團隊的人取最深的一個；在父團隊、不在任何子團隊的人是 users。repository 角色、org 角色與 org owner 身分都不給角色。lifecycle 每次合併都即時讀團隊成員資料，不保存名單，讀不到就停止。沒有設定 `role_team` 的 repository，負責人與備援視為 admins，其他人沒有角色。

下表逐字引自 CSARC 公版 ADR `docs/adr/team-based-roles-and-merge-rights.md` 的「角色與能力表」，測試鎖定兩邊相同；規則要改，先改 ADR。

| 角色 | 開 Issue | 開工 | 合併進 `dev/m*` | 合併進 `main` | 擔任第二人 |
| --- | --- | --- | --- | --- | --- |
| admins | 可以開 Issue，也可以提出 Milestone。 | Issue 或 Milestone 開好就能開工，不需要核准。 | 證據齊全時自己合併。 | 任何變更都能合併；promotion、minor 與 major 發版、治理級變更與依賴 major 更新，用自己對 exact head 的授權合併。 | 可以擔任任何變更的第二人；治理級變更與含治理級內容的 promotion，第二人只能由 admins 擔任。 |
| developers | 可以開 Issue。 | Issue 或 Milestone 開好就能開工，不需要核准。 | 證據齊全時自己合併，包括治理級與 `feat` 的工作；這些在 promotion 時把關。 | 證據齊全時，可以自己合併文件修改、只發 patch 或不發版的修改，以及依賴的 minor、patch 更新；promotion、minor 與 major 發版、治理級變更和依賴 major 更新，要先有第二人核准。 | 可以擔任不含治理級內容的 promotion、minor 與 major 發版、依賴 major 更新與 testers 合併的第二人；不能擔任治理級變更的第二人。 |
| testers | 可以開 Issue。 | Issue 或 Milestone 開好就能開工，不需要核准。 | 證據齊全時自己合併。 | 每一次合併都要先有第二人核准。 | 與 developers 相同。 |
| users | 可以開 Issue。 | 不能開工：沒有寫入權限。 | 不能合併。 | 不能合併。 | 不能擔任第二人。 |

第二人不是角色，是一種關係：作者以外、角色符合那一種合併要求的人。admins 合併別人的 PR 時，仍依合併規則找第二人。AI 代理、Dependabot 與 VM runner 也不是角色，是自動化身分；它們做的事，由它們使用的 GitHub 登入帳號負責。哪一種合併要第二人，見 CI 政策（`ci-policy.md`）「審查與合併資格」的合併規則表。

## 弱點通報

負責人（`project_owner`）與備援（`backup_owner`）只管弱點通報：接收通報，並在 `.github/SECURITY.md` 的時限內回應。他們的合併權和其他人一樣，看自己的團隊角色。

## 負責團隊與產品負責人

每個 repository 都寫三項負責資訊，不分是不是產品：

- 負責團隊（`owner_team`）：這個 repository 歸哪個工作組管，寫成 `<organization>/<team>`。工作組和 `role_team` 分開，不給合併權，也不改變誰是第二人。
- 產品負責人（`product_owner`）：一個 GitHub 帳號，負責產品方向，可以和負責人是同一人。產品負責人不出現在 `.github/SECURITY.md`，不接收弱點通報。
- 開發負責人：就是負責人（`project_owner`），也是弱點通報的回應人。

`csarc init` 或 `csarc update` 遇到缺少的負責人或產品負責人，預設填執行指令的 `gh` 登入帳號；在終端機執行時會顯示這個預設值，讓你確認或修改。缺少負責團隊時，終端機從你所屬的工作組裡選；非互動執行會停下，並印出要補的 `--data owner_team=<organization>/<team>`。

盤點檢查確認兩位負責人都是負責團隊的成員，而且負責人在 `role_team` 底下有 developers 以上的角色；不符合時列出是哪一項、哪個帳號，讀不到團隊時列為無法確認，不當成通過。

## 帳號

- 負責人：@matheme-justyn
- 產品負責人：@matheme-justyn
- 負責團隊：`Innoguard-Cyber-Arch/dev`

這個 repository 沒有設定 `role_team`，所以只有負責人與備援是 admins，其他人不能經 lifecycle 合併。組織建好父團隊與 `admins`、`developers`、`testers` 子團隊後，執行 `csarc update --data role_team=<organization>/<team>` 改用團隊角色。

負責人或備援換人時，執行 `csarc update --data project_owner=<login>` 或 `--data backup_owner=<login>`。產品負責人或負責團隊換人時，執行 `csarc update --data product_owner=<login>` 或 `--data owner_team=<organization>/<team>`。盤點檢查用 `gh` 登入讀團隊，需要 `read:org`：

```bash
python3 .csarc/scripts/team_roles.py owners --repo Innoguard-Cyber-Arch/csarc-skypiea
```
