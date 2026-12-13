# v3 操作體驗的地基調查（research-ux-v3）

範圍：branch `feature/market-wind`，純調查，未改任何檔案。逐題回答「現有機制長什麼樣、v3 的新功能該掛在哪、最少改動的路徑與風險」。行號皆為調查當下的檔案行號。

先讀的文件：`soc/core/verbs_data.py`（全檔）、`soc/core/dashboard.py`（全檔）、`soc/core/notify.py`（全檔）、`soc/core/state.py`（drafts/orders/kv）、`skill/SKILL.md`，並延伸讀了 `cli.py`、`dialect.py`、`config.py`、`knobs.py`、`wind.py`、`flow.py`（approve/reject）、`observe.py`（pending/digest）、`briefing.py`、`research.py`、`dashboard_page.html`、`tests/test_dashboard.py`、`tests/test_step_mode_c_round.py`、`tests/test_wind.py`、`config/config.toml`。

## 總覽（八題的落點）

| # | 問題 | 地基現況一句話 | v3 最小掛點 |
|---|---|---|---|
| 1 | 動詞體系 | `register()` 兩種寫法並存；輸出統一走 `_show`＝`dialect.show`；人讀表格共用 `fmt_table` | 新子命令掛在既有 `cmd_*` 的 action 分支＋`register` 的 subparser；批次體驗複用 `pending` 的列出格式 |
| 2 | 通知鏈 | 預設 `json`＝只入 state、由 agent 代送並 `ack`；`webhook` 才由工具直送；LINE 明確歸 agent 端 | 在 `notify.queue` 的文字內容下功夫，不必新開通道 |
| 3 | 儀表板 | 前端已有「待審草稿」區（attention 分頁）；`ACTIONS` 白名單是唯一 API | 待審區加批次操作；雷達日報先複用既有 `digest` 或新加一條唯讀 verb |
| 4 | 批准體驗 | `ok`/`no` 一次一筆、冪等；一頁看全部 pending 的視圖已存在（CLI＋dashboard） | CLI 改 `nargs="+"` 迴圈；dashboard 前端依序多次 `act('ok')` |
| 5 | 部位宣告 | `[[wind.symbol]]` 是 config 內的 table array，解析進 `cfg.wind["symbol"]` | 新增 `[[wind.holding]]` 比新開 `[portfolio]` 區塊改動小得多；純展示不需要新表 |
| 6 | TTL/kv 先例 | 三種先例並存：專表 stamp（briefing）、單鍵 float（wind scan）、每日去重鍵（digest／wind research） | 觀察清單 overlay 用單一 kv 鍵存 JSON、讀取時惰性過濾到期 |
| 7 | knobs opt-in | 新旋鈕要三處同步：`DEFAULT_WIND`、`knobs.TABLE`、`_wind_settings` 型別檢查 | 全部 `guarded=False`、預設關；結果嵌進既有 `out["wind"]` 子字典，不新增頂層輪次鍵 |
| 8 | 臨時加觀察 | 沒有「執行期改、重啟丟棄」的既有機制；`config set` 是持久寫入 `local.toml` | `wind add` 寫 state 的 kv overlay，掃描的單一入口做合併——到期自動失效即「臨時」語意 |

---

## 1. 動詞體系結構

### register 怎麼寫

入口在 `cli.py:808-809`：`verbs_setup.register(sub, common)` 與 `verbs_data.register(sub, common)` 先後被呼叫。`common` 是共用 parent parser（`cli.py:636-669`），提供 `--config/--state/--data/--no-send/--json/--dialect`，全部用 `argparse.SUPPRESS` 讓它們在 verb 前後都合法。

`verbs_data.register`（`verbs_data.py:1116`）內部有兩種寫法：

- **簡易 verb**：內嵌的 `v(name, fn, help, *flags)` helper（`verbs_data.py:1118-1134`），處理三種 flag 形狀的正規化，`set_defaults(func=fn)`。用於 `find`、`log`、`onboard`。
- **多 action verb**：手刻 `add_parser`＋`add_subparsers(dest="action", required=True)`＋每個子命令一個 parser，最後父 parser `set_defaults(func=cmd_*)`。用於 `db`（`1168-1199`）、`briefing`（`1201-1211`）、`wind`（`1213-1237`）、`knowledge`（`1239-1272`）、`research`（`1274-1295`）、`config`（`1297-1315`）、`consent`（`1317-1334`）。`cli.py` 自己的熱路徑 verb（`step/tasks/answer/ok/no/ack/pending/status/...`，`cli.py:682-806`）也用同一個 `v()` 形狀定義。

所以新功能若是既有 verb 的新 action（如 `wind add`），照多 action 寫法在同一區塊加一個 `nsub(...)` 即可（wind 在 `verbs_data.py:1219-1236`）；若是全新頂層 verb，用 `v()` 那塊（`1118-1134`）最短。`cmd_*` 簽名一律 `(app, a)`，`a` 是 argparse namespace，回傳 int 或 result 物件。

### 輸出慣例：`_show`、`json=True` 的形狀、人讀表格

全 CLI 只有一個印出函式：`dialect.show`。`cli.py:33` 的 `_show = dialect.show`、`verbs_setup.py:773` 的 `_show = dialect.show`、`verbs_data.py:35` 從 `verbs_setup` 匯入同一個名字；`tests/test_core_result.py` 斷言三者是同一個物件（見 `verbs_data.py:28-34` 的註解）。

`dialect.show(a, obj, *lines, res=None)`（`dialect.py:392-418`）的契約：

- `a.json` 為真時，印出 `payload_for(...)` 的結果（`dialect.py:345-389`），**人讀 lines 全部被丟棄**（除非 verb 自己先判 `if not a.json` 拼空字串，部分 `cmd_*` 有這麼做，如 `cmd_find` 的 `verbs_data.py:127`）。
- JSON 形狀由「聲音（voice）」決定，與 verb 無關：facebook 聲音＝verb 傳入的 domain dict **原樣輸出**（`dialect.py:389`，註解明說 30+ 測試與 skill 檔案讀的就是這個形狀）；ptt／core 聲音＝包一層 envelope `{ok, rc/command, data: <domain dict>, ...}`（`dialect.py:373-388`）。傳入 `res=` 的 verb（如 `cmd_pending` 的 `cli.py:151-154`）讓 envelope 的 ok/rc 與實際 exit code 一致。
- `@PROG@`／`%PROG%` 佔位符在印出層統一被 `expand()` 換成當前程式名（`dialect.py:666-686`，遞迴處理 dict/list），所以命令文字可以安全地寫佔位符，不必在每個 verb 裡拼程式名。

