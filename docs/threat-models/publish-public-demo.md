# 威脅模型：發布公開 demo

## 範圍與日期

- 功能：[publish-the-public-demo](../adr/publish-the-public-demo.md)：在內容 repo 匯出公開層，發布成靜態網站。
- Issue：[#217](https://github.com/Innoguard-Cyber-Arch/csarc-skypiea/issues/217)。分析日期：2027-01-01。狀態：草案，只有設計。
- 不涵蓋：登入服務（見 [hosted-service](hosted-service.md)）、內容能不能公開的版權判斷、GitHub 平台本身。

## 資產

- 未放行的研究內容：未公開的卡、筆記、島，連同它們的 ID、標題與數量。
- 內部資訊：本機路徑、內部名稱。
- 發布權限：能改公開網站上內容的人與 token。
- 網站的正確性與撤回能力：撤掉的內容不能被舊的執行放回去。

## 信任邊界與資料流

- 內容 repo（私有） -> 內容 repo 的 runner：匯出與檢查。邊界 B1：公開層篩選，只有放行項目能往下走。
- runner -> Pages artifact -> 公開網站。邊界 B2：過了這裡就是公開的。
- 本公開 repo -> runner：固定 SHA 的工具。邊界 B3：外部程式碼能讀到全部研究內容。
- 維護者 -> `workflow_dispatch`。邊界 B4：誰能讓內容公開。

## 威脅

| 威脅 | STRIDE | 進入點 |
| --- | --- | --- |
| P1 未放行的內容或本機路徑進到輸出 | Information disclosure | 篩選、匯出、內容標錯 |
| P2 匯出以外的檔案被上傳（整個 checkout、暫存檔、連結指到的檔） | Information disclosure | 上傳步驟 |
| P3 沒有權限的人，或自動觸發，把內容公開 | Elevation of privilege | 觸發條件、分支上的 workflow |
| P4 重跑舊的執行，把撤掉的內容放回去 | Tampering | Actions 的重跑 |
| P5 被竄改的工具或第三方 action 讀走內容或改輸出 | Tampering、Information disclosure | 安裝工具、action 版本 |
| P6 未放行項目出現在日誌或 artifact | Information disclosure | `--dry-run` 清單、錯誤訊息 |
| P7 檢查失敗仍然發布，或發布空頁面 | Tampering | job 相依與條件 |
| P8 公開頁面的指令碼碰到登入服務 | Elevation of privilege | 來源（origin）、cookie |
| P9 內容撤回後仍在快取或他人的副本 | Information disclosure | CDN、下載、網頁存檔 |

## 現有控制

「已有」是現在的程式；「設計」是 ADR 決定、還沒實作。

| 威脅 | 控制 |
| --- | --- |
| P1 | 已有：預設拒絕的 `public_filter.py`；`public_export.py` 寫完讀回檢查被拒絕的 ID、標題與本機路徑，失敗刪除輸出（`tests/test_public_filter.py`、`tests/test_export_public.py`）。設計：上傳前再檢查一次；`preview` 人工審查放行清單與內文，`publish` 綁清單雜湊（決定 3、7）。 |
| P2 | 設計：上傳空資料夾起建的匯出目錄；清單外的檔案、連結、隱藏檔都讓檢查失敗（決定 6、7）。讀取端的連結（內容 repo 裡指到 repo 外的筆記檔）是否被拒絕還沒確認，實作 Issue 要加測試。 |
| P3 | 設計：只有 `workflow_dispatch`、`github.actor` 清單、environment 只允許預設分支、`permissions: {}` 起給（決定 3 到 5）。 |
| P4 | 設計：內容 SHA 必須是預設分支最新 commit，部署前再比對；撤回後刪舊 artifact 與執行紀錄（決定 4、9）。 |
| P5 | 設計：工具與 action 固定完整 SHA，更新走 PR；有 Pages 權限的 job 不執行本工具；沒有可偷的長期祕密（決定 2、5）。 |
| P6 | 設計：workflow 只在私有的內容 repo，日誌與執行紀錄不公開；`export-public --out` 的摘要不提被拒絕項目（已有）。 |
| P7 | 設計：部署 job 依賴匯出與檢查 job 成功，沒有略過參數；沒有公開島就失敗（決定 7、8）。 |
| P8 | 已有：公開前端沒有登入與寫入端點，匯出時做唯讀檢查。設計：Pages 網域和只經 WARP 可達的服務位址是不同來源；服務不設 cookie（[hosted-service](hosted-service.md) T15）。 |
| P9 | 設計：Unpublish 或整站覆蓋（決定 9）。 |

## 殘餘風險與處置

- 擁有者標錯分級或版權（P1）：檢查只看標記，看不出內文裡不該公開的文字。處置：降低，靠 `preview` 審查；發現後撤回。
- 工具的固定版本本身有惡意或錯誤（P5）：runner 有對外網路，讀得到全部研究內容。處置：降低，更新 SHA 時審查差異。
- 對內容 repo 有寫入權限的人可以改 workflow 或內容（P3）：分支保護與 environment 分支限制降低，無法消除。處置：接受前要由擁有者核准。
- Pages 的來源由同一帳號下的其他 Pages 網站共用（同網域、不同路徑不算不同來源）。公開 demo 不用 cookie 與瀏覽器儲存，處置：接受前要由擁有者核准；日後要存任何東西就改用專屬網域。
- 撤回後的快取與副本（P9）：收不回來。處置：接受前要由擁有者核准。
- 核准人：尚未核准。

## 審查者與審查日期

待審查；審查者帳號與日期在 PR 審查時補上。
