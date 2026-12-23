#!/bin/sh
# Capture the board's IPv6 router advertisements on the PC's wired port
# (2026-12-23). Read-only: no network settings are changed.
#   sudo ./test/capture_ra_eno1.sh        (log: /tmp/capture_ra_eno1.log)
IF=${1:-eno1}
LOG=/tmp/capture_ra_eno1.log
{
  echo "== $(date) capturing up to 3 router advertisements on $IF (70 s max)"
  timeout 70 tcpdump -ni "$IF" -c 3 -vv 'icmp6 and ip6[40] == 134'
  echo "== tcpdump exit $?"
  echo "== addresses on $IF:"; ip -6 addr show dev "$IF"
  echo "== NetworkManager on $IF (last 5 min):"
  journalctl -u NetworkManager --since "-5 min" --no-pager | grep -i "$IF\|ndisc\|ipv6" | tail -20
} 2>&1 | tee "$LOG"
chmod a+r "$LOG"
