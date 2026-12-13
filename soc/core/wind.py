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
from collections import Counter
from unicodedata import normalize

from . import flow, research
from .util import day_str, norm_name

#: kv key holding the last scan stamp (one per deployment, like briefing's
#: per-source last_attempt — the schedule lives with the scanner, not the file).
KV_SCAN_KEY = "wind_last_scan_at"

#: The topic pass has its OWN stamp and rhythm (decision D6): it re-reads a
#: 35-day window, so it runs on the slow [wind] topic_refresh_every_s clock
#: instead of borrowing the symbol scan's stamp.
KV_TOPIC_SCAN_KEY = "wind_topic_last_scan_at"

#: The temporary watch list (decision D12): ONE kv key holding a JSON list
#: of {"symbol", "aliases", "added_at", "expires_at", "source"} rows — the
#: consent module's JSON-in-kv precedent, because kv has no enumeration API
#: and an overlay is read whole, filtered whole and written whole. Expiry
#: is judged at read time (briefing's select pattern): no sweeper needed.
KV_OVERLAY_KEY = "wind_watch_overlay"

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


def _as_wind_cfg(wind_cfg):
    """The [wind] dict behind a wind_cfg argument: a plain dict passes
    through, a config object lends its `.wind`, anything else is empty."""
    if isinstance(wind_cfg, dict):
        return wind_cfg
    if wind_cfg is None:
        return {}
    wind_attr = getattr(wind_cfg, "wind", None)
    return wind_attr if isinstance(wind_attr, dict) else {}


def _clean_overlay_rows(data, now_f):
    """One stored overlay blob -> (valid unexpired rows, dropped_anything).

    A row survives only as a dict with a non-empty symbol and a numeric
    expires_at in the future; duplicates (by normalized symbol) keep the
    first. Aliases tolerate the comma-string spelling like config rows do.
    """
    rows, seen, dropped = [], set(), False
    for entry in data or []:
        if not isinstance(entry, dict):
            dropped = True
            continue
        sym = str(entry.get("symbol") or "").strip()
        try:
            expires = float(entry.get("expires_at"))
        except (TypeError, ValueError):
            expires = 0.0
        if not sym or expires <= now_f:
            dropped = True
            continue
        key = normalize_text(sym)
        if key in seen:
            dropped = True
            continue
        seen.add(key)
        aliases = entry.get("aliases") or []
        if isinstance(aliases, str):
            aliases = [a for a in aliases.split(",") if a.strip()]
        elif not isinstance(aliases, (list, tuple)):
            aliases = []
        try:
            added = float(entry.get("added_at") or 0)
        except (TypeError, ValueError):
            added = 0.0
        rows.append({
            "symbol": sym,
            "aliases": [str(a).strip() for a in aliases if str(a).strip()],
            "added_at": added,
            "expires_at": expires,
            "source": str(entry.get("source") or "manual").strip()
                      or "manual"})
    return rows, dropped


def watch_overlay(st, now=None):
    """The live temporary watch list: stored rows, expired ones lazily
    filtered AND pruned back to kv when anything was dropped (the write is
    the tidy-up, never a broadcast — an expired row costs one rewrite the
    first time anyone looks). A blob that is not a JSON list degrades to
    an empty list (and is rewritten empty) instead of breaking a scan: one
    corrupt value must not take the board down with it."""
    if st is None:
        return []
    now_f = float(now or time.time())
    try:
        text = st.kv_get(KV_OVERLAY_KEY)
    except Exception:
        return []
    if not text:
        return []
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        data = None
    if not isinstance(data, list):
        rows, dropped = [], True
    else:
        rows, dropped = _clean_overlay_rows(data, now_f)
    if dropped:
        try:
            st.kv_set(KV_OVERLAY_KEY, json.dumps(rows, ensure_ascii=False))
        except Exception:
            pass
    return rows