慣例的 payload 形狀（facebook 聲音下 verb 親手組的 dict）：列表型多為 `{"rows": [...], "count": n}` 或專名鍵如 `{"pending": rows}`（`cli.py:153`）、`{"tasks": rows}`（`cli.py:75`）、wind 的 `{"board": ..., "order_id": ..., "last_scan_at": ...}`（`verbs_data.py:520-521`）。慣例是：**機讀欄位與人讀行並存於同一個 `_show(a, payload, *lines)` 呼叫**（`verbs_data.py:136, 162-163, 418, 469, 495, 521`），人讀行負責「下一步要打什麼指令」（payload 裡也常放 `"next": [...]`，如 `verbs_data.py:117-121`）。

人讀表格統一用 `util.fmt_table(rows)`（`util.py:189-212`）：dict 列以鍵為表頭、欄寬取該欄最大長度、`ljust` 對齊、兩空格分隔、rstrip 尾端空白。沒有任何 verb 自己拼對齊。

`_show_val` 只出現在一處：`cmd_wind` 的 `impact` 分支裡的區域函式（`verbs_data.py:445-446`），功能僅 `None -> "—"`。它不是共用 helper——`_wind_board_lines`（`verbs_data.py:360-389`）走的是另一條路（`"無歷史"`、`"是"` 等字串直接填格）。

### 哪條既有子命令最接近「批次列出＋逐條處置」

`pending`（`cli.py:113-161`，註冊於 `cli.py:747`）：一次列出全部等待者（資料來自 `observe.pending_payload`，`observe.py:191-228`，含 `pending` 與 `needs_human` 兩種狀態、依等待時間排序），每列三行——標題行（編號、等待小時、狀態、本文）、作者行、處置行（逐字給出可直接貼上的 `ok <id>`／`no <id> --reason "..."`／`trace d<id>`，含 blocked 時的 `--edit`/`--force` 分支，`cli.py:124-150`）。JSON 側 payload 是 `{"pending": rows}`，每列含 `draft_id/text/reasons/blocked/block_atoms/block_fix` 等可供前端逐條渲染的欄位。

其次是 `tasks`（`cli.py:73-78, 725-727`）：列出所有 open 工作單，人讀側走 `flow.order_line`（`flow.py:221-303`，每單-per-kind 給出對應的 `answer` 指令行），JSON 側 `{"tasks": rows}`。

另外 `ack` 是全 repo 唯一「一次處理多筆」的既有動詞形狀：`--ids` 用 `nargs="*"` 收多個 id，外加 `--all`（`cli.py:768-770`），執行交給 `state.ack_notifs(ids=…, all_=…)`（`state.py:1037-1052`）一次 SQL `IN (…)`)。

### 建議實作路徑＋風險

- **建議**：新「批次列出＋逐條處置」功能不要新造渲染路徑。列出層複用 `pending` 的形狀（payload 一個清單鍵＋每列帶處置指令欄位、人讀行用 `fmt_table` 或 `pending` 式三行），處置層複用 `ack` 的多 id 形狀（`nargs="+"`＋逐筆迴圈＋彙總 payload，見第 4 題）。新 action 掛在既有 `cmd_*` 的 if 鏈裡（wind 在 `verbs_data.py:403-522`），`register` 加一個 subparser（`1219-1236` 附近），不新增頂層 verb 除非語意獨立。
- **風險**：`_show` 的 JSON 形狀有三種聲音，dashboard 的 `unwrap_payload`（`dashboard.py:175-199`）靠「有 `ok/command/verb` 標記＋dict `data`」辨識 envelope——新 payload 若剛好長得像 envelope 可能被誤拆。payload 頂層避免使用 `data`、`ok`、`command`、`verb` 當鍵名（`test_dashboard.py:231-247` 已鎖此行為）。

---

## 2. 通知鏈：`notify.queue` 的訊息最終去哪裡

### 入口：queue 只是寫進 state

`notify.queue(st, kind, text, event_id)`（`notify.py:189-191`）只做一件事：`st.add_notif(kind, one_line(text), event_id)`，寫進 `notifications` 表（`state.py:1021-1031`；同 kind＋同 text 已 pending 則不重複建列）。`one_line` 把換行併成一行（`util.py:168-170`）。**queue 本身不送任何東西**，生產端（`flow.py`、`pacer.py`、`scout.py`、`observe.py` 的 digest）都只呼叫 queue。

### 出口：emit 在每輪尾巴，由 notifier 決定目的地

`step` 輪次最後呼叫 `notify.emit(self.cfg, self.st, self.notifier)`（`step.py:245`）。`emit`（`notify.py:274-338`）做三件事：依 `[[notify.routes]]` 分組（`228-271`，依 kind 第一條命中 route 決定管道，每組各自合併，節流額度全域共用）、節流（每分鐘 `max_per_min`，預設 6，透過 kv 的 `notif_window`/`notif_sent` 計數，`notify.py:209-221`）、合併（同組 pending 達 `merge_after`，預設 4，併成一則「N things need attention (merged…): 1) …｜2) …」，每則截 120 字，`notify.py:312-317`）。

三種內建 notifier（註冊於 `soc/core/providers/__init__.py:41-45`，組裝在 `notify.py:43-49` 的 `build`，選不到時降級為 state-only 的 `JsonNotifier` 並附上錯誤註記，絕不中斷該輪）：

