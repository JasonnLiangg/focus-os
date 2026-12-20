# Focus Lock

A Mac app that blocks distracting websites and apps while you work, and counts your screen time. Runs only on your Mac: nothing is sent anywhere, no account.

## Install
Needs macOS 13 or newer and Python 3.10 or newer.

```
./install.sh
```

This builds **Focus Lock** in `~/Applications`, puts a shortcut on the Desktop, and starts the background part (it also starts at every login). The first time, macOS asks whether "python" may control your browser: click **Allow**. Without it websites can't be blocked or counted (apps still can). To change it later: System Settings → Privacy & Security → Automation.

Remove it with `./install.sh --uninstall`.

## Use
- **Today**: start a focus session (how long, which lists, how strict), see the countdown, and today's screen time, focused time, most used apps and sites, and the last 7 days.
- **Block lists**: groups of websites and apps. A site entry covers the whole site (`youtube.com`, including `m.youtube.com`) or one part of it (`youtube.com/shorts`). **Always allowed** keeps a page open even when a list blocks its site.
- **Schedules**: blocks that switch on by themselves on set days and times. A schedule can run past midnight.
- **Daily limits**: a daily allowance for a list. When it runs out the list is blocked until midnight.
- **How strict**: *Normal* ends whenever you like. *Timeout* makes you wait a minute first. *Deep Focus* can't be ended early, its lists can only be added to, and it can't be edited while it runs.
- **Emergency pass**: one a week. Ends every block that is running, Deep Focus included.

A blocked website is replaced by a block screen with the time left. A blocked app is hidden the moment it comes to the front, with a notification.

## Limits worth knowing
- Websites are blocked in Chrome, Safari, Brave, Edge and Arc. Other browsers aren't seen; block them as apps.
- Only the tab showing in each window is checked, about once a second.
- Screen time stops counting after 5 minutes without touching the keyboard or mouse.
- Deep Focus is built to stop an impulse, not a determined person with Terminal: stopping the background part (`./install.sh --uninstall`) ends the blocking.

## Change it
Edit files here, then run `./install.sh`. The app runs from a copy in `~/.local/share/focus-lock/app`.

- `engine.py`: the rules. What is saved, what is blocked at a given moment, how blocks end, what Deep Focus locks. No Mac code; `python3 test_engine.py` checks it.
- `agent.py`: the background part. Once a second: front app, browser pages, screen time, hiding apps, sending pages to the block screen. Also the local server (port 8797) behind the window; every button lands in `change()`, where Deep Focus is enforced.
- `app.py`: the window (pywebview). Closing it doesn't stop blocking.
- `app.html`: the interface. `blocked.html`: the block screen. Both follow the Mac's light or dark setting.
- `install.sh`: copies the app, creates the Python environment, registers the background part with macOS (`~/Library/LaunchAgents/local.focus-lock.agent.plist`), builds the app icon and shortcut.
- Test without touching the real app: `FOCUS_LOCK_DRY=1 FOCUS_LOCK_PORT=8791 FOCUS_LOCK_DATA=<temp folder> python agent.py` prints a URL to open in a browser. Nothing is blocked or counted in that mode.

Data lives in `~/.local/share/focus-lock/`: `settings.json` (lists, schedules, limits), `usage/` (one file per day), `agent.log`, `app.log`.
