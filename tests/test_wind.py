"""Stock-topic heat watch (`soc/core/wind.py`, branch feature/market-wind).

The feature's whole design bet is that the core counts and the brain judges.
What is nailed down here:

1. **Config is typed at load**: an unknown [wind] key, a duplicate
   [[wind.symbol]], or a "3" spelled as text fails while the file is read,
   not mid-scan.
2. **Matching is deterministic**: fullwidth digits and case folds; ASCII
   aliases need word boundaries so `202330` is not 2330; CJK aliases match
   as substrings (「開發金」 needs no boundary). No NLP — ever.
3. **ts=0 rows never get an invented day**: they count as unknown_ts and
   stay out of the daily buckets, the baseline, and every ratio.
4. **Rising is arithmetic with three independent guards** (absolute floor,
   multiple of baseline, >= 2 distinct authors) and a symbol with no
   history is reported honestly, never flagged.
5. **The wind order is a risk-shaped global ticket**: at most one open,
   refreshed by the next scan instead of stacked; answering records the
   judgement and changes nothing else (no draft, no action, no notify).
"""

import json
import time

import pytest

from conftest import cfg_text
from soc.core import config as cfg_mod
from soc.core import flow, wind
from soc.core.state import State
from soc.core.util import day_str

TZ = "Asia/Taipei"

WIND_TOML = '''
[wind]
enabled = true
refresh_every_s = 3600
lookback_days = 7
baseline_days = 28
min_events = 3
min_ratio = 2.0

[[wind.symbol]]
symbol = "2330"
aliases = ["台積電", "TSMC"]
'''


def _cfg(tmp_path, extra=WIND_TOML):
    p = tmp_path / "config.toml"
    p.write_text(cfg_text() + extra, encoding="utf-8")
    cfg = cfg_mod.load(config=str(p), state=str(tmp_path / "state"),
                       data=str(tmp_path / "data"))
    return cfg, State(cfg.paths.db, tz=cfg.tz, platform=cfg.platform)


def _ev(author, text, ts, kind="post"):
    tag = abs(hash(text + author + str(ts)))
    return {"kind": kind, "author": author, "text": text, "ts": ts,
            "url": f"https://example.com/{tag}",
            "external_id": f"x{tag}"}


# ------------------------------------------------------------------ config
def test_wind_defaults_are_off_and_typed(tmp_path):
    cfg, _st = _cfg(tmp_path, "")
    assert cfg.wind["enabled"] is False
    assert cfg.wind["symbol"] == []
    assert cfg.wind["min_ratio"] == 2.0


def test_unknown_wind_key_refused(tmp_path):
    with pytest.raises(cfg_mod.ConfigError):
        _cfg(tmp_path, "[wind]\nenables = true\n")


def test_string_number_refused(tmp_path):
    with pytest.raises(cfg_mod.ConfigError):
        _cfg(tmp_path, "[wind]\nenabled = true\nmin_events = \"3\"\n")


def test_duplicate_symbol_refused(tmp_path):
    with pytest.raises(cfg_mod.ConfigError):
        _cfg(tmp_path, '[[wind.symbol]]\nsymbol = "2330"\n'
                       '[[wind.symbol]]\nsymbol = "2330"\n')


def test_aliases_comma_string_splits(tmp_path):
    cfg, _st = _cfg(tmp_path, '[[wind.symbol]]\nsymbol = "2408"\n'
                              'aliases = "南亞科, nanya"\n')
    assert cfg.wind["symbol"][0]["aliases"] == ["南亞科", "nanya"]


def test_knobs_registry_knows_every_wind_key():
    from soc.core import knobs
    for key in cfg_mod.DEFAULT_WIND:
        assert knobs.current.__name__ == "current"
        assert key in knobs.allowed("wind"), f"[wind] {key} not allowed"


# ---------------------------------------------------------------- matching
def test_parse_symbols_folds_case_and_width():
    parsed = wind.parse_symbols(
        {"symbol": [{"symbol": "２３３０", "aliases": ["台積電", "TSMC"]}]})
    names = [n for n, _rx in parsed[0]["aliases"]]
    assert "2330" in names and "tsmc" in names and "台積電" in names


def test_ascii_alias_needs_boundaries():
    rows = [{"id": 1, "kind": "post", "author_norm": "a", "ts": 100,
             "container_id": None, "text": "今天買 2330 好嗎"},
            {"id": 2, "kind": "post", "author_norm": "b", "ts": 100,
             "container_id": None, "text": "單號 202330 不是股票"},
            {"id": 3, "kind": "post", "author_norm": "c", "ts": 100,
             "container_id": None, "text": "ＴＳＭＣ 全形也能中"}]
    symbols = wind.parse_symbols({"symbol": [{"symbol": "2330",
                                              "aliases": ["tsmc"]}]})
    per = wind.scan_events(rows, symbols, TZ)
    hit_ids = []
    for d in per["2330"]["days"].values():
        hit_ids += d["sample_ids"]
    assert 2 not in hit_ids
    assert 1 in hit_ids and 3 in hit_ids


def test_cjk_alias_substring_matches():
    rows = [{"id": 9, "kind": "post", "author_norm": "a", "ts": 100,
             "container_id": None, "text": "開發金庫房租了"}]
    symbols = wind.parse_symbols({"symbol": [{"symbol": "開發金",
                                              "aliases": []}]})
    per = wind.scan_events(rows, symbols, TZ)
    total = sum(d["events_n"] for d in per["開發金"]["days"].values())
    assert total == 1                       # CJK: plain substring, no boundary


def test_unknown_ts_counted_not_dated():
    rows = [{"id": 1, "kind": "post", "author_norm": "a", "ts": 0,
             "container_id": None, "text": "没有時間的 2330"}]
    symbols = wind.parse_symbols({"symbol": [{"symbol": "2330"}]})
    per = wind.scan_events(rows, symbols, TZ)
    assert per["2330"]["days"] == {}
    assert per["2330"]["unknown_ts"] == 1


def test_comment_and_author_counts():
    now = time.time()
    rows = [
        {"id": 1, "kind": "post", "author_norm": "alice", "ts": now,
         "container_id": 1, "text": "買 2330"},
        {"id": 2, "kind": "comment", "author_norm": "bob", "ts": now,
         "container_id": 1, "text": "2330 我也"},
        {"id": 3, "kind": "comment", "author_norm": "bob", "ts": now,
         "container_id": 2, "text": "再談 tsmc"},
    ]
    symbols = wind.parse_symbols({"symbol": [{"symbol": "2330",
                                              "aliases": ["tsmc"]}]})
    per = wind.scan_events(rows, symbols, TZ)
    d = per["2330"]["days"][day_str(now, TZ)]
    assert d["events_n"] == 3
    assert d["comments_n"] == 2
    assert d["authors_n"] == 2
    assert d["containers_n"] == 2


# -------------------------------------------------------------------- heat
def test_no_history_never_flags():
    r = wind.heat_for("2330", {"events_n": 99, "comments_n": 0,
                               "authors_n": 9, "containers_n": 1,
                               "sample_ids": []}, [],
                      {"min_events": 3, "min_ratio": 2.0})
    assert r["no_baseline"] and not r["rising"]


def test_three_guards_and_zero_baseline():
    cfgw = {"min_events": 3, "min_ratio": 2.0}
    base = [0, 0, 0, 0]
    row = {"events_n": 3, "comments_n": 1, "authors_n": 2,
           "containers_n": 1, "sample_ids": []}
    assert wind.heat_for("2330", row, base, cfgw)["rising"]  # 3 >= 2*(0+1)
    one_author = dict(row, authors_n=1)
    assert not wind.heat_for("2330", one_author, base, cfgw)["rising"]
    too_few = dict(row, events_n=2)
    assert not wind.heat_for("2330", too_few, base, cfgw)["rising"]
    cold = {"events_n": 4, "comments_n": 0, "authors_n": 4,
            "containers_n": 1, "sample_ids": []}
    assert not wind.heat_for("2330", cold, [10] * 10, cfgw)["rising"]


# ------------------------------------------------------------------ scan
def test_scan_disabled_is_honest(tmp_path):
    cfg, st = _cfg(tmp_path, "")
    out = wind.scan_if_due(cfg, st, force=True)
    assert out == {"enabled": False, "scanned": False, "skipped": "off"}


def test_scan_no_symbols(tmp_path):
    cfg, st = _cfg(tmp_path, "[wind]\nenabled = true\n")
    out = wind.scan_if_due(cfg, st, force=True)
    assert out["skipped"] == "no [[wind.symbol]] configured"


def test_scan_paces_on_refresh_every_s(tmp_path):
    cfg, st = _cfg(tmp_path)
    now = time.time()
    assert wind.scan_if_due(cfg, st, now=now, force=True)["scanned"]
    nxt = wind.scan_if_due(cfg, st, now=now + 60)
    assert nxt["skipped"] == "not due" and nxt["next_due_s"] > 0
    assert wind.scan_if_due(cfg, st, now=now + 3700)["scanned"]


