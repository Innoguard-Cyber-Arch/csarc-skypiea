# 威脅模型：發布公開 demo

## 範圍與日期

- 功能：[publish-the-public-demo](../adr/publish-the-public-demo.md)：在擁有者的 Mac 匯出公開層，打包成內容 repo 的不可變 release，套用到只提供靜態檔的 Cloudflare Worker。
- Issue：[#217](https://github.com/Innoguard-Cyber-Arch/csarc-skypiea/issues/217)。分析日期：2027-01-01。狀態：草案，只有設計。
- 不涵蓋：登入服務（見 [hosted-service](hosted-service.md)）、內容能不能公開的版權判斷、Cloudflare 與 GitHub 平台本身、部署端在本 repo 之外管理的帳號設定。

## 資產

- 未放行的研究內容：未公開的卡、筆記、島，連同它們的 ID、標題與數量。
- 內部資訊：本機路徑、內部名稱。
- 發布權限：部署 token、能登入 Cloudflare 帳號的人。
- 網站的正確性與撤回能力：撤掉的內容不能被舊版本放回去。

## 信任邊界與資料流

- 內容 repo（私有） -> 擁有者的 Mac：取得內容與匯出。邊界 B1：公開層篩選，只有放行項目能往下走。
- Mac -> 內容 repo 的 release -> Mac：固定的 tar。邊界 B5：下載回來的要先驗證。
- Mac -> Worker 靜態資產 -> 公開網站。邊界 B2：過了這裡就是公開的。
- 本公開 repo -> Mac：固定版本的工具。邊界 B3：外部程式碼能讀到全部研究內容與 Mac 上的東西。
- Mac 鑰匙圈 -> Cloudflare API。邊界 B4：持有 token 就能改公開網站。

## 威脅

| 威脅 | STRIDE | 進入點 |
| --- | --- | --- |
| P1 未放行的內容或本機路徑進到輸出 | Information disclosure | 篩選、匯出、內容標錯 |
| P2 匯出以外的檔案被上傳（checkout、暫存檔、連結指到的檔、部署設定） | Information disclosure | 套用步驟指到的資料夾 |
| P3 擁有者以外的人或程式改公開網站 | Elevation of privilege | 部署 token、Cloudflare 帳號 |
| P4 舊版本把撤掉的內容放回去 | Tampering | 重套舊 release、rollback |
| P12 release 或 tar 被換掉或偽造 | Tampering | 內容 repo 的 release、下載 |
| P5 被竄改的工具讀走內容或改輸出 | Tampering、Information disclosure | 安裝工具與部署工具 |
| P6 舊部署版本的網址仍能讀到撤掉的內容 | Information disclosure | Version URLs |
| P7 檢查失敗或被略過仍然發布，或發布空頁面 | Tampering | 套用步驟、直接呼叫部署工具 |
| P8 公開頁面的指令碼碰到登入服務 | Elevation of privilege | 來源（origin）、cookie |
| P9 內容撤回後仍在快取或他人的副本 | Information disclosure | 邊緣節點、下載、網頁存檔 |
| P10 Mac 上的研究內容、版本資料夾或 token 被取走 | Information disclosure | 備份、同步資料夾、惡意程式 |
| P11 事後查不出誰在什麼時候發布了什麼 | Repudiation | 版本紀錄只在本機 |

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
| P8 | 已有：公開前端沒有登入與寫入端點，匯出時做唯讀檢查。設計：專用 Worker 和只經 WARP 可達的服務位址是不同來源；服務不設 cookie（[hosted-service](hosted-service.md) T15）。 |
| P9 | 設計：刪除 Worker 或整站覆蓋（決定 8）。靜態資產預設回 `Cache-Control: public, max-age=0, must-revalidate`；新部署傳到各節點需要時間。 |
| P10 | 設計：匯出資料夾放在 git 工作目錄之外，撤回時和 release、tar 一起刪除（決定 3、8）；token 只在鑰匙圈。 |
| P11 | 設計：不可變 release 與 attestation 記下版本、內容與工具的 SHA、日期、清單雜湊（決定 2）；誰在什麼時候套用只看得到部署歷史。
| P12 | 已有：以 tag、tar SHA-256、repository id 指定版本，套用前驗證不可變與 attestation（決定 2、5）。 |

## 殘餘風險與處置

### 擁有者已接受（2027-01-01，上一版設計的五項）

| 編號 | 風險 | 在這一版 |
| --- | --- | --- |
| 1 | 擁有者標錯分級或版權，檢查只看標記（P1）。降低：`preview` 審查，發現後撤回 | 仍然適用 |
| 2 | 工具的固定版本本身有惡意或錯誤，執行它的機器有對外網路、讀得到全部研究內容（P5）。降低：更新時審查差異 | 仍然適用，執行的機器改成擁有者的 Mac |
| 3 | 對內容 repo 有寫入權限的人可以改內容或發布流程 | 改內容的部分仍然適用；流程不再放在內容 repo |
| 4 | 公開網站和同帳號的其他 Pages 網站同一來源 | 不再適用（不用 Pages） |
| 5 | 撤回後的快取與副本收不回來（P9） | 仍然適用 |

### 這一版新增，尚未接受

- 舊部署版本由 Cloudflare 保留（至少 30 天與最近 100 個），文件上沒有看到可以單獨刪除某一版。帳號裡的人可以 rollback 到含撤掉內容的版本；`preview_urls` 若被打開，舊版本可以用網址讀到（P4、P6）。降低：關閉 `preview_urls`；要徹底移除就刪除 Worker。
- 部署 token 在 Mac 上，權限範圍大於這一個 Worker；Mac 被入侵時，攻擊者可以改公開網站或帳號裡的其他 Worker（P3、P10）。
- 檢查和部署在同一台機器、由同一個人執行，直接呼叫部署工具就能略過全部檢查；Cloudflare 帳號的其他管理者也能改網站（P3、P7）。
- 研究內容的 checkout、匯出資料夾與下載的 tar 在個人電腦上，會進到那台電腦的備份（P10）。
- 套用本身沒有獨立紀錄，只剩 Cloudflare 的部署歷史；撤回時刪除 release，版本紀錄也跟著消失（P11）。

這五項等擁有者回答後才算接受。

## 審查者與審查日期

待審查；審查者帳號與日期在 PR 審查時補上。
