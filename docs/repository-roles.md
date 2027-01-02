# Repository 角色

誰能合併、誰能核准，看釘住的名冊；誰接收弱點通報，看負責人與備援。兩件事都以這一頁為準。

## 角色

角色只看 `roster/snapshot.json`：`admins`、`developers`、`testers` 三個帳號清單。`.csarc/config.yml` 的 `roster_snapshot` 記它的路徑與 sha256，雜湊不符時 `merge-check` 停止。同一帳號在兩個清單時取權限較低的一個；不在清單的帳號不能合併，也不能核准。repository 角色、org 角色與 org owner 身分都不給角色。名冊和設定從目標分支讀，PR 改不了自己適用的規則。

## 合併條件

變更都從 `origin/main` 開分支，以 PR 回到 `main`。必要檢查是 `verify`、`pr-policy`、`merge-check` 與 `scrub-gate`。`merge-check` 把觸發該次執行的帳號當成合併者，用本 repo 釘住的 merge checker 判斷：

| 情況 | 需要什麼 |
| --- | --- |
| 低風險、不是 release PR、發版級別是 none 或 z | `admins` 或 `developers` 可以自己合併。Dependabot 的 major 更新除外，要另一位 `admins` 或 `developers` 核准。 |
| 其他（高風險路徑、x 或 y 級變更、release PR） | 作者與合併者以外的 `admins` 對 exact head 核准。 |

兩種情況的例外：作者與合併者是同一位 `admins` 時，可以由本人在 PR 留言 `Authorize exact head <完整 SHA>` 授權；Dependabot 的 PR 由 `admins` 合併時也一樣。`testers` 和不在名冊的帳號不能合併。核准與授權只認最後一次 push 之後、針對目前 head 的那一次；之後再 push 就失效。

風險路徑看 `.csarc/risk-paths.json` 與 checker 的內建清單，看不出來的路徑算高風險。發版級別由 PR 標題與 commit 訊息決定（`feat` 是 y，`fix`、`revert` 是 z，破壞性變更是 x），高風險路徑的 z 升為 y。

發版是從 `release/vX.Y.Z` 開的單一 PR；tag 與 GitHub Release 另外由擁有者授權。步驟見 [`AGENTS.md`](../AGENTS.md)。

## 弱點通報

負責人（`project_owner`）與備援（`backup_owner`）只管弱點通報：接收通報，並在 `.github/SECURITY.md` 的時限內回應。他們的合併權和其他人一樣，看名冊角色。

## 負責團隊與產品負責人

每個 repository 都寫三項負責資訊，不分是不是產品：

- 負責團隊（`owner_team`）：這個 repository 歸哪個工作組管，寫成 `<organization>/<team>`。工作組不給合併權，也不改變誰能核准。
- 產品負責人（`product_owner`）：一個 GitHub 帳號，負責產品方向，可以和負責人是同一人。產品負責人不出現在 `.github/SECURITY.md`，不接收弱點通報。
- 開發負責人：就是負責人（`project_owner`），也是弱點通報的回應人。

## 帳號

- 負責人：@matheme-justyn
- 產品負責人：@matheme-justyn
- 負責團隊：`Innoguard-Cyber-Arch/dev`

弱點通報的負責人與備援只列在 `.csarc/config.yml`（`project_owner`、`backup_owner`），和合併權無關。換人時執行 `csarc update --data project_owner=<login>` 或 `--data backup_owner=<login>`；產品負責人或負責團隊換人時，執行 `csarc update --data product_owner=<login>` 或 `--data owner_team=<organization>/<team>`。合併名冊換人時，以 PR 改 `roster/snapshot.json`，並更新 `roster_snapshot.sha256`。