1. **`json`（預設）**：`send` 回傳空字串（`notify.py:60-72`），訊息留在 state 為 pending，隊列由監督的 agent 在 `step --json` 的 `notifications` 欄位（`step.py:249`，形狀見 `notify.pending_payload`，`notify.py:198-202`）取走，agent 用自己的可信管道（Hermes 卡片、pi 聊天、Discord、LINE——見 `notify.py:1-18` docstring 與 `skill/SKILL.md:111-113, 131-139`）轉達後呼叫 `ack`（`cli.py:180-185`）關閉。工具文件明說：「Nobody … should open a second channel and start pushing on its own」（`notify.py:17-18`）。
2. **`stdout`**：印 `NOTIFY| <one_line>` 到終端（`notify.py:75-89`），印出即視為送達並自動 ack（`notify.py:351-354`，`_deliver` 對 stdout 特判）。
3. **`webhook`**：POST 到操作者宣告的 URL（`notify.py:103-186`），格式三種：`generic` `{text, identity}`、`discord` `{content}`（截 2000 字）、`telegram` `{chat_id, text}`（截 4096 字，`162-168`）。URL 與 token 只從環境變數「名稱」（`url_env`/`token_env`）或 secret 讀，絕不寫進 `config.toml`（`notify.py:114-117`、`config/config.toml:392-397`）。POST 得 2xx 才 ack（`170-186`），失敗留 pending 下輪重試。**LINE 明確不在 webhook 直送名單**：「LINE needs its own signature scheme and stays with agent-side adapters」（`notify.py:116-117`）。

設定面：`[notify]` 三鍵定義在 `config.py:57`（`DEFAULT_NOTIFY`）、`config.py:896` 的合併點、`knobs.py:494-508`（`provider` 限選 `json/stdout/webhook`，`guarded=False`）、出廠 `config/config.toml:385-388`（預設 `provider = "json"`、`max_per_min = 6`、`merge_after = 4`）。

### 手機上看到的一行長什麼樣、能不能帶可貼指令

以最常見的 pending 草稿通知為例，`flow.py:835-839` 產生的文字是：

```
Draft #12 for event #34 ('林小明') waits for approval [first_seen_author]: <草稿前120字> — @PROG@ ok 12 / @PROG@ no 12
```

主動發言草稿同形（`flow.py:577-580`）。送達路徑決定它在手機上的樣子：

- **agent 代送（預設主要路徑）**：agent 從 `step --json` 讀到的是 `dialect.show` 已經 `expand()` 過的版本（`dialect.py:408-409`，程式名佔位符已換成實際的 `facebook`/`ptt`/`soc`），再由 harness 的通知規則送到綁定的聊天室（`skill/SKILL.md:131-135` 提醒先查綁定、送測試通知驗證）。這一路上指令是可直接貼上的。
- **webhook/stdout 直送**：`notify.py` 全檔沒有任何 `expand` 呼叫，`@PROG@` 會原樣出現在訊息裡（`StdoutNotifier.send` 的 `notify.py:88`、`WebhookNotifier.payload` 的 `162-168` 都只做 `one_line`）。在這種部署裡「可貼的指令」要成立，生產端文字應改用已展開的程式名或在 `send` 前展開——這是現況的一個缺口，v3 若要「通知帶指令直送」需先決定修在哪一層（每個生產端自己拼 `dialect.prog()`，或 `notify.queue` 統一展開——後者會動到已存行的語意，宜評估）。
- **合併模式的截斷風險**：pending ≥ `merge_after`（預設 4）時併成一則、每則截 120 字（`notify.py:313-314`），而指令在多數通知文字的**尾端**——合併時指令最可能被截掉。第 4 題的批次體驗若依賴通知行帶指令，合併門檻與截斷位置要一併考慮（例如把指令放每則開頭，或合併時保留尾段）。

### 建議實作路徑＋風險

- **建議**：v3 不需要新通知管道。需要在通知裡帶的動作指令，在「生產端組字串」時照既有慣例寫 `… — @PROG@ ok <id> / @PROG@ no <id>`（`flow.py:839` 的形狀），並注意兩點收尾：(a) 若部署使用 webhook 直送，在 `notify` 層統一對 text 做 `dialect.expand`（加在 `_deliver` 或各 notifier 的 `send` 前），並補測試鎖住；(b) 合併截斷改為保留尾段指令或提高逐則上限，避免「通知到了但指令沒了」。
- **風險**：`notify.queue` 存的是未展開字串、而 `step --json` 顯示的是展開後字串——若直接在 queue 層展開，`status`/`pending` 等讀舊行路徑的顯示會跟著變。改動前先盤點讀取端（`notify.pending_payload`、`observe.status` 的 `unacknowledged`）是否也經 `expand`。

---

## 3. 儀表板：ACTIONS 白名單、render 模式、新增區塊路徑

### ACTIONS 白名單機制

`dashboard.py:50-69` 的 `ACTIONS` 是頁面能呼叫的**唯一 API 表**：鍵是 verb 字面（多詞 verb 用空格鍵，如 `"briefing show"`、`"wind show"`，執行時 `verb.split()` 拆開，`dashboard.py:90`），值是該 verb 允許的欄位名→型別（`bool`/`int`/`str`）。`action_argv`（`76-112`）是唯一的守門人：

- verb 不在表內 → `BadRequest`；
- 欄位不在該 verb 的 spec 內 → 拒絕（不 pass-through）；
- `bool` 欄位：`True` 才變成 `--flag`，且必須是真 bool；
- `int` 欄位：必須是非負整數且 `bool` 不算 int（`100-104`），以位置參數形式附加（唯一的 `draft` 欄位，`ok`/`no` 用）；
- `str` 欄位：上限 500 字（`MAX_FIELD`，`43-44`），變成 `--flag <value>`；
- 特例：`no` 必須帶 `reason`（`110-111`）。

`tests/test_dashboard.py:35-57` 鎖住的正是這張表：列出的 verb/欄位組合產生正確 argv；未列 verb（`"scope"`）、未列子命令（`"briefing delete"`）、未宣告欄位、型別錯誤（`"7; rm -rf /"`、bool 冒充 int）、`no` 缺 reason、501 字字串，全部被拒。**注意：測試沒有斷言 ACTIONS 的完整集合**，所以新增一條 verb 不會直接讓舊測試變紅，但新條目應比照在同一測試檔加一列正一列反。

