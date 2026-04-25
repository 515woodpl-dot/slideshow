#!/bin/bash
set -euo pipefail

APP_DIR="/home/gsw/gsw"
APP_URL="http://127.0.0.1:5001/"
APP_HEALTH="http://127.0.0.1:5001/api/status"
APP_LOG="/tmp/gsw-app.log"

export WLR_NO_HARDWARE_CURSORS=1
export DISPLAY=:0
export WAYLAND_DISPLAY=wayland-0

cd "$APP_DIR"

if ! curl -fsS "$APP_HEALTH" >/dev/null 2>&1; then
  if [ -f ".venv/bin/activate" ]; then
    # shellcheck disable=SC1091
    source ".venv/bin/activate"
  fi
  nohup python3 app.py >"$APP_LOG" 2>&1 &
fi

for _ in $(seq 1 30); do
  if curl -fsS "$APP_HEALTH" >/dev/null 2>&1; then
    break
  fi
  sleep 1
done

if command -v amixer >/dev/null 2>&1; then
  amixer -q sset Master 100% unmute || true
  amixer -q sset PCM 100% unmute || true
fi

exec /usr/bin/chromium \
  --kiosk \
  --password-store=basic \
  --noerrdialogs \
  --disable-infobars \
  --disable-session-crashed-bubble \
  --autoplay-policy=no-user-gesture-required \
  --enable-features=UseOzonePlatform \
  --ozone-platform=wayland \
  --ignore-gpu-blocklist \
  --enable-gpu-rasterization \
  --enable-zero-copy \
  --enable-accelerated-video-decode \
  --disable-renderer-backgrounding \
  --disable-backgrounding-occluded-windows \
  --disable-background-media-suspend \
  --hide-cursor \
  --cursor-none \
  "$APP_URL"
