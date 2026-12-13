# wind v3 分析：話題發現引擎與操作體驗（決定表）

输入：`research-discovery-v3.md`（引擎可行性，判定「有條件可行」）、
`research-ux-v3.md`（操作面地基，八題落點）、操作者的模式需求（放開手腳、
多种模式、體驗優先）。本檔是設計決定清單；實作順序見 `plan-v3.md`。

## 模式路線圖（本輪與之後）

| 模式 | 內容 | 落點 |
|---|---|---|
| 傾聽 | 宣告清單→符號升溫單 | v1/v2 已上线 |
| **發現** | 全量列數出升溫話題→`wind_topic` 單→操作者配對股票→`wind add` 加入觀察 | **v3 主體** |
| **部位視角** | `[[wind.holding]]` 宣告，所有呈現按部位重排（純展示） | **v3** |
| 播種 | 点名quiet期股票、排主動發言 | v3.1（點火來源） |
| 護盤 | 熱升＋價跌→說明型發言草稿 | v3.1（依赖 price_sync） |
| 頂峰警示 | 升溫比見頂轉平→退風提醒 | v3.1 |
| 搭便車 | 話題熱但非己股→掛股發言草稿 | v3.1（話題單開 `--text`） |
| 接力 | 自家發言獲回應→隔天換板續燒 | 暫緩（先驗證回應資料可得性） |
| 雷達日報 | 一切收成一頁（digest 加風向段＋儀表板區塊） | **v3** |

設計洞察保持：3–7 號模式都是同一條「起草→humanize→pending→ok」管線的點火
來源；v3 先把發現引擎與體驗地基做完，點火來源的邊際成本是一條計數規則＋一種單。

## 設計決定（D1–D14）

| # | 決定 | 理由與出處 |
|---|---|---|
| D1 | 話題計數採**兩遍式＋以列為單位去重**：第一遍只累計 `(token, 窗口)` 列頻次與無戳列數；第二遍只對過閘候選收集作者/熱區/樣本 | 合成基準：全詞作者集合法 48MB 無上界；`research-discovery-v3.md` §3.4 |
| D2 | 分詞口徑：NFKC 折疊沿用 `wind.normalize_text`；CJK 連續段取 bigram+trigram、ASCII 段取 ≥3 字詞；**逐段分流**不整列擇一 | §1.2、§3.1；混合列整列擇一会丢另一半文字 |
| D3 | 門檻嚴於 v2：`min_topic_events` 5、`min_topic_authors` 3、近窗覆蓋 ≥2 日、內建停用詞表（常數、隨程式進測試）；無基線不升溫原樣繼承 | §3.3；全詞彙假陽性基數高一個量級，`[0,0,0,0]` 基線＋3 列即過閘的悲劇必須避免 |
| D4 | 窗口「近 7 日日均 vs 過去 28 日日均」，`ratio=(recent_n/7)/(baseline_mean+1)`，算式與 v2 同構 | §3.2 |
| D5 | 基線採**方案 A**（每次話題掃描即時重數 35 日、不新增帳本表）；方案 B（話題觀察帳本）留作規模升級路 | §3.4：無新表、當日即有基線；代價 30–60 秒由 D6 的慢節律吸收 |
| D6 | 話題掃描**獨立 kv 戳記**（`wind_topic_last_scan_at`）＋獨立節律 `topic_refresh_every_s` 預設 **21600（6 小時）**；仍由同一個 `scan_if_due` 呼叫點驅動，結果嵌 `out["wind"]["topic"]` 子鍵，**不新增頂層輪次鍵** | §8、§5.3（MODE_C_KEYS 精確集合斷言） |
| D7 | jieba **不進首版**：分詞函數留同簽名替換面；實際使用的模式寫入輸出（`"tokenizer": "bigram"`），日後依 twstock 可選依賴模式升級 | §4；兩模式下同一數字必須可區分、可稽 |
| D8 | 新 order kind `wind_topic` 五處接線同批交付＋`open_wind_topic` 複製「查開著→原地刷新」（DB 唯一索引對 NULL event_id 不生效）；回答首版**只收 `--reason`**、不附帶發言 | §5.1、§5.2；`answer_wind_post` 假設 symbols 欄位，不可整段共用 |
| D9 | 話題→股票對應**只來自宣告**：`[[wind.topic_map]]`（keyword→symbols）為唯一來源；未命中 `symbols: []`、`mapped: false`，單照開，核心不推測 | §6；與「核心拒絕猜同名詞」同構 |
| D10 | payload 欄位全數對齊 v2 `heat_for` 輸出（keyword 取代 symbol、多 `recent_days`/`symbols`/`mapped`），渲染與判讀語意直接沿用 | §7 |
| D11 | 誠實律继承：`ts<=0` 列不入任何窗口、單獨計數呈現；`category=self` 列只進 `self_n` | §1.3、§3.3-3 |
| D12 | 觀察清單走 **kv overlay**：單鍵 `wind_watch_overlay` 存 JSON 清單，讀取時惰性過濾＋修剪；`effective_symbols(cfg, st)` 單一入口掛在三個呼叫點＋`wind show` 標頭。`wind add <sym> [--days 14] [--alias ...]`、`wind watch` 列出有效列 | research-ux §6、§8；config set 是持久層、無 TTL 機制 |
| D13 | 發現的**自動加觀察**只在話題已被 `topic_map` 配對時發生（`auto_watch`，預設關，`auto_watch_days` 14）：自動清單只寫確定性配對結果，未配對話題一律留人工 `wind add` | 紅線：核心不推測；overlay 的 `source` 欄記來源 |
| D14 | 體驗三件：(a) `ok`/`no` 改 `nargs="+"` 批次（單筆輸出资訊完全向後相容；批次拒 `--edit`、准 `--force` 全員生效、`no` 批次共用一句理由；全過 rc0、任一未過 rc2）；(b) 儀表板待審區逐筆 Sequential 批准＋「雷達」區塊（呼叫既有 `digest`，後端零改）；(c) 通知修復：`_deliver` 前展開 `@PROG@`，合併截斷保留 " — @PROG@" 起的指令尾段 | research-ux §2、§4；「通知到了但指令被截掉」是體驗破洞 |

