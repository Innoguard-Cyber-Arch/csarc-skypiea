# 用 config.toml 設定工作區、儲存與 repo

- **狀態：**Accepted
- **日期：**2026-12-07
- **來源 Issue：**[Issue #1](https://github.com/Innoguard-Cyber-Arch/csarc-skypiea/issues/1)
- **實作 PR：**[PR #2](https://github.com/Innoguard-Cyber-Arch/csarc-skypiea/pull/2)

## 問題與限制

- 筆記可以指定放在不同的 repo；原檔可以放本機，也可以放雲端。這些都寫在 `config.toml`（2026-12-07 確認）。
- repo 內不得有、也不得依賴本機絕對路徑。
- secret 不能寫進設定檔。

## 決定

1. **設定檔放在 repo 外面**，預設路徑是 `~/.config/csarc-skypiea/config.toml`，可以用環境變數換掉。本機路徑只會出現在這個檔案裡。
2. **格式是 TOML**（標準庫的 `tomllib` 就能讀），並有 JSON Schema 做驗證。
3. **主要的區段：**

```toml
default_workspace = "solo"

[workspaces.solo]
classification = ["public", "personal", "private", "secret"]
notes = ["git@github.com:<owner>/<notes-repo>.git"]
stores = ["solo-local", "solo-s3"]
rag = { collections = ["solo-notes", "solo-sources"], max_level = "personal" }

[workspaces.team]
classification = ["<依擁有者組織的政策>"]
notes = ["git@github.com:<team-org>/<notes-repo>.git"]
stores = ["team-s3"]

[stores.solo-local]
kind = "local"
path = "~/Library/Research/blobs"
max_level = "secret"
primary = true

[stores.solo-s3]
kind = "s3"
endpoint = "https://<account>.r2.cloudflarestorage.com"
bucket = "<bucket>"
credentials = "keychain:<item-name>"
max_level = "personal"

[policy.solo.allow]
read_manifest_from = []
send_manifest_to = ["team"]
send_tlp = ["TLP:CLEAR", "TLP:GREEN"]
```

4. **secret 只用參照**，例如 `keychain:<名稱>`、`env:<變數名>`，不寫值本身。
5. **讀設定時就驗證**：store 存在、等級在工作區的清單裡、政策引用的工作區存在。錯誤一次全部列出，並指出位置。
6. **團隊工作區和自己的工作區可以在不同機器上**：每台機器只設定它被允許打開的工作區。
7. **依分級選 store**（Issue #216，2026-12-30）：新檔案寫到每一個 `primary = true` 且 `max_level` 不低於該檔分級的 store；只有沒有任何 store 接受時才拒絕，訊息列出每個主要 store 的上限。使用者不用為了分級調整 `primary` 與 `max_level`；不更動任何 store 的 `max_level`。接受該分級的 store 打不開時，整個寫入失敗並指出是哪個 store。威脅模型見 [route-by-level](../threat-models/route-by-level.md)。
8. **非主要 store 保留，維持唯讀**：沒有 `primary = true` 的 store 只用來讀取（依 `stores` 清單順序找檔案），寫入和補齊都不寫到它。不新增「只補齊」的設定值：補齊要把檔案寫進 store，與「非主要不寫入」互相矛盾，而且多一個旗標就多一種要使用者判斷的組合。設定檔格式不變，舊設定照用。
9. **登入後服務的設定放在 `[service]`**（Issue #224，2026-12-30）：

```toml
[service]
listen = "127.0.0.1"          # 預設；只有回環位址不需要旗標
port = 8080
hosts = ["notes.example.com"]  # 只回應這些 Host 值；沒設就只回應回環名稱加監聽的 port
identity = "trusted-headers"   # 身分來自同機閘道的標頭；只收回環連線
roster = "~/path/to/roster.toml"        # 角色與每個角色的等級上限（Issue #225；可信標頭模式不用使用者表）
audit_log = "~/path/to/audit.jsonl"     # 稽核鏈的附加專用檔案（Issue #231）
content_branch = "main"                 # 內容更新只追這個分支（Issue #234）
content_interval = 300                  # 秒；沒設就不自動更新

[service.limits]                        # 頻率與每日上限（Issue #237）
original_daily = 100                    # 每位使用者 24 小時內最多取得幾份原文
```

   - 沒有 `identity = "trusted-headers"`，或綁的不是回環位址，`serve` 就不啟動，並說明缺什麼；這個模式下 `--allow-non-loopback` 無效。
   - `listen` 只能是回環位址；`0.0.0.0`、`::` 與空字串一律拒絕。身分標頭沒有金鑰；store 的金鑰仍只用參照（決定 4）。
   - `roster` 是名冊檔的絕對路徑（或 `~` 開頭）。名冊檔放使用者、角色與每個角色在各工作區的等級上限，不放任何金鑰；沒有設定時，沒有使用者看得到任何東西。名冊每次請求都核對，同一次讀取最多用 60 秒，讀不到就拒絕。規則與格式見 README 的〈誰看得到什麼〉。
   - `audit_log` 是稽核鏈檔案的絕對路徑（或 `~` 開頭），內容是雜湊鏈的紀錄，不放任何金鑰或連結；沒有設定時，服務不提供任何原文。格式、檢查與錨點見 README 的〈稽核鏈〉。
   - `content_branch`（預設 `main`）與 `content_interval`（60 到 86400 秒，沒設就不自動更新）管內容更新：`serve` 在設了間隔時於背景快轉服務掛載的工作區資料夾，`service-content update` 手動更新一次。分支名稱只接受英數與 `.`、`_`、`-`、`/`。做法與限制見 README 的〈內容更新〉。
   - `[service.limits]` 放七個上限，名稱與範圍見 README 的〈頻率與每日上限〉：`user_per_minute`、`global_per_minute`、`user_concurrent`、`global_concurrent`、`max_bytes`、`stream_seconds`、`original_daily`。都是整數、有上下界；使用者上限不得高於全域上限；不認得的名稱被拒絕。沒設定的項目用保守的預設值，數字之後依真實用量調整。指令 `service-limits show` 印出生效的上限與每位使用者最近 24 小時的原文取得數。
   - 威脅模型見 [hosted-service](../threat-models/hosted-service.md)（T1、T3、T4、T5、T7、T10、T12、T13、T14）。

ownership 與驗證：本套件的維護者負責。設定的 JSON Schema 放在 repo 裡，測試用範例設定（不含真實路徑和 secret）。

## Unresolved

- 決定 2 的 JSON Schema 還沒發布；目前設定由 `config.py` 驗證，錯誤一次全部列出（2026-12-10 檢查）。

## 評估過的替代方案

- 把設定放在筆記 repo 裡：會帶進本機路徑，而且不同工作區共用同一份設定，界線就模糊了。
- YAML：沒有標準庫可以讀；YAML 的隱式型別轉換也容易出錯。
- 只用環境變數：工作區、store 有好幾層結構，用環境變數表達不清楚。

## 重新評估條件

- 如果要支援團隊共用的設定（例如團隊每個人都一樣），再加一個可以放進 repo、不含路徑的「工作區定義」檔，本機設定只補上路徑和 secret。
