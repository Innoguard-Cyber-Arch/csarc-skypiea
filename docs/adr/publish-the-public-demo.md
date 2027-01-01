# 把公開 demo 的靜態匯出發布到網站

- **狀態：**Proposed
- **日期：**2027-01-01
- **來源 Issue：**[Issue #217](https://github.com/Innoguard-Cyber-Arch/csarc-skypiea/issues/217)
- **實作 PR：**[PR #254](https://github.com/Innoguard-Cyber-Arch/csarc-skypiea/pull/254)（只有文件；workflow、權限與程式要另開 Issue）
- **關係：**接續 [hosted-service-and-public-demo](hosted-service-and-public-demo.md) 決定 3、4（公開層的內容規則與匯出指令），回答它 Unresolved 1 裡「公開 demo」的部分。威脅模型：[threat-models/publish-public-demo](../threat-models/publish-public-demo.md)。

## 問題與限制

`export-public --out <資料夾>` 能把放行的內容寫成靜態檔，但沒有發布位置、沒有流程、沒有決定誰能觸發。

限制：

- 研究內容在私有的內容 repo。發布流程不得把研究內容複製進本公開 repo，也不得讓未放行的內容出現在本公開 repo 的 workflow 日誌或 artifact。
- 公開 demo 要給沒有登錄 WARP 的人看，不能走登入服務的路徑；兩邊必須是不同的來源（origin）。
- 匯出檔不進任何 git 歷史（hosted-service-and-public-demo 的替代方案已排除），撤回時才不會在歷史裡留下一份。
- 版權與內容能不能公開由擁有者在內容 repo 判斷；發布流程只執行判斷的結果。

## 決定

1. **發布位置：內容 repo 的 GitHub Pages，用 Actions artifact 部署。**匯出檔不 commit 到任何分支。網址是 GitHub 的 Pages 網域，第一版不配自訂網域。
2. **流程放在內容 repo，不放本公開 repo。**workflow 在內容 repo 的 runner 上 checkout 內容 repo 自己，再從本公開 repo 安裝固定在完整 commit SHA 的工具，執行 `export-public`。內容不離開內容 repo 的 runner，只有匯出結果上傳到 Pages。不需要 PAT、部署金鑰、store 金鑰或任何其他祕密。本公開 repo 只提供工具、檢查指令與 workflow 範例文件，不取得發布權限。
3. **觸發：只有維護者手動 `workflow_dispatch`。**沒有 `push`、`pull_request`、`schedule` 觸發：內容更新不會自動公開。分兩次執行：
   - `preview`：輸入內容 commit SHA。匯出、檢查，列出放行項目與 `export-manifest.json` 的 SHA-256，不部署。
   - `publish`：輸入同一個內容 commit SHA、`preview` 的匯出日期與清單 SHA-256。重新匯出，清單雜湊不同就失敗。匯出是確定性的，清單記著每個檔案的雜湊，所以看過的就是發布的。
4. **能觸發的人。**workflow 檢查 `github.actor` 在維護者清單內，部署用的 environment 只允許預設分支。`publish` 的內容 SHA 必須等於預設分支目前的最新 commit，部署步驟前再檢查一次：重跑舊的執行不能把撤掉的內容放回去。私有 repo 的 environment 指定審查者需要 GitHub Enterprise，所以第一版不把它當控制。
5. **權限最小。**workflow 層 `permissions: {}`。匯出與檢查的 job 只有 `contents: read`。部署的 job 只有 `pages: write`、`id-token: write`、`contents: read`（比對最新 commit），不執行本工具。第三方 action 固定完整 SHA。同時只允許一個發布。
6. **只發布 `export-public` 的輸出。**上傳的資料夾是同一個 job 裡剛建立的空資料夾，只由 `export-public` 寫入，之後沒有任何步驟加檔或改檔。
7. **發布前重跑邊界檢查。**`export-public` 寫完會自己檢查一次。上傳前再跑一個獨立步驟（實作 Issue 新增的檢查指令，尚未存在），針對資料夾與同一個 commit 的內容重新確認：
   - 每個檔案都列在 `export-manifest.json` 且雜湊相符，沒有清單外的檔案、連結或隱藏檔；
   - 重新跑公開邊界檢查（被拒絕項目的 ID 與標題、本機路徑）與前端唯讀檢查；
   - 至少有一座放行的公開島。沒有就拒絕並說明原因，不發布空頁面。
8. **失敗就不發布。**任何步驟失敗、取消或雜湊不符，部署 job 不執行，網站維持原狀。沒有略過檢查的輸入參數。
9. **撤回。**
   - 立即下架：有管理權限的人在 repo 的 Pages 設定按 Unpublish site，整個網站下架。先停用 workflow，避免有人在處理中又發布。
   - 換掉內容：在內容 repo 把該項目改成不公開（或回復舊 commit 的內容），合併後照決定 3 重新發布，整站覆蓋。
   - 下架後刪掉含該內容的 Pages artifact 與舊的執行紀錄。
   - 已經被別人下載、快取或存檔的內容收不回來。

維護：workflow 在內容 repo，由內容 repo 的維護者維護；工具版本用 PR 更新 SHA。匯出與檢查指令在本 repo，用測試驗證。

**開工前的前提**（這份只做設計，下列都還沒有確認或建立）：

- 組織的 GitHub 方案支援私有 repo 使用 Pages 與 environment 分支限制。不支援時回到這份 ADR 重選位置，不改成把匯出檔放進公開 repo。
- 擁有者與 EY 推動者同意在內容 repo 新增 workflow 與發布權限（規則 B）。
- 內容 repo 至少有一座標為公開的島。

**Unresolved：**放行的筆記內文裡如果寫了內部名稱，邊界檢查認不出來，目前只靠 `preview` 的人工審查。要不要在內容 repo 另放一份禁用詞清單讓檢查步驟比對，由實作 Issue 決定。

## 評估過的替代方案

- **workflow 放本公開 repo，用 token 讀內容 repo：**公開 repo 要存一個能讀全部研究內容的祕密，日誌與 artifact 是公開的，一次寫錯就外洩。
- **匯出檔推到另一個公開 repo 或 `gh-pages` 分支：**匯出檔進 git 歷史，撤回要改寫歷史，而且改寫後舊物件仍可能取得。
- **組織入口網站直接放匯出檔：**要把檔案複製進入口網站的 repo，問題同上。入口網站只放連結。
- **在維護者的電腦匯出後手動上傳：**沒有紀錄，電腦上的未提交內容可能混進去，也無法固定工具版本。
- **內容合併後自動發布：**少一次人工確認，標錯的項目會直接公開。
- **和登入服務放同一台主機：**主機只經 WARP 可達，公開 demo 的讀者沒有 WARP；也會讓兩層共用同一台機器。

## 重新評估條件

- 組織方案不支援決定 1 或 4 需要的功能。
- 公開 demo 需要自訂網域：改之前確認和登入服務仍是不同來源，並更新威脅模型。
- 發布頻率高到兩次手動執行成為負擔。
- 組織取得可用的 environment 指定審查者：改成審查者核准部署。
