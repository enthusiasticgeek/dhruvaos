#!/usr/bin/env python3
"""Differential QEMU test: two stage0 builds must behave identically.

2026-12-01, written for the port of stage0 from C to vani: boots a
REFERENCE stage0 and a CANDIDATE stage0 on byte-identical card images,
for each scenario below, and requires
  - the same decisions on the console (every "stage0:" line, in order), and
  - byte-identical slot-state blocks (9216/9217) afterwards.
Scenarios cover the whole decision table: a first boot, a normal
reboot (attempt counter), the bootlimit fallback, bootlimit with the
other slot not ready, a corrupt active slot (immediate fallback / halt),
generation ordering between the two record copies, an invalid record
copy, an invalid recorded length, and slot B active.

Usage: python3 test/qemu_stage0_diff_test.py <ref stage0.elf> <cand stage0.elf> <kernel.img>
"""
import hashlib
import re
import os
import select
import subprocess
import sys
import tempfile
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "test"))
import kernel_slot_layout as ksl  # noqa: E402
import phase4_milestone as p4  # noqa: E402


def make_image(path, kernel, recs, corrupt_a=False, raw_b=None):
    """recs: list of (block, dict) slot-state records to write."""
    with open(path, "wb") as f:
        f.truncate(64 * 1024 * 1024)
    data = open(kernel, "rb").read()
    with open(path, "r+b") as f:
        for base in (ksl.SLOT_A_BASE_BLOCK, ksl.SLOT_B_BASE_BLOCK):
            f.seek(base * ksl.BLOCK_SIZE)
            f.write(data)
        if corrupt_a:
            f.seek(ksl.SLOT_A_BASE_BLOCK * ksl.BLOCK_SIZE + 8192)
            f.write(bytes((i * 37 + 11) & 0xFF for i in range(4096)))
        for block, fields in recs:
            ksl.write_block(f, block, ksl.pack_state(**fields))
        if raw_b is not None:
            ksl.write_block(f, ksl.SLOT_STATE_BLOCK_B, raw_b)


def boot(stage0, img, secs):
    q = subprocess.Popen([p4.QEMU_BIN, "-M", p4.MACHINE, "-nographic", "-kernel", stage0,
                          "-drive", f"file={img},if=sd,format=raw,cache=writethrough"],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    buf = b""
    end = time.time() + secs
    stop_after = None   # byte offset of the end marker once seen
    while time.time() < end:
        r, _, _ = select.select([q.stdout], [], [], 0.5)
        if r:
            ch = q.stdout.read1(4096)
            if not ch:
                break
            buf += ch
        if stop_after is None:
            for m in (b"BOOT DIAG: kernel_main entry", b"FATAL, halting"):
                i = buf.find(m)
                if i >= 0:
                    stop_after = i
                    end = min(end, time.time() + 3)
        # 2026-12-04: keep reading until the marker's line is complete --
        # stopping at the marker itself cut "FATAL, halting (code=...)" at
        # whatever byte the pipe chunk ended on, so two identical stage0
        # builds could compare different.
        if stop_after is not None and b"\n" in buf[stop_after:]:
            break
    q.kill()
    q.wait()
    return buf.decode(errors="replace")


def stage0_lines(out):
    # 2026-12-04: stage0 prints its load / SHA-256 times ("us=0x...");
    # those differ on every boot, so they are masked -- the decisions are
    # what must match, not the clock.
    lines = [l.strip() for l in out.replace("\r", "").splitlines() if l.strip().startswith("stage0:")]
    return [re.sub(r"us=0x[0-9A-Fa-f]+", "us=<t>", l) for l in lines]


def slot_blocks(img):
    with open(img, "rb") as f:
        f.seek(ksl.SLOT_STATE_BLOCK_A * ksl.BLOCK_SIZE)
        return f.read(2 * ksl.BLOCK_SIZE)


def main():
    ref, cand, kernel = sys.argv[1], sys.argv[2], sys.argv[3]
    data = open(kernel, "rb").read()
    sha = hashlib.sha256(data).digest()
    n = len(data)
    A, B = ksl.SLOT_STATE_BLOCK_A, ksl.SLOT_STATE_BLOCK_B

    def rec(**kw):
        base = dict(generation=5, active_slot=0, preferred_slot=0, attempt_count=0, bootlimit=3,
                    slot_a_ready=1, slot_b_ready=1, slot_a_len=n, slot_b_len=n,
                    slot_a_sha256=sha, slot_b_sha256=sha)
        base.update(kw)
        return base

    scenarios = [
        ("first boot from A", dict(recs=[(A, rec())])),
        ("normal reboot: attempt 1 -> 2", dict(recs=[(A, rec(attempt_count=1))])),
        ("bootlimit exceeded -> fall back to B", dict(recs=[(A, rec(attempt_count=3))])),
        ("bootlimit exceeded, B not ready -> retry A", dict(recs=[(A, rec(attempt_count=3, slot_b_ready=0))])),
        ("corrupt A -> immediate fallback to B", dict(recs=[(A, rec())], corrupt_a=True)),
        ("corrupt A, B not ready -> halt", dict(recs=[(A, rec(slot_b_ready=0))], corrupt_a=True)),
        ("newer copy in block B wins", dict(recs=[(A, rec(generation=5)), (B, rec(generation=9, active_slot=1))])),
        ("block B copy invalid -> A used", dict(recs=[(A, rec(generation=7))], raw_b=b"\x00" * 100 + b"junk" * 103)),
        ("invalid recorded length -> halt", dict(recs=[(A, rec(slot_a_len=0, slot_b_ready=0))])),
        ("slot B active", dict(recs=[(A, rec(active_slot=1))])),
        ("clean reboot reason kept", dict(recs=[(A, rec(last_reset_reason=1))])),
    ]
    tmp = tempfile.mkdtemp(prefix="s0diff_")
    results = []
    for name, spec in scenarios:
        outs = []
        for tag, elf in (("ref", ref), ("cand", cand)):
            img = os.path.join(tmp, f"{tag}.img")
            make_image(img, kernel, **spec)
            out = boot(elf, img, 150)
            outs.append((stage0_lines(out), slot_blocks(img), out))
        same_lines = outs[0][0] == outs[1][0]
        same_blocks = outs[0][1] == outs[1][1]
        detail = ""
        if not same_lines:
            detail = "ref:\n  " + "\n  ".join(outs[0][0]) + "\ncand:\n  " + "\n  ".join(outs[1][0])
        elif not same_blocks:
            detail = "slot-state blocks differ"
        results.append((name, same_lines and same_blocks and len(outs[0][0]) > 2, detail))
        print(("[PASS] " if results[-1][1] else "[FAIL] ") + name + f" ({len(outs[0][0])} stage0 lines)", flush=True)
        if not results[-1][1]:
            print("   ", detail.replace("\n", "\n    "))
    ok = all(g for _, g, _ in results)
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
