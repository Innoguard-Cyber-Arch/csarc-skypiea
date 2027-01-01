<!-- csarc:product-icon -->
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/product-icon-dark.svg">
  <img src="docs/assets/product-icon-light.svg" alt="csarc-skypiea" width="48" height="48">
</picture>
<!-- /csarc:product-icon -->

# csarc-skypiea

研究筆記協作的工具層：把蒐集來的文件（散落在大地上的城邦）整理成特定主題的研究（空島）。

> There are men dwelling on islands which the air flows round, near the mainland. In sight, in hearing, and in wisdom they surpass us as far as air surpasses water in purity, and they see the sun, the moon, and the stars as they truly are. There the stones are pure, not corroded like ours; our emeralds and jaspers are but fragments of them.
>
> — adapted from Plato, *Phaedo* 110d–111c (after Jowett)

授權：[Apache-2.0](LICENSE)。

## 快速開始（個人使用，兩步）

```bash
csarc-skypiea gui       # 第一次：沒有設定檔就先開設定畫面，回答兩個問題，然後直接進入畫面
```

沒有設定檔時，`csarc-skypiea gui` 會在瀏覽器開一個只有設定的頁面：問筆記資料夾和原檔（PDF）資料夾（預設值已填好），按「開始使用」就寫出設定，同一個頁面接著變成一般畫面，不用再複製網址。這個頁面和一般畫面用同一套保護（一次性 token、session cookie、`Host` 與 `Origin` 檢查），只在沒有設定檔時存在，不收任何憑證，也不會改既有的設定檔；兩個資料夾必須是完整路徑、在你的家目錄裡、彼此分開（原檔不放進筆記資料夾裡）；要放在家目錄以外，用下面的 `init`。想在終端機做同樣的事，用指令：

```bash
csarc-skypiea init      # 回答兩個問題：筆記放哪、原檔放哪（按 Enter 用預設值）
csarc-skypiea gui       # 開啟畫面
```

`init` 會問筆記資料夾和原檔（PDF）資料夾，建立它們，並在 `~/.config/csarc-skypiea/config.toml` 寫出設定：一個工作區 `me`、預設四級（`public`、`personal`、`private`、`secret`）、一個本機 store。要自己指定就給旗標：`csarc-skypiea init --notes <資料夾> --sources <資料夾>`（不在終端機時兩個旗標都必須給，不會卡住等輸入）。相對路徑會寫成完整路徑；兩個資料夾不可相同或互相包含。要換設定檔路徑：`csarc-skypiea --config <檔案> init`。設定檔已經存在時，`init` 不會改它，只告訴你它在哪。

之後把 PDF 放進原檔資料夾，開 GUI 的「文獻」畫面，就會列在「新檔案」，填標題和分級按「收錄」。要把原檔放在 Dropbox 之類的同步資料夾，`--sources` 就指到那裡；兩台電腦同步靠它，不需要任何線上儲存或金鑰。

下面的 S3 store（Cloudflare R2 等）、鑰匙圈和多個工作區，只有要跟別人線上共用檔案時才需要，是選配。

手動驗證清單（init，已用複本在終端機和瀏覽器驗過一次）：

1. 用暫時的 `--config` 跑 `csarc-skypiea --config <檔案> init --notes <a> --sources <b>`：印出設定檔路徑和下一步；兩個資料夾被建立；檔案裡沒有 `credentials`、`endpoint`、`bucket`。
2. 再跑一次同一個指令：拒絕，原檔不變。
3. 把一個 PDF 放進 `<b>`，用同一個 `CSARC_SKYPIEA_CONFIG` 跑 `csarc-skypiea gui`：「文獻」畫面列出它，分級選單有四級；「位置」畫面顯示兩個資料夾。
4. 在真的終端機不帶旗標跑 `init`：問兩個問題，Enter 用預設值。
5. 設定畫面：用 `CSARC_SKYPIEA_CONFIG=<不存在的檔案> csarc-skypiea gui --no-browser` 啟動，開印出的網址：看到兩個欄位（預設值已填）和設定檔會寫到的路徑；填相對路徑、家目錄以外的路徑、或兩個互相包含的資料夾，按鈕下方出現錯誤、什麼都沒寫；填兩個分開的完整路徑，按「開始使用」後同一個頁面變成一般畫面，「位置」畫面顯示這兩個資料夾，終端機最後一行是 `The GUI starts on the page that is open`（已用複本在瀏覽器驗過一次）。

## 設定與使用

程式還在開發，目前可以讀設定、查看工作區，以及操作本機 store。

設定檔放在 repo 外，預設是 `~/.config/csarc-skypiea/config.toml`；用環境變數 `CSARC_SKYPIEA_CONFIG` 或 `--config` 可以換路徑。格式見 [config-toml](docs/adr/config-toml.md)，範例見 [tests/fixtures/config.toml](tests/fixtures/config.toml)。設定有錯時，一次列出全部錯誤和位置：一般錯誤標 TOML 鍵路徑，語法錯誤標行號和欄號。

```bash
csarc-skypiea workspace
csarc-skypiea --workspace team workspace
csarc-skypiea store put paper.pdf --level personal
csarc-skypiea store verify sha256:<hex>
```

