# 調查報告 v3：話題發現引擎（與 v2 平行）

> 調查對象：`D:\social-core-wind`，branch `feature/market-wind`。
> 方法：只讀查證（`soc/core/wind.py`、`soc/core/state.py`、`soc/core/config.py`、
> `docs/wind/plan-v2.md` 起，全 repo grep 與合成基準），不改程式、不下單、不發送。
> 本檔是唯一產出。第 3 節的合成基準數字由本次調查當場執行量測（10 萬列合成列，
> 非真實生產資料），其餘一切數字均給檔案行號。

## 結論先行：有條件可行

v3 的核心主張「從已收社群資料裡確定性地數出正在升溫的話題/關鍵字，開一張新種類
工作單（`wind_topic`）交外層大腦判斷關聯股票」在既有架構上接得上：v2 已證明
「純函數計數 → 一張全域工作單（event_id NULL）→ 大腦以判讀回答」這條路
（`soc/core/wind.py:109-193` 計數、`soc/core/flow.py:385-404` 開單、
`soc/core/flow.py:458-478` 回答）。但有六個條件缺一不可，詳見文末條件清單；
其中最關鍵的兩點：

1. **詞彙計數必須是「兩遍式 + 以列為單位去重」**，不能對每個詞都存作者集合
   （記憶體隨詞彙成長無界），也不能用出現次數（同一列重複一詞會灌高計數）。
2. **升溫門檻必須比 v2 更嚴**：v2 只盯操作者宣告的少數符號（門檻見
   `soc/core/wind.py:202-233`），話題發現面對的是全詞彙，假陽性基數天然高一個量級；
   最小列數、最小作者數、停用詞與最小字數缺一不可。

不建議的部分：把 jieba 列為 v3 上線前提（見第 4 節）、用出現次數計數、
為每個詞保留作者集合、把話題結果自動對應到未宣告的股票（對照必須靠操作者宣告）。

---

## 1. events 表的實際欄位與文字品質

### 1.1 SCHEMA 逐欄（`soc/core/state.py:32-39`）

`events` 共 20 欄：

| 欄 | 型別/預設 | 用途（由寫入端 `add_event`，`state.py:447-483`） |
|---|---|---|
| `id` | INTEGER PK | 列序。本調查所有「樣本 event id」指此欄 |
| `kind` | TEXT | 事件種類，見下 |
| `author` | TEXT | 原始顯示名 |
| `author_norm` | TEXT | `norm_name(author)`（`state.py:473-474`）；計數與作者去重用此欄 |
| `author_url` | TEXT | 作者主頁（寫入時取 `person_url` 或 `author_url`，`state.py:475`） |
| `text` | TEXT | 本文。話題掃描的唯一文字來源 |
| `url` | TEXT | 原文連結 |
| `external_id` | TEXT | 平台側 id |
| `container_id` | INTEGER | 指向 `containers.id`；可為 NULL |
| `respond_to` | TEXT | 回應關係（post/comment 等標記） |
| `dedup` | TEXT UNIQUE | 去重鍵：`kind\|external_id或url\|author_norm\|(無id時text前120字)`（`state.py:461-464`） |
| `ts` | REAL | 平台時間（epoch 秒）；無時間戳時為 0，見 1.3 |
| `created_at` / `updated_at` | REAL | 本機收錄/更新時間，由 `add_event` 蓋（`state.py:478`） |
| `status` | TEXT DEFAULT 'open' | open/expired/…（過期邏輯見 `state.py:561-569`，只認 `ts>0`） |
| `raw_json` | TEXT | 平台原始列（截斷至 4000 字，`state.py:479`）；**不會被 retention 清掉的不是文字欄**，見下 |
| `decision` / `decision_reason` / `policy_hit` / `handled_at` | TEXT/REAL | 大腦回答痕跡，話題掃描不讀 |

索引只有 `idx_ev_status(status, ts)` 與 `idx_ev_author(author_norm)`
（`state.py:40-41`），沒有文字索引——這與 `state.search` 明言「用 LIKE 不用 FTS5」
的先例一致（原因寫在 `state.py:1093-1095`）。

`kind` 的值域由三處決定：常量 `KINDS_EVENT = ("post", "comment",
"reply_to_self", "notification", "person")`（`state.py:186`）；v2 掃描把
`kind != "post"` 且非空者算入 `comments_n`（`wind.py:146`、`wind.py:166-167`）。
PTT 的映射另有一層：`article→post、push→comment、reply→notification、
person→person`（`soc/platforms/ptt/process/rows.py:45-46`）。

### 1.2 text 的語言組成：欄位沒有語言標記，比例要執行期量測

`events` 沒有語言欄；本 repo 也沒有任何 shipped 的真實資料庫可量（`state/` 目錄
只有 `.gitkeep` 與一個空的 probe 目錄），所以**本調查無法給出 CJK/ASCII 比例的實測值，
這一點必須誠實標示**。既有程式判斷語言的方法有兩個可複用先例：

- `soc/core/shared/humanizer/dedup.py:13-20`：`_CJK` 正則
  `[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]`，命中即走「移除空白與標點」的
  CJK 正規化分支，未命中走 ASCII 空白正規化。
- `soc/core/wind.py:48-70`：`_ASCII_RE = ^[\x00-\x7f]+$` 區分 ASCII 別名
  （需要邊界，`wind.py:61-69`）與 CJK 別名（子字串比對）。

文字來源三平台皆為「貼文正文＋留言正文」，且三者天然混合：Facebook 取
`content`（`soc/platforms/facebook/process/rows.py:72-83`，留言 `text` 同檔
`:95-107`）；PTT 貼文是 `title\ncontent`（`soc/platforms/ptt/process/rows.py:80-83`）、
推文是 `content`（`:90`）；Threads 取 `text`（`soc/platforms/threads/process/rows.py:52-64`）。
測試夾具也全是混寫（如 `tests/test_wind.py:110-124` 同一測例裡有
「今天買 2330 好嗎」「202330」「TSMC 全形」）。

