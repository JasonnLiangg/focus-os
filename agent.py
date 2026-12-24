"""Focus OS: the background part. Always running (macOS starts it at login and restarts it if it stops).

Once a second it looks at which app is in front and which page each browser window shows, counts
screen time, and while a block is in force hides blocked apps and sends blocked pages to the block screen.
It also serves the app window (app.html) and the block screen (blocked.html) on 127.0.0.1.

Env for testing: FOCUS_OS_DATA (data folder), FOCUS_OS_PORT, FOCUS_OS_DRY=1 (serve only: no
blocking, no tracking, no questions to the browsers).
"""
import hashlib
import json
import os
import plistlib
import re
import secrets
import signal
import subprocess
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

import engine

HERE = Path(__file__).parent
DATA = Path(os.environ.get("FOCUS_OS_DATA", Path.home() / ".local/share/focus-os"))
PORT = int(os.environ.get("FOCUS_OS_PORT", 8797))
DRY = bool(os.environ.get("FOCUS_OS_DRY"))
URL = f"http://127.0.0.1:{PORT}"
TOKEN_FILE = DATA / "token"
IDLE_AFTER = 300            # no keyboard or mouse for this long: stop counting screen time
TRACK_EVERY = 3             # seconds between page checks when nothing is blocked
FULL_EVERY = 2.0            # while blocking: seconds between looks at every browser window (the front
                            # window of the front browser is looked at on every tick)

# Browsers that can be asked which page is showing. kind = the wording their AppleScript uses.
BROWSERS = {
    "com.google.Chrome": ("Google Chrome", "chrome"),
    "com.apple.Safari": ("Safari", "safari"),
    "com.brave.Browser": ("Brave", "chrome"),
    "com.microsoft.edgemac": ("Microsoft Edge", "chrome"),
    "company.thebrowser.Browser": ("Arc", "chrome"),
}
NEVER_BLOCK = {"com.apple.finder", "com.apple.loginwindow", "com.apple.systempreferences", "com.apple.dock"}
APP_FOLDERS = ["/Applications", "/System/Applications", str(Path.home() / "Applications")]

store = engine.Store(DATA)
usage = engine.Usage(DATA)
perms = {}                  # browser bundle id -> "ok" | "denied"
TOKEN = ""


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


# ---------- the Mac ----------

def front_app():
    from AppKit import NSWorkspace
    app = NSWorkspace.sharedWorkspace().frontmostApplication()
    if not app:
        return None
    return {"bundle": app.bundleIdentifier() or "", "name": app.localizedName() or "", "ref": app}


def idle_seconds():
    import Quartz
    return Quartz.CGEventSourceSecondsSinceLastEventType(
        Quartz.kCGEventSourceStateCombinedSessionState, Quartz.kCGAnyInputEventType)


def pump(seconds):
    """Wait, letting macOS deliver app-switch news (without this the front app reads stale)."""
    from Foundation import NSDate, NSDefaultRunLoopMode, NSRunLoop
    end = time.time() + seconds
    while True:
        left = end - time.time()
        if left <= 0:
            return
        NSRunLoop.currentRunLoop().runMode_beforeDate_(NSDefaultRunLoopMode, NSDate.dateWithTimeIntervalSinceNow_(left))
        if end - time.time() > 0.05:
            time.sleep(0.05)


def as_text(s):
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


_scripts = {}               # source -> compiled script, for the few scripts that run over and over


def run_script(source, keep=False):
    """-> (text result, error number or 0). keep=True compiles the script once and reuses it."""
    from Foundation import NSAppleScript
    script = _scripts.get(source) if keep else None
    if script is None:
        script = NSAppleScript.alloc().initWithSource_(source)
        if keep:
            _scripts[source] = script
    result, err = script.executeAndReturnError_(None)
    if err:
        return "", int(err.get("NSAppleScriptErrorNumber", -1))
    return (result.stringValue() or "") if result else "", 0


