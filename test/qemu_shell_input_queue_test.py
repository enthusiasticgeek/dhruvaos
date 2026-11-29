#!/usr/bin/env python3
"""QEMU test: shell input arriving while a command runs is queued, not lost.

Before 2026-11-29 the UART RX path had a single line buffer and DISCARDED
every byte that arrived while a line was pending or its command still ran,
so back-to-back commands (every provisioning/delivery script) lost lines.
This writes N files with commands sent in ONE burst (no waiting for any
reply), then checks every file exists with the right value.

Usage: python3 test/qemu_shell_input_queue_test.py build/dhruva.elf
"""
import os
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "test"))
import qemu_dharafs_index_eviction_test as ev  # noqa: E402

N = 8


def main() -> int:
    elf = sys.argv[1]
    sd = os.path.join(tempfile.mkdtemp(prefix="shq_"), "sd.img")
    with open(sd, "wb") as f:
        f.truncate(64 * 1024 * 1024)
    q, st = ev.boot(elf, sd)
    cmd = ev.make_cmd(q, st)
    try:
        cmd("", b"zz", 5)
        burst = "".join(f"write /q{i} burstval{i}x\r" for i in range(N))
        q.stdin.write(burst.encode())          # all at once, no waiting
        q.stdin.flush()
        cmd("", b"zz", 20)                     # let them all run
        ok_n = 0
        for i in range(N):
            out = cmd(f"cat /q{i}", f"burstval{i}x".encode(), 20)
            if f"burstval{i}x" in out:
                ok_n += 1
            elif "-v" in sys.argv:
                print(f"  /q{i}: {out[-120:]!r}")
        print(f"{ok_n}/{N} burst commands executed")
    finally:
        q.kill()
        q.wait()
    print("PASS" if ok_n == N else "FAIL")
    return 0 if ok_n == N else 1


if __name__ == "__main__":
    sys.exit(main())