def test_scan_rising_opens_one_refreshed_order(tmp_path):
    cfg, st = _cfg(tmp_path)
    now = time.time()
    today = st.today_str(now)
    # twenty days of quiet history: one mention a day, never rising alone
    for back in range(1, 21):
        st.upsert_wind_obs("2330", wind._shift_day(today, -back),
                           events_n=1, comments_n=0, authors_n=1,
                           containers_n=1, samples=[], scanned_at=now)
    ids = []
    for author in ["alice", "bob", "carol", "dave"]:
        eid, _c = st.add_event(_ev(author, f"2330 討論 {author}", now - 30))
        ids.append(eid)
    out = wind.scan_if_due(cfg, st, now=now)
    assert out["scanned"] and out["rising"] == ["2330"]
    row = next(b for b in out["board"] if b["symbol"] == "2330")
    assert row["events_n"] == 4 and row["authors_n"] >= 2
    assert row["baseline_mean"] == 1.0 and row["ratio"] == 2.0
    assert set(row["samples"]) <= set(ids)
    open_orders = st.orders(kind="wind", status="open")
    assert len(open_orders) == 1
    # the ledger row exists for the dashboard and the next baseline
    led = st.wind_observations(symbol="2330", since_day=today,
                               until_day=today)
    assert len(led) == 1 and led[0]["events_n"] == 4
    # a second scan refreshes the SAME order, never stacks
    st.add_event(_ev("erin", "2330 又一家", now - 10))
    out2 = wind.scan_if_due(cfg, st, now=now + 3700)
    assert out2["order_created"] is False
    assert out2["order_id"] == open_orders[0]["id"]
    assert len(st.orders(kind="wind", status="open")) == 1


def _seed_quiet_history(st, now, back=20):
    """A symbol with NO history is honestly never flagged (that is its own
    test), so tests that want a rising board seed a quiet baseline."""
    today = st.today_str(now)
    for i in range(1, back + 1):
        st.upsert_wind_obs("2330", wind._shift_day(today, -i), events_n=1,
                           comments_n=0, authors_n=1, containers_n=1,
                           samples=[], scanned_at=now)


def test_answer_records_judgement_and_sends_nothing(tmp_path):
    cfg, st = _cfg(tmp_path)
    now = time.time()
    _seed_quiet_history(st, now)
    for author in ["a1", "a2", "a3", "a4"]:
        st.add_event(_ev(author, "買進 2330 看多", now - 20))
    out = wind.scan_if_due(cfg, st, now=now)
    oid = out["order_id"]
    rc = flow.answer(st, cfg, None, oid, reason="同名誤入，多數在講小吃攤")
    assert rc.ok and rc.rc == 0
    order = st.order(oid)
    assert order["status"] == "done"
    assert "同名誤入" in order["result"]
    # nothing else moved: no draft, no queued action, no notification
    assert st.orders(status="open") == []
    assert st._all("SELECT * FROM drafts") == []
    assert st._all("SELECT * FROM notifications") == []


def test_answer_needs_reason(tmp_path):
    cfg, st = _cfg(tmp_path)
    now = time.time()
    _seed_quiet_history(st, now)
    for author in ["a1", "a2", "a3", "a4"]:
        st.add_event(_ev(author, "2330 升溫", now - 20))
    oid = wind.scan_if_due(cfg, st, now=now)["order_id"]
    rc = flow.answer(st, cfg, None, oid)
    assert not rc.ok and rc.rc == 1


# ------------------------------------------------------------- cli wiring
def test_wind_verb_exists_on_every_voice(live):
    # the live fixture's config leaves [wind] off: scan says so and exits 0
    for args in [("wind", "scan"), ("wind", "show"), ("wind", "list")]:
        r = live(*args, json=True)
        assert r.rc == 0, r
    # tasks --kind wind is a legal filter (ORDER_KINDS drives the choices)
    assert live("tasks", "--kind", "wind", json=True).rc == 0


# ------------------------------------------------------------------- v2
def _v2_writers(cfg, st):
    from soc.core.shared.queue.store import Store
    from soc.core.writers import Writers
    store = Store(str(cfg.paths.db))
    return Writers(cfg, st, store), store


def _open_wind_order(tmp_path):
    """Seed the quiet baseline the rising tests rely on, scan, and hand
    back (cfg, state, open wind order id, scan instant)."""
    cfg, st = _cfg(tmp_path)
    now = time.time()
    _seed_quiet_history(st, now)
    for author in ["a1", "a2", "a3", "a4"]:
        st.add_event(_ev(author, f"2330 討論 {author}", now - 20))
    out = wind.scan_if_due(cfg, st, now=now)
    assert out["rising"] == ["2330"] and out.get("order_id")
    return cfg, st, out["order_id"], now


def test_scan_events_self_rows_only_land_in_self_n():
    now = time.time()
    rows = [
        {"id": 1, "kind": "post", "author_norm": "me", "ts": now - 30,
         "container_id": 99, "text": "我家自己講 2330"},
        {"id": 2, "kind": "post", "author_norm": "me", "ts": now - 20,
         "container_id": 99, "text": "我家再講 2330"},
        {"id": 3, "kind": "post", "author_norm": "alice", "ts": now - 10,
         "container_id": 1, "text": "別人講 2330"},
        {"id": 4, "kind": "comment", "author_norm": "bob", "ts": now,
         "container_id": 1, "text": "2330 我也來"},
    ]
    symbols = wind.parse_symbols({"symbol": [{"symbol": "2330"}]})
    per = wind.scan_events(rows, symbols, TZ, 3, self_norms={"me"})
    d = per["2330"]["days"][day_str(now, TZ)]
    assert d["events_n"] == 2
    assert d["self_n"] == 2
    assert d["authors_n"] == 2
    assert d["containers_n"] == 1
    assert d["hot_containers"] == [1]
    assert set(d["sample_ids"]) == {3, 4}


def test_scan_excludes_registered_self_author_end_to_end(tmp_path):
    from soc.core import notables
    cfg, st = _cfg(tmp_path)
    notables.upsert(st, "me", "verified_normal", category="self",
                    evidence="operator account")
    now = time.time()
    today = st.today_str(now)
    _seed_quiet_history(st, now)
    for author in ["alice", "bob", "carol"]:
        st.add_event(_ev(author, f"2330 別人討論 {author}", now - 20))
    for i in range(2):
        st.add_event(_ev("me", f"2330 我家發言 {i}", now - 10))
    out = wind.scan_if_due(cfg, st, now=now)
    row = next(b for b in out["board"] if b["symbol"] == "2330")
    assert row["events_n"] == 3
    assert row["self_n"] == 2
    assert row["authors_n"] == 3
    # 3 other-author rows over a baseline of 1 is 1.5x, not rising: our
    # own two rows must not be what tips the board over the gate.
    assert not row["rising"]
    led = st.wind_observations(symbol="2330", since_day=today,
                               until_day=today)
    assert len(led) == 1
    assert led[0]["events_n"] == 3 and led[0]["self_n"] == 2


def test_background_block_from_open_wind_order(tmp_path):
    cfg, st, _oid, _now = _open_wind_order(tmp_path)
    text, items = wind.background_block(cfg, st)
    assert "2330" in text
    assert "4 則討論/4 位作者" in text
    assert "升溫" in text
    assert "不要保證漲跌" in text
    assert len(text) <= 240
    assert items and items[0]["symbol"] == "2330"
    assert items[0]["rising"] is True


def test_background_block_uses_today_ledger_without_open_order(tmp_path):
    cfg, st = _cfg(tmp_path)
    now = time.time()
    today = st.today_str(now)
    st.upsert_wind_obs("2330", today, events_n=5, comments_n=1,
                       authors_n=3, containers_n=2, samples=[],
                       scanned_at=now, self_n=1)
    text, items = wind.background_block(cfg, st)
    assert "2330" in text
    assert "5 則討論/3 位作者" in text
    assert "不要保證漲跌" in text
    assert len(text) <= 240
    assert items[0]["events_n"] == 5


def test_background_block_empty_when_prompt_context_or_wind_off(tmp_path):
    cfg, st = _cfg(tmp_path)
    now = time.time()
    today = st.today_str(now)
    st.upsert_wind_obs("2330", today, events_n=5, comments_n=0,
                       authors_n=3, containers_n=1, samples=[],
                       scanned_at=now)
    cfg.wind["prompt_context"] = False
    assert wind.background_block(cfg, st) == ("", [])
    cfg.wind["prompt_context"] = True
    cfg.wind["enabled"] = False
    assert wind.background_block(cfg, st) == ("", [])


def test_gen_payload_carries_wind_keys_with_and_without_open_order(tmp_path):
    cfg, st = _cfg(tmp_path)
    event = {"id": 7, "kind": "post", "author": "alice",
             "text": "2330 今天好熱", "url": "https://example.com/x7",
             "external_id": "x7", "respond_to": ""}
    payload = flow.gen_payload(st, cfg, event)
    assert "wind" in payload and "wind_items" in payload
    assert payload["wind"] == ""
    assert payload["wind_items"] == []
    # Now open a rising wind order on the same deployment: the payload
    # must carry the same block the prompt received.
    now = time.time()
    _seed_quiet_history(st, now)
    for author in ["a1", "a2", "a3", "a4"]:
        st.add_event(_ev(author, f"2330 討論 {author}", now - 20))
    assert wind.scan_if_due(cfg, st, now=now)["rising"] == ["2330"]
    payload = flow.gen_payload(st, cfg, event)
    assert isinstance(payload["wind"], str) and payload["wind"]
    assert "2330" in payload["wind"]
    assert payload["wind_items"]
    assert payload["wind_items"][0]["symbol"] == "2330"


