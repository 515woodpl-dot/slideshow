#!/bin/bash
set -euo pipefail

APP_DIR="/home/blueroom/slideshow"
BASE_PATH="/blueroom"
APP_URL="http://127.0.0.1:5001${BASE_PATH}/"
APP_HEALTH="http://127.0.0.1:5001${BASE_PATH}/api/status"
APP_LOG="/tmp/occnjbr-app.log"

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

# ── Force audio output to HDMI ──
# Pi4 has two HDMI ports: card 0 = HDMI0, card 1 = HDMI1.
# We try both so it works regardless of which port the TV is on.
if command -v amixer >/dev/null 2>&1; then
  # Unmute analog controls (harmless even when using HDMI)
  amixer -q sset Master 100% unmute 2>/dev/null || true
  amixer -q sset PCM 100% unmute 2>/dev/null || true
  # Unmute HDMI outputs — the control name varies by OS/driver
  for card in 0 1 2; do
    amixer -c "$card" -q sset HDMI 100% unmute 2>/dev/null || true
    amixer -c "$card" -q sset 'HDMI 0' 100% unmute 2>/dev/null || true
    amixer -c "$card" -q sset 'HDMI 1' 100% unmute 2>/dev/null || true
  done
fi

# If PulseAudio or PipeWire is running, set the default sink to HDMI
if command -v pactl >/dev/null 2>&1; then
  HDMI_SINK=$(pactl list short sinks 2>/dev/null | grep -i hdmi | head -1 | awk '{print $2}')
  if [ -n "${HDMI_SINK:-}" ]; then
    pactl set-default-sink "$HDMI_SINK" 2>/dev/null || true
    pactl set-sink-volume "$HDMI_SINK" 100% 2>/dev/null || true
    pactl set-sink-mute "$HDMI_SINK" 0 2>/dev/null || true
  fi
fi

# If wpctl (PipeWire/WirePlumber) is available, prefer HDMI and unmute + max volume
if command -v wpctl >/dev/null 2>&1; then
  HDMI_WP_SINK=$(wpctl status 2>/dev/null | awk '
    /Sinks:/ { in_sinks=1; next }
    /Sources:/ { in_sinks=0 }
    in_sinks && /HDMI/ {
      for (i = 1; i <= NF; i++) {
        if ($i ~ /^[0-9]+\.$/) {
          sub(/\.$/, "", $i)
          print $i
          exit
        }
      }
    }
  ')
  if [ -n "${HDMI_WP_SINK:-}" ]; then
    wpctl set-default "$HDMI_WP_SINK" 2>/dev/null || true
  fi
  wpctl set-volume @DEFAULT_AUDIO_SINK@ 1.0 2>/dev/null || true
  wpctl set-mute @DEFAULT_AUDIO_SINK@ 0 2>/dev/null || true
fi

# ── Disable screen blanking / screensaver ──
# Without this, many Pi setups blank the screen after 10 minutes
if command -v xset >/dev/null 2>&1; then
  xset s off 2>/dev/null || true         # disable screensaver
  xset -dpms 2>/dev/null || true         # disable DPMS (energy star)
  xset s noblank 2>/dev/null || true     # don't blank the screen
fi
# Wayland equivalent (wlr-based compositors)
export WLR_IDLE_TIMEOUT=0

# Chromium's native Wayland surfaces are drawn by the compositor, which has no
# idle-hide option; run through XWayland instead so unclutter-xfixes can hide
# the cursor via the X11 XFixes extension.
if command -v unclutter-xfixes >/dev/null 2>&1; then
  unclutter-xfixes --timeout 1 --jitter 1 &
fi

exec /usr/bin/chromium \
  --kiosk \
  --password-store=basic \
  --noerrdialogs \
  --disable-infobars \
  --disable-session-crashed-bubble \
  --autoplay-policy=no-user-gesture-required \
  --ozone-platform=x11 \
  --ignore-gpu-blocklist \
  --enable-gpu-rasterization \
  --enable-zero-copy \
  --enable-accelerated-video-decode \
  --disable-renderer-backgrounding \
  --disable-backgrounding-occluded-windows \
  --disable-background-media-suspend \
  --disable-hang-monitor \
  "$APP_URL"