其餘安全形狀（供新增區塊時勿踩）：部署以 shared ledger 的 key 定址、絕不接受請求帶路徑（`dashboard.py:120-145`）；非 loopback 監聽要 `--allow-remote`（`690-697`）；寫入呼叫要 token（`_stable_token`，`652-680`）＋ Origin 與 Host 檢查（`574-595`）；實際執行是對該部署自己的 `--config/--state` 跑真 CLI 子程序並加 `--json`（`run_action`，`148-172`）。

### render* 函式模式與現有 wind 區塊

後端（`dashboard.py`）不渲染畫面：`deployment_detail`（`384-535`）跑一次 `status` 子程序、unwrap 三種聲音的 payload（`175-199`）、把欄位裁成頁面需要的形狀（`pending_detail`、`notifications_detail`、`scope_detail`、`pipeline` 等，`454-460, 526-527`），外加唯讀直查 DB 的已處理草稿歷史（`_draft_history`，`348-381`，`mode=ro`）。dashboard 自己不寫任何 state（docstring `dashboard.py:1-23`）。

前端是獨立檔 `dashboard_page.html`（`dashboard.py:538-543` 以 package data 載入）。動作從 `act(verb, fields, opts)`（`dashboard_page.html:657-695`）出去；回來的 JSON 先 `unwrap` 成 domain dict，再交給 `renderStructured(verb, data, box, answer)`（`737-792`）依 verb 字串分派：`tasks→renderTasks`、`pending→renderPendingList`、`wind show→renderWindShow`（`746`）、`briefing show→renderBriefingShow`（`747`）、`digest` 直接 `<pre>` 顯示（`757-763`）、其餘結果型 verb 走通用 kvTable（`784-791`）。`renderWindShow`（`1103-1143`）是標準範本：關閉時顯示 warn 行、上次掃描時間、工作單號、然後一張欄位與 CLI `_wind_board_lines` 對齊的表格。

頁面分頁結構（`ensure()` 建構，`1402-1537`）：overview／attention（待處理）／scope／briefing／knowledge／records。**「待審草稿」區塊已經存在**：attention 分頁的 `#pending-box`（`1404-1405`）由 detail 的 `pending_detail` 經 `renderPendingList→pendingCard`（`825-895`）渲染，每張卡有自己的批准（`act('ok', {draft, force})`，`869-876`）與退回（`act('no', {draft, reason})`，`877-887`）按鈕；另有手動輸入 id 的一行（`1407-1427`）。knowledge 分頁底部有 wind 區塊（`1486-1494`），按鈕經 `loadWindBox`（`1547-1550`）呼叫 `wind show`。

JS 品質慣例：`tests/test_dashboard.py:289-307` 把 `<script>` 抽出來寫成暫存檔跑 `node --check`（node 不在 PATH 時 skip）；`test_the_page_carries_the_token_and_no_external_asset`（`75-82`）鎖「頁面無任何 `http://`/`https://` 外部資源」。

### 建議實作路徑＋風險

- **待審草稿批次操作**：區塊已存在，最小改動是在 `pendingCard`/attention 區加「全選／逐筆狀態」的前端邏輯，送出時依序多次 `act('ok', {draft: id, force: false})`——`act` 本身有 single-flight 守衛（`if (running) return`，`659`；`setRunning` 鎖全部按鈕，`640-647`），且每次寫入 verb 結束後自動清快取重抓 detail（`689-692`），所以前端迴圈 `await` 逐筆呼叫即可，**後端零改動、ACTIONS 零改動**。若要所有-or-到一半可續的批次語意，後端需要能收多 id 的欄位（現行 spec 只支援標量，見第 4 題），那才需要碰 `action_argv`＋測試。
- **雷達日報區塊**：兩條路。(a) 最小：複用既有 `digest` verb（已在 ACTIONS，`dashboard.py:54`；已在前端有「摘要」按鈕與 `<pre>` 渲染，`757-763`），把雷達資訊加進 `observe.digest_text`（`observe.py:593-629`）的文字裡——digest 本身已在每日由 `digest_maybe` 經 notify 排程一次（`observe.py:632-655`，kv 的 `digest_last_day` 防重複），前端加一個區塊呼叫 `act('digest')` 並渲染同一段文字即可。(b) 若雷達需要結構化欄位（前端表格）：新增唯讀 verb（如 `wind radar`），要三處同步——`cmd_wind` 新 action、`register` 加 subparser、`ACTIONS` 加 `"wind radar": {}`、前端 `renderStructured` 加分支（比照 `746` 的 `wind show` 一行）＋一個按鈕區塊（比照 `1486-1494`）。路徑 (b) 的前端渲染可複用 `renderWindShow` 的表格骨架。
- **風險**：新 verb 的 payload 若是 envelope 形狀會被 `unwrap_payload` 拆層（見第 1 題風險），新區塊的欄位路徑要對準拆層後的 domain dict；JS 改動必須過 `node --check` 那條測試（`test_dashboard.py:289-307`）——沒有 node 的環境會 skip，CI/本機驗的時候留意它是不是真的有跑。

---

## 4. 批准體驗現狀

### `ok`/`no` 一次一筆，能力邊界在哪

`ok` 的註冊是單一位置參數 `draft_id: int`（`cli.py:748-749`），`no` 同形加 `--reason`（`765-767`）。執行層 `flow.approve(st, cfg, writers, draft_id, edit=None, force=False)`（`flow.py:882-1001`）一次處理一筆，內部自己做完：狀態檢查（`pending`/`needs_human` 才可批，其餘冪等回傳成功，`889-891`）、文字再經 humanize 管線（`895-897`）、平台規則再檢一次（`917-939`，blocked 且未 `--force` 時 rc 2 打回並附修正說明）、寫 draft 備註、入 pacer 佇列、關 gen 單、排 `approved` 通知（`990-1001`）。`flow.reject`（`flow.py:1004-1059`）同樣一筆，退回理由會帶進重開的 gen 單 `style_hint`（`1026-1047`）。

