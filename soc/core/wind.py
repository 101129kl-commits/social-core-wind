"""Stock-topic heat watch (the `wind` feature, branch feature/market-wind).

The outside brain talks about steering discussion; this module only counts
it. It re-reads the rows patrol has ALREADY stored (events.text), matches
them against the operator's declared `[[wind.symbol]]` list, aggregates
per symbol per day, and opens at most one `wind` work order when a symbol's
discussion rises against its own baseline. It never fetches, never sends,
never interprets a word: "is this heat real or is 統一 just talking about
convenience stores?" is a `wind` order question for the brain, not a
guess baked into the store. Same shape as State.author_stats — count, cite
sample event ids, let the reader judge.

Three contracts inherited on purpose:
  * briefing.py's scheduling: `scan_if_due` paces itself on
    [wind] refresh_every_s and a broken scan is a line in the round,
    never a failed round;
  * observe.open_risk_order's job ticket: one open `wind` order at a
    time, refreshed in place rather than stacked;
  * the honesty rule: a row with ts=0 has no day to sit in, so it is
    counted as `unknown_ts` and kept out of every daily bucket and the
    baseline — the scan never invents a clock it does not have.

v2 (docs/wind/plan-v2.md): self/other split — rows whose author_norm is a
registered category=self author land only in that day's `self_n`, never in
events/authors/samples/containers, so our own speech can never heat our
own board (自家發言不能給自己升溫). `impact_for` is description only: the
day before a self post is the placebo comparison, medians are reported,
and the fixed note says no causality was established. Prices are a
display column only (價格是展示欄): daily close/volume sit next to the
heat counts for a reader to compare, never feed the heat math, and a
missing optional price library is reported honestly instead of failing
the scan.
"""

import json
import re
import statistics
import time
from unicodedata import normalize

from . import flow, research
from .util import day_str, norm_name

#: kv key holding the last scan stamp (one per deployment, like briefing's
#: per-source last_attempt — the schedule lives with the scanner, not the file).
KV_SCAN_KEY = "wind_last_scan_at"

_ASCII_RE = re.compile(r"^[\x00-\x7f]+$")


def normalize_text(text):
    """NFKC + lower: fullwidth digits (２３３０) meet their ASCII twins, and
    `TSMC` meets `tsmc`. CJK is untouched by either, so Chinese aliases match
    exactly as they appear."""
    return normalize("NFKC", str(text or "")).lower()


def _compile_alias(alias):
    """A symbol alias becomes one compiled matcher.

    ASCII aliases (a 4-digit code, `tsmc`, `2330.tw`) need boundaries or
    `202330` reports 2330 and a bare `2024` year reads like a ticker: look-
    arounds over [0-9a-z] give word edges without eating the neighbour. A
    CJK alias needs no boundary — the name IS the substring — and demanding
    one is how 「開發金」 silently matched nothing.
    """
    esc = re.escape(alias)
    if _ASCII_RE.match(alias):
        return re.compile(r"(?<![0-9a-z])" + esc + r"(?![0-9a-z])")
    return re.compile(esc)


def parse_symbols(wind_cfg):
    """`cfg.wind["symbol"]` rows -> [{symbol, aliases(normalized, compiled)}].

    The symbol itself is always an alias of itself; declared aliases ride
    along after NFKC+lower. Deterministic and dumb: no NLP, no entity
    spotting. Ambiguity is the brain's share of the work (the wind order).
    """
    out = []
    for row in wind_cfg.get("symbol") or []:
        sym = str(row.get("symbol") or "").strip()
        if not sym:
            continue
        names = [sym] + [str(a).strip() for a in (row.get("aliases") or [])]
        seen, matchers = set(), []
        for name in names:
            n = normalize_text(name)
            if n and n not in seen:
                seen.add(n)
                matchers.append((n, _compile_alias(n)))
        out.append({"symbol": sym, "aliases": matchers})
    return out


def _day_of(ts, tz):
    return day_str(float(ts), tz)


def _cid_key(cid):
    """Deterministic container-id ordering for the hot-container ranking:
    numeric ids sort numerically (2 before 10), anything else by text."""
    try:
        return (0, int(cid), "")
    except (TypeError, ValueError):
        return (1, 0, str(cid))


