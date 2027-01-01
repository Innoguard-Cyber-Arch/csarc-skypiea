# 文件地圖

本專案用 **Durable Project Memory（持久化專案記憶）** 保存跨 session、跨 agent 與跨時間都要留下的專案知識。

| 問題 | Canonical source |
| --- | --- |
| 為什麼這樣選？ | `docs/adr/` 的 Architecture Decision Records（ADR） |
| 何時提案與交付？ | GitHub Issue、PR 與 commit |
| 現在必須做到什麼？ | `docs/specs/` 的 living Spec-Driven Development（SDD）契約 |
| 行為是否仍成立？ | Test-Driven Development（TDD）、Behavior-Driven Development（BDD）、CI 與 release evidence |
| Agent 如何開始？ | `AGENTS.md` 與本頁 |

功能已發布的 ADR 是 `Accepted`，還有缺口的在本文用 `Unresolved` 標出；還沒實作的 [cross-workspace-exchange-and-audit](adr/cross-workspace-exchange-and-audit.md) 和 [web-capture-provenance](adr/web-capture-provenance.md) 仍是 `Proposed`（2026-12-10 檢查）。最早的一批以 Issue #1 和 PR #2 收進本 repo，之後的各自記在 ADR 開頭。

從舊版公版更新的專案可能仍有 project-owned `docs/decisions/`；搜尋時一併讀取，新紀錄寫入 `docs/adr/`，不自動搬移或覆寫既有內容。

## Decision records

| ADR | 決定什麼 |
| --- | --- |
| [csarc-skypiea-naming-and-architecture](adr/csarc-skypiea-naming-and-architecture.md) | 工具層命名為 csarc-skypiea、內容 repo 命名為 csarc-skypiea-notes，以及整體架構與 repo 骨架 |
| [scope-and-layers](adr/scope-and-layers.md) | 定位、五層分工、repo 邊界、授權（Apache-2.0），以及和 bibliopolis 的關係 |
| [city-state-visualization](adr/city-state-visualization.md) | 保留城邦概念，視覺化引擎自己做 |
| [file-and-note-dual-track-storage](adr/file-and-note-dual-track-storage.md) | 檔案和筆記分開管理，雲地都能放；團隊共同編輯；R2 容量與價格；Range 與短效連結實測（MinIO） |
| [workspaces](adr/workspaces.md) | 工作區：不同身分、團隊之間的切換與組合 |
| [document-identity-and-versions](adr/document-identity-and-versions.md) | 作品、版本、檔案三層身分；引用的頁碼用 PDF 頁序 |
| [web-capture-provenance](adr/web-capture-provenance.md) | 網頁與新聞擷取的保存軌跡 |
| [classification-levels](adr/classification-levels.md) | 文件分級與分享標記 |
| [cross-workspace-exchange-and-audit](adr/cross-workspace-exchange-and-audit.md) | 跨工作區交換文件清單，並留紀錄 |
| [config-toml](adr/config-toml.md) | `config.toml` 設定工作區、儲存與 repo |
| [upstream-sources-and-dependencies](adr/upstream-sources-and-dependencies.md) | metadata 來源、格式、相依套件 |
| [rag-interface](adr/rag-interface.md) | 怎麼接 RAG（rag 服務不包進本套件），本機搜尋用 DuckDB |
| [research-islands-and-local-gui](adr/research-islands-and-local-gui.md) | 每個研究主題是工作區裡的一座島，有生命週期；市政廳、房子、街區對應到哪些資料；GUI 是本機網頁，用 Three.js 畫 3D 的島和群島，呼叫和 CLI 同一個 library 層；文獻城邦只參考概念 |
| [research-islands-as-reports](adr/research-islands-as-reports.md) | 島是由某個時間點的證據與立場建成的研究報告；大地與天空兩層；個人與團體各自保管、一個介面互相引用；本機搜尋與聯合搜尋的品質（Proposed） |
| [hosted-service-and-public-demo](adr/hosted-service-and-public-demo.md) | 部署成服務：靜態匯出的公開層 demo（2027-01-01 起要登入才能看）、登入後才看完整資料；來源版本的散布欄位（版權狀況，預設只給筆記）；本機與組織資料在使用者機器上混合；三個 Milestone 由低風險開始 |
| [publish-the-public-demo](adr/publish-the-public-demo.md) | 只含公開層的靜態 demo 放在登入之後：擁有者在自己的 Mac 匯出固定版本，手動套用到專用的靜態 Cloudflare Worker；發布前重跑邊界檢查、失敗不發布、可以撤回（Proposed） |

## 待決定（各 ADR 的 Unresolved 彙整）

已決定：名稱 `csarc-skypiea`、授權 Apache-2.0、rag 不包進套件、放在 `Innoguard-Cyber-Arch` 開源、團隊以外的工作區不把筆記和檔案放進 org、本機搜尋用 DuckDB、Python 3.14、來源卡用 YAML（PyYAML，核心唯一的必要依賴）、引用的頁碼用 PDF 頁序（#40）。團隊內容 repo 叫 `csarc-skypiea-notes`。

還沒決定：

1. 團隊工作區的正式分級名稱：照擁有者組織的資料分級政策，不自己發明。
2. 團隊工作區能開放哪些項目給其他工作區：預設不行。開放哪些、誰批准，由各擁有者決定。
3. 網頁擷取要不要送外部存證（例如 Wayback Machine）：送出就公開了。
4. 團隊的 rag 服務搬到獨立 repo 的時程。
5. 空島報告模型的未決問題（個人資料夾的舊版本保留、文獻資料庫範圍、重新命名模組範圍、主題樹細節）：見 [research-islands-as-reports](adr/research-islands-as-reports.md) 的 Unresolved。
6. 部署成服務的未決問題（公開 demo 的主機與發布流程已有 Proposed 設計，見 [publish-the-public-demo](adr/publish-the-public-demo.md)；身分閘道與角色對應、島是否公開的記法、引文長度界線、公開搜尋、資料更新方式、網頁版串本機）：見 [hosted-service-and-public-demo](adr/hosted-service-and-public-demo.md) 的 Unresolved。拆分與決定項（D1 到 D6）見 [hosted-service-plan](hosted-service-plan.md)。

## 其他入口

| 類型 | 路徑 |
| --- | --- |
| 架構圖 | `docs/assets/architecture-workspaces-and-repos.png`；`.svg` 是原始檔，改圖時改 SVG 再匯出 PNG |
| bibliopolis-open 選型研究 | `docs/bibliopolis-open-review.md` |
| 登入後唯讀服務的拆分、決定項與 Milestone 提案 | `docs/hosted-service-plan.md`；威脅模型在 `docs/threat-models/hosted-service.md` |
| 把登入後服務放到主機上：設定、祕密、日誌、定期工作與事後處置 | `docs/deployment/login-service.md` |
| 登入後服務上線前的端到端驗收清單與腳本 | `docs/deployment/acceptance.md`；`scripts/acceptance_check.py` |
| Delivery Milestone 格式 | `.csarc/docs/milestone-description.md` |
| 文件治理 | `.csarc/docs/documentation-policy.md` |

## 維護方式

1. 先讀相關 current spec，再搜尋 ADR、既有 `docs/decisions/` 與 open／closed Issues。
2. 在 work item 記錄已確認的限制、替代方案與舊決策 disposition。
3. 以 scoped PR 更新 current spec、ADR 與對外文件；不保存完整聊天逐字稿或未確認推論。