def overlay_add(st, symbol, days, aliases=(), source="manual", now=None,
                cfg=None):
    """Add one temporary watch row, idempotently.

    Already watching it — in the declared [[wind.symbol]] list (when `cfg`
    is given) or as an unexpired overlay row — reports `already` honestly
    and builds no second row; the caller says which of the two it was via
    `already_in_config` / `already_in_overlay`. Returns
    {added, already, already_in_config, already_in_overlay, symbol,
    added_at, expires_at, source, aliases, row}."""
    sym = str(symbol or "").strip()
    if not sym:
        raise ValueError("wind add needs a symbol — say which stock")
    try:
        days_f = float(days)
    except (TypeError, ValueError):
        raise ValueError(f"--days wants a whole number of days, got {days!r}")
    if days_f <= 0:
        raise ValueError("--days must be at least 1 day (0 or negative "
                         "would expire before it could be watched)")
    now_f = float(now or time.time())
    src = str(source or "manual").strip() or "manual"
    want = normalize_text(sym)
    if cfg is not None:
        for row in parse_symbols(_as_wind_cfg(cfg)):
            if normalize_text(row["symbol"]) == want:
                return {"added": False, "already": True,
                        "already_in_config": True,
                        "already_in_overlay": False,
                        "symbol": row["symbol"], "added_at": None,
                        "expires_at": None, "source": src,
                        "aliases": [n for n, _rx in row["aliases"]],
                        "row": None}
    rows = watch_overlay(st, now_f)
    for row in rows:
        if normalize_text(row["symbol"]) == want:
            return {"added": False, "already": True,
                    "already_in_config": False,
                    "already_in_overlay": True,
                    "symbol": row["symbol"],
                    "added_at": row.get("added_at"),
                    "expires_at": row.get("expires_at"),
                    "source": row.get("source") or src,
                    "aliases": list(row.get("aliases") or []),
                    "row": row}
    if isinstance(aliases, str):
        aliases = [a for a in aliases.split(",") if a.strip()]
    alias_list, seen_alias = [], set()
    for alias in aliases or ():
        text = str(alias).strip()
        key = normalize_text(text)
        if text and key not in seen_alias:
            seen_alias.add(key)
            alias_list.append(text)
    row = {"symbol": sym, "aliases": alias_list, "added_at": now_f,
           "expires_at": now_f + days_f * 86400.0, "source": src}
    rows.append(row)
    st.kv_set(KV_OVERLAY_KEY, json.dumps(rows, ensure_ascii=False))
    return {"added": True, "already": False, "already_in_config": False,
            "already_in_overlay": False, "symbol": sym,
            "added_at": now_f, "expires_at": row["expires_at"],
            "source": src, "aliases": alias_list, "row": row}


def effective_symbols(cfg, st, now=None):
    """THE watched list, one entry point (decision D12): parse_symbols over
    the declared rows, then overlay rows that are unexpired and not already
    declared (compared after normalize_text, so `２４５１` meets `2451`).
    `parse_symbols` itself stays pure and untouched — overlay rows go
    through it too, so matchers are compiled exactly once, one way."""
    wind_cfg = _as_wind_cfg(cfg)
    base = parse_symbols(wind_cfg)
    if st is None:
        return base
    try:
        rows = watch_overlay(st, now)
    except Exception:
        return base
    if not rows:
        return base
    seen = {normalize_text(r["symbol"]) for r in base}
    extra = [r for r in rows if normalize_text(r["symbol"]) not in seen]
    if not extra:
        return base
    return base + parse_symbols({"symbol": extra})


def parse_topic_map(wind_cfg):
    """`cfg.wind["topic_map"]` rows -> {folded keyword: {keyword, symbols}}.

    The keyword goes through `normalize_text` like every other string in
    this module, so a declared keyword meets the (already folded) topic
    tokens half-way. The returned `keyword` keeps the operator's original
    spelling for display. This table is the ONLY topic->symbol
    correspondence the core may use (decision D9): a keyword with no row
    here stays `mapped: False` with `symbols: []`, and the topic order
    still opens — the core never guesses what a word refers to.
    """
    out = {}
    for row in _as_wind_cfg(wind_cfg).get("topic_map") or []:
        if not isinstance(row, dict):
            continue
        keyword = str(row.get("keyword") or "").strip()
        if not keyword:
            continue
        symbols = row.get("symbols")
        if isinstance(symbols, str):
            symbols = [s for s in symbols.split(",") if s.strip()]
        if not isinstance(symbols, (list, tuple)):
            symbols = []
        symbols = [str(s).strip() for s in symbols if str(s).strip()]
        key = normalize_text(keyword)
        if key:
            out[key] = {"keyword": keyword, "symbols": symbols}
    return out


#: Which tokenizer produced a scan's numbers. Written into every scan
#: result and topic payload so numbers from different tokenizers are never
#: compared as if they were one series (decision D7).
TOKENIZER_MODE = "bigram"

#: Small built-in stopword tables (decision D3): counting semantics,
#: versioned with the code and pinned by tests, not another operator file.
#: The ASCII side
#: is function words and URL debris; the CJK side is common grammatical
#: bigram fragments a character tokenizer cannot length-gate away.
ASCII_STOPWORDS = frozenset({
    "the", "and", "for", "with", "https", "http", "com", "www",
    "this", "that", "are", "was", "were", "you", "your", "have",
})
CJK_STOPWORDS = frozenset({
    "的是", "是的", "了在", "在了", "的了", "了的", "是在", "在的",
    "和我", "我在", "沒有", "一個", "今天", "什麼", "怎麼", "已經",
    "還在", "就是", "也是", "不是", "這個", "那個", "都有", "我也",
})
STOPWORDS = ASCII_STOPWORDS | CJK_STOPWORDS