給 v3 的量測方法（在部署機上跑，一次讀完 `wind_events` 同批列即可，不必另查）：
對每列 `text` 數 CJK 字元（`dedup.py:13` 的範圍）與 `[a-z0-9]` 字元
（先做 `wind.py:51-55` 的 NFKC 全形折疊，否則全形數字會被歸類錯誤），
輸出三類列數：純 CJK、純 ASCII、混合。設計結論已可先定：**分詞必須以「連續字元段」
為單位分流處理**（CJK 段取字元 bigram/trigram、ASCII 段按空白切詞），
不能假設一列只有一種語言——`dedup.py:16-20` 那種「整列擇一分支」是為相似度比對
設計的，逐列擇一會把混合列的另一半文字整段丟掉。

### 1.3 ts=0（無時間戳）：來源、既有處理、佔比估計法

三個平台都有「不發明時間」的 process 層規則，缺時間時寫 `ts = 0` 並在原始列標
`ts_missing`：Facebook（`soc/platforms/facebook/process/rows.py:9-17` 說明、
`:64-65` 貼文、`:93-94` 留言）、Threads
（`soc/platforms/threads/process/rows.py:8-11`、`:50-51`、`:77-78`）；
PTT 則從文章 id 內的 epoch 取時間、取不到即 0
（`soc/platforms/ptt/process/rows.py:41-43`、`:108-109`；其回傳 dict 未帶
`ts_missing` 標記，`raw` 僅透傳原始字串欄位，`:115-116`）。

既有處理是一條貫穿全 repo 的誠實律（`wind.py:19-21` 原文表述）：

- `State.wind_events` 仍把 `ts<=0` 列**讀進來**，但以 `created_at` 落在窗內為準
  （`state.py:657-667`），避免舊的無戳列污染近期計數；
- `wind.scan_events` 把它們計入每符號的 `unknown_ts`，**不進任何一日桶、不進基線**
  （`wind.py:142-155`）；
- 顯示端如實報告（`flow.py:297-298`「N 列沒有時間戳記，未計入任何一日」；
  `soc/core/verbs_data.py:360-367` 板面同句）。

**佔比**：repo 內無真實 DB，無法給百分数；v2 的掃描輸出已有現成的量測點——
`unknown_ts / scanned_rows`（`wind.py:274`、`wind.py:293-295`）。但注意 v2 的分子是
「命中符號的列數」（一列命中兩符號計兩次，`wind.py:149-155` 逐符號累計），
不是「無時間戳列數 / 全部列數」；v3 應在話題掃描裡另立兩個純計數
（讀進來的列總數、其中 `ts<=0` 數），這才量得到分母。對 7 日窗 vs 28 日基線而言，
無戳列只能排除於兩窗之外並單獨報告，**不可用 `created_at` 冒充所屬日期**
（那正是 v2 拒絕做的，`wind.py:114-116`）。

另一個對基線有利的事實：預設 retention（30 天，`soc/core/config.py:70-71`；
shipped 設定 `config/config.toml:242`）只清 `raw_json`、保留骨架列
（`state.py:1251-1265`），**不清 `text`**，所以 28 日基線從 `events.text` 重數
不受預設保留政策影響；`expire_old_events` 也只改狀態不清列（`state.py:561-569`）。

### 1.4 container 來源怎麼標記：平台不在列上，一個 store 只有一個平台

`events` 本身不存平台。來源資訊在 `containers` 表的 `key` 與 `kind` 兩欄
（`state.py:22-27`），且 `kind` 由平台 pack 的 `classify_container` 推導、永不手填
（`state.py:318-343`，key 形狀與 kind 的問題意識寫在該段 docstring）。
一個部署的 store 只屬於一個平台：`State.__init__` 收 `platform` 參數
（`state.py:190-198`），`pack` 屬性據此解析（`state.py:304-315`），docstring 明言
「不從 key 形狀猜平台」。

三平台的 key 前綴與 kind：

| 平台 | key 形狀 | kind（classify 回傳） | 證據 |
|---|---|---|---|
| Facebook | `groups/<gid>`、`page/<handle>`、`profile/<id>`、`pages/<id>`、`other/<section>`、`home` | group / page / profile / other | `soc/platforms/facebook/containers.py:25-33`（形狀）、`:72`（前綴）、`:151-159`（classify） |
| PTT | `board/<lower>`、`user/<name>`、`other/…` | board / user / other | `soc/platforms/ptt/__init__.py:140-184`（`container_key`）、`:187-197`（classify） |
| Threads | `profile/<handle>`、`tag/<x>`、`other/…` | profile / tag / other | `soc/platforms/threads/__init__.py:14-22`（形狀）、`:41-42`（前綴）、`:107-113`（classify） |

對話題掃描的含義：`wind_events` 的 SELECT 已帶 `container_id`
（`state.py:663-664`），v2 只用 id 計數與排名前二熱區（`wind.py:169-173`、
`:188-190`）、顯示為 `c<id>`（`flow.py:291-293`）。v3 payload 若要讓大腦看懂「熱區」，
沿用 id 即可；若要附 key/kind，需以 `State.container(cid)` 回查（該方法同時附帶
`container_notes` 的 topic/tags，`state.py:367-372`）——這是逐熱區一次查詢，非熱路徑，
可接受。注意「來源種類」只能到「同一個 deployment 內的 container kind」這一層，
跨平台混存一庫不在既有設計內（`state.py:194-198`）。

---

## 2. repo 既有文字分析先例：沒有分詞器，僅有字組比對與關鍵字子字串比對

對全 repo（`soc/` 與其下 `soc/core/shared/`，即任務所指的 shared 位置；repo 根目錄
無獨立 `shared/`）grep `tokeniz`、`jieba`、`ngram`、`stopword`、`word_freq`、
`token` 類詞彙，結果為零命中。逐一查證後，性質最接近者只有三件，且都不是「分詞計數」：

