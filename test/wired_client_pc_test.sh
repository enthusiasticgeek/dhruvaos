#!/bin/bash
# PC side of the "wired devices behind the board" test (2026-12-23).
#
# Setup: a cable from this PC's Ethernet port to the Pi's; on the board
# `router wired on` (no gateway offered). The PC's WiFi must keep the
# default route -- this script checks that first and refuses otherwise --
# and ONE test address is routed through the board, then removed again.
#
#   sudo test/wired_client_pc_test.sh [ethernet-interface] [test-address]
#   (defaults: eno1, 1.1.1.1)
#
# Log: ~/wired_client_pc_test.log
set -u
IF=${1:-eno1}
DST=${2:-1.1.1.1}
BOARD=192.168.5.1
LOG=${SUDO_USER:+/home/$SUDO_USER}/wired_client_pc_test.log
[ -z "${SUDO_USER:-}" ] && LOG=$HOME/wired_client_pc_test.log
exec > >(tee "$LOG") 2>&1
echo "== $(date) wired client test on $IF via $BOARD to $DST"
[ "$(id -u)" -eq 0 ] || { echo "run with sudo (adds and removes one route)"; exit 1; }

def_before=$(ip route show default)
echo "default route now: $def_before"
if echo "$def_before" | grep -q " dev $IF"; then
  echo "STOP: the default route is on $IF -- fix that first (nmcli ... ipv4.never-default yes)"; exit 1
fi
nd=$(nmcli -g ipv4.never-default,ipv6.never-default connection show 'Wired connection 1' 2>/dev/null | tr '\n' ' ')
echo "$IF profile never-default (ipv4 ipv6): $nd"
if [ "$nd" != "yes yes " ]; then
  echo "STOP: the wired profile may still take the default route when the cable is in. First run:"
  echo "  nmcli connection modify \"Wired connection 1\" ipv4.never-default yes ipv6.never-default yes ipv4.route-metric 2000 ipv6.route-metric 2000"
  exit 1
fi
if ip -br link show "$IF" | grep -q "NO-CARRIER\|DOWN"; then echo "note: no cable link on $IF yet -- waiting up to 60 s for it"; fi

echo "-- link and address"
ip -br link show "$IF"
for i in $(seq 1 30); do
  addr=$(ip -4 -o addr show dev "$IF" | awk '{print $4}')
  [ -n "$addr" ] && break
  sleep 2
done
echo "address on $IF: ${addr:-none}"
[ -n "${addr:-}" ] || { echo "FAIL: no address from the board's DHCP server (is \`router wired on\` running?)"; exit 1; }
case "$addr" in 192.168.5.1[0-3]/24) echo "PASS lease from the board ($addr)";; *) echo "FAIL unexpected address $addr";; esac
if ip route show default | grep -q " dev $IF"; then echo "FAIL: a default route appeared on $IF"; else echo "PASS no default route on $IF"; fi

echo "-- the board itself"
ping -c 3 -W 2 -I "$IF" "$BOARD" && echo "PASS ping $BOARD" || echo "FAIL ping $BOARD"

echo "-- one address through the board (route added, then removed)"
ip route add "$DST/32" via "$BOARD" dev "$IF"
ip route get "$DST"
ping -c 4 -W 3 "$DST" && echo "PASS ping $DST through the board" || echo "FAIL ping $DST"
if command -v curl > /dev/null; then
  code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 10 "http://$DST/")
  [ "$code" != "000" ] && echo "PASS TCP: HTTP $code from $DST through the board" || echo "FAIL TCP to $DST"
fi
ip route del "$DST/32" via "$BOARD" dev "$IF"

def_after=$(ip route show default)
[ "$def_after" = "$def_before" ] && echo "PASS default route unchanged: $def_after" || echo "WARN default route changed: $def_after"
echo "== done (log: $LOG)"