#: Continuous-segment splitter for `tokenize`: a CJK run (the range concept
#: borrowed from shared/humanizer/dedup.py's `_CJK` — rewritten here, that
#: module's whole-row branch is for similarity, not per-segment counting)
#: or an ASCII run of letters/digits.
_TOKEN_SEGMENT_RE = re.compile(
    r"(?P<cjk>[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]+)"
    r"|(?P<ascii>[a-z0-9]+)")


def tokenize(text):
    """One row's text -> the set of topic tokens it contains (per row, so a
    word repeated five times in one row still counts once).

    `normalize_text` folds first (fullwidth meets ASCII, case meets case).
    Then each continuous segment is routed on its own — mixed rows keep
    both halves: a CJK segment of length >= 2 contributes all its character
    bigrams, length >= 3 also all trigrams; an ASCII segment contributes
    its whole [a-z0-9]+ word only at length >= 3 (so codes like `2330` and
    `tsmc` are in, 1-2 letter debris is out). Tokens on the stopword tables
    are dropped.

    這個簽名就是日後 jieba 的替換面：same input, same set-of-strings
    output, and `TOKENIZER_MODE` records which implementation ran — the
    counting code above this signature never needs to know.
    """
    out = set()
    for m in _TOKEN_SEGMENT_RE.finditer(normalize_text(text)):
        seg = m.group("cjk")
        if seg is not None:
            if len(seg) >= 2:
                for i in range(len(seg) - 1):
                    tok = seg[i:i + 2]
                    if tok not in STOPWORDS:
                        out.add(tok)
            if len(seg) >= 3:
                for i in range(len(seg) - 2):
                    tok = seg[i:i + 3]
                    if tok not in STOPWORDS:
                        out.add(tok)
            continue
        word = m.group("ascii") or ""
        if len(word) >= 3 and word not in STOPWORDS:
            out.add(word)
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


# ----------------------------------------------------------------- v3 topics
def _topic_cfg_value(wind_cfg, key, default):
    """A wind_cfg dial with its default only when the key is absent/None —
    an explicit 0 (e.g. min_topic_ratio = 0) is an operator choice, not a
    missing value, so the `or default` idiom must not swallow it."""
    value = (wind_cfg or {}).get(key, default)
    return default if value is None else value


def _topic_cfg_int(wind_cfg, key, default):
    try:
        return int(_topic_cfg_value(wind_cfg, key, default))
    except (TypeError, ValueError):
        return int(default)


def _topic_cfg_float(wind_cfg, key, default):
    try:
        return float(_topic_cfg_value(wind_cfg, key, default))
    except (TypeError, ValueError):
        return float(default)


def _topic_map_hit(topic_map, keyword):
    """(symbols, mapped) for one token against a parsed topic map. A raw
    [[wind.topic_map]] row list is parsed on the way in, so callers may pass
    either `parse_topic_map` output or the config rows."""
    if not topic_map or not keyword:
        return [], False
    if isinstance(topic_map, (list, tuple)):
        topic_map = parse_topic_map({"topic_map": list(topic_map)})
    if not isinstance(topic_map, dict):
        return [], False
    key = normalize_text(keyword)
    entry = topic_map.get(key)
    if entry is None and keyword in topic_map:
        entry = topic_map[keyword]
    if entry is None:
        for k, v in topic_map.items():
            if normalize_text(k) == key:
                entry = v
                break
    if entry is None:
        return [], False
    if isinstance(entry, dict):
        symbols = entry.get("symbols") or []
    elif isinstance(entry, str):
        symbols = [s for s in entry.split(",") if s.strip()]
    elif isinstance(entry, (list, tuple)):
        symbols = list(entry)
    else:
        symbols = []
    return [str(s).strip() for s in symbols if str(s).strip()], True


