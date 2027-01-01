# 登入後唯讀服務：實作拆分與決定

這份文件把 [hosted-service-and-public-demo](adr/hosted-service-and-public-demo.md) 決定 9 的第二個 Milestone「登入後唯讀服務」拆成可以各自完成與驗證的工作，並列出開工前要由擁有者決定的事。ADR 的狀態仍是 Proposed。2026-12-30 擁有者對決定項回答「照建議」並選了 Milestone 期限 A，Milestone 11（[#223](https://github.com/Innoguard-Cyber-Arch/csarc-skypiea/issues/223)）已建立；S1（[#224](https://github.com/Innoguard-Cyber-Arch/csarc-skypiea/issues/224)）、S3（[#225](https://github.com/Innoguard-Cyber-Arch/csarc-skypiea/issues/225)）、S5（[#234](https://github.com/Innoguard-Cyber-Arch/csarc-skypiea/issues/234)）與 S6（[#231](https://github.com/Innoguard-Cyber-Arch/csarc-skypiea/issues/231)）已開，其餘 task 在前置決定到位時才建立 Issue。來源 Issue：[#218](https://github.com/Innoguard-Cyber-Arch/csarc-skypiea/issues/218)。威脅模型：[threat-models/hosted-service.md](threat-models/hosted-service.md)，所有實作 Issue 都要引用它。

## 範圍

登入後的第一版只讀：成員打開網址、經組織的身分閘道登入、看到依角色與分級篩選的大地與島、在稽核下取得原文。成員不持有任何 store 金鑰。不含網頁寫入、遠端掛載（第三個 Milestone）、公開搜尋與聯合搜尋。

工具已有的基礎，新服務直接沿用：

- 公開邊界的篩選與公開層「取子集、不重排」的版面（登入服務的版面用重新算，見 ADR Unresolved 9）：`public_filter.py`、`public_export.py`。
- store 的短期連結（`store link`）與其簽章、竄改、過期行為：已有自動測試與手動實測。
- 依分級選 store 的路由：[#216](https://github.com/Innoguard-Cyber-Arch/csarc-skypiea/issues/216)。
- 本機 GUI 的 Host、Origin、cookie 與 CSP 做法（`gui/server.py`）。服務不沿用本機的一次性 token 登入，改用閘道憑證。
- 公開 demo 的唯讀前端（`gui/public/`）。

## 工作拆分

下表的每一列會是一張 Task Issue。「對應威脅」是 [threat-models/hosted-service.md](threat-models/hosted-service.md) 的編號。

| 編號 | 工作 | 完成時可以驗證什麼 | 前置 | 對應威脅 |
| --- | --- | --- | --- | --- |
| S1 | 服務骨架：新指令 `serve`，唯讀（只接受 GET 與 HEAD）、預設只綁內部位址、沒有設定身分模式與回環綁定就不啟動、健康檢查端點 | 寫入類方法回 405；綁定非內部位址需要明確旗標；缺設定時拒絕啟動並說明；不接受請求內的位址參數 | 無 | T1、T13 |
| S2 | 可信標頭身分（擁有者 2026-12-31 決定，取代憑證驗證）：只綁回環位址（`--allow-non-loopback` 在此模式無效）；對端不是回環位址、`X-CSARC-Email` 或 `X-CSARC-Role` 缺少、重複、為空、電子郵件不合格式、角色不在 admins、developers、testers、users 之內，全部 401 並寫稽核；`X-CSARC-Groups`、`X-CSARC-App-Role` 與其他標頭不看 | 偽造標頭的非回環連線、缺少、重複、為空、未知角色、groups 與 app-role 標頭被忽略、非回環綁定被拒、`/health` 開放、每種拒絕都有稽核紀錄；接受的風險寫在威脅模型 | S1 | T1、T2、T4 |
| S3 | 角色、等級上限與可見性函式 `visible(user, item)`：預設拒絕；服務自己計算筆記與島的有效分級；每次請求對名冊，快取不超過 60 秒 | 每個等級與角色組合的表格測試；引用高分級卡的筆記與島整個隱藏；名冊取不到就拒絕 | S1 | T3、T4、T5、T7 |
| S4 | 篩選後的唯讀端點（[#243](https://github.com/Innoguard-Cyber-Arch/csarc-skypiea/issues/243)；版面用看得到的內容重新算、不取子集，擁有者 2026-12-31 決定，見 ADR Unresolved 9）：版面、卡片、筆記、島；隱藏的內容回 404；版面不含隱藏內容的空缺與間距 | 一個測試列舉所有路由並確認都經過 `visible`；任何回應都不含被隱藏項目的 ID 與數量 | S2、S3 | T5、T6 |
| S5 | 內容更新：從內容 repo 的 main 用唯讀憑證更新，失敗時繼續提供舊內容並顯示「內容過期」 | 只拉設定的分支；更新失敗的行為有測試；服務不執行內容 repo 的任何檔案 | S1，且 D5 | T14 |
| S6 | 稽核：每次提供原文與每次被拒絕的嘗試寫入雜湊鏈；寫不進去就拒絕；校驗鏈的指令 | 鏈被竄改能被發現；稽核儲存不可寫時原文請求被拒絕；拒絕也留紀錄 | S1，且 D6 | T10 |
| S7 | 原文提供與短期連結（[#244](https://github.com/Innoguard-Cyber-Arch/csarc-skypiea/issues/244)；服務不支援串流時的 Range，稽核鏈沒有到期欄位，見 README〈原文端點（S7）〉）：服務持有唯讀金鑰；先寫稽核，再提供原文；支援短期連結的 store 發連結，其餘串流 | 連結有效期、單一物件、只允許 GET；稽核先於連結；回應與日誌不含金鑰、bucket 名稱、完整連結；識別只收 64 位十六進位雜湊；讀回後重算雜湊 | S3、S4、S6，且 D3 | T8、T9、T11、T13 |
| S8 | 頻率與用量上限（[#237](https://github.com/Innoguard-Cyber-Arch/csarc-skypiea/issues/237)）：每人與全域的頻率、並行、大小與每日原文取得量；超過回 429 並留稽核 | 上限數字可設定；超過的行為與稽核有測試 | S7，且 D4 | T3、T12 |
| S9 | 部署準備（本 repo 這一側，[#241](https://github.com/Innoguard-Cyber-Arch/csarc-skypiea/issues/241) 做了不依賴 S2 與 S7 的部分，見 [部署文件](deployment/login-service.md)）：祕密與金鑰的存放要求、日誌不含連結與權杖、健康檢查、cookie 設定、部署文件；實際的主機與閘道不在本 repo | 日誌掃描測試；部署文件列出需要的設定與事後處置；cookie 屬性有測試 | S7 | T9、T15 |
| S10 | 登入模式的唯讀前端（[#245](https://github.com/Innoguard-Cyber-Arch/csarc-skypiea/issues/245)）：重用公開 demo 的前端的建立函式與樣式，加上登入狀態與「內容過期」提示，沒有任何寫入按鈕；服務自己在 `/` 送出頁面 | 瀏覽器實際檢查；CSP 與本機 GUI 同等嚴格；沒有寫入端點可呼叫 | S4 | T6、T15 |

順序：先做 S1；之後 S2、S3、S5、S6 可以平行；S4 要等 S2 和 S3；S7 要等 S4 和 S6；再依序 S8、S9；S10 在 S4 之後隨時可做。最長的接續路徑是 S1 → S2 或 S3 → S4 → S7 → S8 → S9，共 6 張，每張 `feat` PR 都要擁有者對 exact head 授權。

和五個主題的對照：登入是 S2、S3；短期連結是 S7；讀取分級是 S3、S4；稽核是 S6；與本機資料混合是第三個 Milestone（見下），第一版的網頁版只看組織資料。

### 第三個 Milestone 的預告（這一輪不排）

- R1：本機 GUI 把遠端組織工作區當作唯讀來源掛載：登入流程、權杖放系統鑰匙圈、遠端內容預設不寫入本機快取。對應威脅 T16。
- R2：網頁寫入（如果要做）。需要另寫威脅模型，沿用本機 GUI 的 POST、CSRF 與路徑跳脫防護，再加身分與角色。

## 決定項與答案

2026-12-30，擁有者對下列各項回答「照建議」。D1 與 D2 的建議只涵蓋一部分，沒有涵蓋的部分仍待決定，下表照實標明。S1 與 S3 不依賴任何決定；S2 已依 D1 的 2026-12-31 更新做完（標頭路線），S5 等 D5，S6 等 D6，S7 等 D3，S8 等 D4 的數字，S9 的部署部分等 D2 剩下的身分問題（D2 已在 2027-01-01 決定走 WARP，見下表）。

| 編號 | 決定什麼 | 誰 | 決定 |
| --- | --- | --- | --- |
| D1 | 身分閘道用組織現有的哪一種、憑證格式、角色如何對應到工作區與等級（ADR Unresolved 2） | 擁有者與 EY 推動者 | 2026-12-31 更新（擁有者）：改走可信標頭路線，不用 JWT、不用金鑰、不排程換金鑰；閘道在同一台主機上送 `X-CSARC-Email` 與 `X-CSARC-Role`，服務只收回環連線。接受的風險：主機上的本機管理者可以偽造標頭，移除一個人要等下一次套用設定加上最多 60 秒的名冊快取；之後可再加主機防火牆規則。原決定「一種非對稱簽章憑證」作廢。2027-01-01 擁有者決定角色上限：全組織一套預設，工作區只能收緊、不能放寬；預設上限是 admins 到 `secret`、developers 到 `private`、testers 與 users 到 `public`；`personal` 在登入服務任何人都看不到。程式照此執行（`service_policy.DEFAULT_CEILINGS`），放寬預設的名冊整份拒絕。閘道那一半仍待決定：身分怎麼經 WARP 交給服務、用組織現有的哪一種閘道，由擁有者與 EY 推動者定；D1 沒有結案。2027-01-01 擁有者另決定經 Cloudflare Access 登入，服務端的權杖驗證見 ADR 決定 5 |
| D2 | 服務的主機、網域、費用與部署流程（ADR Unresolved 1）；網域必須與公開 demo 不同 | 擁有者與 EY 推動者 | 2027-01-01 擁有者決定：選丙。沿用現有的主機，不配公開主機名稱、不買網域；成員只能經 WARP 進到內部網路的路徑使用服務；新增費用為零，代價是每位使用者都要先安裝並登錄 WARP。部署屬 EY 推動者，本 repo 只交付 S9 的文件與檢查。「網域必須與公開 demo 不同」仍是限制：丙沒有網域，所以自然滿足；公開 demo（[#217](https://github.com/Innoguard-Cyber-Arch/csarc-skypiea/issues/217)）不能走這條路徑（2027-01-01 起 demo 放在另一個登入之後，不再對外公開）。待決定：身分怎麼經 WARP 交給服務（閘道是否仍能送 `X-CSARC-Email` 與 `X-CSARC-Role`），以及服務監聽在哪個位址，由部署負責人向組織的閘道管理者確認；答案出來前，S9 的部署文字與部署文件的〈對閘道的要求〉不動。2027-01-01 擁有者改決定：這個服務經 Cloudflare Access 登入，取代只經 WARP 的做法 |
| D3 | 原文提供方式：短期連結（有效期 60 秒，稽核記到發出連結）或一律由服務串流（稽核記到實際提供，服務承擔流量） | 擁有者 | 已決定：支援短期連結的 store 用連結（有效期 60 秒），其餘由服務串流 |
| D4 | 每人每日原文取得量與頻率上限的數字、名冊快取秒數 | 擁有者 | 已決定：先設保守的預設值並可以調整，名冊快取 60 秒。每日取得量與頻率的實際數字在 S8 實作時定，不在這裡決定；S8（#237）的預設值是每人每分鐘 120、全域 1200、每人同時 6、全域 64、一個回應 100 MiB 與 300 秒、每人 24 小時 100 份原文，是起始值，要用真實用量調整 |
| D5 | 內容更新：拉取還是推送，多久一次，失敗時顯示什麼（ADR Unresolved 6） | 擁有者 | 已決定：定期拉取 main，失敗顯示「內容過期」並保留舊內容；間隔在 S5 定為建議 300 秒（`content_interval`，60 到 86400 秒，沒設就不自動更新） |
| D6 | 稽核鏈存在哪裡，以及是否定期把最新雜湊寫到另一處 | 擁有者 | 已決定：服務本機的附加專用檔案，加上定期把最新雜湊寫進內容 repo 的 PR；間隔在 S6 實作時定 |

## Milestone

2026-12-30 擁有者選了期限 A，建立了 [Milestone 11](https://github.com/Innoguard-Cyber-Arch/csarc-skypiea/milestone/11)（tracker [#223](https://github.com/Innoguard-Cyber-Arch/csarc-skypiea/issues/223)，期限 2027-01-31）。下面是當時提出的範圍與選項，保留作為依據。

- 名稱：登入後唯讀服務。
- 範圍：S1 到 S10。部署（D2）由 EY 推動者另外追蹤，不算在這個 Milestone 的完成條件裡；第三個 Milestone（R1、R2）另開。
- 完成條件（草稿，建立時照 [Milestone description 格式](../.csarc/docs/milestone-description.md) 改寫）：一個成員在不持有任何 store 金鑰、不編輯任何設定檔的情況下，經閘道登入後看到依角色篩選的大地，取得一份非公開原文並在稽核鏈裡找得到那筆紀錄；沒有權限的內容在任何端點都看不到、推測不出數量；威脅模型的每個威脅都有對應的測試或明列的殘餘風險。
- 期限選項（以 2026-12-30 為基準；估算依據是本專案近期一張 `feat` PR 從開 Issue 到授權合併約一天，最長路徑 6 張接續、再加威脅模型審查與等待決定的時間，這是估算，不是承諾）：
  - A：2027-01-31。前提是 D1、D2、D3 在 2027-01-08 前有答案。
  - B：2027-02-28。D1、D2 在 2027-01 中旬後才有答案，或擁有者想加入 S10 以外的範圍。
  - 2027-01-01 更新：D2 已答（丙），D3 早已答，只剩 D1，期限是 2027-01-20，比 A 的前提（2027-01-08）晚。所以期限 A 只有在 D1 提早，在 2027-01-08 前有答案時才成立；沒有的話照下面的決定改成 B，由擁有者回答。
- 決定：選 A。D1 到 D3 逾期時把期限改成 B，而不是縮減威脅模型要求的控制；改期限要擁有者回答。

## 建立 Issue 的方式

Milestone 與 tracker 已建立。依上表建立 S1 到 S10 的 Task Issue，S1、S3、S5、S6 已開，其餘在前置決定到位時才建立。每張 Issue 的「風險與控制」至少有一列 `security`，引用本表「對應威脅」的編號，預計證據指向測試。實作的 PR 描述寫出它處理了威脅模型的哪些編號，並在合併後更新威脅模型的「現有控制」，把「計畫」改成已有的測試名稱。