def test_wind_answer_with_text_pending_group_post_then_approve_queues_it(
        tmp_path):
    cfg, st, oid, _now = _open_wind_order(tmp_path)
    wr, store = _v2_writers(cfg, st)
    target = "https://www.facebook.com/groups/1234567890/"
    rc = flow.answer(st, cfg, wr, oid, reason="真話題",
                     text="2330 今天討論真的很多", target=target)
    assert rc.ok and rc.rc == 0, rc
    did = rc.data["draft_id"]
    draft = st.draft(did)
    assert draft["status"] == "pending"
    assert draft["post_kind"] == "group_post"
    assert draft["event_id"] is None
    assert draft["url"] == target
    assert st.order(oid)["status"] == "done"
    approved = flow.approve(st, cfg, wr, did)
    assert approved.ok and approved.rc == 0, approved
    draft = st.draft(did)
    assert draft["status"] == "queued"
    assert draft["action_id"] == approved.data["action_id"]
    action = store.get(approved.data["action_id"])
    assert action is not None
    assert action.kind == "group_post"
    assert action.payload["kind"] == "group_post"
    assert action.payload["text"] == "2330 今天討論真的很多"


def test_wind_answer_with_text_frequency_gate_keeps_order_open(tmp_path):
    cfg, st, oid, _now = _open_wind_order(tmp_path)
    wr, store = _v2_writers(cfg, st)
    pre = store.enqueue(cfg.identity, "group_post",
                        {"kind": "group_post", "text": "2330 先前已發"})
    st._run("UPDATE actions SET status='done', result='fake:ok' WHERE id=?",
            (pre,))
    cfg.wind["max_self_posts_per_day"] = 1
    assert wind.self_posts_today(cfg, st) == 1
    rc = flow.answer(
        st, cfg, wr, oid, reason="真話題", text="2330 今天討論真的很多",
        target="https://www.facebook.com/groups/1234567890/")
    assert not rc.ok and rc.rc == 2, rc
    assert st.order(oid)["status"] == "open"
    assert st._all("SELECT * FROM drafts") == []


def test_wind_answer_with_text_pipeline_reject_keeps_order_open(tmp_path):
    # One link is only a warning in the humanizer; two links are an
    # error, which is the actual pipeline condition answer_wind_post
    # refuses on (prepared.ok is False -> rc 2, order stays open).
    cfg, st, oid, _now = _open_wind_order(tmp_path)
    wr, _store = _v2_writers(cfg, st)
    rc = flow.answer(
        st, cfg, wr, oid, reason="真話題",
        text="2330 看 https://a.co/1 https://b.co/2 討論很多",
        target="https://www.facebook.com/groups/1234567890/")
    assert not rc.ok and rc.rc == 2, rc
    assert any("links" in r for r in rc.data.get("reasons") or []), rc.data
    assert st.order(oid)["status"] == "open"
    assert st._all("SELECT * FROM drafts") == []


def test_wind_answer_with_text_bad_target_keeps_order_open(tmp_path):
    # A target with no "://" that names no container (and is not a
    # c<id> spelling) resolves to no URL at all: answer_wind_post
    # refuses with rc 2 before any draft exists, order stays open.
    cfg, st, oid, _now = _open_wind_order(tmp_path)
    wr, _store = _v2_writers(cfg, st)
    rc = flow.answer(st, cfg, wr, oid, reason="真話題",
                     text="2330 今天討論真的很多",
                     target="no-such-container-xyz")
    assert not rc.ok and rc.rc == 2, rc
    assert st.order(oid)["status"] == "open"
    assert st._all("SELECT * FROM drafts") == []


def test_impact_for_pure_medians_missing_days_and_note():
    obs = {
        "2026-01-01": 2,
        "2026-01-02": 4,
        "2026-01-03": 6,
        "2026-01-04": 12,
        "2026-01-05": 8,
        "2026-01-07": 10,
    }
    rep = wind.impact_for(obs, ["2026-01-03", "2026-01-06"])
    assert rep["n"] == 2
    assert rep["baseline_mean"] == 7.0
    # before: 4 (01-02) and 8 (01-05); after: 12 (01-04) and 10 (01-07)
    assert rep["median_before"] == 6.0
    assert rep["median_after"] == 11.0
    first, second = rep["days"]
    assert first == {"day": "2026-01-03", "before": 4, "at": 6, "after": 12,
                     "before_ratio": 0.5, "after_ratio": 1.5}
    assert second["day"] == "2026-01-06"
    assert second["before"] == 8 and second["at"] is None
    assert second["after"] == 10
    assert second["before_ratio"] == 1.0
    assert second["after_ratio"] == 1.25
    assert "未建立因果" in rep["note"]


def test_post_days_for_reads_sent_posts_and_skips_dry_run(tmp_path):
    cfg, st = _cfg(tmp_path)
    _wr, store = _v2_writers(cfg, st)
    now = time.time()
    today = st.today_str(now)
    yesterday = wind._shift_day(today, -1)
    # The ledger rows exist beside the sends; post_days_for itself
    # reads only the sent rows, so the dry-run exclusion is what the
    # yesterday/real split below actually proves.
    st.upsert_wind_obs("2330", yesterday, events_n=3, comments_n=0,
                       authors_n=2, containers_n=1, samples=[],
                       scanned_at=now)
    st.upsert_wind_obs("2330", today, events_n=4, comments_n=0,
                       authors_n=3, containers_n=1, samples=[],
                       scanned_at=now)
    real = store.enqueue(cfg.identity, "group_post",
                         {"kind": "group_post", "text": "2330 真的發出來了"})
    dry = store.enqueue(cfg.identity, "group_post",
                        {"kind": "group_post", "text": "2330 只是演練"})
    st._run("UPDATE actions SET status='done', result='fake:ok', "
            "created_at=? WHERE id=?", (now, real))
    st._run("UPDATE actions SET status='done', "
            "result='no-send(dry run):fake:group_post', created_at=? "
            "WHERE id=?", (now - 86400, dry))
    sent = st.sent_posts(0)
    assert [r["id"] for r in sent] == [real]
    parsed = wind.parse_symbols(cfg.wind)[0]
    assert wind.post_days_for(parsed, sent, st.tz) == [today]


def test_sync_prices_skips_when_no_price_library(tmp_path, monkeypatch):
    cfg, st = _cfg(tmp_path)
    monkeypatch.setattr(wind, "_price_source", lambda: (None, "x"))
    assert wind.sync_prices(cfg, st) == {"synced": 0, "skipped": "x"}


def test_sync_prices_writes_rows_and_price_rows_vol_ratio(tmp_path,
                                                         monkeypatch):
    cfg, st = _cfg(tmp_path)
    now = time.time()
    today = st.today_str(now)
    rows_in = [
        {"day": wind._shift_day(today, -2), "close": 10.0, "volume": 100.0},
        {"day": wind._shift_day(today, -1), "close": 11.0, "volume": 200.0},
        {"day": today, "close": 12.0, "volume": 900.0},
    ]
    monkeypatch.setattr(wind, "_price_source", lambda: ("twstock", None))
    monkeypatch.setattr(wind, "_fetch_symbol",
                        lambda sym, days=7: list(rows_in))
    res = wind.sync_prices(cfg, st, days=7)
    assert res["synced"] == 3 and res["errors"] == []
    assert len(st.wind_prices(symbol="2330")) == 3
    rows = wind.price_rows(st, "2330",
                           since_day=wind._shift_day(today, -7))
    assert rows[0]["day"] == today
    # 900 / (mean(100, 200) + 1) = 900 / 151 = 5.96
    assert rows[0]["vol_ratio"] == 5.96
    assert rows[1]["vol_ratio"] is None


def test_sent_posts_without_actions_table_is_empty(tmp_path):
    # No Store has ever been built on this database: the actions
    # table does not exist, and that honestly means "no sends yet".
    cfg, st = _cfg(tmp_path)
    assert st.sent_posts(0) == []
    assert st.sent_posts(time.time() - 30 * 86400) == []


def test_wind_impact_and_price_verbs_are_honest_when_off(live):
    from conftest import payload
    r = live("wind", "impact")
    assert r.rc == 0, r
    assert "沒有聲明的 [[wind.symbol]]" in r.out
    r = live("wind", "impact", json=True)
    assert r.rc == 0, r
    body = payload(r.json)
    assert body["symbols"] == [] and body["days"] == 30
    r = live("wind", "price")
    assert r.rc == 0, r
    assert "(wind_prices 是空的" in r.out
    r = live("wind", "price", json=True)
    assert r.rc == 0, r
    body = payload(r.json)
    assert body["rows"] == []


# --------------------------------------------------------------- v3 topics
# M10 (docs/wind/plan-v3.md): the discovery pass. Pure-function tests pin a
# fixed noon so "days back" lands on the calendar day it says, in TZ.
from datetime import datetime as _dt              # noqa: E402
from zoneinfo import ZoneInfo as _ZoneInfo        # noqa: E402

_TOPIC_NOW = _dt(2026, 1, 20, 12, 0,
                 tzinfo=_ZoneInfo(TZ)).timestamp()

_TOPIC_TOML = '''
[wind]
enabled = true
refresh_every_s = 0
lookback_days = 7
baseline_days = 28
min_events = 3
min_ratio = 2.0
topic_scan = true
topic_refresh_every_s = 0
topic_recent_days = 2
topic_baseline_days = 7
min_topic_events = 5
min_topic_ratio = 2.0
min_topic_authors = 3
topic_max_board = 12

[[wind.symbol]]
symbol = "2330"
aliases = ["台積電"]

[[wind.topic_map]]
keyword = "矽光子"
symbols = ["2330"]
'''


def _topic_cfg(**over):
    cfg = {"topic_scan": True, "topic_refresh_every_s": 21600.0,
           "topic_recent_days": 7, "topic_baseline_days": 28,
           "min_topic_events": 5, "min_topic_ratio": 2.0,
           "min_topic_authors": 3, "topic_max_board": 12,
           "topic_map": []}
    cfg.update(over)
    return cfg