`--edit` 與 `--force` 都是**逐筆語意**：edit 是「換這筆的文字」，force 是「這筆越過平台規則」。任何批次設計都必須回答這兩個旗標在多筆時怎麼辦（建議：批次模式拒絕 `--edit`；`--force` 是否允許批次帶，要明確決策，因為它對每筆的記錄備註不同）。

### 一頁看全部 pending 的視圖：已經有兩個

- CLI：`pending`（`cli.py:747`）列全部，格式見第 1 題；`status` 人讀行也印 pending 計數與通知數（`cli.py:241-242`），JSON 側 `pending_drafts` 是完整清單（`observe.py:127`）。
- Dashboard：attention 分頁的待審區（`dashboard_page.html:1404-1405`，卡片渲染 `831-895`），資料來自 `deployment_detail` 的 `pending_detail`（`dashboard.py:432, 454-459`），每 15 秒自動重抓 detail（測試鎖住此行為，`test_dashboard.py:281-286`）。records 分頁另有已處理歷史（`_draft_history`，排除 pending，`dashboard.py:370`）。

換言之「看全部」不是缺口；缺口是「一次處置多筆」。

### 批次批准（逐筆 ok）的現行成本

現行逐筆成本＝每筆一次完整 CLI 程序啟動：載入 config、開 DB、建 writers/pacer（含平台規則檢），dashboard 路徑下 `run_action` 每次 `subprocess.run`（`dashboard.py:157-163`，timeout 上限 1200 秒）。以假設每筆約 0.3–1 秒（程序啟動＋DB＋管線檢），10 筆約 3–10 秒、30 筆約 10–30 秒，且前端 `act` 的 single-flight（`dashboard_page.html:659`）強制循序、不能並行點擊。好消息是 `approve` 對已結算的草稿冪等（`flow.py:889-891`），逐筆部分失敗後重跑安全；rc 2 是常態結果（blocked/needs_human）而非例外（`flow.py:923-939, 975-989`），批次迴圈必須把 rc 2 視為「該筆未過、繼續下一筆」。

### 建議實作路徑＋風險

- **建議（CLI）**：把 `ok`/`no` 的位置參數改 `nargs="+"`（向後相容單筆），`cmd_ok`/`cmd_no` 迴圈呼叫既有 `flow.approve`/`flow.reject`，收集逐筆 `{draft_id, ok, rc, msg, action_id?}`，payload 例：`{"results": [...], "count": n, "failed": k}`；人讀行逐筆一行加彙總行；exit code 約定「全過 0、任一未過 2（needs_human 語意所在區間）」或至少不回 0 冒充全過。批次模式下拒絕 `--edit`（錯誤訊息明說逐筆改字請用單筆）。
- **建議（dashboard）**：前端先用第 3 題的「依序多次 `act`」方案（後端零改動）；若之後需要伺服器端批次（例如一次 token、一次程序），再在 `ACTIONS` 新增如 `"ok many"` 並擴充 `action_argv` 收清單欄位——這要同時改白名單型別邏輯（`dashboard.py:91-109` 目前只認 bool/int/str）與對應測試，成本較高，排在後面。
- **風險**：`approve` 內部在批核當下重跑管線與平台檢（`flow.py:895-939`），批次迴圈中前筆的入列會影響後筆的 dedup/pacer 狀態嗎——需在實作時用連續兩筆同文測試驗證；`no` 的批次共用同一 `--reason` 字串（每筆的 `note` 與重開 hint 都會帶同一句），若產品語意要求逐筆理由，批次 `no` 就只能提供單一理由，UI 要先講明。

---

## 5. 部位宣告的配置模式

### `[[wind.symbol]]` 怎麼被解析進 cfg

解析在 `config.py:329-361` 的 `_wind_symbols`：`raw["wind"]["symbol"]` 必須是 dict 行的清單（單行 dict 也接受，會包成一列，`339-340`）；每行驗：是 table、 `symbol` 非空、`symbol` 唯一（重複直接 `ConfigError`，理由寫明「symbol 是 wind_observations 的 row id，重複會互相覆寫」）；`aliases` 可為清單或逗號字串（`356-359`）。結果是 `[{"symbol": …, "aliases": […]}]`。

掛載鏈：`_wind_settings`（`config.py:364-388`）先用 `DEFAULT_WIND`（`config.py:99-107`，含 `"symbol": []`）的鍵集合做未知鍵拒絕（`371-375`：`[wind]` 出現未宣告鍵就 `ConfigError` 列出 known 清單），逐鍵型別化（bool 走 `_toml_bool`、數字走 `_briefing_number` 並拒絕字串數字），最後 `out["symbol"] = _wind_symbols(raw)`（`387`），存進 `Config.wind` 這個 dict 欄位（`config.py:573-576`）。`load()` 的掛載點在 `config.py:905`。出廠範本在 `config/config.toml:518-537`（整段註解掉，預設關）。

`knobs` 側：`TABLE["wind"]["symbol"]` 是 `LIST` 型、註解寫明「hand-edited in config.toml」，`guarded=False`（`knobs.py:593-599`）；`allowed("wind")` 把 TABLE 與 DEFAULT 的鍵聯集（`knobs.py:796-811`），`default_of` 對 wind 走 `DEFAULT_WIND`（`741-745`），`current()` 對「config 上有 dict 欄位」的 section 走通用路徑（`946-948`）。`tests/test_wind.py:95-99` 鎖住「DEFAULT_WIND 的每個鍵都在 knobs.allowed('wind') 裡」。

掃描端怎麼吃：`wind.parse_symbols(wind_cfg)`（`wind.py:73-93`）把 `cfg.wind["symbol"]` 轉成帶編譯好 matcher 的列；呼叫點有三個——`_scan`（`wind.py:258`）、`cmd_wind impact`（`verbs_data.py:437`）、`sync_prices`（`wind.py:759`）。

### 同 repo 的其他 table-array 先例（兩種存法）