def scan_events(rows, symbols, tz, max_samples=3, self_norms=(), now=None):
    """Pure count: stored event rows x declared symbols -> per symbol/day.

    rows are read-from-store dicts (id, kind, author_norm, text, ts,
    container_id); one row may feed several symbols but counts once per
    symbol per day. A row whose ts is 0 (the process layers' `ts_missing`
    case) joins `unknown_ts` instead of a day — counting it "today" would
    be inventing a date.

    v2 self/other split: a row whose author_norm is in `self_norms` (this
    deployment's own category=self authors) lands ONLY in that day's
    `self_n` — never in events_n, author/container counts, or samples —
    so our own speech cannot heat our own board. The default empty
    `self_norms` is exactly the v1 behaviour. Each day also ranks its
    containers by other-author hits and reports the top two as
    `hot_containers` (`containers_n` stays the count of distinct ids).
    """
    max_samples = max(1, int(max_samples or 3))
    self_raw = {str(x) for x in (self_norms or ())}
    self_norm_set = {norm_name(x) for x in self_raw}
    self_norm_set.discard("")

    def _is_self(author_norm):
        a = str(author_norm or "")
        return a in self_raw or norm_name(a) in self_norm_set

    per = {}
    for s in symbols:
        per[s["symbol"]] = {"days": {}, "unknown_ts": 0}
    for row in rows:
        text = normalize_text(row.get("text") or "")
        if not text:
            continue
        ts = float(row.get("ts") or 0)
        day = None
        if ts > 0:
            day = _day_of(ts, tz)
        is_comment = str(row.get("kind") or "") not in ("post", "")
        author = str(row.get("author_norm") or "") or "?"
        is_self = _is_self(row.get("author_norm") or "")
        for s in symbols:
            if not any(rx.search(text) for _name, rx in s["aliases"]):
                continue
            agg = per[s["symbol"]]
            if day is None:
                agg["unknown_ts"] += 1
                continue
            d = agg["days"].get(day)
            if d is None:
                d = {"events_n": 0, "comments_n": 0, "authors": set(),
                     "containers": set(), "container_counts": {},
                     "self_n": 0, "samples": [], "_last_ts": -1.0}
                agg["days"][day] = d
            if is_self:
                d["self_n"] += 1
                continue
            d["events_n"] += 1
            if is_comment:
                d["comments_n"] += 1
            d["authors"].add(author)
            cid = row.get("container_id")
            if cid:
                d["containers"].add(cid)
                d["container_counts"][cid] = \
                    d["container_counts"].get(cid, 0) + 1
            if len(d["samples"]) < max_samples or ts > d["_last_ts"]:
                pair = (float(ts), int(row.get("id") or 0))
                if pair[1] and pair not in [(float(t), int(i)) for t, i
                                            in d["samples"]]:
                    d["samples"].append(pair)
                    d["samples"].sort(key=lambda p: -p[0])
                    d["samples"] = d["samples"][:max_samples]
                    d["_last_ts"] = d["samples"][0][0]
    for agg in per.values():
        for d in agg["days"].values():
            d["authors_n"] = len(d["authors"])
            d["containers_n"] = len(d["containers"])
            d["self_n"] = int(d.get("self_n") or 0)
            counts = d.pop("container_counts", {})
            ranked = sorted(counts.items(),
                            key=lambda kv: (-kv[1], _cid_key(kv[0])))
            d["hot_containers"] = [cid for cid, _n in ranked[:2]]
            d["sample_ids"] = [i for _t, i in d["samples"]]
            del d["authors"], d["containers"], d["samples"], d["_last_ts"]
    return per


def _shift_day(day, delta):
    from datetime import date, timedelta
    d = date.fromisoformat(str(day))
    return (d + timedelta(days=delta)).isoformat()


