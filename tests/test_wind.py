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
