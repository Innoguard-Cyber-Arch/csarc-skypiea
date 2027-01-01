# 把 demo 的靜態匯出發布到登入後的網站

- **狀態：**Accepted
- **日期：**2027-01-01
- **來源 Issue：**[Issue #217](https://github.com/Innoguard-Cyber-Arch/csarc-skypiea/issues/217)
- **實作 PRs：**[PR #254](https://github.com/Innoguard-Cyber-Arch/csarc-skypiea/pull/254)、[PR #256](https://github.com/Innoguard-Cyber-Arch/csarc-skypiea/pull/256)（文件）、[PR #257](https://github.com/Innoguard-Cyber-Arch/csarc-skypiea/pull/257)（`demo` 指令）、[PR #265](https://github.com/Innoguard-Cyber-Arch/csarc-skypiea/pull/265)（未登入檢查腳本）；部署不在本 repo
- **關係：**接續 [hosted-service-and-public-demo](hosted-service-and-public-demo.md) 決定 3、4（公開層的內容規則與匯出指令），回答它 Unresolved 1 裡「公開 demo」的部分。威脅模型：[threat-models/publish-public-demo](../threat-models/publish-public-demo.md)。

## 問題與限制

`export-public --out <資料夾>` 能把放行的內容寫成靜態檔，但沒有發布位置、沒有流程、沒有決定誰能觸發。

限制：

- 研究內容在私有的內容 repo。發布流程不得把研究內容複製進本公開 repo，也不得讓未放行的內容出現在本公開 repo 的 workflow 日誌或 artifact。
- 擁有者 2027-01-01 決定：demo 仍是同一份靜態網站，但放在登入之後，不再對外公開。這取代本 ADR 與 hosted-service-and-public-demo 先前「沒有登入也能看」的寫法。訪客只需要瀏覽器。
- demo 和登入服務仍是不同的來源（origin）。
- 只有放行的公開層內容能發布；登入不放寬匯出與邊界檢查的任何規則。檔名與指令裡的 public 指的是內容分級，不是網站對誰開放。
- 匯出檔不進任何 git 歷史（hosted-service-and-public-demo 的替代方案已排除），撤回時才不會在歷史裡留下一份。
- 版權與內容能不能公開由擁有者在內容 repo 判斷；發布流程只執行判斷的結果。
- 組織的 GitHub 方案沒有私有 repo 的 Pages。擁有者 2027-01-01 決定不用 GitHub Pages，改由專用的 Cloudflare Worker 提供，從自己的 Mac 套用；不動虛擬機。

## 決定

1. **發布位置：一個放在 Cloudflare Access 之後、只提供靜態檔的小型 Cloudflare Worker。**
   - Access 應用程式以一次性驗證碼做兩步登入；不需要 DNS zone；訪客只需要瀏覽器。
   - Worker 對每一個請求（含每一個靜態檔）先驗證 Access 權杖（簽章、issuer、audience、有效期限），缺少、不符或無法驗證就拒絕。Cloudflare 預設可以不執行 Worker 程式就回靜態檔，部署端必須讓程式先執行（`run_worker_first`）。
   - 除了讀取靜態檔本身，沒有其他 binding，也沒有祕密；和其他任何網站分開，一個 Worker 只放這個 demo。
   - 版本預覽網址（Version URLs，`preview_urls`）保持關閉。
   - Worker 程式、Access 應用程式、帳號、名稱、網址與設定檔屬於部署，在本 repo 之外管理。
2. **發布的單位是私有內容 repo 裡一個不可變的 GitHub release。**
   - 非 prerelease、啟用不可變（immutable）並帶 release attestation。
   - 只有一個 tar 資產：`export-public` 寫出的靜態檔，加上 `manifest.json`（`schema_version`，以及 `static_assets`：每個路徑到 sha256）。`manifest.json` 由打包步驟（`demo pack`）從匯出清單產生。
   - 部署端用三個值指定版本：tag、tar 的 SHA-256、repository id。
   - release 說明另記內容 commit SHA、工具的完整 commit SHA、匯出日期與 `export-manifest.json` 的 SHA-256。
   - 這個 release 只能建在私有的內容 repo，絕不建在本公開 repo。release 資產不進 git 歷史。
   - 建立 release 需要擁有者另外授權；本公開 repo 只提供工具與檢查指令，沒有部署權限。
3. **只由擁有者在自己的 Mac 手動執行，分兩步。**沒有排程、沒有 CI、沒有內容更新後自動發布。
   - `preview`：從內容 repo 乾淨的 checkout（沒有未提交或未追蹤的檔案，commit 等於遠端預設分支最新的 commit）用固定的工具版本匯出到任何 git 工作目錄之外的新空資料夾，跑檢查，列出放行項目與清單 SHA-256。不部署，也不建 release。
   - 擁有者看過 `preview` 並授權後，把那份匯出打包成決定 2 的 release。
   - `publish`：指定 tag、tar 的 SHA-256 與 repository id，下載、驗證並套用。發布前要另外再問擁有者一次。
4. **只發布 `export-public` 的輸出。**網站的靜態檔只有 `export-public` 寫出的檔案，打包與套用都不加檔、不改檔；`manifest.json` 只用來驗證，部署設定放在資料夾外面。
5. **套用前重跑邊界檢查。**`export-public` 寫完會自己檢查一次。`publish` 在上傳前再跑一次獨立檢查（也可以單獨執行 `demo check`）：
   - repository id 是內容 repo；release 是指定的 tag、不是 prerelease、不可變且 attestation 驗證通過；tar 的 SHA-256 等於指定的值；
   - tar 裡的每個檔案都列在 `manifest.json` 且雜湊相符，沒有清單外的檔案、連結、隱藏檔或跑出資料夾的路徑；
   - 用 release 紀錄的內容 commit 重新跑公開邊界檢查（被拒絕項目的 ID 與標題、本機路徑）與前端唯讀檢查，並重新匯出，和 tar 裡的檔案逐位元組相同；
   - 那個內容 commit 仍是遠端預設分支最新的 commit，舊版本不能把撤掉的內容放回去；
   - 至少有一座放行的公開島。沒有就拒絕並說明原因，不發布空頁面。
6. **失敗就不發布。**任何檢查失敗、讀不到遠端或中途取消，就不上傳，網站維持原狀。沒有略過檢查的參數。
7. **部署憑證。**只給部署這一件事用的 API token，由擁有者放在 Mac 的系統鑰匙圈，只在套用時讀出，不寫進任何檔案、repo 或日誌，並設到期日。權限取能部署 Worker 的最小值；Cloudflare 文件上沒有看到可以限定到單一 Worker 的範圍。
8. **撤回。**
   - 立即下架：刪除這個 Worker，整個網站和它的舊版本一起消失。
   - 換掉內容：在內容 repo 把該項目改成不公開（或回復舊內容成為新的 commit），照決定 3 做新版本發布。
   - 禁止用 Cloudflare 的 rollback 換回舊版本：它不經過決定 5 的檢查。
   - 下架後刪掉含該內容的 release（不可變的 release 不能改，只能整個刪除）與本機的匯出資料夾和下載的 tar。
   - 已經被別人下載、快取或存檔的內容收不回來。
9. **誰能登入（擁有者 2027-01-01 決定）。**名冊上的每個人（角色 `users` 以上），和登入服務裡 `users` 看得到的公開層一致。名單設在 Access，不在本 repo；移除一個人要改名單，並撤銷或等到他的登入工作階段到期。
10. **登入要先於內容。**Access 應用程式與權杖驗證生效後，才能第一次上傳內容。部署端驗收條件（擁有者接受剩餘風險時附帶）：每次套用後確認沒有登入時，首頁與任一 `data/` 檔都打不開。`demo` 指令看不到部署端，不會替這兩項把關。

維護：擁有者維護部署端的設定與套用步驟；工具版本更新前審查差異。匯出與檢查指令在本 repo，用測試驗證。

**開工前的前提**（這份只做設計，下列都還沒有確認或建立）：

- 擁有者同意建立 Worker、Access 應用程式、部署 token 與套用步驟；建立 release 與第一次發布各自另外授權。
- 內容 repo 在組織方案下能用不可變 release 與 release attestation（尚未確認）。
- 內容 repo 至少有一座標為公開的島。

**Unresolved：**
放行的筆記內文裡如果寫了內部名稱，邊界檢查認不出來，目前只靠 `preview` 的人工審查，禁用詞清單還沒決定。release 保存多久、登入工作階段多長、登入紀錄保存多久由部署端決定。

## 評估過的替代方案

- **GitHub Pages（上一版設計）：**組織方案沒有私有 repo 的 Pages。放到公開 repo 的 Pages 又會讓匯出檔或研究內容離開私有邊界。
- **workflow 放本公開 repo，用 token 讀內容 repo：**公開 repo 要存一個能讀全部研究內容的祕密，日誌與 artifact 是公開的，一次寫錯就外洩。
- **內容 repo 的 workflow 部署到 Worker：**要在 CI 放一個長期的部署 token。好處是有伺服器端紀錄；擁有者選擇從自己的 Mac 套用。
- **匯出檔推到另一個公開 repo 或分支：**匯出檔進 git 歷史，撤回要改寫歷史，而且改寫後舊物件仍可能取得。
- **組織入口網站或其他網站的 Worker 一起放：**匯出檔要進那個網站的 repo 或部署流程，撤回與憑證範圍也會互相牽動。入口網站只放連結。
- **不用登入、對外公開（本 ADR 先前的寫法）：**擁有者 2027-01-01 決定改放在登入之後。
- **只靠 Access、Worker 不驗權杖：**Access 被關掉、路由設錯或多出另一條網址時，網站會直接對外。
- **內容合併後自動發布：**少一次人工確認，標錯的項目會直接公開。
- **由登入服務提供這份靜態檔：**demo 和研究資料的服務會共用同一個來源與同一台機器；撤回與部署也綁在一起。

## 重新評估條件

- 需要第二個人發布，或需要伺服器端的發布紀錄：改由 CI 套用，並重寫憑證與權限的部分。
- Cloudflare 提供可限定單一 Worker 的 token：改用它。
- demo 換網址、換登入方式或要重新對外公開：改之前確認和登入服務仍是不同來源，並更新威脅模型。
- 發布頻率高到兩次手動執行成為負擔。
- 組織方案支援私有 repo 的 Pages：可以重新比較，不自動改回。
