"""Batch ok/no (wind v3, M13) and the notify repairs (M14a).

The load-bearing contract here is the old one: a SINGLE `ok`/`no` keeps its
exact payload shape and exit code — 30+ checks and the skill files read that
shape, so the batch path (`nargs="+"`, two or more ids) must not leak into
it. Batch mode only loops the existing flow.approve/flow.reject, one draft
at a time; a per-draft rc 2 is that draft's failure, never a reason to stop
the loop.
"""

import json
import time
from types import SimpleNamespace

from soc.core import dialect, notify
from soc.core.state import State

GOOD1 = "週六見，記得帶水果"
GOOD2 = "天氣很好我們去河堤散步吧"
GOOD3 = "照片裡那棵榕樹很漂亮"
# Four hashtags: a pipeline blocker, so approve answers rc 2 for this text
# exactly as the platform-blocked drafts answer rc 2 in production.
BLOCKED = "週六見喔 #水果 #冰 #飲料 #甜點"


def _pending(f, text):
    """One held draft straight into the deployment's own state: the approve
    path under test is the CLI's, not the patrol that would have made it."""
    now = time.time()
    # the container must be one scope actually joined: enqueue refuses a
    # target outside the scope, which is a different failure than the ones
    # these checks are about
    key = f.db().execute(
        "SELECT key FROM containers ORDER BY id LIMIT 1").fetchone()[0]
    kind = "group_comment" if key.startswith("groups/") else "page_comment"
    cur = f.db().execute(
        "INSERT INTO drafts(event_id,text,gate,reasons,notify,status,author,"
        "url,created_at,updated_at,post_kind,post_key) "
        "VALUES(NULL,?,'hold','',0,'pending','','',?,?,?,?)",
        (text, now, now, kind, key))
    f.db().commit()
    return cur.lastrowid


def _draft(f, did):
    return next(d for d in f.drafts() if d["id"] == did)


# ------------------------------------------------------- single: unchanged

def test_single_ok_keeps_its_old_shape(live):
    did = _pending(live, GOOD1)
    r = live("ok", did, json=True)
    assert r.rc == 0, r
    assert set(r.json) == {"ok", "rc", "msg", "reason_code", "data"}, r.json
    assert r.json["ok"] is True and r.json["rc"] == 0
    assert set(r.json["data"]) == {"action_id", "text"}, r.json
    assert r.json["data"]["text"] == GOOD1
    assert _draft(live, did)["status"] == "queued"
    # human form: the one old line, no batch summary grammar leaking in
    did2 = _pending(live, GOOD2)
    h = live("ok", did2)
    assert h.rc == 0, h
    assert h.out.strip().startswith(f"draft {did2} approved -> action")
    assert "筆" not in h.out, h.out


def test_single_no_keeps_its_old_shape(live):
    did = _pending(live, GOOD3)
    r = live("no", did, "--reason", "寫得太含糊", json=True)
    assert r.rc == 0, r
    assert set(r.json) == {"ok", "rc", "msg", "reason_code", "data"}, r.json
    assert r.json["ok"] is True and r.json["rc"] == 0
    assert set(r.json["data"]) == {"reopened_order"}, r.json
    assert _draft(live, did)["status"] == "rejected"


def test_single_ok_blocked_still_answers_rc2_with_its_old_shape(live):
    did = _pending(live, BLOCKED)
    r = live("ok", did, json=True)
    assert r.rc == 2, r
    assert set(r.json) == {"ok", "rc", "msg", "reason_code", "data"}, r.json
    assert r.json["ok"] is False and r.json["rc"] == 2
    assert _draft(live, did)["status"] == "pending"


# ------------------------------------------------------------ batch: ok