- **存進 section dict**：`[[wind.symbol]]` → `cfg.wind["symbol"]`（上面這條）。
- **存成 Config 的獨立清單欄位**：`[[briefing.source]]` → `cfg.briefing_sources`（解析 `config.py:311-326`、掛載 `902`）；`[[research.endpoint]]` → `cfg.research_endpoints`（解析 `config.py:454-479`、掛載 `904`）。這兩者與所屬 dials 分開欄位，因為列本身有方法（briefing 的來源健康表以 name 為主鍵、research 的端點有選擇次序邏輯）。
- **原樣留在 raw dict**：`[[notify.routes]]` 不經型別解析，`cfg.notify["routes"]` 原樣保留（`config.py:896` 的 `_merge`），讀取時由 `notify._routes`（`notify.py:228-264`）逐列組裝。

### 建議實作路徑＋風險

- **建議：`[[wind.holding]]`，不要新開 `[portfolio]`。** 與 `[[wind.symbol]]` 同形：`DEFAULT_WIND` 加 `"holding": []`（`config.py:99-107`），`_wind_settings` 加對應解析（比照 `_wind_symbols`：`symbol` 非空＋唯一、`label` 為字串、選填 `budget` 驗數字型別（拒字串，`_section_number` 的形狀，`config.py:205-219`；注意既有 `_briefing_number` 的錯誤訊息寫死 section 名為 "briefing"，`config.py:222-224`，新檢查應傳對 section 名或小幅泛化，別讓錯誤訊息指錯區塊）），knobs 的 wind 區段加一條 `holding` 的 LIST 條目（`knobs.py:586-644`，`guarded=False`，比照 `symbol` 的「hand-edited」註解）。新開 `[portfolio]` 區塊要多動：`Config` 新欄位、`_portfolio_settings`、load 掛載點、`knobs.TABLE` 新 section 及其在 `default_of`/`allowed` 兩張對照表裡的登記（`knobs.py:738-743, 793-797`），且語意上「部位」在 v3 是 wind 的展示視角，不是跨模組的通用概念——跟 wind 綁在一起符合現有風格，也讓 `wind show`／dashboard 的 wind 區塊成為唯一渲染面。
- **state 不需要新表（若維持純展示）**：holding 列只需要按 `symbol` 字串 join 到 `wind_observations`／`wind_prices`（`state.py:692-730`）與當日板面。唯一需要決策的語意：`holding.symbol` 是否必須同時出現在 `[[wind.symbol]]`？建議不強制（沒被監測的部位就顯示「無觀測資料」），但解析時可選擇性的在 `config show`／doctor 提示未監測——不要用 `ConfigError` 擋載入，因為部位宣告與監測清單的調整節奏不同步是常態。
- **風險**：`known = set(DEFAULT_WIND)`（`config.py:371`）是嚴格白名單——`DEFAULT_WIND`、`_wind_settings`、`knobs` 三處漏一處都會變成「config 載入失敗」或「knobs 找不到鍵」；`test_wind.py:95-99` 只鎖了 allowed 方向，實作時應比照補 knob describe 與型別拒絕兩條測試。另注意 `budget` 若給了語意（金額上限？曝險參考？），文件與 knobs 的 why 字串必須說清「僅展示、不參與任何計算」，與 `wind_prices` 「display only」的既有定位一致（`wind.py:28-32`）。

---

## 6. TTL／kv 過期模式先例

### 先例一：briefing 的 per-source stamp（專表＋讀取時 TTL）

排程狀態不在 kv，存在專表 `briefing_sources`（`state.py:75-78`，主鍵是來源名）。`briefing._attempt` 在抓取前先寫 `last_attempt`（`briefing.py:504-511`），`_finish` 寫 `last_ok/last_error/last_items/last_new`（`514-524`）；是否到期由 `refresh` 逐來源比 `now - last_attempt >= refresh_every_s`（`briefing.py:610-613`），`_next_due`（`578-589`）算最近的到期來源。項目層是另一種 TTL：`select` 在讀取時以 `now - ttl_s` 過濾（`briefing.py:661-680`，舊項目留到 ttl 才消失），且寫入時由 `_prune` 依 `keep_s` 真刪過期列（`560-565`）。即「**過期判定在讀取當下做，刪除可延遲**」。

### 先例二：wind 的 KV_SCAN_KEY 與每日去重鍵（kv 單鍵）

`wind.KV_SCAN_KEY = "wind_last_scan_at"`（`wind.py:46`）：`scan_if_due` 以 `st.kv_float` 讀上次戳記（`245-248`），決定要掃時**先寫戳記再掃描**（`249`，註解明說比照 briefing 的「stamp before scanning」），掃描失敗靠下次自然重試不靠回滾。同模組的 `auto_research` 去重用另一種 kv 形：鍵字串本身編入語意——`f"wind_research_{sym}_{today}"`，存在即視為今日已排、絕不重排（`wind.py:331-346`）；这类鍵每符號每日一列、永不主動清（量級小，屬於「接受只增不減」的一類）。

kv 的基本 API 在 `state.py:271-295`：`kv_get/kv_set/kv_del/kv_int/kv_float`，值一律存 TEXT（上層自己決定要不要 `str()`／JSON）。同一 `State` 上沒有「列出全部 kv 鍵」的公開方法——要枚舉必須自己下 SQL（repo 內有直接用 `st._all` 的先例，如 `observe.trace` 的 `observe.py:255, 267`）。

### 先例三：digest 的每日戳記與 consent 的 JSON blob

`observe.digest_maybe` 用 `kv` 存 `digest_last_day = today_str`（`observe.py:638, 653-654`）：值等於今日就跳過，是一種「用日期當冪等鍵」的存法。`consent.py:83-139` 則證明 kv 放整塊 JSON 是既有慣例（consent record 用 `jread(st.kv_get(...))` 讀、`json.dumps` 寫回，`119, 139`）。

### 建議實作路徑＋風險

