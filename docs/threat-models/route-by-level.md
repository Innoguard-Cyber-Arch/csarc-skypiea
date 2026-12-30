# 威脅模型：依分級把檔案寫到接受它的 store

## 範圍與日期

- 功能：寫入檔案時，只寫到每一個「主要且接受該分級」的 store（`store put`、`fetch`、`scan`、GUI 收錄），補齊（`fetch --missing`、GUI 待同步）也只補到這些 store。
- Issue：[#216](https://github.com/Innoguard-Cyber-Arch/csarc-skypiea/issues/216)。分析日期：2026-12-30。
- 不涵蓋：改動任何 store 的 `max_level`（那是資料分級的決定）、讀取路徑、RAG 與匯出的分級過濾、S3 傳輸安全。

## 資產

- 高分級的原檔與其衍生檔：被不該看到的人取得就是外洩。
- 每個 store 的 `max_level`：它代表「這個位置可以放到哪一級」的承諾，被繞過就等於分級失效。
- 寫入的完整性：悄悄少寫一份，會讓使用者以為已備份。

## 信任邊界與資料流

- 檔案（本機資料夾、下載、掃描資料夾）-> 工具判斷該檔分級（卡上的 `classification`，或 `--level`，沒標就是最高）-> 路由器選出接受該分級的主要 store -> 各 store 的 `put` 再檢查一次 -> 寫入。
- 跨越邊界的地方是「路由器 -> 線上 store」：上限較低的 store 通常是線上或共用的位置。
- 以前的規則是「每個主要 store 都要接受，否則整個拒絕」，所以錯誤只會讓寫入失敗。新規則允許高分級只進一部分 store，所以選錯 store 會直接外洩，風險從「可用性」變成「機密性」。

## 威脅

| 威脅 | STRIDE | 進入點 |
| --- | --- | --- |
| 路由判斷寫錯（比較方向、等級順序），高分級檔案進了低上限的 store | Information disclosure | 路由器、各寫入路徑 |
| 某個寫入路徑繞過路由器，直接寫所有主要 store | Information disclosure | `fetch`、`scan`、`store put`、GUI 收錄、補齊 |
| 補齊把高分級檔案複製到上限較低的 store | Information disclosure | `fetch --missing`、GUI 待同步 |
| 接受該分級的 store 打不開，工具略過它，少寫一份卻回報成功 | Tampering（完整性） | 路由器開 store |
| 檔案沒標分級，被當成低分級 | Information disclosure | `store put` 沒給 `--level` |
| 非主要 store 被當成寫入目標 | Information disclosure | 路由器選 store |
| 未知的等級名稱被當成最低 | Information disclosure | `--level`、卡上的 `classification` |

## 現有控制

- 單一路由器 `csarc_skypiea.store.routing`：只選 `primary = true` 且等級順序不高於 `max_level` 的 store；沒有任何 store 接受時拒絕，訊息列出每個主要 store 的上限；未知等級直接拒絕。
- 第二道檢查：每個 `ContentStore.put_*` 與 `put_everywhere` 仍呼叫 `check_level`，路由出錯時 store 自己也不收。
- 沒標分級的檔案視為工作區最高等級（`store put` 在路由前就解析成最高等級）。
- 路由器只開接受該分級的 store；其中任何一個打不開，整個寫入失敗並指出 store 名稱，寫入前就失敗，不會留下部分寫入。
- 補齊只對接受該分級的主要 store 檢查與寫入；沒有 store 接受時什麼都不補。
- 非主要 store 永遠不收寫入，也不補齊。
- 測試：`tests/test_routing.py::test_a_store_never_receives_a_level_above_its_limit`（`put`、`fetch`、GUI 收錄 × 三個等級）、`test_scan_writes_only_to_accepting_stores`、`test_backfill_never_puts_a_high_level_into_a_low_limit_store`、`test_sync_never_puts_a_high_level_into_a_low_limit_store`、`test_a_level_no_store_accepts_is_refused_with_every_limit`、`test_an_unopenable_store_that_accepts_the_level_fails_the_write`。

## 殘餘風險與處置

- 卡上分級標錯（標太低）：高分級檔案會被合法地寫進低上限的 store。這是資料分級的錯誤，不是路由的錯誤；`check` 與人工審查負責，路由器不猜。降低：沒標一律最高、GUI 收錄不預設分級。
- 新增的寫入路徑若沒走路由器：由本威脅模型和 `put_everywhere` 的第二道檢查降低，審查新寫入路徑時要對照本檔。
- 使用者可能不知道高分級檔案只有一份（只在一個 store）：GUI 的收錄選單與位置畫面會列出各分級不寫入哪些 store。接受，理由是這正是分級的目的；備份由接受該分級的 store 自己負責。
- 處置的核准人：@matheme-justyn（Issue 負責人）。

## 審查者與審查日期

- 待審查；審查者帳號與日期在 PR 審查時補上。
