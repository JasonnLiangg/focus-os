"""Checks for the rules in engine.py. Run: python3 test_engine.py"""
import tempfile
import time
from datetime import datetime

import engine as E


def ts(y, mo, d, h=0, mi=0):
    return datetime(y, mo, d, h, mi).timestamp()


def fresh():
    s = E.Store(tempfile.mkdtemp())
    return s.cfg, E.Usage.blank()


def test_sites():
    assert E.clean_site("https://www.YouTube.com/shorts/abc?x=1") == "youtube.com/shorts/abc"
    assert E.clean_site("reddit.com/") == "reddit.com"
    assert E.clean_site("not a site") == ""
    assert E.rule_matches("youtube.com", "m.youtube.com", "/watch")
    assert not E.rule_matches("youtube.com", "notyoutube.com", "/")
    assert E.rule_matches("youtube.com/shorts", "youtube.com", "/shorts/abc")
    assert not E.rule_matches("youtube.com/shorts", "youtube.com", "/shortsx")
    assert E.split_url("chrome://settings") == ("", "")


def test_session_levels():
    cfg, u = fresh()
    lid = cfg["lists"][0]["id"]
    now = ts(2026, 12, 21, 10)
    for level, want in (("normal", "ended"), ("timeout", "waiting"), ("deep", "locked")):
        cfg["session"] = {"id": "s", "list_ids": [lid], "level": level, "start": now, "end": now + 1500}
        b = E.active_blocks(cfg, u, now + 10)[0]
        assert E.request_end(cfg, b, now + 10) == want, level
    # timeout: still blocking during the wait, gone after it
    cfg["session"] = {"id": "s", "list_ids": [lid], "level": "timeout", "start": now, "end": now + 1500}
    E.request_end(cfg, E.active_blocks(cfg, u, now)[0], now)
    assert not E.settle(cfg, u, now + E.TIMEOUT_WAIT - 1) and E.active_blocks(cfg, u, now + 30)
    assert E.settle(cfg, u, now + E.TIMEOUT_WAIT + 1) and not E.active_blocks(cfg, u, now + E.TIMEOUT_WAIT + 1)
    # keep going cancels the wait
    cfg["session"] = {"id": "s", "list_ids": [lid], "level": "timeout", "start": now, "end": now + 1500}
    E.request_end(cfg, E.active_blocks(cfg, u, now)[0], now)
    E.keep_going(cfg, E.active_blocks(cfg, u, now)[0])
    assert not E.settle(cfg, u, now + 200) and E.active_blocks(cfg, u, now + 200)
    # runs out by itself and is recorded as completed
    assert E.settle(cfg, u, now + 1501) and cfg["session"] is None and cfg["history"][-1]["completed"]


def test_blocking_and_allow():
    cfg, u = fresh()
    social = cfg["lists"][0]
    social["sites"].append("facebook.com")
    social["apps"].append({"bundle": "com.hnc.Discord", "name": "Discord"})
    cfg["allow"] = ["adsmanager.facebook.com", "reddit.com/r/work"]
    now = time.time()
    cfg["session"] = {"id": "s", "list_ids": [social["id"]], "level": "normal", "start": now, "end": now + 600}
    apps, sites = E.blocked_now(cfg, E.active_blocks(cfg, u, now))
    assert "com.hnc.Discord" in apps
    assert E.site_block(cfg, sites, "https://www.facebook.com/feed")[0]
    assert E.site_block(cfg, sites, "https://adsmanager.facebook.com/x")[0] is None
    assert E.site_block(cfg, sites, "https://www.reddit.com/r/work/top")[0] is None
    assert E.site_block(cfg, sites, "https://old.reddit.com/r/funny")[0]
    assert E.site_block(cfg, sites, "https://docs.google.com/")[0] is None
    assert E.site_block(cfg, sites, "http://127.0.0.1:8797/blocked?d=reddit.com&u=https%3A%2F%2Freddit.com")[0] is None


