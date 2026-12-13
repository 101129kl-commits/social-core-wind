# 規劃 v2：參與風向（M5–M9）

> 依據 `docs/wind/analysis-v2.md`。每個里程碑可獨立跑
> `PYTHONUTF8=1 python -m pytest -q -p no:cacheprovider tests/` 驗證。
> v1（M1–M4：計數、升溫、工作單、儀表板）已完成並在 `0dd54bc`。

## M5 — wind 背景進 gen prompt

1. `wind.py`：`background_block(cfg, st, max_chars=240)` 純讀取：開著 wind 單
   就用單裡 board，否則今日 `wind_observations`；組一段含每符號
   「N 則討論/M 位作者/倍數/升溫」與紀律句（不可承諾漲跌、不可貼連結、
   不可當消息來源）；全零或無資料回 ("", [])。
2. `config.py`：DEFAULT_WIND 加 `prompt_context = True`；`_wind_settings` 補
   bool 檢查。`knobs.py` 註冊。
3. `flow.gen_payload`：lazy import wind，payload 加 `wind`/`wind_items`
   （留痕原則），`render_gen_prompt(..., wind=...)`。
4. `persona.render_gen_prompt`：簽名加 `wind=""`，接在 briefing 段之後、
   humanizer 紀律之前。
5. 測試：區塊含數字不含 http、上限 240、off 時空、payload 留痕。

## M6 — wind 單回答附帶主動發言（一律人工批准）

1. `state.py`：drafts SCHEMA 加 `post_kind`/`post_key`（additive，舊 DB 自動
   補欄）；`add_draft` 加可选 kwargs；新增 `container_by_key(key)`、
   `self_author_norms()`、`sent_posts(ts_cut)`（actions 表缺時回 []，排除
   result 以 `no-send` 開頭的 dry-run）。
2. `flow.py`：`answer()` 加 `target=""`；wind 分支有 text 時走
   `answer_wind_post`：頻率閘（`max_self_posts_per_day`）→ 目標解析
   （`--target` URL 或板 key；未給用 payload 熱區第一名的 container url）→
   `humanize.prepare`（不過 wind 單保持開著）→ `writers.guard` 定 kind
   （group→group_post 否則 page_post）→ `add_draft(event_id=None, status=
   pending, post_kind, post_key, url)` → 通知等 `ok` → 關單記錄判讀+草稿 id。
3. `flow.approve`：`kind = d["post_kind"] or _kind_for(...)`；Target 的
   container 退回 `post_key`；enqueue 多接 `WriteUnsupported` → needs_human
   （PTT 的 post 就是這條：誠實擋下、單與草稿都留痕）。
4. `cli.py`：answer 加 `--target`；`_answer_with`/`order_line` wind 提示更新
   （板上列熱區 container id 供選擇）。
5. 測試：reason-only 舊路徑不變；附 text → pending 草稿 post_kind 正確；
   `ok` 後佇列 action kind=group_post 不誤路由；頻率超限 rc=2 單不關；
   目標不可用 rc=2 單不關。

## M7 — 熱度計數自家/他家分流

1. `wind.scan_events(..., self_norms=())`：self 列只進 `self_n`，不進
   events_n/作者數/樣本；預設空元組＝舊行為。
2. `wind_observations` 加 `self_n` 欄；`upsert_wind_obs` 帶入；板面/工作單
   兩邊數字都呈現（「你家 4 則/我家 2 則」）。
3. 升溫門檻吃他家數字——自己刷屏不能自己升溫。
4. 測試：self 作者列不墊高 events_n/authors_n，self_n 如實計。

## M8 — 周邊情報：research 自動排單、價格量桶、自我影響

1. `[wind] auto_research`（預設 off）：`_scan` 發現升溫→每個升溫符號每「日」
   一次 `research.ask("... 為什麼今天討論變多？", tag="wind")`（kv 去重、
   try 包裹，佇列壞了不影響掃描）。
2. `[wind] price_sync`（預設 off）+ `wind_prices(symbol,day,close,volume)` 表；
   `sync_prices`：twstock（四碼台股）→ yfinance（其他）都可選依賴，import 失敗
   誠實 skip；每符號 try/except。`wind price` 動詞：讀帳、列「话题桶 vs 量桶」
   （volume 對比自身均值倍數）。
3. `wind impact [--symbol] [--days]`：從 `sent_posts` 以別名匹配自家發言日；
   `impact_for()` 純函數：發言後一日倍數 vs 發言前一日（安慰劑）vs 基線中位數，
   n 與「描述性、未建立因果」固定標籤。
4. 測試：impact 純函數、dry-run 排除、sent_posts 缺表回 []、price 缺依賴
   skipped、vol 倍數計算。

## M9 — 文件與設定同步

- `docs/PROTOCOL.md` §4：wind 單回答旗標（--text/--target、一律人工批准、
  頻率閘）。
- `skill/SKILL.md`：wind 段落補主動發言流程 + impact 解讀注意。
- `config/config.toml`：新鍵註解（prompt_context / max_self_posts_per_day /
  auto_research / price_sync）。
- `docs/wind/research-domain-v2.md`：網域調查存檔。

## 階段三（明確排後）

- 按讚/分享真互動量：三平台 process 層 + events 欄位（勘察：現在都挖不到；
  Graph 欄位是捷徑但只覆蓋 API 路徑）。
- PTT 主動发帖：writer 層 post 是 NOT_YET，屬平台工程。
- 事件級視窗（小時級熱度曲線、30 分鐘領先展示）——需要 per-hour buckets。
- 下單整合不在本 repo（這是社群風向工具，不是券商端）。

## 驗收定義（M5–M9）

- 全套 pytest 綠；round 契約鍵不變（`wind` 已註冊過）。
- 紅線自查維持：輸出無漲跌承諾；主動發言不經 ok 不會進佇列；
  consent dry-run 時 po 文也只演練。