def _trow(rid, author, text, back, kind="post", cid=1):
    ts = 0 if back is None else _TOPIC_NOW - back * 86400
    return {"id": rid, "kind": kind, "author_norm": author, "text": text,
            "ts": ts, "container_id": cid}


def test_topic_defaults_are_off_and_registered(tmp_path):
    cfg, _st = _cfg(tmp_path, "")
    assert cfg.wind["topic_scan"] is False
    assert cfg.wind["topic_refresh_every_s"] == 21600.0
    assert cfg.wind["topic_recent_days"] == 7
    assert cfg.wind["topic_baseline_days"] == 28
    assert cfg.wind["min_topic_events"] == 5
    assert cfg.wind["min_topic_ratio"] == 2.0
    assert cfg.wind["min_topic_authors"] == 3
    assert cfg.wind["topic_max_board"] == 12
    assert cfg.wind["topic_map"] == []
    assert cfg.wind["auto_watch"] is False
    assert cfg.wind["auto_watch_days"] == 14


def test_topic_map_config_shape_duplicate_and_comma_symbols(tmp_path):
    cfg, _st = _cfg(tmp_path, '[[wind.topic_map]]\nkeyword = "矽光子"\n'
                              'symbols = "2330, 2451"\n')
    assert cfg.wind["topic_map"] == [{"keyword": "矽光子",
                                      "symbols": ["2330", "2451"]}]
    with pytest.raises(cfg_mod.ConfigError):
        _cfg(tmp_path, '[[wind.topic_map]]\nkeyword = "矽光子"\n'
                       'symbols = ["2330"]\n'
                       '[[wind.topic_map]]\nkeyword = "矽光子"\n'
                       'symbols = ["2451"]\n')
    with pytest.raises(cfg_mod.ConfigError):
        _cfg(tmp_path, '[[wind.topic_map]]\nkeyword = ""\n'
                       'symbols = ["2330"]\n')


def test_parse_topic_map_folds_keyword_keeps_original():
    parsed = wind.parse_topic_map({"topic_map": [
        {"keyword": "CPO 矽光子", "symbols": ["2451"]},
        {"keyword": "TSMC", "symbols": "2330, 2451"},
    ]})
    assert parsed["cpo 矽光子"] == {"keyword": "CPO 矽光子",
                                    "symbols": ["2451"]}
    assert parsed["tsmc"] == {"keyword": "TSMC",
                              "symbols": ["2330", "2451"]}


def test_tokenize_mixed_segments_fullwidth_and_stopwords():
    toks = wind.tokenize("矽光子, cpo 2330 the and https 今天的是什麼")
    assert "矽光子" in toks and "矽光" in toks and "光子" in toks
    assert "cpo" in toks and "2330" in toks
    assert "the" not in toks and "and" not in toks and "https" not in toks
    assert "的是" not in toks and "今天" not in toks
    # fullwidth folds onto the ASCII twins before segmenting
    assert wind.tokenize("ＴＳＭＣ ２３３０") == {"tsmc", "2330"}


def test_tokenize_segment_length_boundaries():
    assert wind.tokenize("a ab abc 2330") == {"abc", "2330"}
    assert wind.tokenize("光 芯") == set()          # single CJK chars: nothing
    assert wind.tokenize("矽光") == {"矽光"}        # bigram only, no trigram
    assert wind.tokenize("") == set()
    assert wind.tokenize(None) == set()


def test_topic_heat_no_baseline_and_all_days_baseline_mean():
    cfgw = _topic_cfg()
    stats = {"authors_n": 4, "comments_n": 1, "containers_n": 2,
             "hot_containers": [1], "samples": [2, 1], "self_n": 0}
    r = wind.topic_heat("cpo", {"2026-01-20": 6, "2026-01-19": 6}, [],
                        stats, cfgw, {})
    assert r["no_baseline"] is True and r["rising"] is False
    assert r["baseline_mean"] is None and r["ratio"] is None
    assert r["baseline_days"] == 0 and r["recent_days"] == 2
    assert r["events_n"] == 12 and r["samples"] == [2, 1]
    # 7 days at 2 + 21 silent days: the mean is over ALL 28 days (0.5),
    # not over the 7 days the topic appeared on (2.0)
    r2 = wind.topic_heat("cpo", {"2026-01-20": 14}, [2] * 7 + [0] * 21,
                         stats, cfgw, {})
    assert r2["baseline_days"] == 28 and r2["baseline_mean"] == 0.5
    assert r2["ratio"] == 1.33                     # (14/7) / (0.5 + 1)
    assert r2["mapped"] is False and r2["symbols"] == []
    parsed_map = wind.parse_topic_map(
        {"topic_map": [{"keyword": "矽光子", "symbols": ["2451"]}]})
    r3 = wind.topic_heat("矽光子", {"2026-01-20": 1}, [0] * 28, stats,
                         cfgw, parsed_map)
    assert r3["mapped"] is True and r3["symbols"] == ["2451"]


def test_scan_topic_rows_one_day_coverage_is_not_a_candidate():
    rows = [_trow(i + 1, f"a{i}", "量子芯 討論", 0) for i in range(5)]
    res = wind.scan_topic_rows(rows, _topic_cfg(), set(), _TOPIC_NOW, TZ)
    assert res["scanned_rows"] == 5 and res["unknown_ts"] == 0
    assert res["tokenizer"] == "bigram"
    # 5 rows clear min_topic_events, but one single day cannot be a topic
    assert res["candidates"] == []


def test_scan_topic_rows_authors_gate():
    rows, rid = [], 1
    # 14 recent rows (ratio exactly 2.0 over a zero baseline) by ONE token
    # from only 2 authors: passes volume+ratio, fails the authors gate
    for i in range(14):
        rows.append(_trow(rid, ["a", "b"][i % 2], "矽光子 雜談", i % 2))
        rid += 1
    # the same shape by 3 authors: rising (and unmapped: no topic_map row)
    for i in range(14):
        rows.append(_trow(rid, ["a", "b", "c"][i % 3], "機器人 雜談", i % 2))
        rid += 1
    res = wind.scan_topic_rows(rows, _topic_cfg(), set(), _TOPIC_NOW, TZ)
    by_kw = {c["keyword"]: c for c in res["candidates"]}
    assert by_kw["矽光子"]["authors_n"] == 2
    assert by_kw["矽光子"]["ratio"] == 2.0
    assert by_kw["矽光子"]["rising"] is False
    assert by_kw["機器人"]["authors_n"] == 3
    assert by_kw["機器人"]["rising"] is True
    assert by_kw["機器人"]["mapped"] is False
    assert by_kw["機器人"]["symbols"] == []


def test_scan_topic_rows_self_rows_only_land_in_self_n():
    rows, rid = [], 1
    for i in range(14):
        kind = "comment" if i < 3 else "post"
        rows.append(_trow(rid, ["alice", "bob", "carol", "dave"][i % 4],
                          "矽光子 雜談", i % 2, kind=kind, cid=1))
        rid += 1
    self_ids = []
    for i in range(4):                      # recent self rows, own container
        rows.append(_trow(rid, "me", "這是矽光子 自家發言", i % 2, cid=99))
        self_ids.append(rid)
        rid += 1
    rows.append(_trow(rid, "me", "這是矽光子 自家發言", 10, cid=99))  # baseline
    cfgw = _topic_cfg(topic_map=[{"keyword": "矽光子",
                                  "symbols": ["2451"]}])
    res = wind.scan_topic_rows(rows, cfgw, {"me"}, _TOPIC_NOW, TZ)
    hit = next(c for c in res["candidates"] if c["keyword"] == "矽光子")
    assert hit["events_n"] == 14 and hit["self_n"] == 4
    assert hit["authors_n"] == 4 and hit["comments_n"] == 3
    assert hit["containers_n"] == 1 and hit["hot_containers"] == [1]
    assert not set(hit["samples"]) & set(self_ids)
    assert hit["rising"] is True
    assert hit["mapped"] is True and hit["symbols"] == ["2451"]


