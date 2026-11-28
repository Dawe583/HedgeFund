#!/bin/bash
# Pi4 desk watchdog. The pgrep pattern must not match this script's own
# command line — the bracket trick makes the pattern literally absent.
export PATH="/home/dawe/.local/bin:/usr/local/bin:/usr/bin:/bin"
pgrep -f "[t]rading.desk.runner" >/dev/null 2>&1 && exit 0
# dead or never started: launch detached, log rotation by append
nohup /home/dawe/HedgeFund/scripts/pi-run-desk.sh >/dev/null 2>&1 &
exit 0
