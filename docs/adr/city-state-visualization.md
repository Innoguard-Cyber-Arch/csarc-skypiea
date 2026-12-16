# 城邦視覺化：保留概念，引擎自己做

- **狀態：**Accepted
- **日期：**2026-12-07
- **來源 Issue：**[Issue #1](https://github.com/Innoguard-Cyber-Arch/csarc-skypiea/issues/1)
- **實作 PR：**[PR #2](https://github.com/Innoguard-Cyber-Arch/csarc-skypiea/pull/2)

## 問題與限制

維護者喜歡 bibliopolis-open（MIT，copper0722）把文獻收藏蓋成城邦的視覺化，想保留這個概念，但不直接引用它，底層由我們決定（2026-12-07）。

本套件比 bibliopolis 多了工作區、版本、分級，所以視覺化也要能呈現這些。

## 決定

1. **沿用的概念**，在文件註明出處：
   - 一個作品是一棟房子，主題是路，子主題是岔路，主題樹的根是市政廳，還沒分類的作品住在環形大道上。
   - 一條路住滿了，同一子主題的一組房子就搬出去開新路。門檻和挑選方式由本套件自己設計、自己定數值（2026-12-09 改，原本照抄它的預設值）。
   - 每次開路都寫進市政紀事，可以回放到任一時刻。
   - 同樣的輸入產生逐位元組相同的輸出。
2. **自己實作引擎**，資料來源是本套件的索引層。不 import、不複製、不移植 bibliopolis 的程式碼，也不用它的資料格式和演算法細節；界線見 [research-islands-and-local-gui](research-islands-and-local-gui.md) 決定 4（2026-12-09）。
3. **我們多加的規則：**
   - 一座研究島一座城邦，一個工作區是一片群島（2026-12-09 改，見 [research-islands-and-local-gui](research-islands-and-local-gui.md)；原本是一個工作區一座城邦）。組合檢視時，各工作區的群島並列，兩邊都有的作品用橋連起來，不合併成同一棟房子，因為兩邊的筆記和立場可以不同。
   - 房子是「作品」，不是檔案。同一作品的多個版本（預印本、研討會版、期刊版）是同一棟房子裡的房間。
   - 勘誤、撤稿、評論信等附屬文件掛在原作品旁邊。
   - 圖上不放標題，只放幾何與結構（bibliopolis 也是這樣）。標題和筆記留在筆記層，所以圖本身洩漏的資訊很少。不過圖仍然標上它所包含作品的最高分級，跨工作區分享前要先過分級檢查。
4. **輸出**：本套件自己定義的版面 JSON，由 GUI 用 Three.js 畫成 3D 的島和群島（2026-12-09 改，見 [research-islands-and-local-gui](research-islands-and-local-gui.md) 決定 5）。不輸出、也不匯出 bibliopolis 的任何格式；原本的 SVG 和選配的 `library.json` 匯出都取消。

ownership 與驗證：呈現層的維護者負責。用合成資料產生的 golden 版面 JSON，以 sha256 釘住，測試時逐位元組比對。

## Unresolved

- 路住滿後開新路、市政紀事和回放，以及組合檢視時跨工作區的橋，還沒實作；目前的版面引擎每次從現況算出整份版面（2026-12-10 檢查）。

## 評估過的替代方案

- 直接依賴 bibliopolis-open：已決定不直接引用它；它還在早期，沒有工作區與版本的概念。
- 一般的圖譜視覺化（force-directed graph）：每次排版都不一樣，看不出收藏是怎麼長大的；城邦有固定方向和紀事，比較容易記得東西放在哪。
- 只做表格與搜尋，不做視覺化：功能夠用，但少了想保留的城邦概念。

## 重新評估條件

- bibliopolis-open 如果改授權，或作者要求不要沿用概念，就重新檢討。
- 作品數多到 3D 場景畫不順時，照 [research-islands-and-local-gui](research-islands-and-local-gui.md) 的重新評估條件處理。
