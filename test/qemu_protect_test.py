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
        out = c("fault kprot", b"cause:", 30)
        check("permission fault (protected memory), WRITE to credential table (read-only to tasks), by task 5" in out,
              "protection fault explained: kind, write, region, task", out)
    finally:
        q.kill()
        q.wait()
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
