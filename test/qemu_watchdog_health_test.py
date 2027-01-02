#!/usr/bin/env python3
"""QEMU test: the watchdog's health gate (kernel/core/health.vani, 2026-12-18).

The hardware watchdog is fed only while the priority-0 supervisor runs and
finds no hung task. Checks: the supervisor is created and sweeps; a healthy
system says so; `fault deadlock` (a task locking a mutex it already holds)
is reported as DEADLOCK, naming the task and the holder (itself), and the
verdict stands. (QEMU has no real watchdog reset: the feeding stops, the
console keeps working.)

Usage: python3 test/qemu_watchdog_health_test.py build/dhruva.elf
"""
import os
import re
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import qemu_dharafs_index_eviction_test as ev  # noqa: E402  (boot/cmd helpers)


def main():
    elf = sys.argv[1]
    sd = os.path.join(tempfile.mkdtemp(prefix="wdtest_"), "sd.img")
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
        boot = st["buf"].decode(errors="replace")
        m = re.search(r"watchdog health supervisor task id=(\d+)", boot)
        check(m is not None, f"supervisor task created (id {m.group(1) if m else '?'})")
        time.sleep(3)
        out = cmd("watchdog", b"supervisor 10 s)", 20)
        sw = re.search(r"; (\d+) sweeps, last (\d+) ticks ago", out)
        check("healthy" in out, "healthy system reported healthy")
        check(sw is not None and int(sw.group(1)) >= 2 and int(sw.group(2)) < 2000,
              f"supervisor sweeps every 500 ms ({sw.group(1) + ' sweeps, last ' + sw.group(2) + ' ticks ago' if sw else '?'})")
        # 2027-01-01 (real HW): a task spawned into a slot first used more than
        # 120 s after boot was condemned as LOCKUP at the first sweep that saw
        # it ready (the slot's progress stamp was still the boot's). Fresh
        # a task that computes without sleeping, well after 120 s.
        up = cmd("uptime", b"up ", 20)
        m = re.search(r"up (\d+):(\d+):(\d+)", up)
        secs = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3)) if m else 0
        if secs < 130:
            time.sleep(130 - secs)
        out = cmd("fault busy 3000", b" rounds", 30)
        bm = re.search(r"fault busy: task (\d+) computing.*?done, (\d+) rounds", out, re.S)
        check(bm is not None and int(bm.group(2)) > 0,
              f"a busy task spawned into a slot unused since boot, after 130 s uptime (task {bm.group(1) if bm else '?'}, {bm.group(2) if bm else '?'} rounds)"
              + ("" if bm else f": {out[-300:]!r}"))
        time.sleep(1)
        out = cmd("watchdog", b"supervisor 10 s)", 20)
        check("healthy" in out and "LOCKUP" not in out, "the new task is not condemned as LOCKUP"
              + ("" if "healthy" in out else f": {out.strip()[-300:]!r}"))
        out = cmd("fault deadlock", b"within ~8 s", 20)
        t = re.search(r"fault deadlock: task (\d+)", out)
        check(t is not None, f"deadlocking task spawned ({t.group(1) if t else '?'})")
        buf = out + cmd("", b"reset within 15 s", 25)   # make_cmd consumes the buffer: wait through it
        d = re.search(r"WATCHDOG: DEADLOCK: task (\d+) waiting for task (\d+)", buf)
        check(d is not None, "deadlock reported by the supervisor")
        check(d is not None and t is not None and d.group(1) == t.group(1) and d.group(2) == t.group(1),
              "names the task and the holder (itself)")
        out = cmd("watchdog", b"supervisor 10 s)", 20)
        check("DEADLOCK" in out, "verdict stands (`watchdog`)")
        out = cmd("id", b"task=", 20)
        check("uid=0" in out, "console still answers (QEMU: no hardware reset)")
    finally:
        q.kill()
        q.wait()
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
