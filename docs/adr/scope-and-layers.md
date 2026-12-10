# 研究文件管理套件的定位與分層

- **狀態：**Accepted
- **日期：**2026-12-07
- **來源 Issue：**[Issue #1](https://github.com/Innoguard-Cyber-Arch/csarc-skypiea/issues/1)
- **實作 PR：**[PR #2](https://github.com/Innoguard-Cyber-Arch/csarc-skypiea/pull/2)

## 問題與限制

需要一個文件管理套件，用來收集、盤點、閱讀大量研究文件，並在筆記的基礎上寫不同的專案。確認的需求（2026-12-07）：

- 在不同身分、團隊之間切換：同一篇論文，可能在幾個身分底下各存一份；筆記也各有版本，重點甚至立場都不同。在工作區許可的範圍內，可以組合使用、分開使用，或互相交換文件清單，交換要留紀錄。
- 雲地協作：PDF 可以放本機，也可以放自架的雲端儲存，方便共用。筆記放在哪個 repo 由設定檔指定。
- 檔案和筆記分開管理：PDF 等原檔不進 git，筆記進 git。
- 文件索引要好：同名文件可能有好幾個版本（研討會版和期刊版不同）；網路新聞可能被偷偷修改，所以擷取要保存軌跡。
- 文件要分級。
- 保留 bibliopolis-open 的城邦視覺化概念，但不直接引用它，底層自己決定。
- 最終要能餵給 RAG。

限制：

- 一個工作區的內容，不能因為切換身分就跑進另一個工作區的 repo。本套件要讓這條規則容易遵守，而不是容易繞過。
- repo 內不得有、也不得依賴本機絕對路徑。

## 決定

本套件分成五層，每層只做一件事：

| 層 | 做什麼 | ADR |
| --- | --- | --- |
| 檔案層 | 原檔、擷取快照、抽出的全文；以內容雜湊定址，可放本機或 S3 相容儲存 | [file-and-note-dual-track-storage](file-and-note-dual-track-storage.md)、[web-capture-provenance](web-capture-provenance.md) |
| 筆記層 | 來源卡、筆記、專案；放在 git repo，用 PR 合併，`check` 通過即合併 | 同上 |
| 索引層 | 作品、版本、檔案的身分與關係；分級；工作區 | [document-identity-and-versions](document-identity-and-versions.md)、[classification-levels](classification-levels.md)、[workspaces](workspaces.md) |
| 交換層 | 跨工作區交換文件清單與稽核紀錄 | [cross-workspace-exchange-and-audit](cross-workspace-exchange-and-audit.md) |
| 呈現層 | 城邦視覺化、本機 GUI、RAG 匯出 | [city-state-visualization](city-state-visualization.md)、[research-islands-and-local-gui](research-islands-and-local-gui.md)、[rag-interface](rag-interface.md) |

**repo 邊界**（2026-12-07）：每一層的程式和資料分開放。

| 放在哪裡 | 檔案層 | 筆記層 | 索引層 | 交換層 | 呈現層 |
| --- | --- | --- | --- | --- | --- |
| 工具 repo（開源，只放程式） | store 介面 | 格式、schema | check、去重 | 產生清單、驗證紀錄鏈 | 城邦圖、搜尋 |
| 內容 repo（每個工作區一個） | 只存雜湊 | `notes/`、`projects/`、`islands/` | `sources/` 來源卡、分級 | `exchange/` 清單、`audit/` 紀錄 | 無 |
| store（R2、本機、NAS，不是 repo） | `blobs/` PDF 與快照、`derived/` 全文 | 無 | 無 | 無 | 無 |
| 本機（不進任何 repo） | 快取 | git clone | 無 | 無 | DuckDB 索引、城邦圖（衍生，可重建） |

- `config.toml` 放本機，不進任何 repo。
- 所有工作區的內容 repo 結構都一樣，由工具 repo 的 schema 定義；`check` 在每個內容 repo 的 PR 上執行。
- 交換時，兩個工作區的 `audit/` 各留一份紀錄。
- rag 服務是另一個 repo，不屬於工具 repo（見 [rag-interface](rag-interface.md)）。

和 bibliopolis-open 的關係：只沿用概念，在文件裡註明出處（MIT，copper0722）。不 import、不 vendor、不複製程式碼。2026-12-09 起也不用它的資料格式，不提供匯出成它的 `library.json`；程式、格式、引擎和美術全部自己做，界線見 [research-islands-and-local-gui](research-islands-and-local-gui.md) 決定 4。

ownership：本套件的維護者負責這些 ADR；之後每次改分層，都要更新本 ADR。

## repo 歸屬（2026-12-07）

- 本套件放在 org `Innoguard-Cyber-Arch`，以開源釋出。
- 名稱是 `csarc-skypiea`，見 [csarc-skypiea-naming-and-architecture](csarc-skypiea-naming-and-architecture.md)。本系列 ADR 內文的「本套件」都指它。
- 授權用 Apache-2.0（2026-12-07）：外部貢獻有明確的專利授權與專利報復條款，也明寫不授權商標。相依套件（DuckDB、Docling 為 MIT，Haystack、Qdrant 為 Apache-2.0）都相容。
- 團隊工作區的筆記 repo 是 org 裡的 private repo；PDF 放 R2。
- 團隊以外的工作區，筆記 repo 和檔案不放進 org，由各自的擁有者保管；本套件只透過 `config.toml` 指到它們。
- 因為要開源，repo 內不能有任何內部資訊：主機名稱、路徑、內部代號、客戶資料、Issue 編號以外的內部連結。push 前要先過一道檢查（做法類似 bibliopolis 的 scrub gate）。

## Unresolved

- 交換層和兩邊 `audit/` 的紀錄還沒實作，見 [cross-workspace-exchange-and-audit](cross-workspace-exchange-and-audit.md)（2026-12-10 檢查）。

## 評估過的替代方案

- 直接用 bibliopolis-open 當引擎：它只做視覺化，不管檔案、版本、工作區、分級；而且還在早期、只有一位作者。也決定不直接引用它。
- 用 Zotero 當核心：PDF、metadata、瀏覽器擷取都很成熟，但它的工作區與分級模型不符合「每個身分各自的筆記與立場」，同步也綁在 Zotero 的服務或 WebDAV 上。之後可以當匯入來源。
- 用 papis 當核心：它是 CLI，每份文件一個資料夾加一個 YAML，對 git 很友善，也支援多個 library；但檔案和筆記放在同一個資料夾，和雙軌儲存衝突。可參考它的資料夾慣例。
- 全部做成網頁服務：POC 階段太重；先做 CLI 和檔案格式，服務之後再包。

## 重新評估條件

- 如果開源後有某一層不適合公開，就拆成另一個套件，並更新本 ADR。
- 如果 Zotero 或 papis 之後支援工作區與分級，重新比較。