| 先例 | 位置 | 實際做什麼 | 能否複用於話題計數 |
|---|---|---|---|
| `humanizer/dedup.py` 的 `normalize`/`ngrams`/`jaccard` | `soc/core/shared/humanizer/dedup.py:16-39` | 去重比對：CJK 取字元 **4-gram** 集合、拉丁文取詞 **3-gram** 集合，算 Jaccard 相似度 | **部分可複用**：`_CJK` 正則（`:13`）與「CJK 段／ASCII 段分流」的概念可借；但它回傳集合供比對，不能直接數詞頻，且整列擇一分支（`:18-20`）不適用混合列（見 1.2） |
| `wind.normalize_text` + `_compile_alias` | `soc/core/wind.py:48-70` | NFKC＋小寫折疊；ASCII 別名加邊界 look-around、CJK 別名子字串 | **可直接複用**：話題計數的正規化應與 v2 完全一致，同一列在兩引擎裡的折疊方式不應分歧 |
| `rules.sensitive_hits` + `Config.read_words` | `soc/core/rules.py:49-55`、`soc/core/config.py:660-671` | 關鍵字清單（文字檔、一行一詞、`words_path`）對文字做小寫子字串比對 | **模式可複用**：停用詞表若要讓操作者維護，這是 repo 已有的「清單檔」形狀；但比對方式（逐詞 `in hay`）是 O(詞彙×列數)，不能拿來數詞頻本身 |
| `State.search` 的 LIKE 關鍵字搜尋 | `state.py:1088-1114` | 以 `LIKE '%…%'`（轉義後）在 events/drafts/actions 搜文字，明言不用 FTS5 | 不可複用於計數（逐關鍵字查庫），但它證明 repo 的取向是「一次讀出、一遍算完」，與 v3 單次全表讀取一致 |
| `Counter` 的使用 | `soc/core/observe.py:15,525`（計 reasons）、`soc/platforms/facebook/read/scraper/db_writer.py:98,636,688`（計 reject 理由與 kind） | 都是對**分類標籤**計數，沒有任何一處對**文字 token** 計數 | 僅證明 `collections.Counter` 是 repo 接受的工具，無現成函數可抄 |
| `style_profile` 的 `re.findall(r"[A-Za-z]+")` | `soc/core/shared/humanizer/style_profile.py:57-63` | 對自家發文做統計（大寫詞比例等） | 僅證明「正則抽 ASCII 詞」是既有寫法，不能直接當分詞器（它不處理 CJK、不去停用詞） |

另需點名兩個「看似相關但不是」的東西，避免誤判地基：Facebook scraper 的
`keywords` 參數是「單一搜尋關鍵字」的輸入驗證（`soc/platforms/facebook/read/scraper/params.py:26`、
`:114-121`），與分析無關；`briefing.py:337` 的 `re.split(r"\n\s*\n", text)` 只切段落，
與分詞無關。

**結論**：v3 的分詞計數是綠地，但積木齊全——正規化用 `wind.normalize_text`，
CJK 範圍用 `dedup.py:13` 的正則，計數工具用 `Counter`。新增一個純函數
（輸入列序列、輸出詞彙統計）約數十行，不需要動任何既有模組的介面。

## 3. 純 stdlib 詞頻升溫可行性

### 3.1 分詞口徑建議（混合語言，依 1.2 的量測分流）

- 先以 `normalize_text`（`wind.py:51-55`）折疊（NFKC＋小寫；
  全形數字如「２３３０」與 ASCII 並軌，也讓全形英文字母並軌）。
- 以正則抽出兩類連續段，分別計數：
  - **CJK 段**（`[\u4e00-\u9fff]+` 類範圍，沿用 `dedup.py:13`）：取字元 **bigram
    與 trigram**（段長 ≥2 取 bigram、≥3 取 trigram）。不用 unigram（單字幾乎全是
    功能字/虛字，訊噪比最差），不用 4-gram（`dedup.py:27` 的 4-gram 是為相似度，
    詞彙會被切得太碎、基線稀疏）。bigram/trigram 並存的理由：bigram 召回高但碎片多
    （「今天討」「討論台」這類跨詞邊界殘片），trigram 具備基本的詞形完整性；
    兩者同進候選、由最末段的門檻與作者數把關。
  - **ASCII 段**（`[a-z0-9]+`）：按空白/標點切開後取詞，長度 ≥3 才計
    （TSMC、2330 這類 3–4 字元的代碼/縮寫在長度門內；1–2 字元的英文虛字被
    長度門自然排除大半）。可選加詞 bigram（相鄰兩詞以空白連接）捕「string
    …」類片語——非必需，v3 可先不做。
- **以列為單位去重**：一篇貼文裡「台積電」出現 5 次，計數只 +1（列頻次而非詞頻）。
  理由與 v2 一致：「一列命中多個符號、每符號每列只計一次」
  （`wind.py:112-114`），話題掃描照做才不會被單列重複用詞灌高。
- **作者去重閘**：`authors_n >= 2` 是 v2 升溫三門檻之一（`wind.py:230-232`，
  理由原文：「one person repeating themselves is not a topic」）。話題詞彙量比
  符號量大數個量級，建議 v3 預設用更高的最小作者數（可配，預設 3），
  且因應 1.4 的容器資訊另報 `containers_n`／`hot_containers` 供人判讀，
  不必把「跨容器」設為硬閘（小社群的話題本來只在一個容器裡談，硬閘會漏掉它；
  v2 也只把容器數當展示欄，`wind.py:215`）。

### 3.2 窗口與升溫比（沿用 v2 已驗證的算式）

v2 的升溫判定是三個彼此獨立的數字閘（`heat_for`，`wind.py:202-233`）：
絕對下限 `events_n >= min_events`、倍數 `ratio >= min_ratio`、作者數
`authors_n >= 2`；其中 `ratio = events_n / (baseline_mean + 1)`
（`wind.py:227`，+1 讓零基線不爆掉）、無基線時 `no_baseline` 且不標升溫
（`wind.py:223-225`，測試 `tests/test_wind.py:167-172`）。

