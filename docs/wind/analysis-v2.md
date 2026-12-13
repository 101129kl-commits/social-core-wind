# 分析 v2：從「數風向」到「參與風向」

> 依據兩份調查：`research-domain-v2.md`（網域）與下方「工程事實」（程式碼勘察，
> HEAD `0dd54bc`）。原則不變：核心只計數、語意判斷歸外層、發送鏈
> consent→gate→pacer 不動、schema 只准加法、輸出無漲跌承諾。

## 網域報告的硬結論（決定設計邊界）

1. **討論量領先的是「成交量」，不是「漲跌方向」**——領先尺度 30 分鐘～2 週，
   之後反轉。所以任何展示把「熱度」與「量」並列是誠實的，與「價」並列就
   必須附「描述性、非因果」標籤。
2. **個人一則發言對平台級熱度的影響通常不可測量**；可測的是自己參與的討論串
   引發多少直接回應。自我影響統計必須做**安慰劑對照**（發言前同等窗口的熱度），
   因為人本來就在起漲時發言（自我選擇偏差）。
3. **法規紅線是「報酬＋個別推介」與「意圖影響價格而散布不實」**。工具端能做的
   防呆：不保證漲跌的字眼 blacklist（輸出）、**主動發言一律人工批准**（把
   「意圖」的把關留給人）、發言頻率上限（洗版=降權+風險）。
4. **早期參與是資訊、晚期參與是回聲**——風向單的樣本 event id 讓大腦判斷話題
   階段，工具不裝懂。

## 工程事實（勘察摘要，行號見原報告）

- **po文路徑**：佇列→writer 下半段已通（facebook browser `group_post`、
  API `page_post`、threads 皆可送；**PTT post 是 NOT_YET**）。缺上半段：
  只有 `answer_gen` 會建草稿、且永遠綁 event。
- **陷阱**：`approve` 用 `_kind_for(event, container)` 重算 kind——無事件草稿
  會被誤路由成 `page_comment`。必須把 intended kind/key 存進 drafts（additive
  欄位），`approve` 優先讀它。
- **drafts 已容許 `event_id=None`**，approve/reject/sync 下游都有判空守衛；
  `pacer.sync` 不需改。
- **gen prompt 背景契約**：`persona.render_gen_prompt` 是唯一出口（briefing
  段在 humanizer 紀律之前）；briefing 的 `max_chars` 只管它自己，wind 段要自設
  上限；`flow.gen_payload` 是插入點（lazy import，wind.py 已 import flow，
  反向必須函式內）；prompt 契約被 test_briefing 五支測試以子字串鎖住，
  不得動 briefing 既有文字。
- **按讚數三平台現在都挖不到**（canonical 無欄位、scraper 未擷取、Graph 未請求、
  raw_json 到期被清）。列為階段三。
- **actions 表與 State 同檔**（`Store(str(st.path))`），列有
  `created_at/payload/result`；dry-run 送出的 result 以 `no-send(dry run):`
  開頭，統計時要排除。
- containers 表有 `id/key/url`，`research.ask(cfg, query)` 可直接排共用調查佇列。

## 設計決定

| # | 決定 | 理由 |
|---|---|---|
| 1 | wind 數字進 gen prompt（`[wind] prompt_context`，預設 on，硬上限 240 字） | 大腦寫草稿時知道市場在談什麼；比照 briefing 契約自設上限、無 URL |
| 2 | 回答 wind 單可附 `--text [--target]` → **主動發言草稿一律 pending 等 `ok`**，不自動排程發送 |  regulatory「意圖」把關留給人；符合網域報告「不代發」；實作最簡（跳過 gate tier，批准時照樣 platform_findings） |
| 3 | 頻率閘 `[wind] max_self_posts_per_day`（預設 2，0=關） | 洗版是平台降權與規範風險來源；超限時 wind 單保持開著、只擋發言 |
| 4 | 熱度計數**分流自家/他家**（`self_n` 欄），升溫判定只看他家 | 自己发言多了不能自己给自己升溫；is_self 靠 notables category=self |
| 5 | 升溫可自動排一筆 `research ask`（`[wind] auto_research` 預設 off，每符號每日一次） | 「wind 發現、大腦調查」的接線；走既有共用佇列，不新增機制 |
| 6 | `wind price`：twstock/yfinance 是**可選依賴**，只存 `wind_prices(symbol,day,close,volume)` 做**展示列**（话题桶 vs 量桶），`price_sync` 預設 off | 成交量與討論量的關聯是最穩固的實證；價格只並列不決策，缺依賴誠實 skip |
| 7 | `wind impact`：自家發言日 vs 前一日（安慰劑）vs 後一日 vs 基線，中位數呈現，固定標示「描述性、未建立因果、n=…」 | 網域報告第 4 节的誠實三級裡的第一+二級 |
| 8 | 按讚數、PTT post、多平台 process 層 | 排後（階段三） |
