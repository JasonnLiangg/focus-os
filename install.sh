#!/bin/zsh
# Installs Focus OS for this Mac user: copies the app to ~/.local/share/focus-os/app, builds
# ~/Applications/Focus OS.app, starts the background part (and at every login), adds a Desktop shortcut.
# Run again after changing any file in this folder. Uninstall: ./install.sh --uninstall
set -e
SRC="$(cd "$(dirname "$0")" && pwd)"
DATA="$HOME/.local/share/focus-os"
RUN="$DATA/app"
VENV="$DATA/venv"
APP="$HOME/Applications/Focus OS.app"
LABEL="local.focus-os.agent"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"

if [[ "$1" == "--uninstall" ]]; then
  launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
  rm -f "$PLIST" "$HOME/Desktop/Focus OS"
  rm -rf "$APP"
  echo "Focus OS is off and removed. Your settings and screen-time history are still in $DATA (delete that folder to remove them)."
  exit 0
fi

mkdir -p "$RUN" "$HOME/Applications" "$HOME/Library/LaunchAgents"
cp "$SRC"/{agent.py,app.py,overlay.py,menubar.py,engine.py,app.html,blocked.html,icon.png} "$RUN/"

if [[ ! -x "$VENV/bin/python" ]]; then
  PY=""
  for c in /opt/anaconda3/bin/python3 /opt/homebrew/bin/python3 /usr/local/bin/python3 python3.13 python3.12 python3.11 python3.10 python3; do
    if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(sys.version_info < (3, 10))' 2>/dev/null; then PY="$c"; break; fi
  done
  if [[ -z "$PY" ]]; then echo "Focus OS needs Python 3.10 or newer. Install it from python.org, then run this again."; exit 1; fi
  "$PY" -m venv "$VENV"
  "$VENV/bin/pip" install -q pywebview
fi
# Reads each running copy of a browser by process (a second Chrome profile would otherwise hide the first)
"$VENV/bin/python" -c 'import ScriptingBridge' 2>/dev/null || "$VENV/bin/pip" install -q pyobjc-framework-ScriptingBridge

# The background part: started now, at every login, and again if it ever stops.
cat > "$PLIST" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key><array><string>$VENV/bin/python</string><string>$RUN/agent.py</string></array>
  <key>WorkingDirectory</key><string>$RUN</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>2</integer>
  <key>LimitLoadToSessionType</key><string>Aqua</string>
  <key>StandardOutPath</key><string>$DATA/agent.log</string>
  <key>StandardErrorPath</key><string>$DATA/agent.log</string>
</dict></plist>
PLIST
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
sleep 1
: > "$DATA/agent.log"
launchctl bootstrap "gui/$(id -u)" "$PLIST"

TMP=$(mktemp -d)
# The app: a plain bundle whose program starts the window's Python in its own place (exec), so the Dock
# shows one "Focus OS" with its icon. (An AppleScript launcher stayed open as a second Dock item, and
# the window showed as "python".)
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
cat > "$APP/Contents/Info.plist" <<INFO
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleName</key><string>Focus OS</string>
  <key>CFBundleDisplayName</key><string>Focus OS</string>
  <key>CFBundleIdentifier</key><string>local.focus-os.app</string>
  <key>CFBundleExecutable</key><string>Focus OS</string>
  <key>CFBundleIconFile</key><string>applet</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>1.0</string>
  <key>LSMinimumSystemVersion</key><string>13.0</string>
  <key>NSHighResolutionCapable</key><true/>
</dict></plist>
INFO
cat > "$APP/Contents/MacOS/Focus OS" <<RUNNER
#!/bin/zsh
cd '$RUN' || exit 1
exec '$VENV/bin/python' app.py >> '$DATA/app.log' 2>&1
RUNNER
chmod +x "$APP/Contents/MacOS/Focus OS"

mkdir "$TMP/icon.iconset"
for s in 16 32 64 128 256 512; do
  sips -z $s $s "$SRC/icon.png" --out "$TMP/icon.iconset/icon_${s}x${s}.png" >/dev/null
  sips -z $((s*2)) $((s*2)) "$SRC/icon.png" --out "$TMP/icon.iconset/icon_${s}x${s}@2x.png" >/dev/null
done
iconutil -c icns "$TMP/icon.iconset" -o "$APP/Contents/Resources/$(/usr/libexec/PlistBuddy -c "Print :CFBundleIconFile" "$APP/Contents/Info.plist").icns"
codesign --force --deep -s - "$APP" 2>/dev/null
touch "$APP"
rm -rf "$TMP"

if [[ ! -e "$HOME/Desktop/Focus OS" ]]; then
  osascript -e "tell application \"Finder\" to make alias file to POSIX file \"$APP\" at desktop" >/dev/null 2>&1 || true
fi
echo "Installed: $APP"
