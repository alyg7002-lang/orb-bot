#!/usr/bin/env bash
# Exit 0 if today's morning or close run already finished and saved, else 1.
#   bash scripts/already_ran.sh morning|close
# Every successful run commits "Bot <job> run YYYY-MM-DD HH:MM ET", so the git log is the record.
# A failed run's message ends in "(failed)" and doesn't count, so a backup trigger can retry.
# Runs started by hand (Actions -> Run workflow) don't use this check.
case "$1" in morning|close) ;; *) exit 1 ;; esac
today="$(TZ=America/New_York date +%F)"
if git log -n 100 --format=%s | grep -Eq "^Bot $1 run $today [0-9]{2}:[0-9]{2} ET$"; then
  echo "$1 run for $today already done: skipping"
  exit 0
fi
exit 1
