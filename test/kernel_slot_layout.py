#!/usr/bin/env python3
# Single source of truth for the A/B kernel-slot raw SD block layout
# (see the plan this came from: A/B kernel slots with UART upload and
# automatic rollback). Used both as a library (flash_sd_card.sh's
# seeding step, future kernelupload-side tooling) and as a standalone
# CLI for Phase-1 verification against a throwaway disk image, before
# any boot-path code exists at all.
#
# Block numbers and the 512-byte slot-state record layout MUST match
# kernel_main.vani's own reservation comment next to
# rtl8188cu_fw_raw_sd_base_block, and (once written) boot/stage0's own
# constants -- this file is the one place these numbers are defined;
# everywhere else just cites it.
import argparse
import hashlib
import os
import struct
import subprocess
import sys
import zlib

BLOCK_SIZE = 512

# 2026-12-04: the board's whole raw layout is defined ONCE, in
# kernel/board/rpi1/storage_layout.vani (all regions: DharaFS log,
# metadata pools, ECC/wear tables, WiFi firmware, critical config, kernel
# slots, stage0-OTA table, diagnostics). The constants below are a PC-side
# copy; tools/storage_layout_check.py fails the kernel build if they ever
# disagree with that file.
SLOT_STATE_BLOCK_A = 9216
SLOT_STATE_BLOCK_B = 9217
SLOT_SIZE_BLOCKS = 12288  # 6 MiB
SLOT_A_BASE_BLOCK = 10240
SLOT_B_BASE_BLOCK = 22528
SLOT_SIZE_BYTES = SLOT_SIZE_BLOCKS * BLOCK_SIZE

MAGIC = 0x44485342  # "DHSB"
DEFAULT_BOOTLIMIT = 3

# offset: field (little-endian throughout -- a new record with no
# existing-codebase endianness precedent to match, so pick one and
# stay consistent rather than inherit this project's mixed be/le
# history elsewhere).
#   0   u32 magic
#   4   u32 generation
#   8   u8  active_slot      (0=A, 1=B)
#   9   u8  preferred_slot
#   10  u8  last_reset_reason (0=power-on, 1=clean reboot, 2=watchdog/
#                              hang recovery, 3=auto-fallback -- task
#                              #308 follow-up, "I need unattended
#                              debugging" -- backward-compatible: an
#                              old record's zeroed reserved0 byte
#                              already decoded as 0/power-on)
#   11  u8  reserved0b
#   12  u32 attempt_count
#   16  u32 bootlimit
#   20  u8  slot_a_ready
#   21  u8  slot_b_ready
#   22  u16 reserved1
#   24  u32 slot_a_len
#   28  u32 slot_b_len
#   32  u8[32] slot_a_sha256
#   64  u8[32] slot_b_sha256
#   96  u32 crc32 (over bytes 0..95)
_STRUCT_FMT = "<IIBBBBII BBH II 32s32s I".replace(" ", "")
_STRUCT_SIZE = struct.calcsize(_STRUCT_FMT)
assert _STRUCT_SIZE == 100, _STRUCT_SIZE


def pack_state(generation, active_slot, preferred_slot, attempt_count,
               bootlimit, slot_a_ready, slot_b_ready, slot_a_len,
               slot_b_len, slot_a_sha256, slot_b_sha256,
               last_reset_reason=0):
    assert len(slot_a_sha256) == 32 and len(slot_b_sha256) == 32
    body = struct.pack(
        _STRUCT_FMT[:-1],  # everything except the trailing crc32 'I'
        MAGIC, generation, active_slot, preferred_slot, last_reset_reason, 0,
        attempt_count, bootlimit, slot_a_ready, slot_b_ready, 0,
        slot_a_len, slot_b_len, slot_a_sha256, slot_b_sha256,
    )
    crc = zlib.crc32(body) & 0xFFFFFFFF
    record = body + struct.pack("<I", crc)
    assert len(record) == _STRUCT_SIZE
    return record + b"\x00" * (BLOCK_SIZE - _STRUCT_SIZE)


