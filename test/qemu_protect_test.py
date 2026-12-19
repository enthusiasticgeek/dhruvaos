#!/usr/bin/env python3
"""Kernel protection stage 1 (2026-12-05).

* supervisor-call buffer checks: the SD read call refuses buffers in
  another task's stack region and in kernel code (`fault uaccess`);
* privilege raising after boot is reserved to the shell and sshd: another
  task cannot make itself root (`fault credraise`);
* kernel code is fingerprinted at boot and re-checked;
* `incident` gathers protection counters, crash records, black box,
  security log and profile; the refusals are audited;
* a protection fault is explained (`fault kprot`: a task writing the
  read-only credential table -> "permission fault ... WRITE to credential
  table"); this halts the guest, so it runs last.

Usage: python3 test/qemu_protect_test.py build/dhruva.elf
"""
import os
import re
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import qemu_dharafs_index_eviction_test as ev  # noqa: E402


def main():
    elf = sys.argv[1]
    sd = os.path.join(tempfile.mkdtemp(prefix="protecttest_"), "sd.img")
    with open(sd, "wb") as f:
        f.truncate(64 * 1024 * 1024)
    ok = True

    def check(cond, label, detail=""):
        nonlocal ok
        print(("[PASS] " if cond else "[FAIL] ") + label, flush=True)
        if not cond and detail:
            print("    " + "\n    ".join(str(detail).strip().splitlines()[-10:]))
        ok &= bool(cond)

    q, st = ev.boot(elf, sd)
    cmd = ev.make_cmd(q, st)

    def c(line, until=b"\n", sec=30):
        return cmd(line, until, sec) + cmd("", b"zz", 1)

    try:
        cmd("", b"zz", 5)
        log = st["buf"].decode(errors="replace")
        check("INTEGRITY: kernel code fingerprinted" in log, "boot: kernel code fingerprinted")
        check("guard page inside the heap region: unmapped, block usable (PASS)" in log, "boot: guard page inside the heap region (section split on demand)")
        out = c("fault uaccess", b"fault uaccess:")
        check("both refused" in out, "SD read call refuses another task's stack and kernel code as buffers", out)
        out = c("fault credraise", b"fault credraise:", 30)
        check("could NOT raise" in out, "a task other than shell/sshd cannot make itself root", out)
        out = c("id", b"task=")
        check("uid=0" in out, "the shell itself is unaffected (still root)", out)
        out = c("incident", b"end of incident report", 90)
        check("privilege raising locked to shell/sshd: yes" in out, "incident: lockdown reported", out)
        check("syscall buffer refusals: 2" in out and "kernel code / read-only data" in out, "incident: refusals counted, last one explained (kernel code)", out)
        check("code integrity:" in out and "0 changes detected" in out, "incident: code integrity status", out)
        check("==== crash records" in out and "==== black box" in out and "==== security log" in out and "==== memory / stacks / network" in out,
              "incident: all sections present", out)
        check("UACCESS_DENIED" in out and "CAP_DENIED" in out, "refusals are in the security log", out)
        # 2026-12-05: CONFIG_MAX_TASKS (64 on rpi1): far more than 16 tasks
        out = c("fault spawn 47", b"of 64", 60)   # 2026-12-18: 47 -- task_health (the watchdog supervisor) took a slot
        check("created 47, running 47" in out and "highest slot 63" in out, "47 extra tasks created and all running, up to the last slot (task slots beyond 16)", out)
        out = c("id", b"task=")
        check("uid=0" in out, "  ... and the shell still answers", out)
        # 2026-12-05: the heap has its own region; the boot self-test put a guard page inside it
        out = c("heap", b"sections split for guard pages", 20) + c("", b"zz", 2)
        m = re.search(rb"region: 0x01B00000 \+ (\d+) MB.*?split for guard pages:\s*(\d+)", out.encode() if isinstance(out, str) else out, re.S)
        check(m is not None and int(m.group(1)) == 32 and int(m.group(2)) > 0, "heap at its own region (32 MB) and guard pages installed inside it", out)
        out = c("fault kprot", b"cause:", 30)
        check("permission fault (protected memory), WRITE to credential table (read-only to tasks), by task 5" in out,
              "protection fault explained: kind, write, region, task",
              "\n".join(l for l in out.splitlines() if "FATAL" in l or "cause:" in l or "fault kprot" in l or "Abort" in l) or out)
    finally:
        if os.environ.get("PROTECT_GUESTLOG"):   # full guest output, for diagnosis
            with open(os.environ["PROTECT_GUESTLOG"], "wb") as f:
                f.write(st["buf"])
        q.kill()
        q.wait()
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
