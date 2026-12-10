# metadata 來源、格式與相依套件

- **狀態：**Accepted
- **日期：**2026-12-07
- **來源 Issue：**[Issue #1](https://github.com/Innoguard-Cyber-Arch/csarc-skypiea/issues/1)、[Issue #7](https://github.com/Innoguard-Cyber-Arch/csarc-skypiea/issues/7)
- **實作 PR：**[PR #2](https://github.com/Innoguard-Cyber-Arch/csarc-skypiea/pull/2)

## 問題與限制

- 要能批次收集大量文件：使用者給一串 URL 或 DOI、給題目讓 agent 搜尋、或人把 PDF 丟進資料夾（2026-12-07 確認）。
- 不直接引用 bibliopolis-open；底層由我們決定。
- 選型標準依序是：活躍維護、授權寬鬆、單台機器能跑。
- 對外部 API 請求時，不送出個人資料；有些 API 要求附 email，就用通用的聯絡地址。

## 決定

**語言**：Python 3.14，和 repo 公版的 `requires-python`、`.python-version` 一致（2026-12-07 確認）。使用者用 uv 安裝時會自動取得 3.14，不必先有系統 Python。核心（索引、check、交換、設定）只用標準庫，唯一的例外是 PyYAML。網路、PDF、S3 等功能放在選配的 extra 裡。

**來源卡格式**：YAML，用 PyYAML（MIT）讀寫，是核心唯一的必要依賴（2026-12-07 確認）。只用 `yaml.safe_load` 和 `yaml.safe_dump`，不用會建立任意物件的 loader。YAML 的隱式型別轉換（例如 `no` 變成 false、`1.10` 變成 1.1）由 `check` 依欄位型別驗證擋下；寫出時字串一律加引號。設定檔仍是 TOML（[config-toml](config-toml.md)）。PyYAML 在實作來源卡的 Issue（#4）才加進 `pyproject.toml`，不先加沒用到的依賴。

**metadata 來源**，依序：

| 來源 | 用途 | 備註 |
| --- | --- | --- |
| OpenAlex | 書目、四層主題分類、版本位置（submitted、accepted、published） | 開放資料，免費 API |
| Crossref | DOI 書目、版本關係（例如 `is-preprint-of`） | 免費 API |
| arXiv API | 預印本，含 v1、v2 等版本 | 免費 |
| Unpaywall | 找開放取用的 PDF 位置 | 要附聯絡 email，用通用地址 |

**交換格式**：匯出 CSL-JSON 和 BibTeX，給 Zotero、LaTeX、Word 引用工具用；匯入 Zotero 匯出的 CSL-JSON。

**GUI 前端**：Three.js（MIT），鎖定版本、vendored 進套件，記 sha256，執行時不連 CDN（見 [research-islands-and-local-gui](research-islands-and-local-gui.md)）。

**PDF 轉文字**：沿用 rag 服務已經在用的 Docling（MIT）；需要擷取參考文獻結構時，選配 GROBID（Apache-2.0）。

**參考但不依賴**：

| 專案 | 參考什麼 |
| --- | --- |
| bibliopolis-open（MIT） | 只參考城邦的概念、決定性輸出和一次列出所有錯誤的想法；2026-12-09 起不用它的輸入格式和任何程式（見 [research-islands-and-local-gui](research-islands-and-local-gui.md)） |
| corpus-capture（MIT） | 瀏覽器擷取的公開接收協定、出版社 profile |
| journal-toc-bundler（MIT） | 依期刊目錄批次收集、Crossref 補資料 |
| papis | 每份文件一個資料夾的慣例、多 library 的設定 |
| Zotero | 匯入來源、瀏覽器擷取的使用體驗 |

**授權**：本套件直接依賴的套件，只用 MIT、BSD、Apache-2.0 這類寬鬆授權。GPL、AGPL 的專案（例如 Zotero、papis，以實際授權為準）只當參考或外部工具，不 import 也不 vendor。每個依賴的授權在加入時再查核一次。

ownership 與驗證：本套件的維護者負責。CI 檢查依賴的授權清單；對外部 API 的測試一律用錄好的回應，不連網。

## Unresolved

- 已實作的 metadata 來源是 OpenAlex 和 arXiv；Crossref、Unpaywall、CSL-JSON 與 BibTeX 的匯入匯出，以及用 Docling 轉文字，還沒實作（2026-12-10 檢查）。

## 評估過的替代方案

- Python 3.11 下限：較舊的機器不用另裝 Python，但要偏離公版的 `requires-python`，CI 也要多跑一個版本；uv 可以直接裝 3.14，所以不採用。
- 來源卡改用 TOML：標準庫 `tomllib` 只能讀，寫回還是要加 tomli-w；巢狀清單和多行文字也比 YAML 難讀。
- 自己寫只支援子集合的 YAML parser：零依賴，但要自己維護 parser 和它的邊界情況。
- 只用 Google Scholar：沒有正式 API，爬取違反使用條款。
- Semantic Scholar：也很好用，但 API 有速率限制和金鑰申請；先用 OpenAlex，需要時再加。
- 核心全用第三方框架：相依多，安裝容易卡住，也跟「單台機器能跑、可閉源販售」的標準衝突。

## 重新評估條件

- PyYAML 停止維護，或來源卡需要保留註解和欄位順序（round-trip）時，改評估 ruamel.yaml（MIT）。
- 公版的 Python 下限改變時，跟著調整。
- OpenAlex 如果改收費或改授權，換成 Crossref 加 Semantic Scholar。
- 如果決定公開核心（像 bibliopolis 那樣），重新檢查依賴的授權是否相容。
