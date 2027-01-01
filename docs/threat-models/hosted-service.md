# 威脅模型：登入後的唯讀服務

## 範圍與日期

- 功能：[hosted-service-and-public-demo](../adr/hosted-service-and-public-demo.md) 決定 5、6、7 的登入後唯讀服務：組織成員打開網址、經身分閘道登入，看到依角色與分級篩選的大地、島、筆記，並在稽核下取得原文。
- Issue：[#218](https://github.com/Innoguard-Cyber-Arch/csarc-skypiea/issues/218)。分析日期：2026-12-30。狀態：草案，服務有骨架、身分、可見性與稽核，還沒有內容端點；每個實作 Issue 都要引用本檔，改到下面的信任邊界時回來更新。
- 不涵蓋：靜態 demo（它自己沒有登入功能、伺服器與 store；放在部署端的登入之後，發布流程的威脅見 [publish-public-demo](publish-public-demo.md)）、網頁寫入、聯合搜尋、虛擬機與閘道本身的加固（屬部署，由組織的部署規範管）。
- 本檔用到的設計：以短期連結提供原文、每次請求都對名冊、稽核寫不進去就拒絕。擁有者在 2026-12-30 對 [docs/hosted-service-plan.md](../hosted-service-plan.md) 的決定項回答「照建議」，這幾項已決定；身分改走可信標頭路線（擁有者 2026-12-31）；仍待決定的是閘道選型、主機與網域、各項上限的實際數字。

## 資產

- 原文與檔案：非公開版本的原檔，被不該看到的人取得就是外洩，也可能有版權問題。
- 分級高於使用者上限的卡、筆記、島：連它們存在、數量、位置、被引用的次數都不該被推測出來。
- store 的讀取金鑰：服務持有的唯讀金鑰；被取走就等於繞過整個服務的篩選與稽核。成員永遠不持有任何 bucket 金鑰。
- 身分標頭：偽造 `X-CSARC-Email` 與 `X-CSARC-Role` 就能冒充任何人；它們沒有簽章，保護它們的只有回環限制與主機的存取控制。
- 名冊與角色對應：決定誰能看到哪一級。
- 稽核鏈：事後追查誰取得了什麼的唯一依據；被刪改、或寫不進去而仍然提供原文，都會讓追查失效。
- 內容 repo 的讀取憑證：服務用來更新內容的唯讀憑證。
- 服務可用性：成員用不到不算外洩，但要能偵測並限制被濫用。

## 信任邊界與資料流

- 使用者的瀏覽器 -> 身分閘道（驗證身分，含組織的多因素驗證）-> 服務（只收閘道轉來的請求）。邊界 B1：閘道與服務之間，在同一台主機上。服務只監聽回環位址，只信任來自回環位址的連線，並且只讀 `X-CSARC-Email` 與 `X-CSARC-Role` 兩個標頭；沒有憑證，沒有簽章，標頭本身不能防偽造，防偽造靠的是只收回環連線與主機的存取控制。
- 服務 -> 內容 repo（唯讀拉取 main）與 store（唯讀讀取）。邊界 B2：服務與資料來源。金鑰只存在服務所在的主機。
- 服務 -> 使用者的瀏覽器：回應內容。邊界 B3：這是分級篩選必須發生的地方，只在伺服器端，前端隱藏不算。
- 原文走兩條路徑之一：服務自己串流（所有 store 種類都可用），或對支援的 store 發短期連結讓瀏覽器直接取（沿用 `store link` 已實測的簽章與過期行為）。邊界 B4：短期連結離開服務，成為持有者就能用的憑證。
- 稽核鏈 <- 服務：每次提供原文與每次被拒絕的嘗試都寫入。邊界 B5：服務與稽核儲存。
- 本機 GUI -> 服務（後續 Milestone：遠端掛載）。邊界 B6：使用者機器與服務；使用者的本機資料不經過這條線上傳。

## 威脅

| 威脅 | STRIDE | 進入點 |
| --- | --- | --- |
| T1 繞過閘道直接連服務，或在請求裡偽造身分欄位 | Spoofing | 服務的監聽位址、身分標頭 |
| T2 身分標頭的內容被操弄：重複、為空、格式不對、未知角色，或用其他標頭（群組、應用角色）夾帶角色 | Spoofing、Elevation of privilege | 標頭解析 |
| T3 成員帳號被盜，攻擊者用該角色的權限瀏覽並大量下載原文 | Spoofing、Information disclosure | 登入後的所有端點 |
| T4 已離職或被撤權的人，在設定更新前仍然有權限 | Elevation of privilege | 角色設定與名冊快取 |
| T5 某個端點漏了分級篩選，回應含超過使用者上限的內容 | Information disclosure | 版面、卡片、筆記、島、搜尋、錯誤訊息 |
| T6 從版面、數量、錯誤碼（403 與 404 的差別）或引用關係推測被隱藏的內容 | Information disclosure | 版面與清單端點 |
| T7 筆記或島引用了高分級的卡，自己的分級卻標得比較低 | Information disclosure | 筆記、島的篩選 |
| T8 短期連結被轉傳、被記進日誌或瀏覽器歷史、或有效期太長，連結的持有者取得原文 | Information disclosure | 原文提供 |
| T9 成員取得 store 金鑰（經由設定檔、回應內容、錯誤訊息或連結的簽章參數） | Information disclosure | 回應內容、日誌 |
| T10 稽核被刪改，或稽核寫入失敗時服務仍照常提供原文 | Repudiation、Tampering | 稽核儲存 |
| T11 路徑跳脫或亂數識別造成讀取到不該讀的檔案 | Information disclosure | 原文與檔案端點 |
| T12 大量請求造成服務不可用或 store 費用暴增 | Denial of service | 原文與版面端點 |
| T13 服務被當成跳板：請求參數讓服務去連任意位址 | Elevation of privilege | 任何接受位址或路徑的參數 |
| T14 內容更新被竄改：拉到非 main 的分支或被改過的內容 | Tampering | 內容更新 |
| T15 公開 demo 與服務互相污染（cookie、指令碼） | Elevation of privilege | 來源（origin）與 cookie |
| T16 本機 GUI 掛載遠端工作區時，權杖被其他本機行程取走，或遠端內容被寫進本機快取而失去分級 | Information disclosure | 遠端掛載（後續 Milestone） |

## 現有控制

控制欄分三種：「已有」是現在的程式或測試；「計畫」是拆分文件裡某張實作 Issue 要做的，括號內是 task 編號；「已決定」是擁有者已回答、但程式還沒做。

| 威脅 | 控制 |
| --- | --- |
| T1 | 已有（S1、S2）：只綁回環位址，其他位址一律拒絕，`--allow-non-loopback` 在可信標頭模式無效，代表所有位址的位址也拒絕；沒有設定身分模式 `trusted-headers` 就不啟動；`/health` 以外的路徑，連線對端不是回環位址就回 401 並寫稽核（對端位址本身不可偽造，不看任何標頭）；只接受 GET 與 HEAD。測試：`tests/test_service.py::test_refuses_to_start_without_the_identity_mode`、`test_refuses_to_start_when_the_bind_is_not_loopback`、`test_non_loopback_bind_is_refused_in_this_mode`、`test_never_listens_on_every_address`、`test_every_other_path_needs_an_identity`、`test_a_credential_like_header_is_not_enough`、`test_only_get_and_head_are_accepted`；`tests/test_service_identity.py::test_forged_header_from_a_non_loopback_peer`、`test_the_peer_must_be_loopback`、`test_health_is_open_without_headers_and_leaves_no_record`。已接受（擁有者 2026-12-31）：主機上的本機管理者可以自己從回環連線送出這兩個標頭而冒充任何人，第一版不處理；之後再評估主機防火牆規則（見殘餘風險）。 `cloudflare-access` 模式（2027-01-01）另外要求通過驗證且 email 相符的 Access 權杖，主機上沒有該成員權杖的行程不能冒充成員。測試：`tests/test_service_access.py::test_the_service_needs_the_token_as_well_as_the_headers`。 |
| T2 | 已有（S2）：沒有憑證可重放，也沒有演算法可被換掉；剩下的風險在標頭內容。`X-CSARC-Email` 與 `X-CSARC-Role` 各必須剛好出現一次（缺少、重複、為空都回 401），電子郵件必須合格式，角色必須是 admins、developers、testers、users 之一（大小寫、逗號串接都算未知）；`X-CSARC-Groups`、`X-CSARC-App-Role`、`Authorization`、`X-Forwarded-User` 與其他標頭都不看，角色只來自 `X-CSARC-Role`；每種拒絕都寫稽核，電子郵件寫成「宣稱的」身分（`asserted:<email>`）。測試：`tests/test_service_identity.py::test_a_bad_identity_header_is_refused_and_recorded`（缺少、重複、為空、格式不對、未知角色）、`test_the_audit_record_names_the_email_as_asserted`、`test_the_groups_header_is_ignored`、`test_the_app_role_header_is_ignored`、`test_a_duplicate_is_found_whatever_the_case_of_the_name`、`test_the_role_gives_the_ceiling_to_the_visibility_function`、`test_a_role_without_a_grant_sees_nothing`。 `cloudflare-access` 模式有憑證與簽章：只接受 RS256，公鑰只取自設定的團隊網域且不跟隨轉址，快取一小時、取不到就拒絕；issuer、audience、時間與 email 都要符合。權杖不含本服務的角色，所以角色以名冊的 `[users]` 為準：`X-CSARC-Role` 不是名冊給該 email 的角色就拒絕（`role-not-granted`），持有自己權杖的人拿不到名冊沒給的角色；權杖在到期前可被重放。測試：`tests/test_service_access.py`。 |
| T3 | 已有（S3）：工作區要明確授權，沒有授權的角色與使用者什麼都看不到（測試：`tests/test_service_policy.py::test_a_user_without_a_grant_sees_nothing`、`test_a_user_with_no_roles_sees_nothing`）。已有（S8，[#237](https://github.com/Innoguard-Cyber-Arch/csarc-skypiea/issues/237)）：每位使用者滾動 24 小時的原文次數上限（預設 100），超過回 429 並寫稽核；重啟後從稽核鏈讀回用量，不會歸零（測試：`tests/test_service_limits.py::test_the_daily_quota_stops_a_user`、`test_a_restart_does_not_reset_the_quota`、`test_the_window_rolls_it_is_not_a_calendar_day`）。計畫（S7）：原文提供全部留稽核，可事後查某人的取得紀錄。帳號驗證本身（多因素驗證）屬閘道，不在服務內。 |
| T4 | 已有（S3，[#225](https://github.com/Innoguard-Cyber-Arch/csarc-skypiea/issues/225)）：每次請求都對照角色設定（名冊檔的 `[roles]`；`cloudflare-access` 模式還有 `[users]`），同一次讀取最多用 60 秒（`MAX_CACHE_SECONDS`，更長的設定被拒絕）；名冊讀不到、不是 TOML、形狀不對，或授權高於組織的角色上限時拒絕，不沿用舊結果。測試：`tests/test_service_policy.py::test_a_change_in_the_roster_shows_after_the_cache_runs_out`、`test_an_unreadable_roster_denies`、`test_a_roster_that_breaks_later_denies_and_is_not_reused`、`test_the_cache_cannot_last_more_than_60_seconds`。已接受（擁有者 2026-12-31）：沒有人員名冊，移除一個人的角色要等閘道那邊的下一次套用設定，再加上最多 60 秒的快取才生效。 |
| T5 | 已有（S3）：單一函式 `visible(user, item)`（`service_policy.py`）決定可見性，預設拒絕，沒有授權的工作區一律看不到。角色上限全組織一套（D1），名冊只能收緊；`personal` 任何人都看不到（測試：`tests/test_service_ceilings.py::test_each_role_against_each_level`、`test_a_roster_that_loosens_a_default_is_refused_as_a_whole`、`test_no_route_shows_anything_personal`）。測試：`tests/test_service_policy.py::test_a_user_never_sees_a_level_above_the_ceiling`（每個等級對每個上限）、`test_a_user_without_a_grant_sees_nothing`、`test_a_grant_on_another_workspace_gives_nothing_here`。已有（S4，[#243](https://github.com/Innoguard-Cyber-Arch/csarc-skypiea/issues/243)）：所有內容路由只從 `Scope` 取內容，`Scope` 只含 `visible` 放行的項目；路由只能經 `ROUTES` 表進來。測試：`tests/test_service_view.py::test_every_route_asks_visible_and_shows_nothing_when_it_says_no`（對每條路由，讓 `visible` 一律否決，結果必為空或 404）、`test_every_route_has_a_sample_and_every_sample_finds_its_route`、`test_no_route_is_added_without_a_pattern_in_the_table`、`test_each_role_sees_its_own_part`（四種角色對卡、筆記、島）。 |
| T6 | 已有（S4，[#243](https://github.com/Innoguard-Cyber-Arch/csarc-skypiea/issues/243)）：被隱藏的內容、不存在的項目、沒有授權的工作區與不在表裡的路徑，回同一個 404（狀態、標頭、本文相同），不用 403；清單只含看得到的項目，不附總數；回應不含被隱藏項目的 ID、標題、路徑、檔案雜湊與數量；卡的「被哪些筆記引用」只列看得到的筆記。版面不是從全部內容切出來，而是用看得到的內容重新算；擁有者 2026-12-31 決定，代價是不同角色看到的位置不同（見 ADR 的 Unresolved 9）。測試：`tests/test_service_view.py::test_hidden_missing_and_unknown_answer_alike`、`test_a_workspace_without_a_grant_answers_like_an_unknown_one`、`test_no_answer_names_a_hidden_item`、`test_no_answer_to_a_tester_names_what_is_above_its_ceiling`、`test_the_layout_is_the_layout_of_a_world_without_the_hidden_part`、`test_a_card_lists_only_the_notes_the_user_may_see`。畫面（S10，[#245](https://github.com/Innoguard-Cyber-Arch/csarc-skypiea/issues/245)）只畫伺服器給的東西：被隱藏的項目沒有空位、數量、占位字樣或空標題，沒有內容的清單連標題也不畫；失敗時只顯示固定的訊息，不顯示伺服器回的字。測試：`tests/test_service_frontend.py::test_a_reader_screen_has_nothing_that_belongs_to_a_higher_role`、`test_the_screen_gives_a_higher_role_more_not_a_different_page`、`test_an_empty_list_leaves_no_heading_and_no_word`、`test_a_failure_shows_one_fixed_message_not_the_server_words`。殘餘：回應時間可能因項目是否存在而略有不同，沒有量測也沒有處理（見殘餘風險）。 |
| T7 | 已有：筆記分級不得低於所引用的文件，由 `check` 檢查。已有（S3）：服務不信任標記，自己計算有效分級（筆記與島取所引用卡、列出的筆記、結論與 `builds-on` 的島裡最高的等級；自己標的等級只能拉高），任何引用到使用者看不到的卡的筆記或島整個隱藏；沒有分類、未知等級、引用或列出不存在的項目與繞圈都算最高等級。測試：`tests/test_service_policy.py::test_a_note_that_labels_itself_low_takes_the_level_of_its_cards`、`test_a_note_hides_whole_when_one_cited_card_is_above_the_ceiling`、`test_an_island_that_cites_one_hidden_card_is_hidden_as_a_whole`、`test_islands_that_build_on_each_other_count_as_the_top`。 |
| T8 | 已有（S7，[#244](https://github.com/Innoguard-Cyber-Arch/csarc-skypiea/issues/244)）：連結有效期 60 秒、只對一個物件、只允許 GET（對換物件、改用其他方法、過期都被 store 拒絕）；連結在稽核紀錄寫入之後才簽，寫不進去就不簽；回應 `Cache-Control: no-store`、`Referrer-Policy: no-referrer`；稽核只記物件雜湊，不記連結與簽章（稽核鏈的欄位固定，沒有到期欄位；有效期是常數 60 秒）。測試：`tests/test_service_originals.py::test_a_store_with_links_sends_the_member_to_a_60_second_link`、`test_a_link_answer_is_not_kept_or_shown_elsewhere`、`test_an_unwritable_audit_makes_no_link`。`store link` 的簽章、竄改與過期行為已實測（見 [file-and-note-dual-track-storage](../adr/file-and-note-dual-track-storage.md)），服務沿用同一段程式。連結被持有者轉傳的風險只能縮短有效期，不能消除（見殘餘風險）。 |
| T9 | 部分已有（S9，[#241](https://github.com/Innoguard-Cyber-Arch/csarc-skypiea/issues/241)）：日誌只有方法、路徑與狀態碼，不寫查詢字串與任何標頭；請求的路徑、查詢與標頭放了假的金鑰、權杖與簽章時，日誌、回應內容與回應標頭都不含它們。測試：`tests/test_service_leaks.py::test_no_secret_reaches_the_log`、`test_no_secret_comes_back_in_an_answer`、`test_every_log_line_is_a_method_a_path_and_a_status`、`test_a_malformed_request_adds_only_a_status_to_the_log`。部署文件〈祕密與金鑰〉要求金鑰只放在服務主機的祕密儲存、唯讀、限單一 bucket，不放設定檔、回應與日誌（[deployment/login-service](../deployment/login-service.md)）。已有（S7）：成員拿到的只有短期連結或串流內容；金鑰只來自 `env:` 或 `keychain:` 參照，打不開 store 的錯誤訊息不帶 store 名稱、參照或金鑰；測試對成功（串流、連結）與各種失敗（隱藏、store 打不開、稽核寫不進去、沒有 store）檢查回應、標頭、日誌、稽核檔都不含金鑰、bucket 名稱、端點與簽章，且日誌每一行都只有方法、路徑與狀態。完整連結只出現在 302 的 `Location`。測試：`tests/test_service_originals.py::test_no_key_bucket_endpoint_or_link_is_in_any_answer_or_log`、`test_a_store_that_cannot_be_opened_answers_503_and_names_nothing`。 |
| T10 | 已有（S6，[#231](https://github.com/Innoguard-Cyber-Arch/csarc-skypiea/issues/231)）：`service_audit.audit_first` 先寫稽核、成功才執行提供原文的函式，寫不進去就丟 `AuditError` 而不提供（失敗時封閉）；紀錄是一行一筆、固定欄位的雜湊鏈，只用附加方式開檔、寫完落盤、用檔案鎖排隊；`service-audit verify` 逐行檢查序號、`prev` 與 `hash`，`--anchors` 抓出被截掉的尾巴；使用者可控的值不能插入換行或夾帶連結。測試：`tests/test_service_audit.py::test_a_changed_record_is_found`、`test_a_deleted_record_is_found`、`test_a_cut_tail_is_found_with_anchors`、`test_nothing_is_provided_when_the_audit_cannot_be_written`、`test_a_refusal_is_recorded_and_the_chain_goes_on`、`test_a_value_cannot_forge_a_second_record`、`test_the_record_holds_only_the_fixed_fields`。服務帳號對稽核檔只有附加權限屬部署（S9）；定期把錨點寫進內容 repo 的 PR 也由部署排程執行（建議每 24 小時）。 |
| T11 | 已有（S7）：檔案只用 64 位十六進位雜湊識別，其餘一律 404；不接受路徑；只收看得到的卡記著的雜湊，孤兒檔與隱藏的檔回同一個 404；串流前讀一遍重算雜湊，送出時再算一次，不符就拒絕或切斷並記一筆。測試：`tests/test_service_originals.py::test_anything_but_a_64_digit_digest_is_the_one_404`、`test_hidden_missing_and_orphan_digests_answer_alike`、`test_an_orphan_blob_is_not_served_to_anyone`、`test_a_damaged_blob_is_refused_before_it_is_recorded`、`test_a_blob_that_changes_after_the_check_is_cut_and_recorded`。 |
| T12 | 已有（S8，[#237](https://github.com/Innoguard-Cyber-Arch/csarc-skypiea/issues/237)）：每人與全域的頻率與並行上限，超過回 429；回應有大小上限（413）與串流時間上限（408）；被拒絕的請求不消耗額度，一人狂打用不掉全域額度；拒絕的稽核每人每原因每分鐘最多一筆，稽核寫不進去時仍然拒絕；閒置的使用者被清掉，表不會無限成長。測試：`tests/test_service_limits.py::test_the_global_limit_stops_many_users`、`test_a_refused_request_uses_up_nothing`、`test_a_flood_of_refusals_writes_one_record_a_minute`、`test_idle_users_are_forgotten`。計畫（S7）：Range 讀取受限，因為原文端點還不存在。 |
| T13 | 已有（S1）：服務沒有任何會依請求去連外部的程式碼，請求內的位址參數與絕對形式的請求行都不被理解；日誌只寫方法、路徑與狀態，不寫查詢字串，解析失敗的請求只記狀態碼。測試：`tests/test_service.py::test_an_address_in_the_request_is_ignored`、`test_the_log_has_the_path_but_not_the_query`、`test_a_request_that_does_not_parse_logs_no_query`。已有（S7）：連到 store 的位址只來自設定；原文端點的請求只帶雜湊，不帶位址、store 名稱或路徑。測試：`tests/test_service_originals.py::test_anything_but_a_64_digit_digest_is_the_one_404`、`test_a_query_changes_nothing`。 |
| T14 | 已有（S5，[#234](https://github.com/Innoguard-Cyber-Arch/csarc-skypiea/issues/234)）：`service_content` 只抓設定的分支（預設 `main`，不抓其他分支與標籤），只用 `merge --ff-only`，遠端被改寫、不是快轉就拒絕並標過期；git 用參數串列呼叫、關掉 hook 路徑、不遞迴子模組、不互動詢問憑證，內容 repo 的任何檔案都不被執行；憑證是主機的唯讀設定，程式不收不存，git 的輸出不進狀態，只留固定的原因代碼；失敗時保留舊內容並標「內容過期」，未檢查、上次失敗或超過 3 倍間隔沒成功都算過期。測試：`tests/test_service_content.py::test_a_rewritten_history_is_not_followed`、`test_only_the_configured_branch_is_fetched`、`test_a_hook_in_the_checkout_is_not_run`、`test_git_output_never_reaches_the_status`、`test_a_failed_fetch_keeps_the_old_content_and_marks_it_stale`、`test_content_without_a_check_for_three_intervals_is_stale`。限制：快轉不是原子替換，端點每次讀檔仍過 `visible`；唯讀憑證的設定屬部署（S9）。 |
| T15 | 部分已有（S9，[#241](https://github.com/Innoguard-Cyber-Arch/csarc-skypiea/issues/241)）：沿用 ADR 決定 8：兩邊是不同的來源（origin），不是一定不同的網域（登入服務經 Cloudflare Access 登入，demo 不走這條路徑）、新視窗、不嵌入；demo 的檔案裡沒有任何登入端點。服務目前完全不設 cookie，測試 `tests/test_service_leaks.py::test_the_service_sets_no_cookie` 對各種請求確認沒有 `Set-Cookie`；日後若要設，cookie 必須是 `Secure`、`HttpOnly`、`SameSite=Strict`，不設 `Domain`，並先更新這一列與測試。來源的分開屬於部署（D2 與 [publish-the-public-demo](../adr/publish-the-public-demo.md)），不在本 repo 的測試範圍。S10 的畫面由服務自己送出，政策是 `default-src 'none'` 加上只放行本站的指令碼、樣式、圖片與連線，沒有行內指令碼，不能被嵌入也不能送出表單，並逐項不比本機 GUI 的政策寬鬆；畫面沒有寫入端點可呼叫，不讀寫 cookie 與任何瀏覽器儲存，資料只以文字節點畫出。測試：`tests/test_service_frontend.py::test_the_policy_is_as_strict_as_the_local_gui_or_stricter`、`test_the_service_sets_no_cookie_on_any_answer`、`test_the_front_end_has_no_write_control`、`test_the_front_end_calls_the_service_with_get_only`、`test_the_front_end_keeps_nothing_in_the_browser`、`test_the_front_end_never_turns_data_into_markup`，以及用瀏覽器實際開過的紀錄（見 #245 的 PR）。 |
| T16 | 計畫（M3 的 task，不在這一輪）：權杖只放系統鑰匙圈；遠端內容預設只存在行程記憶體，不寫入本機快取；要快取時沿用 [#216](https://github.com/Innoguard-Cyber-Arch/csarc-skypiea/issues/216) 的分級路由，並標明來源是遠端。 |

## 殘餘風險與處置

- 帳號被盜後在角色權限內的瀏覽與下載（T3）：多因素驗證與帳號管理屬閘道。服務側用頻率與每日上限、稽核與事後追查降低。處置：降低。擁有者 2026-12-30 核准「先設保守預設值並可調整」；S8 的預設數字（每人 24 小時 100 份原文、每人每分鐘 120 個請求，其餘見 README）是起始值，不是用量分析的結果，要用真實使用量調整，調整後回來更新本檔。
- 服務自己串流原文時，每份要讀兩遍（送出前驗證、送出時再算）：CPU 與讀取量是 `max_bytes` 與每日上限的兩倍；對支援連結的 store 沒有這個成本。若量大，改用連結。
- 不支援 Range 的串流：成員只能整份取，對大檔不方便，但上限不會被 Range 繞過。
- 原文的每日額度在請求被收下時就計入，store 暫時打不開或檔案不在時也會用掉一份；啟動時從稽核鏈讀回的只算「已提供」的，所以重啟後這類浪費會歸零。
- 短期連結在有效期內被轉傳或被中間人取得（T8）：連結是持有者憑證，有效期內任何持有者都能取得那一個物件。降低：有效期 60 秒、單一物件、只經加密連線。接受的前提是稽核只記到「發出連結」，不記實際下載；若擁有者不接受，改走串流（S7 的另一條路徑），代價是服務要承擔流量。擁有者 2026-12-30 選了「支援連結的 store 用連結，其餘串流」，接受這個殘餘風險。
- 本機管理者偽造標頭（T1、T2，擁有者 2026-12-31 接受，第一版）：主機上能連到回環位址的人可以自己送出 `X-CSARC-Email` 與 `X-CSARC-Role`，冒充任何人與角色，服務無法分辨；標頭沒有簽章也沒有金鑰。降低：只收回環連線，每個被拒絕的請求都有稽核；之後再評估主機防火牆規則（例如只讓閘道的行程連到服務的埠）。
- 閘道沒有刪除成員自己送來的 `X-CSARC-*` 標頭（T1、T2）：服務無法分辨標頭是閘道設的還是成員設的；重複標頭會被拒絕，但閘道若只在缺少時才設標頭，或把成員的值原樣轉給服務，成員就能自稱任何角色。沒有程式能擋這一條，只能靠部署：[部署文件〈對閘道的要求〉](../deployment/login-service.md)寫成硬性條件，並在上線前用實際送出偽造標頭的驗收確認（[#246](https://github.com/Innoguard-Cyber-Arch/csarc-skypiea/issues/246)）。處置：降低，驗收前不對外開放。
- 撤權延遲（T4）：移除一個人的角色，要等下一次套用設定再加上最多 60 秒的快取（擁有者 2026-12-31 接受）。名冊更新延遲最長 60 秒。接受，理由是即時撤權需要閘道推送，成本過高；擁有者 2026-12-30 核准。
- 隱藏項目與不存在項目的回應時間差（T6，S4）：兩者的回應內容完全相同，但服務沒有量測也沒有補平處理時間；篩選在記憶體裡做，差異預期遠小於網路的抖動。接受，理由是要從時間差推出被隱藏的項目，需要大量請求，而 S8 的頻率上限與稽核會先擋下並留紀錄；若擁有者不接受，要在端點加固定的回應延遲。
- 畫面沒有「內容過期」警告的情況（S10）：沒設 `content_interval` 時，伺服器回 `"stale": null`（不知道），畫面不顯示任何提示，看起來和「新鮮」一樣。接受，理由是這是部署設定，部署文件把 `content_interval` 列為建議必設。
- 分級標錯（標太低）：資料分級的錯誤，服務依標記篩選，不猜。降低：沒標一律最高，`check` 與人工審查負責。
- 服務主機被入侵時，攻擊者取得唯讀金鑰與全部可讀內容：屬主機與閘道的加固，在本模型之外；金鑰限唯讀、單一 bucket，可輪替；入侵後的處置寫進部署文件。
- 稽核儲存在同一台主機：主機被入侵可以刪改。降低：定期把鏈的最新雜湊寫到另一處（例如內容 repo 的 PR）；稽核儲存的位置是決定項。
- 核准人：@matheme-justyn（Issue 負責人），2026-12-30 在對話中對決定項 D3、D4、D5、D6 回答「照建議」。每日取得量的數字、閘道選型與主機仍待他或 EY 推動者回答，對應的實作 Issue 開工前要有答案。

## 審查者與審查日期

- 待審查；審查者帳號與日期在 PR 審查時補上。每個實作 Issue 的 PR 要在描述裡寫出它對應本檔的哪些威脅編號。