def topic_heat(keyword, recent_by_day, baseline_daily_counts,
               second_pass_stats, wind_cfg, topic_map):
    """One topic token's verdict, shaped exactly like `heat_for`'s output
    (with `keyword` in the symbol's place) plus `recent_days` (how many
    distinct recent-window days the token actually appeared on), `symbols`
    and `mapped` from the declared topic map.

    Rising needs ALL THREE gates (decision D3/D4): other-author rows in the
    recent window >= min_topic_events, ratio >= min_topic_ratio, and
    distinct other authors >= min_topic_authors. The ratio is the recent
    DAILY MEAN over (baseline daily mean + 1) — a 6-row topic in a 7-day
    window is less than one row a day, and must not read as a multiple.

    The baseline mean is over ALL baseline days, missing days counting 0:
    `baseline_daily_counts` is one count per calendar baseline day (the
    scan materialises the zeros), because "nobody mentioned this topic,
    most days" is precisely the baseline, and averaging only over days the
    topic appeared on would inflate every quiet topic's history. An empty
    baseline sequence is honestly `no_baseline` — never flagged, mirroring
    `heat_for`. `recent_by_day` may be a {day: count} mapping, a sequence
    of daily counts, or a bare recent total.
    """
    wind_cfg = _as_wind_cfg(wind_cfg)
    # recent totals/coverage -------------------------------------------------
    if isinstance(recent_by_day, dict):
        recent_counts = [int(v or 0) for v in recent_by_day.values()]
    elif isinstance(recent_by_day, (int, float)):
        recent_counts = [int(recent_by_day)] if recent_by_day else []
    elif isinstance(recent_by_day, (list, tuple)):
        recent_counts = [int(v or 0) for v in recent_by_day]
    else:
        recent_counts = []
    events_n = sum(recent_counts)
    recent_days = sum(1 for v in recent_counts if v > 0)
    # second-pass evidence (other authors only; self_n rides beside) -------
    stats = second_pass_stats or {}

    def _stat_count(*names):
        for name in names:
            if name in stats and stats[name] is not None:
                value = stats[name]
                if isinstance(value, (set, frozenset, list, tuple, dict)):
                    return len(value)
                try:
                    return int(value)
                except (TypeError, ValueError):
                    return 0
        return 0

    authors_n = _stat_count("authors_n", "authors")
    containers_n = _stat_count("containers_n", "containers",
                                "container_counts")
    comments_n = _stat_count("comments_n")
    self_n = _stat_count("self_n")
    hot_containers = list(stats.get("hot_containers") or [])
    if not hot_containers and isinstance(stats.get("container_counts"),
                                          dict):
        ranked = sorted(stats["container_counts"].items(),
                        key=lambda kv: (-int(kv[1] or 0), _cid_key(kv[0])))
        hot_containers = [cid for cid, _n in ranked[:2]]
    samples = stats.get("samples")
    if samples is None:
        samples = stats.get("sample_ids") or []
    samples = list(samples or [])
    # baseline: ALL days (see docstring). A {day: count} mapping has no
    # length of its own when zero days are omitted, so its denominator is
    # the configured baseline window; a sequence carries its days itself.
    no_baseline = False
    baseline_mean = None
    ratio = None
    baseline_days = 0
    if isinstance(baseline_daily_counts, dict):
        counts = [int(v or 0) for v in baseline_daily_counts.values()]
        denom = _topic_cfg_int(wind_cfg, "topic_baseline_days", len(counts))
        if not counts and denom <= 0:
            no_baseline = True
        elif denom > 0:
            baseline_days = int(denom)
            baseline_mean = sum(counts) / float(denom)
        else:
            no_baseline = True
    else:
        counts = [int(v or 0) for v in (baseline_daily_counts or [])]
        if not counts:
            no_baseline = True
        else:
            baseline_days = len(counts)
            baseline_mean = sum(counts) / float(len(counts))
    symbols, mapped = _topic_map_hit(topic_map, keyword)
    out = {"keyword": keyword, "events_n": int(events_n),
           "comments_n": int(comments_n), "authors_n": int(authors_n),
           "containers_n": int(containers_n), "self_n": int(self_n),
           "hot_containers": hot_containers, "samples": samples,
           "recent_days": int(recent_days),
           "baseline_days": int(baseline_days),
           "baseline_mean": (round(baseline_mean, 2)
                             if baseline_mean is not None else None),
           "ratio": None, "rising": False, "no_baseline": bool(no_baseline),
           "symbols": symbols, "mapped": bool(mapped)}
    if no_baseline:
        return out
    recent_window = _topic_cfg_int(wind_cfg, "topic_recent_days", 7)
    if recent_window <= 0:
        recent_window = 7
    raw_ratio = (events_n / float(recent_window)) / (baseline_mean + 1.0)
    out["ratio"] = round(raw_ratio, 2)
    out["rising"] = bool(
        events_n >= _topic_cfg_int(wind_cfg, "min_topic_events", 5)
        and raw_ratio >= _topic_cfg_float(wind_cfg, "min_topic_ratio", 2.0)
        and authors_n >= _topic_cfg_int(wind_cfg, "min_topic_authors", 3))
    return out


