# wind v3 實作計畫（M10–M15）

規格出處：`analysis-v3.md`（決定表 D1–D14）；工程事實出處：
`research-discovery-v3.md`、`research-ux-v3.md`（行號以調查當下為準，實作前
先讀實際程式）。派工分三輪：**D（引擎）∥ F（批准與通知）→ E（overlay/部位/
日報文字）→ G（文件＋整合測試＋提交）**。每棒不 commit；最終由收尾棒統一提交。

## M10 話題發現引擎（Agent D）

檔案：`soc/core/wind.py`、`soc/core/flow.py`、`soc/core/config.py`、
`soc/core/knobs.py`、`tests/test_wind.py`（末段新增，既有不動）。

1. 設定鍵（全進 `DEFAULT_WIND`→`_wind_settings` 型別檢查→knobs 註冊，
   全 `guarded=False`）：`topic_scan`(False)、`topic_refresh_every_s`(21600，
   理由寫進 why：近窗 7 日配短節律是純浪費)、`topic_recent_days`(7)、
   `topic_baseline_days`(28)、`min_topic_events`(5)、`min_topic_ratio`(2.0)、
   `min_topic_authors`(3)、`topic_max_board`(12)、`topic_map`(LIST, hand-edited)、
   `auto_watch`(False)、`auto_watch_days`(14，本棒只登記，E 棒使用)。
2. `_wind_topic_map(raw)` 仿 `_wind_symbols`：keyword 非空且唯一、symbols
   字串清單（容忍逗號字串）；`parse_topic_map(wind_cfg)` 折疊後配對。
3. `tokenize(text) -> set[str]` 純函數＋`TOKENIZER_MODE = "bigram"` 常數
   （D2 口徑；停用詞為模組常數集合，ASCII 虛字＋CJK 常見功能 bigram）。
   簽名就是日後 jieba 的替換面。
4. `scan_topic_rows(rows, topic_cfg, self_norms, now, tz)` 兩遍式（D1/D4）：
   回 `{candidates: [...], scanned_rows, unknown_ts, tokenizer}`；
   `topic_heat(keyword, ...)` 輸出欄位全同 `heat_for`＋`recent_days`/
   `symbols`/`mapped`（D10）。純函數、無 DB。
5. `scan_topics_if_due(cfg, st, now, wind_cfg)`：獨立戳記
   `KV_TOPIC_SCAN_KEY = "wind_topic_last_scan_at"`（先蓋戳再掃、失敗吞進
   dict）；讀 35 日列一次（比照 `wind_events` 窄欄位）；升溫話題→
   `flow.open_wind_topic(st, cfg, payload)`（payload 依調查報告 §7 形狀，
   板面截 `topic_max_board`）。回傳 dict 掛進 `scan_if_due` 回傳的 `"topic"`
   子鍵；符號掃描照常先行、話題壞了不影響符號結果（各自 try）。
6. `flow.py`：`ORDER_KINDS` 加 `"wind_topic"`；`order_payload`、
   `_answer_with`、`order_line`、`answer` 四個分支點＋`open_wind_topic`
   （複製 `open_wind` 的查開著→原地刷新，D8）。回答只收 `--reason`
   （缺 reason rc2）、關單留判讀、mirror task_done；**不建草稿、不排通知佇列
   以外的事**。
7. `auto_watch` 佔位：本棒不動（E 實作），但話題 payload 的
   `symbols`/`mapped` 欄位必須就緒。
8. 測試：tokenize 邊界（混合列、全形折疊、停用詞）；scan_topic_rows 兩遍
   結果＝樸素一遍結果（合成數百列斷言候選集合一致，釘住 D1）；門檻
   （新詞零基線 5 列但只 1 日覆蓋→不升溫；3 位作者閘）；self 分流；
   open_wind_topic 不堆疊（二掃刷新原單）；tasks/answer 閉合契約
   （仿 test_wind 風單範本：回答前後無草稿/無佇列）；旋鈕關時
   `scan_if_due` 回傳形狀不含 `topic` 鍵且零副作用；MODE_C_KEYS 不破。

## M13＋M14a 批准與通知（Agent F，與 D 並行）

檔案：`soc/core/cli.py`、`soc/core/notify.py`、`soc/core/dashboard_page.html`、
測試（新檔 `tests/test_batch_approve.py`＋既有 notify/dashboard 測試更新）。

1. `ok`/`no` 位置參數改 `nargs="+"`；**單筆路徑輸出與 exit code 完全向後
   相容**（payload 一字不動），≥2 筆才走批次：迴圈呼叫既有
   `flow.approve`/`flow.reject`，逐筆 `{draft_id, ok, rc, msg}`，payload
   `{"results": [...], "count": n, "failed": k}`；批次拒 `--edit`（明說逐筆
   改字用單筆）；`--force` 批次＝對每筆生效；`no` 批次共用同一 `--reason`
   （必填語意不變）；全過 rc0、任一未過 rc2。冪等：重複 id 安全。
2. notify（D14c）：`_deliver` 前對文字做 `dialect.expand`（webhook/stdout
   直送的 `@PROG@` 缺口）；合併模式每則截斷改為**保留 " — @PROG@" 起的
   指令尾段**（找不到錨點才退回截頭）。補測試鎖兩行為（expand 後的程式名、
   合併後指令仍在）。
