#!/usr/bin/env bash
# One-time SD card step for stage0-over-WiFi (`stage0 net`), 2026-11-30.
#
# Usage (card in this PC, NOT mounted, board powered off):
#     ./prep_card_stage0_ota.sh /dev/sdX
#
# Builds the current stage0 (immediate slot fallback + CMD13 fix), then runs
# test/stage0_ota_prep.py on the card: STAGE0A.IMG and STAGE0B.IMG on the
# boot partition, config.txt -> kernel=STAGE0A.IMG (padded to one sector),
# geometry table at raw block 9840. kernel.img stays as a manual fallback.
# After this, stage0 updates go over WiFi:
#     (board) stage0 net
#     (PC)    python3 test/stage0_upload_net.py 192.168.1.239 build/stage0.img
#
# Recovery if a future stage0 ever fails to boot: card in the PC, edit
# config.txt's first line back to the other STAGE0x.IMG (or kernel.img).
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LOG="$HOME/prep_card_stage0_ota_$(date +%Y%m%d_%H%M%S).log"
exec > >(tee -a "$LOG") 2>&1

if [ "$#" -ne 1 ]; then
    echo "Usage: $0 /dev/sdX" >&2
    exit 1
fi
DEV="$1"
if [ ! -b "$DEV" ]; then
    echo "ERROR: $DEV is not a block device" >&2
    exit 1
fi
if mount | grep -q "^$DEV"; then
    echo "ERROR: $DEV (or a partition) is mounted -- unmount it first:" >&2
    mount | grep "^$DEV" >&2
    exit 1
fi
SIZE=$(sudo blockdev --getsize64 "$DEV")
if [ "$SIZE" -gt $((256 * 1024 * 1024 * 1024)) ]; then
    echo "ERROR: $DEV is $SIZE bytes -- too large to be the Pi's SD card, refusing" >&2
    exit 1
fi
# must be a DhruvaOS card: kernel slot-state record magic at block 9216 or 9217
if ! sudo python3 -I "$ROOT/test/kernel_slot_layout.py" --device "$DEV" status >/dev/null 2>&1; then
    echo "ERROR: no DhruvaOS kernel slot-state record on $DEV -- is this the right card?" >&2
    exit 1
fi

echo "=== building stage0 ==="
"$ROOT/build_stage0.sh"
arm-none-eabi-objcopy -O binary "$ROOT/build/stage0.elf" "$ROOT/build/stage0.img"
ls -l "$ROOT/build/stage0.img"

echo "=== preparing $DEV ==="
sudo python3 -I "$ROOT/test/stage0_ota_prep.py" "$DEV" "$ROOT/build/stage0.img"
sudo sync
sudo blockdev --flushbufs "$DEV" || true
echo "=== done; log: $LOG ==="
echo "Put the card back in the Pi and power it on. On the board, 'stage0 status' should say: boots STAGE0A.IMG"