def _naive_topic_candidates(rows, wind_cfg, self_norms, now, tz):
    """The deliberately dumb O(tokens x rows) version of the spec, written
    straight from plan-v3 M10 item 4: per token, re-scan every row. The
    two-pass production count must land on exactly this candidate set with
    exactly these statistics (decision D1 rests on that equivalence)."""
    from collections import Counter
    from soc.core.util import norm_name
    today = day_str(now, tz)
    recent_n = int(wind_cfg.get("topic_recent_days", 7))
    base_n = int(wind_cfg.get("topic_baseline_days", 28))
    recent_list = [wind._shift_day(today, -b)
                   for b in range(recent_n - 1, -1, -1)]
    base_list = [wind._shift_day(today, -b)
                 for b in range(recent_n + base_n - 1, recent_n - 1, -1)]
    recent_set, base_set = set(recent_list), set(base_list)
    self_raw = {str(x) for x in (self_norms or ())}
    self_norms_set = {norm_name(x) for x in self_raw} - {""}

    def is_self(row):
        a = str(row.get("author_norm") or "")
        return a in self_raw or norm_name(a) in self_norms_set

    prepared, unknown = [], 0
    for row in rows:
        ts = float(row.get("ts") or 0)
        day = day_str(ts, tz) if ts > 0 else None
        if ts <= 0:
            unknown += 1
        prepared.append((row, ts, day, wind.tokenize(row.get("text") or ""),
                         is_self(row)))
    parsed_map = wind.parse_topic_map(wind_cfg)
    min_events = int(wind_cfg.get("min_topic_events", 5))
    out = {}
    all_tokens = set()
    for _row, _ts, day, toks, self_row in prepared:
        if day in recent_set | base_set and not self_row:
            all_tokens |= toks
    for tok in all_tokens:
        recent_rows = [p for p in prepared
                       if tok in p[3] and p[2] in recent_set and not p[4]]
        events_n = len(recent_rows)
        if events_n < min_events:
            continue
        by_day = {}
        for _row, _ts, day, _t, _s in recent_rows:
            by_day[day] = by_day.get(day, 0) + 1
        coverage = sum(1 for v in by_day.values() if v > 0)
        if coverage < 2:
            continue
        base_daily = [sum(1 for p in prepared
                          if tok in p[3] and p[2] == day and not p[4])
                      for day in base_list]
        authors = {str(p[0].get("author_norm") or "") or "?"
                   for p in recent_rows}
        containers = Counter(p[0].get("container_id") for p in recent_rows
                             if p[0].get("container_id"))
        ranked = sorted(containers.items(),
                        key=lambda kv: (-kv[1], wind._cid_key(kv[0])))
        samples, last_ts = [], -1.0
        for row, ts, _day, _t, _s in recent_rows:
            if len(samples) < 3 or ts > last_ts:
                pair = (float(ts), int(row.get("id") or 0))
                if pair[1] and pair not in samples:
                    samples.append(pair)
                    samples.sort(key=lambda p: -p[0])
                    samples = samples[:3]
                    last_ts = samples[0][0]
        self_n = sum(1 for p in prepared
                     if tok in p[3] and p[2] in recent_set and p[4])
        mean = sum(base_daily) / float(len(base_daily)) if base_daily else None
        raw_ratio = ((events_n / float(recent_n)) / (mean + 1.0)
                     if mean is not None else None)
        hit = parsed_map.get(wind.normalize_text(tok))
        out[tok] = {
            "keyword": tok, "events_n": events_n,
            "comments_n": sum(1 for p in recent_rows
                              if str(p[0].get("kind") or "")
                              not in ("post", "")),
            "authors_n": len(authors), "containers_n": len(containers),
            "self_n": self_n,
            "hot_containers": [cid for cid, _n in ranked[:2]],
            "samples": [i for _t, i in samples], "recent_days": coverage,
            "baseline_days": len(base_daily),
            "baseline_mean": round(mean, 2) if mean is not None else None,
            "ratio": round(raw_ratio, 2) if raw_ratio is not None else None,
            "rising": bool(base_daily and events_n >= min_events
                           and raw_ratio >= float(wind_cfg.get(
                               "min_topic_ratio", 2.0))
                           and len(authors) >= int(wind_cfg.get(
                               "min_topic_authors", 3))),
            "no_baseline": not base_daily,
            "symbols": list((hit or {}).get("symbols") or []),
            "mapped": hit is not None,
        }
    return out, unknown


def test_scan_topic_rows_two_pass_matches_naive_rescan():
    import random
    rng = random.Random(20260120)
    rows = []

    def add(author, text, back, kind="post", cid=1):
        rows.append({"id": len(rows) + 1, "kind": kind,
                     "author_norm": author, "text": text,
                     "ts": 0 if back is None else _TOPIC_NOW - back * 86400,
                     "container_id": cid})

    ascii_words = ["cpo", "tsmc", "2330", "ai"]
    for i in range(135):                    # baseline window (7..34 days back)
        topic = ("矽光子" if i % 11 == 0 else
                 rng.choice(["機器人", "半導體", "生技醫藥"]))
        add("me" if i % 17 == 0 else f"a{i % 13}",
            f"{topic} {rng.choice(ascii_words)} 雜談{i} the",
            rng.randint(7, 34),
            kind="comment" if i % 7 == 0 else "post", cid=(i % 3) + 1)
    for i in range(150):                    # recent window (0..6 days back)
        topic = ("矽光子" if i % 2 == 0 else
                 rng.choice(["機器人", "半導體", "生技醫藥"]))
        add("me" if i % 19 == 0 else f"b{i % 11}",
            f"{topic} {topic} {rng.choice(ascii_words)} 今天的討論{i} https",
            rng.randint(0, 6),
            kind="comment" if i % 5 == 0 else "post",
            cid=((i % 4) + 1 if i % 13 else None))
    for i in range(15):                     # no timestamp: counted, never dated
        add(f"z{i}", "矽光子 無戳記內容", None)
    assert len(rows) == 300
    cfgw = _topic_cfg(topic_map=[
        {"keyword": "矽光子", "symbols": ["2451"]},
        {"keyword": "cpo", "symbols": ["2451", "3363"]}])
    res = wind.scan_topic_rows(rows, cfgw, {"me"}, _TOPIC_NOW, TZ)
    naive, unknown = _naive_topic_candidates(rows, cfgw, {"me"},
                                              _TOPIC_NOW, TZ)
    assert res["scanned_rows"] == 300 and res["unknown_ts"] == unknown == 15
    assert res["tokenizer"] == wind.TOKENIZER_MODE == "bigram"
    got = {c["keyword"]: c for c in res["candidates"]}
    assert got, "synthetic corpus must actually produce candidates"
    assert "矽光子" in got and got["矽光子"]["rising"] is True
    assert set(got) == set(naive)
    fields = ["events_n", "comments_n", "authors_n", "containers_n",
              "self_n", "hot_containers", "samples", "recent_days",
              "baseline_days", "baseline_mean", "ratio", "rising",
              "no_baseline", "symbols", "mapped"]
    for kw, want in naive.items():
        have = got[kw]
        for f in fields:
            assert have[f] == want[f], f"{kw}.{f}: {have[f]} != {want[f]}"
    order = [c["keyword"] for c in res["candidates"]]
    want_order = [kw for kw, _v in sorted(
        naive.items(),
        key=lambda kv: (not kv[1]["rising"], -kv[1]["events_n"], kv[0]))]
    assert order == want_order


def test_topic_closed_loop_scan_answer_and_no_stack(tmp_path):
    cfg, st = _cfg(tmp_path, _TOPIC_TOML)
    local = _dt.fromtimestamp(time.time(), _ZoneInfo(TZ))
    scan_now = local.replace(hour=12, minute=0, second=0,
                             microsecond=0).timestamp()
    st.add_event(_ev("seed", "矽光子 雜談 seed", scan_now - 3 * 86400))
    authors = ["a1", "a2", "a3", "a4", "a1", "a2"]
    for i, author in enumerate(authors):    # 6 rows, 4 authors, 2 days
        back = 0 if i < 3 else 86400
        st.add_event(_ev(author, f"矽光子 討論{i}", scan_now - back - 30))
    out = wind.scan_if_due(cfg, st, now=scan_now)
    assert out["topic"]["order_id"], out
    assert "wind_topic" not in out          # nested, never a round top key
    oid = out["topic"]["order_id"]
    order = st.order(oid)
    assert order["kind"] == "wind_topic" and order["status"] == "open"
    payload = order["payload"]
    assert payload["window"] == {"recent_days": 2, "baseline_days": 7}
    assert payload["note"] == wind._TOPIC_ORDER_NOTE
    hit = next(t for t in payload["topics"] if t["keyword"] == "矽光子")
    assert hit["rising"] is True and hit["events_n"] == 6
    assert hit["authors_n"] == 4 and hit["recent_days"] == 2
    assert hit["mapped"] is True and hit["symbols"] == ["2330"]
    # tasks sees the ticket, rendered as a topic board
    plist = flow.tasks(st, cfg, kind="wind_topic")
    assert [p["order_id"] for p in plist] == [oid]
    assert plist[0]["answer_with"] == '--reason "話題與股票的對照判讀"'
    line = flow.order_line(plist[0])
    for frag in ("TOPIC", "升溫話題", "矽光子: 6 則/4 位作者", "倍",
                 "samples:", "trace", "symbols: 2330", "@PROG@ answer"):
        assert frag in line, frag
    # a second scan refreshes the SAME ticket, never stacks a second one
    out2 = wind.scan_if_due(cfg, st, now=scan_now)
    assert out2["topic"]["order_id"] == oid
    assert out2["topic"]["order_created"] is False
    assert len(st.orders(kind="wind_topic", status="open")) == 1
    # missing --reason: rc2, ticket stays open
    rc = flow.answer(st, cfg, None, oid)
    assert not rc.ok and rc.rc == 2
    assert st.order(oid)["status"] == "open"
    # a --text on this ticket: rc2, first version takes no statements along
    rc = flow.answer(st, cfg, None, oid, reason="對應 2330", text="矽光子發言")
    assert not rc.ok and rc.rc == 2 and "不附帶發言" in rc.msg
    assert "wind add" in rc.msg
    assert st.order(oid)["status"] == "open"
    # with --reason it closes as judgement only: no draft, no notification
    rc = flow.answer(st, cfg, None, oid, reason="判讀：矽光子對應 2330")
    assert rc.ok and rc.rc == 0
    done = st.order(oid)
    assert done["status"] == "done" and "對應 2330" in done["result"]
    assert st._all("SELECT * FROM drafts") == []
    assert st._all("SELECT * FROM notifications") == []


def test_open_wind_topic_refreshes_instead_of_stacking(tmp_path):
    cfg, st = _cfg(tmp_path)
    p1 = {"day": "2026-01-20",
          "topics": [{"keyword": "矽光子", "rising": True}]}
    oid1, created1 = flow.open_wind_topic(st, cfg, p1)
    p2 = {"day": "2026-01-20",
          "topics": [{"keyword": "機器人", "rising": True}]}
    oid2, created2 = flow.open_wind_topic(st, cfg, p2)
    assert created1 is True and created2 is False and oid1 == oid2
    assert len(st.orders(kind="wind_topic", status="open")) == 1
    assert st.order(oid1)["payload"]["topics"][0]["keyword"] == "機器人"


