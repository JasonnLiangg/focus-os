# Focus OS

A Mac app that blocks distracting websites and apps while you work, and counts your screen time. Runs only on your Mac: nothing is sent anywhere, no account.

![Focus: set the length, pick what gets blocked, start](screenshots/focus.png)

| | |
|---|---|
| ![A focus session running](screenshots/session.png) | ![The block screen](screenshots/blocked.png) |
| ![Schedules on a week calendar](screenshots/schedules.png) | ![Block lists of websites and apps](screenshots/block-lists.png) |
| ![Daily limits](screenshots/limits.png) | ![Screen time](screenshots/screen-time.png) |

The pictures show sample data.

## Install
Needs macOS 13 or newer and Python 3.10 or newer.

```
git clone https://github.com/JasonnLiangg/focus-os.git
cd focus-os
./install.sh
```

To update later: `git pull`, then `./install.sh` again.

This builds **Focus OS** in `~/Applications`, puts a shortcut on the Desktop, and starts the background part (it also starts at every login). The first time, macOS asks whether "python" may control your browser: click **Allow**. Without it websites can't be blocked or counted (apps still can). To change it later: System Settings → Privacy & Security → Automation.

Remove it with `./install.sh --uninstall`.

## Use
- **Focus**: drag the ring (or use the presets, 30 minutes to 4 hours) to set the length, tick what gets blocked, choose whether it can be ended early, and start. Every list is ticked unless you untick it, so a new list is included by itself.
- **Block lists**: groups of websites and apps. A site entry covers the whole site (`youtube.com`, including `m.youtube.com`) or one part of it (`youtube.com/shorts`). **Always allowed** keeps a page open even when a list blocks its site.
- **Schedules**: a week calendar. Drag on a day to add a block, drag a block to move it, drag its bottom edge to resize, click it to change days, lists or strictness. A schedule can run past midnight.
- **Limits**: a daily allowance for a list. When it runs out the list is blocked until midnight.
- **Can you end it early?** *Yes* ends whenever you like. *After 1 min* makes you wait a minute first. *No, lock it* can't be ended early: its lists can only be added to, and it can't be edited while it runs. In the code these are `normal`, `timeout` and `deep`.
- **Menu bar timer**: while a focus session or schedule runs, a small ring and the time left show at the top of the screen (hours and minutes, such as 5:40, then minutes and seconds in the last hour). Click it to open Focus OS or hide it; the switch at the bottom of the app's sidebar turns it on and off. A daily limit has no timer.
- **Emergency pass**: one a week. Ends every block that is running, locked ones included.

A blocked website is replaced by a block screen with the time left. A blocked app is hidden the moment it comes to the front and a block screen with the time left takes its place; it goes away when you switch to another app.

## Limits worth knowing
- Websites are blocked in Chrome, Safari, Brave, Edge and Arc. Other browsers aren't seen; block them as apps. Each running copy of a browser is checked on its own, so a second Chrome (another profile, or a research tool's hidden window) doesn't hide the one you're using.
- Only the tab showing in each window is checked. While a block is on, the window you are looking at is checked four times a second and every other browser window every 2 seconds (this keeps battery use low), so a blocked site or app can flash for a moment before it is covered, and a blocked page in a window behind can stay up to 2 seconds.
- Screen time stops counting after 5 minutes without touching the keyboard or mouse.
- A locked block is built to stop an impulse, not a determined person with Terminal: stopping the background part (`./install.sh --uninstall`) ends the blocking.

## When a blocked page gets through
1. Find out which browser the page was in from Jason, or from his screenshot. The app in front when you check later is not evidence: other browsers (such as DICloak's, which isn't his) can be in front by then.
2. Read `agent.log` for `could not read <browser> error`, and check whether that browser has more than one copy running (`pgrep -fl "<browser>.app/Contents/MacOS"`). A second copy (another profile, or the research readers' hidden Chrome on port 9337) used to answer for all of them; each copy is now read by process.
3. Test with a throwaway tab of a blocked site in that browser and wait for the block screen before calling it fixed.
4. Never add a browser or app to what Focus OS watches or blocks unless Jason names it.

## Change it
Edit files here, then run `./install.sh`. The app runs from a copy in `~/.local/share/focus-os/app`.

- `engine.py`: the rules. What is saved, what is blocked at a given moment, how blocks end, what a locked block stops you changing. No Mac code; `python3 test_engine.py` checks it.
- `agent.py`: the background part. Once a second (four times a second while a block is on): front app, browser pages, screen time, hiding apps, sending pages to the block screen. Battery: the page-reading scripts are compiled once and reused (a browser with a second copy running, such as a research tool's hidden Chrome, is read copy by copy instead, which costs a little more, only while that copy runs), and background windows are read every `FULL_EVERY` seconds, not every tick. Also the local server (port 8797) behind the window; every button lands in `change()`, where locked blocks are enforced.
- `app.py`: the window (pywebview). Closing it doesn't stop blocking.
- `overlay.py`: the block screen for an app. `agent.py` opens it (one at a time) when it hides a blocked app; it shows `blocked.html` with the app's name, and `agent.py` closes it when another app comes to the front or the block ends (no button).
- `menubar.py`: the timer in the menu bar. `agent.py` starts it while a session or schedule is running and the timer is switched on (`menubar` in `settings.json`), and stops it otherwise, so it costs nothing when idle. It asks `agent.py` (`/api/timer`) what to count down and only shows; it changes nothing but its own switch.
- `app.html`: the interface. `blocked.html`: the block screen.
- `install.sh`: copies the app, creates the Python environment, registers the background part with macOS (`~/Library/LaunchAgents/local.focus-os.agent.plist`), builds the app icon and shortcut.
- Test without touching the real app: `FOCUS_OS_DRY=1 FOCUS_OS_PORT=8791 FOCUS_OS_DATA=<temp folder> python agent.py` prints a URL to open in a browser. Nothing is blocked or counted in that mode.

Data lives in `~/.local/share/focus-os/`: `settings.json` (lists, schedules, limits), `usage/` (one file per day), `agent.log`, `app.log`.
