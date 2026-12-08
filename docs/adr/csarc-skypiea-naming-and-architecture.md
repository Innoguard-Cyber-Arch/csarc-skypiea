# 研究筆記協作的工具層命名為 csarc-skypiea

- **狀態：**Proposed
- **日期：**2026-12-07
- **來源 Issue：**[Issue #1](https://github.com/Innoguard-Cyber-Arch/csarc-skypiea/issues/1)
- **實作 PR：**[PR #2](https://github.com/Innoguard-Cyber-Arch/csarc-skypiea/pull/2)

## 問題與限制

研究筆記協作 POC 要替工具層取一個正式名稱。工具層是開源、只放程式的 repo，每位成員都用 `pip install` 安裝同一版。

這套系統用一個比喻來說明：蒐集來的文件像散落在大地上的城邦，整理成特定主題的研究以後，就是一座座空島。名稱要能帶出這個意象。

已確認的限制：

- PyPI 套件名稱和 GitHub repo 名稱都還沒被別人使用。
- 拼法要讓團隊成員看一眼就記得、搜得到。
- 工具層會公開發佈，所以要注意商標風險。
- 跟組織其他 repo 一樣，用 `csarc-` 當前綴。

### 架構

![研究筆記協作架構：工作區、repo 與 store 的分工](../assets/architecture-workspaces-and-repos.png)

圖中的分工：

- **工作區 A（團隊，多人共同編輯）：**大家用同一個內容 repo 和同一個 bucket，在各自電腦上操作。
  - **② 團隊內容 repo**：org private，用 PR 合併。資料夾有 `sources/`（來源卡，用來索引原始資料）、`notes/` 和 `projects/`（筆記），以及 `exchange/` 和 `audit/`（交換資料）。
  - **③ R2 bucket**：不是 repo。`blobs/` 放 PDF 和快照（以 sha256 定址），`derived/` 放抽出的全文。成員可以同步到本機快取，也可以直接讀，不下載。
- **成員電腦：**每台都用 pip 安裝同一版的 ① 工具。`config` 列出自己加入的工作區。本機有快取、DuckDB 和城邦圖。
- **工作區 B（成員 A 自己的）：**只有成員 A 看得到，不放進 org。
  - 內容 repo 的結構跟 ② 一樣，但用 A 自己的帳號，立場可以不同。
  - PDF 和快照存在本機或 NAS，跟工作區 A 重疊的部分也各存一份。
  - 跟工作區 A 只交換清單，兩邊的 `audit/` 各自留紀錄。
- **④ rag repo（獨立服務）：**定時拉 ② 和 ③，由基礎設施 repo 部署。
- **查詢介面（現有服務，例如聊天介面、MCP）：**負責查詢，回答時引用回來源卡。

每一層的程式和資料放在哪裡：

| 放在哪裡 | 檔案層 | 筆記層 | 索引層 | 交換層 | 呈現層 |
|---|---|---|---|---|---|
| ① 工具 repo（開源，只放程式） | store 介面 | 格式、schema | check、去重 | 產生清單、驗鏈 | 城邦圖、搜尋 |
| ② 內容 repo（每個工作區一個） | 只存雜湊 | 筆記、專案 | 來源卡、分級 | 清單、稽核紀錄 | — |
| ③ store（R2、本機、NAS） | PDF、快照、全文 | — | — | — | — |
| 本機（不進任何 repo） | 快取 | git clone | — | — | DuckDB、版面 JSON |

`config.toml` 放在本機。DuckDB 索引和城邦圖都是衍生資料，可以重建，不放進 repo。

## 決定

工具層，也就是 ① 工具 repo，命名為 **csarc-skypiea**：

| 用途 | 名稱 |
|---|---|
| GitHub repo | `csarc-skypiea` |
| PyPI 套件 | `csarc-skypiea` |
| Python import | `csarc_skypiea` |

2026-12-07 查過：PyPI 上沒有 `csarc-skypiea`（API 回 404），GitHub 搜尋也沒有同名 repo。

理由：

- Skypiea 是《海賊王》空島篇的島名，團隊成員熟悉，一看就連到「空島」。
- 前面加 `csarc-`，跟組織其他 repo 一致，也比單獨用 Skypiea 更不容易被誤認成跟原作有關。

範圍：

- `csarc-skypiea` 只用在 ① 工具 repo。
- ② 團隊內容 repo 叫 `csarc-skypiea-notes`（2026-12-07 確認）。後綴用 `-notes`，不用 `-content`，因為 `-content` 太長。其他工作區的內容 repo 由各自的擁有者取名，建議也用 `-notes` 後綴。
- ④ rag repo 是團隊內部的另一個 repo，名稱和設計不在本 ADR 範圍。

repo 骨架：

- ① `csarc-skypiea` 一開始就套組織的 repo 公版，取得共用的 CI、ADR 格式與發版流程。授權照 [scope-and-layers](scope-and-layers.md) 換成 Apache-2.0。
- ② `csarc-skypiea-notes` 不套公版。它只放內容，結構由 ① 的 schema 定義；PR 上的檢查只跑 ① 的 `check`，不需要公版的程式碼工具鏈。

工具內部的模組照功能命名，不另外套用典故名稱。

README 開頭放這段引言（改寫自 Jowett 譯本，段落順序有調整）：

> There are men dwelling on islands which the air flows round, near the mainland. In sight, in hearing, and in wisdom they surpass us as far as air surpasses water in purity, and they see the sun, the moon, and the stars as they truly are. There the stones are pure, not corroded like ours; our emeralds and jaspers are but fragments of them.
>
> — adapted from Plato, *Phaedo* 110d–111c (after Jowett)

中文：

> 有些人住在空氣環繞的島上，島就在大陸旁邊。他們在視覺、聽覺和智慧上都勝過我們，差距就像空氣比水純淨。他們看見的日、月、星辰，是它們本來的樣子。那裡的石頭是純淨的，不像我們的石頭被侵蝕。我們的祖母綠和碧玉，不過是它們的碎片。

Ownership 與驗證：

- 名稱由維護者決定，本 repo 的維護者負責維護這份紀錄。
- 建立 repo、發佈到 PyPI 之前，再查一次兩邊的名稱還沒被用掉。
- 第一次公開發佈之前，到台灣智慧財產局、J-PlatPat、USPTO、WIPO Global Brand Database 查 "Skypiea"，把結果補進這份紀錄。

## 典故出處（已核對原文）

- 柏拉圖《斐多篇》110d–111c，希臘文用 Burnet 校勘本（Oxford 1903），取自 Perseus Digital Library。空島那句是 111a：*τοὺς δ᾽ ἐν νήσοις ἃς περιρρεῖν τὸν ἀέρα πρὸς τῇ ἠπείρῳ οὔσας*。
- Jowett 英譯本（1892），取自 Project Gutenberg #1658。
- 琉善《真實的故事》第 1 卷：*γῆν τινα μεγάλην ἐν τῷ ἀέρι καθάπερ νῆσον*（「空中有一大片陸地，像一座島」）。這是古希臘文獻中最直接的「空中之島」寫法。
- Skypiea 是尾田榮一郎《海賊王》自創的名稱，官方英文版把「空島」譯成 Sky Island。

## 評估過的替代方案

| 方案 | 不採用的原因 |
|---|---|
| `perirrheo`／`perirrhein`（希臘文 περιρρέω，「環繞流動」，《斐多篇》111a） | 拉丁字母轉寫很少人用，辭典也多半用希臘字母建索引，搜不到。 |
| `ekphanes`（ἐκφανής，「清楚可見」，《斐多篇》111a） | PyPI 上還能用，但對團隊太冷門。留作改名時的 fallback。 |
| `meteora`（μετέωρα，「懸在空中的」） | PyPI 上的 `meteora` 已被使用。 |
| `aether`、`aither`、`aer`、`theama`、`nesoi` | PyPI 上都已被使用。 |
| 每個模組各取一個《斐多篇》名稱（lithoi、moria、nesoi 等） | 太複雜，已否決。 |
| ② 內容 repo 叫 `csarc-skypiea-content` | 後綴太長，改用 `-notes`。 |
| ② 內容 repo 也套 repo 公版 | 公版是給程式 repo 用的，內容 repo 用不到它的建置、測試與發版流程，反而多一套要維護的設定。 |
| 不加前綴，只叫 `skypiea` | 跟《海賊王》的連結太直接。加 `csarc-` 前綴可以區分，也符合組織的命名慣例。 |

## 重新評估條件

- **商標：**2026-12-07 快速搜尋時，沒找到 "Skypiea" 本身的商標註冊，但集英社在多個國家持有 ONE PIECE 商標。這次搜尋不完整。如果完整檢索查到相關類別的註冊，或權利人提出異議，就改名，fallback 是 `ekphanes`。
- **商業化：**工具如果要做成商業產品，先重新評估名稱。
- **名稱被搶先：**建 repo 或發佈前，PyPI 或 GitHub 的名稱如果已被別人使用，就改名。