def scan_topic_rows(rows, wind_cfg, self_norms, now, tz):
    """Pure two-pass topic count: stored rows -> candidate topic tokens.

    Rows are `st.wind_events` dicts (id, kind, author_norm, text, ts,
    container_id). Windows are calendar days in `tz` (the `day_str` rule): the
    recent window is the last `topic_recent_days` days including today;
    the baseline is the `topic_baseline_days` days before that. A row with
    ts <= 0 joins `unknown_ts` only — never a window, never a guess.

    Pass one counts, per tokenized row (tokens de-duplicated within the
    row), (token, day) other-author row frequencies plus each token's
    recent-window self-row count; self rows never enter the other-author
    frequencies, authors, containers or samples (the v2 self split). A
    token becomes a candidate when its recent total reaches
    `min_topic_events` AND it appeared on >= 2 distinct recent days — no
    author or ratio gate yet, because pass one deliberately does not keep
    per-token author sets (that memory is unbounded over the vocabulary).
    Pass two re-scans the in-memory rows for candidate tokens only and
    collects authors, containers, comments and samples (the scan_events
    sample rule, max 3) for `topic_heat`.

    Returns {"candidates": [...rising first, then -events_n, then keyword],
    "scanned_rows": n, "unknown_ts": n, "tokenizer": TOKENIZER_MODE}.
    Candidates are pre-truncation: the board cut (topic_max_board) happens
    where the payload is assembled, not in this pure count.
    """
    wind_cfg = _as_wind_cfg(wind_cfg)
    rows = list(rows or [])
    now_f = float(now or time.time())
    tz = tz or ""
    today = day_str(now_f, tz)
    recent_days_cfg = max(1, _topic_cfg_int(wind_cfg, "topic_recent_days", 7))
    baseline_days_cfg = max(0, _topic_cfg_int(wind_cfg, "topic_baseline_days",
                                              28))
    recent_day_list = [_shift_day(today, -back)
                       for back in range(recent_days_cfg - 1, -1, -1)]
    baseline_day_list = [_shift_day(today, -back)
                         for back in range(recent_days_cfg
                                           + baseline_days_cfg - 1,
                                           recent_days_cfg - 1, -1)]
    recent_set = set(recent_day_list)
    baseline_set = set(baseline_day_list)
    self_raw = {str(x) for x in (self_norms or ())}
    self_norm_set = {norm_name(x) for x in self_raw}
    self_norm_set.discard("")

    def _is_self(author_norm):
        a = str(author_norm or "")
        return a in self_raw or norm_name(a) in self_norm_set

    def _row_day(row):
        try:
            ts = float(row.get("ts") or 0)
        except (TypeError, ValueError):
            ts = 0.0
        if ts <= 0:
            return ts, None
        return ts, _day_of(ts, tz)

    # ---- pass one: (token, day) frequencies + recent self counts --------
    counts = Counter()
    self_recent = Counter()
    unknown_ts = 0
    for row in rows:
        if not isinstance(row, dict):
            continue
        _ts, day = _row_day(row)
        if day is None:
            unknown_ts += 1
            continue
        if day not in recent_set and day not in baseline_set:
            continue
        tokens = tokenize(row.get("text") or "")
        if not tokens:
            continue
        if _is_self(row.get("author_norm") or ""):
            if day in recent_set:
                for tok in tokens:
                    self_recent[tok] += 1
            continue
        for tok in tokens:
            counts[(tok, day)] += 1
    # ---- candidate gate: recent volume + >= 2 distinct recent days ------
    min_events = _topic_cfg_int(wind_cfg, "min_topic_events", 5)
    recent_by_token = {}
    for (tok, day), n in counts.items():
        if day in recent_set:
            recent_by_token.setdefault(tok, {})[day] = n
    candidate_tokens = []
    for tok, by_day in recent_by_token.items():
        total = sum(by_day.values())
        coverage = sum(1 for v in by_day.values() if v > 0)
        if total >= min_events and coverage >= 2:
            candidate_tokens.append(tok)
    candidate_set = set(candidate_tokens)
    # ---- pass two: evidence for candidates only --------------------------
    evidence = {tok: {"comments_n": 0, "authors": set(),
                      "container_counts": Counter(), "samples": [],
                      "_last_ts": -1.0}
                for tok in candidate_tokens}
    if candidate_set:
        for row in rows:
            if not isinstance(row, dict):
                continue
            ts, day = _row_day(row)
            if day is None or day not in recent_set:
                continue
            if _is_self(row.get("author_norm") or ""):
                continue
            hits = tokenize(row.get("text") or "") & candidate_set
            if not hits:
                continue
            is_comment = str(row.get("kind") or "") not in ("post", "")
            author = str(row.get("author_norm") or "") or "?"
            cid = row.get("container_id")
            try:
                eid = int(row.get("id") or 0)
            except (TypeError, ValueError):
                eid = 0
            for tok in hits:
                ev = evidence[tok]
                if is_comment:
                    ev["comments_n"] += 1
                ev["authors"].add(author)
                if cid:
                    ev["container_counts"][cid] += 1
                # scan_events' sample rule verbatim: newest ids first,
                # distinct, at most 3.
                if len(ev["samples"]) < 3 or ts > ev["_last_ts"]:
                    pair = (float(ts), eid)
                    if pair[1] and pair not in ev["samples"]:
                        ev["samples"].append(pair)
                        ev["samples"].sort(key=lambda p: -p[0])
                        ev["samples"] = ev["samples"][:3]
                        ev["_last_ts"] = ev["samples"][0][0]
    topic_map = parse_topic_map(wind_cfg)
    candidates = []
    for tok in candidate_tokens:
        ev = evidence[tok]
        ranked = sorted(ev["container_counts"].items(),
                        key=lambda kv: (-kv[1], _cid_key(kv[0])))
        second = {
            "comments_n": int(ev["comments_n"]),
            "authors_n": len(ev["authors"]),
            "containers_n": len(ev["container_counts"]),
            "container_counts": dict(ev["container_counts"]),
            "hot_containers": [cid for cid, _n in ranked[:2]],
            "samples": [i for _t, i in ev["samples"]],
            "self_n": int(self_recent.get(tok, 0)),
        }
        recent_by_day = {day: recent_by_token[tok][day]
                         for day in recent_day_list
                         if recent_by_token[tok].get(day)}
        baseline_daily = [counts.get((tok, day), 0)
                          for day in baseline_day_list]
        candidates.append(topic_heat(tok, recent_by_day, baseline_daily,
                                     second, wind_cfg, topic_map))
    candidates.sort(key=lambda r: (not r["rising"], -r["events_n"],
                                   r["keyword"]))
    return {"candidates": candidates, "scanned_rows": len(rows),
            "unknown_ts": unknown_ts, "tokenizer": TOKENIZER_MODE}


