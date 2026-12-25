# 檔案和筆記雙軌儲存，雲地都能放

- **狀態：**Accepted
- **日期：**2026-12-07
- **來源 Issue：**[Issue #1](https://github.com/Innoguard-Cyber-Arch/csarc-skypiea/issues/1)
- **實作 PR：**[PR #2](https://github.com/Innoguard-Cyber-Arch/csarc-skypiea/pull/2)

## 問題與限制

- PDF 等原檔不能進 git：有版權問題，檔案也大。筆記要進 git，才能追蹤歷史、還原和比較版本（2026-12-07 確認）。
- 為了共用，原檔要能放在本機，也要能放在自架的雲端儲存，例如 Cloudflare R2；筆記放在哪個 repo，由 `config.toml` 指定。
- 團隊的 bucket 由團隊自己的基礎設施建立。

## 決定

**檔案軌**

- 每個檔案以 sha256 定址：`blobs/sha256/<前兩碼>/<完整雜湊>`。同一份檔案只存一次，換了檔名也認得出來，寫入以後不再修改。
- 衍生檔另外放，並記下它是從哪個檔案、用哪個工具和版本產生的：`derived/<來源雜湊>/<種類>/...`，種類例如 `text`、`markdown`、`thumbnail`。
- 儲存後端是外掛式，第一版支援兩種：本機資料夾，以及 S3 相容儲存（R2、MinIO）。一個工作區可以設定多個 store，例如本機加 R2。寫入時寫到所有標成「主要」的 store，讀取時依設定順序找。
- 每個 store 可以設定分級上限，超過上限的檔案不會寫進去。

**筆記軌**

- 筆記 repo 只放文字：來源卡（YAML）、筆記與專案（Markdown）。
- 來源卡用雜湊指向檔案，不放檔案本身，也不放本機路徑。
- 筆記的變更用 PR 進 main，`check` 通過就合併，不需要人工審閱（2026-12-07 確認）。`check` 是唯一的合併門檻，所以格式、雜湊、分級、引用的規則都要寫進 `check`，不靠人工把關。

**團隊工作區：多人共同編輯**（2026-12-07）

團隊工作區的成員共用一個筆記 repo 和一個雲端 bucket，每個人用同一套套件、各自的電腦。

- 筆記：每人 clone 筆記 repo，在分支上改，用 PR 合併，`check` 通過就合併。這是非同步的共同編輯，不是即時共編；內容有不同意見時，再開一個 PR 修改，git 歷史保留每個版本。
- 檔案有兩種用法，每次都可以選：
  1. **同步到自己的電腦**：依需要拉檔案到本機快取，也可以整批預載。快取有容量上限，用不到的會先清掉；每次讀取都用 sha256 驗證。
  2. **不下載，直接讀 bucket**：套件發一個短效的連結（S3 presigned URL，或經 Access 驗證的 Worker），閱讀器用 HTTP Range 只拉需要的那幾頁。搜尋時用衍生的文字檔，不用拉 PDF。S3 相容實作（MinIO）已實測 Range 和 presigned URL，結果見下方「Range 與短效連結實測」。
- 寫入：上傳到 bucket 並驗證雜湊，才算入庫。因為用內容定址、不覆寫，不會撞到 R2「同一個 key 每秒只能寫一次」的限制。
- 權限：成員拿不到 bucket 的管理金鑰。讀用短效連結；寫用只限這個 bucket、只能讀寫物件的 token。

**R2 的容量與價格**（Cloudflare 官方文件，Limits 頁 2026-12-01、Pricing 頁 2026-10-30）

| 項目 | 數字 |
| --- | --- |
| 每個 bucket 的容量、物件數 | 不限 |
| bucket 數 | 預設上限 100,000 |
| 單一檔案 | 最大約 5 TiB；單次上傳最大 5 GiB，更大要分段（最多 10,000 段） |
| 檔名（key） | 最長 1,024 bytes |
| 免費額度（每月，只限 Standard） | 儲存 10 GB-month、Class A 100 萬次、Class B 1,000 萬次 |
| Standard 價格 | 儲存每 GB-month US$0.015；Class A 每百萬次 US$4.50；Class B 每百萬次 US$0.36 |
| Infrequent Access | 儲存 US$0.01；讀取每 GB 加收 US$0.01；最短存 30 天 |
| 下載流量（egress） | 免費 |

估算：1,000 份 PDF、每份 5 MB，約 5 GB，在免費額度內。

**兩軌之間**

- 用 ID 連結：作品 ID、版本 ID、檔案雜湊（見 [document-identity-and-versions](document-identity-and-versions.md)）。
- `check` 指令確認兩邊一致：每個引用都找得到來源卡，每個標成「已下載」的版本都找得到檔案。

**Range 與短效連結實測**（S3 相容實作：MinIO，2026-12-07）

- 環境：本機 Docker 跑 MinIO `RELEASE.2026-12-07T00-10-36Z`（`cgr.dev/chainguard/minio` 映像檔；2026-12-07 時拿不到 MinIO 官方在 Docker Hub、quay.io 的映像檔）。測完停掉並移除該測試環境。
- 方法：用 `csarc-skypiea` 的 S3 store 寫入一個 5,243,003 bytes 的隨機檔，再用 `store link` 發的 presigned URL 和 store 本身的 Range 讀取逐項檢查。另用 300,000 bytes 的檔案跑一次 CLI（`store put`、`verify`、`range`、`link` 加 `curl -r`、`get`）。

| 項目 | 請求 | 結果 |
| --- | --- | --- |
| 一般範圍 | `Range: bytes=0-99` | HTTP 206，`Content-Range: bytes 0-99/5243003`，100 bytes 與原檔相同 |
| 讀到結尾 | `Range: bytes=5242003-` | HTTP 206，1,000 bytes 與原檔結尾相同 |
| 結尾後綴 | `Range: bytes=-500` | HTTP 206，最後 500 bytes 相同 |
| store 的 Range 讀到結尾 | 從 5,242,003 讀 4,096 bytes | 只回 1,000 bytes，與原檔結尾相同 |
| 超出範圍 | `Range: bytes=5243003-` | HTTP 416；store 的 Range 讀取回報錯誤，不回空內容 |
| 整檔讀取 | 不帶 Range | HTTP 200，5,243,003 bytes，sha256 與檔名雜湊相同 |
| 竄改連結 | 換掉 URL 裡的雜湊 | HTTP 403 |
| 過期連結 | 有效 1 秒，2.5 秒後讀 | HTTP 403 |
| 重複寫入 | 同一檔再 `put` 一次 | 沒有覆寫，回報已存在並驗證既有物件 |
| 本機快取 | `store get` | 第一次從 MinIO 拉進快取，sha256 相符；第二次直接用快取並重算 sha256 |

在本機回環網路上，100 bytes 的 Range 讀取約 10 毫秒，整檔 5 MB 約 0.4 秒。這只證明 Range 和短效連結的行為正確，不代表雲端的延遲。

ownership 與驗證：檔案層的維護者負責。自動測試涵蓋本機 store 和一個記憶體裡的假 S3 服務（檢查簽章、連結過期、內容雜湊、`If-None-Match` 與 Range），不需要 Docker 或真的 bucket；MinIO 只做上面的手動實測。雜湊不符就拒絕寫入。

## 評估過的替代方案

- 每個筆記 PR 都要人工審閱後才合併：原本的做法。2026-12-07 確認不需要：筆記量大時審閱會變成瓶頸，而機械性的錯誤由 `check` 擋下；內容判斷留給後續的 PR 修改。
- Git LFS：仍然把檔案綁在 git 主機上；不同工作區要分開時很難處理；費用與容量也受主機限制。
- 檔案和筆記放在同一個資料夾（papis、Zotero 的做法）：就沒辦法讓筆記進 git、檔案不進 git。
- 只用 Dropbox 或雲端硬碟：沒有內容定址，去不了重複，也不容易確認檔案有沒有被改過。

## 重新評估條件

- 如果需要 S3 以外的後端（例如 SharePoint、WebDAV），新增外掛，不改定址方式。
- 如果單一檔案大到不適合整檔雜湊（例如影片），再考慮分塊。
- 如果有錯誤或不該公開的內容因為沒人審閱而合併進 main，重新評估是否對特定分級或特定目錄加上人工審閱。
- 換成其他 S3 相容服務時，照上面的表重跑一次 Range 與短效連結實測，結果加在同一節。