話題版建議同形，但窗口從「今日 vs 過去每日均值」改為「近 7 日 vs 過去 28 日每日均值」：

- 近窗：`from = now - 7d` 起、列 `ts` 落在近 7 日內的列頻次總和 `recent_n`，
  日均值 `recent_n / 7`；
- 基線：此前 28 日逐日列頻次的均值 `baseline_mean`（與 v2 以 `wind_observations`
  帳本算基線同精神，`wind.py:284-289`；差別只在話題沒有預存帳本，見 3.4）；
- `ratio = (recent_n / 7) / (baseline_mean + 1)`（+1 沿用 v2 的平滑理由）；
- 三閘同形：`recent_n >= min_topic_events`（建議預設 5，高於 v2 的 3）、
  `ratio >= min_topic_ratio`、`authors_n >= min_topic_authors`（建議預設 3）。

「28 日基線」在 v2 是設定項 `baseline_days`（預設 28，`config.py:99-107`），
近窗 `lookback_days` 預設 7——話題引擎可各自獨立設定（第 8 節談節律時一併處理），
不應綁死在符號引擎的兩個數字上。

### 3.3 壓假陽性：五道閘，依序說明

1. **無基線不升溫（原樣沿用）**：沒有歷史的日子數就不標，誠實回報
   （`wind.py:223-225`）。但話題的特殊性是：重用 v2 算式時，任何新詞的基線均值
   都趨近 0，`ratio` 幾乎必定過閘（v2 的測試本身就證明 `[0,0,0,0]` 基線＋3 列即升溫，
   `tests/test_wind.py:175-187`）。符號引擎能接受是因為盯的是少數已宣告符號；
   詞彙引擎必須加嚴（第 2 道）。
2. **絕對下限要夠高**：新詞（錯字、hashtag、小眾用語）冷啟動頻繁出現，
   `min_topic_events` 預設 5 列、且要求近窗覆蓋至少 2 個不同日子，
   可把「今日的新詞」與「連續數日都在談的話題」分開（v2 的逐日桶
   `wind.py:156-161` 正好提供此資訊，話題掃描按日分桶後取用）。
3. **作者去重＋自家分流**：作者數閘見 3.1；自家列（`category=self` 登錄作者）
   只進 `self_n`、不進話題計數——v2 已有此紀律（`wind.py:23-26`、
   `:162-164`，來源是 `State.self_author_norms`，`state.py:735-743`），
   話題掃描必須原樣繼承，否則自家引導話語會把自己帶起的話題數成「正在升溫」。
   `self_n` 仍如實呈現在板面（v2 做法，`wind.py:216-218`）。
4. **停用詞表**：ASCII 側以長度門（≥3）排掉大半虛字，另備一份小的內建停用表
   （the/and/of/to/… 與常見語氣詞）直接在分詞函數裡過濾；CJK 側的 bigram 殘片
   （「的是」「了在」一類）靠長度門擋不住，需要一份小的 CJK 常見 bigram 排除表。
   兩份都應是程式內的常量集合（不是又一份操作者文件），理由是它們屬計數口徑、
   應與程式版本一起進測試；repo 已有「清單檔」先例（`read_words`，
   `config.py:660-671`）可供日後外置，但 v3 不必先做。
5. **板面截斷**：同形於 v2 的排序與呈現（升溫者優先、再依列數遞減，
   `wind.py:291`；工作單呈現只取前 12 筆，`flow.py:284`），話題板設定上限筆數
   （如 12–20），超過者不進 payload——這同時限制了工作單體積。

### 3.4 記憶體與時間：10 萬列量級可行（合成基準實測）

本次調查在工作機上以純 stdlib（`unicodedata`＋`re`＋`Counter`）對 10 萬列合成列
（平均 52 字元、混合 CJK 段與 ASCII 詞，詞彙刻意壓小以利觀察）實測兩種寫法：

| 寫法 | 時間 | 峰值記憶體（tracemalloc） | 說明 |
|---|---|---|---|
| 一遍計數：CJK bigram＋ASCII 詞直接累加 `Counter` | 2.8 秒 | 低（計數器本身） | 僅需 `recent` 與 `baseline` 兩個計數器（或一個帶窗口鍵的計數器） |
| 一遍去重＋全詞作者集合：每列取不重複 token、每個 token 另存作者集合 | 5.7 秒 | 48 MB（合成詞彙僅 62 個 token） | 真實詞彙量下，作者集合的記憶體隨「相異 token 數 × 平均作者數」增長，無上界保證——**不可採用** |

推薦寫法是**兩遍式**，利用「門檻先行、取證在後」：

- 第一遍：逐列正規化＋分詞（`set` 去重於單列內），只累加
  `Counter[(token, 窗口)]`（窗口 ∈ {近 7 日, 基線 28 日}，或逐日分桶後再彙總，
  見 3.2），另累計每窗口讀入列數與 `ts<=0` 列數（供 1.3 的佔比輸出）。
  這一遍的記憶體由相異 token 數決定：CJK bigram 數量自然受字元組合限制，
  trigram 較多但仍遠小於列數；10 萬列量級下相異 token 估在數萬至其一、二十萬，
  `Counter` 本體約數十 MB 等級，可接受。
- 篩選：依 3.2/3.3 的門檻從計數器挑出候選 token（此步純粹是對已彙總的數字做算術）。
- 第二遍：只對候選 token 逐列重數，收集 `authors` 集合、熱區容器計數與樣本
  event id（比照 v2 的熱區與樣本規則，`wind.py:169-181`）。候選通常只有個位到
  幾十個，這一遍的集合大小有界。

時間估算：正規化與分詞是 O(總字元數)。合成基準平均 52 字元/列、10 萬列為 3–6 秒；
若真實貼文平均 500 字元（長文），線性放大至約 30–60 秒——而 v2 掃描跑在 round 內
（`soc/core/step.py:221-224`），這個量級會直接拉長該輪延遲。緩解手段（依成本排序）：