def test_topic_order_line_renders_hot_samples_and_symbols():
    p = {"order_kind": "wind_topic", "order_id": 9, "day": "2026-01-20",
         "window": {"recent_days": 7, "baseline_days": 28},
         "unknown_ts": 2,
         "topics": [{"keyword": "矽光子", "events_n": 14, "authors_n": 5,
                     "ratio": 2.62, "rising": True, "no_baseline": False,
                     "hot_containers": [7, 3], "samples": [11, 9],
                     "symbols": ["2451"], "mapped": True}]}
    line = flow.order_line(p)
    assert "TOPIC #9 升溫話題 1 個（近窗 7 日 vs 基線 28 日）" in line
    assert "矽光子: 14 則/5 位作者 2.62 倍" in line and "升溫" in line
    assert "熱區: c7 c3" in line
    assert "samples: e11 e9" in line and "trace" in line
    assert "symbols: 2451" in line
    assert "沒有時間戳記" in line
    assert '@PROG@ answer 9 --reason "話題與股票的對照判讀"' in line


def test_topic_scan_pacing_stamps_once_per_window(tmp_path):
    cfg, st = _cfg(tmp_path, _TOPIC_TOML)
    cfg.wind["topic_refresh_every_s"] = 21600.0
    now = time.time()
    first = wind.scan_topics_if_due(cfg, st, cfg.wind, now)
    assert first["scanned"] is True
    assert st.kv_get(wind.KV_TOPIC_SCAN_KEY) == str(now)
    second = wind.scan_topics_if_due(cfg, st, cfg.wind, now + 60)
    assert second["scanned"] is False and second["skipped"] == "not due"
    assert second["next_due_s"] > 0
    forced = wind.scan_topics_if_due(cfg, st, cfg.wind, now + 60, force=True)
    assert forced["scanned"] is True
    # the (cfg, st, now, wind_cfg) call order is tolerated too
    swapped = wind.scan_topics_if_due(cfg, st, now + 120, cfg.wind,
                                      force=True)
    assert swapped["scanned"] is True


def test_topic_scan_runs_even_when_symbol_scan_not_due(tmp_path):
    # Independent clocks (D6): the symbol pass pacing out must not starve
    # a due topic pass sharing the same scan_if_due call point.
    cfg, st = _cfg(tmp_path, _TOPIC_TOML)
    cfg.wind["refresh_every_s"] = 3600.0
    cfg.wind["topic_refresh_every_s"] = 0.0
    now = time.time()
    first = wind.scan_if_due(cfg, st, now=now)
    assert first["topic"]["scanned"] is True
    second = wind.scan_if_due(cfg, st, now=now + 60)
    assert second["skipped"] == "not due"
    assert second["topic"]["scanned"] is True


def test_topic_knob_off_leaves_no_key_no_stamp_no_side_effect(tmp_path):
    cfg, st = _cfg(tmp_path)                # topic_scan defaults to False
    assert cfg.wind["topic_scan"] is False
    out = wind.scan_if_due(cfg, st, now=time.time(), force=True)
    assert "topic" not in out
    assert st.kv_get(wind.KV_TOPIC_SCAN_KEY) == ""
    direct = wind.scan_topics_if_due(cfg, st, cfg.wind, time.time())
    assert direct == {"enabled": False, "scanned": False, "skipped": "off"}
    assert st.kv_get(wind.KV_TOPIC_SCAN_KEY) == ""
    assert st.orders(kind="wind_topic", status="open") == []


# ------------------------------------------------------- v3 overlay (M11)
# Temporary watch list (decision D12): one kv JSON list, lazy expiry, one
# effective_symbols entry point. Fixed instants keep expiry arithmetic
# honest instead of racing the wall clock.
def _stored_overlay(st):
    return json.loads(st.kv_get(wind.KV_OVERLAY_KEY) or "[]")


def test_overlay_add_effective_merge_and_idempotence(tmp_path):
    cfg, st = _cfg(tmp_path)                # declares 2330 only
    now = _TOPIC_NOW
    res = wind.overlay_add(st, "2451", 14, aliases=("創意電子",), now=now,
                           cfg=cfg)
    assert res["added"] is True and res["already"] is False
    assert res["symbol"] == "2451" and res["source"] == "manual"
    assert res["expires_at"] == now + 14 * 86400
    stored = _stored_overlay(st)
    assert len(stored) == 1 and stored[0]["symbol"] == "2451"
    assert stored[0]["aliases"] == ["創意電子"]
    # idempotent against the overlay itself, fullwidth twin included
    again = wind.overlay_add(st, "２４５１", 30, now=now, cfg=cfg)
    assert again["added"] is False and again["already"] is True
    assert again["already_in_overlay"] is True
    assert again["already_in_config"] is False
    assert len(_stored_overlay(st)) == 1
    # idempotent against the declared config list: no overlay row built
    conf = wind.overlay_add(st, "2330", 14, now=now, cfg=cfg)
    assert conf["added"] is False and conf["already"] is True
    assert conf["already_in_config"] is True
    assert len(_stored_overlay(st)) == 1
    # the single entry point merges without duplicating, matchers compiled
    eff = wind.effective_symbols(cfg, st, now=now)
    assert [r["symbol"] for r in eff] == ["2330", "2451"]
    per = wind.scan_events(
        [{"id": 1, "kind": "post", "author_norm": "a", "ts": now,
          "container_id": 1, "text": "創意電子 今天有討論"}], eff, TZ)
    assert per["2451"]["days"][day_str(now, TZ)]["events_n"] == 1


def test_overlay_expiry_is_lazy_and_prunes_the_stored_list(tmp_path):
    cfg, st = _cfg(tmp_path)
    now = _TOPIC_NOW
    wind.overlay_add(st, "2451", 14, now=now, cfg=cfg)
    rows = _stored_overlay(st)
    rows.append({"symbol": "2408", "aliases": [], "added_at": now - 90000,
                 "expires_at": now - 3600, "source": "manual"})
    st.kv_set(wind.KV_OVERLAY_KEY, json.dumps(rows, ensure_ascii=False))
    live_rows = wind.watch_overlay(st, now=now)
    assert [r["symbol"] for r in live_rows] == ["2451"]
    # the prune was written back, not just applied in memory
    assert [r["symbol"] for r in _stored_overlay(st)] == ["2451"]
    assert "2408" not in [r["symbol"] for r in
                          wind.effective_symbols(cfg, st, now=now)]
    # once expired, the same symbol can be added fresh (no zombie dedupe)
    later = now + 15 * 86400
    assert wind.watch_overlay(st, now=later) == []
    fresh = wind.overlay_add(st, "2451", 7, now=later, cfg=cfg)
    assert fresh["added"] is True
    assert fresh["expires_at"] == later + 7 * 86400


def test_overlay_bad_json_degrades_to_the_config_list(tmp_path):
    cfg, st = _cfg(tmp_path)
    st.kv_set(wind.KV_OVERLAY_KEY, "{這不是 JSON")
    assert wind.watch_overlay(st, now=_TOPIC_NOW) == []
    assert [r["symbol"] for r in
            wind.effective_symbols(cfg, st, now=_TOPIC_NOW)] == ["2330"]
    with pytest.raises(ValueError):
        wind.overlay_add(st, "2451", 0, now=_TOPIC_NOW, cfg=cfg)
    with pytest.raises(ValueError):
        wind.overlay_add(st, "2451", -3, now=_TOPIC_NOW, cfg=cfg)


def test_sync_prices_fetches_effective_symbols(tmp_path, monkeypatch):
    cfg, st = _cfg(tmp_path)
    now = time.time()
    wind.overlay_add(st, "2451", 14, now=now, cfg=cfg)
    fetched = []
    monkeypatch.setattr(wind, "_price_source", lambda: ("twstock", None))

    def _fake_fetch(sym, days=7):
        fetched.append(sym)
        return [{"day": day_str(now, TZ), "close": 1.0, "volume": 2.0}]

    monkeypatch.setattr(wind, "_fetch_symbol", _fake_fetch)
    res = wind.sync_prices(cfg, st, now=now)
    assert res["synced"] == 2 and res["errors"] == []
    assert sorted(fetched) == ["2330", "2451"]


def test_wind_add_watch_cli_closure_and_expiry(live):
    from conftest import payload as domain_payload
    r = live("wind", "watch", json=True)
    assert r.rc == 0 and domain_payload(r.json)["count"] == 0
    r = live("wind", "watch")
    assert "沒有臨時觀察" in r.out and "wind add <股票>" in r.out
    r = live("wind", "add", "2451", "--days", "14", "--alias", "創意電子",
             json=True)
    assert r.rc == 0, r
    body = domain_payload(r.json)
    assert body["added"] is True and body["already"] is False
    assert body["symbol"] == "2451" and body["source"] == "manual"
    assert body["expires_at"] is not None
    r = live("wind", "add", "2451", json=True)     # idempotent, honestly
    body = domain_payload(r.json)
    assert body["added"] is False and body["already"] is True
    assert body["already_in_overlay"] is True
    r = live("wind", "watch", json=True)
    body = domain_payload(r.json)
    assert body["count"] == 1
    row = body["rows"][0]
    assert row["symbol"] == "2451" and row["remaining_days"] == 14
    assert row["source"] == "manual" and row["aliases"] == ["創意電子"]
    r = live("wind", "watch")
    assert "剩餘天數" in r.out and "2451" in r.out
    # effective list: show header counts the overlay; impact sees it too
    r = live("wind", "show")
    assert "聲明 1 個符號" in r.out
    r = live("wind", "impact", json=True)
    assert [s["symbol"] for s in domain_payload(r.json)["symbols"]] == ["2451"]
    # --days 0 / negative: rc2, said plainly, nothing written
    for bad in ("0", "-2"):
        r = live("wind", "add", "2408", "--days", bad)
        assert r.rc == 2, r
        assert "--days" in (r.out + r.err)
    assert domain_payload(live("wind", "watch", json=True).json)["count"] == 1
    # expire the row in the store: the next read prunes and reports empty
    st = State(str(live.state / "facebook.db"))
    rows = json.loads(st.kv_get(wind.KV_OVERLAY_KEY))
    rows[0]["expires_at"] = time.time() - 1
    st.kv_set(wind.KV_OVERLAY_KEY, json.dumps(rows, ensure_ascii=False))
    r = live("wind", "show")
    assert "聲明 0 個符號" in r.out
    assert domain_payload(live("wind", "watch", json=True).json)["count"] == 0


