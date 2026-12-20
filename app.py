"""Focus Lock: the window. The blocking itself runs in agent.py, which keeps going when this is closed."""
import fcntl
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

DATA = Path(os.environ.get("FOCUS_LOCK_DATA", Path.home() / ".local/share/focus-lock"))
PORT = int(os.environ.get("FOCUS_LOCK_PORT", 8797))
URL = f"http://127.0.0.1:{PORT}"
LABEL = "local.focus-lock.agent"


def agent_up():
    try:
        urllib.request.urlopen(f"{URL}/api/public", timeout=1).read()
        return True
    except Exception:
        return False


def wait_for_agent():
    if agent_up():
        return True
    subprocess.run(["launchctl", "kickstart", f"gui/{os.getuid()}/{LABEL}"], capture_output=True)
    for _ in range(40):
        if agent_up():
            return True
        time.sleep(0.25)
    return False


def main():
    DATA.mkdir(parents=True, exist_ok=True)
    lock = open(DATA / "window.lock", "a+")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:                       # already open: bring that window forward
        lock.seek(0)
        pid = lock.read().strip()
        if pid.isdigit():
            from AppKit import NSRunningApplication
            app = NSRunningApplication.runningApplicationWithProcessIdentifier_(int(pid))
            if app:
                app.activateWithOptions_(3)
        return
    lock.seek(0)
    lock.truncate()
    lock.write(str(os.getpid()))
    lock.flush()

    import webview
    if not wait_for_agent():
        webview.create_window("Focus Lock", html="<body style='font:15px -apple-system;padding:40px'><b>Focus Lock's background part isn't running.</b>"
                              "<p>Run install.sh again, then reopen the app.</p></body>", width=520, height=220)
        webview.start()
        return
    token = (DATA / "token").read_text().strip()
    try:                                   # Dock and menu bar say Focus Lock, not Python
        from AppKit import NSApplication, NSImage
        from Foundation import NSBundle
        info = NSBundle.mainBundle().localizedInfoDictionary() or NSBundle.mainBundle().infoDictionary()
        if info is not None:
            info["CFBundleName"] = "Focus Lock"
        icon = NSImage.alloc().initWithContentsOfFile_(str(Path(__file__).parent / "icon.png"))
        if icon:
            NSApplication.sharedApplication().setApplicationIconImage_(icon)
    except Exception:
        pass
    webview.create_window("Focus Lock", f"{URL}/?t={token}", width=1180, height=820, min_size=(900, 600))
    webview.start()


if __name__ == "__main__":
    main()