def heat_for(symbol, today_row, baseline_counts, wind_cfg):
    """One symbol's verdict, all numbers. Rising requires BOTH the absolute
    floor and the multiple of its own baseline (and at least two distinct
    authors — one person repeating themselves is not a topic). Baseline is
    the mean of stored daily counts BEFORE today; a symbol with no history
    is reported honestly, never flagged."""
    min_events = int(wind_cfg.get("min_events", 3) or 3)
    min_ratio = float(wind_cfg.get("min_ratio", 2.0) or 2.0)
    today_row = today_row or {"events_n": 0, "comments_n": 0, "authors_n": 0,
                              "containers_n": 0, "sample_ids": []}
    out = {"symbol": symbol, "events_n": int(today_row.get("events_n") or 0),
           "comments_n": int(today_row.get("comments_n") or 0),
           "authors_n": int(today_row.get("authors_n") or 0),
           "containers_n": int(today_row.get("containers_n") or 0),
           # v2: our own rows sit beside the board, never inside the three
           # rising gates below — the gates eat other-author numbers only.
           "self_n": int(today_row.get("self_n") or 0),
           "hot_containers": list(today_row.get("hot_containers") or []),
           "samples": list(today_row.get("sample_ids") or []),
           "baseline_days": len(baseline_counts), "baseline_mean": None,
           "ratio": None, "rising": False, "no_baseline": False}
    if not baseline_counts:
        out["no_baseline"] = True
        return out
    mean = sum(baseline_counts) / float(len(baseline_counts))
    ratio = out["events_n"] / (mean + 1.0)   # +1 keeps a zero baseline sane
    out["baseline_mean"] = round(mean, 2)
    out["ratio"] = round(ratio, 2)
    out["rising"] = bool(out["events_n"] >= min_events
                         and ratio >= min_ratio
                         and out["authors_n"] >= 2)
    return out


def scan_if_due(cfg, st, now=None, force=False):
    """Round hook (briefing's pattern): scan at most every
    [wind] refresh_every_s, stamp the attempt BEFORE scanning, and swallow
    every failure into the returned dict — wind never fails a round."""
    wind_cfg = getattr(cfg, "wind", None) or {}
    if not wind_cfg.get("enabled", False):
        return {"enabled": False, "scanned": False, "skipped": "off"}
    now = float(now or time.time())
    every = float(wind_cfg.get("refresh_every_s", 3600.0) or 0.0)
    last = st.kv_float(KV_SCAN_KEY, 0.0)
    if not force and every > 0 and now - last < every:
        return {"enabled": True, "scanned": False, "skipped": "not due",
                "next_due_s": round(every - (now - last), 1)}
    st.kv_set(KV_SCAN_KEY, str(now))
    try:
        return _scan(cfg, st, wind_cfg, now)
    except Exception as e:            # the briefing contract, verbatim
        return {"enabled": True, "scanned": False,
                "error": f"{type(e).__name__}: {e}"[:300]}


def _scan(cfg, st, wind_cfg, now):
    symbols = parse_symbols(wind_cfg)
    if not symbols:
        return {"enabled": True, "scanned": False,
                "skipped": "no [[wind.symbol]] configured"}
    lookback = int(wind_cfg.get("lookback_days", 7) or 7)
    baseline_days = int(wind_cfg.get("baseline_days", 28) or 28)
    cut = now - lookback * 86400.0
    rows = st.wind_events(cut)
    today = st.today_str(now)
    try:
        self_norms = st.self_author_norms()
    except Exception:
        self_norms = ()
    per = scan_events(rows, symbols, st.tz,
                      int(wind_cfg.get("max_samples", 3) or 3),
                      self_norms=self_norms)
    unknown_ts = sum(a["unknown_ts"] for a in per.values())
    for sym, agg in per.items():
        for day, d in agg["days"].items():
            st.upsert_wind_obs(
                sym, day, events_n=d["events_n"], comments_n=d["comments_n"],
                authors_n=d["authors_n"], containers_n=d["containers_n"],
                samples=d["sample_ids"], scanned_at=now,
                self_n=d.get("self_n", 0))
    board = []
    for sym, agg in per.items():
        base_from = _shift_day(today, -baseline_days)
        base_until = _shift_day(today, -1)
        hist = [o["events_n"] for o in
                st.wind_observations(symbol=sym, since_day=base_from,
                                     until_day=base_until)
                if o["day"] != today]
        board.append(heat_for(sym, agg["days"].get(today), hist, wind_cfg))
    board.sort(key=lambda r: (not r["rising"], -r["events_n"], r["symbol"]))
    rising = [r for r in board if r["rising"]]
    out = {"enabled": True, "scanned": True, "day": today,
           "scanned_rows": len(rows), "unknown_ts": unknown_ts,
           "symbols_n": len(symbols), "rising": [r["symbol"] for r in rising],
           "board": board}
    if rising:
        oid, created = flow.open_wind(st, cfg, {
            "day": today, "scanned_rows": len(rows),
            "unknown_ts": unknown_ts,
            "note": ("熱度數字與樣本 event id 都在這裡；數字是工具算的，"
                     "「真話題還是同名誤入」是你的判斷。"
                     "可用 --reason 記判讀（只記判讀的回答不會發送任何東西）；"
                     "也可以附帶 --text \"...\" 主動發言，並用 --target 選板"
                     "（給 url 或熱區容器 key，熱區列在板面上）——附帶的文字只會"
                     "產生一則等你批准的主動發言草稿，未經 ok 不會進佇列。"),
            "symbols": board})
        out["order_id"] = oid
        out["order_created"] = created
    if rising and wind_cfg.get("auto_research"):
        queued, errors = _queue_wind_research(
            cfg, st, [r["symbol"] for r in rising], today)
        out["research_queued"] = queued
        if errors:
            out["research_errors"] = errors
    if wind_cfg.get("price_sync"):
        try:
            out["prices"] = sync_prices(cfg, st, now=now)
        except Exception as e:        # display only: never fail the scan
            out["prices"] = {"synced": 0,
                             "errors": [f"{type(e).__name__}: {e}"[:300]]}
    return out