# ------------------------------------------------------ v3 auto_watch
def _seed_rising_topic(st, scan_now, keyword):
    """One baseline row (3 days back, inside the topic baseline window)
    plus 6 recent rows over 2 days by 4 authors: rising under _TOPIC_TOML."""
    st.add_event(_ev("seed", f"{keyword} 雜談 seed", scan_now - 3 * 86400))
    ids = []
    for i, author in enumerate(["a1", "a2", "a3", "a4", "a1", "a2"]):
        back = 0 if i < 3 else 86400
        eid, _created = st.add_event(
            _ev(author, f"{keyword} 討論{i}", scan_now - back - 30))
        ids.append(eid)
    return ids


def test_auto_watch_adds_only_mapped_rising_symbols(tmp_path):
    toml = _TOPIC_TOML.replace('symbols = ["2330"]', 'symbols = ["2451"]')
    toml = toml.replace("topic_max_board = 12\n",
                        "topic_max_board = 12\nauto_watch = true\n"
                        "auto_watch_days = 14\n")
    cfg, st = _cfg(tmp_path, toml)
    assert cfg.wind["auto_watch"] is True
    local = _dt.fromtimestamp(time.time(), _ZoneInfo(TZ))
    scan_now = local.replace(hour=12, minute=0, second=0,
                             microsecond=0).timestamp()
    _seed_rising_topic(st, scan_now, "矽光子")       # mapped -> 2451
    _seed_rising_topic(st, scan_now, "機器人")       # rising, unmapped
    out = wind.scan_if_due(cfg, st, now=scan_now)
    topic = out["topic"]
    assert topic["order_id"]
    by_kw = {t["keyword"]: t for t in topic["topics"]}
    assert by_kw["矽光子"]["rising"] is True and by_kw["矽光子"]["mapped"]
    assert by_kw["機器人"]["rising"] is True
    assert by_kw["機器人"]["mapped"] is False
    aw = {e["symbol"]: e for e in topic["auto_watch"]}
    assert set(aw) == {"2451"}                       # unmapped never added
    assert aw["2451"]["added"] is True and aw["2451"]["already"] is False
    rows = wind.watch_overlay(st, now=scan_now)
    assert [r["symbol"] for r in rows] == ["2451"]
    assert rows[0]["source"] == "discovery"
    assert abs(rows[0]["expires_at"] - (scan_now + 14 * 86400)) < 2
    # a rescan the same day reports already instead of stacking a row
    out2 = wind.scan_if_due(cfg, st, now=scan_now)
    aw2 = {e["symbol"]: e for e in out2["topic"]["auto_watch"]}
    assert aw2["2451"]["added"] is False and aw2["2451"]["already"] is True
    assert len(wind.watch_overlay(st, now=scan_now)) == 1


def test_auto_watch_off_leaves_no_trace(tmp_path):
    toml = _TOPIC_TOML.replace('symbols = ["2330"]', 'symbols = ["2451"]')
    cfg, st = _cfg(tmp_path, toml)
    assert cfg.wind["auto_watch"] is False           # the shipped default
    local = _dt.fromtimestamp(time.time(), _ZoneInfo(TZ))
    scan_now = local.replace(hour=12, minute=0, second=0,
                             microsecond=0).timestamp()
    _seed_rising_topic(st, scan_now, "矽光子")
    out = wind.scan_if_due(cfg, st, now=scan_now)
    assert out["topic"]["order_id"]                  # the order still opens
    assert "auto_watch" not in out["topic"]
    assert st.kv_get(wind.KV_OVERLAY_KEY) == ""


# -------------------------------------------------------- v3 holdings
HOLDING_TOML = ('[[wind.holding]]\nsymbol = "2330"\nlabel = "核心持股"\n'
                'budget = 100000\n'
                '[[wind.holding]]\nsymbol = "2451"\n')


def test_holding_parsing_defaults_and_refusals(tmp_path):
    cfg, _st = _cfg(tmp_path, "")
    assert cfg.wind["holding"] == []
    cfg, _st = _cfg(tmp_path, HOLDING_TOML)
    assert cfg.wind["holding"] == [
        {"symbol": "2330", "label": "核心持股", "budget": 100000},
        {"symbol": "2451", "label": "", "budget": None}]
    with pytest.raises(cfg_mod.ConfigError):
        _cfg(tmp_path, '[[wind.holding]]\nsymbol = "2330"\n'
                       '[[wind.holding]]\nsymbol = "2330"\n')
    with pytest.raises(cfg_mod.ConfigError) as caught:
        _cfg(tmp_path, '[[wind.holding]]\nsymbol = "2330"\n'
                       'budget = "十萬"\n')
    assert "[wind]" in str(caught.value) and "budget" in str(caught.value)
    with pytest.raises(cfg_mod.ConfigError):
        _cfg(tmp_path, '[[wind.holding]]\nsymbol = "2330"\nlabel = 7\n')
    with pytest.raises(cfg_mod.ConfigError):
        _cfg(tmp_path, '[[wind.holding]]\nlabel = "沒代號"\n')


def test_knobs_coerce_refuses_the_three_wind_table_arrays(tmp_path):
    from soc.core import knobs
    cfg, _st = _cfg(tmp_path, HOLDING_TOML)
    entry = knobs.describe("wind", "holding")
    assert entry["type"] == knobs.LIST and entry["guarded"] is False
    assert entry["default"] == []
    assert "不參與任何計算" in entry["why"]
    entry = knobs.describe("wind", "judgment_research")
    assert entry["type"] == knobs.BOOL and entry["guarded"] is False
    assert entry["default"] is False
    assert cfg.wind["judgment_research"] is False
    for key in ("symbol", "holding", "topic_map"):
        with pytest.raises(ValueError) as caught:
            knobs.coerce(cfg, "wind", key, "2330")
        msg = str(caught.value)
        assert f"wind.{key} is an array of tables" in msg
        assert "config/config.toml" in msg


def test_wind_show_holding_and_topic_sections(tmp_path, capsys):
    from conftest import Facebook, payload as domain_payload
    cfg, st = _cfg(tmp_path, WIND_TOML + HOLDING_TOML)
    now = time.time()
    _seed_quiet_history(st, now)
    for author in ["a1", "a2", "a3", "a4"]:
        st.add_event(_ev(author, f"2330 討論 {author}", now - 20))
    out = wind.scan_if_due(cfg, st, now=now)
    assert out["rising"] == ["2330"]
    flow.open_wind_topic(st, cfg, {
        "day": st.today_str(now),
        "topics": [{"keyword": "矽光子", "events_n": 14, "comments_n": 3,
                    "authors_n": 5, "containers_n": 2, "ratio": 2.62,
                    "rising": True, "no_baseline": False,
                    "hot_containers": [7], "samples": [11, 9],
                    "symbols": ["2451"], "mapped": True}]})
    cli = Facebook(tmp_path / "showcli", capsys, cfg_text())
    cli.config = tmp_path / "config.toml"
    cli.state = tmp_path / "state"
    r = cli("wind", "show")
    assert r.rc == 0, r
    assert "部位（[[wind.holding]]" in r.out
    assert "核心持股（2330）: 4 則討論/4 位作者" in r.out
    assert "（升溫）" in r.out and "預算 100000" in r.out
    # 2451 is declared as a holding but watched by nobody yet
    assert "2451: 無觀測資料" in r.out and "wind add 2451" in r.out
    assert "話題（開着的 wind_topic 工作單" in r.out
    assert "矽光子" in r.out and "2451" in r.out
    r = cli("wind", "show", json=True)
    assert r.rc == 0, r
    body = domain_payload(r.json)
    held = {h["symbol"]: h for h in body["holding"]}
    assert held["2330"]["observed"] is True and held["2330"]["rising"] is True
    assert held["2330"]["events_n"] == 4 and held["2330"]["budget"] == 100000
    assert held["2451"]["observed"] is False
    assert held["2451"]["in_effective"] is False
    assert body["topics"][0]["keyword"] == "矽光子"
    assert body["topics"][0]["symbols"] == ["2451"]


def test_dashboard_wind_show_carries_topic_and_holding_sections():
    from pathlib import Path
    page = (Path(__file__).resolve().parents[1] / "soc" / "core"
            / "dashboard_page.html").read_text(encoding="utf-8")
    assert "function renderWindShow" in page
    assert "話題（wind_topic）" in page and "d.topics" in page
    assert "部位（[[wind.holding]]" in page and "d.holding" in page
    assert "無觀測資料" in page


