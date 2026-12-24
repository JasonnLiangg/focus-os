"""Focus OS: the timer in the menu bar. A small ring and the time left, at the top of the screen.

agent.py starts it when a focus session or schedule is running and the timer is switched on, and stops
it when the block ends or the timer is switched off. It only shows: ending a block is done in the app.
"""
import json
import math
import os
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

DATA = Path(os.environ.get("FOCUS_OS_DATA", Path.home() / ".local/share/focus-os"))
PORT = int(os.environ.get("FOCUS_OS_PORT", 8797))
URL = f"http://127.0.0.1:{PORT}"
PARENT = int(sys.argv[1]) if len(sys.argv) > 1 and sys.argv[1].isdigit() else 0
ASK_EVERY = 2.0             # seconds between questions to agent.py (the clock itself runs here)
SIZE, LINE = 16.0, 2.3      # the ring, in points
A1, A2 = (0x5f, 0xb0, 0xff), (0xa8, 0x84, 0xff)     # the app's blue-to-violet


def ask(path, body=None):
    token = (DATA / "token").read_text().strip()
    req = urllib.request.Request(URL + path, headers={"X-Token": token, "Content-Type": "application/json"},
                                 data=json.dumps(body).encode() if body is not None else None)
    with urllib.request.urlopen(req, timeout=2) as r:
        return json.loads(r.read())


def clock(secs):
    """Same reading as the app's dial: 1:05:09, or 5:09 under an hour."""
    s = max(0, math.ceil(secs))
    h, m, x = s // 3600, s % 3600 // 60, s % 60
    return (f"{h}:{m:02d}" if h else str(m)) + f":{x:02d}"


def ring(frac):
    """The app's dial, small: a faint track and the part still to go in the app's gradient."""
    import Quartz
    from AppKit import NSBezierPath, NSColor, NSGradient, NSGraphicsContext, NSImage
    from Foundation import NSMakeRect

    def colour(c):
        return NSColor.colorWithSRGBRed_green_blue_alpha_(c[0] / 255, c[1] / 255, c[2] / 255, 1)

    def draw(rect):
        c, r = SIZE / 2, SIZE / 2 - LINE / 2 - 0.4
        NSColor.labelColor().colorWithAlphaComponent_(0.24).setStroke()     # follows a light or dark menu bar
        track = NSBezierPath.bezierPathWithOvalInRect_(NSMakeRect(c - r, c - r, 2 * r, 2 * r))
        track.setLineWidth_(LINE)
        track.stroke()
        if frac > 0.004:
            ctx = NSGraphicsContext.currentContext().CGContext()
            Quartz.CGContextSaveGState(ctx)
            Quartz.CGContextSetLineWidth(ctx, LINE)
            Quartz.CGContextSetLineCap(ctx, Quartz.kCGLineCapRound)
            Quartz.CGContextAddArc(ctx, c, c, r, math.pi / 2, math.pi / 2 - 2 * math.pi * min(frac, 0.9999), 1)
            Quartz.CGContextReplacePathWithStrokedPath(ctx)
            Quartz.CGContextClip(ctx)
            NSGradient.alloc().initWithStartingColor_endingColor_(colour(A1), colour(A2)).drawInRect_angle_(rect, -45)
            Quartz.CGContextRestoreGState(ctx)
        return True
    return NSImage.imageWithSize_flipped_drawingHandler_((SIZE, SIZE), False, draw)


def main():
    from AppKit import (NSApplication, NSFont, NSFontWeightMedium, NSMenu, NSMenuItem, NSStatusBar,
                        NSVariableStatusItemLength)
    from Foundation import NSObject, NSRunLoop, NSRunLoopCommonModes, NSTimer

    app = NSApplication.sharedApplication()
    app.setActivationPolicy_(1)             # in the menu bar only: no Dock icon
    latest = {"data": None, "misses": 0}

    def keep_asking():
        while True:
            try:
                latest["data"] = ask("/api/timer")
                latest["misses"] = 0
            except Exception:
                latest["misses"] += 1
            time.sleep(ASK_EVERY)

    class Timer(NSObject):
        def start(self):
            self.item = NSStatusBar.systemStatusBar().statusItemWithLength_(NSVariableStatusItemLength)
            self.item.setAutosaveName_("FocusOSTimer")      # macOS remembers where he drags it
            self.item.setVisible_(False)
            b = self.item.button()
            b.setFont_(NSFont.monospacedDigitSystemFontOfSize_weight_(13, NSFontWeightMedium))   # digits don't jiggle
            b.setImagePosition_(2)          # ring on the left of the time
            menu = NSMenu.alloc().init()
            menu.setAutoenablesItems_(False)
            self.head = menu.addItemWithTitle_action_keyEquivalent_("", None, "")
            self.lists = menu.addItemWithTitle_action_keyEquivalent_("", None, "")
            self.head.setEnabled_(False)
            self.lists.setEnabled_(False)
            menu.addItem_(NSMenuItem.separatorItem())
            for title, action in (("Open Focus OS", "open:"), ("Hide menu bar timer", "hide:")):
                menu.addItemWithTitle_action_keyEquivalent_(title, action, "").setTarget_(self)
            self.item.setMenu_(menu)
            self.shown = (None, None)
            t = NSTimer.timerWithTimeInterval_target_selector_userInfo_repeats_(0.25, self, "tick:", None, True)
            NSRunLoop.currentRunLoop().addTimer_forMode_(t, NSRunLoopCommonModes)    # keeps counting with the menu open
            self.tick_(None)

        def tick_(self, _):
            if (PARENT and os.getppid() != PARENT) or latest["misses"] > 5:     # agent.py is gone: so are we
                return app.terminate_(None)
            d = latest["data"]
            if not d or not d.get("show"):
                return self.item.setVisible_(False)
            now = time.time()
            end = min(d["until"], d.get("ending_at") or d["until"])
            total = max(1, d["until"] - d["since"])
            text = clock(end - now)
            step = round(max(0, min(1, (d["until"] - now) / total)) * 180)     # ring redrawn 180 times a block at most
            if text != self.shown[0]:
                self.item.button().setTitle_("\u2009" + text)        # a hair of space after the ring
            if step != self.shown[1]:
                self.item.button().setImage_(ring(step / 180))
            self.shown = (text, step)
            self.head.setTitle_(f"{d['name']}, until {time.strftime('%-I:%M %p', time.localtime(end))}")
            names = d.get("lists") or []
            self.lists.setTitle_("Blocking " + (", ".join(names[:4]) + (f" and {len(names) - 4} more" if len(names) > 4 else "")
                                                if names else "nothing"))
            self.item.setVisible_(True)

        def open_(self, _):
            subprocess.Popen(["open", str(Path.home() / "Applications/Focus OS.app")])

        def hide_(self, _):
            try:
                ask("/api/menubar", {"on": False})       # agent.py then stops this; the app's sidebar switches it back on
            except Exception:
                pass
            self.item.setVisible_(False)

    threading.Thread(target=keep_asking, daemon=True).start()
    timer = Timer.alloc().init()
    timer.start()
    app.run()


if __name__ == "__main__":
    main()