def unpack_state(raw_block):
    if len(raw_block) < _STRUCT_SIZE:
        return None
    fields = struct.unpack(_STRUCT_FMT, raw_block[:_STRUCT_SIZE])
    (magic, generation, active_slot, preferred_slot, last_reset_reason, _r0b,
     attempt_count, bootlimit, slot_a_ready, slot_b_ready, _r1, slot_a_len,
     slot_b_len, slot_a_sha256, slot_b_sha256, crc) = fields
    if magic != MAGIC:
        return None
    body = raw_block[:96]
    if (zlib.crc32(body) & 0xFFFFFFFF) != crc:
        return None
    return {
        "generation": generation,
        "active_slot": active_slot,
        "preferred_slot": preferred_slot,
        "last_reset_reason": last_reset_reason,
        "attempt_count": attempt_count,
        "bootlimit": bootlimit,
        "slot_a_ready": slot_a_ready,
        "slot_b_ready": slot_b_ready,
        "slot_a_len": slot_a_len,
        "slot_b_len": slot_b_len,
        "slot_a_sha256": slot_a_sha256.hex(),
        "slot_b_sha256": slot_b_sha256.hex(),
    }


def read_block(f, block_num):
    f.seek(block_num * BLOCK_SIZE)
    data = f.read(BLOCK_SIZE)
    if len(data) < BLOCK_SIZE:
        data = data + b"\x00" * (BLOCK_SIZE - len(data))
    return data


def write_block(f, block_num, data):
    assert len(data) == BLOCK_SIZE
    f.seek(block_num * BLOCK_SIZE)
    f.write(data)


def read_slot_state(f):
    """Returns (dict, which) for whichever ping-pong copy is CRC-valid
    and has the higher generation; (None, None) if neither is valid."""
    a = unpack_state(read_block(f, SLOT_STATE_BLOCK_A))
    b = unpack_state(read_block(f, SLOT_STATE_BLOCK_B))
    if a is None and b is None:
        return None, None
    if a is None:
        return b, "B"
    if b is None:
        return a, "A"
    return (a, "A") if a["generation"] >= b["generation"] else (b, "B")


def _ensure_image_size(path, min_bytes):
    size = os.path.getsize(path) if os.path.exists(path) else 0
    if size < min_bytes:
        with open(path, "ab") as f:
            f.truncate(min_bytes)


