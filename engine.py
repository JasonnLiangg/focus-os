"""Focus OS: the rules. What is saved, and what is blocked right now.

No Mac-specific code in here, so it can be tested on its own (test_engine.py).
Times are local wall-clock; `now` is always passed in so tests can pick the moment.
"""
import json
import os
import re
import threading
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse

LEVELS = ("normal", "timeout", "deep")
TIMEOUT_WAIT = 60          # seconds a "timeout" block makes you wait before it ends
LIMIT_EXTRA_MIN = 15       # minutes added when a daily limit is extended
PASS_PER_WEEK = 1

DEFAULT_LISTS = [
    {"name": "Social media", "sites": ["instagram.com", "tiktok.com", "x.com", "twitter.com", "reddit.com",
                                       "snapchat.com", "threads.com", "threads.net"], "apps": []},
    {"name": "Video", "sites": ["youtube.com", "netflix.com", "twitch.tv", "disneyplus.com", "primevideo.com"],
     "apps": []},
    {"name": "News", "sites": ["cnn.com", "bbc.com", "nytimes.com", "theguardian.com", "news.google.com",
                               "news.ycombinator.com"], "apps": []},
]


def new_id():
    return uuid.uuid4().hex[:8]


def day_key(ts):
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d")


def week_key(ts):
    y, w, _ = datetime.fromtimestamp(ts).isocalendar()
    return f"{y}-W{w:02d}"


def midnight_after(ts):
    d = datetime.fromtimestamp(ts).replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    return d.timestamp()


# ---------- sites ----------

def clean_site(text):
    """'https://www.YouTube.com/shorts/abc?x=1' -> 'youtube.com/shorts/abc'. '' if it isn't a site."""
    s = (text or "").strip().lower()
    if not s:
        return ""
    if "://" not in s:
        s = "http://" + s
    try:
        u = urlparse(s)
    except ValueError:
        return ""
    host = (u.hostname or "").strip(".")
    if host.startswith("www."):
        host = host[4:]
    if not re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+", host):
        return ""
    path = u.path.rstrip("/")
    return host + path


def split_url(url):
    """-> (host without www, path) or ('', '') for pages that aren't websites."""
    try:
        u = urlparse(url or "")
    except ValueError:
        return "", ""
    if u.scheme not in ("http", "https"):
        return "", ""
    host = (u.hostname or "").lower().strip(".")
    if host.startswith("www."):
        host = host[4:]
    return host, u.path or "/"


def rule_matches(rule, host, path):
    """rule is 'youtube.com' or 'youtube.com/shorts'. Subdomains count: m.youtube.com matches youtube.com."""
    rhost, _, rpath = rule.partition("/")
    if not (host == rhost or host.endswith("." + rhost)):
        return False
    if not rpath:
        return True
    rpath = "/" + rpath
    return path == rpath or path.startswith(rpath + "/")


def any_match(rules, host, path):
    for r in rules:
        if rule_matches(r, host, path):
            return r
    return None


# ---------- saved settings ----------

class Store:
    """settings.json, read once and written on every change (atomic). One lock guards it."""

    def __init__(self, folder):
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.path = self.folder / "settings.json"
        self.lock = threading.RLock()
        try:
            self.cfg = json.loads(self.path.read_text())
        except (OSError, ValueError):
            self.cfg = {}
        c = self.cfg
        if "lists" not in c:
            c["lists"] = [dict(l, id=new_id()) for l in DEFAULT_LISTS]
        c.setdefault("allow", [])
        c.setdefault("session", None)
        c.setdefault("schedules", [])
        c.setdefault("limits", [])
        c.setdefault("passes", [])
        c.setdefault("history", [])
        c.setdefault("theme", "amber")
        c.setdefault("menubar", True)
        self.save()

    def save(self):
        with self.lock:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.cfg, indent=1))
            os.replace(tmp, self.path)


class Usage:
    """One file per day: seconds per app and per site, focus seconds, blocks stopped."""

    def __init__(self, folder):
        self.folder = Path(folder) / "usage"
        self.folder.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.day = None
        self.data = None
        self.dirty = False

    @staticmethod
    def blank():
        return {"apps": {}, "sites": {}, "focus": 0, "stopped": 0}

    def read(self, day):
        try:
            d = json.loads((self.folder / f"{day}.json").read_text())
        except (OSError, ValueError):
            d = {}
        for k, v in self.blank().items():
            d.setdefault(k, v)
        return d

    def today(self, now):
        with self.lock:
            day = day_key(now)
            if day != self.day:
                self.flush()
                self.day, self.data = day, self.read(day)
            return self.data

    def add_app(self, now, bundle, name, secs):
        with self.lock:
            a = self.today(now)["apps"].setdefault(bundle, {"name": name, "secs": 0})
            a["name"] = name
            a["secs"] += secs
            self.dirty = True

    def add_site(self, now, host, secs):
        with self.lock:
            s = self.today(now)["sites"]
            s[host] = s.get(host, 0) + secs
            self.dirty = True

    def add(self, now, key, n):
        with self.lock:
            d = self.today(now)
            d[key] = d.get(key, 0) + n
            self.dirty = True

    def flush(self):
        with self.lock:
            if self.dirty and self.day:
                tmp = self.folder / f"{self.day}.tmp"
                tmp.write_text(json.dumps(self.data))
                os.replace(tmp, self.folder / f"{self.day}.json")
                self.dirty = False

    def week(self, now):
        """Last 7 days, oldest first: [{day, screen, focus, stopped}]"""
        out = []
        with self.lock:
            self.today(now)
            for back in range(6, -1, -1):
                day = day_key(now - back * 86400)
                d = self.data if day == self.day else self.read(day)
                out.append({"day": day, "screen": round(sum(a["secs"] for a in d["apps"].values())),
                            "focus": round(d["focus"]), "stopped": d["stopped"]})
        return out


