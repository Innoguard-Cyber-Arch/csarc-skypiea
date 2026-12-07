# metadata 來源、格式與相依套件

- **狀態：**Proposed
- **日期：**2026-12-07
- **來源 Issue：**[Issue #1](https://github.com/Innoguard-Cyber-Arch/csarc-skypiea/issues/1)
- **實作 PR：**[PR #2](https://github.com/Innoguard-Cyber-Arch/csarc-skypiea/pull/2)

## 問題與限制

- 要能批次收集大量文件：使用者給一串 URL 或 DOI、給題目讓 agent 搜尋、或人把 PDF 丟進資料夾（2026-12-07 確認）。
- 不直接引用 bibliopolis-open；底層由我們決定。
- 選型標準依序是：活躍維護、授權寬鬆、單台機器能跑。
- 對外部 API 請求時，不送出個人資料；有些 API 要求附 email，就用通用的聯絡地址。

## 決定

**語言**：Python 3.11 以上。核心（索引、check、交換、設定）盡量只用標準庫，跟 bibliopolis 一樣，安裝不卡相依套件。網路、PDF、S3 等功能放在選配的 extra 裡。

**metadata 來源**，依序：

| 來源 | 用途 | 備註 |
| --- | --- | --- |
| OpenAlex | 書目、四層主題分類、版本位置（submitted、accepted、published） | 開放資料，免費 API |
| Crossref | DOI 書目、版本關係（例如 `is-preprint-of`） | 免費 API |
| arXiv API | 預印本，含 v1、v2 等版本 | 免費 |
| Unpaywall | 找開放取用的 PDF 位置 | 要附聯絡 email，用通用地址 |

**交換格式**：匯出 CSL-JSON 和 BibTeX，給 Zotero、LaTeX、Word 引用工具用；匯入 Zotero 匯出的 CSL-JSON。

**PDF 轉文字**：沿用 rag 服務已經在用的 Docling（MIT）；需要擷取參考文獻結構時，選配 GROBID（Apache-2.0）。

**參考但不依賴**：

| 專案 | 參考什麼 |
| --- | --- |
| bibliopolis-open（MIT） | 城邦概念、輸入格式、決定性輸出、一次列出所有錯誤 |
| corpus-capture（MIT） | 瀏覽器擷取的公開接收協定、出版社 profile |
| journal-toc-bundler（MIT） | 依期刊目錄批次收集、Crossref 補資料 |
| papis | 每份文件一個資料夾的慣例、多 library 的設定 |
| Zotero | 匯入來源、瀏覽器擷取的使用體驗 |

**授權**：本套件直接依賴的套件，只用 MIT、BSD、Apache-2.0 這類寬鬆授權。GPL、AGPL 的專案（例如 Zotero、papis，以實際授權為準）只當參考或外部工具，不 import 也不 vendor。每個依賴的授權在加入時再查核一次。

ownership 與驗證：本套件的維護者負責。CI 檢查依賴的授權清單；對外部 API 的測試一律用錄好的回應，不連網。

## 評估過的替代方案

- 只用 Google Scholar：沒有正式 API，爬取違反使用條款。
- Semantic Scholar：也很好用，但 API 有速率限制和金鑰申請；先用 OpenAlex，需要時再加。
- 核心全用第三方框架：相依多，安裝容易卡住，也跟「單台機器能跑、可閉源販售」的標準衝突。

## 重新評估條件

- OpenAlex 如果改收費或改授權，換成 Crossref 加 Semantic Scholar。
- 如果決定公開核心（像 bibliopolis 那樣），重新檢查依賴的授權是否相容。
