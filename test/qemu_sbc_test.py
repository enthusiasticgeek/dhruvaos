#!/usr/bin/env python3
"""QEMU test: the Bluetooth SBC/mSBC codec (vendor/sbc) in the kernel
(2026-12-13). `sbc test` encodes and decodes 40 frames of the package's
integer test signal for SBC (44.1 kHz joint stereo, bitpool 53) and mSBC,
and checks the frame digest equals the host (x86) build's and the round-trip
SNR. `sbc bench` must report both timings.

Usage: python3 test/qemu_sbc_test.py build/dhruva.elf
"""
import os
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "test"))
import qemu_dharafs_index_eviction_test as ev  # noqa: E402


def main() -> int:
    elf = sys.argv[1]
    sd = os.path.join(tempfile.mkdtemp(prefix="sbc_"), "sd.img")
    with open(sd, "wb") as f:
        f.truncate(64 * 1024 * 1024)
    ok = True

    def check(cond, label):
        nonlocal ok
        print(("[PASS] " if cond else "[FAIL] ") + label, flush=True)
        ok &= bool(cond)

    q, st = ev.boot(elf, sd)
    cmd = ev.make_cmd(q, st)
    try:
        out = cmd("sbc test", b"sbc test: PASS\n", 300)
        print(out.strip())
        check("sbc test: PASS" in out and out.count("(= host build)") == 2, "sbc test: both digests equal the host build, SNR ok")
        out = cmd("sbc bench", b"sbc bench: done", 600)
        print(out.strip())
        check(out.count("of real time") == 4, "sbc bench reports 4 timings")
    finally:
        q.kill()
        q.wait()
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