| D15 | **判讀也能交給研究排單**（`judgment_research`，預設關）：開著時，每張新开或刷新著的 wind／wind_topic 單每日排**一筆**研究提問（kv `wind_judge_<oid>_<day>` 去重，比照 auto_research 的容錯），問題由模板確定性生成並附樣本 event id：符號單問「這些原文顯示真話題還是同名誤入？給證據」；話題單問「這些原文在講什麼？可能關聯到哪些股票？給證據與信心」。research id 寫進單子 payload，`tasks`/`wind why` 顯示「研究 #N：已排/已答＋觀點摘錄（標明是研究觀點，不是工具結論）」。**研究答案不關單、不觸發任何發送**——它只是把判讀素材預先送到單子上，回答單子仍需 `--reason`（可以就是抄研究結論），發文仍等 `ok`。沒有人跑 `research run` 的部署＝什麼都不發生，單子照舊 | 用戶需求「判斷能否交給研究排單（可選）」；research.ask 佇列與去重先例已在 v2（`wind._queue_research`）；紅線：答案來自外層、必須標示來源，核心永不把研究文字當事實渲染 |

## 紅線自查（不变项，逐條確認）

- 核心只做確定性計算；話題單問的是**對應關係**（note 固定寫明），「是不是真
  話題」仍歸判讀。
- 發送鏈 consent→gate→pacer 不動；批次 ok 只是迴圈複用 `flow.approve`，
  冪等與 rc2 語意逐筆保持。
- schema 只准加法：v3 首版**零新表**（overlay 進 kv、holding 純 config）。
- 輸出無漲跌承諾/目標價/確定性字眼；話題單 note 與紀律句比照 v2。
- 預設不改變行為：話題掃描、auto_watch、holding 皆預設關/空；輪次頂層鍵
  集合不動。

## 排除與緩辦

- jieba（首版只留簽名）、話題觀察帳本（方案 B）、小時級桶（v2 已擱置）、
  按讚數/接力模式（先驗證 events.respond_to 在部署資料裡的可得性）、
  伺服器端批次批准（`ok many` 需改 ACTIONS 型別系統，排後）、
  「臨時觀察到期」的主動通知（先在 `wind watch` 顯剩餘天數，不做推播）。
