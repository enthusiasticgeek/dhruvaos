#!/usr/bin/env bash
# Unattended over-the-air capture of a WPA2 GROUP KEY REKEY between the
# DhruvaOS board and the AP, to root-cause why the AP rejects the board's
# Group Key 2/2 (real HW: AP deauth reason 16 / 7 after a rekey).
#
# IMPORTANT: this PC's only network is the same USB WiFi dongle the capture
# needs. While capturing (up to MAX_MIN minutes) the PC is OFFLINE -- no
# remote access (WireGuard/SSH/RDP), no internet, and Claude can't act.
# Everything below therefore runs on its own; on ANY exit (done, timeout,
# Ctrl-C, error) the trap restores the dongle to managed mode and waits for
# the PC to be back online.
#
# What it does:
#   1. monitor mode on the AP's channel (11) via test/wifi_sniff.sh, tcpdump
#   2. makes the board re-join (UART `wifi drop`, automatic re-join; falls
#      back to `wifi join`) so the capture holds the 4-way handshake --
#      needed later to decrypt the (encrypted) Group Key 2/2 frames
#   3. waits for the AP's group rekey (seen roughly hourly) in the board's
#      UART log, then 90 s more for the AP's retries / deauth
#   4. stops, restores networking, saves ~/dhruva_rekey_<time>.pcap
#
# Usage:   sudo ./test/capture_rekey.sh [max_minutes]     (default 120)
# Progress: ~/dhruva_rekey_capture.log
set -uo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
USER_NAME="${SUDO_USER:-virgo}"
USER_HOME="$(getent passwd "$USER_NAME" | cut -d: -f6)"
UART_LOG="$USER_HOME/dhruva_uart.log"
CAP_LOG="$USER_HOME/dhruva_rekey_capture.log"
PCAP_SRC="$USER_HOME/dhruva_wifi_capture.pcap"
STAMP="$(date +%Y%m%d_%H%M)"
PCAP_OUT="$USER_HOME/dhruva_rekey_${STAMP}.pcap"
CHANNEL=11                      # AP c8:a7:0a:c6:dd:78 is on 2462 MHz
MAX_MIN="${1:-120}"
SNIFF="$REPO/test/wifi_sniff.sh"
IFACE="${WIFI_SNIFF_IFACE:-wlx5cf370243a37}"

log() { echo "$(date '+%H:%M:%S') $*" | tee -a "$CAP_LOG"; }
probe() { sudo -u "$USER_NAME" python3 "$REPO/test/realhw_probe.py" "$1" 0 >/dev/null 2>&1; }
uart_since() { tail -c +"$1" "$UART_LOG" | tr -d '\000'; }

if [ "$(id -u)" -ne 0 ]; then echo "run with sudo" >&2; exit 1; fi
[ -f "$UART_LOG" ] || { echo "no UART log at $UART_LOG (is the logger running?)" >&2; exit 1; }

restore() {
    log "stopping capture, restoring $IFACE to managed mode"
    "$SNIFF" stop >> "$CAP_LOG" 2>&1 || true
    for i in 1 2 3 4 5 6; do
        sleep 10
        if ping -c1 -W2 192.168.1.1 >/dev/null 2>&1; then log "network is back (router answers)"; break; fi
        log "network not back yet (try $i) -- nmcli connect again"
        nmcli device connect "$IFACE" >> "$CAP_LOG" 2>&1 || true
    done
    if [ -f "$PCAP_SRC" ]; then
        cp "$PCAP_SRC" "$PCAP_OUT" && chown "$USER_NAME:" "$PCAP_OUT"
        log "capture saved: $PCAP_OUT ($(stat -c %s "$PCAP_OUT") bytes)"
    fi
    chown "$USER_NAME:" "$CAP_LOG" 2>/dev/null || true
}
trap restore EXIT

: > "$CAP_LOG"
log "starting monitor capture on channel $CHANNEL (PC goes offline now; max $MAX_MIN min)"
"$SNIFF" start "$CHANNEL" >> "$CAP_LOG" 2>&1 || { log "capture failed to start"; exit 1; }
sleep 3

# 2. board re-join so the 4-way handshake is in the capture
MARK=$(wc -c < "$UART_LOG")
log "board: wifi drop (automatic re-join follows)"
probe "wifi drop"
joined=0
for i in $(seq 1 30); do
    sleep 2
    if uart_since "$MARK" | grep -aq "wifi join: CONNECTED"; then joined=1; break; fi
done
if [ $joined -eq 0 ]; then
    log "no automatic re-join seen -- sending wifi join"
    probe "wifi join"
    for i in $(seq 1 45); do
        sleep 2
        if uart_since "$MARK" | grep -aq "wifi join: CONNECTED"; then joined=1; break; fi
    done
fi
[ $joined -eq 1 ] && log "board re-joined (4-way handshake captured)" || log "WARNING: board did not report CONNECTED"

# 3. wait for the rekey
MARK2=$(wc -c < "$UART_LOG")
log "waiting for the AP's group rekey (up to $MAX_MIN min)"
deadline=$(( $(date +%s) + MAX_MIN * 60 ))
got=0
while [ "$(date +%s)" -lt "$deadline" ]; do
    sleep 15
    if uart_since "$MARK2" | grep -aq "group key rekey handled\|group key message REJECTED"; then got=1; break; fi
done
if [ $got -eq 1 ]; then
    log "rekey seen -- capturing 90 s more for the AP's retries / deauth"
    sleep 90
    uart_since "$MARK2" | grep -a "rekey\|DEAUTH\|re-joining\|CONNECTED" | tee -a "$CAP_LOG"
else
    log "no rekey within $MAX_MIN min"
fi
exit 0