# ---------- what is blocked right now ----------

def list_usage(lst, usage, browsers=()):
    """Seconds spent today on a list's apps and sites. A browser's time is counted through its sites."""
    secs = 0
    for app in lst.get("apps", []):
        secs += usage["apps"].get(app["bundle"], {}).get("secs", 0)
    rules = lst.get("sites", [])
    if rules:
        for host, s in usage["sites"].items():
            if any_match([r.partition("/")[0] for r in rules], host, "/"):
                secs += s
    return secs


def limit_used(cfg, limit, usage):
    lists = {l["id"]: l for l in cfg["lists"]}
    return sum(list_usage(lists[i], usage) for i in limit["list_ids"] if i in lists)


def schedule_window(sch, now):
    """The occurrence of this schedule that covers `now`: (date key, start ts, end ts) or None."""
    try:
        sh, sm = [int(x) for x in sch["start"].split(":")]
        eh, em = [int(x) for x in sch["end"].split(":")]
    except (ValueError, KeyError):
        return None
    today = datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0)
    for back in (0, 1):                       # yesterday's occurrence can run past midnight
        d = today - timedelta(days=back)
        if d.weekday() not in sch.get("days", []):
            continue
        start = d.replace(hour=sh, minute=sm)
        end = d.replace(hour=eh, minute=em)
        if end <= start:
            end += timedelta(days=1)
        if start.timestamp() <= now < end.timestamp():
            return d.strftime("%Y-%m-%d"), start.timestamp(), end.timestamp()
    return None


def active_blocks(cfg, usage, now):
    """Everything blocking right now. Each: kind, id, name, list_ids, level, since, until, ending_at."""
    out = []
    s = cfg.get("session")
    if s and s["start"] <= now < s["end"]:
        out.append({"kind": "session", "id": s["id"], "name": "Focus session", "list_ids": s["list_ids"],
                    "level": s["level"], "since": s["start"], "until": s["end"],
                    "ending_at": s.get("ending_at")})
    for sch in cfg["schedules"]:
        if not sch.get("enabled", True):
            continue
        w = schedule_window(sch, now)
        if not w or w[0] in sch.get("skips", []):
            continue
        out.append({"kind": "schedule", "id": sch["id"], "name": sch.get("name") or "Schedule",
                    "list_ids": sch["list_ids"], "level": sch["level"], "since": w[1], "until": w[2],
                    "ending_at": sch.get("ending", {}).get(w[0]), "date": w[0]})
    today = day_key(now)
    for lim in cfg["limits"]:
        if not lim.get("enabled", True) or today in lim.get("off", []):
            continue
        allowed = (lim["minutes"] + lim.get("extra", {}).get(today, 0)) * 60
        if limit_used(cfg, lim, usage) >= allowed:
            out.append({"kind": "limit", "id": lim["id"], "name": "Daily limit", "list_ids": lim["list_ids"],
                        "level": lim["level"], "since": now, "until": midnight_after(now),
                        "ending_at": lim.get("ending", {}).get(today), "date": today})
    return out


def timer_block(blocks):
    """The block the menu bar timer counts down: the focus session, else the schedule that ends last.
    A daily limit has no timer (it runs to midnight)."""
    for b in blocks:
        if b["kind"] == "session":
            return b
    schedules = [b for b in blocks if b["kind"] == "schedule"]
    return max(schedules, key=lambda b: b["until"]) if schedules else None


def blocked_now(cfg, blocks):
    """-> ({bundle id: block}, [(site rule, block)]) for the blocks in force. The longest block wins a tie."""
    lists = {l["id"]: l for l in cfg["lists"]}
    apps, sites = {}, {}
    for b in sorted(blocks, key=lambda b: b["until"]):
        for lid in b["list_ids"]:
            lst = lists.get(lid)
            if not lst:
                continue
            for a in lst.get("apps", []):
                apps[a["bundle"]] = b
            for r in lst.get("sites", []):
                sites[r] = b
    return apps, list(sites.items())