def _queue_wind_research(cfg, st, rising_symbols, today):
    """One shared-queue research question per rising symbol per day
    (`[wind] auto_research`): kv-deduped, and a broken queue is a line in
    the round, never a failed scan."""
    queued, errors = [], []
    for sym in rising_symbols:
        key = f"wind_research_{sym}_{today}"
        try:
            if st.kv_get(key):
                continue
        except Exception:
            pass
        try:
            res = research.ask(
                cfg, f"{sym} 為什麼今天討論變多？有什麼公開事件？",
                tag="wind")
        except Exception as e:
            errors.append(f"{sym}: {type(e).__name__}: {e}"[:300])
            continue
        try:
            st.kv_set(key, str((res or {}).get("id")
                                if isinstance(res, dict) else res))
        except Exception:
            pass
        queued.append(sym)
    return queued, errors


# ------------------------------------------------------------------ v2 read
def _wind_cfg_of(cfg):
    if isinstance(cfg, dict):
        return cfg.get("wind") or {}
    return getattr(cfg, "wind", None) or {}


#: The fixed discipline sentence every background block ends with (v2): the
#: counts may be mentioned, a price promise may not. Wording is contractual.
_BACKGROUND_DISCIPLINE = ("你可以順口提到「最近很多人談這檔」，但不要保證漲跌、"
                          "不要給目標價或買點、不要貼連結。")


def background_block(cfg, st, max_chars=240):
    """Today's heat counts as a gen-prompt background block. PURE READ: this
    never calls `scan_if_due` (a draft being written must not trigger a
    scan, and a scan stamp belongs to the round rhythm, not to readers).

    Source priority: the open wind order's stored board, else today's
    `wind_observations` rows. Only symbols with events_n > 0 are listed
    (at most six), each as `SYM：N 則討論/M 位作者` plus （升溫） when the
    board says rising; the block ends with the fixed discipline sentence
    and is hard-truncated to `max_chars`. Returns (text, items); no data,
    wind off, or prompt_context off all return ("", []).
    """
    wind_cfg = _wind_cfg_of(cfg)
    if not wind_cfg.get("enabled", False):
        return "", []
    if not wind_cfg.get("prompt_context", True):
        return "", []
    try:
        source_rows = []
        try:
            orders = st.orders(kind="wind", status="open", limit=1) or []
        except Exception:
            orders = []
        if orders:
            payload = (orders[0].get("payload") or {}) \
                if isinstance(orders[0], dict) else {}
            source_rows = list(payload.get("symbols") or [])
        if not source_rows:
            today = st.today_str()
            source_rows = list(st.wind_observations(since_day=today,
                                                    until_day=today) or [])
    except Exception:
        return "", []
    items, lines = [], []
    for row in source_rows:
        if not isinstance(row, dict):
            continue
        events_n = int(row.get("events_n") or 0)
        if events_n <= 0:
            continue
        item = dict(row)
        item["rising"] = bool(row.get("rising") or False)
        item.setdefault("self_n", int(row.get("self_n") or 0))
        item.setdefault("hot_containers",
                        list(row.get("hot_containers") or []))
        authors_n = int(row.get("authors_n") or 0)
        bit = f"{row.get('symbol') or ''}：{events_n} 則討論/{authors_n} 位作者"
        if item["rising"]:
            bit += "（升溫）"
        items.append(item)
        lines.append(bit)
        if len(items) >= 6:
            break
    if not items:
        return "", []
    text = "\n".join(
        ["## 話題熱度（你自己資料庫今天數出來的計數，不是價格資訊）："]
        + lines + [_BACKGROUND_DISCIPLINE])
    try:
        limit = int(max_chars)
    except (TypeError, ValueError):
        limit = 240
    if limit > 0 and len(text) > limit:
        text = text[:limit]
    if not text:
        return "", []
    return text, items