1. **每列文字截斷**再分詞（repo 已有先例：`add_event` 的去重鍵只取 `text[:120]`，
   `state.py:464`；話題掃描取如前 500 字元是合理口徑，貼文後段對「話題是否出現」
   的邊際資訊低）。
2. **獨立的慢節律**（第 8 節）：話題掃描用小時級以上節律，它不佔每一輪，
   一次 30 秒在 6 級小時的節律上可接受。
3. **單次讀取**：沿用 `wind_events` 的窄欄位讀取形狀（`state.py:663-664`：
   `id, kind, author_norm, text, ts, container_id`），`ts_cut = now - (7+28) 天`
   一次讀完，兩遍都在記憶體內的列序列上進行，不重查庫。`wind_events` 的列讀取
   以 `_all` 一次 `fetchall` 載入（`state.py:263-264`），10 萬列窄欄位約在百 MB 以下；
   若部署規模再大一個量級，應改串流游標——v3 可在報告中預留此升級點，
   但不列為上線前提（見結論條件）。

兩種基線來源的取捨（影響讀取範圍）：

- **方案 A（即時重數 35 日）**：基線從同一批列直接算，當日即有基線（扣掉 3.3 第 1、2 道閘後）。
  代價是每次掃描讀 35 日（而非 v2 的 7 日，`wind.py:262-265`）。
- **方案 B（比照 v2 建話題觀察帳本）**：新增 `wind_topic_observations`
  （形狀仿 `wind_observations`，`state.py:90-96`；寫入法仿
  `upsert_wind_obs`，`state.py:669-690`），每掃一次只重數近 7 日、基線讀帳本
  （仿 `wind.py:284-290`）。SCHEMA 只新增表即可由 additive 遷移自動補上
  （`state.py:219-247`），無破壞性變更。
  代價：上線後約 28 日內無基線、話題一律 `no_baseline` 不升溫（與 v2 冷啟動同命運，
  `wind.py:223-225`）。

本報告傾向方案 A 先行（無新表、冷啟動即有基線），方案 B 留作列數成長後的
效能升級路徑；兩者在 payload 形狀上無差異（第 7 節）。

### 3.5 與既有 fixture 的規模落差（誠實說明）

`tests/test_wind.py` 的夾具是 1–4 列的計數測試與 20 日的種子帳本
（`tests/test_wind.py:58-62` 的 `_ev` 造列器、`:216-224` 的 20 日基線種子），
沒有任何效能或規模測試。因此 3.4 的數字是本次合成基準，而非 repo 既有測試所證明；
v3 實作時應新增一支「合成萬列、斷言候選集合與兩遍結果一致」的測試，
把「兩遍式拆分不改變結果」這一性質釘住（拆分的正確性是本設計唯一的邏輯風險點）。

## 4. 可選依賴 jieba 的成本與先例：跟隨 twstock 模式，且不列上線前提

repo 的既有模式是「重型/可選能力一律延遲 import，缺了就報一句原因、其餘功能照常」，
證據鏈完整：

- 價格欄是 optional import 的標準範例：`_price_source()` 依序試 `twstock`、
  `yfinance`，都失敗回 `(None, 原因句)`（`wind.py:598-614`），原因句明寫
  「pip install twstock；價格只是展示欄，缺了不影響熱度掃描」；
  `sync_prices` 收到 None 即回 `{"synced": 0, "skipped": 原因}`
  （`wind.py:762-764`），且每符號各自 try、單一失敗只進 `errors`
  （`wind.py:767-772`）；掃描層再包一層 try，價格失敗絕不影響熱度掃描
  （`wind.py:316-321`）。
- 封裝層亦然：核心依賴只有 `requests`（`pyproject.toml:12-14`），平台重依賴走
  `[project.optional-dependencies]` 分平台安裝（`:16-24`，註解明言
  PTT-only 部署不應被迫裝 Chromium）。
- 設定與文件同步紀律：新鍵需進 `knobs` 註冊表
  （`soc/core/knobs.py:639-643` 的 `price_sync` 條目）、
  `config/config.toml:529` 有對應註解行、測試以 monkeypatch 假裝無函式庫
  （`tests/test_wind.py:559-562`）。

依此模式，jieba 若走升級路徑的長相為：

- 封裝：`[project.optional-dependencies]` 加一組如 `wind = ["jieba"]`
  （或併入既有組），核心依賴不動；