#: The wind_topic order's fixed note (its discipline sentence is not
#: negotiable wording): the numbers are the tool's, the topic->stock
#: correspondence is the reader's judgement, and answering sends nothing.
_TOPIC_ORDER_NOTE = (
    "話題熱度數字與樣本 event id 都在這裡；數字是工具算的，"
    "話題與股票的對應關係是你的判讀。回答 --reason 記判讀；"
    "要盯就 @PROG@ wind add <股票>。回答本身不發送任何東西。")


def scan_topics_if_due(cfg, st, wind_cfg, now=None, force=False):
    """The topic pass on its own slow clock (decision D6), mirroring
    `scan_if_due`'s contract: stamp the attempt BEFORE scanning, swallow
    every failure into the returned dict. Off (`topic_scan` false) is a
    value, not an error, and stamps nothing."""
    # Tolerate the (cfg, st, now, wind_cfg) call order as well: the two
    # middle arguments are unambiguous by type (seconds vs. config table).
    if isinstance(wind_cfg, (int, float)):
        stamp = wind_cfg
        wind_cfg = now if isinstance(now, dict) else _wind_cfg_of(cfg)
        now = stamp
    if wind_cfg is None:
        wind_cfg = _wind_cfg_of(cfg)
    wind_cfg = _as_wind_cfg(wind_cfg)
    if not wind_cfg.get("topic_scan"):
        return {"enabled": False, "scanned": False, "skipped": "off"}
    now_f = float(now or time.time())
    every = _topic_cfg_float(wind_cfg, "topic_refresh_every_s", 21600.0)
    last = st.kv_float(KV_TOPIC_SCAN_KEY, 0.0)
    if not force and every > 0 and now_f - last < every:
        return {"enabled": True, "scanned": False, "skipped": "not due",
                "next_due_s": round(every - (now_f - last), 1)}
    st.kv_set(KV_TOPIC_SCAN_KEY, str(now_f))
    try:
        recent_days_cfg = max(1, _topic_cfg_int(wind_cfg,
                                                 "topic_recent_days", 7))
        baseline_days_cfg = max(0, _topic_cfg_int(wind_cfg,
                                                   "topic_baseline_days", 28))
        cut = now_f - (recent_days_cfg + baseline_days_cfg) * 86400.0
        rows = st.wind_events(cut)
        try:
            self_norms = st.self_author_norms()
        except Exception:
            self_norms = ()
        tz = getattr(st, "tz", "") or ""
        try:
            today = st.today_str(now_f)
        except Exception:
            today = day_str(now_f, tz)
        result = scan_topic_rows(rows, wind_cfg, self_norms, now_f, tz)
        candidates = result["candidates"]
        max_board = _topic_cfg_int(wind_cfg, "topic_max_board", 12)
        board = candidates[:max_board] if max_board > 0 else candidates
        rising = [c["keyword"] for c in candidates if c.get("rising")]
        out = {"enabled": True, "scanned": True, "day": today,
               "scanned_rows": result["scanned_rows"],
               "unknown_ts": result["unknown_ts"],
               "tokenizer": result["tokenizer"],
               "candidates": candidates, "topics": board,
               "rising": rising}
        if rising:
            oid, created = flow.open_wind_topic(st, cfg, {
                "day": today,
                "window": {"recent_days": recent_days_cfg,
                           "baseline_days": baseline_days_cfg},
                "scanned_rows": result["scanned_rows"],
                "unknown_ts": result["unknown_ts"],
                "tokenizer": TOKENIZER_MODE,
                "note": _TOPIC_ORDER_NOTE,
                "topics": board})
            out["order_id"] = oid
            out["order_created"] = created
        if wind_cfg.get("auto_watch"):
            # D13, after the topic order: rising AND mapped only — the
            # declared topic_map is the sole correspondence the core may
            # act on, so an unmapped rising topic stays a human judgement
            # (`wind add` by hand). Off = this block never runs, writes
            # nothing, and leaves no `auto_watch` key (關了無痕).
            auto_results = []
            try:
                days = _topic_cfg_int(wind_cfg, "auto_watch_days", 14)
                seen, wanted = set(), []
                for cand in candidates:
                    if not (cand.get("rising") and cand.get("mapped")):
                        continue
                    for sym in cand.get("symbols") or []:
                        text = str(sym).strip()
                        norm = normalize_text(text)
                        if text and norm not in seen:
                            seen.add(norm)
                            wanted.append(text)
                for sym in wanted:
                    try:
                        res = overlay_add(st, sym, days,
                                          source="discovery", now=now_f,
                                          cfg=wind_cfg)
                        auto_results.append({
                            "symbol": sym,
                            "added": bool(res.get("added")),
                            "already": bool(res.get("already")),
                            "status": ("added" if res.get("added")
                                       else "already"),
                            "expires_at": res.get("expires_at"),
                            "source": res.get("source")})
                    except Exception as e:
                        auto_results.append({
                            "symbol": sym, "added": False,
                            "already": False,
                            "error": f"{type(e).__name__}: {e}"[:300]})
            except Exception as e:      # never fail the topic order
                auto_results.append({
                    "symbol": "", "added": False, "already": False,
                    "error": f"{type(e).__name__}: {e}"[:300]})
            out["auto_watch"] = auto_results
        if rising and wind_cfg.get("judgment_research"):
            # D15 twin of the symbol pass: after auto_watch, one question
            # per topic order per day over the rising board's samples.
            try:
                rising_topics = [t for t in board if t.get("rising")]
                out["judgment"] = _queue_judgment_ask(
                    cfg, st, out.get("order_id"),
                    _topic_judgment_question(rising_topics), today)
            except Exception as e:
                out["judgment"] = {"error": f"{type(e).__name__}: {e}"[:300]}
        return out
    except Exception as e:            # the briefing contract, verbatim
        return {"enabled": True, "scanned": False,
                "error": f"{type(e).__name__}: {e}"[:300]}