def self_posts_today(cfg, st, now=None):
    """How many proactive posts (group/page post-family sends) this
    deployment has already sent today, in the store's own timezone.
    `sent_posts` has already excluded dry-run sends, so a rehearsal never
    spends the daily proactive-speech budget."""
    now = float(now or time.time())
    today = st.today_str(now)
    tz = getattr(st, "tz", "") or ""
    n = 0
    for row in st.sent_posts(now - 3 * 86400):
        created = row.get("created_at")
        if created in (None, ""):
            created = row.get("ts")
        if not created:
            continue
        if _day_of(float(created), tz) == today:
            n += 1
    return n


def matches(parsed_symbol, text):
    """Does `text` match one parsed symbol's aliases? `parsed_symbol` is a
    `parse_symbols` row ({symbol, aliases: [(name, compiled), ...]}); a
    plain symbol string or a config row with string aliases also works,
    so callers never need a second matcher."""
    if not text:
        return False
    haystack = normalize_text(text)
    entries = []
    if isinstance(parsed_symbol, str):
        entries = [parsed_symbol]
    elif isinstance(parsed_symbol, dict):
        if parsed_symbol.get("symbol"):
            entries.append(str(parsed_symbol["symbol"]))
        entries += list(parsed_symbol.get("aliases") or [])
    else:
        return False
    for entry in entries:
        if isinstance(entry, (list, tuple)) and len(entry) >= 2 \
                and hasattr(entry[1], "search"):
            if entry[1].search(haystack):
                return True
            continue
        name = normalize_text(entry)
        if name and _compile_alias(name).search(haystack):
            return True
    return False


def post_days_for(parsed_symbol, rows, tz):
    """Sorted unique calendar days on which a sent proactive post matched
    this symbol. Rows are `st.sent_posts` rows (payload carries the text
    as JSON); a dict payload or a bare `text` field also works."""
    days = set()
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        payload = row.get("payload")
        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except ValueError:
                payload = {}
        if not isinstance(payload, dict):
            payload = {}
        text = payload.get("text") or row.get("text") or ""
        if not matches(parsed_symbol, text):
            continue
        created = row.get("created_at")
        if created in (None, ""):
            created = row.get("ts")
        if not created:
            continue
        days.add(_day_of(float(created), tz))
    return sorted(days)


def _obs_count(value):
    if isinstance(value, dict):
        return int(value.get("events_n") or 0)
    return int(value or 0)


def impact_for(obs_by_day, post_days):
    """Descriptive only — never causal. For each self-post day D: the day
    before (the placebo: heat was already moving when we chose to speak),
    the day itself, and the day after, each against the whole ledger's
    baseline mean. Medians across post days are reported with n; the note
    is fixed wording, because a small-n median dressed as a finding is
    exactly the overclaim this feature refuses to make.

    `obs_by_day` is {day: events_n} (a {day: row} mapping or a list of
    observation rows also works). Missing days report None, ratio is
    x / (baseline_mean + 1)."""
    if isinstance(obs_by_day, dict):
        obs = {str(day): _obs_count(v) for day, v in obs_by_day.items()}
    elif obs_by_day:
        obs = {str(r.get("day")): _obs_count(r) for r in obs_by_day
               if isinstance(r, dict) and r.get("day")}
    else:
        obs = {}
    values = list(obs.values())
    mean = (sum(values) / float(len(values))) if values else None
    denom = (mean + 1.0) if mean is not None else None
    uniq = sorted({str(d) for d in (post_days or []) if d})
    days, befores, afters = [], [], []
    for day in uniq:
        try:
            before_day = _shift_day(day, -1)
            after_day = _shift_day(day, 1)
        except (ValueError, TypeError):
            continue
        before = obs.get(before_day)
        at = obs.get(day)
        after = obs.get(after_day)
        if before is not None:
            befores.append(before)
        if after is not None:
            afters.append(after)
        days.append({
            "day": day, "before": before, "at": at, "after": after,
            "before_ratio": round(before / denom, 2)
            if before is not None and denom else None,
            "after_ratio": round(after / denom, 2)
            if after is not None and denom else None})
    return {"n": len(days),
            "baseline_mean": round(mean, 2) if mean is not None else None,
            "median_before": statistics.median(befores) if befores else None,
            "median_after": statistics.median(afters) if afters else None,
            "days": days,
            "note": ("描述性統計：發言前一日是安慰劑對照；時間先後，"
                     "未建立因果；n 小沒有解讀意義")}


