#!/usr/bin/env python3
"""QEMU test: the constant-time scheduler (core/sched_rq.vani,
docs/HARD_REALTIME_PLAN.md step 1, 2026-12-06).

- `sched` reports the constant-time picker, consistency checks running and
  no mismatches (a missed ready-queue update would be counted there)
- 48 extra tasks (slots 14-61) are created and all run; the shell, file
  writes and the mutex-inheritance demo tasks keep working
- `sched picker linear` (the console off-switch) and back to `o1` both
  keep the system answering, still without mismatches
- the average tick cost is printed for both pickers with 62 tasks (for the
  record; QEMU timing is too noisy to assert on)

Usage: python3 test/qemu_sched_test.py build/dhruva.elf
"""
import os
import re
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import qemu_dharafs_index_eviction_test as ev  # noqa: E402


def main():
    elf = sys.argv[1]
    sd = os.path.join(tempfile.mkdtemp(prefix="sched_"), "sd.img")
    with open(sd, "wb") as f:
        f.truncate(64 * 1024 * 1024)
    q, st = ev.boot(elf, sd)
    cmd = ev.make_cmd(q, st)
    ok = True

    def check(cond, label, detail=""):
        nonlocal ok
        print(("[PASS] " if cond else "[FAIL] ") + label, flush=True)
        if not cond and detail:
            print("    " + "\n    ".join(str(detail).strip().splitlines()[-8:]))
        ok &= bool(cond)

    def sched():
        out = cmd("sched", b"timeout inserts", 20)
        m = re.search(r"consistency checks (\d+), mismatches repaired (\d+)", out)
        return out, (int(m.group(1)), int(m.group(2))) if m else (None, None)

    def tick_cost():
        out = cmd("diagnose", b"ticks (worst below)", 30)
        m = re.search(r"timer tick cost: avg (\d+) us over (\d+) ticks", out)
        return (int(m.group(1)), int(m.group(2))) if m else (None, None)

    try:
        cmd("", b"zz", 3)
        out, (checks, bad) = sched()
        check("constant-time picker" in out, "the constant-time picker runs by default", out)
        out = cmd("fault spawn 48", b"of 64", 60)
        check("created 48, running 48" in out, "48 extra tasks created and all running", out)
        out = cmd("write /schedfile hello", b"ok", 30) + cmd("cat /schedfile", b"hello", 30)
        check("hello" in out.split("cat /schedfile")[-1], "file write and read with 62 tasks", out)
        out = cmd("tasks", b"mutex 3", 20)
        check(re.search(r"\n\s*61\s", out) is not None, "`tasks` lists slot 61", out[-400:])
        time.sleep(12)   # task_e runs the consistency check every pass (10 s idle)
        a1, n1 = tick_cost()
        out, (checks, bad) = sched()
        check(checks is not None and checks > 0 and bad == 0,
              f"consistency checks run, no mismatches ({checks} checks, {bad} repaired)", out)

        out = cmd("sched picker linear", b"timeout inserts", 20)
        check("linear picker" in out, "`sched picker linear` switches (the off-switch)", out)
        out = cmd("id", b"task=", 20)
        check("uid=0" in out, "  ... and the shell still answers", out)
        time.sleep(5)
        a2, n2 = tick_cost()
        out = cmd("sched picker o1", b"timeout inserts", 20)
        check("constant-time picker" in out, "`sched picker o1` switches back", out)
        out = cmd("write /schedfile2 again", b"ok", 30) + cmd("cat /schedfile2", b"again", 30)
        check("again" in out.split("cat /schedfile2")[-1], "  ... file I/O after switching back", out)
        time.sleep(12)
        a3, n3 = tick_cost()
        out, (checks2, bad2) = sched()
        check(checks2 is not None and checks2 > checks and bad2 == 0,
              f"still no mismatches after the round trip ({checks2} checks, {bad2} repaired)", out)

        out = cmd("tasks", b"mutex 3", 20)
        check("lock assert" not in out, "no SD transfer without the DharaFS mutex (lock assertion)", out[-400:])

        def window(a_prev, n_prev, a, n):
            if None in (a_prev, n_prev, a, n) or n <= n_prev:
                return None
            return (a * n - a_prev * n_prev) / (n - n_prev)
        lin = window(a1, n1, a2, n2)
        o1 = window(a2, n2, a3, n3)
        print(f"    tick cost with 62 tasks: linear ~{lin if lin is None else round(lin, 1)} us, "
              f"constant-time ~{o1 if o1 is None else round(o1, 1)} us (QEMU, coarse)")
    finally:
        q.kill()
        q.wait()
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