# ---------------------------------------------------------- v3 digest
def test_digest_wind_section_on_off_and_empty_board(tmp_path):
    from soc.core import observe
    cfg, st = _cfg(tmp_path, WIND_TOML + HOLDING_TOML)
    text = observe.digest_text(cfg, st)
    assert "風向" not in text                        # enabled, but board empty
    flow.open_wind(st, cfg, {
        "day": st.today_str(),
        "symbols": [
            {"symbol": "2330", "events_n": 8, "authors_n": 4,
             "rising": True},
            {"symbol": "2408", "events_n": 6, "authors_n": 3,
             "rising": True},
            {"symbol": "2451", "events_n": 5, "authors_n": 3,
             "rising": True},
            {"symbol": "2331", "events_n": 1, "authors_n": 1,
             "rising": False}]})
    flow.open_wind_topic(st, cfg, {
        "day": st.today_str(),
        "topics": [
            {"keyword": kw, "rising": True}
            for kw in ("矽光子", "機器人", "半導體", "生技")]})
    st.add_draft(999, "一則待審的文字", "hold", ["first_seen_author"],
                 False, "pending")
    text = observe.digest_text(cfg, st)
    assert "風向（wind）:" in text
    assert "升溫符號: 2330、2408、2451（共 3 個）" in text
    assert "升溫話題: 4 個（矽光子、機器人、半導體）" in text
    assert "待審草稿: 1 筆" in text
    assert "部位升溫: 核心持股" in text
    for word in ("粉絲團", "社團", "貼文", "留言"):
        assert word not in text
    cfg.wind["enabled"] = False
    assert "風向" not in observe.digest_text(cfg, st)


# ------------------------------------------------- v3 judgment (D15)
def _rising_wind_setup(tmp_path):
    """A rising 2330 board at the fixed topic-scan noon; returns
    (cfg, st, now, sample event ids). Judgment questions name samples by
    e<id>, so the ids are the assertion surface."""
    cfg, st = _cfg(tmp_path)
    _seed_quiet_history(st, _TOPIC_NOW)
    ids = []
    for author in ["a1", "a2", "a3", "a4"]:
        eid, _created = st.add_event(
            _ev(author, f"2330 討論 {author}", _TOPIC_NOW - 20))
        ids.append(eid)
    return cfg, st, ids


def test_judgment_research_symbol_once_a_day_and_on_the_order_line(
        tmp_path, monkeypatch):
    cfg, st, ids = _rising_wind_setup(tmp_path)
    calls = []

    def fake_ask(cfg_, query, tag="", topic="", now=None):
        calls.append({"query": query, "tag": tag})
        return {"id": 901}

    monkeypatch.setattr(wind.research, "ask", fake_ask)
    monkeypatch.setattr(wind.research, "get",
                        lambda rid, path=None: None)
    cfg.wind["judgment_research"] = True
    out = wind.scan_if_due(cfg, st, now=_TOPIC_NOW)
    assert out["rising"] == ["2330"]
    assert out["judgment"] == {"judgment_ask": 901,
                               "order_id": out["order_id"]}
    assert len(calls) == 1 and calls[0]["tag"] == "wind"
    query = calls[0]["query"]
    assert "2330" in query and "真話題" in query and "同名誤入" in query
    assert "請給出證據" in query
    assert any(f"e{i}" in query for i in ids)
    oid = out["order_id"]
    today = st.today_str(_TOPIC_NOW)
    assert st.kv_get(f"wind_judge_{oid}_{today}") == "901"
    order = st.order(oid)
    assert order["status"] == "open"                 # nothing auto-closes
    assert order["payload"]["judgment_ask"] == 901
    line = flow.order_line(flow.tasks(st, cfg, kind="wind")[0])
    assert "研究 #901（觀點，不是工具結論）" in line
    # refresh the same day: still one question, id restored onto the board
    out2 = wind.scan_if_due(cfg, st, now=_TOPIC_NOW + 3700)
    assert len(calls) == 1
    assert out2["judgment"]["judgment_ask"] == 901
    assert st.order(oid)["payload"]["judgment_ask"] == 901
    assert len(st.orders(kind="wind", status="open")) == 1


def test_judgment_research_failure_records_error_and_retries_same_day(
        tmp_path, monkeypatch):
    cfg, st, _ids = _rising_wind_setup(tmp_path)
    state = {"fail": True, "calls": 0}

    def flaky_ask(cfg_, query, tag="", topic="", now=None):
        state["calls"] += 1
        if state["fail"]:
            raise RuntimeError("queue down")
        return {"id": 902}

    monkeypatch.setattr(wind.research, "ask", flaky_ask)
    monkeypatch.setattr(wind.research, "get",
                        lambda rid, path=None: None)
    cfg.wind["judgment_research"] = True
    out = wind.scan_if_due(cfg, st, now=_TOPIC_NOW)
    assert "queue down" in out["judgment"]["error"]
    oid = out["order_id"]
    today = st.today_str(_TOPIC_NOW)
    assert st.kv_get(f"wind_judge_{oid}_{today}") == ""   # no stamp on failure
    assert "judgment_ask" not in st.order(oid)["payload"]
    assert st.order(oid)["status"] == "open"
    state["fail"] = False
    out2 = wind.scan_if_due(cfg, st, now=_TOPIC_NOW + 3700)
    assert state["calls"] == 2                             # retried same day
    assert out2["judgment"]["judgment_ask"] == 902
    assert st.order(oid)["payload"]["judgment_ask"] == 902
    assert st.kv_get(f"wind_judge_{oid}_{today}") == "902"


def test_judgment_research_off_leaves_no_trace(tmp_path, monkeypatch):
    cfg, st, _ids = _rising_wind_setup(tmp_path)
    calls = []
    monkeypatch.setattr(
        wind.research, "ask",
        lambda *a, **kw: calls.append(a) or {"id": 903})
    out = wind.scan_if_due(cfg, st, now=_TOPIC_NOW)
    assert out["rising"] == ["2330"]
    assert calls == []
    assert "judgment" not in out
    assert "judgment_ask" not in st.order(out["order_id"])["payload"]
    assert st._all("SELECT key FROM kv WHERE key LIKE 'wind_judge%'") == []


def test_judgment_research_topic_question_and_no_sample_wording(
        tmp_path, monkeypatch):
    cfg, st = _cfg(tmp_path, _TOPIC_TOML)
    calls = []

    def fake_ask(cfg_, query, tag="", topic="", now=None):
        calls.append(query)
        return {"id": 904}

    monkeypatch.setattr(wind.research, "ask", fake_ask)
    monkeypatch.setattr(wind.research, "get",
                        lambda rid, path=None: None)
    cfg.wind["judgment_research"] = True
    local = _dt.fromtimestamp(time.time(), _ZoneInfo(TZ))
    scan_now = local.replace(hour=12, minute=0, second=0,
                             microsecond=0).timestamp()
    ids = _seed_rising_topic(st, scan_now, "矽光子")
    out = wind.scan_if_due(cfg, st, now=scan_now)
    assert out["topic"]["judgment"]["judgment_ask"] == 904
    assert len(calls) == 1
    assert "在討論什麼" in calls[0]
    assert "可能關聯到哪些股票" in calls[0]
    assert "證據與信心" in calls[0]
    assert any(f"e{i}" in calls[0] for i in ids)
    oid = out["topic"]["order_id"]
    assert st.order(oid)["payload"]["judgment_ask"] == 904
    line = flow.order_line(flow.tasks(st, cfg, kind="wind_topic")[0])
    assert "研究 #904（觀點，不是工具結論）" in line
    # no samples: the question still queues, saying 無樣本 out loud
    q = wind._topic_judgment_question([{"samples": []}])
    assert "無樣本" in q and "在討論什麼" in q
    q2 = wind._symbol_judgment_question({"symbol": "2330", "samples": []})
    assert "無樣本" in q2 and "2330" in q2


def test_judgment_answer_is_shown_as_viewpoint_excerpt(tmp_path, monkeypatch):
    from soc.core import knowledge, research as research_mod
    monkeypatch.setenv("SOC_RESEARCH", str(tmp_path / "shared-research.db"))
    cfg, st = _cfg(tmp_path)
    question = ("這些樣本的討論顯示的是 2330 的真話題，還是同名誤入的"
                "雜訊？請給出證據。")
    rid = research_mod.ask(cfg, question, tag="wind")["id"]
    row = research_mod.get(rid)
    claimed, why = research_mod.claim(cfg, now=time.time(), gap_s=0)
    assert claimed and claimed["id"] == rid, why
    research_mod.finish(rid, ok=True, results_n=1, now=time.time())
    summary = "研究證據摘要：" + "證據內容" * 80     # > 200 chars on purpose
    knowledge.add(st, title="研究結果", summary=summary, url="",
                  tag="wind", query=row["query"])
    flow.open_wind(st, cfg, {
        "day": st.today_str(),
        "symbols": [{"symbol": "2330", "events_n": 4, "rising": True}],
        "judgment_ask": rid})
    plist = flow.tasks(st, cfg, kind="wind")
    assert plist[0]["judgment_state"] == "done"
    line = flow.order_line(plist[0])
    assert f"研究 #{rid}（觀點，不是工具結論）：已答" in line
    assert summary[:199] in line and "…" in line       # first-200 excerpt
    # direct rendering of an already-enriched payload shows the same line
    p = {"order_kind": "wind", "order_id": 5, "day": "2026-01-20",
         "symbols": [], "judgment_ask": 42, "judgment_state": "pending"}
    assert "研究 #42（觀點，不是工具結論）：已排" in flow.order_line(p)