- **結論：現有 kv 夠用，不需要新表（第一版）。** 最乾淨的存法是**單一 kv 鍵存一條 JSON 清單**，例如鍵 `wind_watch_overlay`，值為 `[{"symbol": …, "aliases": […]?, "added_at": …, "expires_at": …, "source": "manual"|"discovery"}]`。理由：(a) 有 `consent` 的 JSON-in-kv 先例；(b) kv 沒有枚舉 API，逐符號鍵（`wind_watch_<sym>`）要列舉就得自寫 SQL 掃 kv 表，反而更髒；(c) overlay 本來就該整體讀、整體過濾、整體寫回，單鍵正合形狀。
- **過期語意照 briefing 的 select 模式**：每次取用 overlay 時先以 `expires_at > now` 過濾（讀取當下判定，不依賴背景清理程序）；若過濾掉的列非空，順手寫回修剪後的清單（惰性清理）。部署停擺數日後重啟，過期列第一次讀取就被濾掉，不需要任何 sweeper——這與 `select` 的 `now - ttl` 過濾（`briefing.py:665`）同構。
- **新表升級的觸發條件**：當 v3 需要「逐符號查詢歷史／稽核誰在何時加了什麼／多程序並行寫入不丟更新」時，再比照 `wind_observations`（`state.py:90-96`）加一張 `wind_watch` 表（`symbol` 主鍵、`expires_at`、`added_at`、`source`）。單鍵 JSON 的主要弱點是併發讀-改-寫（兩個 `wind add` 同秒執行可能互相覆寫）；目前 CLI 程序模型下這是低風險，但寫入端應做「讀整清單→合併→寫回」並在文件寫明此限制。
- **風險**：JSON 損壞時的降級策略要先定（比照 `jread` 的預設值給空清單並在診斷面留一字，別讓單一壞值打死掃描——`wind._scan` 的錯誤契約是 swallow 成回傳 dict 的 `error` 欄，`wind.py:252-254`；overlay 解析失敗應歸同一類）。

---

## 7. knobs 的 opt-in 原則

### 新旋鈕的三處同步

以 wind 的 v2 旋鈕（`auto_research`、`price_sync`、`prompt_context`）為範本，一個新鍵要三處一致：

1. **預設值唯一來源**：`config.py` 的 `DEFAULT_WIND`（`99-107`）加鍵與預設。`knobs.py` 明說「Defaults are never duplicated here」（`17-19`），`default_of` 對 wind 一律回 `DEFAULT_WIND` 的值（`knobs.py:741-745`）。
2. **註冊表條目**：`knobs.py` 的 `TABLE["wind"]`（`586-644`）加一行 `k(TYPE, why, guarded, readers, unit, …)`。`k()` 本體在 `knobs.py:225-242`。wind 既有條目全部 `guarded=False`（只數數、只展示、只排研究單，不改變「送什麼／何時送」）。
3. **載入端型別檢查**：`_wind_settings`（`config.py:377-386`）的 bool／數字迴圈要收錄新鍵，否則新鍵會被 `known` 白名單拒掉（`371-375`）或以未型別化的值混入。`allowed("wind")` 是 TABLE 與 DEFAULT 聯集（`knobs.py:796-811`），所以漏註冊表會讓 `config explain` 看不到、漏 DEFAULT 會讓白名單拒載——這就是 `test_wind.py:95-99` 只鎖了一半方向的原因，另外一半（describe／coerce 走得通）由 `test_core_result.py`「走遍每個已註冊鍵的每一扇門」的契約測試（`knobs.py:808-809`、`verbs_data.py:808-810` 註解）兜底。

`guarded` 的代價要說清：`guarded=True` 的鍵會進 consent 快照（`knobs.snapshot`，`knobs.py:1206-1216`，經 `guarded_keys()`，`1185-1203`），意思是一改它就要重新同意才能送訊。只影響「看什麼／數什麼／排不排研究」的新鍵應維持 `guarded=False`，與 wind 區段現行全 False 一致；只有當新旋鈕會改變送出內容、頻率或對象時才設 True。

### 「預設關不影響預設輪次」怎麼被驗證

`tests/test_step_mode_c_round.py:57-65, 179-186` 鎖的是**輪次輸出的頂層鍵集合**：mode A 的 `step --json` 欄位集合必須恰好等於 `MODE_C_KEYS` 減掉 `collect`，多一個鍵就是 contract change。另外 `wind` 鍵本身是在此約束下加入的先例（該檔 `59-60` 註解：「`wind` joined when the heat watch landed: every round answers whether it scanned, skipped, or failed — off is a value」）。`step.py:224` 無條件寫 `out["wind"] = wind.scan_if_due(...)`，而 wind 關閉時回傳的 dict 形狀固定（`wind.py:241-242` 的 `{"enabled": False, "scanned": False, "skipped": "off"}`）——也就是說「key 永遠在、值誠實說 off」是既有慣例。`auto_research`/`price_sync` 更進一步：結果嵌在 wind 子字典裡（`wind.py:310-321`：`research_queued`、`prices`），關閉時該子鍵根本不存在，錯誤也只進子字典的 `errors` 欄。

### 建議實作路徑＋風險

- **建議**：v3 新功能一律「預設關的 bool 旋鈕（放進 `DEFAULT_WIND`＋`knobs` 註冊、`guarded=False`）＋結果嵌進既有 `out["wind"]` 子字典＋執行端比照 `_scan` 尾段的 try/except 包裝（`wind.py:310-321`，失敗記一行進子字典、不拖垮掃描）」。不要新增頂層輪次鍵——那會讓 `test_step_mode_c_round.py:186` 的精確集合斷言變紅，正確做法是刻意更新 `MODE_C_KEYS` 並在檔頭註解寫明（該檔註解本身就是這樣記錄 wind 加入的，`59-60`）。新鍵上線時同步補三條測試：`test_wind.py` 的 allowed 方向（已存在、自動涵蓋）、一個「旋鈕關閉時 `scan_if_due` 回傳的形狀不變且無副作用」的測試、一個上線時開啟的冒煙測試（比照 `auto_research` 的測試面）。
- **風險**：`knobs.coerce` 對 `LIST` 型別只會逗號切分（`knobs.py:1084-1085`）——table-array 類鍵（`wind.symbol`、`wind.holding`）在 knobs 註解裡都寫「hand-edited」（`knobs.py:593-595`），且 briefing.source／research.endpoint 有硬拒絕分支（`knobs.py:1005-1014`）但 wind.symbol 沒有：`config set wind.symbol 2330` 會把字串清單寫進 `local.toml`，下次載入時被 `_wind_symbols` 以「rows must be tables」拒絕（`config.py:343-345`）。v3 若新增 holding 的 LIST 註冊，建議同批補上 wind 的拒絕分支，避免這個既有陷阱擴散。

