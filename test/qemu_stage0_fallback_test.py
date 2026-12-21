#!/usr/bin/env python3
"""QEMU test: stage0 falls back to the other slot at once when the active
slot fails verification (2026-11-30).

Seeds both kernel slots with the same kernel image, corrupts slot A's data
while its record still says ready, makes A active, and boots stage0. Expect:
  - "slot A failed verification, falling back to slot B now"
  - "verified, jumping" in the SAME boot (no halt, no watchdog round trip)
  - the persisted record: active=B, slot A ready=0, reason auto-fallback
Also checks the no-fallback case: with slot B not ready, a corrupt slot A
still halts with 0xDEAD0006 (nothing good to fall back to).

Usage: python3 test/qemu_stage0_fallback_test.py build/stage0.elf <kernel.img>
"""
import os
import select
import subprocess
import sys
import shutil
import tempfile
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "test"))
import kernel_slot_layout as ksl  # noqa: E402
import phase4_milestone as p4  # noqa: E402


def make_image(path, kernel, b_ready):
    with open(path, "wb") as f:
        f.truncate(64 * 1024 * 1024)
    data = open(kernel, "rb").read()
    import hashlib
    sha = hashlib.sha256(data).digest()
    with open(path, "r+b") as f:
        for base in (ksl.SLOT_A_BASE_BLOCK, ksl.SLOT_B_BASE_BLOCK):
            f.seek(base * ksl.BLOCK_SIZE)
            f.write(data)
        # corrupt slot A's payload (record still says ready + old SHA)
        f.seek(ksl.SLOT_A_BASE_BLOCK * ksl.BLOCK_SIZE + 8192)
        f.write(os.urandom(4096))
        rec = ksl.pack_state(generation=5, active_slot=0, preferred_slot=0, attempt_count=0,
                             bootlimit=3, slot_a_ready=1, slot_b_ready=1 if b_ready else 0,
                             slot_a_len=len(data), slot_b_len=len(data),
                             slot_a_sha256=sha, slot_b_sha256=sha)
        ksl.write_block(f, ksl.SLOT_STATE_BLOCK_A, rec)


def boot(stage0, img, secs):
    q = subprocess.Popen([p4.QEMU_BIN, "-M", p4.MACHINE, "-nographic", "-kernel", stage0,
                          "-drive", f"file={img},if=sd,format=raw,cache=writethrough"],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    buf = b""
    end = time.time() + secs
    while time.time() < end:
        r, _, _ = select.select([q.stdout], [], [], 0.5)
        if r:
            ch = q.stdout.read1(4096)
            if not ch:
                break
            buf += ch
            if b"boot: kernel_main entry" in buf or b"FATAL, halting" in buf:
                time.sleep(1)
                break
    q.kill()
    q.wait()
    return buf.decode(errors="replace")


def main():
    # 2026-12-21: the temp dir (two 11-16 MB card images) was never removed:
    # 148 runs had left 1.4 GB in /tmp (a RAM disk here) and filled it.
    tmp = tempfile.mkdtemp(prefix="s0fb_")
    try:
        return run(tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def run(tmp):
    stage0, kernel = sys.argv[1], sys.argv[2]
    results = []

    img = os.path.join(tmp, "fb.img")
    make_image(img, kernel, b_ready=True)
    out = boot(stage0, img, 120)
    fell = "slot A failed verification, falling back to slot B now" in out
    jumped = "verified, jumping" in out and "kernel_main entry" in out
    with open(img, "rb") as f:
        rec, _which = ksl.read_slot_state(f)
    rec_ok = bool(rec) and rec.get("active_slot") == 1 and rec.get("slot_a_ready") == 0 and rec.get("last_reset_reason") == 3
    results.append(("corrupt active slot A -> immediate fallback to B in the same boot", fell and jumped, out[-1500:]))
    results.append(("record persisted: active=B, A not ready, reason auto-fallback", rec_ok, repr(rec)))

    img2 = os.path.join(tmp, "nofb.img")
    make_image(img2, kernel, b_ready=False)
    out2 = boot(stage0, img2, 120)
    results.append(("corrupt A with B not ready -> still halts (0xDEAD0006)",
                    "SHA-256 mismatch" in out2 and "FATAL, halting" in out2 and "kernel_main entry" not in out2,
                    out2[-800:]))

    for name, good, detail in results:
        print(("[PASS] " if good else "[FAIL] ") + name)
        if not good:
            print("   ", "\n    ".join(detail.strip().splitlines()[-14:]))
    ok = all(g for _, g, _ in results)
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
