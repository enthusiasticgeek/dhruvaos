#!/bin/bash
# tools/sd_add_bulk_partition.sh -- give a card flashed before 2026-12-21
# its bulk-store partition (docs/BULK_STORE.md), keeping everything on it.
#
#   sudo tools/sd_add_bulk_partition.sh /dev/sdX
#
# Cards flashed earlier have one FAT32 boot partition from block 36864 to
# the end of the card, so no space is left for the bulk store. This:
#   1. checks the card: one partition, FAT, starting at 36864 (the layout
#      flash_sd_card.sh writes) -- anything else is refused;
#   2. copies the boot partition's files to a temp directory on disk, with
#      a SHA-256 list;
#   3. rewrites the partition table (block 0 only): boot partition 256 MB
#      at the same start, bulk partition (type 0xDA) on the rest. The disk
#      identifier is kept;
#   4. formats the boot partition, copies the files back, and checks every
#      file against the list after a remount.
# Blocks 1-36863 (DharaFS, the kernel slots, stage0's table, the critical
# config) are never read or written. On the board afterwards: `bulk format`.
#
# If step 4 fails, the copied files are kept (the script prints where):
# copy them onto the boot partition by hand and the card boots again.
set -euo pipefail

BOOT_START=36864
BOOT_MB=256
export PATH="$PATH:/usr/sbin:/sbin"

DEVICE="${1:-}"
if [ -z "$DEVICE" ] || [ ! -b "$DEVICE" ]; then
    echo "usage: sudo $0 /dev/sdX   (the whole card, not a partition)" >&2
    exit 1
fi
if [ "$(id -u)" != 0 ]; then
    echo "run with sudo (it partitions and mounts the card)" >&2
    exit 1
fi
NAME="$(basename "$DEVICE")"
if [ "$(cat "/sys/block/$NAME/removable" 2>/dev/null || echo 0)" != 1 ] && [ "${FORCE_NONREMOVABLE:-0}" != 1 ]; then
    echo "$DEVICE is not a removable device -- refusing (FORCE_NONREMOVABLE=1 to override for a USB card reader that reports 0)" >&2
    exit 1
fi
if lsblk -no MOUNTPOINT "$DEVICE" | grep -qx '/'; then
    echo "$DEVICE holds the running system -- refusing" >&2
    exit 1
fi

P1="${DEVICE}1"; [ -b "$P1" ] || P1="${DEVICE}p1"
P2="${DEVICE}2"; [ -b "$P2" ] || P2="${DEVICE}p2"

DUMP="$(sfdisk --dump "$DEVICE")"
echo "$DUMP"
if echo "$DUMP" | grep -q 'type=da'; then
    echo "The card already has a bulk partition. Nothing to do (on the board: bulk info)."
    exit 0
fi
NPARTS="$(echo "$DUMP" | grep -c '^/dev/')"
LINE="$(echo "$DUMP" | grep '^/dev/' | head -1)"
START="$(echo "$LINE" | sed -n 's/.*start= *\([0-9]*\).*/\1/p')"
TYPE="$(echo "$LINE" | sed -n 's/.*type= *\([0-9a-fA-F]*\).*/\1/p')"
LABELID="$(echo "$DUMP" | sed -n 's/^label-id: *//p')"
if [ "$NPARTS" != 1 ] || [ "$START" != "$BOOT_START" ] || { [ "$TYPE" != c ] && [ "$TYPE" != b ]; }; then
    echo "Unexpected layout (want exactly one FAT32 partition at $BOOT_START; got $NPARTS partition(s), start $START, type $TYPE) -- refusing." >&2
    exit 1
fi
TOTAL="$(blockdev --getsz "$DEVICE")"
BULK_START=$((BOOT_START + BOOT_MB * 2048))
if [ "$TOTAL" -lt $((BULK_START + 2048)) ]; then
    echo "The card is too small for a bulk partition ($TOTAL sectors)." >&2
    exit 1
fi
echo
echo "Card $DEVICE: $((TOTAL / 2048)) MB. New layout: boot $BOOT_MB MB at $BOOT_START, bulk $(((TOTAL - BULK_START) / 2048)) MB at $BULK_START."
echo "Type YES (all caps) to proceed: "
read -r CONFIRM
[ "$CONFIRM" = YES ] || { echo "aborted"; exit 1; }

for part in "$DEVICE"?*; do umount "$part" 2>/dev/null || true; done

WORK="$(mktemp -d /var/tmp/dhruva_bootfiles_XXXXXX)"
MNT="$WORK/mnt"
mkdir -p "$MNT" "$WORK/files"
echo "=== Copying the boot partition's files to $WORK/files ==="
mount -o ro "$P1" "$MNT"
USED_KB="$(du -sk "$MNT" | cut -f1)"
if [ "$USED_KB" -gt $((BOOT_MB * 1024 * 9 / 10)) ]; then
    umount "$MNT"
    echo "The boot partition holds ${USED_KB} KB -- more than fits in $BOOT_MB MB. Refusing." >&2
    exit 1
fi
cp -a "$MNT/." "$WORK/files/"
(cd "$WORK/files" && find . -type f -print0 | sort -z | xargs -0 sha256sum) > "$WORK/SHA256SUMS"
umount "$MNT"
echo "$(wc -l < "$WORK/SHA256SUMS") files, ${USED_KB} KB"

echo "=== Rewriting the partition table (block 0 only) ==="
sfdisk --wipe never --wipe-partitions never --no-reread "$DEVICE" <<EOF_SFDISK
label: dos
label-id: ${LABELID}
start=${BOOT_START}, size=$((BOOT_MB * 2048)), type=c
start=${BULK_START}, type=da
EOF_SFDISK
blockdev --rereadpt "$DEVICE" || partprobe "$DEVICE" || true
udevadm settle
for _ in $(seq 1 50); do [ -b "$P1" ] && break; sleep 0.2; done
P2="${DEVICE}2"; [ -b "$P2" ] || P2="${DEVICE}p2"

echo "=== Formatting the boot partition and copying the files back ==="
mkfs.vfat -F 32 "$P1"
mount "$P1" "$MNT"
cp -a "$WORK/files/." "$MNT/"
sync
umount "$MNT"
blockdev --flushbufs "$DEVICE"
mount -o ro "$P1" "$MNT"
if (cd "$MNT" && sha256sum --quiet -c "$WORK/SHA256SUMS"); then
    umount "$MNT"
    rm -rf "$WORK"
    echo
    sfdisk --dump "$DEVICE"
    echo
    echo "Done: every boot file verified after a remount. Put the card back, boot, then on the board: bulk format"
else
    umount "$MNT" || true
    echo "VERIFY FAILED: the files are kept in $WORK/files -- copy them onto $P1 by hand." >&2
    exit 1
fi