def test_batch_ok_two_good_drafts_all_pass(live):
    a = _pending(live, GOOD1)
    b = _pending(live, GOOD2)
    r = live("ok", a, b, json=True)
    assert r.rc == 0, r
    assert set(r.json) == {"results", "count", "failed"}, r.json
    assert r.json["count"] == 2 and r.json["failed"] == 0
    assert [x["draft_id"] for x in r.json["results"]] == [a, b]
    assert all(x["ok"] and x["rc"] == 0 for x in r.json["results"])
    assert _draft(live, a)["status"] == "queued"
    assert _draft(live, b)["status"] == "queued"
    assert len(live.actions()) == 2
    # human form (approve is idempotent, so re-running it only re-reads):
    # one line per draft plus the summary line
    h = live("ok", a, b)
    assert h.rc == 0, h
    lines = [ln for ln in h.out.splitlines() if ln.strip()]
    assert len(lines) == 3, h.out
    assert lines[-1] == "批准 2 筆：0 筆未過", h.out


def test_batch_ok_continues_past_a_blocked_draft(live):
    blocked = _pending(live, BLOCKED)
    good = _pending(live, GOOD1)
    r = live("ok", blocked, good, json=True)
    assert r.rc == 2, r
    assert r.json["count"] == 2 and r.json["failed"] == 1, r.json
    first, second = r.json["results"]
    assert first["draft_id"] == blocked and first["ok"] is False
    assert first["rc"] == 2 and first["msg"]
    assert second["draft_id"] == good and second["ok"] is True
    assert second["rc"] == 0
    assert _draft(live, blocked)["status"] == "pending"
    assert _draft(live, good)["status"] == "queued", \
        "rc 2 is that draft's answer, not the batch's: the loop went on"
    h = live("ok", blocked, good)
    assert h.rc == 2, h
    assert h.out.strip().splitlines()[-1] == "批准 2 筆：1 筆未過", h.out


def test_batch_ok_refuses_edit_and_touches_nothing(live):
    a = _pending(live, GOOD1)
    b = _pending(live, GOOD2)
    r = live("ok", a, b, "--edit", "改好的字", json=True)
    assert r.rc == 2, r
    blob = json.dumps(r.json, ensure_ascii=False)
    assert "批次模式不支持 --edit" in blob, blob
    assert "逐筆改字請用單筆" in blob, blob
    assert "ok <id> --edit" in blob, blob
    assert _draft(live, a)["status"] == "pending"
    assert _draft(live, b)["status"] == "pending"
    assert live.actions() == [], "a refused batch must not half-approve"
    h = live("ok", a, b, "--edit", "改好的字")
    assert h.rc == 2, h
    assert "批次模式不支持 --edit" in h.out, h.out
    assert f"{dialect.prog()} ok <id> --edit" in h.out, h.out


def test_batch_ok_force_applies_to_every_draft(live):
    blocked = _pending(live, BLOCKED)
    good = _pending(live, GOOD2)
    r = live("ok", blocked, good, "--force", json=True)
    assert r.rc == 0, r
    assert r.json["count"] == 2 and r.json["failed"] == 0, r.json
    assert _draft(live, blocked)["status"] == "queued"
    assert _draft(live, good)["status"] == "queued"


def test_batch_ok_duplicate_id_is_safe(live):
    a = _pending(live, GOOD3)
    r = live("ok", a, a, json=True)
    assert r.rc == 0, r
    assert r.json["count"] == 2 and r.json["failed"] == 0, r.json
    assert [x["ok"] for x in r.json["results"]] == [True, True]
    assert len(live.actions()) == 1, "the second approval is the idempotent one"
    assert _draft(live, a)["status"] == "queued"


def test_batch_ok_under_the_core_voice_wraps_results_as_data(live):
    """The batch payload travels through the same `_show` as every verb: a
    wrapping voice puts it in `data` and the envelope's rc is the batch's rc,
    so a cross-platform caller never reads "ok" over a partial failure."""
    from soc.core import cli

    blocked = _pending(live, BLOCKED)
    good = _pending(live, GOOD1)
    r = live("ok", blocked, good, json=True, entry=cli.main_soc)
    assert r.rc == 2, r
    assert r.json["ok"] is False and r.json["rc"] == 2, r.json
    data = r.json["data"]
    assert data["count"] == 2 and data["failed"] == 1, data
    assert [x["ok"] for x in data["results"]] == [False, True]
    assert _draft(live, good)["status"] == "queued"


