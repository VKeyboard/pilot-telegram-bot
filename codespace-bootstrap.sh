#!/bin/bash
# Pilot bootstrap for the GitHub Codespace.
# Reads secrets from /workspaces/pilot.env (never committed), pulls the code,
# makes sure Chrome with the persistent arena profile is up, and (re)starts the bot.
set -u
ROOT=/workspaces/pilot
LOG=/workspaces/pilot-boot.log
mkdir -p /workspaces
exec >>"$LOG" 2>&1
echo "=== bootstrap $(date -u) ==="

if [ -f /workspaces/pilot.env ]; then
  set -a; . /workspaces/pilot.env; set +a
else
  echo "missing /workspaces/pilot.env"; exit 1
fi

# 1) code
if [ -d "$ROOT/.git" ]; then
  (cd "$ROOT" && git fetch -q origin && git reset -q --hard origin/main)
else
  rm -rf "$ROOT"
  git clone -q https://github.com/VKeyboard/pilot-telegram-bot.git "$ROOT" || { echo "clone failed"; exit 1; }
fi
cd "$ROOT"

# 2) deps
python3 -c "import websocket" 2>/dev/null || \
  (pip install --quiet --break-system-packages websocket-client==1.8.0 2>/dev/null || pip install --quiet websocket-client==1.8.0)

# 3) chrome with the persistent arena profile
if ! curl -s -m 3 http://127.0.0.1:9222/json/version >/dev/null; then
  if [ -x /workspaces/start-arena.sh ]; then
    bash /workspaces/start-arena.sh >/tmp/start-arena.out 2>&1
  else
    export DISPLAY=:1
    nohup google-chrome --no-sandbox --disable-gpu --remote-allow-origins='*' \
      --user-data-dir=/workspaces/chrome-profile --no-first-run --no-default-browser-check \
      --remote-debugging-port=9222 https://arena.ai/ >/tmp/chrome.log 2>&1 &
  fi
  for i in $(seq 1 30); do
    curl -s -m 2 http://127.0.0.1:9222/json/version >/dev/null && break
    sleep 2
  done
fi

# 4) arena bridge (the Worker calls this)
pkill -f "arena_bridge.py" 2>/dev/null
sleep 1
export CDP_PORT=9222 BRIDGE_PORT=8001
nohup python3 -u "$ROOT/arena_bridge.py" >>"$ROOT/bridge.log" 2>&1 &
sleep 4
echo "bridge pid: $(pgrep -f arena_bridge.py | head -1)"
curl -s -m 5 "http://127.0.0.1:8001/health" || true
echo
echo "=== done $(date -u) ==="