# ------------------------------------------------------------- v2 prices
def price_rows(st, symbol, since_day=""):
    """Stored daily prices for one symbol, newest first, as display rows
    {day, symbol, close, volume, vol_ratio}. Only the newest row carries
    a vol_ratio — its volume against the mean of every OTHER stored day
    (+1, the heat math's own smoothing) — because the question a reader
    asks is "is today's volume unusual", not a ratio per day."""
    try:
        raw = st.wind_prices(symbol=str(symbol),
                             since_day=str(since_day or ""))
    except TypeError:
        raw = st.wind_prices(str(symbol))
    rows = sorted((r for r in (raw or []) if isinstance(r, dict)),
                  key=lambda r: str(r.get("day") or ""), reverse=True)
    vols = [float(r.get("volume") or 0) for r in rows]
    out = []
    for i, r in enumerate(rows):
        vol_ratio = None
        if i == 0 and len(rows) > 1:
            rest = vols[1:]
            vol_ratio = round(vols[0] / ((sum(rest) / float(len(rest)))
                                         + 1.0), 2)
        out.append({"day": str(r.get("day") or ""),
                    "symbol": str(r.get("symbol") or symbol),
                    "close": float(r.get("close") or 0),
                    "volume": vols[i], "vol_ratio": vol_ratio})
    return out


def _price_source():
    """Optional-dependency detection for the display-only price column.
    Always returns `(name_or_None, why_or_None)`: "twstock" / "yfinance"
    when a library is present, else `(None, why)` — prices are a
    presentation extra, so a missing library is a sentence, not a crash."""
    try:
        import twstock          # noqa: F401
        return ("twstock", None)
    except Exception:
        pass
    try:
        import yfinance         # noqa: F401
        return ("yfinance", None)
    except Exception:
        pass
    return (None, "twstock/yfinance 沒安裝（pip install twstock；"
                  "價格只是展示欄，缺了不影響熱度掃描）")


def _day_text(value):
    if value is None:
        return ""
    if hasattr(value, "strftime"):
        try:
            return value.strftime("%Y-%m-%d")
        except (TypeError, ValueError):
            pass
    return str(value).strip()[:10]


def _pick(row, *names):
    if isinstance(row, dict):
        lowered = {str(k).lower(): v for k, v in row.items()}
        for name in names:
            if name.lower() in lowered:
                return lowered[name.lower()]
        return None
    for name in names:
        if hasattr(row, name):
            return getattr(row, name)
    return None