# ------------------------------------------------------------ batch: no

def test_batch_no_shares_one_reason(live):
    a = _pending(live, GOOD1)
    b = _pending(live, GOOD3)
    r = live("no", a, b, "--reason", "兩段都太含糊", json=True)
    assert r.rc == 0, r
    assert set(r.json) == {"results", "count", "failed"}, r.json
    assert r.json["count"] == 2 and r.json["failed"] == 0
    assert all(x["ok"] and x["rc"] == 0 for x in r.json["results"])
    for did in (a, b):
        row = _draft(live, did)
        assert row["status"] == "rejected"
        assert "兩段都太含糊" in (row["note"] or ""), row
    h = live("no", a, b, "--reason", "兩段都太含糊")
    assert h.out.strip().splitlines()[-1] == "拒絕 2 筆：0 筆未過", h.out


# --------------------------------------------------------------- notify

class _Recorder:
    """A notifier that keeps what it was handed and delivers nothing, so the
    rows stay pending and the stored text can be re-read afterwards."""

    channel = "recorder"

    def __init__(self):
        self.texts = []

    def send(self, text):
        self.texts.append(text)
        return ""


def _notify_cfg():
    return SimpleNamespace(
        notify={"provider": "json", "max_per_min": 99, "merge_after": 4},
        identity="tester", paths=None, limits=None, tz="Asia/Taipei",
        provider_opts=lambda name: {}, secrets=lambda name: {})


def _state(tmp_path):
    return State(str(tmp_path / "s.db"), tz="Asia/Taipei", platform="facebook")


def test_notify_direct_delivery_expands_the_prog_placeholders(tmp_path):
    st = _state(tmp_path)
    original = 'Draft #12 waits for approval: 需要你決定 — @PROG@ ok 12 / %PROG% no 12 --reason "x"'
    notify.queue(st, "pending", original)
    rec = _Recorder()
    notify.emit(_notify_cfg(), st, notifier=rec, force=True)
    assert len(rec.texts) == 1
    sent = rec.texts[0]
    prog = dialect.prog()
    assert "@PROG@" not in sent and "%PROG%" not in sent, sent
    assert f"{prog} ok 12" in sent, sent
    assert f"{prog} no 12" in sent, sent
    # expansion happens at send time only: the stored row is untouched
    assert notify.pending(st)[0]["text"] == original
    st.close()


def test_notify_merged_excerpt_keeps_the_instruction_tail(tmp_path):
    st = _state(tmp_path)
    tail = " — @PROG@ ok 12 / @PROG@ no 12"
    long_anchored = "這是一則很長的等待通知，草稿內容需要你逐字看過再決定要不要放行謝謝" * 4 + tail
    long_plain = "沒有指令的長通知內容" * 20
    notify.queue(st, "pending", long_anchored)
    notify.queue(st, "pending", long_plain)
    notify.queue(st, "pending", "短通知三")
    notify.queue(st, "pending", "短通知四")
    rec = _Recorder()
    notify.emit(_notify_cfg(), st, notifier=rec, force=True)
    assert len(rec.texts) == 1
    sent = rec.texts[0]
    assert "things need attention (merged" in sent, sent
    prog = dialect.prog()
    assert f"— {prog} ok 12 / {prog} no 12" in sent, sent
    assert "這是一則很長的等待通知" in sent, "the head is kept, not replaced"
    assert long_anchored not in sent and "…" in sent
    # no anchor: the old head-only cut stands
    assert notify.trunc(long_plain, 120) in sent, sent
    assert long_plain not in sent
    st.close()


def test_merged_excerpt_shrinks_the_head_for_a_long_tail():
    tail = ' — @PROG@ ok 123456789 / @PROG@ no 123456789 --reason "一段比較長的理由"'
    excerpt = notify._merged_excerpt("頭" * 100 + tail, 120)
    assert excerpt.endswith(tail), excerpt
    assert len(excerpt) <= 120, excerpt
    assert notify._merged_excerpt("x" * 200, 120) == "x" * 119 + "…"
    assert notify._merged_excerpt("short", 120) == "short"
