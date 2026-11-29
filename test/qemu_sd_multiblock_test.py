#!/usr/bin/env python3
"""QEMU test: multi-block SD writes (CMD25) and the runtime SD clock switch.

`sdmb test [batch]` writes 256 blocks in the unused tail of kernel slot B,
reads each back and compares. Checks single-block (multi OFF), multi-block
(default ON, batch 16 and an odd batch 3: no block skipped or duplicated), a
re-init at 25 MHz via `sdclock`, and that DharaFS still works afterwards.

Usage: python3 test/qemu_sd_multiblock_test.py build/dhruva.elf
"""
import os
import re
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "test"))
import qemu_dharafs_index_eviction_test as ev  # noqa: E402


def main() -> int:
    elf = sys.argv[1]
    sd = os.path.join(tempfile.mkdtemp(prefix="sdmb_"), "sd.img")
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
        cmd("", b"zz", 5)
        out = cmd("sdmb status", b"fill_stalls=", 30)
        check("multi-block writes ON" in out, "multi-block writes ON by default")
        cmd("sdmb off", b"fill_stalls=", 30)
        out = cmd("sdmb test", b"fill_stalls=", 300)
        check("-> PASS" in out and "multi OFF" in out, "single-block test region write/readback")
        cmd("sdmb on", b"fill_stalls=", 30)
        out = cmd("sdmb test", b"fill_stalls=", 300)
        m = re.search(r"writes=(\d+) blocks=(\d+) failures=(\d+)", out)
        check("-> PASS" in out and m and int(m.group(1)) == 16 and int(m.group(2)) == 256 and int(m.group(3)) == 0,
              f"multi-block batch 16: PASS, 16 CMD25 writes, 0 failures ({m.groups() if m else out[-200:]!r})")
        out = cmd("sdmb test 3", b"fill_stalls=", 300)
        check("-> PASS" in out and "failures=0" in out, "multi-block batch 3 (partial last batch)")
        out = cmd("sdclock 25000000", b"self-check PASS", 120)
        check("-> OK" in out and "self-check PASS" in out, f"sdclock 25 MHz re-init + self-check ({out.strip()[-120:]!r})")
        out = cmd("sdmb test", b"fill_stalls=", 300)
        check("-> PASS" in out and "failures=0" in out, "multi-block at 25 MHz")
        cmd("write /mbfile hello_after_mb", b"ok\r\n", 60)
        out = cmd("cat /mbfile", b"hello_after_mb", 30)
        check("hello_after_mb" in out, "DharaFS write/read after the tests")
    finally:
        q.kill()
        q.wait()
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
