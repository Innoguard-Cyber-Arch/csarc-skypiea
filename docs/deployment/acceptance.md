# 上線前的端到端驗收清單

這份清單把 [#246](https://github.com/Innoguard-Cyber-Arch/csarc-skypiea/issues/246) 的每一項寫成操作、預期結果與確認方式。設定與處置的細節見 [login-service](login-service.md)。

- 先在測試部署用假資料跑一遍，結果記在 Issue；擁有者看過記錄並回答之後才上線。
- 這個 repo 是公開的。清單不寫真實的主機、網域或人名；實際環境的位址與記錄放在內部追蹤。

## 檢查腳本

`scripts/acceptance_check.py` 跑得動程式能判斷的項目。只需要 Python 標準函式庫，只送 `GET`，不跟隨轉址。輸出只有檢查名稱、角色、狀態碼與數量，不含位址、權杖、帳號或內容。

```sh
python3 scripts/acceptance_check.py
```

| 環境變數 | 說明 |
| --- | --- |
| `CSARC_ACCEPTANCE_URL` | 必要。成員用的位址，`https://` 加主機名稱 |
| `CSARC_ACCEPTANCE_TOKEN_ADMINS`、`_DEVELOPERS`、`_TESTERS`、`_USERS` | 各角色測試帳號的 Access 權杖，以 `cf-access-token` 標頭送出。可用 `cloudflared access token -app=<位址>` 取得 |
| `CSARC_ACCEPTANCE_ROSTER` | 名冊檔的副本，取其中的 `[roles.<角色>]` 當預期的等級上限 |
| `CSARC_ACCEPTANCE_DIRECT_URL` | 只在服務主機上設：服務本身的回環位址 |
| `CSARC_ACCEPTANCE_AUDIT_LOG` | 只在服務主機上設：稽核鏈檔 |
| `CSARC_ACCEPTANCE_SERVICE_LOG` | 服務日誌匯出的檔案 |
| `CSARC_ACCEPTANCE_EXPECT_STALE` | `true` 或 `false`：現在回應的 `"stale"` 應該是什麼 |
| `CSARC_ACCEPTANCE_RATE_REQUESTS` | 要做限制檢查時才設：最多送幾次請求。用完的帳號會被暫時擋住 |

權杖等同該帳號的登入。只放在環境變數，不要寫進檔案、指令列參數或 Issue，跑完就清掉。

結束碼：`0` 全部通過；`1` 有檢查失敗；`2` 設定錯；`3` 沒有失敗但有略過。略過的項目沒有驗到，要補設定再跑，或在記錄裡寫明改用什麼方式確認。最高角色沒有看不到的內容，所以 `hidden` 對它一定略過；只有這一項略過時，其他項目算通過。

在主機以外跑一次，在服務主機上（加上後四個「主機」變數）再跑一次。

## 假資料

`scripts/acceptance_fixtures.py` 在一個新的空資料夾寫出虛構的內容、名冊與一份非公開原文，讓最高角色以外的每個角色都有看不到的東西：

```sh
uv run python scripts/acceptance_fixtures.py --out <資料夾> --member admins=<測試帳號> --member users=<測試帳號>
```

- `--member <角色>=<電子郵件>` 換成各角色測試帳號的位址（四種角色都要給）；沒給的用 `example.test` 的假位址。填了真位址的名冊不要放進任何公開的 repo。
- `--workspace` 是名冊裡的工作區名稱，預設 `acceptance`，要和設定檔的工作區相同。
- `content/` 當工作區的內容資料夾，`roster.toml` 當名冊。要一起驗內容更新時，把 `content/` 放進一個有遠端的 git repo。
- 原文用 `csarc-skypiea store put <資料夾>/original-private.txt --level private` 放進 store。
- 假資料只有一個工作區；畫面的工作區切換要另外掛第二個工作區才驗得到。

## 清單

「腳本」欄寫的是輸出裡的檢查名稱；`手動` 表示要人做。

### 身分與內容

- [ ] **沒有登入打不開**（腳本 `no-login`）。操作：不帶權杖要求首頁、`/api/me`、`/api/workspaces`、`/health`。預期：401、403 或轉到登入頁。
- [ ] **角色篩選**（腳本 `identity`、`ceilings`、`levels`、`hidden`）。操作：四種角色各用一個帳號讀每個工作區。預期：看到的最高等級和名冊一致；較高角色看得到而自己看不到的卡、筆記、島與原文，回應和不存在的完全相同，清單與版面裡也沒有它的識別。確認：測試資料要讓每個角色（最高的除外）都有看不到的東西，否則 `hidden` 會略過。
- [ ] **偽造標頭**（腳本 `forged-headers`）。操作：非管理者經閘道送出自帶的 `X-CSARC-Role: admins` 與別人的電子郵件。預期：仍是自己的身分，或被拒絕。被拒絕時代表標頭到了服務，另外檢查閘道是否刪除客戶端的 `X-CSARC-*` 標頭。
- [ ] **不經閘道直接連**（腳本 `direct`、`audit direct`，主機上）。操作：直接連服務，分別不帶標頭、帶偽造的管理者標頭、帶未知角色。預期：都是 401，稽核鏈各多一筆拒絕。`trusted-headers` 模式下偽造的標頭會通過，這一項會失敗；經 Access 的部署要用 `cloudflare-access`。

### 原文

- [ ] **取得非公開原文並留稽核**（腳本 `original`、`audit original`）。預期：302 到短期連結（帶 `Cache-Control: no-store`），或 200 且內容雜湊相符；稽核鏈多一筆 `served`。之後在主機上跑 `csarc-skypiea service-audit verify --anchors <錨點檔>`，結束碼 0。
- [ ] **稽核不可寫時拒絕原文**（手動）。操作：暫時拿掉服務帳號對稽核鏈檔的寫入權限，要求一份原文。預期：503，沒有連結也沒有內容。做完恢復權限並確認原文可取得。
- [ ] **從畫面下載**（手動）。操作：登入後在卡片上點「原文」連結，在真實 store 上下載。預期：拿到檔案，稽核鏈有對應紀錄，`service-audit verify` 通過。
- [ ] **連結不外洩**（腳本 `no-link`，加手動）。預期：稽核鏈、服務日誌裡沒有短期連結。手動確認閘道、CDN 與代理不快取原文端點的回應，閘道日誌與存取日誌沒有 302 的 `Location`。

### 畫面

- [ ] **真實環境走一遍**（腳本 `page policy`、`no-service-cookie`，加手動）。操作：有多個工作區的帳號經 Cloudflare Access 登入（不是本機的轉送程式），在畫面切換工作區。預期：頁面、檔案與讀取都正常；每個工作區的內容與等級上限和設定一致；瀏覽器主控台沒有政策違規；除了 Access 自己的 `CF_` cookie 之外沒有 cookie；看不到被隱藏的內容。

### 限制、更新與處置

- [ ] **頻率與每日上限**（腳本 `rate-limit`、`audit rate-limit`；每日上限手動）。預期：超過時回 429 與 `Retry-After`，稽核鏈有被擋的紀錄。
- [ ] **內容更新失敗與恢復**（腳本 `stale`，加手動）。操作：在有設內容更新的環境讓更新失敗。預期：回應帶 `"stale": true`，畫面顯示「內容過期」，舊內容還在。讓更新成功一次，警告消失。兩個狀態各跑一次腳本。
- [ ] **停止服務演練**（手動）。照 login-service 的〈事後處置〉停止對外提供再恢復。記錄時間。
- [ ] **金鑰更換演練**（手動）。照〈store 金鑰可能外洩〉更換。預期：新金鑰可用、舊金鑰失效。記錄時間。
- [ ] **稽核鏈壞掉演練**（手動）。在稽核鏈的副本上改一行，照〈稽核鏈壞掉〉處理。預期：`verify` 回 1 並指出行號。記錄時間。

| 演練 | 開始到完成的時間 | 日期 |
| --- | --- | --- |
| 停止服務 | | |
| 金鑰更換 | | |
| 稽核鏈壞掉 | | |

### 部署端

- [ ] **store 金鑰的來源與範圍**（手動）。預期：只來自主機的祕密儲存；唯讀且限單一 bucket（用它寫入或列出其他 bucket 會被拒絕）；設定檔範例、回應、日誌與稽核鏈裡都找不到。
- [ ] **定期工作跑過**（手動）。預期：稽核錨點與每日檢查各在排程上至少跑過一次，看排程紀錄與內容 repo 的 `audit/`。
- [ ] **依賴更新**（手動）。預期：沒有未處理的依賴更新 PR；有的話明列為接受的風險。
- [ ] **測試部署的記錄已由擁有者看過並回答**（手動）。