def _pages_by_name(bundle, front_only=False):
    """The usual case, one copy running: one compiled script, the cheapest way to ask. [(window id, url)] of the tab showing in each window, front window first. None if we may not ask."""
    kind = BROWSERS[bundle][1]
    tab = "active tab" if kind == "chrome" else "current tab"
    which = "{front window}" if front_only else "windows"
    # "tab" means a browser tab inside the tell block, so the separator is made outside it
    src = f'''set sep to (character id 9)
with timeout of 3 seconds
tell application id "{bundle}"
set out to ""
repeat with w in {which}
try
set out to out & (id of w as text) & sep & (URL of {tab} of w) & linefeed
end try
end repeat
return out
end tell
end timeout'''
    text, err = run_script(src, keep=True)
    if err in (-1743, -10004):          # the user said no in the permission box (or hasn't answered)
        perms[bundle] = "denied"
        return None
    if err:
        if err != perms.get("err:" + bundle):
            perms["err:" + bundle] = err
            log("could not read", BROWSERS[bundle][0], "error", err)
        return []
    perms[bundle] = "ok"
    pages = []
    for line in text.splitlines():
        wid, _, url = line.partition("\t")
        if wid.strip().isdigit() and url and url != "missing value":
            pages.append((int(wid), url))
    return pages


def _block_by_name(bundle, window_id, url, host):
    target = f"{URL}/blocked?d={quote(host)}&u={quote(url, safe='')}"
    src = f'''with timeout of 3 seconds
tell application id "{bundle}"
repeat with t in tabs of window id {window_id}
if URL of t is {as_text(url)} then
set URL of t to {as_text(target)}
exit repeat
end if
end repeat
end tell
end timeout'''
    run_script(src)


class _EventErrors:
    """Catches the error of the last Apple event a browser refused (ScriptingBridge reports them here)."""
    code = 0


def _sb_delegate():
    from Foundation import NSObject

    class SBErrors(NSObject):
        def eventDidFail_withError_(self, event, error):
            _EventErrors.code = int(error.code())
            return None
    return SBErrors.alloc().init()


_sb = {}                    # pid -> ScriptingBridge handle on that one running copy of a browser
_sb_errors = None


_pids = {}                  # bundle -> pids of its running copies; refreshed every FULL_EVERY seconds


def refresh_browsers():
    """Note each browser's running copies, and drop handles on copies that have quit.
    -> the bundle ids of every running app (one look at the app list serves both)."""
    from AppKit import NSWorkspace
    _pids.clear()
    running = set()
    for a in NSWorkspace.sharedWorkspace().runningApplications():
        b = a.bundleIdentifier()
        running.add(b)
        if b in BROWSERS:
            _pids.setdefault(b, []).append(a.processIdentifier())
    alive = {p for ps in _pids.values() for p in ps}
    for pid in [p for p in _sb if p not in alive]:
        del _sb[pid]
    return running


def browser_instances(bundle, front_pid=-1):
    """[(pid, handle)] for every running copy of a browser, front one first.

    Asked by process, not by name: a second copy of the same browser (another profile started with
    `open -n`, such as the research readers' hidden Chrome) would otherwise answer for all of them."""
    global _sb_errors
    from ScriptingBridge import SBApplication
    if _sb_errors is None:
        _sb_errors = _sb_delegate()
    pids = list(_pids.get(bundle, []))
    if front_pid > 0 and front_pid not in pids:
        pids.append(front_pid)              # opened since the last refresh
    pids.sort(key=lambda p: p != front_pid)
    out = []
    for pid in pids:
        app = _sb.get(pid)
        if app is None:
            app = SBApplication.applicationWithProcessIdentifier_(pid)
            if app is None:
                continue
            app.setTimeout_(180)            # ticks: 3 seconds
            app.setDelegate_(_sb_errors)
            _sb[pid] = app
        out.append((pid, app))
    return out


