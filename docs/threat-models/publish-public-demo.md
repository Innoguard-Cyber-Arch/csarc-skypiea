# 威脅模型：發布登入後的 demo

## 範圍與日期

- 功能：[publish-the-public-demo](../adr/publish-the-public-demo.md)：在擁有者的 Mac 匯出公開層，打包成內容 repo 的不可變 release，套用到 Cloudflare Access 之後、只提供靜態檔的 Cloudflare Worker。擁有者 2027-01-01 決定 demo 不再對外公開。
- Issue：[#217](https://github.com/Innoguard-Cyber-Arch/csarc-skypiea/issues/217)。分析日期：2027-01-01。狀態：草案，只有設計。
- 不涵蓋：登入服務（見 [hosted-service](hosted-service.md)）、內容能不能公開的版權判斷、Cloudflare 與 GitHub 平台本身、部署端在本 repo 之外管理的帳號、Worker 程式與 Access 設定（下面只寫對它們的要求）。

## 資產

- 未放行的研究內容：未公開的卡、筆記、島，連同它們的 ID、標題與數量。
- 內部資訊：本機路徑、內部名稱。
- 發布權限：部署 token、能登入 Cloudflare 帳號的人。
- 讀取權限：登入名單、訪客的信箱與登入工作階段。
- 網站的正確性與撤回能力：撤掉的內容不能被舊版本放回去。

## 信任邊界與資料流

- 內容 repo（私有） -> 擁有者的 Mac：取得內容與匯出。邊界 B1：公開層篩選，只有放行項目能往下走。
- Mac -> 內容 repo 的 release -> Mac：固定的 tar。邊界 B5：下載回來的要先驗證。
- Mac -> Worker 靜態資產 -> demo 網站。邊界 B2：過了這裡，能登入的人都看得到，而且可以自行轉存。
- 訪客瀏覽器 -> Cloudflare Access -> Worker。邊界 B6：沒有有效 Access 權杖的請求不能拿到任何檔案。
- 本公開 repo -> Mac：固定版本的工具。邊界 B3：外部程式碼能讀到全部研究內容與 Mac 上的東西。
- Mac 鑰匙圈 -> Cloudflare API。邊界 B4：持有 token 就能改網站，包括拿掉 Worker 的權杖驗證。

## 威脅

| 威脅 | STRIDE | 進入點 |
| --- | --- | --- |
| P1 未放行的內容或本機路徑進到輸出 | Information disclosure | 篩選、匯出、內容標錯 |
| P2 匯出以外的檔案被上傳（checkout、暫存檔、連結指到的檔、部署設定） | Information disclosure | 套用步驟指到的資料夾 |
| P3 擁有者以外的人或程式改網站 | Elevation of privilege | 部署 token、Cloudflare 帳號 |
| P4 舊版本把撤掉的內容放回去 | Tampering | 重套舊 release、rollback |
| P12 release 或 tar 被換掉或偽造 | Tampering | 內容 repo 的 release、下載 |
| P5 被竄改的工具讀走內容或改輸出 | Tampering、Information disclosure | 安裝工具與部署工具 |
| P6 舊部署版本的網址仍能讀到撤掉的內容 | Information disclosure | Version URLs |
| P7 檢查失敗或被略過仍然發布，或發布空頁面 | Tampering | 套用步驟、直接呼叫部署工具 |
| P8 demo 頁面的指令碼碰到登入服務 | Elevation of privilege | 來源（origin）、cookie |
| P9 內容撤回後仍在快取或他人的副本 | Information disclosure | 邊緣節點、下載、網頁存檔 |
| P10 Mac 上的研究內容、版本資料夾或 token 被取走 | Information disclosure | 備份、同步資料夾、惡意程式 |
| P11 事後查不出誰在什麼時候發布了什麼 | Repudiation | 版本紀錄只在本機 |
| P13 沒有登入的人讀到網站 | Information disclosure | Access 或 Worker 設定錯、靜態檔繞過 Worker 程式、另一條網址 |
| P14 不該看的人能登入 | Information disclosure | 名單太寬、移除後工作階段仍有效、信箱被盜 |
| P15 偽造或重放 Access 權杖 | Spoofing | Worker 的權杖驗證、被取走的 cookie |

## 現有控制

「已有」是現在的程式；「設計」是 ADR 決定、本 repo 的程式還沒做到（部署端的部分）。

| 威脅 | 控制 |
| --- | --- |
| P1 | 已有：預設拒絕的 `public_filter.py`；`public_export.py` 寫完讀回檢查被拒絕的 ID、標題與本機路徑，失敗刪除輸出（`tests/test_public_filter.py`、`tests/test_export_public.py`）。已有：`demo check`／`demo publish` 套用前再檢查一次（`tests/test_public_demo.py`）。設計：`preview` 人工審查放行清單與內文，之後才授權建立 release，`publish` 綁 tar 雜湊（決定 2、3、5）。 |
| P2 | 已有：只交給部署程式 tar 裡 `manifest.json` 列出的檔案；清單外的檔案、連結、隱藏檔、跑出資料夾的路徑讓檢查失敗（決定 4、5）。`demo` 指令拒絕 commit 裡的連結與 submodule，並從乾淨的複本匯出；單獨執行 `export-public` 沒有這項檢查。 |
| P3 | 設計：專用 token、放鑰匙圈、設到期日（決定 7）；不自動發布（決定 3）。 |
| P4 | 已有：release 的內容 commit 必須是遠端預設分支最新的 commit；設計：不使用 rollback（決定 5、8）。 |
| P5 | 設計：工具固定完整 commit SHA 並記在 release，更新前審查差異（決定 2）。部署工具的版本由部署端固定。 |
| P6 | 設計：`preview_urls` 關閉；下架時刪除整個 Worker（決定 1、8）。 |
| P7 | 已有：套用步驟先檢查後上傳，沒有略過參數；沒有公開島就失敗（決定 5、6）。繞過套用步驟直接部署擋不住，見殘餘風險。 |
| P8 | 已有：demo 前端沒有登入與寫入端點，匯出時做唯讀檢查。設計：專用 Worker 和登入服務是不同來源；服務自己不設 cookie（[hosted-service](hosted-service.md) T15），Access 的 cookie 由平台按應用程式發給。 |
| P9 | 設計：刪除 Worker 或整站覆蓋（決定 8）。靜態資產預設回 `Cache-Control: public, max-age=0, must-revalidate`；新部署傳到各節點需要時間。 |
| P10 | 設計：匯出資料夾放在 git 工作目錄之外，撤回時和 release、tar 一起刪除（決定 3、8）；token 只在鑰匙圈。 |
| P11 | 設計：不可變 release 與 attestation 記下版本、內容與工具的 SHA、日期、清單雜湊（決定 2）；誰在什麼時候套用只看得到部署歷史。
| P12 | 已有：以 tag、tar SHA-256、repository id 指定版本，套用前驗證不可變與 attestation（決定 2、5）。 |
| P13 | 設計：Access 在前面，Worker 對每個請求（含靜態檔）再驗權杖，驗不了就拒絕；`preview_urls` 關閉；登入先於第一次上傳，每次套用後確認未登入被拒絕（決定 1、10）。「未登入被拒絕」用 `scripts/demo_login_check.py` 檢查，權杖驗證本身本 repo 檢查不到。 |
| P14 | 設計：名單是名冊上角色 `users` 以上（擁有者 2027-01-01 決定），設在 Access，移除時撤銷工作階段或等到期；登入用寄到信箱的一次性驗證碼（決定 1、9）。 |
| P15 | 設計：驗簽章、issuer、audience 與有效期限（決定 1）。有效期限內的權杖仍可重放。 |

## 殘餘風險與處置

### 擁有者已接受（2027-01-01，上一版設計的五項）

| 編號 | 風險 | 在這一版 |
| --- | --- | --- |
| 1 | 擁有者標錯分級或版權，檢查只看標記（P1）。降低：`preview` 審查，發現後撤回 | 仍然適用；看得到的人縮小到能登入的人 |
| 2 | 工具的固定版本本身有惡意或錯誤，執行它的機器有對外網路、讀得到全部研究內容（P5）。降低：更新時審查差異 | 仍然適用，執行的機器改成擁有者的 Mac |
| 3 | 對內容 repo 有寫入權限的人可以改內容或發布流程 | 改內容的部分仍然適用；流程不再放在內容 repo |
| 4 | 公開網站和同帳號的其他 Pages 網站同一來源 | 不再適用（不用 Pages） |
| 5 | 撤回後的快取與副本收不回來（P9） | 仍然適用；能留下副本的只剩登入過的人與他們轉給的人 |

### 改放登入之後，原有風險的變化

- 減少：標錯分級、撤回後的副本、舊版本（rollback 後仍在登入之後），影響範圍從任何人縮小到能登入的人。
- 增加：部署 token 或帳號管理者除了改內容，還能拿掉登入或權杖驗證，讓網站對外（P3、P13）。
- 新增：P13、P14、P15。

### 這一版新增：擁有者已接受（2027-01-01）

接受時附帶部署端驗收條件：部署後沒有登入時，首頁與任一 `data/` 檔都打不開（決定 10）。這個條件尚未驗收；套用後用 `scripts/demo_login_check.py` 檢查。

- 舊部署版本由 Cloudflare 保留（至少 30 天與最近 100 個），文件上沒有看到可以單獨刪除某一版。帳號裡的人可以 rollback 到含撤掉內容的版本（政策禁止，技術上擋不住）；`preview_urls` 若被打開，舊版本有另一條網址（P4、P6、P13）。降低：關閉 `preview_urls`；要徹底移除就刪除 Worker。
- 部署 token 在 Mac 上，權限範圍大於這一個 Worker；Mac 被入侵時，攻擊者可以改網站、拿掉權杖驗證，或改帳號裡的其他 Worker（P3、P10、P13）。降低：設到期日、放鑰匙圈。
- 檢查和部署在同一台機器、由同一個人執行，直接呼叫部署工具就能略過全部檢查；Cloudflare 帳號的其他管理者也能改網站（P3、P7）。
- 研究內容的 checkout、匯出資料夾與下載的 tar 在個人電腦上，會進到那台電腦的備份（P10）。
- 套用本身沒有獨立紀錄，只剩 Cloudflare 的部署歷史；撤回時刪除 release，版本紀錄也跟著消失（P11）。
- Access 或 Worker 設定錯誤會讓網站對外，`demo` 指令檢查不到（P13）。降低：Worker 自己驗權杖、每次套用後確認未登入被拒絕。
- 登入強度等於訪客信箱的安全；信箱被盜就能讀 demo（P14）。
- 移除的人在工作階段到期或被撤銷前仍能讀；已拿到的權杖在到期前可以重放（P14、P15）。
- 能登入的人可以存下並轉傳內容（P9）。
- Cloudflare Access 會處理並記錄訪客的信箱與登入時間。

## 審查者與審查日期

待審查；審查者帳號與日期在 PR 審查時補上。
