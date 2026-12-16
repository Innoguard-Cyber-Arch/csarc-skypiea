# 文件身分：作品、版本、檔案三層

- **狀態：**Accepted
- **日期：**2026-12-07
- **來源 Issue：**[Issue #1](https://github.com/Innoguard-Cyber-Arch/csarc-skypiea/issues/1)
- **實作 PR：**[PR #2](https://github.com/Innoguard-Cyber-Arch/csarc-skypiea/pull/2)

## 問題與限制

- 同名文件可能有好幾個版本，例如研討會版和正式發表版內容不同（2026-12-07 確認）。
- 同名不代表同一個作品；不同名也可能是同一個作品，例如預印本改過標題。
- 同一個版本可能有好幾個檔案，例如出版社的 PDF 和作者自己放出的 PDF。
- 資料要能餵給 RAG。rag 服務的 `doc_id` 只接受 `[A-Za-z0-9._:@-]`，最長 200 字元。

## 決定

**三層身分**

| 層 | 是什麼 | ID 格式 | 例子 |
| --- | --- | --- | --- |
| 作品 work | 一個研究成果或一篇報導，不論版本 | `w:<短碼>` | `w:prompt-injection-survey-2024` |
| 版本 version | 作品在某個時點、某個管道的一個版本 | `v:<作品短碼>@<版本標記>` | `v:prompt-injection-survey-2024@arxiv-v2` |
| 檔案 file | 一份實際的檔案 | `sha256:<雜湊>` | 見檔案層 |

ID 只用 rag 允許的字元，所以可以直接當 `doc_id`。

**版本種類**：沿用 NISO Journal Article Versions 的用語，另外加上非期刊的種類：

- `preprint`（作者原稿、預印本，例如 arXiv v1、v2）
- `conference`（研討會論文集版）
- `accepted`（接受稿）
- `published`（正式發表版，Version of Record）
- `corrected`（更正版）
- `web-capture`（網頁擷取，見 [web-capture-provenance](web-capture-provenance.md)）
- `other`

**識別碼**：每個版本記下它所有已知的識別碼，包括 DOI、arXiv ID（含版本號）、ISBN、URL，以及 OpenAlex work ID。OpenAlex 的 `locations` 會標出 submitted、accepted、published 三種版本，可以拿來自動分版本。Crossref 的 relation（例如 `is-preprint-of`）用來把預印本連到正式版。

**認定同一作品的規則**，依序：

1. 識別碼相同（同一個 DOI、同一個 arXiv ID 不含版本號、同一個 OpenAlex work）就是同一作品。
2. 有 Crossref 或 OpenAlex 的版本關係，就是同一作品。
3. 只有標題相似時，不自動合併，而是列為「可能重複」，等人決定。

**作品之間的關係**：`erratum-of`（勘誤）、`retraction-of`（撤稿）、`comment-on`（評論）、`reply-to`（回應）、`supersedes`（取代）。在城邦圖上，這些附屬文件掛在原作品旁邊。

**引用**：筆記引用時寫到版本層，例如 `[@v:...@published, p.12]`，頁碼才有意義。如果只寫到作品層，代表不指定版本。

**引用的頁碼**：`p.N` 是那個版本 PDF 的頁序，從 1 開始，和 `extract` 產生的 `page-0001.txt` 一一對應。期刊和會議論集的印刷頁碼常從別的數字開始，也可能用羅馬數字，但引用一律寫頁序。需要讓讀者對照紙本時，可以在內文另外寫「印刷頁 233」，`check` 不檢查這一段。版本上不記錄頁碼偏移。這和現有的做法相同，已寫好的筆記不用改。（2026-12-08 決定，#40，來自 #6 的走查。）

ownership 與驗證：索引層的維護者負責。`check` 驗證 ID 格式、識別碼不重複、每個關係都指得到對象。

## Unresolved

- 判斷同一作品的規則 2（Crossref 的版本關係）還沒實作；目前用識別碼和 OpenAlex 判斷（2026-12-10 檢查）。

## 評估過的替代方案

- 只用 DOI 當 ID：預印本、研討會版、網頁沒有 DOI，或有不同的 DOI。
- 完整的 FRBR 四層（work、expression、manifestation、item）：對研究文件來說太細，三層就夠用。
- 引用寫印刷頁碼，版本上記偏移：讀者對照紙本比較方便，但每個版本都要有人填偏移，羅馬數字、插頁、跨冊也換算不了；`check` 也只能對頁序驗證。
- 標題相似就自動合併：同名不同作的情況很常見，合錯了很難拆開。

## 重新評估條件

- 如果 rag 的 `doc_id` 規則改了，就重新檢查 ID 格式。
- 如果需要逐段引用（不只到頁），在版本層加上段落錨點。
- 如果常常要引用印刷頁碼（例如法規或書籍），再考慮在版本上記頁碼偏移，讓 `check` 換算。