def scan_if_due(cfg, st, now=None, force=False):
    """Round hook (briefing's pattern): scan at most every
    [wind] refresh_every_s, stamp the attempt BEFORE scanning, and swallow
    every failure into the returned dict — wind never fails a round."""
    wind_cfg = getattr(cfg, "wind", None) or {}
    if not wind_cfg.get("enabled", False):
        return {"enabled": False, "scanned": False, "skipped": "off"}
    now = float(now or time.time())

    def _with_topic(result):
        # v3 topic tail: after the symbol scan completes (even when it
        # skipped for having no symbols — discovery needs no declared
        # list), its own try, its own stamp/clock inside
        # scan_topics_if_due. The result nests under out["topic"], NEVER a
        # new round top-level key (MODE_C_KEYS). Knob off: no "topic" key
        # at all, and no topic stamp is written.
        if wind_cfg.get("topic_scan"):
            try:
                result["topic"] = scan_topics_if_due(
                    cfg, st, wind_cfg, now, force=force)
            except Exception as e:
                result["topic"] = {"enabled": True, "scanned": False,
                                   "error": f"{type(e).__name__}: {e}"[:300]}
        return result

    every = float(wind_cfg.get("refresh_every_s", 3600.0) or 0.0)
    last = st.kv_float(KV_SCAN_KEY, 0.0)
    if not force and every > 0 and now - last < every:
        # The symbol clock is not due, but the topic clock is independent
        # (D6): it may still be due inside this same call.
        return _with_topic({"enabled": True, "scanned": False,
                            "skipped": "not due",
                            "next_due_s": round(every - (now - last), 1)})
    st.kv_set(KV_SCAN_KEY, str(now))
    try:
        out = _scan(cfg, st, wind_cfg, now)
    except Exception as e:            # the briefing contract, verbatim
        return {"enabled": True, "scanned": False,
                "error": f"{type(e).__name__}: {e}"[:300]}
    return _with_topic(out)