def _tab_of(kind, window):
    return window.activeTab() if kind == "chrome" else window.currentTab()


def browser_pages(bundle, front_only=False, front_pid=-1):
    """[(pid, window id, url)] of the tab showing in each window of every running copy, front window
    of the front copy first. None if we may not ask. front_only: just that first window.
    One copy running (the usual case): asked by name, pid -1. Two or more: each asked by process."""
    if len(_pids.get(bundle, [])) <= 1:
        pages = _pages_by_name(bundle, front_only)
        return None if pages is None else [(-1, wid, url) for wid, url in pages]
    kind = BROWSERS[bundle][1]
    pages, err = [], 0
    for pid, app in browser_instances(bundle, front_pid):
        _EventErrors.code = 0
        windows = app.windows()
        if front_only:
            n = 1                           # no count: one question fewer, four times a second
        else:
            try:
                n = len(windows)
            except Exception:
                n = 0
        for i in range(n):
            try:
                w = windows.objectAtIndex_(i)
                wid = w.id()
                url = _tab_of(kind, w).URL()
            except Exception:
                continue
            if wid is not None and url:
                pages.append((pid, int(wid), str(url)))
        if _EventErrors.code != -1719:     # -1719: a window went away mid-read (or has no tab); not a fault
            err = err or _EventErrors.code
        if front_only:
            break
    if err in (-1743, -10004) and not pages:     # the user said no in the permission box (or hasn't answered)
        perms[bundle] = "denied"
        return None
    if err and err != perms.get("err:" + bundle):
        perms["err:" + bundle] = err
        log("could not read", BROWSERS[bundle][0], "error", err)
    if not err and not front_only:     # only a full read clears it, so one error is logged once
        perms.pop("err:" + bundle, None)
    perms[bundle] = "ok"
    return pages


def send_to_block_screen(bundle, pid, window_id, url, host):
    if pid == -1:
        return _block_by_name(bundle, window_id, url, host)
    target = f"{URL}/blocked?d={quote(host)}&u={quote(url, safe='')}"
    app = _sb.get(pid)
    if app is None:
        return
    try:
        w = app.windows().objectWithID_(window_id)
        for t in w.tabs():
            if t.URL() == url:
                t.setURL_(target)
                break
    except Exception as e:
        log("could not send", BROWSERS[bundle][0], "to the block screen:", e)


_overlay = {"proc": None, "bundle": None}


