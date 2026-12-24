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
HEIGHT, RING, LINE, GAP = 18.0, 15.0, 2.2, 3.0     # the picture in the bar, in points
A1, A2 = (0x5f, 0xb0, 0xff), (0xa8, 0x84, 0xff)     # the app's blue-to-violet


def ask(path, body=None):
    token = (DATA / "token").read_text().strip()
    req = urllib.request.Request(URL + path, headers={"X-Token": token, "Content-Type": "application/json"},
                                 data=json.dumps(body).encode() if body is not None else None)
    with urllib.request.urlopen(req, timeout=2) as r:
        return json.loads(r.read())


def clock(secs):
    """Kept short so it takes little room in the bar: hours and minutes (5:40) while an hour or more is
    left, minutes and seconds (39:12) after that."""
    s = max(0, math.ceil(secs))
    if s >= 3600:
        m = math.ceil(s / 60)
        return f"{m // 60}:{m % 60:02d}"
    return f"{s // 60}:{s % 60:02d}"


def face(text, frac):
    """-> (picture, its width). The app's dial, small (a faint track, the part still to go in the app's
    gradient), then the time in the app's rounded digits. Drawn as one picture so no space is wasted."""
    import Quartz
    from AppKit import (NSAttributedString, NSBezierPath, NSColor, NSFont, NSFontAttributeName,
                        NSFontDescriptorSystemDesignRounded, NSFontWeightMedium, NSForegroundColorAttributeName,
                        NSGradient, NSGraphicsContext, NSImage)
    from Foundation import NSMakeRect

    def colour(c):
        return NSColor.colorWithSRGBRed_green_blue_alpha_(c[0] / 255, c[1] / 255, c[2] / 255, 1)

    font = NSFont.monospacedDigitSystemFontOfSize_weight_(13, NSFontWeightMedium)       # digits don't jiggle
    font = NSFont.fontWithDescriptor_size_(
        font.fontDescriptor().fontDescriptorWithDesign_(NSFontDescriptorSystemDesignRounded), 13) or font
    width = RING + GAP + math.ceil(NSAttributedString.alloc().initWithString_attributes_(
        text, {NSFontAttributeName: font}).size().width)

    def draw(rect):
        c, r = RING / 2, RING / 2 - LINE / 2 - 0.3
        NSColor.labelColor().colorWithAlphaComponent_(0.24).setStroke()     # follows a light or dark menu bar
        track = NSBezierPath.bezierPathWithOvalInRect_(NSMakeRect(c - r, HEIGHT / 2 - r, 2 * r, 2 * r))
        track.setLineWidth_(LINE)
        track.stroke()
        if frac > 0.004:
            ctx = NSGraphicsContext.currentContext().CGContext()
            Quartz.CGContextSaveGState(ctx)
            Quartz.CGContextSetLineWidth(ctx, LINE)
            Quartz.CGContextSetLineCap(ctx, Quartz.kCGLineCapRound)
            Quartz.CGContextAddArc(ctx, c, HEIGHT / 2, r, math.pi / 2, math.pi / 2 - 2 * math.pi * min(frac, 0.9999), 1)
            Quartz.CGContextReplacePathWithStrokedPath(ctx)
            Quartz.CGContextClip(ctx)
            NSGradient.alloc().initWithStartingColor_endingColor_(colour(A1), colour(A2)).drawInRect_angle_(
                NSMakeRect(0, 0, RING, HEIGHT), -45)
            Quartz.CGContextRestoreGState(ctx)
        label = NSAttributedString.alloc().initWithString_attributes_(
            text, {NSFontAttributeName: font, NSForegroundColorAttributeName: NSColor.labelColor()})
        label.drawAtPoint_((RING + GAP, (HEIGHT - label.size().height) / 2 + 0.5))
        return True
    return NSImage.imageWithSize_flipped_drawingHandler_((width, HEIGHT), False, draw), width


def main():
    from AppKit import NSApplication, NSMenu, NSMenuItem, NSStatusBar, NSVariableStatusItemLength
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
            if (text, step) != self.shown:
                picture, width = face(text, step / 180)
                self.item.button().setImage_(picture)
                self.item.setLength_(width)         # macOS adds 8 points each side by itself; less clips the picture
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
