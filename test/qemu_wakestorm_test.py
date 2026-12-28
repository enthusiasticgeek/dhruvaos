#!/usr/bin/env python3
"""QEMU test: event-wake storm (`fault wakestorm`, app/wakestorm.vani), 2026-12-27.

dhruva_wake_task ends only an EVENT wait (task_event_wait_*); anywhere
else it leaves a token for the next one. Here 2 waker tasks wake random
targets every 1-7 ms for 20 s: 3 tasks in event waits (500 ms timeout) and
1 in plain 50 ms sleeps.
  - waits ended by a wake: thousands, and the worst wake-to-run latency far
    below the 500 ms timeout (a lost wake-up would cost ~500 ms)
  - no plain sleep came back short (the old dhruva_wake_task ended them)
  - the watchdog health gate has no verdict

Usage: python3 test/qemu_wakestorm_test.py build/dhruva.elf
"""
import os
import re
import subprocess
import sys
import tempfile
import threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import phase4_milestone as p4  # noqa: E402
from qemu_shared_stress_test import Guest  # noqa: E402

SECS = 20
REPORT = re.compile(r"wakes sent (\d+), waits ended by a wake (\d+) \(timeouts (\d+)\), worst wake-to-run (\d+) us; "
                    r"plain sleeps (\d+), shortest (\d+) us \(asked (\d+)\); health verdict (\d+)")


def main():
    elf = sys.argv[1]
    ok = True

    def check(cond, label, detail=""):
        nonlocal ok
        print(("[PASS] " if cond else "[FAIL] ") + label, flush=True)
        if not cond and detail:
            print("    " + "\n    ".join(str(detail).strip().splitlines()[-8:]))
        ok &= bool(cond)

    sd = os.path.join(tempfile.mkdtemp(prefix="wakestorm_"), "sd.img")
    with open(sd, "wb") as f:
        f.truncate(64 * 1024 * 1024)
    q = subprocess.Popen([p4.QEMU_BIN, "-M", p4.MACHINE, "-nographic", "-kernel", elf,
                          "-drive", f"file={sd},if=sd,format=raw,cache=writethrough"],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    g = Guest.__new__(Guest)
    g.q, g.buf, g.lock = q, b"", threading.Lock()
    threading.Thread(target=g._read, daemon=True).start()
    try:
        check(g.wait(0, "recovery scan complete", 180), "guest up")
        out = g.cmd(f"fault wakestorm {SECS}", "health verdict", SECS + 120)
        m = REPORT.search(out)
        check(m is not None, "the storm reports", out)
        if m:
            sent, woken, tmo, worst, sleeps, shortest, asked, verdict = (int(x) for x in m.groups())
            print(f"    sent {sent}, woken {woken}, timeouts {tmo}, worst {worst} us, sleeps {sleeps}, shortest {shortest} us")
            check(sent > 2000 and woken > 1000, f"thousands of wakes delivered (sent {sent}, waits ended by a wake {woken})")
            check(worst < 250000, f"no lost wake-up: worst wake-to-run {worst / 1000:.1f} ms (timeout 500 ms)")
            check(sleeps > 100 and shortest >= asked - 1000, f"no plain sleep came back short while woken at: shortest {shortest} us of {asked}")
            check(verdict == 0, f"health gate: no verdict ({verdict})")
    finally:
        q.kill()
        q.wait()
        if os.environ.get("GUESTLOG_LIVE"):
            with open(os.environ["GUESTLOG_LIVE"], "wb") as lf:
                lf.write(g.buf)
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