def cmd_seed(args):
    kernel_path = args.kernel_bin
    kernel_len = os.path.getsize(kernel_path)
    if kernel_len > SLOT_SIZE_BYTES:
        print(f"ERROR: {kernel_path} is {kernel_len} bytes, exceeds "
              f"slot size {SLOT_SIZE_BYTES} bytes ({SLOT_SIZE_BYTES // (1024*1024)} MiB)",
              file=sys.stderr)
        return 1
    with open(kernel_path, "rb") as kf:
        kernel_bytes = kf.read()
    digest = hashlib.sha256(kernel_bytes).digest()

    min_size = (SLOT_B_BASE_BLOCK + SLOT_SIZE_BLOCKS) * BLOCK_SIZE
    if not args.device:
        _ensure_image_size(args.target, min_size)

    slot = getattr(args, "slot", "a")
    base_block = SLOT_A_BASE_BLOCK if slot == "a" else SLOT_B_BASE_BLOCK

    # TASK #357 real-HW follow-up (2026-10-17): seeding slot B (the
    # candidate-under-test slot) must NOT wipe slot A's own already-
    # verified record -- slot A is exactly what stage0's attempt-
    # counter/bootlimit auto-fallback needs intact to revert to if the
    # candidate in slot B hangs. Read whatever valid record is already
    # on the card first and carry its slot-A fields forward unchanged;
    # only fall back to a from-scratch generation-1 record (the
    # original single-slot-A behavior) when no valid record exists yet
    # or --slot a was asked for explicitly.
    if slot == "b":
        with open(args.target, "rb") as f:
            existing, _which = read_slot_state(f)
        if existing is None:
            print("ERROR: --slot b requires an existing valid slot-state "
                  "record (slot A must already be seeded) -- refusing to "
                  "seed B onto a fresh/corrupt card with no fallback "
                  "target.", file=sys.stderr)
            return 1
        if not existing["slot_a_ready"]:
            print("ERROR: --slot b requires slot A to be ready (the auto-"
                  "fallback target) -- current record has slot_a_ready=0.",
                  file=sys.stderr)
            return 1
        record = pack_state(
            generation=existing["generation"] + 1,
            active_slot=1, preferred_slot=existing["preferred_slot"],
            attempt_count=0, bootlimit=existing["bootlimit"],
            slot_a_ready=existing["slot_a_ready"], slot_b_ready=1,
            slot_a_len=existing["slot_a_len"], slot_b_len=kernel_len,
            slot_a_sha256=bytes.fromhex(existing["slot_a_sha256"]),
            slot_b_sha256=digest,
            last_reset_reason=0,
        )
    else:
        record = pack_state(
            generation=1, active_slot=0, preferred_slot=0,
            attempt_count=0, bootlimit=DEFAULT_BOOTLIMIT,
            slot_a_ready=1, slot_b_ready=0,
            slot_a_len=kernel_len, slot_b_len=0,
            slot_a_sha256=digest, slot_b_sha256=b"\x00" * 32,
        )
    with open(args.target, "r+b") as f:
        f.seek(base_block * BLOCK_SIZE)
        f.write(kernel_bytes)
        write_block(f, SLOT_STATE_BLOCK_A, record)
        write_block(f, SLOT_STATE_BLOCK_B, record)
        f.flush()
        os.fsync(f.fileno())

    # TASK #353 REAL-HW FOLLOW-UP (2026-10-16): found live -- a USB SD
    # reader that doesn't signal "media removed" when just the card
    # (not the whole adapter) is pulled leaves the kernel's block layer
    # with STALE cached pages for that device node, so writing then
    # reading back through the SAME page cache (even in a fresh file
    # handle -- Linux keys the page cache by device+offset, not by fd)
    # can "verify" clean while the physical card never received
    # anything. `blockdev --flushbufs` is the raw-block-device
    # equivalent of flash_sd_card.sh's own proven "unmount, remount,
    # re-read" trick (which works by dropping the FILESYSTEM's page
    # cache on unmount) -- it drops the BLOCK device's own buffer
    # cache, forcing the verification read below to actually hit
    # physical media instead of replaying what was just written.
    # Skipped for a plain disk-image file (`not args.device`): there is
    # no removable-media staleness risk for a regular file, and
    # `blockdev` doesn't apply to one anyway.
    if args.device:
        flush_status = subprocess.run(
            ["blockdev", "--flushbufs", args.target],
            capture_output=True, text=True,
        )
        if flush_status.returncode != 0:
            print(f"ERROR: blockdev --flushbufs failed ({flush_status.stderr.strip()}) -- "
                  f"cannot verify the write actually reached the card.", file=sys.stderr)
            return 1

    state_key = "slot_a_sha256" if slot == "a" else "slot_b_sha256"

    with open(args.target, "rb") as f:
        f.seek(base_block * BLOCK_SIZE)
        readback_kernel = f.read(kernel_len)
        readback_digest = hashlib.sha256(readback_kernel).digest()
        readback_state_a = unpack_state(read_block(f, SLOT_STATE_BLOCK_A))
        readback_state_b = unpack_state(read_block(f, SLOT_STATE_BLOCK_B))

    if readback_digest != digest:
        print(f"ERROR: post-write verification FAILED -- read back {len(readback_kernel)} bytes, "
              f"sha256={readback_digest.hex()}, expected {digest.hex()}. The write did NOT "
              f"actually reach the card (or this device/reader is reporting stale state -- "
              f"confirm the card is genuinely inserted and re-run). Do NOT trust this seed.",
              file=sys.stderr)
        return 1
    if readback_state_a is None or readback_state_a[state_key] != digest.hex():
        print("ERROR: slot-state block A verification FAILED after readback.", file=sys.stderr)
        return 1
    if readback_state_b is None or readback_state_b[state_key] != digest.hex():
        print("ERROR: slot-state block B verification FAILED after readback.", file=sys.stderr)
        return 1

    print(f"Seeded slot {slot.upper()} with {kernel_path} ({kernel_len} bytes, "
          f"sha256={digest.hex()}), wrote slot-state generation {readback_state_a['generation']} to "
          f"blocks {SLOT_STATE_BLOCK_A}/{SLOT_STATE_BLOCK_B}. "
          f"VERIFIED via blockdev --flushbufs + fresh readback.")
    return 0


