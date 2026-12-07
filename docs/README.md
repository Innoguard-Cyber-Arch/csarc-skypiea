# 文件地圖

csarc-skypiea 目前只有設計文件。所有 ADR 的狀態都是 `Proposed`，「來源 Issue」和「實作 PR」之後補上。

## Decision records

| ADR | 決定什麼 |
| --- | --- |
| [csarc-skypiea-naming-and-architecture](adr/csarc-skypiea-naming-and-architecture.md) | 工具層命名為 csarc-skypiea、內容 repo 命名為 csarc-skypiea-notes，以及整體架構與 repo 骨架 |
| [scope-and-layers](adr/scope-and-layers.md) | 定位、五層分工、repo 邊界、授權（Apache-2.0），以及和 bibliopolis 的關係 |
| [city-state-visualization](adr/city-state-visualization.md) | 保留城邦概念，視覺化引擎自己做 |
| [file-and-note-dual-track-storage](adr/file-and-note-dual-track-storage.md) | 檔案和筆記分開管理，雲地都能放；團隊共同編輯；R2 容量與價格 |
| [workspaces](adr/workspaces.md) | 工作區：不同身分、團隊之間的切換與組合 |
| [document-identity-and-versions](adr/document-identity-and-versions.md) | 作品、版本、檔案三層身分 |
| [web-capture-provenance](adr/web-capture-provenance.md) | 網頁與新聞擷取的保存軌跡 |
| [classification-levels](adr/classification-levels.md) | 文件分級與分享標記 |
| [cross-workspace-exchange-and-audit](adr/cross-workspace-exchange-and-audit.md) | 跨工作區交換文件清單，並留紀錄 |
| [config-toml](adr/config-toml.md) | `config.toml` 設定工作區、儲存與 repo |
| [upstream-sources-and-dependencies](adr/upstream-sources-and-dependencies.md) | metadata 來源、格式、相依套件 |
| [rag-interface](adr/rag-interface.md) | 怎麼接 RAG（rag 服務不包進本套件），本機搜尋用 DuckDB |

## 待決定（各 ADR 的 Unresolved 彙整）

已決定：名稱 `csarc-skypiea`、授權 Apache-2.0、rag 不包進套件、放在 `Innoguard-Cyber-Arch` 開源、團隊以外的工作區不把筆記和檔案放進 org、本機搜尋用 DuckDB。② 團隊內容 repo 叫 `csarc-skypiea-notes`，不套 repo 公版；① 套公版。

還沒決定：

1. 團隊工作區的正式分級名稱：照擁有者組織的資料分級政策，不自己發明。
2. 團隊工作區能開放哪些項目給其他工作區：預設不行。開放哪些、誰批准，由各擁有者決定。
3. 網頁擷取要不要送外部存證（例如 Wayback Machine）：送出就公開了。
4. 團隊的 rag 服務搬到獨立 repo 的時程。

## 其他文件

| 文件 | 內容 |
| --- | --- |
| [bibliopolis-open-review](bibliopolis-open-review.md) | bibliopolis-open 的選型研究，以及可以借用和要小心的地方 |
| [architecture-workspaces-and-repos.png](assets/architecture-workspaces-and-repos.png) | 架構圖（`.svg` 是同一張圖的原始檔，改圖時改 SVG 再匯出 PNG） |