def site_block(cfg, site_rules, url):
    """The block that stops this URL, or None. 'Always allowed' beats every list."""
    host, path = split_url(url)
    if not host:
        return None, ""
    if any_match(cfg.get("allow", []), host, path):
        return None, host
    for rule, block in site_rules:
        if rule_matches(rule, host, path):
            return block, host
    return None, host


# ---------- ending blocks ----------

def _finish(cfg, block, now):
    """Take a block out of force (used by a normal end, a finished timeout wait, and the emergency pass)."""
    if block["kind"] == "session":
        s = cfg.get("session")
        if s and s["id"] == block["id"]:
            cfg["history"].append({"start": s["start"], "planned": s["end"], "end": now, "level": s["level"],
                                   "completed": now >= s["end"]})
            cfg["history"] = cfg["history"][-500:]
            cfg["session"] = None
    elif block["kind"] == "schedule":
        for sch in cfg["schedules"]:
            if sch["id"] == block["id"]:
                sch["skips"] = (sch.get("skips", []) + [block["date"]])[-14:]
                sch.get("ending", {}).pop(block["date"], None)
    elif block["kind"] == "limit":
        for lim in cfg["limits"]:
            if lim["id"] == block["id"]:
                extra = lim.setdefault("extra", {})
                extra[block["date"]] = extra.get(block["date"], 0) + LIMIT_EXTRA_MIN
                for k in [k for k in extra if k != block["date"]]:
                    del extra[k]
                lim.get("ending", {}).pop(block["date"], None)


def _set_ending(cfg, block, value):
    if block["kind"] == "session":
        if cfg.get("session"):
            if value:
                cfg["session"]["ending_at"] = value
            else:
                cfg["session"].pop("ending_at", None)
        return
    items = cfg["schedules"] if block["kind"] == "schedule" else cfg["limits"]
    for it in items:
        if it["id"] == block["id"]:
            ending = it.setdefault("ending", {})
            if value:
                ending.clear()
                ending[block["date"]] = value
            else:
                ending.pop(block["date"], None)


def request_end(cfg, block, now):
    """-> 'ended' | 'waiting' | 'locked'"""
    if block["level"] == "deep":
        return "locked"
    if block["level"] == "timeout":
        if not block.get("ending_at"):
            _set_ending(cfg, block, now + TIMEOUT_WAIT)
        return "waiting"
    _finish(cfg, block, now)
    return "ended"


def keep_going(cfg, block):
    _set_ending(cfg, block, None)


def settle(cfg, usage, now):
    """Housekeeping each tick: close a session that ran out, finish timeout waits that are over. True if changed."""
    changed = False
    s = cfg.get("session")
    if s and now >= s["end"]:
        _finish(cfg, {"kind": "session", "id": s["id"]}, now)
        changed = True
    for b in active_blocks(cfg, usage, now):
        if b.get("ending_at") and now >= b["ending_at"]:
            _finish(cfg, b, now)
            changed = True
    return changed


def pass_left(cfg, now):
    wk = week_key(now)
    return max(0, PASS_PER_WEEK - sum(1 for p in cfg["passes"] if p == wk))


def use_pass(cfg, usage, now):
    """Emergency pass: ends everything in force now. Daily limits stay off for the rest of today."""
    if not pass_left(cfg, now):
        return False
    blocks = active_blocks(cfg, usage, now)
    if not blocks:
        return False
    for b in blocks:
        if b["kind"] == "limit":
            for lim in cfg["limits"]:
                if lim["id"] == b["id"]:
                    lim["off"] = [b["date"]]
        else:
            _finish(cfg, b, now)
    cfg["passes"] = (cfg["passes"] + [week_key(now)])[-20:]
    return True


# ---------- what a Deep Focus block stops you changing ----------

def locked(cfg, blocks):
    """While a Deep Focus block is in force: its lists can only grow, and it can't be edited."""
    deep = [b for b in blocks if b["level"] == "deep"]
    return {"lists": sorted({i for b in deep for i in b["list_ids"]}),
            "schedules": [b["id"] for b in deep if b["kind"] == "schedule"],
            "limits": [b["id"] for b in deep if b["kind"] == "limit"],
            "any": bool(deep)}


def clean_list(data):
    sites = []
    for s in data.get("sites", []):
        c = clean_site(s)
        if c and c not in sites:
            sites.append(c)
    apps, seen = [], set()
    for a in data.get("apps", []):
        b = str(a.get("bundle", "")).strip()
        if b and b not in seen:
            seen.add(b)
            apps.append({"bundle": b, "name": str(a.get("name", b))[:80], "path": str(a.get("path", ""))})
    return {"name": (str(data.get("name", "")).strip() or "Untitled list")[:60], "sites": sites, "apps": apps}


def loosens(old, new):
    """True if `new` drops anything `old` blocked."""
    return bool(set(old["sites"]) - set(new["sites"]) or
                {a["bundle"] for a in old["apps"]} - {a["bundle"] for a in new["apps"]})
