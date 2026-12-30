# 文件分級與分享標記

- **狀態：**Accepted
- **日期：**2026-12-07
- **來源 Issue：**[Issue #1](https://github.com/Innoguard-Cyber-Arch/csarc-skypiea/issues/1)
- **實作 PR：**[PR #2](https://github.com/Innoguard-Cyber-Arch/csarc-skypiea/pull/2)

## 問題與限制

- 文件要分級（2026-12-07 確認）。
- 團隊工作區的分級名稱和規則要依擁有者組織的正式資料分級政策，本套件不自己發明。
- 跨工作區交換時，要有一套雙方都看得懂的標記。

## 決定

分級分成兩個軸，兩個都要標：

1. **機密等級**：每個工作區自己定義一組有順序的等級。
   - 團隊工作區：照擁有者組織的正式分級。
   - 自己的工作區：預設四級：`public`（公開）、`personal`（個人）、`private`（私密）、`secret`（機密）。
2. **分享標記**：用 TLP 2.0（FIRST，2022），因為資安圈本來就在用：
   - `TLP:CLEAR`：可以公開
   - `TLP:GREEN`：可以分享給社群，但不公開
   - `TLP:AMBER`：只能分享給自己組織和需要知道的人
   - `TLP:AMBER+STRICT`：只限自己組織
   - `TLP:RED`：只限在場的人
   - 跨工作區交換時，只看這個標記。

**要標的對象**：作品、版本、檔案、筆記都要標。

- 沒標的，一律當成該工作區的最高等級，加上 `TLP:RED`。
- 筆記的等級可以比它引用的文件高，但不能比較低。`check` 會擋。

**怎麼執行**：

- store 有分級上限，超過上限就不寫入（見 [file-and-note-dual-track-storage](file-and-note-dual-track-storage.md)）。
- **依分級選 store**（Issue #216，2026-12-30）：檔案只寫到「主要且接受該分級」的 store（`store put`、`fetch`、`scan`、GUI 收錄）；補齊（`fetch --missing`、GUI 待同步）也只補到這些 store，不接受的 store 不算缺。沒有任何 store 接受時拒絕，訊息列出每個主要 store 的上限；接受的 store 打不開時整個寫入失敗並指出它。不更動任何 store 的 `max_level`，非主要 store 只讀。這會改變分級邊界：以前「有一個 store 不收就整個拒絕」，現在高分級檔案可以只存在於上限夠高的 store。威脅模型與控制見 [route-by-level](../threat-models/route-by-level.md)。
- 交換層只送出 TLP 標記允許的項目（見 [cross-workspace-exchange-and-audit](cross-workspace-exchange-and-audit.md)）。
- RAG 知識庫有分級上限，超過上限就不收（見 [rag-interface](rag-interface.md)）。
- 城邦圖、匯出檔等衍生的產物，標它所包含項目中最高的等級。

ownership 與驗證：索引層的維護者負責。測試涵蓋：沒標的預設最高；筆記等級比引用低時被擋；超過上限時被拒絕；高分級只進接受它的 store，補齊不把高分級放進低上限的 store（`tests/test_routing.py`）。

## Unresolved

- 團隊工作區的正式分級名稱，以及每一級可以在哪些裝置上打開，都還沒定。
- 交換層還沒實作，所以「交換層只送出 TLP 標記允許的項目」還沒有程式可以驗證（2026-12-10 檢查）。

## 評估過的替代方案

- 只用一個軸：一個組織的機密等級，沒辦法直接拿到別的工作區用；只用 TLP，又無法表達組織內部的分級。
- 所有工作區共用一組自訂等級：會和各組織的正式政策衝突。
- 不分級，只靠工作區隔離：做不到需求裡的交換與組合，因為交換時需要逐項判斷能不能給。

## 重新評估條件

- 團隊的擁有者組織提供正式分級後，把那個工作區的等級寫進設定與測試。
- 如果 TLP 改版，跟著更新。
