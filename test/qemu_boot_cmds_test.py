#!/usr/bin/env python3
"""QEMU test: shell commands while the system is still booting (2026-12-27).

Every other test waits for the DharaFS recovery scan before it types. The
600 s `wifi ap selftest` hang (overrun supervisor, 2026-12-27) lived in the
window right after boot -- config load, kernel trial confirm, recovery
scan, compaction all running -- so this test types from the shell's FIRST
answer and keeps a mix of commands going through the first ~3 minutes:
RAM-only ones, DharaFS ones (they take the lock the background work holds),
CPU-heavy ones (SAE self-test), and task spawners. Each must answer within
its bound; no panic, FATAL, watchdog verdict or task fault anywhere.

Usage: python3 test/qemu_boot_cmds_test.py build/dhruva.elf
"""
import os
import sys
import tempfile
import threading
import time
import subprocess

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import phase4_milestone as p4  # noqa: E402
from qemu_shared_stress_test import Guest  # noqa: E402

# (command, substrings any of which ends its answer, seconds allowed).
# A write during the recovery scan is refused ("try again shortly") by
# design -- an answer, not a failure; after the scan a write must succeed
# (checked at the end).
CMDS = [
    ("uptime", ["up "], 20),
    ("tasks", ["storage:"], 30),
    ("fsstat", ["writes refused for space"], 60),
    ("write /bc/a hello", ["ok", "try again"], 60),
    ("cat /bc/a", ["hello", "(not found)"], 60),
    ("wifi ap selftest", ["ap_wpa3_self_test: "], 120),
    ("heap", ["HEAP: used="], 20),
    ("ipc selftest", ["an unmatched exit is counted", "FAIL"], 60),
    ("sched", ["constant-time picker", "linear picker"], 20),
    ("fault nap 1500", ["fault nap: asked"], 30),
    ("netstat", ["sends refused"], 30),
]
ROUNDS = 3


def boot(elf, sd):
    q = subprocess.Popen([p4.QEMU_BIN, "-M", p4.MACHINE, "-nographic", "-kernel", elf,
                          "-drive", f"file={sd},if=sd,format=raw,cache=writethrough"],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    g = Guest.__new__(Guest)
    g.q, g.buf, g.lock = q, b"", threading.Lock()
    threading.Thread(target=g._read, daemon=True).start()
    return g


def main():
    elf = sys.argv[1]
    ok = True

    def check(cond, label, detail=""):
        nonlocal ok
        print(("[PASS] " if cond else "[FAIL] ") + label, flush=True)
        if not cond and detail:
            print("    " + "\n    ".join(str(detail).strip().splitlines()[-10:]))
        ok &= bool(cond)

    sd = os.path.join(tempfile.mkdtemp(prefix="bootcmds_"), "sd.img")
    with open(sd, "wb") as f:
        f.truncate(64 * 1024 * 1024)
    g = boot(elf, sd)
    try:
        # the shell's first answer: type `uptime` until it replies
        t0 = time.time()
        first = None
        while time.time() - t0 < 120:
            if "up " in g.cmd("uptime", "up ", 3):
                first = time.time() - t0
                break
        check(first is not None, f"the shell answers during boot ({first if first is None else round(first, 1)} s after power-on)")
        scan_done_before = "recovery scan complete" in g.since(0)
        print(f"    recovery scan already complete when typing started: {scan_done_before}")
        worst = (0.0, "")
        for r in range(ROUNDS):
            for line, ends, sec in CMDS:
                m = g.mark()
                t = time.time()
                g.q.stdin.write((line + "\r").encode())
                g.q.stdin.flush()
                got = False
                while time.time() - t < sec and not got:
                    got = any(e in g.since(m)[len(line):] for e in ends)
                    time.sleep(0.1)
                dt = time.time() - t
                if dt > worst[0]:
                    worst = (dt, line)
                if not got:
                    check(False, f"round {r + 1}: `{line}` answered within {sec} s", g.since(m))
        check(ok, f"{ROUNDS} rounds x {len(CMDS)} commands from the first prompt on all answered (slowest: `{worst[1]}` {worst[0]:.1f} s)")
        # after the scan, a write must go through
        g.wait(0, "recovery scan complete", 120)
        wrote = False
        for _ in range(5):
            if "ok" in g.cmd("write /bc/b after", "ok", 30):
                wrote = True
                break
        check(wrote and "after" in g.cmd("cat /bc/b", "after", 30), "a write after the recovery scan succeeds and reads back")
        out = g.since(0)
        bad = [k for k in ("panic", "FATAL", "WATCHDOG:", "task fault", "Data Abort", "Prefetch Abort") if k in out]
        check(not bad, f"no panic, fatal, watchdog verdict or fault during the run ({bad or 'none'})")
        check("recovery scan complete" in out, "the recovery scan completed while commands ran")
    finally:
        g.q.kill()
        g.q.wait()
        if os.environ.get("GUESTLOG_LIVE"):
            with open(os.environ["GUESTLOG_LIVE"], "wb") as lf:
                lf.write(g.buf)
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