def show_app_block(bundle, name):
    """Put the block screen up for a hidden app. One at a time: a second blocked app replaces the first."""
    p = _overlay["proc"]
    if p and p.poll() is None:
        if _overlay["bundle"] == bundle:
            return
        p.terminate()
    try:
        _overlay["proc"] = subprocess.Popen([sys.executable, str(HERE / "overlay.py"), bundle, name],
                                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        _overlay["bundle"] = bundle
        _overlay["seen"] = False
    except OSError as e:
        log("block screen failed:", repr(e))


def tidy_app_block(front, app_rules):
    """The block screen has no button: it goes away when he moves on to another app, or when the block ends."""
    p = _overlay["proc"]
    if not p or p.poll() is not None:
        return
    if _overlay["bundle"] not in app_rules:
        p.terminate()
        return
    if not front or front["bundle"] in app_rules:
        return
    if front["ref"].processIdentifier() == p.pid:
        _overlay["seen"] = True              # it has come to the front; from here, leaving it closes it
    elif _overlay.get("seen"):
        p.terminate()


_menubar = {"proc": None, "at": 0}


def tidy_menubar(want):
    """The timer in the menu bar (menubar.py) runs only while there is something to count down."""
    p = _menubar["proc"]
    alive = bool(p and p.poll() is None)
    if want and not alive and time.time() - _menubar["at"] > 10:      # 10 s: no start-crash-start loop
        _menubar["at"] = time.time()
        try:
            _menubar["proc"] = subprocess.Popen([sys.executable, str(HERE / "menubar.py"), str(os.getpid())],
                                                stdout=subprocess.DEVNULL)
        except OSError as e:
            log("menu bar timer failed:", repr(e))
    elif not want and alive:
        p.terminate()
        _menubar["at"] = 0                # stopped on purpose: switching it back on is instant


def timer_status():
    """For menubar.py: what to count down, or show False."""
    now = time.time()
    with store.lock:
        cfg = store.cfg
        b = engine.timer_block(engine.active_blocks(cfg, usage.today(now), now)) if cfg.get("menubar", True) else None
        if not b:
            return {"show": False}
        names = {l["id"]: l["name"] for l in cfg["lists"]}
        return {"show": True, "name": b["name"], "since": b["since"], "until": b["until"],
                "ending_at": b.get("ending_at"), "lists": [names[i] for i in b["list_ids"] if i in names]}


def notify(text):
    try:
        subprocess.Popen(["osascript", "-e", f'display notification {as_text(text)} with title "Focus OS"'],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        pass


def left_text(secs):
    m = max(1, round(secs / 60))
    if m < 60:
        return f"{m} min"
    return f"{m // 60} h {m % 60:02d} min"


# ---------- the loop ----------

class Enforcer:
    def __init__(self):
        self.last = time.time()
        self.ticks = 0
        self.told = {}           # app or site -> when we last counted / notified it
        self.full_at = {}        # browser -> when every one of its windows was last looked at
        self.running = set()     # running apps, refreshed every FULL_EVERY seconds
        self.running_at = 0

    def since_track(self, now):
        """Seconds since the front page was last looked at (pages are checked every few ticks when idle)."""
        gap = now - getattr(self, "tracked", now)
        self.tracked = now
        return gap if 0 < gap < 5 else 0

    def once_in(self, key, secs, now):
        if now - self.told.get(key, 0) < secs:
            return False
        self.told[key] = now
        return True

    def tick(self):
        now = time.time()
        dt = now - self.last
        self.last = now
        if dt > 5 or dt < 0:         # the Mac slept, or the clock moved
            dt = 0
        self.ticks += 1

        with store.lock:
            today = usage.today(now)
            if engine.settle(store.cfg, today, now):
                store.save()
            blocks = engine.active_blocks(store.cfg, today, now)
            app_rules, site_rules = engine.blocked_now(store.cfg, blocks)
            cfg_allow = {"allow": list(store.cfg["allow"])}
            timer = bool(store.cfg.get("menubar", True) and engine.timer_block(blocks))
        tidy_menubar(timer)

        front = front_app()
        away = idle_seconds() > IDLE_AFTER
        counting = bool(front and front["bundle"] and front["bundle"] != "com.apple.loginwindow" and not away)
        if counting:
            usage.add_app(now, front["bundle"], front["name"], dt)
        if any(b["kind"] != "limit" for b in blocks) and not away:
            usage.add(now, "focus", dt)

        # apps
        if front and front["bundle"] in app_rules and front["bundle"] not in NEVER_BLOCK:
            block = app_rules[front["bundle"]]
            front["ref"].hide()
            show_app_block(front["bundle"], front["name"])
            if self.once_in("app:" + front["bundle"], 15, now):
                usage.add(now, "stopped", 1)
        tidy_app_block(front, app_rules)

        # websites
        if not 0 <= now - self.running_at < FULL_EVERY:
            self.running = refresh_browsers()
            self.running_at = now
        for bundle in BROWSERS:
            is_front = bool(front and front["bundle"] == bundle)
            front_pid = front["ref"].processIdentifier() if is_front else -1
            if bundle not in self.running and not is_front:
                continue
            if site_rules:
                # every window every FULL_EVERY seconds; in between, only the window he is looking at
                full = not 0 <= now - self.full_at.get(bundle, 0) < FULL_EVERY
                if full:
                    self.full_at[bundle] = now
                elif not is_front:
                    continue
                pages = browser_pages(bundle, front_only=not full, front_pid=front_pid)
            elif is_front and counting and self.ticks % TRACK_EVERY == 0:
                pages = browser_pages(bundle, front_only=True, front_pid=front_pid)
            else:
                continue
            if not pages:
                continue
            for i, (pid, wid, url) in enumerate(pages):
                block, host = engine.site_block(cfg_allow, site_rules, url)
                if block:
                    send_to_block_screen(bundle, pid, wid, url, host)
                    if self.once_in("site:" + host, 15, now):
                        usage.add(now, "stopped", 1)
                elif i == 0 and is_front and counting and host and host not in ("127.0.0.1", "localhost"):
                    usage.add_site(now, host, dt if site_rules else self.since_track(now))

        if self.ticks % 15 == 0:
            usage.flush()
        return bool(site_rules or app_rules)


# ---------- installed apps, icons ----------

_apps = {"at": 0, "list": []}


def installed_apps():
    if time.time() - _apps["at"] < 60:
        return _apps["list"]
    found = {}
    for folder in APP_FOLDERS:
        try:
            names = sorted(os.listdir(folder))
        except OSError:
            continue
        paths = []
        for n in names:
            p = os.path.join(folder, n)
            if n.endswith(".app"):
                paths.append(p)
            elif os.path.isdir(p) and not n.startswith("."):
                try:
                    paths += [os.path.join(p, m) for m in sorted(os.listdir(p)) if m.endswith(".app")]
                except OSError:
                    pass
        for p in paths:
            try:
                with open(os.path.join(p, "Contents", "Info.plist"), "rb") as f:
                    info = plistlib.load(f)
            except Exception:
                continue
            bundle = info.get("CFBundleIdentifier")
            if not bundle or bundle in NEVER_BLOCK or bundle in found:
                continue
            name = os.path.basename(p)[:-4]
            found[bundle] = {"bundle": bundle, "name": name, "path": p}
    _apps["list"] = sorted(found.values(), key=lambda a: a["name"].lower())
    _apps["at"] = time.time()
    return _apps["list"]


_icon_lock = threading.Lock()


def app_icon(path):
    """PNG bytes of an app's icon (cached on disk), or None. One at a time: the Mac drawing code isn't thread-safe."""
    with _icon_lock:
        return _app_icon(path)


def _app_icon(path):
    if not path.endswith(".app") or not os.path.isdir(path):
        return None
    cache = DATA / "icons" / (hashlib.sha1(path.encode()).hexdigest() + ".png")
    if cache.exists():
        return cache.read_bytes()
    try:
        import Quartz
        from AppKit import NSBitmapImageRep, NSWorkspace
        img = NSWorkspace.sharedWorkspace().iconForFile_(path)
        big = img.CGImageForProposedRect_context_hints_(None, None, None)[0]
        ctx = Quartz.CGBitmapContextCreate(None, 96, 96, 8, 0, Quartz.CGColorSpaceCreateDeviceRGB(),
                                           Quartz.kCGImageAlphaPremultipliedLast)
        Quartz.CGContextSetInterpolationQuality(ctx, Quartz.kCGInterpolationHigh)
        Quartz.CGContextDrawImage(ctx, Quartz.CGRectMake(0, 0, 96, 96), big)
        rep = NSBitmapImageRep.alloc().initWithCGImage_(Quartz.CGBitmapContextCreateImage(ctx))
        png = bytes(rep.representationUsingType_properties_(4, None))    # 4 = PNG
    except Exception as e:
        log("icon failed", path, e)
        return None
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_bytes(png)
    return png


def site_icon(host):
    """A site's own favicon, fetched from the site once and cached. None if it has none."""
    if not re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)*\.[a-z]{2,}", host):
        return None
    cache = DATA / "favicons" / host
    if cache.exists():
        data = cache.read_bytes()
        return data or None
    data = b""
    if not DRY:
        try:
            req = urllib.request.Request(f"https://{host}/favicon.ico", headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=4) as r:
                if r.headers.get("Content-Type", "").startswith("image") or r.geturl().endswith((".ico", ".png")):
                    data = r.read(200_000)
        except Exception:
            data = b""
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_bytes(data)
    return data or None


# ---------- what the window shows ----------

def state():
    now = time.time()
    with store.lock:
        cfg = store.cfg
        today = usage.today(now)
        blocks = engine.active_blocks(cfg, today, now)
        apps = sorted(({"bundle": b, **v} for b, v in today["apps"].items()), key=lambda a: -a["secs"])
        sites = sorted(({"host": h, "secs": s} for h, s in today["sites"].items()), key=lambda s: -s["secs"])
        paths = {a["bundle"]: a["path"] for a in installed_apps()}
        for a in apps[:12]:
            a["path"] = paths.get(a["bundle"], "")
        return {
            "now": now, "dry": DRY, "theme": cfg.get("theme", "amber"), "menubar": bool(cfg.get("menubar", True)),
            "lists": cfg["lists"], "allow": cfg["allow"], "schedules": cfg["schedules"], "limits": cfg["limits"],
            "blocks": blocks, "locked": engine.locked(cfg, blocks), "pass_left": engine.pass_left(cfg, now),
            "limit_used": {l["id"]: round(engine.limit_used(cfg, l, today)) for l in cfg["limits"]},
            "usage": {"apps": apps[:12], "sites": sites[:12],
                      "screen": round(sum(a["secs"] for a in apps)), "focus": round(today["focus"]),
                      "stopped": today["stopped"]},
            "week": usage.week(now),
            "browsers": [{"bundle": b, "name": BROWSERS[b][0], "state": perms[b]} for b in BROWSERS if b in perms],
            "timeout_wait": engine.TIMEOUT_WAIT, "limit_extra": engine.LIMIT_EXTRA_MIN,
        }


class Refused(Exception):
    pass


def find(items, id_):
    for it in items:
        if it["id"] == id_:
            return it
    return None


def clean_rule(d, cfg, kind):
    ids = {l["id"] for l in cfg["lists"]}
    list_ids = [i for i in d.get("list_ids", []) if i in ids]
    level = d.get("level") if d.get("level") in engine.LEVELS else "normal"
    if kind == "schedule":
        t = re.compile(r"([01]\d|2[0-3]):[0-5]\d")
        start, end = str(d.get("start", "09:00")), str(d.get("end", "17:00"))
        if not t.fullmatch(start) or not t.fullmatch(end):
            raise Refused("That time isn't valid.")
        return {"name": str(d.get("name", "")).strip()[:60] or "Schedule", "list_ids": list_ids, "level": level,
                "days": sorted({int(x) for x in d.get("days", []) if int(x) in range(7)}),
                "start": start, "end": end, "enabled": bool(d.get("enabled", True))}
    minutes = max(1, min(24 * 60, int(d.get("minutes", 30))))
    return {"list_ids": list_ids, "level": level, "minutes": minutes, "enabled": bool(d.get("enabled", True))}


def change(path, d):
    """Every button in the window ends up here. Deep Focus rules are enforced here, not in the page."""
    now = time.time()
    with store.lock:
        cfg = store.cfg
        today = usage.today(now)
        blocks = engine.active_blocks(cfg, today, now)
        lock = engine.locked(cfg, blocks)
        deep_msg = "That can't be changed until the locked block ends."

        if path == "/api/session":
            if cfg.get("session") and cfg["session"]["start"] <= now < cfg["session"]["end"]:
                raise Refused("A focus session is already running.")
            ids = {l["id"] for l in cfg["lists"]}
            list_ids = [i for i in d.get("list_ids", []) if i in ids]
            if not list_ids:
                raise Refused("Pick at least one list to block.")
            minutes = max(1, min(12 * 60, int(d.get("minutes", 25))))
            level = d.get("level") if d.get("level") in engine.LEVELS else "normal"
            cfg["session"] = {"id": engine.new_id(), "list_ids": list_ids, "level": level,
                              "start": now, "end": now + minutes * 60}

        elif path in ("/api/end", "/api/keep"):
            block = next((b for b in blocks if b["kind"] == d.get("kind") and b["id"] == d.get("id")), None)
            if not block:
                raise Refused("That block already ended.")
            if path == "/api/keep":
                engine.keep_going(cfg, block)
            elif engine.request_end(cfg, block, now) == "locked":
                raise Refused("This block is locked, so it can't be ended early.")

        elif path == "/api/theme":
            if d.get("theme") in ("amber", "ice", "iris", "spectrum"):
                cfg["theme"] = d["theme"]

        elif path == "/api/menubar":
            cfg["menubar"] = bool(d.get("on"))

        elif path == "/api/pass":
            if not engine.use_pass(cfg, today, now):
                raise Refused("No emergency pass left this week.")

        elif path == "/api/list":
            new = engine.clean_list(d)
            old = find(cfg["lists"], d.get("id"))
            if old:
                if old["id"] in lock["lists"] and engine.loosens(old, new):
                    raise Refused("This list is in a locked block. You can add to it, not remove from it.")
                old.update(new)
            else:
                cfg["lists"].append(dict(new, id=engine.new_id()))

        elif path == "/api/list/delete":
            if d.get("id") in lock["lists"]:
                raise Refused(deep_msg)
            cfg["lists"] = [l for l in cfg["lists"] if l["id"] != d.get("id")]
            for rule in cfg["schedules"] + cfg["limits"]:
                rule["list_ids"] = [i for i in rule["list_ids"] if i != d.get("id")]

        elif path == "/api/allow":
            new = []
            for s in d.get("sites", []):
                c = engine.clean_site(s)
                if c and c not in new:
                    new.append(c)
            if lock["any"] and set(new) - set(cfg["allow"]):
                raise Refused("You can't allow more sites while a locked block is running.")
            cfg["allow"] = new

        elif path in ("/api/schedule", "/api/limit"):
            kind = path.rsplit("/", 1)[1]
            items = cfg[kind + "s"]
            new = clean_rule(d, cfg, kind)
            old = find(items, d.get("id"))
            if old:
                if old["id"] in lock[kind + "s"]:
                    raise Refused(deep_msg)
                old.update(new)
            else:
                items.append(dict(new, id=engine.new_id()))

        elif path in ("/api/schedule/delete", "/api/limit/delete"):
            kind = path.split("/")[2]
            if d.get("id") in lock[kind + "s"]:
                raise Refused(deep_msg)
            cfg[kind + "s"] = [x for x in cfg[kind + "s"] if x["id"] != d.get("id")]

        else:
            raise Refused("Unknown action.")
        store.save()
    return state()


def public_status(url, app=""):
    """For the block screen: is this page (or app) still blocked, and for how long. Nothing else leaves here."""
    now = time.time()
    with store.lock:
        blocks = engine.active_blocks(store.cfg, usage.today(now), now)
        app_rules, site_rules = engine.blocked_now(store.cfg, blocks)
        if app:
            block, host = app_rules.get(app), ""
        else:
            block, host = engine.site_block(store.cfg, site_rules, url)
        theme = store.cfg.get("theme", "amber")
    if not block:
        return {"blocked": False, "host": host, "theme": theme}
    return {"blocked": True, "host": host, "left": round(block["until"] - now), "name": block["name"],
            "theme": theme, "total": round(block["until"] - block["since"]) if block["kind"] != "limit" else 0,
            "level": block["level"], "kind": block["kind"]}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def send(self, code, body, ctype="application/json", cache=False):
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
        elif isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "max-age=86400" if cache else "no-store")
        self.end_headers()
        self.wfile.write(body)

    def ok_host(self):
        return self.headers.get("Host", "") in (f"127.0.0.1:{PORT}", f"localhost:{PORT}")

    def authed(self, q):
        t = self.headers.get("X-Token") or (q.get("t") or [""])[0]
        return secrets.compare_digest(t, TOKEN)

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if not self.ok_host():
            return self.send(403, {"error": "no"})
        if u.path == "/blocked":
            return self.send(200, (HERE / "blocked.html").read_bytes(), "text/html; charset=utf-8")
        if u.path == "/api/public":
            return self.send(200, public_status((q.get("u") or [""])[0], (q.get("app") or [""])[0]))
        if not self.authed(q):
            return self.send(403, {"error": "Open Focus OS from its app icon."})
        if u.path == "/":
            return self.send(200, (HERE / "app.html").read_bytes(), "text/html; charset=utf-8")
        if u.path == "/api/state":
            return self.send(200, state())
        if u.path == "/api/timer":
            return self.send(200, timer_status())
        if u.path == "/api/apps":
            return self.send(200, installed_apps())
        if u.path == "/icon":
            png = app_icon((q.get("p") or [""])[0])
            return self.send(200, png, "image/png", cache=True) if png else self.send(404, b"", "text/plain")
        if u.path == "/favicon":
            ico = site_icon((q.get("d") or [""])[0])
            return self.send(200, ico, "image/x-icon", cache=True) if ico else self.send(404, b"", "text/plain")
        self.send(404, {"error": "not found"})

    def do_POST(self):
        u = urlparse(self.path)
        if not self.ok_host() or not self.authed({}):
            return self.send(403, {"error": "no"})
        try:
            n = int(self.headers.get("Content-Length", 0))
            d = json.loads(self.rfile.read(n) or b"{}")
            if u.path == "/api/open-settings":
                subprocess.Popen(["open", "x-apple.systempreferences:com.apple.preference.security?Privacy_Automation"])
                return self.send(200, state())
            self.send(200, change(u.path, d))
        except Refused as e:
            self.send(409, {"error": str(e)})
        except (ValueError, KeyError, TypeError) as e:
            self.send(400, {"error": f"Bad request: {e}"})