- 偵測：仿 `_price_source()` 寫 `_tokenizer()`，回傳
  `("jieba", None)` 或 `(None, 原因句：「jieba 未安裝，話題分詞退回字元 bigram 模式」）；
- 降級語意與價格不同——價格缺席＝該欄無資料；分詞缺席＝**退回 3.1 的字元模式**，
  品質僅差在詞界（跨詞殘片更多），門檻邏輯不變。因此偵測結果必須進掃描輸出
  （如 `"tokenizer": "bigram"` / `"jieba"`），否則同一數字在兩種模式下不可比、不可稽；
- 測試：仿 `tests/test_wind.py:559-562` 以 monkeypatch 固定偵測結果，
  兩條路徑（有/無 jieba）各需一測，尤其 jieba 的使用者詞典（把操作者宣告的
  符號別名與 `topic_map` 關鍵字餵給它）屬可選增益，不應成為正確性的前提。

成本面：jieba 的 wheel 內含詞典，首次 import 有建構前綴詞典的時間（秒級），
且它需要維護停用詞與使用者詞典的新工作量。**建議：v3 先用 3.1 的字元模式上線，
分詞函數簽名設計為可替換（輸入正規化後文字、輸出 token 集合），
jieba 是之後同簽名替換件，不動計數與門檻程式。**

## 5. 新 order kind `wind_topic` 的接線成本

### 5.1 `flow.open_wind` 的實作（要複製的形狀）

`flow.py:385-404`：全域一張——先以 `st.orders(kind="wind", status="open")` 查有無
開著的，若有則 `reopen_order` 原地刷新 payload（保留 attempt、清 style_hint）、
回 `(既有 id, False)`；若無才 `st.open_order("wind", None, payload)` 並在首次建立時
`mirror` 一行。docstring（`:386-392`）點明這是仿 `observe.open_risk_order`
（`soc/core/observe.py:574-589`，邏輯同構）並說明「原地刷新使 `expire_stale` 不誤掃」
的理由：`event_id IS NULL` 的單超過 `[work] stale_claim_h` 會被清單掃掉
（`state.py:633-637`），持續存在的全域單靠「下次掃描時刷新置新」才活著。

關鍵約束：DB 的唯一索引只在 `event_id` 非空時生效
（`state.py:48-49` 的 `idx_wo_open ... WHERE status='open' AND event_id IS NOT NULL`），
因此全域單的「不堆疊」完全靠 `open_wind` 的程式查核——`open_wind_topic` 必須原樣複製
這個查核，不能假設 DB 會擋。

### 5.2 按 kind 分支的全部分支點（grep 實查，共五處加一處自動）

| # | 位置 | 現狀 | 新增 `wind_topic` 要做什麼 |
|---|---|---|---|
| 1 | `flow.py:33` `ORDER_KINDS` | `("triage", "gen", "notables", "risk", "wind")` | 加 `"wind_topic"` 一詞 |
| 2 | `flow.py:167-200` `order_payload` | 各 kind 有自己的 setdefault（wind 分支在 `:187-191`，payload 即板面、不再生視） | 加 `elif kind == "wind_topic": payload.setdefault("topics", [])`，同 wind 節奏 |
| 3 | `flow.py:203-211` `_answer_with` | 字典查表回「該單如何回答」的一行話 | 加一項，如 `'--reason "話題與股票的對照判讀"'` |
| 4 | `flow.py:221-303` `order_line` | triage/gen/notables/risk/wind 各一分支；未命中落 `:303` 的 `f"[{oid}] {kind.upper()} {p}"` 原始 dict 輸出 | 加 `wind_topic` 分支，形狀仿 wind 分支（`:278-302`）：標題行＋逐話題列＋回答指令；不加也不會崩，但會輸出不可讀的原文 dict 且不提示回答方式 |
| 5 | `flow.py:408-479` `answer` 分派 | 五分支後落 `:479` `unknown order kind`（rc=1） | 加分支：要求 `--reason`、關單留判讀、`mirror task_done`（仿 wind 分支 `:458-478` 的前段）。**不可整段共用 wind 分支的後段**：`answer_wind_post`（`flow.py:482-590`）假設 payload 有 `symbols`、`hot_containers` 與主動發言語意，話題單沒有這些欄位；話題單的第一個版本應只記判讀、不附帶發言 |
| 自動 | `cli.py:726` `--kind` 的 `choices=list(flow.ORDER_KINDS)`、`cli.py:81-87` `cmd_answer` | 自動跟隨 ORDER_KINDS；`cmd_answer` 純轉呼叫 `flow.answer`，無 kind 分支 | **免改**（在案證據：`cmd_answer` 全文 `:81-110` 無 kind 判斷） |

除 `flow.py` 外，開單呼叫點在 `wind.py:297-309`（`_scan` 依升溫結果呼叫
`flow.open_wind`），話題掃描掛在同一處回傳前開 `wind_topic` 單即可（索引見第 8 節）。
顯示面是可選項：`verbs_data.py:392-` 的 `cmd_wind` 與 `:498` 讀開著的 wind 單、
`dashboard.py:68` 的 `"wind show"` 動詞表——若 v3 首版只靠 `tasks` 工作單交付，
此兩處可不動；若要上儀表，版面行格式化已有 `_wind_board_lines`
（`verbs_data.py:360-367`）可仿。

### 5.3 round 契約被哪些測試鎖住、加新 kind 會不會破

鎖點只有一處、但它是精確集合斷言：

- `tests/test_step_mode_c_round.py:57-65` 定義 `MODE_C_KEYS`（含 `'wind'`，
  註解明言該鍵是熱度功能落地時加入的契約），
  `:179-186` 的 `test_a_mode_a_round_grows_no_collect_key` 斷言
  「模式 A 的 round 輸出鍵集合恆等於 MODE_C_KEYS 減去 collect，新增鍵即契約變更」。

其含義對 v3 是決策級的：

- 話題掃描結果**可以**作為 `out["wind"]` 底下的巢狀鍵（掃描在
  `step.py:224` 掛在現有 `wind` 鍵下，`scan_if_due` 的回傳 dict 增子鍵不改頂層集合）——包括開單 id、候選話題摘要等，全部留在 `wind` 子樹內，`MODE_C_KEYS` 不破。
- 若把話題掃描做成新的頂層鍵（如 `out["wind_topic"] = ...`），上述測試立即紅，
  且按該測試的紀律，這需要被當作「有意的契約變更」走另一條審核路——v3 首版不應選此路。
- 附帶鎖點：`tests/test_wind.py:286-292` 斷言 `tasks --kind wind` 在三種「聲音」下
  皆可執行（此斷言隨 `ORDER_KINDS` 自動涵蓋新 kind，不需改測試即可驗證接線；
  但反過來說，若忘了在 `flow.py:33` 加詞，它會以 SystemExit（choices 不符）
  的形式在實作期就爆出來，是安全的失敗點）。
- 與新 kind 無直接衝突的既有斷言：`tests/test_wind.py:212-242`
  （至多一張開著的 wind 單——新 kind 是獨立 kind，`orders(kind="wind")` 查詢不受影響，
  但測試同時證明「原地刷新不堆疊」的語意要由 `open_wind_topic` 自己複製，見 5.1）、
  `:255-271`（填判讀關單、且保證無草稿/無通知/無佇列）是話題單回答分支要仿效與
  要新增對應測試的範本；`tests/test_wind.py:95-99`
  （每個 DEFAULT_WIND 鍵必須在 knobs 註冊）則約束第 6 節的任何新設定鍵。

## 6. 關鍵字→股票的確定性對照表：`[[wind.topic_map]]` 的最小寫法

既有解析先例（`config.py:329-361` 的 `_wind_symbols`，由 `_wind_settings`
在 `config.py:387` 呼叫）：`raw.get("symbol")` 取陣列、單一表格容忍
（`:339-340`）、逐列斷言為表格、空符號拒載、重複符號拒載（理由：
符號是 `wind_observations` 的列 id，重複會互相覆寫，`:350-354`）、
別名可為陣列或逗號字串（`:356-360`）。同時 `_wind_settings`
（`config.py:364-388`）以 `known = set(DEFAULT_WIND)` 拒絕未知鍵
（`:371-375`），數字鍵走型別拒載（`:380-386`）。

對 `topic_map` 的最小增量（完全平行，不發明新機制）：

1. `config.py:99-107` 的 `DEFAULT_WIND` 加 `"topic_map": []`
   （以及第 8 節的節律鍵、第 3 節的門檻鍵——全部先在此登記，`known` 檢查自動放行，
   但 `tests/test_wind.py:95-99` 會要求 knobs 同步登記，見 5.3 末點）。
2. 新增 `_wind_topic_map(raw)` 仿 `_wind_symbols`：取 `raw.get("topic_map")`，
   逐列斷言 `keyword` 非空、`symbols` 為字串清單（容忍單字字串比照別名作法）、
   `keyword` 重複則拒載（理由與符號相同：它將是 payload 內的鍵）。
3. `_wind_settings` 尾端加 `out["topic_map"] = _wind_topic_map(raw)`；
   `knobs.py:586-644` 的 wind 註冊表加 `"topic_map"` 一條，說明仿
   `"symbol"` 條目（`:593-599`：手寫於 config.toml、`config set` 不表達）；
   `config/config.toml:518-537` 區塊補註解範例，與既有 `[wind]` 註解同處。
4. 掃描端新增 `parse_topic_map(wind_cfg)` 仿 `parse_symbols`
   （`wind.py:73-93`）：關鍵字經 `normalize_text` 折疊後與話題詞彙同口徑比對
   （話題詞彙在分詞時已是折疊後形狀，見 3.1），回傳
   `{normalized_keyword: {"keyword": 原樣, "symbols": [...]}}`。
   命中時在該話題的 payload 列加 `"symbols": [...]` 與 `"mapped": True`；
   未命中就 `symbols: []`、`mapped: False`，而單照開——這是設計要求本身：
   「對照是操作者宣告的確定性事實，未宣告的對應一律留給大腦判讀」，
   與 v2 對符號別名的取態同構（核心拒絕猜測同名詞的所指，`wind.py:7-10`）。

範例寫法（供寫進 `config.toml` 註解）：

```toml
[[wind.topic_map]]
keyword = "晶圓代工"
symbols = ["2330"]

