#!/bin/bash
# Pilot container entrypoint.
#   BRAIN=arena  -> starts Xvfb + x11vnc + noVNC + Chrome (arena through the UI)
#   other brains -> bot only (no browser, low memory)
set -u
mkdir -p /data/pilot /data/uploads
export DISPLAY=:99

if [ "${BRAIN:-gemini}" = "arena" ]; then
  mkdir -p /data/chrome-profile
  Xvfb :99 -screen 0 1280x900x24 -nolisten tcp &
  sleep 1
  x11vnc -display :99 -forever -shared -nopw -rfbport 5900 -quiet &
  websockify --web /usr/share/novnc 6080 127.0.0.1:5900 >/dev/null 2>&1 &

  CHROME_FLAGS="--no-sandbox --disable-dev-shm-usage --disable-gpu --no-first-run
   --no-default-browser-check --disable-blink-features=AutomationControlled
   --user-data-dir=/data/chrome-profile --remote-debugging-port=9222
   --remote-allow-origins=* --window-size=1280,880 --lang=ar
   --disable-features=Translate,MediaRouter"
  chromium $CHROME_FLAGS "${CHROME_START_URL:-about:blank}" &
fi

PROXY_PORT=${PORT:-7860} HEALTH_PORT=7861 python3 /app/proxy.py &
HEALTH_PORT=7861 PORT=7861 exec python3 -u /app/bot.py