- 每個指令輸出的第一行都是 `workspace: <名稱>`，加 `--json` 時例外（見 [JSON 輸出](#json-輸出)）。沒給 `--workspace` 時用 `default_workspace`。
- 本機 store 把檔案放在 `<path>/blobs/sha256/<前兩碼>/<雜湊>`，寫入後設為唯讀、不再修改；雜湊不符就拒絕寫入。
- 衍生檔放在 `<path>/derived/<來源雜湊>/<種類>/`，`provenance.json` 記錄產生的工具和版本。
- 等級超過 store `max_level` 的檔案不寫入；沒標等級的檔案當成工作區的最高等級。
- `store put` 只寫到 `primary = true` 且 `max_level` 不低於該檔分級的 store（見下方「多個 store 與本機快取」）。

### 掛載多個工作區

工作區可以用 `path` 指向本機資料夾（不要求是 git repo，個人資料夾也可以）；指令讀筆記時用這個資料夾，除非另外給 `--notes`。`default_workspaces` 列出一組預設一起掛載的工作區；它和 `default_workspace` 不能同時設定，同時設定是設定錯誤，不猜。只用 `default_workspace` 的舊設定行為不變。

```toml
default_workspaces = ["me", "team"]

[workspaces.me]
classification = ["public", "private"]
path = "~/research"

[workspaces.team]
classification = ["public", "internal"]
path = "~/work/team-notes"
```

```bash
csarc-skypiea island list                                    # 掛載 default_workspaces
csarc-skypiea --workspace me --workspace team island list    # 重複的 --workspace
csarc-skypiea --workspace me island list                     # 只掛載一個
```

- 掛載多個工作區時，第一行是 `workspaces: me, team`，`island list` 與 `check` 的每一行輸出都以 `[<工作區>] ` 開頭，標明來自哪個工作區。加 `--json` 時輸出一份 JSON：`{"schema": 1, "workspaces": [...]}`，每個工作區一份文件，各有自己的 `workspace`。只掛載一個工作區時，輸出與以前位元組相同。
- 掛載多個工作區時，每個工作區都要有 `path`，也不能用 `--notes`。
- 掛載多個工作區時，寫入類指令一定要用 `--target <工作區>` 指定寫到哪一個，沒有指定就拒絕執行並說明原因，不猜，也沒有「寫到全部」。寫入類指令是：`store put`、`store mirror`、`intake`、`fetch`、`mark-manual`、`source distribution --set`、`scan`、`extract`、`rag-manifest`，以及 `island` 的 `new`、`add`、`review`、`conclude`、`archive`、`reopen`、`revise`、`claim add|set|retract`、`build-on`、`cite`。
- `--target` 必須是已掛載的工作區之一，之後指令只作用在那一個工作區（第一行是 `workspace: <名稱>`）。其他不支援掛載多個工作區的讀取類指令也一樣要用 `--target`；只掛載一個工作區時，不需要也不改變輸出。

```bash
csarc-skypiea island new pi --kind once --question "..." --target me
```
- 掛載只代表一起看。不同工作區之間的交換仍然受各自的政策限制，預設拒絕；掛載不放寬任何政策，也沒有新的政策欄位。
- 工作區之間的引用不在範圍內；每個工作區各自被檢查。

### S3 相容的 store

`kind = "s3"` 的 store 放在 S3 相容的服務，例如 Cloudflare R2、MinIO。物件的鍵和本機 store 一樣（`blobs/sha256/...`、`derived/...`），用 path-style 網址和 AWS Signature Version 4 簽章，不需要 AWS SDK。

```toml
[stores.solo-s3]
kind = "s3"
endpoint = "https://<account>.r2.cloudflarestorage.com"
bucket = "<bucket>"
credentials = "keychain:<item>"   # 或 "env:<變數名>"
region = "auto"                   # 選填，預設 auto；MinIO 常用 us-east-1
max_level = "personal"
```

- 憑證只寫參照，不寫值。參照指到的內容是 `<access key id>:<secret access key>`。
  - `env:<變數名>`：讀環境變數。
  - `keychain:<item>`：讀系統鑰匙圈，service 是 `<item>`、account 是 `csarc-skypiea`。要裝選配的 `s3` extra（`uv sync --extra s3`，或安裝 `csarc-skypiea[s3]`），它會裝 `keyring`（MIT）。macOS 可以這樣存：`security add-generic-password -s <item> -a csarc-skypiea -w '<id>:<secret>'`。
- macOS 鑰匙圈的存取權綁在程式身分上，而 `uv` 裝的 python 沒有穩定的簽章，所以每個新行程第一次讀同一個項目都會跳一次詢問，按「永遠允許」也留不住。要寫很多檔案時，不要用 shell 迴圈一個檔一個指令（`store put` 一次只處理一個檔，N 個檔就問 N 次）；用同一個 python 行程呼叫函式庫（`open_store` 讀一次金鑰，再對每個檔呼叫 `ContentStore.put_file`），只會問一次，回答「允許」就夠。GUI 的收錄與同步是同一個行程裡做的，所以一次 GUI 啟動最多問一次。
- 寫入只寫一次：已有的物件不覆寫，上傳時帶 `If-None-Match: *`，伺服器也會用 `x-amz-content-sha256` 檢查內容；上傳後再整檔讀回驗證雜湊，才算存入。
- 憑證讀不到時，那個 store 跳過並警告（`check`、`store verify`）；寫入目標是那個 store 時直接報錯。

```bash
csarc-skypiea store link sha256:<hex> --expires 900 --to "審稿人 A"
csarc-skypiea store range sha256:<hex> --start 0 --length 65536 --out part.bin
```

- `store link` 印出一個短效連結（S3 presigned URL，1 秒到 7 天，預設 900 秒）。拿到連結的人可以用 HTTP Range 只拉需要的部分，不用下載整個檔案。本機 store 不能發連結。
- 每發一個連結，`store link` 就在 `~/.local/state/csarc-skypiea/links.jsonl` 加一行 JSON：發出時間（`issued`）、到期時間（`expires`、`expires_seconds`）、工作區、store、檔案雜湊（`sha256`）和 `--to` 填的對象（`to`）。紀錄不含連結網址、簽章和憑證，外流也打不開檔案。檔案只有自己能讀寫。沒給 `--to` 時照樣發連結，`to` 記成 `null` 並發出警告。紀錄寫不進去時不印連結。
- `store range` 用 Range 請求讀一段，並印出花了多少時間。伺服器忽略 Range、回整個檔案時會報錯。

### 多個 store 與本機快取

- 一個工作區可以設好幾個 store。寫入依分級選 store：`store put`、`fetch`、`scan` 和 GUI 收錄把檔案寫到每一個 `primary = true` 且 `max_level` 不低於該檔分級的 store，不會寫到上限較低的 store。沒有任何主要 store 接受該分級時拒絕，訊息列出每個主要 store 的上限；接受該分級的 store 打不開時整個寫入失敗並指出是哪個 store，不會少寫一份。沒標分級的檔案當成最高等級。這是預設規則，不需要設定；不會更動任何 store 的 `max_level`。
- 沒有 `primary = true` 的 store 只用來讀取，不會收到寫入，補齊也不會寫到它。
- 讀取依工作區 `stores` 清單的順序找，第一個有這個檔案的 store 為準。
- `store get <雜湊>...` 依同樣的順序找檔案，印出本機路徑。本機 store 的檔案驗證雜湊後直接用；S3 store 的檔案先拉進本機快取。一次給多個雜湊就是整批預載。
- 快取預設在 `~/.cache/csarc-skypiea`，上限 5 GiB，可以在設定檔改：

```toml
[cache]
path = "~/.cache/csarc-skypiea"
max_bytes = 5368709120
```

- 每次從快取讀都重算 sha256，不符就刪掉重拉。超過上限時，最久沒讀的檔案先刪。單一檔案比上限還大時不放進快取，並報錯。

## 收集來源

來源卡放在筆記 repo 的 `sources/`，一個作品一張 YAML。指令預設把目前資料夾當成筆記 repo，`--notes` 可以換。

```bash
csarc-skypiea search indirect prompt injection --limit 5
csarc-skypiea intake 2302.12173 10.1145/3605764.3623985 --level public --tlp TLP:CLEAR
csarc-skypiea fetch
csarc-skypiea queue --markdown manual-downloads.md
csarc-skypiea mark-manual w:<短碼> --reason paywall --note "出版社付費"
csarc-skypiea scan ~/Downloads/papers
csarc-skypiea source distribution w:<短碼> --version published
```

- `search` 從 arXiv 找候選並列出；加 `--add` 才建卡。
- `intake` 接受 DOI、arXiv ID 或 URL，從 arXiv 和 OpenAlex 補書目。DOI、arXiv ID（不含版本號）、OpenAlex ID 或 URL 相同時，更新同一張卡，不另建；只有標題相同時不合併，在卡上記 `possible_duplicates` 並發出警告。沒給 `--level`、`--tlp` 時，卡標成工作區最高等級和 `TLP:RED`。
- `fetch` 依正式版、接受稿、預印本的順序找開放取用的 PDF，確認檔頭是 PDF 後寫進 primary store，並把 sha256 記在該版本。都找不到時，狀態改成「待人工下載」（`manual-download`）；連線失敗時狀態不變，之後再跑一次。
- `fetch` 與 `fetch --missing` 預設拒絕回環、私有網段、link-local（含雲端中繼資料位址）等內部位址，轉址後的位址也檢查。要從內部網路下載，或經由內部位址的 proxy 連線時，加 `--allow-internal-network`。
- `fetch --missing` 對狀態是 `downloaded` 的卡，補回缺少的檔案（只補到接受該卡分級的主要 store，不接受的 store 不算缺）：依卡上記的來源網址重新下載，sha256 和卡上記錄相同才寫入；不同就不寫入、回報不一致。沒有來源網址的檔案列出原因，不重試。有任何一個檔案沒補齊時結束碼是 1。
- 某個版本的 PDF 連結被伺服器拒絕時，`fetch` 把 `fetch_status` 記在本機狀態檔（`~/.local/state/csarc-skypiea/blocked/`），不寫進卡，重試也不會改動受版本控制的內容：401 是 `login-required`；403、429 或拿到的不是 PDF 是 `fetch-blocked`；其他錯誤是 `not-found`。`queue`、GUI 與 `check` 讀這個狀態檔（`check` 只多印一行 NOTICE，JSON 多一個 `blocked` 欄位，不影響結束碼）；`check` 不依賴它，狀態檔遺失時重跑 `fetch` 就會重建。那個版本之後存進檔案，狀態就清掉。舊卡上已有的 `fetch_status` 照常讀取，下次存卡時移到狀態檔。
- 重抓同一版本得到不同 sha256 時，`fetch` 回報舊值與新值、結束碼 1，不改卡也不寫入 store；確認檔案沒問題後加 `--accept-new-hash`，新檔案取代舊紀錄，並在該檔案紀錄的 `note` 留一行說明（含舊 hash），可在 PR 審查看見。
- `queue` 依原因分組，列出待人工下載的卡、建議檔名和連結；`--markdown <檔案>` 另外寫一份 Markdown 清單，可以貼進筆記 repo 的 PR 說明。已經存了其他版本、但有版本記了 `fetch_status` 的作品，另列在 `blocked-version` 一組，建議檔名是 `<短碼>@<版本標記>.pdf`，`scan` 會把檔案存到那個版本。
- 待人工下載的卡用 `manual_reason` 記原因，`manual_note` 記自由文字說明。原因只有四種：`paywall`（需要付費）、`login-required`（要登入或機構帳號）、`not-found`（找不到任何版本）、`fetch-blocked`（網站擋自動下載，人可以手動拿）。`fetch` 依結果自動填：401 是 `login-required`；403、429 或拿到的不是 PDF 是 `fetch-blocked`；完全沒有開放版本、但有 DOI 是 `paywall`；其他是 `not-found`。已經有原因的卡不會被覆蓋。
- `mark-manual <作品 ID> --reason paywall --note "..."` 由人設定或修改原因。檔案存進 store 後，原因和說明會清掉。
- 來源卡的每個版本有選填欄位 `distribution`，記公開層可以看到什麼（[hosted-service-and-public-demo](docs/adr/hosted-service-and-public-demo.md) 決定 2）。值只有四種：`note-only`（只有書目與筆記）、`capture-public`（網頁擷取，擁有者判斷可以展示）、`open-license`（原文有開放授權）、`none`（連書目都不公開）。沒有這個欄位等同 `note-only`，舊卡不用改，`check` 照常通過；其他的值，`check` 會拒絕，並指出卡與版本。這個欄位是擁有者的聲明，工具不查證，也不做任何匯出。
- `capture-public` 與 `open-license` 要有 `distribution_basis`，否則 `check` 回報錯誤。內容是 `license`（授權名稱，`open-license` 必填）、`url`（依據網址）、`date`（判斷日期，`YYYY-MM-DD`）、`decided_by`（判斷者），例如：

  ```yaml
  distribution: "open-license"
  distribution_basis:
    license: "CC-BY-4.0"
    url: "https://example.org/terms"
    date: "2026-12-01"
    decided_by: "Ada Example"
  ```
- `source distribution <作品 ID> [--version <標記>]` 列出版本的值（沒設定的標示 `(default)`），加 `--json` 輸出 JSON。`--version <標記> --set <值>` 設定一個版本；`capture-public` 與 `open-license` 要同時給 `--url`、`--by`（`open-license` 還要 `--license`），`--date` 不給就用今天（UTC），缺少依據就拒絕、不改卡。設成 `note-only` 或 `none` 時，舊的依據一併移除。每設定一次，就在筆記 repo 的 `audit/distribution.jsonl` 加一行紀錄（時間、卡、版本、舊值、新值、依據），先寫紀錄再改卡；變更本身仍走 PR 審查。
- `export-public --dry-run` 列出哪些內容可以進公開層、哪些不行，每一項附原因（[決定 3](docs/adr/hosted-service-and-public-demo.md)）；不寫任何檔案，輸出只有作品 ID、版本 ID、相對於筆記 repo 的筆記路徑與島代號，不含本機路徑；加 `--json` 輸出 JSON（`allowed`、`rejected`，各項有 `kind`、`id`、`reasons`）。`--dry-run` 與 `--out` 都沒加會拒絕執行。預設拒絕，只有同時滿足才放行：卡要 `classification: public`、`tlp: TLP:CLEAR`，而且沒有版本的 `distribution` 是 `none`；筆記要 `classification: public`、`tlp: TLP:CLEAR`，引用都找得到卡，而且沒有引用 `none` 的版本；島要自己標 `public: true`、列出的筆記與引用的卡全部放行、`builds-on` 的島也放行，任何一項不滿足就整座島拒絕；版本的原文只有 `open-license` 或 `capture-public`、`distribution_basis` 完整、而且卡本身放行時才放行。讀不了的卡與島、有問題的筆記一律列為拒絕。島的 `island.yaml` 可以加選填欄位 `public: true`，預設不公開。這個指令只是判斷，不能代替內容審查。
- `export-public --out <資料夾>` 把放行的內容寫成靜態檔，不用網路，也不改筆記 repo。寫出的有：唯讀前端（`index.html`、`public.js`、`public.css` 三個檔，不是 GUI 的檔案）、`data/land.json` 與 `data/sky.json`（公開版面）、`data/index.json`（含資料產生日期 `generated`），以及放行的卡、筆記、島各一個 JSON（`data/cards/`、`data/notes/`、`data/islands/`）。公開版面是完整大地取出來的子集：放行的房子留在原位，不重排；島與路是只用放行的項目重畫，工作區名稱與等級名稱換成 `public`。被拒絕的項目不留任何痕跡：沒有 ID、標題、數量、位置，也沒有只屬於被拒絕卡的主題。輸出不含本機路徑、store 路徑或檔案大小；放行的原文只附雜湊、連結與依據，不複製檔案。`export-manifest.json` 列出放行了什麼、為什麼，以及每個檔案的 SHA-256；清單裡不列被拒絕的項目。輸出資料夾已存在而且不是空的就拒絕；加 `--replace` 時只清除上次匯出清單列出的檔案（資料夾沒有清單、清單列的檔案被改過、是連結、或路徑跑出資料夾，都拒絕），其他檔案不動。匯出完成前會把每個檔案讀回來做公開邊界檢查：發現被拒絕項目的 ID 或標題、或本機路徑就失敗，並刪除這次寫出的所有檔案。同樣的輸入給出同樣的輸出；資料產生日期預設是匯出當天，加 `--generated-date YYYY-MM-DD` 可固定日期，同一天的匯出逐位元組相同（日期格式錯誤會拒絕）。唯讀前端用任何靜態伺服器（例如 `python -m http.server`）就能開：只讀 `data/` 下的 JSON、只用 GET，沒有寫入、編輯、加入文獻的按鈕或表單，程式碼裡沒有 `/api/` 與 POST，也不用 `innerHTML`；資料一律以文字節點顯示，標籤含 `<script>` 只會當文字。畫面有「唯讀 demo」標記、資料產生日期與「完整內容在登入服務」；缺資料時顯示「找不到資料：<路徑>」。沒有放行原文的版本顯示「原文在登入服務」，不附連結、檔案名稱或雜湊。匯出時會檢查這三個檔案（寫出前與讀回後）沒有寫入呼叫或寫入控制，有就失敗並刪除輸出。放行的筆記如果引用了被拒絕的卡，筆記文字裡會有那張卡的 ID，邊界檢查會讓整個匯出失敗，要先改筆記或卡。
- `scan` 讀資料夾裡的 PDF，先用檔名（`<短碼>.pdf` 或 `<短碼>@<版本標記>.pdf`）對卡，再用 PDF 的標題資訊或第一頁文字對卡。對不上或同時對到好幾張卡時，只列出來，不猜。
- 卡的狀態有五種：`candidate`（候選）、`manual-download`（待人工下載）、`downloaded`（已下載）、`noted`（已寫筆記）、`rejected`（不採用）。
- 對外請求只帶通用的 User-Agent，不送 email、帳號或 cookie。

## 檢查與全文

筆記放在筆記 repo 的 `notes/` 或 `projects/`，是 Markdown。島用自己的 `notes:` 欄位列出要引用的筆記；放在島資料夾 `islands/<島代號>/` 的舊位置在過渡期仍可讀，見下面的「島」。分級寫在開頭的 YAML front matter（`classification`、`tlp`）；沒標的筆記當成工作區最高等級加 `TLP:RED`。引用寫成 `[@w:<短碼>, p.12]` 或 `[@v:<短碼>@<版本標記>, pp. 3-5]`，同一個括號可以用 `;` 放好幾個。頁碼是 PDF 的頁序（從 1 開始，對應 `extract` 的 `page-0001.txt`），不是印刷頁碼。

```bash
csarc-skypiea check
csarc-skypiea check --store-check skip
csarc-skypiea check --warn-uncited
csarc-skypiea inventory
csarc-skypiea extract
```

- `check` 一次列出全部錯誤，有錯時結束碼是 1：卡和筆記的格式、ID 格式、同一個識別碼出現在兩張卡、引用找不到卡或版本、筆記等級或 TLP 比引用的來源低、標成已下載卻沒有檔案、檔案不在任何 store、頁碼超過抽出的頁數。標題相似但識別碼不同的作品只發出警告，不合併。
- `--warn-uncited` 另外列出沒有引用的段落，一段一行：`<筆記路徑>:<行號>: paragraph has no citation`，行號是段落的第一行。這只是警告，不改結束碼。段落是空行之間的一般文字；標題、清單項目、程式碼區塊（用 `` ``` `` 或 `~~~` 圍起來的，或縮排四格的）、引文區塊（`>`）、表格、HTML 和 YAML front matter 都不算。段落裡只要有一行帶引用就算有引用。可以和 `--store-check skip` 一起用。
- `--store-check warn` 把「檔案不在 store」改成警告，`--store-check skip` 完全不看 store，給沒有 store 的 CI 用。

### 在 CI 跑 check

筆記 repo 在 PR 上跑 `check` 時，呼叫本 repo 的 composite action `actions/notes-check`，只要一個 step。它從自己被釘住的那個 commit 安裝 csarc-skypiea，所以筆記 repo 改一個 SHA，就同時升級 action 和工具。

```yaml
name: check

on:
  pull_request:

permissions:
  contents: read

jobs:
  check:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - uses: Innoguard-Cyber-Arch/csarc-skypiea/actions/notes-check@<SHA> # <版本>
        with:
          levels: public,personal,private,secret
```

- `<SHA>` 用發版 tag 指到的完整 commit SHA，版本寫在後面的註解；tag 可以移動，所以不要寫 tag 或分支。
- 輸入：`levels`（必填，工作區的等級，由低到高、用逗號分隔）、`warn-uncited`（預設 `true`，另外列出沒有引用的段落，只是警告）、`workspace`（輸出第一行的工作區名稱，預設印 `workspace: -`）、`checkout`（預設 `true`，先 checkout 呼叫端的 repo；前面已經 checkout 過就設 `false`）。
- 不需要任何 secret，也不讀設定檔。checkout 不保留 token（`persist-credentials: false`）。呼叫端的 workflow 只給 `contents: read`。
- runner 由呼叫端的 `runs-on` 決定。私有 repo 不能用 GitHub 代管的 runner 時，換成自架 runner 的 label。
- action 用的第三方 actions 都釘完整 commit SHA，uv 固定在 0.12.15；Python 3.14 由 uv 安裝。測試（`tests/test_notes_check_action.py`）檢查 SHA 釘選、輸入，以及本段範例和 action 的輸入一致。

action 內部跑的是下面這個命令。不用 action、自己在 CI 跑時，也照這樣給 `--levels`：

```bash
csarc-skypiea check --store-check skip --levels public,personal,private,secret --warn-uncited
```

- 給了 `--levels` 就不讀設定檔。這時一定要加 `--store-check skip`，因為沒有設定檔就不知道有哪些 store。
- `--levels` 只接受等級名稱：英文字母、數字、`.`、`_`、`-`。路徑、`key=value` 設定、憑證參照、空白項目或重複的等級都會報錯，所以這份清單放不進設定或憑證。
- 輸出的第一行是 `workspace: -`；加 `--workspace <名稱>` 時印那個名稱。加 `--json` 時，這個名稱放在 JSON 的 `workspace` 鍵。
- `<版本>` 用含 `--levels` 的版本，也就是 v0.2.0 之後的版本；actions 照慣例固定在完整的 commit SHA。
- `inventory` 列出每個來源的狀態、分級、版本數，以及檔案有幾個在 store 裡。
- `extract` 把已存的 PDF 全文抽到 `derived/<雜湊>/text/`，一頁一個檔案（`page-0001.txt`），`provenance.json` 記錄工具和版本。抽取用 pypdf（BSD-3-Clause），放在選配的 `pdf` extra：`uv sync --extra pdf`，或安裝 `csarc-skypiea[pdf]`。
- `text <卡 ID 或版本 ID> <頁碼>` 印出 `extract` 抽出的頁面文字；頁碼可寫 `3`，或範圍 `3-5`（頁序，從 1 開始）。檔案只依卡上記錄的雜湊定位，只讀目前工作區的 store。頁碼超出或尚未抽取時，訊息會指出該怎麼做（先跑 `extract`）。加 `--json` 輸出每頁的 `page` 與 `text`。

## 研究島

一座島是工作區裡的一個研究主題，放在筆記 repo 的 `islands/<島代號>/`。島代號的規則和來源卡的短碼相同：小寫英文字母、數字、`.`、`_`、`-`，開頭是字母或數字，最長 120 字元。來源卡仍然放在 `sources/`，整個工作區共用；島只記卡的 ID，同一張卡可以登上好幾座島，在每座島上歸在不同的主題。

```bash
csarc-skypiea island new prompt-injection --kind once --question "間接提示注入怎麼發生？" --title "提示注入"
csarc-skypiea island new llm-watch --kind long --question "LLM 安全有什麼新研究？" --review-every 14
csarc-skypiea island add prompt-injection w:<短碼> <短碼> --topic attacks/injection
csarc-skypiea island review llm-watch
csarc-skypiea island conclude prompt-injection answer.md
csarc-skypiea island archive prompt-injection
csarc-skypiea island reopen prompt-injection
csarc-skypiea island list --all
csarc-skypiea island show prompt-injection
csarc-skypiea inventory --island prompt-injection
csarc-skypiea queue --island prompt-injection
```

- `island new` 建立資料夾和 `island.yaml`，狀態是 `active`。`--kind once` 是一次性的問題，`--kind long` 是長期追蹤的主題；長期島的檢視週期預設 30 天，`--review-every` 可以改。`--title` 沒給時，島名就是島代號。
- `island add` 把卡加進 `sources`，卡可以寫作品 ID 或短碼。`--topic` 指定卡在這座島上的主題路徑，用 `/` 分層，例如 `attacks/injection`；已經在島上的卡加 `--topic` 會換主題。有一張卡找不到時，整批都不寫。
- `island review` 只用在長期島，把 `last_reviewed` 改成今天。超過 `review_every` 天沒有檢視的島，`island list` 和 `island show` 會標 `review due`。
- `island conclude <島代號> <結論筆記>` 把島標成 `concluded`，結論筆記的路徑相對於筆記 repo 的根目錄（例如 `notes/answer.md`），必須是已經存在的 `.md`；舊的寫法（相對於島的資料夾）過渡期仍收，寫入時換成新寫法。結案的島還在，仍然列得出來。
- `island archive` 把島標成 `archived`。封存的島不出現在 `island list` 和 `queue` 的預設輸出；只在封存島上的卡，`queue` 也不列，加 `--all` 才列出。資料夾不搬、不刪，筆記的連結不會斷。`island reopen` 把結案或封存的島改回 `active`。沒有刪島的指令：要刪就用 git 刪資料夾，在 PR 裡審。
- 報告類指令用指令改 `island.yaml`，不用手改 YAML。每一個都在寫入前先在記憶體裡驗證：島檔能解析、`evidence` 引用的卡版本存在、`notes:` 列出的筆記存在、`builds-on` 指向存在的島且不成環（不是整個 repo 的 `check`，也不查頁數）。驗證失敗就什麼都不寫，錯誤列出每個問題。封存的島不收這些指令。加 `--json` 時印成一份 JSON：`code`、`action`、`changed`、`subject`、`as_of`、`revisions`。
- `island revise <島代號> --add <版本>[#頁] --remove <版本>[#頁]` 在今天的修訂紀錄記增加與移除的證據，並把 `as_of` 改成今天。同一天的修訂合成一筆。版本寫成 `v:<短碼>@<版本標記>`，`#2` 表示第 2 頁；至少要給一個 `--add` 或 `--remove`。立場的變化記在主張的 id 上（見下），不另寫摘要。
- `island claim add <島代號> <主張id> --text <一句話> [--status supported|contested|open] [--for <版本>[#頁]] [--against <版本>[#頁]]` 新增主張，`--status` 預設 `open`，修訂紀錄自動記 `added`。`island claim set` 改 `--text`、`--status`，或用 `--for`、`--against` 加證據（同一個版本會換成新的頁碼與立場），自動記 `changed`。`island claim retract` 把主張從 `claims:` 拿掉，並在修訂紀錄記 `withdrawn`；沒有第四種狀態，紀錄保留主張 id，所以撤回的 id 不能再用。
- `island build-on <島代號> <舊島代號>` 把舊島加進 `builds-on`；舊島不存在，或疊建成環時拒絕，並列出環上的島。`island new --builds-on <舊島>`（可重複）建島時就設定。
- `island cite <島代號> <筆記路徑>` 把筆記加進 `notes:`，路徑相對於筆記 repo，在 `notes/` 或 `projects/` 底下，檔案必須存在。已經列了就只提示。

```bash
csarc-skypiea island revise pi --add "v:alpha-2024@published#2"
csarc-skypiea island claim add pi c1 --text "注入經由檢索到的文字進入模型。" --status supported --for "v:alpha-2024@published#2"
csarc-skypiea island claim set pi c1 --status contested --against "v:beta-2024@published"
csarc-skypiea island claim retract pi c1
csarc-skypiea island build-on pi prompt-injection-basics
csarc-skypiea island new pi2 --kind once --question "..." --builds-on pi
csarc-skypiea island cite pi notes/injection-overview.md
```

- `island show` 算出這座島的來源卡、主題、待人工下載的佇列、島上筆記的引用和進度：卡數、已存檔、已抽全文、被島上筆記引用的卡、沒有引用的段落數，長期島另外列檢視週期。這些都是算出來的，不寫回 `island.yaml`。`--skip-store` 不讀 store，已存檔和已抽全文顯示 `not checked`。
- `island stale [<島代號>]` 列出每座 `active` 島自最近一次修訂（`as_of`，沒有修訂時是建立日）以來的新文獻：卡 ID、標題、到達日期（`added`），沒有新文獻的島也列一行。新文獻是「歸入島所引用主題（含子主題）、不在島的 `sources` 裡、`added` 晚於 `as_of`」的卡；島引用的主題是 `topics.yaml` 裡島上卡所歸入的主題，加上島自己的主題路徑裡和 `topics.yaml` 的主題 ID 同名的主題。沒有 `topics.yaml` 時每座島都沒有新文獻。已歸檔與已結案的島不列出。只讀：不寫檔案、不呼叫語言模型、不改主張；輸出不含本機路徑。加 `--json` 時鍵見下面的「JSON 輸出」。要開新一版，把清單裡的版本用 `island revise --add` 寫進去，再自己改主張。
- `inventory --island` 和 `queue --island` 只列這座島的卡。`island list`、`island show` 加 `--json` 時印成一份 JSON，鍵見下面的「JSON 輸出」。

`island.yaml` 的欄位：

| 欄位 | 必填 | 說明 |
| --- | --- | --- |
| `title` | 是 | 島名 |
| `question` | 是 | 這座島要回答的研究問題 |
| `kind` | 是 | `once` 或 `long` |
| `status` | 是 | `active`、`concluded` 或 `archived` |
| `created` | 是 | 建島日期，`YYYY-MM-DD` |
| `sources` | 否 | 卡 ID，或 `{id, topic}` |
| `topics` | 否 | 主題樹，巢狀清單：每一項是主題名稱，或「名稱: 子主題清單」；沒寫時由卡的 `topic` 長出來 |
| `review_every` | `long` 必填 | 檢視週期，單位是天 |
| `last_reviewed` | 否 | 上次檢視的日期 |
| `conclusion` | `concluded` 必填 | 結論筆記，相對於筆記 repo 的根目錄；舊的相對於島資料夾的寫法過渡期仍可讀 |
| `notes` | 否 | 這座島的筆記，`notes/` 或 `projects/` 底下的路徑清單，相對於筆記 repo 的根目錄 |
| `as_of` | 否 | 報告目前的時間點，`YYYY-MM-DD`（最近一次更新的日期） |
| `builds-on` | 否 | 這座島疊建在哪些島之上，島代號清單 |
| `claims` | 否 | 主張清單，每條有 `id`、`text`、`status`、選填的 `evidence` |
| `revisions` | 否 | 修訂紀錄清單，每次更新一筆 |

`as_of`、`builds-on`、`claims`、`revisions` 和 `notes` 都是選填，沒有它們的舊 `island.yaml` 照樣通過 `check`。島是持續更新的報告，報告正文是立場的主體；`claims` 只是索引。

```yaml
as_of: "2026-12-20"
builds-on: [prompt-injection-basics]
claims:
  - id: c1
    text: 注入經由檢索到的文字進入模型。
    status: supported        # supported、contested、open 三選一，一律人填
    evidence:
      - {id: "v:<短碼>@published", page: 2, stance: for}   # stance: for 或 against
revisions:
  - date: "2026-12-20"
    added: [{id: "v:<短碼>@published", page: 2}]           # 增加的證據
    removed: []                                            # 移除的證據
    claims: {added: [c1], changed: [], withdrawn: []}      # 主張 id 的變化
```

筆記欄位 `notes:`：

```yaml
notes: [notes/injection-overview.md, projects/rag/threat-model.md]
```

- 筆記留在 `notes/` 或 `projects/`，島只引用；同一份筆記可以被好幾座島列出。`island show` 的筆記數、引用的卡數，和 `layout` 每間房子的引用筆記數，都以 `notes:` 列出的筆記為準。
- 過渡期（只相容一個版本）：放在島資料夾 `islands/<島代號>/*.md` 的筆記仍照舊讀取、照舊計入，`check` 對每一份發出警告，請搬到 `notes/` 再列進 `notes:`。`conclusion` 舊的寫法（相對於島資料夾，例如 `answer.md`）同樣仍可讀，`check` 提示改成相對於筆記 repo 根目錄的寫法（例如 `notes/answer.md`）。沒有搬移指令，手動搬、用 git 保留歷史，搬移前後各跑一次 `check`。
- `evidence` 每筆是版本 ID（`v:<短碼>@<版本標記>`），`page` 是 PDF 頁序（從 1 開始，選填），`stance` 在主張裡必填，`for` 或 `against`。
- `claims` 的 `id` 在島內不能重複，格式是小寫英文字母、數字、`.`、`_`、`-`（最長 64 字元）。`revisions` 用主張 `id` 記新增（`added`）、改狀態（`changed`）和撤回（`withdrawn`）。

- `island.yaml` 的 JSON Schema 在 [`src/csarc_skypiea/schemas/island.schema.json`](src/csarc_skypiea/schemas/island.schema.json)，也隨套件安裝。
- `check` 一併檢查島，下面這些都是錯誤：`island.yaml` 格式不符、資料夾名稱不是短碼、資料夾裡沒有 `island.yaml`、卡 ID 在 `sources/` 找不到（卡被刪掉或改名時也會抓到）、長期島沒有 `review_every`、結案島沒有 `conclusion` 或結論筆記不存在、`notes:` 列出的筆記不存在或不在 `notes/`、`projects/` 底下、同一份筆記列了兩次。卡的主題不在 `topics` 裡時只發出警告。新欄位另有這些錯誤：`claims` 的 `status` 不是 `supported`、`contested`、`open`；主張 `id` 在島內重複；`evidence`（和 `revisions` 的 `added`）引用的卡版本不存在；`page` 超過該版本已抽全文的最後一頁（沒抽全文或用 `--store-check skip` 時不查頁數）；`builds-on` 指向不存在的島，或島之間疊建成環（錯誤訊息列出環上的島）。`check` 不判斷主張成不成立。`island show` 在島有這些欄位時一併列出，`--json` 的 `island` 物件多出 `as_of`、`builds_on`、`claims`、`revisions`。
- 島用 `notes:` 列出的筆記，和島資料夾裡的舊位置筆記（`islands/<島代號>/*.md`，只發警告），和 `notes/` 的筆記一樣要過 `check`，分級規則相同，不另設：沒標分級當成最高等級，筆記的等級或 TLP 不能比引用的來源低。`rag-manifest` 也會把它們列進筆記知識庫。

### 島和群島的版面

`layout` 算出工作區裡的島要畫在哪裡，印成一份版面 JSON，給 GUI 的 3D 場景照著畫。

```bash
csarc-skypiea layout
csarc-skypiea layout --all
csarc-skypiea layout --island prompt-injection
csarc-skypiea layout --max-level personal
```

- 群島：每座島有位置和半徑，卡越多島越大，島和島不會相碰。兩座島共用的卡畫成一座橋，橋上列出共用的卡。
- 島：市政廳在中央。每個最上層的主題有一條從市政廳往外的路，子主題從上層的路分岔出去。同一主題的房子在路的兩旁排成好幾排的街區，所以 300 張以上的卡也不會把路拉得很長。沒有主題的卡，以及主題不在 `topics` 裡的卡，排在環形大道內側。
- 房子是一張來源卡，帶狀態：`stored`（store 裡有檔案）、`empty`（空屋）、`queued`（等人工下載，附原因）、`warning`（卡不存在，或 `check` 對這張卡、這座島上的這張卡報了問題）。房子也記被島上幾份筆記引用；卡的每個版本是房子裡的一個房間。
- 版面 JSON 只有卡 ID、版本 ID、島代號、分級名稱、幾何和狀態，沒有標題、研究問題、主題名稱或其他文字。路和房子的主題寫成編號，就是 `island show` 列出的主題順序，從 0 開始。
- 封存的島預設不畫，加 `--all` 才畫；`--island` 只畫那一座島，封存的也可以。`--max-level` 不畫高於這個等級的卡；版面標出它包含的卡中最高的等級，卡的等級不是工作區的等級、或卡不存在時，當成最高等級。
- 輸出只有 JSON，加不加 `--json` 都一樣；和其他命令的 `--json` 一樣不印 `workspace:` 那一行，工作區寫在 JSON 的 `workspace`。同樣的輸入產生逐位元組相同的輸出。JSON Schema 在 [`src/csarc_skypiea/schemas/layout.schema.json`](src/csarc_skypiea/schemas/layout.schema.json)，`schema` 是格式版本，目前是 `1`。
#### 大地的版面

`layout --land` 不以島為中心，改以整個工作區的來源卡畫「大地」（決定 3a、3b）。輸出的 `schema` 是 `2`、`kind` 是 `land`，JSON Schema 在 [`src/csarc_skypiea/schemas/land.schema.json`](src/csarc_skypiea/schemas/land.schema.json)；不加 `--land` 的 `layout` 仍是 `schema` 1 的島版面，現有的 GUI 前端照舊可讀。

```bash
csarc-skypiea layout --land
csarc-skypiea layout --land --upto 40
csarc-skypiea layout --land --max-level personal
```

- 位置只由卡的到達順序（`added`，再依卡 ID）、分級和所在的主題推導，不存任何座標。加入新卡不會移動既有的房子；`--upto N` 只畫前 N 張，房子的位置和完整版面相同。`--max-level` 只拿掉較高等級的房子，其餘不動。
- 依工作區根目錄的 `topics.yaml` 排主題街區：每個最上層的主題佔一個扇形，子主題各分一份。扇形的大小不看卡數，所以新卡只會填進同一扇形的下一個空位。沒有 `topics.yaml`，或卡沒歸類（或歸到不在樹裡的主題）時，卡放在環形大道內側，放不下再接到最後一個扇形。
- 換成另一份 `topics.yaml` 會得到另一個版面；同一份分類每次輸出逐位元組相同。文件沒有標題或其他文字，主題用 `topics` 清單的編號。
- 這個版面的 `--island`、`--all` 不適用；`--upto` 要和 `--land` 一起用。

#### 空島的位置與回看修訂

`layout --sky` 把島畫在大地上空，輸出 `schema` 3、`kind` 是 `sky` 的文件，JSON Schema 在 [`src/csarc_skypiea/schemas/sky.schema.json`](src/csarc_skypiea/schemas/sky.schema.json)。大地不在這份文件裡：前端先畫 `layout --land`，再用這份文件的卡 ID 在大地上找到房子。

```bash
csarc-skypiea layout --sky
csarc-skypiea layout --sky --island prompt-injection
csarc-skypiea layout --as-of prompt-injection@2
csarc-skypiea layout --as-of prompt-injection@2026-12-20
```

- 島的位置由它引用的卡的位置推導，不存座標：卡在大地上位置的加權平均（每張卡算 1，`notes:` 列出的筆記每引用它一次再加 1；島建在別的島之上時，舊島的中心再拉一次）只決定方向，島浮在大地邊緣外側，以免遮住房子；兩座會相碰的島沿邊緣轉開，邊緣放不下時移到外圈，順序固定，結果每次相同。島的大小隨引用的卡數變大，至少 2，最多是大地半徑的 35%。島高 10，新島比它建在其上的島高一層，兩座島之間有一座橋。`check` 擋下的 `builds-on` 成環，排版也只走一次，不會無窮迴圈。
- 兩次修訂之間中心移動不到 1 個單位時，島留在原地，所以引用一兩張卡不會讓島跳來跳去。
- 卡後來被刪除或不在大地上時，那張卡在 `cards` 裡標 `missing: true`（灰色空位），不報錯，也不拉島。
- `--as-of <島>@<修訂>` 回看：修訂是數字（`0` 是第一次修訂之前，`n` 是第 n 次修訂之後），或日期（那天為止的最後一次修訂）。畫面是那次修訂那天的整片天空：每座島畫成它在那天的樣子，那天還沒建立的島不畫。大地不動，只換島引用的卡。`--as-of` 自動帶 `--sky`。筆記沒有日期，所以只會替已經引用的卡加權，不會新增卡。
- `--sky` 不和 `--land`、`--all`、`--max-level`、`--upto` 一起用。`--island` 只畫那座島和它建在其上的島。文件沒有標題或其他文字；同一份資料每次輸出逐位元組相同。

- 島變成城邦的比喻參考 bibliopolis-open（MIT，copper0722）的概念；版面引擎、格式和數值都是本套件自己設計的，沒有使用它的程式、格式或演算法。

## 主題樹

主題的分類屬於擁有者：每個工作區用自己的 `topics.yaml` 把來源卡分類。檔案放在筆記 repo 的根目錄，和 `sources/` 同一層。島的 `topics` 和卡的 `topic`（`island.yaml`）不受影響。

```yaml
uses: team            # 選填：引用另一個工作區的主題樹，唯讀
topics:
  - id: attacks
    name: 攻擊
    children:
      - id: injection
        name: 注入
assign:
  w:<短碼>: [injection]
```

```bash
csarc-skypiea topics
csarc-skypiea topics --json
csarc-skypiea check
```

- `topics:` 是樹：每個主題有 `id`、`name`，選填 `children`。`assign:` 把卡 ID 對到主題 `id` 的清單，一張卡可以在好幾個主題下。
- 沒有被歸到任何主題的卡是未分類；大地版面把它們放在環形大道（沒分類的區域），直到擁有者把它們分類。沒有 `topics.yaml` 的工作區照常通過 `check`，所有卡都是未分類。
- `topics` 列出樹和每個主題下的卡，最後列未分類的卡。`--json` 的鍵是 `uses`、`topics`（每個主題有 `id`、`name`、`cards`、`children`）和 `unclassified`，未分類的卡一併在內。
- `check` 擋下這些錯誤：主題 `id` 重複、`assign:` 的卡不存在、`assign:` 的主題 `id` 不在任何樹裡、主題成環、樹超過 6 層（最上層算第 1 層）。`topics.yaml` 格式不符也是錯誤。
- `uses: <工作區>` 引用那個工作區的主題樹；個人對它的歸類寫在自己的 `assign:`，不改對方的檔案。引用的樹只讀，不跟著它的 `uses`。目前還不能讀另一個工作區，`check` 對 `uses` 發出警告，不檢查來自它的主題 `id`；`topics` 只列自己的主題。

## JSON 輸出

`workspace`、`inventory`、`queue`、`check`、`island list`、`island show`、`topics`、`rag-manifest`、`store put|verify|get|link|range`、`intake`、`fetch`、`scan` 加 `--json` 時，把結果印成一份 JSON，腳本不用解析文字輸出。

```bash
csarc-skypiea workspace --json
csarc-skypiea inventory --skip-store --json
csarc-skypiea queue --json
csarc-skypiea check --store-check skip --json
csarc-skypiea island list --all --json
csarc-skypiea island show prompt-injection --json
csarc-skypiea rag-manifest --output manifest.json --json
csarc-skypiea store verify <雜湊> --json
csarc-skypiea fetch --json
```

- stdout 只有一份 JSON，不印 `workspace: <名稱>` 那一行；工作區名稱放在 `workspace` 鍵。
- 每份都帶 `schema`，目前是 `1`。鍵改了意思或拿掉時才升版，新增鍵不升版。
- 鍵依字母排序，縮排兩格。清單的順序固定：卡和版本依作品 ID 排序；`queue` 的 `groups` 照文字輸出的原因順序，`unspecified` 在最後；`check` 的 `errors`、`warnings` 照文字輸出的順序。同樣的輸入產生逐位元組相同的輸出。
- JSON 只放文字輸出已經有的資料，不多帶卡上的其他欄位，例如 TLP 和識別碼。`workspace` 只列目前工作區的 store。
- 各命令的鍵：
  - `workspace`：`classification`、`notes`、`stores`；每個 store 有 `name`、`kind`、`max_level`、`primary`。
  - `inventory`：`cards`；每張卡有 `id`、`status`、`classification`、`versions`、`files`、`files_in_store`。加 `--skip-store` 時 `files_in_store` 是 `null`。
  - `queue`：`groups` 和 `blocked`。每組有 `reason`、`description`、`cards`，卡有 `id`、`file_name`、`link`、`title`、`note`；`blocked` 的每個版本有 `id`、`file_name`、`link`、`title`、`fetch_status`、`description`。沒有連結或說明時是 `null`。`--json` 不能和 `--markdown` 一起用。
  - `check`：`ok`、`cards`、`notes`、`islands`（檢查了幾張卡、幾則筆記、幾座格式正確的島）、`errors`、`warnings`。結束碼和文字輸出相同，有錯時是 1。錯誤和警告只放在 JSON 裡，不另外印到 stderr；store 無法使用的警告照樣印到 stderr。
  - `island stale`：`islands`，每座 active 島有 `code`、`title`、`revision`（修訂數）、`as_of`、`topics`（島引用的主題 ID，含子主題）和 `cards`（新文獻，每張有 `id`、`title`、`added`、`evidence`：開新一版預填的版本 ID，沒有版本時是 `null`）。
  - `island list`：`islands` 和 `archived_hidden`（沒列出的封存島數）。每座島有 `code`、`title`、`kind`、`status`、`cards`、`review_due`，依島代號排序。
  - `island show`：`island`（`code`、`title`、`question`、`kind`、`status`、`created`、`review_every`、`last_reviewed`、`conclusion`，`conclusion` 是相對於筆記 repo 的路徑）、`progress`、`cards`、`topics`、`queue`、`citations`。卡和進度裡的 `stored`、`extracted` 在加 `--skip-store` 時是 `null`；找不到來源卡的卡 `missing` 是 `true`。
  - `topics`：`uses`（引用的工作區，沒有時是 `null`）、`topics`（樹；每個主題有 `id`、`name`、`cards`、`children`）、`unclassified`（沒歸類的卡）。
  - `rag-manifest`：`written`、`output`、`collections`。每個知識庫有 `name`、`documents`、`add`、`update`、`delete`（數量）。工作區沒有 `rag` 設定時 `written` 是 `false`、`output` 是 `null`、`collections` 是空的。清單本身照樣寫到 `--output`。
  - `store put`：`stored`；每個主要 store 一筆，有 `store`、`address`、`created`（store 原本已有這份檔案時是 `false`）。
  - `store verify`：`address`、`stores`；每個查過的 store 有 `store`、`found`、`size`（沒有這份檔案時 `found` 是 `false`、`size` 是 `null`）。打不開的 store 不列，警告照樣印到 stderr。
  - `store get`：`copies`；每份有 `address`、`store`、`path`（本機副本的路徑），照命令列的順序。
  - `store link`：`address`、`store`、`url`、`expires`（秒）、`recipient`（沒給 `--to` 時是 `null`）、`log`（記錄連結的檔案）。`url` 是短效連結，拿到的人在期限內都能讀這份檔案，和文字輸出一樣只印到 stdout，不寫進紀錄檔。沒給 `--to` 的警告照樣印到 stderr。
  - `store range`：`address`、`store`、`missing`（先查過、沒有這份檔案的 store）、`start`、`length`（讀到的位元組數）、`seconds`、`out`（沒給 `--out` 時是 `null`）。讀到的位元組只寫到 `--out`。
  - `intake`：`cards`；每個輸入一筆，照命令列的順序，有 `input`（`<種類>:<值>`）、`id`、`title`、`created`、`possible_duplicates`、`error`。查詢失敗的輸入 `error` 是原因，`id` 和 `title` 是 `null`，其他輸入照樣處理，結束碼是 1。
  - `fetch`：`cards`；每張卡有 `id`、`outcome`（`downloaded`、`manual-download`、`retry` 或 `hash-changed`）、`address`（存進 store 的檔案，沒有時是 `null`）、`notes`（每次嘗試的結果）、`old_addresses` 與 `new_address`（`hash-changed` 時的舊值與新值）。有 `retry` 或 `hash-changed` 時結束碼是 1，這張卡沒有存檔，之後再跑一次。沒有候選卡時 `cards` 是空的。
  - `fetch --missing`：`cards`；每張缺檔的卡有 `id`、`outcome`（`restored`、`mismatch`、`no-source` 或 `retry`）、`restored`（寫進 store 的檔案）、`notes`。沒有缺檔時 `cards` 是空的，結束碼 0；有任何一張不是 `restored` 時結束碼是 1。
  - `scan`：`files`；每個 PDF 一筆，依檔名排序，有 `file`（檔名，不含資料夾）、`outcome`（`stored`、`unmatched`、`ambiguous` 或 `not-pdf`）、`card`、`address`、`candidates`（`ambiguous` 時對到的卡）。有檔案沒存進去時結束碼是 1。
- 設定有錯或命令失敗時，stdout 沒有 JSON，錯誤照樣印到 stderr，結束碼是 1。

## RAG 同步清單

本套件不推送到 RAG 服務，只產生同步清單，由 RAG 服務依清單拉取。

```bash
csarc-skypiea rag-manifest --output rag/solo.json
csarc-skypiea rag-manifest --previous rag/solo.json --output rag/solo.json
```

- 每個工作區有兩個知識庫：`<工作區>-notes` 放筆記，`<工作區>-sources` 放每個有檔案的版本全文。設定裡 `rag.collections` 可以只選其中一個；沒寫就兩個都產生。工作區沒有 `rag` 設定時不寫清單。
- 每份文件列出 `doc_id` 和要索引的檔案雜湊 `sha256`。筆記的 `doc_id` 是 `note:<工作區>.<路徑>`：路徑去掉 `.md`，`/` 換成 `.`，例如 `notes/topic/a.md` 是 `note:solo.notes.topic.a`，並附上 `path`。全文的 `doc_id` 是版本 ID（`v:<短碼>@<版本標記>`），雜湊取該版本第一個 PDF，沒有 PDF 時取第一個檔案。`rejected` 的卡不列入。
- `doc_id` 只能用 `[A-Za-z0-9._:@-]`，最長 200 字元；知識庫名稱只能用 `[a-z0-9._-]`。不符合、或兩則筆記對到同一個 `doc_id` 時，一次列出全部問題、結束碼是 1，不寫檔。
- 分級高於 `rag.max_level` 的筆記與來源不列入。沒標分級的筆記當成最高等級，所以不會進知識庫。
- 每份文件（`documents`、`add`、`update`、`delete`）都有自己的分級 `level`：筆記取 front matter 的 `classification`，沒標的取工作區最高等級；全文取來源卡的分級；`delete` 裡的文件保留上一次清單給它的分級。
- `--previous` 讀上一次的清單，比對出 `add`、`update`（附 `previous_sha256`）、`delete`。檔案雜湊或分級有變的文件列在 `update`；`sha256` 和 `previous_sha256` 相同，表示只改了分級。等級調高而被排除的文件會出現在 `delete`。沒有 `--previous` 時，全部列為 `add`。`--previous` 和 `--output` 可以是同一個檔案。
- 清單格式的 JSON Schema 在 [`src/csarc_skypiea/schemas/rag-manifest.schema.json`](src/csarc_skypiea/schemas/rag-manifest.schema.json)，也隨套件安裝。目前是 `schema: 2`。

讀取端的相容規則（schema 的 `description` 也寫了同樣的規則）：

1. 先看 `schema`。不認得的版本，整份拒收。
2. `schema: 2` 每份文件有自己的 `level`。`schema: 1` 沒有逐筆分級，每份文件都當成清單的 `max_level`。
3. `schema: 2` 保留 `max_level`。本套件仍依 `max_level` 過濾，高於它的文件不會列入；逐筆分級不會讓清單多收任何文件。
4. `level` 只用來讓讀取端再篩一次：文件的分級高於讀取端能收的等級，就不收這份文件。
5. 不認得的分級，一律當成讀取端的最高等級。

`--previous` 也接受 `schema: 1` 的舊清單：`doc_id` 和 `sha256` 的算法沒變，所以照常比對。舊清單的每份文件當成它的 `max_level`，因此升版後第一次執行時，分級低於舊 `max_level` 的文件會列在 `update`，雜湊不變。新寫出的清單一律是 `schema: 2`。

- 文件地圖與 ADR 索引：[docs/README.md](docs/README.md)
- 命名與架構：[docs/adr/csarc-skypiea-naming-and-architecture.md](docs/adr/csarc-skypiea-naming-and-architecture.md)
- 架構圖：[docs/assets/architecture-workspaces-and-repos.png](docs/assets/architecture-workspaces-and-repos.png)

### 把全文複製到本機資料夾

RAG 服務的同步只從本機的 store 資料夾讀全文，路徑是 `blobs/sha256/<前兩碼>/<雜湊>`。團隊的檔案放在 S3 相容的 store 時，先用 `store mirror` 把清單要用的全文複製到本機資料夾，再讓同步讀這個資料夾。

```bash
csarc-skypiea store mirror --manifest rag/team.json rag/team-store
csarc-skypiea store mirror --manifest rag/team.json rag/team-store --store team-s3 --json
```

- 只複製清單裡 `kind` 是 `sources` 的知識庫列出的檔案；筆記由 RAG 服務從筆記 repo 讀，不複製。同一份檔案只複製一次。接受 `schema: 1` 和 `schema: 2` 的清單；清單的 `workspace` 要是目前的工作區。
- 只讀清單列出的檔案，不列出整個 bucket。依設定順序找工作區的 store，`--store` 只找一個。遠端的檔案經本機快取讀取，規則和 `store get` 相同。
- 每份檔案先寫成暫存檔、比對 sha256，相符才放到最終位置，設成唯讀；資料夾裡不會有寫到一半的檔案。資料夾已經有、而且雜湊相符的檔案不再下載。
- 一份檔案失敗（store 沒有、雜湊不符、連線失敗）不會中斷其他檔案。每份失敗的檔案印一行 `ERROR:`，最後印出總數，結束碼是 1。再跑一次只會補還沒成功的檔案。
- 資料夾裡已有、但雜湊不符的檔案不會被覆蓋，會列為失敗；確認後刪掉它再跑一次。
- 文件的分級高於工作區的 `rag.max_level`（沒有 `rag` 設定時是最高等級），或不是工作區的等級時，不讀這份檔案，列為失敗。
- 資料夾裡清單沒列的檔案不刪，只回報數量。
- 憑證照 store 的設定讀，不會印出，也不寫進資料夾。
- `--json` 的鍵：`folder`、`listed`（清單列了幾份不同的檔案）、`copied`（這次複製的，每份有 `address`、`store`）、`present`（原本就在的數量）、`failed`（每份有 `address`、`error`）、`unlisted`（清單沒列的檔案數）。失敗時結束碼照樣是 1，失敗原因只放在 JSON 裡。

## 登入後服務

`serve` 是[部署成服務](docs/adr/hosted-service-and-public-demo.md)的第二個 Milestone 的服務：它只讀（只接受 GET 與 HEAD，其他一律 405），只有 `/health` 不需要身分，其他路徑沒有通過身分檢查一律回 401；通過後只回答使用者看得到的內容（見〈內容端點（S4）〉）。身分走可信標頭路線（S2，擁有者 2026-12-31 決定）：同一台主機上的閘道驗證使用者，把電子郵件與角色放進標頭交給服務；沒有 JWT、沒有金鑰、沒有換金鑰的排程。經 Cloudflare Access 的部署改用 `identity = "cloudflare-access"`，另外驗證 Access 權杖，且角色必須是名冊 `[users]` 給該 email 的角色，見[部署文件](docs/deployment/login-service.md)。威脅模型見 [docs/threat-models/hosted-service.md](docs/threat-models/hosted-service.md)。

```toml
[service]
listen = "127.0.0.1"
port = 8080
identity = "trusted-headers"
roster = "~/path/to/roles.toml"
audit_log = "~/path/to/audit.jsonl"
content_branch = "main"
content_interval = 300

[service.limits]
original_daily = 100
```

```bash
csarc-skypiea serve
csarc-skypiea serve --listen 127.0.0.1 --port 9000
```

- 沒有 `identity = "trusted-headers"`，或綁的不是回環位址，服務不啟動，並說明缺什麼。這個模式下 `--allow-non-loopback` 無效（還是拒絕）；`0.0.0.0`、`::` 與空字串一律拒絕。
- 每個 `/health` 以外的請求：連線對端必須是回環位址（`127.0.0.0/8`、`::1`），`X-CSARC-Email` 與 `X-CSARC-Role` 各必須剛好出現一次、不能是空的，電子郵件要合格式，角色只能是 `admins`、`developers`、`testers`、`users`（小寫，完全相符）。不符一律回 401，並在稽核檔寫一筆拒絕紀錄（`who` 是 `asserted:<email>`，電子郵件只是閘道宣稱的，沒有簽章；解析不出就是 `unknown`；`reason` 是 `peer-not-loopback`、`email-missing`、`email-duplicate`、`email-empty`、`email-invalid`、`role-missing`、`role-duplicate`、`role-empty`、`role-unknown` 其中之一）。`X-CSARC-Groups`、`X-CSARC-App-Role`、`Authorization` 與其他標頭一律不看，角色只來自 `X-CSARC-Role`。
- 通過檢查的 `(email, role)` 交給 S3 的 `visible(user, item)`：`Roster.asserted(email, role)` 用 `roster` 檔裡的 `[roles.<角色>]` 算出每個工作區的上限（不超過組織預設，見〈誰看得到什麼（S3）〉），沒有列到的角色什麼都看不到；`trusted-headers` 模式不需要也不讀 `[users]`，服務沒有人員名冊。`roster` 沒設或讀不到時，一律看不到（讀不到回 503 並寫稽核）。
- 通過身分檢查的請求，路徑不在〈內容端點〉的表裡就是 404。
- 日誌只寫方法、路徑與狀態，不寫查詢字串。
- 接受的風險（第一版，擁有者決定）：主機上的本機管理者可以自己從回環連線送出這兩個標頭而冒充任何人，標頭沒有簽章；移除一個人的角色，要等閘道那邊的下一次套用設定，再加上最多 60 秒的名冊快取才生效。之後再評估主機防火牆規則。見[威脅模型](docs/threat-models/hosted-service.md)的 T1、T2、T4。

手動驗證：

1. 設定 `identity = "trusted-headers"`，跑 `csarc-skypiea serve --port 8824`；另一個終端機 `curl -i http://127.0.0.1:8824/health` 回 200 與 `{"status": "ok"}`，`curl -i http://127.0.0.1:8824/api/layout?x=1` 回 401，加上 `-H 'X-CSARC-Email: user@example.test' -H 'X-CSARC-Role: users'` 變成 404，角色寫 `root` 回 401，`curl -i -X POST http://127.0.0.1:8824/health` 回 405 並有 `Allow: GET, HEAD`。
2. 服務的終端機只有 `GET /health 200` 這種行，沒有 `?x=1`。
3. 拿掉 `[service]` 再跑一次：印出缺少身分模式的錯誤，沒有監聽；`--listen 0.0.0.0`、`--listen 192.0.2.10`，以及加了 `--allow-non-loopback` 的 `--listen 192.0.2.10`，各自被拒絕。

### 誰看得到什麼（S3）

可見性規則在 `csarc_skypiea.service_policy`，之後所有端點都只問 `visible(user, item)`，沒有別的判斷。規則：

- 使用者是純資料：名稱、角色，以及角色加總出的「每個工作區的等級上限」。沒有明確授權就什麼都看不到（預設拒絕）；名冊不認得的名稱沒有使用者。
- 名冊是 `[service] roster` 指的 TOML 檔，隔在介面後面，之後可以換來源。每個角色寫它在各工作區的上限，每位使用者寫它的角色（可信標頭模式只用角色表，不用使用者表）；同一個工作區有多個角色時取最高的上限。授權寫到不存在的工作區或等級，等於沒有授權。
- 全組織一套角色上限：`admins` 到 `secret`、`developers` 到 `private`、`testers` 與 `users` 到 `public`。名冊的授權只能等於或低於預設，不能高於；有任何一條放寬，整份名冊拒絕（回 503 並寫稽核），訊息指出是哪個角色與工作區。預設不是授權：名冊沒寫的工作區仍然看不到。這四個以外的角色沒有預設，什麼都拿不到。
- 工作區的等級名稱不同時，只有不高於角色預設的已知等級（`public`、`personal`、`private`、`secret`）以及排在它之前的等級可以授權；一個都沒有就拒絕。排在上限之內、但名稱高於角色預設的已知等級仍然看不到。
- `personal` 在登入服務任何人都看不到，上限寫什麼都一樣。引用或列出 `personal` 內容的筆記與島整個隱藏；和 `personal` 卡相同的檔案也不提供。

```toml
[roles.developers]
team = "private"

[users.alice]
roles = ["developers"]
```

- 每次請求都問名冊；同一次讀取最多用 60 秒（`MAX_CACHE_SECONDS`），到期就重讀。讀不到、不是 TOML 或形狀不對時，一律拒絕，不沿用上一次的結果；錯誤只寫檔名與鍵名，不重複內容。
- 卡的等級是卡自己的分類。筆記與島的等級由服務自己算：取它引用的卡、列出的筆記（含結論）和 `builds-on` 的島裡最高的等級。筆記自己標的等級只能把結果拉高，不能拉低（`check` 本來就要求筆記不低於引用的卡）。只要引用到使用者看不到的卡，整個筆記或島就不可見，不會只遮一部分。
- 沒有分類、不在工作區等級裡的等級、引用不存在的卡、列出不存在的筆記或島、島之間繞圈，都算最高等級。

### 內容端點（S4）

通過身分檢查後，服務只回答下表的路徑，每一條都從 `Scope` 取內容；`Scope` 只含 `visible(user, item)` 放行的項目，沒有任何路由能碰到被篩掉的東西。

| 路徑 | 內容 |
| --- | --- |
| `/api/me` | 登入的使用者（閘道送來的身分）與名冊給的角色；前端用它顯示「誰在看」 |
| `/api/workspaces` | 使用者有授權的工作區與各自的上限 |
| `/api/w/<工作區>/layout` | 使用者看得到的島的版面 |
| `/api/w/<工作區>/cards`、`/card/<卡 ID>` | 卡的清單；一張卡的作者、年份、版本與檔案雜湊（不含 store 名稱與本機位置），以及引用它且使用者看得到的筆記 |
| `/api/w/<工作區>/notes`、`/note/<路徑>` | 筆記的清單；一份筆記的文字與引用 |
| `/api/w/<工作區>/islands`、`/island/<代碼>` | 島的清單；一座島的問題、立場、證據與引用的卡 |

- 隱藏的項目、不存在的項目、使用者沒有授權的工作區、不在表裡的路徑，回的是同一個 404（狀態、標頭、本文都相同），不用 403，也不回數量。清單只含看得到的項目，不附總數。
- 筆記的路徑只用來查已載入的筆記；服務不把請求裡的路徑當檔案路徑，連結檔案與資料夾外的檔案不讀。
- 版面是用使用者看得到的島、卡與筆記重新算的，不是從全部內容的版面裡切出一部分：看得到的島的位置只取決於看得到的東西，空缺與擠在一起的角落不會透露隱藏了什麼。版面不含檔案與 store 的狀態（服務沒有 store）。擁有者 2026-12-31 決定這樣做（不用「取子集、不重排」，那只用於公開 demo 的匯出）；代價是不同角色看到的位置不同，見 [hosted-service-and-public-demo](docs/adr/hosted-service-and-public-demo.md) 的 Unresolved 9。
- 每個請求先經 S8 的限制（超過回 429 與 `Retry-After`，回應太大回 413），內容讀不到且沒有舊的讀取時回 503。回應都帶 `"stale"`：有設 `content_interval` 時是內容是否過期（S5），否則是 `null`（不知道）。
- 內容讀取結果最多沿用 30 秒；讀取失敗時沿用上一次成功的結果。

### 原文端點（S7）

`GET /api/w/<工作區>/original/<64 位十六進位雜湊>` 提供一份原文。威脅模型 T8、T9、T11、T13。

- 只收 64 位小寫十六進位的雜湊；路徑、名稱、`sha256:` 前綴、大寫、長度不對的值、帶 `..` 的值都是同一個 404。查詢字串不被讀。
- 能要的只有「看得到的卡」記著的檔案雜湊。沒有任何看得到的卡記著它的雜湊（隱藏的卡、不存在、store 裡沒人認的孤兒檔），回和不存在完全一樣的 404。隱藏的卡和看得到的卡有相同的位元組時，經由看得到的那張卡提供，稽核記那張卡的等級。
- 每一次提供都先寫稽核（`audit_first`，`action` 是 `original`，`item` 是雜湊，不含連結），寫不進去就回 503，不發連結也不送位元組。檔案不在 store、讀回的雜湊對不上、或超過 `max_bytes`，在寫稽核之前就拒絕，不留下「已提供」的紀錄。
- store 能發短期連結（S3）：回 302，`Location` 是 60 秒有效、只對這一個物件、只能 GET 的連結（由 store 簽，服務不改它），回應帶 `Cache-Control: no-store` 與 `Referrer-Policy: no-referrer`。連結在稽核寫完之後才簽；完整連結只出現在這個 302 的 `Location`，不進日誌、稽核與錯誤訊息。稽核記到「發出連結」，不記實際下載（殘餘風險，見威脅模型）。
- 其他 store（本機資料夾）：服務自己讀。送出第一個位元組之前先讀一遍並重算雜湊，不符就拒絕；送出時一邊送一邊重算，送完不符就切斷連線並補一筆 `refused`（原因 `digest-changed`）。大小與時間經 S8 的 `Permit.check_size` 與 `Permit.send`；回應固定是下載（`application/octet-stream`、`attachment`、`nosniff`、`Cache-Control: no-store`），不用卡裡記的媒體類型。
- 不支援 Range：服務串流時一律回整份（受 `max_bytes` 限制）；連結則由 store 處理 Range。HEAD 一律回 405，不透露哪些雜湊看得到。
- 每份原文先過 S8：每日上限計入、超過回 429 並留稽核；服務啟動時從稽核鏈讀回最近 24 小時的量。
- store 與金鑰：`serve` 依工作區的 `stores` 開 store，金鑰只來自設定檔裡的 `env:` 或 `keychain:` 參照（見 [deployment/login-service](docs/deployment/login-service.md)）；打不開的 store 被略過，全部打不開回 503，訊息不含 store 名稱。

### 登入後的前端（S10）

服務自己送出一個唯讀的畫面：`/` 與 `/index.html` 是頁面，`/static/login.js`、`/static/login.css` 與共用的 `/static/public.js`、`/static/public.css` 是它載入的檔案。這幾個路徑和其他路徑一樣要有閘道的身分標頭、經過 S8 的限制；表裡沒有的路徑（包括 `/static/` 底下的其他名字）回同一個 404，請求不能指定要讀的檔案。威脅模型 T6、T15。

- 畫面只讀：只用 GET 讀上面〈內容端點（S4）〉的路徑，沒有表單、輸入欄位或寫入按鈕，程式碼裡沒有 POST、PUT、DELETE、PATCH，也沒有可呼叫的寫入端點。
- 重用公開 demo 的前端（`gui/public/`）的元素建立函式與樣式：資料一律用文字節點畫出，不用 `innerHTML`。資料的形狀不同（服務給的是每位使用者的版面、清單與詳細內容，不是匯出的靜態檔），所以地圖與清單是 `gui/login/` 的新程式。公開 demo 的匯出不會帶出 `gui/login/`。
- 畫面顯示登入的使用者、角色與這個工作區的等級上限；伺服器說內容可能過期（S5 的 `stale` 是 `true`）時，頁首出現警告，否則不出現。
- 畫面只畫伺服器給的東西：被隱藏的島、卡與筆記不會有空位、數量、占位的字樣或空標題（沒有內容的清單連標題也不畫）。地圖是伺服器用看得到的內容算出來的版面。
- 政策：`default-src 'none'`，只放行本站的指令碼、樣式、圖片與連線；沒有行內指令碼，所以不需要雜湊；不能被嵌入，也不能送出表單。它不比本機 GUI 的政策寬鬆（測試逐項比較）。回應帶 `Cache-Control: no-store`、`Referrer-Policy: no-referrer` 與 `nosniff`。
- 服務不設 cookie，畫面也不讀寫 cookie、`localStorage`、`sessionStorage` 或 IndexedDB；選的工作區只留在這一頁的記憶體裡。
- 失敗時只顯示固定的訊息（沒登入、找不到、太頻繁並附等待秒數、暫時讀不到），不顯示伺服器回的字。
- 瀏覽器檢查（2026-12-31，內建瀏覽器，閘道用一個只加標頭的轉送程式代替，內容是虛構的）：看過一般使用者（`users`）與管理員（`admins`）的畫面，頁首的身分、角色與等級上限，清單、地圖、點卡、點島、點筆記的詳細內容，手機寬度的排版，鍵盤焦點的外框；一般使用者的畫面沒有被隱藏的島、卡與筆記，也沒有空位或占位字樣；頁面沒有 cookie 與瀏覽器儲存，主控台沒有錯誤或政策違規，載入的只有上面五個檔案與讀取用的 GET。看過卡詳細內容裡的原文連結（連結位址、新分頁與不帶 referrer 的屬性）。沒有看過的：點開原文（下載需要使用者同意，這個測試的 store 也沒有存那個檔案）、「內容過期」警告（沒設內容更新，服務無法回 `stale: true`，這一項只用真實答案在測試裡驗證）、多個工作區的切換、真實閘道與網域。
- 開啟原文：卡的詳細內容裡，每個存著的檔案有一個「原文」連結，指向上面〈原文端點（S7）〉的路徑；連結在新分頁開啟、不帶 referrer，文字只寫類型與大小，不寫雜湊。畫面本身不讀原文，使用者點了才有請求（也才寫稽核）。只有格式是 64 位十六進位雜湊的檔案才有連結。

### 稽核鏈（S6）

服務每次提供原文、每次拒絕一個要求，都先寫一筆紀錄，寫成功才提供（`csarc_skypiea.service_audit` 的 `audit_first`）；寫不進去就不提供，丟出 `AuditError`。S7 的原文端點用它。

- 檔案是 `[service] audit_log`，一行一筆 JSON，欄位固定：`seq`、`time`（UTC）、`who`、`action`、`item`、`level`、`result`（`served` 或 `refused`）、`reason`（拒絕時的代碼）、`prev`、`hash`。`hash` 是其餘欄位的 sha256，`prev` 是前一筆的 `hash`，第一筆是 64 個 0。紀錄不含連結、簽章、金鑰與查詢字串；含 `://` 或 `?`、控制字元或過長的值會被拒絕寫入。
- 開檔只用附加方式，寫完強制落盤，同時寫的執行緒與行程用檔案鎖排隊；路徑是符號連結或不是一般檔案就拒絕。最後一筆壞掉或只寫了一半時，服務不再寫，要先修檔案。只給服務帳號附加權限是部署的事（S9）。
- 檢查與錨點：

```bash
csarc-skypiea service-audit verify
csarc-skypiea service-audit verify --anchors audit-anchors.txt
csarc-skypiea service-audit anchor
```

  `verify` 逐行檢查格式、序號連續、`prev` 與 `hash`，第一個壞的行就停下並指出行號，結束碼為 1。鏈本身看不出尾巴被截掉，所以要定期把 `anchor` 輸出的最後一行（序號、雜湊、時間）貼進內容 repo `audit/` 的 PR；`verify --anchors` 會確認檔裡每個錨點都在鏈上。建議每 24 小時一次，排程與開 PR 屬部署（S9）。

### 內容更新（S5）

服務讀的是內容 repo 的檢出資料夾（工作區的 `path`，用 `--workspace` 掛載的每一個）。`service_content` 讓它跟上設定的分支，並在失敗時說「內容過期」。資料夾應該是服務專用的，不要指到個人的開發工作目錄。

```bash
csarc-skypiea service-content update
```

- 只抓 `content_branch`（預設 `main`），不抓其他分支與標籤，用 `merge --ff-only` 前進。遠端不是目前的快轉（歷史被改寫，或檢出有自己的提交）、檢出不在那個分支、有未提交的變更、不是 git 檢出、抓取失敗或逾時，資料夾都不動，回報固定的原因。
- 內容 repo 的檔案不會被執行：git 用參數串列呼叫（不經 shell）、關掉 hook 路徑、不遞迴子模組、不互動詢問憑證。憑證是主機給的唯讀設定（例如部署金鑰），程式不收、不存、不印；git 的輸出不會進狀態或日誌，只留原因代碼。
- 設了 `content_interval`（秒，60 到 86400，建議 300）時，`serve` 啟動先更新一次，之後每個間隔更新一次，結束時停止；失敗或恢復時印一行，不是每次都印。沒設就不自動更新，只能手動跑 `service-content update`。有任何工作區失敗時，指令結束碼為 1。
- 過期的定義：還沒檢查過、上次檢查有失敗、或超過 3 個間隔沒有成功，都算「內容過期」。舊內容照常提供，成功一次就解除。狀態在 `ContentUpdater.status()`；S4 把它放進每個回應的 `"stale"`，S10 的畫面在它是 `true` 時顯示警告。
- 快轉不是原子替換：更新當下端點可能讀到新舊混合的檔案；每次讀檔仍都過 `visible`，不會因此多給內容。


### 頻率與每日上限（S8）

登入後服務的端點（S4、S7）每提出一個請求，先呼叫 `service_limits.Limiter.admit`；超過上限就丟出帶狀態碼與等待秒數的錯誤，端點回 429（過大 413、串流太久 408）並帶 `Retry-After`。威脅模型 T3（帳號被盜後大量下載）與 T12（大量請求）。

```toml
[service.limits]
user_per_minute = 120       # 每位使用者每分鐘的請求數
global_per_minute = 1200    # 所有使用者每分鐘的請求數
user_concurrent = 6         # 每位使用者同時進行的請求數
global_concurrent = 64      # 所有使用者同時進行的請求數
max_bytes = 104857600       # 一個回應最多的位元組數（100 MiB）
stream_seconds = 300        # 一個回應最多送多久
original_daily = 100        # 每位使用者 24 小時內最多取得幾份原文
```

```bash
csarc-skypiea service-limits show
```

- 上面是預設值，是保守的起始值，不是用量分析的結果；每個數字都可以改，超出範圍（零、負數、不是整數、超過上界）或使用者上限高於全域上限，設定檔會被拒絕並指出是哪一項。用真實的使用量調整它們。
- 只有「使用者名稱」是鍵，不依賴閘道選型；一位使用者超過上限不影響別人。被拒絕的請求不消耗任何額度，所以一個狂打請求的人用不掉全域的額度。
- 頻率是每分鐘的額度，一次最多連續用掉四分之一分鐘的量（預設每人 30 個），之後按穩定的速度回復。
- 每日上限是滾動的 24 小時，不是日曆日，也不會因為服務重啟而歸零：啟動時從稽核鏈讀回最近 24 小時已提供的原文。稽核檔有一行讀不懂就報錯，不會當成沒有用量。
- 超過上限的請求寫一筆稽核（結果 `refused`，原因 `user-rate`、`global-rate`、`user-busy`、`global-busy`、`daily-limit`、`too-large`、`too-slow` 之一）；同一位使用者同一個原因每分鐘最多寫一筆，被擋的洪水不會寫滿稽核檔。稽核寫不進去時，請求照樣被拒絕。
- 回給用戶端的訊息不含別人的名字，也不含數字。
- `service-limits show` 印出生效的上限；設了 `audit_log` 時，另外列出每位使用者最近 24 小時取得的原文數與剩餘額度。它只讀，不寫任何東西。
- 還沒做：依真實使用量調整數字。服務串流原文時不支援 Range（回整份，受 `max_bytes` 限制）；連結的 Range 由 store 處理，不經服務。

## 本機 GUI

`gui` 在本機開一個只讀的網頁，用 3D 畫出目前工作區的群島。和其他命令一樣，在筆記 repo 的根目錄跑，或用 `--notes` 指定。

```bash
csarc-skypiea gui
csarc-skypiea --notes path/to/notes gui --port 8765 --no-browser
```

- 預設由系統挑一個空的埠，再用預設瀏覽器打開。`--no-browser` 只印出網址，不開瀏覽器。按 Ctrl-C 停止。
- 左欄是目前的工作區和它的分級上限（工作區最高的等級）、依狀態分組的島（封存的預設收起來），以及整個工作區的「全部來源」「佇列」「檢查」。
- 中間是 3D 場景，照 `layout --all` 的版面畫：首頁是群島，點一座島就飛過去，看到市政廳、依街區排好的房子和島之間的橋。房子的顏色和材質表示有檔案、空屋、施工中（等人工下載）和警示；屋頂的藍色圓片是引用它的筆記數。場景裡沒有文字，標題在滑鼠移上去時顯示。
- 場景的大地照 `layout --land`（`/api/land`）畫：每張來源卡是一棟房子，位置就是資料裡的座標，依主題分街區，沒歸類的卡在環形大道內；一種狀態一組 instanced mesh，所有道路合成同一個 buffer，街區名稱以文字節點疊在畫面上。點房子，右欄顯示該張卡。島照 `layout --sky` 浮在大地上空，用煙柱連到引用的房子；舊的「文獻是島」的小島不再畫。資料不是 `schema` 2 的 land 時，不畫大地。
- 場景下面是市政廳，分頁是「來源、筆記、佇列、引用、進度」：來源依街區分組，可以搜尋和依狀態篩選；進度列出 `check` 對這座島的錯誤和警告。
- 島有報告欄位時，市政廳頁首多一行報告時間點（`as_of`）、狀態和疊建的島（可點），並多兩個分頁：「修訂」依日期列出每次修訂增減的證據與主張 ID 變化，可選一筆回看那一版的證據；「主張」列出主張、狀態（有支持、有爭議、未決）和證據，點證據在右欄顯示那張卡，「開啟」跳到引用的頁碼。沒有這些欄位的舊島不顯示這兩個分頁。畫面回看用 `/api/layout?as_of=<島>@<修訂日期>`；`layout --as-of` 還沒有時回 404，面板只顯示由修訂紀錄算出的證據並說明。
- 右欄是選中那張卡的書目、版本、檔案（含 sha256）和引用它的筆記。PDF 用瀏覽器內建的檢視器在新分頁打開，支援 Range；筆記裡的 `p.N` 直接跳到那一頁。其他類型的檔案只能下載，不在瀏覽器裡打開。
- 可以重複 `--workspace`（或用設定檔的 `default_workspaces`）一次掛載多個工作區，各自讀自己的 `path`。左欄「掛載的工作區」列出它們，選一個就讓所有讀取都來自那個工作區，每份資料都標明它的工作區（`/api/...?workspace=<名稱>`）。「主題樹」列出每個有 `topics.yaml` 的工作區；選一棵，`/api/land?tree=<名稱>` 就回那棵樹的 `layout --land`，畫面固定顯示目前的樹名。樹有 `uses` 時，必須兩邊的政策都允許讀、而且那個工作區也掛載了才顯示，否則拒絕並說明原因（預設拒絕，和命令列用同一個檢查）。掛載多個工作區時要先選「寫入目標」，沒選就不能寫入；選擇只存在這個分頁，伺服器不記。
- 編輯：右欄的卡有「主題」下拉選單（選項來自 `topics.yaml` 的主題樹，選「未歸類」就移除）和「新增子主題」；島的「修訂」分頁可新增修訂（日期是儲存當天，由伺服器記錄；增減的證據一行一筆，格式 `v:作者年份@標籤#頁碼`），「主張」分頁可新增主張、改狀態、附支持或反對的證據（卡版本與頁碼）、撤回；頁首可選一座舊島設定疊建，成環時顯示錯誤。每個表單送一個 `POST /api/write/<端點>`（見下方安全設計），沒有工作區名稱時按鈕是灰的。每次儲存後頁面列出改了哪些檔案，並提醒用 git 提交再開 PR；畫面沒有提交、推送或開 PR 的按鈕。寫入失敗時顯示伺服器給的原因，畫面資料不變。`topics.yaml` 裡的 YAML 註解會保留；改不動又不想弄丟註解時，會拒絕寫入並請你手改。
- 過時的島：島的市政廳頁首在島有新文獻時多一個黃色標記「自 r<N> 以來有 <M> 張新文獻」，點開看清單（點卡名在右欄看那張卡）；左欄的島名旁和場景裡浮島的名字前也有 ● 與張數。「開新一版」按鈕切到「修訂」分頁，把新文獻的版本 ID 預先填進「增加的證據」，按「儲存修訂」才寫入，走和一般修訂相同的 `island-revise`（同一個 `question`、新增一筆修訂、`as_of` 更新）；不會自動改主張，也不呼叫任何語言模型。資料來自 `/api/stale`。
- 瀏覽器不支援 WebGL 時只顯示清單；場景裡能做的事，在清單裡都能做。
- 伺服器只用 Python 標準庫，前端是 ES module 加 import map，不需要建置，也不加新的依賴。

手動驗證大地（開真實筆記 repo 的 GUI）：

1. 場景裡有一塊綠色大地，市政廳在中心，環形大道在市政廳外圈，街區的道路向外分岔；每個街區的終點有主題名稱。
2. 房子的數量等於 `layout --land` 輸出的 `houses` 數；挑一張卡，滑鼠移上去顯示卡名與狀態，點下去右欄顯示該卡。
3. 加一張新卡後重開 GUI：舊的房子位置不動。
4. 卡名或主題名含 `<script>` 這類文字時，畫面上原樣顯示為文字，不會執行。
5. 1000 張卡的工作區可以順暢捲動與旋轉。
6. 舊的島仍在大地旁邊，點島與點島上的房子照舊。

發布 demo（[設計](docs/adr/publish-the-public-demo.md)；demo 放在 Cloudflare Access 之後，不對外公開，內容仍只有公開層。建立 release、Worker、Access 應用程式與部署 token 都要擁有者另外授權，這些指令不建立它們，也不檢查登入是否生效）：

1. `csarc-skypiea --notes <筆記 repo> demo preview --out <新資料夾>`：從乾淨、和遠端預設分支最新 commit 相同的 checkout 匯出，列出放行項目與 `export-manifest.json` 的 SHA-256。輸出資料夾要在任何 git 工作目錄之外。沒有放行的公開島就拒絕。
2. 看過匯出的內容後，`demo pack --export <那個資料夾> --out <檔名>.tar --notes-file <檔名> --tool-commit <工具的完整 commit SHA>`：從匯出清單產生 `manifest.json`，打包成 tar，印出 tar 的 SHA-256。`--notes-file` 寫出的四行要原樣放進 release 說明。
3. 擁有者授權後，自己在私有內容 repo 建立不可變的 release，只放這一個 tar。
4. `demo check --tag <tag> --sha256 <tar 的 SHA-256> --repository-id <內容 repo 的 ID>`：只檢查，不發布。
5. `demo publish` 加同樣三個值與 `--apply <你的部署程式>`：重跑同樣的檢查，要你在終端機輸入 tag，再執行部署程式，唯一的參數是驗證過的靜態檔資料夾。部署設定與 token 由那個程式處理，放在本 repo 之外。套用後確認沒有登入時打不開首頁與 `data/` 檔。用 `python3 scripts/demo_login_check.py` 檢查：位址設在 `CSARC_DEMO_URL`，`demo preview` 的匯出資料夾設在 `CSARC_DEMO_EXPORT`；它不帶任何憑證要求首頁與每個 `data/` 檔，結束碼 0 才算通過。

任何檢查失敗都不會執行部署程式，沒有略過檢查的參數。需要已登入的 `gh`；內容 repo 的 `origin` 要指向 github.com。commit 裡有連結或 submodule 時拒絕。

手動驗證唯讀 demo（用假資料匯出，再用瀏覽器開；尚未用真實瀏覽器逐項看過的項目請在這裡補記）：

1. `csarc-skypiea export-public --out site`，在 `site` 資料夾跑 `python -m http.server`，開 `http://127.0.0.1:<埠>/`。
2. 頁首有「唯讀 demo」、「資料產生日期：YYYY-MM-DD」與「完整內容在登入服務」；看得到大地（房子與路）和公開的島。
3. 畫面沒有任何寫入、編輯、加入文獻的按鈕或表單；開發者工具的 Network 只有對 `data/*.json` 與頁面本身的 GET，沒有 `/api/` 也沒有 POST。
4. 點房子看卡、點島看島與主張、點島的筆記看全文；沒有放行原文的版本寫「原文在登入服務」，沒有連結或檔案名稱。
5. 卡名或島名含 `<script>` 這類文字時，原樣顯示為文字，不會執行。
6. 刪掉 `site/data/land.json` 重新整理：頁首仍有標記，並顯示「找不到資料：data/land.json」。

手動驗證過時的島（還沒有在瀏覽器裡測過，請在真實筆記 repo 上看一次）：

1. 在真實筆記 repo 再加一張歸入 `prompt-isolation` 的卡，`csarc-skypiea island stale` 列出 `pi-defense` 有 1 張新文獻。
2. 開 GUI：左欄 `pi-defense` 旁有 ● 與「1 張新文獻」，場景裡浮島名字前有 ●，市政廳頁首有黃色標記，點開看到那張卡。
3. 按「開新一版」：切到「修訂」分頁，「增加的證據」已填好那張卡的版本；儲存後 `as_of` 更新、標記消失、主張沒有變。
4. 已歸檔的島沒有標記；卡名含 `<script>` 這類文字時原樣顯示為文字。

手動驗證換主題樹後的重排（開真實筆記 repo 的 GUI，至少掛載兩個有 `topics.yaml` 的工作區；尚未用瀏覽器實測）：

1. 左欄選另一棵主題樹：頁面不重新載入，大地照新樹重排，畫面固定顯示新的樹名。
2. 島到房子的每條線都落在新大地上那間房子的位置；新樹沒有的卡，線消失（同 `layout --sky` 的「找不到」計數）。
3. 換回原本的樹：大地與連線回到和原本完全相同的位置（同樣輸入、同樣結果）。
4. 被拒絕的主題樹顯示原因，畫面仍是原本的樹；換工作區或寫入目標時仍會重新載入頁面。

GUI 的資料和 CLI 相同：每個 API 呼叫的都是 CLI 用的同一個函式，回傳的 JSON 和對應命令的 `--json` 逐欄相同，分級規則也一樣。

| API | 等同的命令 |
| --- | --- |
| `/api/workspace` | `workspace --json` |
| `/api/islands` | `island list --all --json` |
| `/api/stale` | `island stale --json` |
| `/api/island/<島代號>` | `island show <島代號> --json` |
| `/api/inventory[?island=<島代號>]` | `inventory [--island <島代號>] --json` |
| `/api/queue[?island=<島代號>]` | `queue [--island <島代號>] --json` |
| `/api/topics` | `topics --json` |
| `/api/check` | `check --json` |
| `/api/layout` | `layout --all` |
| `/api/land` | `layout --land` |
| `/api/sky[?as_of=<島>@<修訂>]` | `layout --sky [--as-of <島>@<修訂>]` |

`/api/layout?as_of=<島>@<日期>` 在 `layout --as-of` 進來前一律回 404。

只有右欄的卡片詳細資料（`/api/card/<卡 ID>`）沒有對應的命令。

手動驗證浮空島（開真實筆記 repo 的 GUI）：

1. 預設鏡頭下，大地在下、島高高浮在大地邊緣上方：島的數量等於 `layout --sky` 輸出的 `islands` 數；每座島有名稱標籤，位置與大小就是輸出的 `center`、`radius`、`height`。島明顯比大地小、大小隨引用的卡數變大，島之間不相連成一塊，大地的房子與街區沒有被島遮住。預設鏡頭站在島群的另一側（島集中在大地一側時），所以每座島都在大地後方上空，沒有一座壓在大地前面；按「回到群島」會回到同一個方位。
2. 島到它引用的每間房子有一條橘線；疊建（builds-on）的島之間有一座橋，新島比舊島高。
3. 點島：右欄打開那座島的報告（與從清單點島相同）。
4. 在「修訂」分頁按「回看這一版」：大地和房子的位置不動，島、連線和被引用的房子（金色圈）換成那一版的樣子；按「回到目前」或換島後還原。
5. 島名或主張含 `<script>` 這類文字時，畫面原樣顯示為文字，不會執行。
6. 舊格式的筆記 repo 照常開啟；場景只畫大地與浮空島，不再畫舊的「文獻是島」的小島（清單視圖與舊指令不變）。
7. 換主題樹讓大地重排、島跟著連線：見下方「手動驗證換主題樹後的重排」。

手動驗證煙霧（開真實筆記 repo 的 GUI，煙霧尚未在瀏覽器實測）：

1. 每座島引用的房子升起一縷灰煙，向上匯到島底下；引用證據越多（`weight` 越大），煙越濃（粒子越多）。
2. 點一座島（場景或左欄清單）：它的煙加亮，其餘變淡；點大地上的房子：引用它的島的煙加亮；按「回到群島」還原。
3. 在「修訂」分頁按「回看這一版」：只有那一版已引用的房子升煙，之後新增的不升。
4. 按工具列的「關閉煙霧」：煙消失，回到 #162 的連線；再按「開啟煙霧」回來。
5. 1000 張卡、50 座島仍可順暢旋轉（煙全部合併成一個 Points buffer）。

手動驗證大地的縮放、標籤與島的篩選（開真實筆記 repo 的 GUI；這一版只跑過自動測試，還沒有在瀏覽器裡驗過）：

1. 滾輪縮放大地：遠看只有街區名；拉近後每張卡的房子上方才出現「作者 年份 短標題」，標籤依距離淡入淡出，彼此不重疊，同時最多 40 個。
2. 點房子標籤：右欄顯示那張卡。點街區名：鏡頭飛到那個街區，右欄顯示街區名與卡數。
3. 左欄「篩選島」：取消「已封存」或「長期」，對應的島、它的連線與橋一起消失；大地的房子和街區不動。選一個主題只留下引用該主題的島。
4. 卡名或作者含 `<script>` 這類文字時，標籤原樣顯示為文字，不會執行。
5. 1000 張卡的工作區縮放仍然順暢：標籤只畫在視野內且近距離的房子。
6. 街區名、島名和房子標籤用同一條規則避讓：任兩個標籤都不互相蓋住，也不超出場景邊界。把鏡頭拉到前排、縮窄視窗（例如 800 px 寬），標籤靠近邊緣時往內靠，放不下的被隱藏，不被切掉。選了一座島後，它的名稱在撞到別的名稱時優先留下。這一條已在瀏覽器用真實資料驗過一次（預設鏡頭、拉近、窄視窗）。
7. 把視窗縮到 860 px 以下（例如 520 px、375 px）：版面改成一欄，場景在最上面，工作區和詳細資料接在下面；場景有畫出來，沒有橫向捲軸。寬視窗（860 px 以上）仍是左中右三欄，沒有變。這一條已在瀏覽器用真實資料驗過一次（1280、520、375 px）。

手動驗證清單（島的報告、修訂與主張）：

1. 在真實筆記 repo 跑 `csarc-skypiea gui`：舊格式的島都能打開，沒有「修訂」「主張」分頁，頁首沒有報告時間點。
2. 用 `island revise`、`island claim` 給一座島加修訂與主張後重新整理：頁首顯示報告時間點、狀態和疊建的島，多出兩個分頁。
3. 「修訂」：日期由舊到新，每筆列出增減的證據和主張 ID；按「回看這一版」顯示那時的證據，再按「回到目前」。
4. 「主張」：狀態與 `island show` 相同；點證據，右欄顯示那張卡；「開啟」在新分頁跳到引用的頁碼。
5. 疊建的島名可點，點了切到那座島；島不存在時按鈕是灰的。
6. 把主張文字改成含 `<script>` 的一行：頁面照字顯示，沒有執行。

手動驗證清單（在畫面上編輯）：

1. 用一份筆記 repo 的複本跑 `csarc-skypiea gui`，點一張還沒歸類的卡：右欄選一個主題、按「儲存主題」。頁面列出 `topics.yaml`，並提醒用 git 提交；`git diff` 只改了那張卡的一行，檔案裡的註解都還在。
2. 在右欄新增一個子主題，再把那張卡改放進去：來源分頁的街區照新的主題樹重排。
3. 開一座島的「修訂」分頁，在「增加的證據」填一筆 `v:…@…#頁碼`、儲存：多一筆今天日期的修訂，列出 `islands/<代號>/island.yaml`。
4. 開「主張」分頁，新增一個主張並附一筆支持的證據；再改它的狀態、再附一筆反對的證據。
5. 對一座島設定疊建到另一座島，再反過來設一次：第二次顯示成環的錯誤，檔案沒變。
6. 在主張文字填 `<script>alert(1)</script>`：頁面照字顯示，沒有執行。
7. 全部做完後在筆記 repo 跑 `csarc-skypiea check`：通過；用 `git status` 確認只有上面列出的檔案有變動，GUI 沒有提交任何東西。

### 新檔案與同步

把 PDF 直接放進工作區的本機 store 資料夾（`blobs/`、`derived/` 以外的任何位置，可以有子資料夾）。開「文獻」畫面時，「新檔案與同步」會列出：

- 新檔案：沒有來源卡的檔案，顯示相對於 store 資料夾的名稱、大小和雜湊；內容相同的檔案算一筆。`blobs/` 裡沒有任何卡引用的檔案列成「孤兒 blob」。不是 PDF 的檔案只列出來，不能收錄。
- 收錄：填標題、作者、年份和分級，按「收錄」。檔案先以雜湊寫進接受該分級的主要 store，每個 store 都讀回驗證，之後才寫來源卡；任何一步失敗都不會留下卡。分級只列出至少一個主要 store 接受的等級，由使用者選，工具不猜；檔案只寫進接受該分級的主要 store，選單旁邊會寫出各分級不會寫進哪些 store；接受該分級的 store 打不開時整個收錄失敗並指出它。原本放進來的檔案不移動、不刪除。同雜湊的檔案已有卡時拒絕。
- 待同步：版本的檔案只在部分主要 store（只算接受該卡分級的 store）時顯示，「補齊」把它複製到缺的 store 並驗證。連不上的 store 會列出來，不會讓整頁失敗。
- 每次收錄和同步都在筆記 repo 的 `audit/intake.jsonl` 加一行（時間、動作、卡、雜湊、寫了哪些 store）；GUI 只改 `sources/` 和這個檔案，不執行 git，要自己提交。掃描不跟隨符號連結，不讀隱藏檔，回應裡不含本機絕對路徑。

手動驗證清單（新檔案與同步，已在瀏覽器用複本驗過一次）：

1. 用有兩個主要 store 的設定跑 `csarc-skypiea gui`，在第一個 store 資料夾放一個新 PDF：文獻畫面列出它，標題從 PDF 讀來。
2. 填作者、年份、按「收錄」：畫面顯示完成，列表少一筆，`sources/` 多一張卡，兩個 store 都有檔案，`audit/intake.jsonl` 多一行，原檔還在。
3. 另一個 store 缺的版本顯示「待同步」，按「補齊」後消失，audit 多一行 `sync`。
4. 資料夾裡放一個指向別處的符號連結：畫面顯示「沒有讀取」，沒有列出那個檔案。
5. 有一個主要 store 的分級上限比工作區最高等級低時，新檔案那列的分級選單旁邊寫出不能選的分級和擋下它的 store，內容和「位置」畫面的「分級限制」一致。

### 位置

左邊「位置」畫面說明資料實際放在哪裡，只讀、不改任何檔案：

- 筆記 repo 的完整路徑，以及遠端網址（從 `.git/config` 讀，GUI 不執行 git；網址裡的使用者名稱和密碼會先去掉）。
- 每個 store 的種類、本機路徑，或 S3 的 endpoint 加 bucket、分級上限、是否為主要 store、有沒有成功開啟。
- 快取的路徑、已用量和上限。
- 分級限制：哪些分級所有主要 store 都接受（收錄只能選這些），哪些被哪個 store 的上限擋下。這裡看的是設定的上限，所以連沒有開啟的主要 store 也算。
- 每張卡每個版本的檔案在哪些 store：只在本機、只在線上、兩邊都有，或沒有檔案；連不上的 store 會列出來。

憑證只顯示放在 `keychain` 還是 `env`，不顯示項目名稱、變數名稱或內容。路徑和網址只在本機 GUI 顯示：這個畫面不進 `export-public`，也不寫進任何檔案。

手動驗證清單（位置）：

1. 設定一個本機 store 加一個 S3 store（分級上限比工作區最高等級低），跑 `csarc-skypiea gui`，開「位置」。
2. 筆記 repo、兩個 store、快取都有列出；S3 那行顯示憑證在 `keychain` 或 `env`，頁面上找不到項目名稱或密碼。
3. 「分級限制」列出被 S3 上限擋下的分級；「收錄新檔案可選」不含它們。
4. 一張只在本機 store 有檔案的卡顯示「只在本機」。

安全設計（只給自己這台電腦用）：

- 只綁 `127.0.0.1`，其他電腦連不到。
- 每次啟動產生一個新的 token，放在打開的網址裡，只能用一次。第一次請求換成 `HttpOnly`、`SameSite=Strict` 的 cookie，再轉到首頁；轉址只用固定的首頁，不放請求裡的任何內容。沒有有效 token 或 cookie 的請求一律拒絕，所以其他網頁無法透過瀏覽器讀取資料。
- `Host` 標頭不是 `127.0.0.1:<埠>` 或 `localhost:<埠>` 的請求一律拒絕，擋 DNS rebinding。
- 每個回應都帶 Content-Security-Policy：只允許同源的資源，inline script 只允許 import map 的 sha256。執行時不連任何外部網址。
- 第一版只讀：`GET` 以外的方法一律拒絕。GUI 不改筆記 repo 和 store，也不執行 git。
- 只提供來源卡列出的檔案，而且第一次讀時和 `store get` 一樣檢查 sha256；遠端 store 的檔案經過本機快取。
- 伺服器不記錄請求，因為請求行可能帶著 token。
- 留下的風險：啟動時 token 會印在終端機上，`gui` 也會把網址傳給開瀏覽器的程式，所以同一台電腦上的其他程式可能看得到。這個 GUI 假設電腦只有你一個人用；token 只能用一次，第一次請求就換成 cookie，之後拿到 token 也打不開。
- 伺服器出錯時，頁面只顯示一般的錯誤訊息，細節印在執行 `gui` 的終端機上，因為錯誤訊息可能帶著本機路徑。

3D 場景用 [Three.js](https://threejs.org/) 0.187.0（MIT 授權）。只 vendor 用得到的檔案，放在 [`src/csarc_skypiea/gui/static/vendor/three/`](src/csarc_skypiea/gui/static/vendor/three/)，旁邊有它的 `LICENSE` 和 `manifest.json`（版本、npm 來源網址、每個檔案的 sha256）。測試檢查檔案和清單一致；換版本時，在同一個 PR 更新檔案、清單和 sha256。

## 推送前檢查內部資訊

本 repo 公開，push 前用 [`scripts/scrub_gate.py`](scripts/scrub_gate.py) 檢查每個 commit 新增的行、檔名與 commit 訊息。它擋下本機絕對路徑、私有 IP、內部主機名稱（例如 `internal`、`lan`、`local`、`ts.net` 結尾），以及禁用字串清單裡的字。

每個 clone 設定一次 pre-push（需要支援 `hook.<name>.event` 的 Git）：

```bash
git config hook.skypiea-scrub-gate.event pre-push
```

```bash
git config hook.skypiea-scrub-gate.command "scripts/scrub_gate.py --pre-push"
```

禁用字串清單本身是內部資訊，不放進 repo。一行一個字，不分大小寫，`#` 開頭是註解。gate 依序讀 `--denylist <路徑>`、環境變數 `SKYPIEA_SCRUB_DENYLIST` 指的檔案，最後是 `$XDG_CONFIG_HOME/csarc-skypiea/scrub-denylist`（未設定時是 `~/.config/csarc-skypiea/scrub-denylist`）；`SKYPIEA_SCRUB_TERMS` 可再加一行一個字。清單放在 repo 裡會直接失敗。沒有清單時只跑通用規則。命中清單時只印第幾個字，不印字本身。

CI 的 `ci` workflow 也跑同一支檢查，範圍是 PR 相對 base 新增的 commit。

內容一 push 到公開 repo 就公開了，CI 只能事後補抓，所以 push 前的本機檢查才是主要防線。