def cmd_status(args):
    with open(args.target, "rb") as f:
        state, which = read_slot_state(f)
    if state is None:
        print("No valid slot-state record found (neither ping-pong copy "
              "has a matching magic/CRC) -- fresh/corrupt card.")
        return 1
    print(f"Valid copy: {which}  generation={state['generation']}")
    print(f"active_slot={'A' if state['active_slot'] == 0 else 'B'}  "
          f"preferred_slot={'A' if state['preferred_slot'] == 0 else 'B'}")
    print(f"attempt_count={state['attempt_count']}  bootlimit={state['bootlimit']}")
    reason_names = {0: "power-on", 1: "clean reboot", 2: "watchdog/hang recovery", 3: "auto-fallback"}
    print(f"last_reset_reason={reason_names.get(state['last_reset_reason'], state['last_reset_reason'])}")
    print(f"slot A: ready={state['slot_a_ready']} len={state['slot_a_len']} "
          f"sha256={state['slot_a_sha256']}")
    print(f"slot B: ready={state['slot_b_ready']} len={state['slot_b_len']} "
          f"sha256={state['slot_b_sha256']}")
    return 0


def cmd_verify(args):
    with open(args.target, "rb") as f:
        state, which = read_slot_state(f)
        if state is None:
            print("ERROR: no valid slot-state record.", file=sys.stderr)
            return 1
        bad = False
        for slot_name, base, ready, length, expect_hex in (
            ("A", SLOT_A_BASE_BLOCK, state["slot_a_ready"], state["slot_a_len"], state["slot_a_sha256"]),
            ("B", SLOT_B_BASE_BLOCK, state["slot_b_ready"], state["slot_b_len"], state["slot_b_sha256"]),
        ):
            if not ready:
                print(f"slot {slot_name}: not marked ready, skipping verify")
                continue
            f.seek(base * BLOCK_SIZE)
            payload = f.read(length)
            actual_hex = hashlib.sha256(payload).hexdigest()
            ok = actual_hex == expect_hex
            print(f"slot {slot_name}: len={length} expected_sha256={expect_hex} "
                  f"actual_sha256={actual_hex} {'OK' if ok else 'MISMATCH'}")
            bad = bad or not ok
    return 1 if bad else 0


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("target", help="path to a disk image file or block device")
    p.add_argument("--device", action="store_true",
                    help="target is a real block device (skip sparse-file sizing)")
    sub = p.add_subparsers(dest="cmd", required=True)

    seed_p = sub.add_parser("seed", help="write a kernel binary into a slot + slot-state record")
    seed_p.add_argument("kernel_bin", help="path to the flat kernel binary to seed")
    seed_p.add_argument("--slot", choices=["a", "b"], default="a",
                         help="which slot to seed (default: a, writes a fresh "
                              "generation-1 record). 'b' preserves the existing "
                              "slot A record as the auto-fallback target and "
                              "sets active_slot=B for testing the candidate.")

    sub.add_parser("status", help="print the current slot-state record")
    sub.add_parser("verify", help="recompute sha256 over each ready slot's stored length, compare to the recorded digest")

    args = p.parse_args()
    if args.cmd == "seed":
        return cmd_seed(args)
    if args.cmd == "status":
        return cmd_status(args)
    if args.cmd == "verify":
        return cmd_verify(args)
    return 1


if __name__ == "__main__":
    sys.exit(main())