def _yahoo_rows(hist, days=7):
    """Normalize a yfinance history result to [{day, close, volume}].
    Accepts the real DataFrame shape (iterrows) and the smaller shapes a
    test double or a future library version might hand back."""
    if hist is None:
        return []
    pairs = []

    def add(day, row):
        close = _pick(row, "Close", "Adj Close", "close", "adj close",
                      "Price", "price")
        vol = _pick(row, "Volume", "volume")
        if close is None and isinstance(row, (list, tuple)):
            if len(row) >= 2:
                close, vol = row[0], row[1]
            elif len(row) == 1:
                close = row[0]
        day_text = _day_text(day) or _day_text(
            _pick(row, "Date", "date", "Datetime", "datetime", "day",
                  "index"))
        if not day_text:
            return
        try:
            close_f = float(close) if close is not None else 0.0
        except (TypeError, ValueError):
            close_f = 0.0
        try:
            vol_f = float(vol) if vol is not None else 0.0
        except (TypeError, ValueError):
            vol_f = 0.0
        pairs.append({"day": day_text, "close": close_f, "volume": vol_f})

    if hasattr(hist, "iterrows"):
        for idx, row in hist.iterrows():
            add(idx, row)
    elif isinstance(hist, dict):
        looks_columnar = any(
            isinstance(hist.get(k), (list, tuple)) for k in
            ("Close", "close", "Volume", "volume", "Date", "date"))
        close_col = hist.get("Close") or hist.get("close")
        if looks_columnar and isinstance(close_col, (list, tuple)):
            vol_col = hist.get("Volume") or hist.get("volume") or []
            date_col = hist.get("Date") or hist.get("date") or []
            for i, close in enumerate(close_col):
                add(date_col[i] if i < len(date_col) else None,
                    {"Close": close,
                     "Volume": vol_col[i] if i < len(vol_col) else 0})
        else:
            for day, row in hist.items():
                add(day, row)
    elif isinstance(hist, (list, tuple)):
        for item in hist:
            if isinstance(item, dict):
                add(_pick(item, "Date", "date", "Datetime", "datetime",
                          "day"), item)
            elif isinstance(item, (list, tuple)) and item:
                add(item[0], item[1:])
    elif hasattr(hist, "to_dict"):
        try:
            records = hist.to_dict("records")
        except Exception:
            records = []
        for row in records or []:
            add(_pick(row, "Date", "date", "Datetime", "datetime", "day"),
                row)
    if days and int(days) > 0:
        pairs = pairs[-int(days):]
    return pairs


def _fetch_yahoo(yf, ticker, days=7):
    hist = yf.Ticker(str(ticker)).history(period=f"{int(days or 7)}d")
    return _yahoo_rows(hist, days)


def _fetch_symbol(sym, days=7):
    """One symbol's recent daily rows [{day, close, volume}], oldest first.
    A pure four-digit code prefers twstock; without it, yahoo's `.TW`
    listing; anything else goes to yfinance as named. Libraries are
    optional: a missing one raises here and the caller records it."""
    s = str(sym or "").strip()
    norm = normalize_text(s)
    if re.fullmatch(r"\d{4}", norm):
        try:
            import twstock
        except Exception:
            import yfinance
            return _fetch_yahoo(yfinance, f"{norm}.TW", days)
        stock = twstock.Stock(norm)
        dates = list(getattr(stock, "date", None) or [])
        closes = list(getattr(stock, "close", None) or [])
        vols = list(getattr(stock, "trade_volume", None) or [])
        if not dates:
            return []
        take = len(dates)
        if days and int(days) > 0:
            take = min(take, int(days))
        out = []
        for i in range(take):
            d_idx = len(dates) - take + i
            c_idx = len(closes) - take + i if closes else -1
            v_idx = len(vols) - take + i if vols else -1
            out.append({
                "day": _day_text(dates[d_idx]),
                "close": float(closes[c_idx]) if 0 <= c_idx < len(closes)
                else 0.0,
                "volume": float(vols[v_idx]) if 0 <= v_idx < len(vols)
                else 0.0})
        return [r for r in out if r["day"]]
    import yfinance
    return _fetch_yahoo(yfinance, s, days)


def sync_prices(cfg, st, days=7, now=None):
    """Fetch recent daily close/volume for the declared symbols into
    `wind_prices` (display only). No symbols or no price library is an
    honest skip; each symbol fails on its own line in `errors`."""
    wind_cfg = _wind_cfg_of(cfg)
    symbols = [r["symbol"] for r in parse_symbols(wind_cfg)]
    if not symbols:
        return {"synced": 0, "skipped": "no [[wind.symbol]] configured"}
    source, why = _price_source()
    if source is None:
        return {"synced": 0, "skipped": why or "twstock/yfinance 沒安裝"}
    fetched_at = float(now or time.time())
    synced, errors = 0, []
    for sym in symbols:
        try:
            rows = _fetch_symbol(sym, int(days or 7))
        except Exception as e:
            errors.append(f"{sym}: {type(e).__name__}: {e}"[:300])
            continue
        for row in rows or []:
            try:
                st.upsert_wind_price(sym, row["day"],
                                     close=float(row.get("close") or 0),
                                     volume=float(row.get("volume") or 0),
                                     fetched_at=fetched_at)
                synced += 1
            except Exception as e:
                errors.append(f"{sym}: {type(e).__name__}: {e}"[:300])
    return {"synced": synced, "errors": errors, "source": str(source)}
