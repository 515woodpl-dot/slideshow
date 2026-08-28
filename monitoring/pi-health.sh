#!/usr/bin/env bash
# Sample board health and emit ONE line to the journal (tag: pi-health).
# Journald storage is persistent on this box, so the history survives reboots:
#   journalctl -t pi-health                # full timeline
#   journalctl -t pi-health -b -1          # the run-up to the last crash
#   journalctl -t pi-health --since -2h -o cat
set -u
PATH=/usr/bin:/bin:/usr/local/bin

temp=$(vcgencmd measure_temp 2>/dev/null | grep -oE '[0-9.]+' | head -1)
volt=$(vcgencmd measure_volts core 2>/dev/null | grep -oE '[0-9.]+' | head -1)
thr_raw=$(vcgencmd get_throttled 2>/dev/null | grep -oE '0x[0-9a-fA-F]+')
thr=$((thr_raw))

flags=""
(( thr & 0x1 ))     && flags+="UV-now "
(( thr & 0x2 ))     && flags+="FreqCap-now "
(( thr & 0x4 ))     && flags+="Throttled-now "
(( thr & 0x8 ))     && flags+="SoftTempLimit-now "
(( thr & 0x10000 )) && flags+="UV-since-boot "
(( thr & 0x20000 )) && flags+="FreqCap-since-boot "
(( thr & 0x40000 )) && flags+="Throttled-since-boot "
(( thr & 0x80000 )) && flags+="SoftTempLimit-since-boot "
[ -z "$flags" ] && flags="ok"

read -r l1 l5 l15 _ < /proc/loadavg
read -r _ mt mf ma < <(free -m | awk '/^Mem:/{print $1,$2,$3,$7}')
swap_used=$(free -m | awk '/^Swap:/{print $3}')
uptime_s=$(cut -d. -f1 /proc/uptime)

msg="temp=${temp}C volt=${volt}V throttled=${thr_raw} [${flags% }] load=${l1}/${l5}/${l15} mem_used=${mt}M/avail=${ma}M swap_used=${swap_used}M up=${uptime_s}s"

# Escalate log priority if anything is actually wrong right now.
if (( thr & 0xF )) || awk "BEGIN{exit !(${temp:-0} >= 80)}"; then
  logger -t pi-health -p daemon.warning "$msg"
else
  logger -t pi-health -p daemon.info "$msg"
fi
