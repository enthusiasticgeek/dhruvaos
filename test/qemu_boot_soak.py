#!/usr/bin/env python3
"""QEMU early-boot soak: boot the kernel N times (P at once, which is the
load under which the rare 2026-12-18 SENTINEL halt showed: about 1 in 40
boots with three suite tests in parallel) and count boots that print
SENTINEL / FATAL / an abort before the boot-complete line, or never finish.

    python3 test/qemu_boot_soak.py build/dhruva.elf [boots] [parallel]

Each boot uses its own fresh SD image. Logs of bad boots are kept in a
temp directory (printed at the end).
"""
import os
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import phase4_milestone as p4  # noqa: E402

DONE = b"background recovery scan complete"


def read_until(q, marker, timeout_s):
    import select
    got = b""
    end = time.time() + timeout_s
    while marker not in got and time.time() < end:
        r, _, _ = select.select([q.stdout], [], [], 0.5)
        if r:
            ch = q.stdout.read(1)
            if not ch:
                break
            got += ch
    return got


BAD = (b"SENTINEL", b"FATAL", b"Data abort", b"Prefetch abort", b"Undefined instruction")


def one(elf, idx, logdir):
    d = tempfile.mkdtemp(prefix=f"soak{idx}_")
    sd = os.path.join(d, "sd.img")
    with open(sd, "wb") as f:
        f.truncate(64 * 1024 * 1024)
    q = subprocess.Popen([p4.QEMU_BIN, "-M", p4.MACHINE, "-nographic", "-kernel", elf,
                          "-drive", f"file={sd},if=sd,format=raw,cache=writethrough"],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    t0 = time.time()
    try:
        buf = p4._wait_for_boot_ready(q, p4.BOOT_READY_TIMEOUT_S)
        # The boot-complete line comes BEFORE multitasking starts; the 12-18
        # halt was at the first task switch after it. Keep reading until a
        # task (task_e's recovery scan) has reported, so that window is in.
        buf += read_until(q, DONE, 60)
    finally:
        q.kill()
        q.wait()
    done = p4.BOOT_MARKER in buf and DONE in buf
    bad = [m.decode() for m in BAD if m in buf]
    verdict = "ok" if done and not bad else ("BAD " + ",".join(bad) if bad else "NO-BOOT")
    if verdict != "ok":
        with open(os.path.join(logdir, f"boot{idx}.log"), "wb") as f:
            f.write(buf)
    try:
        os.unlink(sd)
        os.rmdir(d)
    except OSError:
        pass
    return idx, verdict, time.time() - t0


def main():
    elf = sys.argv[1]
    n = int(sys.argv[2]) if len(sys.argv) > 2 else 60
    par = int(sys.argv[3]) if len(sys.argv) > 3 else 3
    logdir = tempfile.mkdtemp(prefix="boot_soak_logs_")
    bad = 0
    with ThreadPoolExecutor(max_workers=par) as ex:
        for idx, verdict, secs in ex.map(lambda i: one(elf, i, logdir), range(n)):
            if verdict != "ok":
                bad += 1
            print(f"boot {idx + 1}/{n}: {verdict} ({secs:.0f} s)", flush=True)
    print(f"{n - bad}/{n} boots clean; bad-boot logs in {logdir}")
    print("PASS" if bad == 0 else "FAIL")
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