[[wind.topic_map]]
keyword = "cpo 矽光子"
symbols = ["2451", "3363"]
```

注意事項：`_deep_merge`（`config.py:190-202`）對陣列是**取代而非附加**
（`local.toml` 寫了 `topic_map` 就整表取代 `config.toml` 的版本），
此為既有陣列鍵的共同語意（`symbol` 亦然），文件註解應沿用同一提示
（`config.py:947-948` 的 local 層說明已述此約束）。

## 7. 話題升溫工作單的 payload 形狀建議：與 v2 板面同形

建議形狀（欄位名與語意全數對齊 v2 的 `heat_for` 輸出，
`wind.py:212-222`，及 `_scan` 的開單 payload，`wind.py:298-307`）：

```json
{
  "day": "2026-…（掃描當日，與 v2 同義）",
  "window": {"recent_days": 7, "baseline_days": 28},
  "scanned_rows": 0,
  "unknown_ts": 0,
  "tokenizer": "bigram",
  "note": "話題熱度數字與樣本 event id 都在這裡；數字是工具算的，話題與股票的對應關係是你的判讀。",
  "topics": [
    {
      "keyword": "晶圓代工",
      "events_n": 0,
      "comments_n": 0,
      "authors_n": 0,
      "containers_n": 0,
      "self_n": 0,
      "hot_containers": [3],
      "samples": [101, 205],
      "recent_days": 3,
      "baseline_days": 28,
      "baseline_mean": 0.0,
      "ratio": 0.0,
      "rising": true,
      "no_baseline": false,
      "symbols": ["2330"],
      "mapped": true
    }
  ]
}
```

與 v2 板面同形的實際好處（不是美觀問題，是三處可直接複用）：

1. **呈現程式可複用**：`flow.order_line` 的 wind 分支（`flow.py:278-302`）
   讀的正是 `events_n / comments_n / authors_n / baseline_mean / ratio /
   rising / no_baseline / hot_containers / samples / unknown_ts`——話題分支
   若欄位同名，渲染碼幾乎只需把 `symbol` 換成 `keyword`、把標題換成話題數，
   且 `verbs_data._wind_board_lines`（`verbs_data.py:360-367`）的板面格式化同理。
2. **判讀語意不翻面**：大腦已學會「`ratio` 是今日量對 `(自身基線均值 + 1)` 的
   倍數、`no_baseline` 為真時不可升溫、樣本以 `trace e<id>` 回查原文」
   （`wind.py:226-232`、`knobs.py:616-618` 的鍵說明、訂單 note 的引用方式
   `wind.py:301-306`）。話題列沿用同一組鍵，同一套解讀規則適用，
   並在 `note` 固定寫明本單問的是「對應關係」而非「是否真話題」
   （與 v2 的分工對照：v2 單問同名誤入，`wind.py:301-303`）。
3. **上限與排序慣例現成**：板面排序（升溫優先、列數遞減、名稱遞增，
   `wind.py:291`）與呈現截斷（前 12 筆，`flow.py:284`）、樣本每列至多 3 個
   ——注意 `upsert_wind_obs` 原則上只存前 5 個樣本（`state.py:689`），
   v2 payload 用 `max_samples` 預設 3（`wind.py:272`），話題列沿用 3 不另立口徑。

差異僅三處且都應明寫：`events_n` 的定義是「近 7 日列頻次」（v2 是「今日」）、
多出 `recent_days`（近窗覆蓋日數，3.3 第 2 道閘的證據）與 `symbols`/`mapped`
（對照結果，未命中為空清單、單照開，見第 6 節）。

## 8. 熱度掃描與話題掃描共用節律的可行性

現況是單一節律、單一戳記：`KV_SCAN_KEY = "wind_last_scan_at"`（`wind.py:44-46`），
`scan_if_due` 以 `[wind] refresh_every_s` 對 `kv_float(KV_SCAN_KEY)` 判斷是否到期、
**掃描前先蓋戳**、失敗吞進回傳 dict（`wind.py:236-254`；蓋戳在前是為了掃描途中被殺
也不會下輪立刻重掃——與 briefing 的「每來源先 `_attempt` 再抓取」同構，
`briefing.py:622-623`、per-source 戳記在 `:611-613`）。

兩種接法皆可行，取捨如下：

| | 甲：同一輪跑完（共用節律與戳記） | 乙：獨立戳記、獨立節律（推薦） |
|---|---|---|
| 戳記 | 沿用 `wind_last_scan_at`，不新增配置鍵 | 新增 `wind_topic_last_scan_at` 與 `topic_refresh_every_s`（需走第 6 節的 `DEFAULT_WIND`＋knobs 登記） |
| 讀取 | 兩引擎共用一次讀取（但窗口不同：符號要 7 日、話題要 35 日，讀取須取 35 日再供兩邊切分） | 話題到期時才以 35 日窗口另讀一次；符號掃描維持 7 日窄讀 |
| 延遲 | 每個風向掃描輪次都付一遍 35 日分詞（3.4 的數秒至數十秒級） | 話題以小時間距運行（如預設 21600 秒），符號掃描每輪延遲不變 |
| 失敗隔離 | 需在 `scan_if_due` 內另包 try，否則話題掃描例外會連帶吞掉符號掃描結果（現況 `wind.py:250-254` 的 try 包的是整個 `_scan`） | 同樣需要子掃描各自的 try，但到期判斷分離使得「話題壞了、符號照常」是結構使然而非額外紀律 |
| round 契約 | 安全（結果仍是 `wind` 子樹） | 同為安全：到期判斷在程式內、結果仍掛 `out["wind"]` 底下（`step.py:224` 呼叫點不動），不新增頂層鍵 |

**推薦乙，並附帶一個實作細節**：round 內的呼叫點不變（仍是
`step.py:224` 的 `wind.scan_if_due(...)` 一呼），`scan_if_due` 內部在到期時
先跑符號掃描、再（若話題戳記到期）跑話題掃描，結果併入同一回傳 dict 的
`"topic"` 子鍵（形狀依第 7 節）。如此既得獨立節律與失敗隔離，
又不觸碰 round 頂層鍵集合（5.3）。若採方案 B（3.4 的話題觀察帳本），
話題掃描改為只讀近 7 日，乙法的另讀一次成本消失；該決定與 3.4 同步（先 A 後 B）。

有一個節律常數需在實作時明定而非沿用預設值：「近 7 日」窗口配 1 小時節律
意味同一批列被重數 168 次——這對符號引擎是既有行為（`refresh_every_s` 預設 3600，
`config.py:99`，重數成本低故可接受），對話題引擎是純浪費，
故 `topic_refresh_every_s` 預設值應顯式給大值（如 6 小時）並寫明理由，而不是照抄 3600。

## 結論：有條件可行

**判定：有條件可行。** 依據是 v2 已上線的形狀（宣告清單、確定性計數、全域工作單、
判讀回答）對話題發現逐點有可複用的接線，且本調查未發現阻斷性的缺件。
採行須同時滿足下列條件；任一條件不滿足者，應降為不建議：

1. **計數兩遍式**：第一遍只累計 `(token, 窗口)` 列頻次與無戳列數；
   第二遍只對通過門檻的候選詞收集作者、熱區與樣本（3.4）。
   禁止全詞彙作者集合、禁止詞次（出現次數）口徑。
2. **門檻嚴於 v2**：獨立設定 `min_topic_events`（預設 5）、`min_topic_authors`
   （預設 3）、近窗覆蓋日數下限、停用詞表與最小字數（3.1–3.3）；
   無基線時不升溫（原樣繼承 `wind.py:223-225`）。
3. **誠實律原樣繼承**：`ts<=0` 列不進任何窗口、單獨計數並呈現（`wind.py:19-21`）；
   自家列只進 `self_n`（`wind.py:162-164`、`state.py:735-743`）。
4. **接線一次到位**：`ORDER_KINDS`、`order_payload`、`_answer_with`、
   `order_line`、`open_wind_topic`、`answer` 分支六處同批交付（5.2），
   且結果掛在既有 `wind` round 鍵下，不新增頂層鍵（5.3）。
5. **對照只來自宣告**：`[[wind.topic_map]]` 為唯一對應來源，未命中照樣開單
   （第 6 節），核心不推測話題所指。
6. **節律獨立**：話題掃描用獨立 kv 戳記與獨立、大間距的節律鍵，
   子掃描失敗不影響符號掃描與 round（第 8 節）。
7. **jieba 不進首版**：分詞函數留同簽名替換面；日後依 twstock 模式以
   可選依賴＋退回字元模式＋模式標記入輸出（第 4 節）。
8. **驗證補強**：新增「兩遍結果與一遍結果一致」的合成規模測試（3.5）與
   話題單的封閉契約測試（仿 `tests/test_wind.py:255-282`），因為既有夾具規模
   （1–4 列）不足以證明此設計的規模性質。

無法在本調查內證明的項目（需部署機實測，不應在報告中假裝已測）：
真實 `ts=0` 佔比與 CJK/ASCII 比例（1.2、1.3 的量測法已給）、真實
「10 萬列」列寬下的耗時（3.4 為合成基準的線性外推）、以及門檻在真實語料上的
假陽性率（須以首月工作單的人工判讀結果回校）。
