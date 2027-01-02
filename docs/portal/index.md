# csarc-skypiea

Research notes toolkit: content-addressed files, git-reviewed notes, workspaces, exchange audit and a city-state map

## 這份說明

- 這個資料夾 `docs/portal/` 是本專案給使用者看的說明，由本專案維護。
- 本專案向 csarc-devops 登記說明後，這裡的頁面會出現在 csarc-devops 入口網站的外部文件區；每次發布正式版且說明有變時同步更新。
- 只寫主要語言，格式是 CommonMark 加 GFM 表格；頁面之間用相對連結，圖片只收 PNG、JPEG、WebP。
- 新增頁面時，把它加進 `portal.json` 的 `pages`；CI 不檢查這個資料夾，送出前執行 `./.csarc/scripts/check-portal-docs` 檢查格式與大小。
