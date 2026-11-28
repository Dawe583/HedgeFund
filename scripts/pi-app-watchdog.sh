#!/bin/bash
# Pi4 app watchdog — same self-match guard as the desk's.
export PATH="/home/dawe/.local/bin:/usr/local/bin:/usr/bin:/bin"
pgrep -f "[u]vicorn app.main:app" >/dev/null 2>&1 && exit 0
nohup /home/dawe/HedgeFund/scripts/pi-run-app.sh >/dev/null 2>&1 &
exit 0