def test_schedules():
    cfg, u = fresh()
    lid = cfg["lists"][0]["id"]
    cfg["schedules"] = [{"id": "w", "name": "Work", "list_ids": [lid], "level": "normal", "days": [0, 1, 2, 3, 4],
                         "start": "09:00", "end": "17:00", "enabled": True},
                        {"id": "n", "name": "Night", "list_ids": [lid], "level": "deep", "days": [4],
                         "start": "22:00", "end": "07:00", "enabled": True}]
    mon, fri, sat = (2026, 12, 21), (2026, 12, 25), (2026, 12, 26)     # Monday, Friday, Saturday
    ids = lambda t: [b["id"] for b in E.active_blocks(cfg, u, t)]
    assert ids(ts(*mon, 8, 59)) == [] and ids(ts(*mon, 9)) == ["w"] and ids(ts(*mon, 17)) == []
    assert ids(ts(*sat, 12)) == []
    assert ids(ts(*fri, 23)) == ["n"] and ids(ts(*sat, 6, 59)) == ["n"] and ids(ts(*sat, 7)) == []
    assert ids(ts(2026, 12, 27, 2)) == []                                # Saturday night isn't a Friday occurrence
    # skip today only skips today
    b = E.active_blocks(cfg, u, ts(*mon, 10))[0]
    assert E.request_end(cfg, b, ts(*mon, 10)) == "ended"
    assert ids(ts(*mon, 11)) == [] and ids(ts(2026, 12, 22, 11)) == ["w"]
    # deep schedule is locked, and locks its list
    b = E.active_blocks(cfg, u, ts(*fri, 23))[0]
    assert E.request_end(cfg, b, ts(*fri, 23)) == "locked"
    lock = E.locked(cfg, [b])
    assert lock["lists"] == [lid] and lock["schedules"] == ["n"]


def test_limits_and_pass():
    cfg, u = fresh()
    social = cfg["lists"][0]
    cfg["limits"] = [{"id": "l", "list_ids": [social["id"]], "level": "normal", "minutes": 30, "enabled": True}]
    now = ts(2026, 12, 21, 15)
    u["sites"] = {"instagram.com": 1000, "m.tiktok.com": 700, "docs.google.com": 9999}
    assert E.active_blocks(cfg, u, now) == []                            # 1700s < 1800s
    u["sites"]["reddit.com"] = 200
    b = E.active_blocks(cfg, u, now)[0]
    assert b["kind"] == "limit" and b["until"] == ts(2026, 12, 22)
    E.request_end(cfg, b, now)                                           # 15 more minutes
    assert E.active_blocks(cfg, u, now) == []
    u["sites"]["reddit.com"] = 200 + 15 * 60
    assert E.active_blocks(cfg, u, now)
    # emergency pass: once a week, ends everything
    cfg["session"] = {"id": "s", "list_ids": [social["id"]], "level": "deep", "start": now, "end": now + 3600}
    assert len(E.active_blocks(cfg, u, now)) == 2 and E.pass_left(cfg, now) == 1
    assert E.use_pass(cfg, u, now) and E.active_blocks(cfg, u, now) == []
    cfg["session"] = {"id": "s2", "list_ids": [social["id"]], "level": "deep", "start": now, "end": now + 3600}
    assert not E.use_pass(cfg, u, now) and E.active_blocks(cfg, u, now)
    assert E.pass_left(cfg, ts(2026, 12, 28, 9)) == 1                    # next Monday


def test_timer_block():
    session = {"kind": "session", "until": 100}
    early, late = {"kind": "schedule", "until": 200}, {"kind": "schedule", "until": 300}
    limit = {"kind": "limit", "until": 900}
    assert E.timer_block([limit, early, session, late]) is session      # the session first
    assert E.timer_block([early, limit, late]) is late                   # else the schedule that ends last
    assert E.timer_block([limit]) is None and E.timer_block([]) is None  # a daily limit has no timer


def test_deep_lock_edits():
    old = E.clean_list({"name": "a", "sites": ["x.com", "reddit.com"], "apps": [{"bundle": "b", "name": "B"}]})
    assert not E.loosens(old, E.clean_list({"sites": ["x.com", "reddit.com", "tiktok.com"], "apps": old["apps"]}))
    assert E.loosens(old, E.clean_list({"sites": ["x.com"], "apps": old["apps"]}))
    assert E.loosens(old, E.clean_list({"sites": old["sites"], "apps": []}))


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
