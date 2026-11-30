#!/usr/bin/env bash
# Standalone over-the-air capture for a SECOND Linux PC (no DhruvaOS repo
# needed): records the DhruvaOS board's WiFi traffic, including the WPA2
# 4-way handshake and the AP's group key rekey, so the board's Group Key
# 2/2 reply can be decrypted and checked.
#
# Needs: root, iw, tcpdump, and a WiFi adapter that supports monitor mode
# (checked below). The adapter used for capture is taken off its normal
# network while capturing -- use an adapter this PC doesn't need, or
# accept that this PC's WiFi is offline until you stop.
#
# Usage:
#   sudo ./capture_rekey_2ndpc.sh <wifi-interface>     # e.g. wlan0
#   ... Ctrl-C to stop (restores the adapter to managed mode)
# Output: ./dhruva_rekey_<time>.pcap
set -uo pipefail

IFACE="${1:-}"
CHANNEL=11                       # the AP (c8:a7:0a:c6:dd:78) is on 2462 MHz
BOARD=80:1f:02:aa:14:60          # DhruvaOS board
AP=c8:a7:0a:c6:dd:78
OUT="$(pwd)/dhruva_rekey_$(date +%Y%m%d_%H%M).pcap"

if [ "$(id -u)" -ne 0 ] || [ -z "$IFACE" ]; then
    echo "usage: sudo $0 <wifi-interface>   (see: iw dev)" >&2; exit 1
fi
command -v iw >/dev/null && command -v tcpdump >/dev/null || { echo "install iw and tcpdump first" >&2; exit 1; }
PHY="phy$(iw dev "$IFACE" info | awk '/wiphy/ {print $2}')"
if ! iw phy "$PHY" info | grep -A12 "Supported interface modes" | grep -q "\* monitor"; then
    echo "$IFACE ($PHY) does not support monitor mode -- try another adapter" >&2; exit 1
fi

restore() {
    echo; echo "=== restoring $IFACE to managed mode ==="
    ip link set "$IFACE" down || true
    iw dev "$IFACE" set type managed || true
    ip link set "$IFACE" up || true
    command -v nmcli >/dev/null && { nmcli device set "$IFACE" managed yes || true; nmcli device connect "$IFACE" >/dev/null 2>&1 || true; }
    [ -f "$OUT" ] && echo "=== capture: $OUT ($(stat -c %s "$OUT") bytes) ==="
}
trap restore EXIT

command -v nmcli >/dev/null && nmcli device set "$IFACE" managed no 2>/dev/null || true
ip link set "$IFACE" down
iw dev "$IFACE" set type monitor
ip link set "$IFACE" up
iw dev "$IFACE" set channel "$CHANNEL"
iw dev "$IFACE" info | grep -E "type|channel"

# Keep everything to/from the board plus 802.11 ACK frames (an ACK carries
# only the receiver address -- needed to see whether the AP acknowledged
# the board's frames). Beacons from the AP too (rekey timing context).
FILTER="wlan host $BOARD or (type ctl subtype ack) or (wlan addr2 $AP and type mgt subtype beacon)"
echo "=== capturing on $IFACE channel $CHANNEL -> $OUT  (Ctrl-C to stop) ==="
tcpdump -i "$IFACE" -y IEEE802_11_RADIO -s0 -w "$OUT" "$FILTER"