def main():
    global TOKEN
    DATA.mkdir(parents=True, exist_ok=True)
    try:                                   # keep the same key across restarts so an open window keeps working
        TOKEN = TOKEN_FILE.read_text().strip()
    except OSError:
        TOKEN = ""
    if len(TOKEN) < 20:
        TOKEN = secrets.token_urlsafe(24)
        TOKEN_FILE.write_text(TOKEN)
    os.chmod(TOKEN_FILE, 0o600)
    import Quartz                           # loaded here, before any request thread asks for an icon
    Quartz.CGBitmapContextCreate, Quartz.CGContextDrawImage, Quartz.CGBitmapContextCreateImage
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    log(f"Focus OS agent on {URL}" + (" (dry run)" if DRY else ""))

    def stop(*_):
        usage.flush()
        for p in (_menubar["proc"], _overlay["proc"]):
            if p and p.poll() is None:
                p.terminate()
        sys.exit(0)
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    if DRY:
        print(f"{URL}/?t={TOKEN}", flush=True)
        while True:
            time.sleep(1)
            with store.lock:
                if engine.settle(store.cfg, usage.today(time.time()), time.time()):
                    store.save()
    enforcer = Enforcer()
    while True:
        blocking = False
        try:
            blocking = enforcer.tick()
        except Exception as e:      # one bad second must not stop the blocking
            log("tick failed:", repr(e))
        pump(0.25 if blocking else 1.0)     # look four times a second while something is blocked


if __name__ == "__main__":
    main()