---

## 8. CLI 對「臨時加觀察」的支持先例

### 既有機制盤點：「執行期改、下次丟棄」幾乎不存在

- **`config set` 是持久的，不是臨時的**：寫入 `config/local.toml`（`config.py:1014-1024` 的 `update_local`，由 `verbs_data.py:705-728` 的 `cmd_config set` 呼叫），下次啟動仍然生效，直到 `config unset`（`verbs_data.py:729-754`）刪除該鍵為止。且如上題所述，table-array 類鍵根本不適用 `config set`（wind.symbol 的陷阱，`knobs.py:1084-1085`＋`config.py:343-345`）。`config show` 會標出每個值來自哪一層（`verbs_data.py:676-703`），所以「從哪來」可查，但「何時自動失效」沒有任何機制。
- **kv／state 是「不進 config、但重啟不丟」的那一層**：persona 切換寫 kv 的 `persona`/`persona_identity` 並清掉 `goal`（`persona.py:173-175`）、scope 在 `containers` 表、notables 在專表——它們的共同點是「機器狀態進 state DB、不進 `config.toml`」，存活到被明確移除或被 retention 清掉為止。**沒有任何一處是「以時間自動失效的配置覆寫」**——TTL 觀念只存在於 briefing 項目（讀取時過濾，`briefing.py:661-680`）與 events 的過期掃除（`state.py:561-569`）。
- **程序內覆寫存在、但跨不了程序**：`App` 在單一 `step` 程序內的組態是載入當下的快照（`cfg.reload()` 只給 `onboard` 這種同程序多寫場景用，`config.py:601-606`）；dashboard 的每次 `act` 都另開子程序重載 config（`dashboard.py:157-163`），所以「只改這次執行」在現行架構裡沒有對應物——每個 CLI 呼叫都是一次全新載入。實驗性的「下次啟動就消失」只能用「存進 state＋到期日」來模擬。

### `wind add <symbol> --days 14` 落地分析

掃描吃觀察清單的路徑收斂在一個函式：`wind.parse_symbols(wind_cfg)`（`wind.py:73-93`），三個呼叫點分別是掃描本體（`wind.py:258`）、`wind impact`（`verbs_data.py:437`）、價格同步（`wind.py:759`）。此外 `wind show` 的人讀標頭直接數 `len(w['symbol'])`（`verbs_data.py:511-513`）——只改 parse_symbols 還不夠，顯示面也會漏算 overlay。

### 建議實作路徑＋風險

- **建議**：在 `wind.py` 新增單一入口 `effective_symbols(cfg, st, now=None)`（名稱可議）：`parse_symbols` 的結果為底（config 宣告為準），再合併 kv overlay 中未到期且未與 config 重複的列；合併後順手把過期列修剪寫回（第 6 題的惰性清理）。三個呼叫點（`_scan`、`impact`、`sync_prices`）與 `wind show` 的計數標頭全部改走這個入口——overlay 只掛在這一層，掃描熱迴圈與 `parse_symbols` 純函式保持不動，既有 wind 測試不受影響。`wind add` 做成 `cmd_wind` 的新 action（`verbs_data.py:392-522` 的 if 鏈加一支、`1219-1236` 附近加 subparser）：寫入 kv JSON（含 `added_at`/`expires_at = now + days*86400`/`source`），存在（symbol 已在 config 或 overlay 未到期）時冪等回報、不重複建列；另加 `wind watch`（或 `wind add --list`）列出目前有效的 overlay 與到期時間——沒有列舉介面，使用者只能靠 `wind show` 猜。話題自動發現的路徑同理：發現端只往同一份 overlay 寫一列（`source="discovery"`），掃描入口無感。
- **風險**：(a) 去重語意要先定：overlay 的 symbol 若與 config 重複，建議「不建列、回報已在正式清單」；若同 symbol 在 overlay 有 aliases 增補需求，合併規則（聯集還是 config 為準）要寫進去並讓 `parse_symbols` 的呼叫端一致。(b) `wind_observations` 的主鍵是 `(symbol, day)`（`state.py:90-95`）：overlay 加入後，基線是用該符號在加入前的歷史列算（誠實的「無歷史」是 `heat_for` 的既有行為，`wind.py:223-225`），不要回填假基線。(c) 過期當下不會有任何通知或記錄——若 v3 需要「臨時觀察到期」的能見度，要在 `wind show` 或 dashboard 的 wind 區明確列出剩餘天數，否則到期消失會被誤讀成故障。

---

## 附：v3 實作順序建議（依改動半徑由小到大）

1. **通知文字收尾**（第 2 題）：`notify` 層展開 `@PROG@`、合併截斷保留指令——兩處小改＋測試。
2. **雷達日報**（第 3 題路徑 a）：`digest_text` 加 wind 段落（純讀 `wind_observations` 與當日板面），dashboard 加一個呼叫既有 `digest` 的區塊；皆不動 ACTIONS 表。
3. **部位宣告**（第 5 題）：三處同步加 `holding`（config 解析＋knobs 註冊＋`config.toml` 範本註解段），渲染掛在既有 `wind show` 與 dashboard 的 `renderWindShow`。
4. **批次批准**（第 4 題 CLI 側）：`ok`/`no` 改 `nargs="+"` 迴圈＋逐筆彙總 payload；dashboard 前端依序 `act` 為第二階段。
5. **臨時觀察**（第 6、8 題）：kv JSON overlay＋`effective_symbols` 單一入口＋`wind add/watch`；建議在步驟 3 的 config 變更完成後做，避免同時動 config 與 state 兩面難以歸因。
6. **新旋鈕**（第 7 題）隨各功能就近加入，預設關、`guarded=False`、結果嵌進 `out["wind"]`。