3. dashboard：待審區加「全部批准」前端迴圈（依序 `await act('ok',...)`，
   吃 single-flight 守衛，後端零改）；knowledge 分頁加「雷達」區塊，按鈕
   呼叫既有 `digest` verb（ACTIONS 不動）。`node --check` 那條測試必須真綠。

## M11＋M12＋M14b 觀察清單／部位／日報文字（Agent E，D、F 都結束後開跑）

檔案：`soc/core/wind.py`、`soc/core/verbs_data.py`、`soc/core/config.py`、
`soc/core/knobs.py`、`soc/core/observe.py`、`soc/core/dashboard_page.html`、
`tests/test_wind.py`（末段新增）。

1. overlay（D12）：kv 單鍵 `wind_watch_overlay`（JSON 清單：symbol/aliases/
   added_at/expires_at/source）；`effective_symbols(cfg, st, now=None)` 單一
   入口（config 為準、overlay 補未到期且不重複者、惰性修剪寫回、JSON 壞了
   降級空清單）；`_scan`、`cmd_wind impact`、`sync_prices` 三個呼叫點與
   `wind show` 標頭全部改走它。
2. 動詞：`wind add <symbol> [--days 14] [--alias ...]`（冪等：已在 config
   或未到期 overlay 就回報不重複建列）、`wind watch`（列有效 overlay＋剩餘
   天數）。register 加 subparser；人讀行帶可貼下一步指令。
3. `auto_watch`（D13）：話題掃描升溫且 `mapped` 且旋鈕開→對配對符號寫
   overlay（source="discovery"，expires=now+`auto_watch_days` 日）；
   已在 config/overlay 的跳過；寫入失敗只記进 topic 結果 dict。
4. `[[wind.holding]]`：`DEFAULT_WIND` 加 `"holding": []`＋`_wind_holding`
   解析（symbol 非空唯一、label 字串、budget 選填數字、不強制在 symbol
   清單內）＋knobs LIST 條目（hand-edited）。**同批補 `knobs.coerce` 對
   wind 三個 table-array 鍵（symbol/holding/topic_map）的硬拒絕分支**
   （比照 briefing.source，修掉 `config set wind.symbol` 既有陷阱）。
5. 展示：`wind show` 加部位段（每部位一行：熱度數字或「無觀測資料」）；
   `renderWindShow` 加話題表（讀 open `wind_topic` 單 payload 的 topics）
   與部位列；`observe.digest_text` 加風向段（升溫符號前幾名、升溫話題、
   待審草稿數、部位熱度；純讀、wind 關時整段不出現）。
6. `judgment_research`（D15）：DEFAULT_WIND＋knobs 登記（bool，預設關）；
   `_scan` 與 `scan_topics_if_due` 開單/刷新後，旋鈕開→每單每日排一筆
   模板問題（含 samples e<id>；符號單問真話題與否、話題單問語意與股票關聯），
   research id 寫進 payload `judgment_ask`；失敗只記結果 dict（比照
   `_queue_research`）。`flow.order_line` 顯示研究標記（已排/已答＋摘錄，
   摘錄標明「研究觀點，不是工具結論」；摘錄取 research 记录的 answer 前
   200 字，读法先查 research 的 state 方法）。**答案不關單不發送**。
7. 測試：overlay 到期惰性失效、重複冪等、JSON 壞降級；wind add/watch CLI
   閉環；auto_watch 只寫 mapped 話題、預設關無副作用；holding 解析
   （重複拒、budget 型別拒字串）＋coerce 硬拒絕分支；digest 段（關=無此段、
   開=數字如實）。

## M15 文件＋整合＋提交（Agent G，最後）

檔案：`docs/PROTOCOL.md`、`skill/SKILL.md`、`config/config.toml`、必要處
整合測試、統一 commit＋push。

1. PROTOCOL §1（wind 輪次補話題掃描節律）、§4（wind_topic 單：回答只收
   --reason；話題對應是你的判讀；`wind add`/`wind watch` 與 overlay 語意）；
   SKILL.md（發現模式兩步：讀話題單→查樣本→判對應→要盯就 `wind add`；
   批次 ok 体验）；config.toml 註解補 v3 全部新鍵（topic_* 區塊、
   topic_map 範例、holding 範例、auto_watch）。
2. 全套測試 `$env:PYTHONUTF8="1"; python -m pytest -q -p no:cacheprovider tests/`
   全綠（含 test_dashboard 的 node --check 真跑）；`git add -A`＋單一 commit
   （標題「wind v3：發現風從哪裡來——話題引擎、臨時觀察、部位視角、批次批准」）
   ＋push origin。

## 驗收線（每棒適用）

- 既有測試一支不改即綠（改契約要在回報裡單獨論證）；
- `MODE_C_KEYS` 頂層鍵集合不動；核心 .py 禁字掃描
  （粉絲團/社團/貼文/留言、`groups/`）與 `@PROG@` 慣例綠；
- 儀表板改動的 `node --check` 綠；
- 新旋鈕預設關＋「關了無痕」測試；
- 檔案分工表之外的檔案不碰；不 commit（G 之外）；不碰 `D:\social-core`。
