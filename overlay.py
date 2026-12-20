"""Focus OS: the block screen for an app. agent.py opens it when it hides a blocked app, and closes it
when another app comes to the front or the block ends."""
import os
import sys
from pathlib import Path
from urllib.parse import quote

PORT = int(os.environ.get("FOCUS_OS_PORT", 8797))


def main():
    bundle, name = sys.argv[1], sys.argv[2]
    import webview
    try:                                   # Dock and menu bar say Focus OS, not Python
        from AppKit import NSApplication, NSImage
        from Foundation import NSBundle
        info = NSBundle.mainBundle().localizedInfoDictionary() or NSBundle.mainBundle().infoDictionary()
        if info is not None:
            info["CFBundleName"] = "Focus OS"
        icon = NSImage.alloc().initWithContentsOfFile_(str(Path(__file__).parent / "icon.png"))
        if icon:
            NSApplication.sharedApplication().setApplicationIconImage_(icon)
    except Exception:
        pass
    webview.create_window(
        "Focus OS", f"http://127.0.0.1:{PORT}/blocked?app={quote(bundle)}&n={quote(name)}",
        width=760, height=600, frameless=True, easy_drag=True, on_top=True, background_color="#000000")

    def front():
        try:
            from AppKit import NSApplication
            NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
        except Exception:
            pass
    webview.start(front)


if __name__ == "__main__":
    main()
