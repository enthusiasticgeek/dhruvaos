#!/usr/bin/env python3
"""QEMU test: per-task page tables with ASIDs (arch/armv6/pagetables.vani,
docs/HARD_REALTIME_PLAN.md step 6a) and pageable memory for best-effort
tasks (core/pmem.vani, step 6b).

Boot 1 (page tables on, the default):
  - `pagetables` reports them on
  - 20 spawned user tasks (slots above 14, which ARM domains never covered)
    run with their stacks in their own regions (task_spawn_usr, SWI #16)
  - `fault xregion`: a spawned task's own buffer is accepted by a
    supervisor call; another spawned task's region and sshd's are refused
  - `fault uaccess` (the older probe) still refuses
  - `pagetables off` is stored
  - `fault xwrite`: a store into another task's user stack takes a
    permission fault, decoded with both task numbers; the task is stopped
    and the system continues (fault containment); a second one too, slots
    are reused; with `fault contain off` the same fault halts the guest
Boot 2: the off-switch took effect; spawned tasks still run (heap stacks).
Boot 3 (`pagetables on` in boot 2): on again.

Usage: python3 test/qemu_pagetables_test.py build/dhruva.elf
"""
import os
import re
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import qemu_dharafs_index_eviction_test as ev  # noqa: E402


