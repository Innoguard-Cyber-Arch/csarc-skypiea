# bibliopolis-open 研究（2026-12-07）

來源：https://github.com/copper0722/bibliopolis-open ，shallow clone 到 session 暫存目錄唯讀閱讀，沒有執行任何程式。

> 2026-12-09 維護者決定：只參考它的概念，程式、資料格式、引擎和美術全部自己做，畫面用 Three.js 做成 3D。下面「可直接借」裡關於格式、`library.json` 匯出和欄位對照的項目都不再採用，界線見 [research-islands-and-local-gui](adr/research-islands-and-local-gui.md) 決定 4。

狀態：v0.5.0（pyproject），2026-10-26 建立，最後 push 2026-10-31，3 stars，0 forks，沒有 GitHub Release。MIT。

## 它是什麼

把文獻收藏「蓋成一座城邦」的視覺化與整理引擎：一篇文獻一棟房子，主題是路，子主題是岔路，主題樹的根是市政廳，
沒分類的放環形大道。輸入兩個 JSON（library、topic tree），輸出 city.json（幾何與結構）和 SVG。
是私人自用專案的開源抽出版；私人 repo 從 release tag 拿引擎，用 parity test 對照。

不做：下載 PDF、存全文、RAG、網路抓 metadata、檢視器（還沒有）、Zotero 匯入（還沒有）。

## 選型

| 面向 | 選擇 |
| --- | --- |
| 語言 | Python 3.11+，只用標準庫，零依賴；測試只要 pytest |
| 格式 | JSON 輸入，JSON Schema 2020-12（`schema/`），另外程式檢查 id 唯一、topic 存在、無環、深度 ≤64；錯誤一次列最多 20 個並指出位置 |
| 文獻欄位 | id、title、authors、year、doi、added_at、type、tags、topics；annex_of／annex_form（附屬文獻，如評論信） |
| 分類 | 自備主題樹（Zotero collection 樹）或 OpenAlex 四層分類（domain／field／subfield／topic） |
| 手動建城 | event sourcing：append-only log，fold 出城市；undo 是事件；存 SQLite 或 JSON world file，兩者可互轉 |
| 決定性 | 同輸入逐位元組同輸出；golden files 用 sha256 釘住；圖也逐位元組比對 |
| 建議 | `suggest_road`、`suggest_file`、`suggest_merge`：純規則、不用模型、不連網 |
| 檔案寫入 | 暫存檔加 hard link 發布，不覆蓋；有 threat model |
| 版權 | 不存全文、摘要、圖表、影音，只存書目、分類、自己的筆記 |
| Git | 只放文字和程式，不用 LFS；唯一例外是 docs/images 下 ≤1 MiB 的 PNG |
| CI | 不用 GitHub Actions；push 前本機跑測試和 scrub gate（擋私人資訊） |
| 文件 | 程式與 agent 文件英文，給人看的中英雙語（台灣用語）；AGENTS.md，CLAUDE.md／GEMINI.md 是 symlink |
| 規模 | bibliopolis/ 約 6,900 行，53 個測試檔 |

## 對研究筆記 POC 的意義

可直接借：
1. 來源卡欄位照它的 library item（id、title、authors、year、doi、added_at、type、tags、topics、annex_of），csarc-skypiea 就能匯出 library.json，免費得到研究收藏的城市圖。
2. OpenAlex：用 DOI 查 OpenAlex（免費、開放 API）自動補 metadata 和四層主題分類，intake 少做很多事。
3. 原則一致：全文不進 git，只放書目、分類、筆記。我們再多一軌 R2 放 PDF。
4. check 的做法：JSON Schema 加程式檢查，一次列出所有錯誤和位置。
5. annex：勘誤、撤稿、評論信掛在原文旁邊；資安上可對應 advisory 更新。
6. 決定性輸出與 golden files，讓 agent 改動可以逐位元組驗證。

不借或要小心：
- 它不碰 PDF 和 RAG；我們的 fetch、queue、R2、RAG 同步都要自己做。
- 早期、單一作者、3 stars、無 CI；當參考與格式相容就好，不當依賴。要用就釘 commit。
- event sourcing 對我們偏重：git 歷史已經記錄變更。
- 它以 Zotero 為中心。值得另外評估：要不要讓團隊用 Zotero group library 當收集入口（瀏覽器外掛處理人工下載與 metadata）。

## 補充：上層套件與同作者的相關 repo（2026-12-07）

- bibliopolis-open 沒有第三方依賴（import 全是標準庫），也沒有發布到 PyPI（pypi.org/pypi/bibliopolis 回 404）。上游是作者沒公開的私人 repo。
- 同作者的相關公開 repo（都是 MIT）：
  - corpus-capture：MV3 瀏覽器外掛，把正在讀的文章頁打包成單一 HTML，送到自架的接收端；附出版社 profile 與公開的接收協定。
  - journal-toc-bundler：依期刊目錄批次抓文章（瀏覽器或 RSS／Crossref），PDF 用 MinerU 轉 Markdown，再登記到 PostgreSQL。
- 維護者決定：保留城邦概念，不直接引用，底層自己決定。ADR 在 [docs/adr/](adr/)。