def _scan(cfg, st, wind_cfg, now):
    symbols = effective_symbols(wind_cfg, st, now=now)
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
    if rising and wind_cfg.get("judgment_research"):
        # D15, after the order is opened/refreshed: one templated question
        # per order per day (the first rising row carries the samples);
        # a broken queue is a line in `judgment`, never a failed scan.
        try:
            out["judgment"] = _queue_judgment_ask(
                cfg, st, out.get("order_id"),
                _symbol_judgment_question(rising[0]), today)
        except Exception as e:
            out["judgment"] = {"error": f"{type(e).__name__}: {e}"[:300]}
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


def _sample_ids_text(ids):
    """Sample event ids as `e1、e2`, or the honest `無樣本` when a board row
    carried none — the templated research question is still queued then,
    and says so instead of inventing examples."""
    out, seen = [], set()
    for raw in ids or []:
        try:
            eid = int(raw)
        except (TypeError, ValueError):
            continue
        if eid and eid not in seen:
            seen.add(eid)
            out.append(f"e{eid}")
    return "、".join(out) if out else "無樣本"


def _symbol_judgment_question(row):
    """The D15 symbol-order template, one deterministic Chinese sentence:
    the samples are named by event id so the research queue (and a reader
    of the question) can trace exactly what is being judged."""
    sym = str((row or {}).get("symbol") or "")
    return (f"這些樣本（{_sample_ids_text((row or {}).get('samples'))}）的"
            f"討論顯示的是 {sym} 的真話題，還是同名誤入的雜訊？"
            f"請給出證據。")


def _topic_judgment_question(topics):
    """The D15 topic-order template: what are these samples discussing,
    and which stocks might they concern — evidence and confidence, never
    a bare guess."""
    ids = []
    for topic in topics or []:
        ids.extend((topic or {}).get("samples") or [])
    return (f"以下樣本（event id {_sample_ids_text(ids)}）在討論什麼？"
            f"可能關聯到哪些股票？請給出證據與信心。")


def _queue_judgment_ask(cfg, st, oid, question, today):
    """Queue the D15 judgement question for one order, at most one per
    order per day (kv `wind_judge_<oid>_<today>`, auto_research's dedupe).

    Returns an info dict and never raises: success reads
    {judgment_ask, order_id}; an already-queued-today hit reads
    {skipped, judgment_ask, order_id} and re-stamps the id into a payload
    a refresh may have overwritten; any failure reads {error: ...} and
    stamps NOTHING, so the next scan the same day may retry — the stamp
    is written only after the id is safely on the order. The answer, when
    research later produces one, closes nothing and sends nothing: it is
    displayed on the order as an outside viewpoint."""
    if not oid:
        return {"error": "no open order to attach the research question to"}
    key = f"wind_judge_{oid}_{today}"
    try:
        existing = st.kv_get(key)
    except Exception:
        existing = ""
    if existing:
        try:
            rid = int(existing)
        except (TypeError, ValueError):
            rid = existing
        try:
            order = st.order(oid)
            if order:
                payload = dict(order.get("payload") or {})
                if payload.get("judgment_ask") != rid:
                    payload["judgment_ask"] = rid
                    st.reopen_order(
                        oid, payload, int(order.get("attempt") or 1),
                        order.get("style_hint") or "")
        except Exception:
            pass
        return {"skipped": "already queued today", "judgment_ask": rid,
                "order_id": oid}
    try:
        res = research.ask(cfg, question, tag="wind")
    except Exception as e:
        return {"error": f"{type(e).__name__}: {e}"[:300]}
    raw_id = (res or {}).get("id") if isinstance(res, dict) else res
    try:
        rid = int(raw_id)
    except (TypeError, ValueError):
        return {"error": "research.ask returned no order id"}
    try:
        order = st.order(oid)
        if not order:
            return {"error": f"order {oid} disappeared before the "
                             f"research id could be attached"}
        payload = dict(order.get("payload") or {})
        payload["judgment_ask"] = rid
        st.reopen_order(oid, payload, int(order.get("attempt") or 1),
                        order.get("style_hint") or "")
    except Exception as e:
        return {"error": f"{type(e).__name__}: {e}"[:300]}
    try:
        st.kv_set(key, str(rid))
    except Exception as e:
        return {"error": f"{type(e).__name__}: {e}"[:300],
                "judgment_ask": rid, "order_id": oid}
    return {"judgment_ask": rid, "order_id": oid}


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
    symbols = [r["symbol"] for r in effective_symbols(wind_cfg, st, now=now)]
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
