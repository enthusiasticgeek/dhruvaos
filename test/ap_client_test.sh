#!/bin/bash
# test/ap_client_test.sh -- join the board's test access point from a Linux
# PC with NetworkManager, record what happened, and ALWAYS put the PC back on
# its original WiFi network afterwards (success, failure, or the script
# being killed). Run ON THE CLIENT PC (not the PC that must keep its link),
# detached so a dropped SSH session cannot stop the revert:
#
#   sudo nohup setsid bash ap_client_test.sh <ap_ssid> <ap_passphrase> [hold_seconds] &
#   ... wait ...
#   cat /tmp/dhruva_ap_client_test.log
#
# Start the board side first: `wifi ap test <seconds>` on its console, with
# <seconds> longer than this script's whole run (about hold + 90 s).
# The passphrase is the test access point's own (`wifi ap config`), never the
# home network's: the home network is restored from the PC's saved profile.
#
# Milestone 1 (no DHCP on the board yet): the test profile has IPv4/IPv6
# disabled, so "connected" means association + the WPA2 handshake completed.
# With milestone 2, pass MODE=dhcp in the environment to request an address
# and ping the board (192.168.4.1).
set -u
SSID="${1:?ssid}"; PASS="${2:?passphrase}"; HOLD="${3:-30}"
MODE="${MODE:-l2}"
LOG=/tmp/dhruva_ap_client_test.log
PROFILE=dhruva-ap-test
IF=$(nmcli -t -f DEVICE,TYPE dev | awk -F: '$2=="wifi"{print $1; exit}')
ORIG=$(nmcli -t -f NAME,DEVICE con show --active | awk -F: -v i="$IF" '$2==i{print $1; exit}')
[ -n "$IF" ] && [ -n "$ORIG" ] || { echo "no active WiFi connection to come back to -- not starting" | tee -a "$LOG"; exit 1; }

revert() {
  nmcli con down "$PROFILE" >/dev/null 2>&1
  nmcli con delete "$PROFILE" >/dev/null 2>&1
  nmcli con up "$ORIG" ifname "$IF" >>"$LOG" 2>&1
  echo "$(date +%T) reverted to '$ORIG' (rc=$?)" >>"$LOG"
  systemctl stop dhruva-ap-revert.timer >/dev/null 2>&1
}
# backstop: even if this script dies, the PC goes back after HOLD+150 s
systemd-run --quiet --on-active=$((HOLD + 150)) --unit=dhruva-ap-revert \
  /bin/bash -c "nmcli con delete $PROFILE; nmcli con up '$ORIG' ifname $IF" >/dev/null 2>&1
trap revert EXIT INT TERM HUP

{
  echo "=== $(date) client test: ssid=$SSID iface=$IF original='$ORIG' mode=$MODE hold=$HOLD"
  nmcli dev wifi rescan ifname "$IF" >/dev/null 2>&1; sleep 6
  echo "--- scan:"; nmcli -f SSID,BSSID,CHAN,SIGNAL,SECURITY dev wifi list ifname "$IF" | grep -F -- "$SSID" || echo "(not seen in scan)"
  if [ "$MODE" = dhcp ]; then IP4="ipv4.method auto"; else IP4="ipv4.method disabled ipv6.method disabled"; fi
  nmcli con add type wifi ifname "$IF" con-name "$PROFILE" ssid "$SSID" \
    wifi-sec.key-mgmt wpa-psk wifi-sec.psk "$PASS" connection.autoconnect no $IP4 >/dev/null
  echo "--- connect:"; timeout 60 nmcli -w 50 con up "$PROFILE"; echo "con up rc=$?"
  echo "--- link:"; iw dev "$IF" link
  if [ "$MODE" = dhcp ]; then ip -4 addr show "$IF"; ping -c 3 -W 2 192.168.4.1; fi
  sleep "$HOLD"
  echo "--- link after hold:"; iw dev "$IF" link
} >>"$LOG" 2>&1
exit 0
