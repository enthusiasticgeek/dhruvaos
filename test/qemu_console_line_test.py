#!/usr/bin/env python3
"""QEMU test: console lines reach the wire whole (core/console.vani,
per-task line buffers, 2026-12-10); kernel-log lines reach DharaFS through
the lock-holder queue (services/kernlog.vani).

`fault conline 8` spawns 8 user tasks; each prints 10 lines, every line
built from 20 separate print calls with a 1-tick sleep between pieces, so
the tasks are preempted mid-line all the time. Before line buffering their
bytes interleaved ("CL[3CL[4] 0] 0 1 ..."). Every CL line must arrive
exactly as "CL[<slot>] 0 1 2 3 4 5 6 7 end", 10 per task.

Usage: python3 test/qemu_console_line_test.py build/dhruva.elf
"""
import collections
import os
import re
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import qemu_dharafs_index_eviction_test as ev  # noqa: E402

TASKS = 8
LINES = 10


def main():
    elf = sys.argv[1]
    sd = os.path.join(tempfile.mkdtemp(prefix="cl_"), "sd.img")
    with open(sd, "wb") as f:
        f.truncate(64 * 1024 * 1024)
    ok = True

    def check(cond, label, detail=""):
        nonlocal ok
        print(("[PASS] " if cond else "[FAIL] ") + label, flush=True)
        if not cond and detail:
            print("    " + "\n    ".join(str(detail).strip().splitlines()[-12:]))
        ok &= bool(cond)

    q, st = ev.boot(elf, sd)
    cmd = ev.make_cmd(q, st)
    try:
        cmd("", b"zz", 2)
        out = cmd(f"fault conline {TASKS}", b" done", 60) + cmd("", b"zz", 2)
        lines = out.replace("\r", "").split("\n")
        good = collections.Counter()
        bad = []
        for ln in lines:
            if "CL[" not in ln and not re.search(r"\b[0-7] end\b", ln):
                continue
            m = re.fullmatch(r"CL\[(\d+)\] 0 1 2 3 4 5 6 7 end", ln)
            if m:
                good[int(m.group(1))] += 1
            else:
                bad.append(ln)
        check(not bad, "no CL line split or merged with another line", "\n".join(bad[:10]))
        check(len(good) == TASKS and all(v == LINES for v in good.values()),
              f"{TASKS} tasks x {LINES} whole lines each", dict(good))
        check("fault conline: tasks 8 done" in out, "command reported all tasks", out)
        # a short command right after: output and the next reply stay intact
        out = cmd("pagetables", b"pagetables: on", 10) + cmd("", b"zz", 1)
        check("pagetables: on" in out, "console still answers normally", out)
        # 2026-12-23: a report from the tick is a note (core/irqnote.vani),
        # printed by task_e -- once per new breach, not every tick
        out = cmd("fault canary", b"fault canary:", 10) + cmd("", b"zz", 1)
        check("noted by the tick, restored -- OK" in out, "fault canary: the tick noted the breach", out)
        check(len(re.findall(r"^CANARY [0-9A-F]{8} [0-9A-F]{8}$", out.replace("\r", ""), re.M)) == 1,
              "task_e printed one CANARY line for the breach", out)
        # kernel-log lines are queued in RAM and persisted by a holder of the
        # DharaFS lock (services/kernlog.vani): QEMU has no USB device, so
        # boot logs "USB dwc2_init status" -- it must reach the card
        out = ""
        for _ in range(4):   # persisted by task_e once the boot recovery scan is done
            out = cmd("cat /logs/kernlog-0001.log", b"dwc2_init status=0x", 8) + cmd("", b"zz", 1)
            if "dwc2_init status=0x" in out:
                break
        check("[CRITICAL] USB dwc2_init status=0x" in out, "boot kernel-log line persisted through the queue", out)
    finally:
        q.kill()
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
