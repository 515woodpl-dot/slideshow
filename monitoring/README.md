# Pi board-health monitoring

Forensic telemetry for the `blueroom` Pi's intermittent full-system freezes
(prime suspect: 5V supply undervoltage). The systemd hardware watchdog reboots
on a hang but records nothing; this sampler fills that gap.

## What it does

`pi-health.timer` runs `pi-health.sh` every 60s. Each run logs one line to the
journal under syslog tag `pi-health`: SoC temp, core voltage, `vcgencmd
get_throttled` raw + decoded flags (under-voltage / freq-cap / throttled /
soft-temp-limit, both live and sticky-since-boot), load average, memory
used/available, swap used, uptime seconds. Priority escalates to `warning` when
a live throttle bit is set or temp >= 80 C.

Journald is configured for persistent storage on this box, so the trail
survives the reboot that follows a freeze.

## Install

    sudo cp monitoring/pi-health.sh /usr/local/bin/
    sudo cp monitoring/pi-health.service monitoring/pi-health.timer /etc/systemd/system/
    sudo systemctl daemon-reload
    sudo systemctl enable --now pi-health.timer

## Read it

    journalctl -t pi-health -f                 # live
    journalctl -t pi-health -b -1              # run-up to the most recent crash
    journalctl -t pi-health -b -1 -p warning   # just the bad moments
    journalctl -k -b -1 | grep -i undervolt    # cross-check kernel undervoltage lines

Note: this Pi has no RTC, so early-boot journal timestamps are unreliable until
timesyncd syncs. Trust the `up=<seconds>` field in the pi-health line over
absolute times right after a boot.