def main():
    elf = sys.argv[1]
    sd = os.path.join(tempfile.mkdtemp(prefix="pt_"), "sd.img")
    with open(sd, "wb") as f:
        f.truncate(64 * 1024 * 1024)
    ok = True

    def check(cond, label, detail=""):
        nonlocal ok
        print(("[PASS] " if cond else "[FAIL] ") + label, flush=True)
        if not cond and detail:
            print("    " + "\n    ".join(str(detail).strip().splitlines()[-8:]))
        ok &= bool(cond)

    q, st = ev.boot(elf, sd)
    cmd = ev.make_cmd(q, st)
    try:
        cmd("", b"zz", 2)
        out = (cmd("pagetables", b"\npagetables: o", 10) + cmd("", b"zz", 1))
        check("pagetables: on" in out, "page tables on by default", out)
        out = cmd("fault spawn 20", b" of 64", 60)
        m = re.search(r"created (\d+), running (\d+), highest slot (\d+)", out)
        check(m and m.group(1) == "20" and m.group(2) == "20" and int(m.group(3)) >= 25,
              "20 spawned user tasks run, slots past 14", out)
        out = cmd("fault xregion", b"fault xregion:", 30) + cmd("", b"zz", 2)
        # other tasks' console output can land anywhere in the report line,
        # even between two digits ("task 3\r\n5"): parse it with whitespace removed
        flat = re.sub(r"\s+", "", out)
        m = re.search(r"task(\d+)\(region0x([0-9A-F]+)\),othertask(\d+)\(region0x([0-9A-F]+)\)", flat)
        check(m and int(m.group(1)) >= 15 and int(m.group(2), 16) >= 0x06000000 and int(m.group(4), 16) >= 0x06000000,
              "probe and victim tasks have regions above 0x06000000", out)
        check("ownbufferaccepted,othertasks'regionsrefused--OK" in flat,
              "supervisor calls: own region accepted, another task's and sshd's refused", out)
        out = cmd("fault uaccess", b"fault uaccess:", 20) + cmd("", b"zz", 1)
        check("both refused" in out, "the older uaccess probe still refuses", out)
        # step 6b: pageable memory (core/pmem.vani)
        out = cmd("pmem lockprobe", b"lockprobe: ", 20) + cmd("", b"zz", 1)
        check("refused while holding the DharaFS mutex -- OK" in out, "pmem refuses a caller holding a lock", out)
        out = cmd("pmem test 200", b"close steps", 600) + cmd("", b"zz", 1)
        flat = re.sub(r"\s+", " ", out)
        m = re.search(r"200 pages through a 32-page window: all verified; page-ins (\d+), write-backs (\d+)", flat)
        check(m is not None and int(m.group(1)) == 400 and int(m.group(2)) == 200,
              "pmem: 200 pages through a 32-page window, all verified (400 page-ins, 200 write-backs)", out)
        out = cmd("ls /pm", b"zz", 4)
        check("/pm/" not in out, "pmem close removed every backing file", out)
        out = cmd("pagetables off", b"next boot", 20) + cmd("", b"zz", 1)
        check("ok" in out, "`pagetables off` stored", out)
        out = cmd("fault xwrite", b"fault xwrite:", 30) + cmd("", b"zz", 2)
        m = re.search(r"permission fault \(protected memory\), WRITE to task (\d+)'s user stack, by task (\d+)", out)
        check(m is not None and m.group(1) != m.group(2),
              "a store into another task's user stack takes a permission fault", out)
        # 2026-12-10 fault containment: only that task stops
        flat = re.sub(r"\s+", " ", out)
        check("task stopped, system continues" in flat and "FATAL" not in out,
              "the faulting user task is stopped, the system is not halted", out)
        out = cmd("fault contain", b"tasks stopped", 10) + cmd("", b"zz", 1)
        check("fault contain: on, tasks stopped 1" in out, "`fault contain` counts the stopped task", out)
        out = cmd("fault spawn 2", b" of 64", 30) + cmd("", b"zz", 1)
        m = re.search(r"created (\d+), running (\d+)", out)   # running counts every slot that ever ran
        check(m and m.group(1) == "2" and int(m.group(2)) >= 22, "tasks still start and run after the fault", out)
        out = cmd("fault xwrite", b"fault xwrite:", 30) + cmd("", b"zz", 2)
        check("task stopped, system continues" in re.sub(r"\s+", " ", out), "a second faulting task is stopped too", out)
        # 2026-12-18: a task started at run time runs into its own stack guard page
        out = cmd("fault stackguard", b"fault stackguard:", 30) + cmd("", b"zz", 2)
        check("faulted, task stopped, system continues -- OK" in re.sub(r"\s+", " ", out) and "FATAL" not in out,
              "a run-time task's stack overrun hits its guard page and is stopped", out)
        out = cmd("fault contain off", b"tasks stopped", 10) + cmd("", b"zz", 1)
        check("fault contain: off, tasks stopped 3" in out, "containment off-switch", out)
        out = cmd("fault xwrite", b"cause:", 30) + cmd("", b"zz", 2)
        check("FATAL: Data Abort" in out, "with containment off the same fault halts, as before", out)
    finally:
        q.kill()
        q.wait()

    q, st = ev.boot(elf, sd)
    cmd = ev.make_cmd(q, st)
    try:
        cmd("", b"zz", 2)
        out = (cmd("pagetables", b"\npagetables: o", 10) + cmd("", b"zz", 1))
        check("pagetables: off" in out, "off-switch took effect at the next boot", out)
        out = cmd("fault spawn 20", b" of 64", 60)
        m = re.search(r"created (\d+), running (\d+)", out)
        check(m and m.group(1) == "20" and m.group(2) == "20", "spawned tasks run with page tables off (heap stacks)", out)
        out = cmd("pmem test 4", b"pmem: ", 30) + cmd("", b"zz", 1)
        check("not allowed" in out, "pmem refused with page tables off", out)
        out = cmd("pagetables on", b"next boot", 20) + cmd("", b"zz", 1)
        check("ok" in out, "`pagetables on` stored", out)
    finally:
        q.kill()
        q.wait()

    q, st = ev.boot(elf, sd)
    cmd = ev.make_cmd(q, st)
    try:
        cmd("", b"zz", 2)
        out = (cmd("pagetables", b"\npagetables: o", 10) + cmd("", b"zz", 1))
        check("pagetables: on" in out, "on again after `pagetables on`", out)
    finally:
        q.kill()
        q.wait()
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
