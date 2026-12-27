#!/usr/bin/env python3
"""Run the QEMU suite (or some tests) under instruction counting at several
-icount shifts (test/qemu_icount.sh): each shift moves where timer interrupts
land in the code, so races the normal timing never hits get their chance.
Every failure is rerun once without icount: one that also fails there is a
plain failure; one that passes there failed only under that timing -- read
its log (a race, or a test whose wall-clock window the slower shift missed).

Usage: python3 test/qemu_icount_sweep.py build/dhruva.elf [--shifts 3,5] [-j 3] [tests...]

Shifts: 2^N ns per guest instruction. On this PC N <= 1 (500-1000 MIPS) is
faster than the host can emulate: guest time falls behind the wall clock
and the tests' own wall-clock waits fail (2026-12-27: "guest up", the
network fuzzers, sshd -- nothing about the kernel). N = 2 (250 MIPS) still
misses the slowest windows (sshd's scp cleanup); 3 (125) and 5 (31) keep up.
"""
import argparse
import os
import re
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


def suite(elf, tests, jobs, logs, env_extra):
    env = dict(os.environ, **env_extra)
    cmd = [sys.executable, os.path.join(HERE, "run_qemu_suite.py"), "--elf", elf, "--logs", logs, "-j", str(jobs)] + tests
    out = subprocess.run(cmd, cwd=ROOT, env=env, capture_output=True, text=True).stdout
    failed = re.findall(r"^(?:FAIL|TIMEOUT)\s+(\S+)", out, re.M)
    summary = (re.findall(r"^\d+/\d+ passed.*$", out, re.M) or ["?"])[-1]
    return failed, summary


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("elf")
    ap.add_argument("tests", nargs="*")
    ap.add_argument("--shifts", default="3,5")
    ap.add_argument("-j", "--jobs", type=int, default=3)
    a = ap.parse_args()
    elf = os.path.abspath(a.elf)
    base = tempfile.mkdtemp(prefix="icount_sweep_")
    wrap = os.path.join(HERE, "qemu_icount.sh")
    timing_only = {}
    plain = set()
    for n in [int(x) for x in a.shifts.split(",")]:
        logs = os.path.join(base, f"shift{n}")
        failed, summary = suite(elf, a.tests, a.jobs, logs, {"DHRUVA_QEMU_BIN": wrap, "ICOUNT_SHIFT": str(n)})
        print(f"shift {n}: {summary}; failed: {' '.join(failed) or '-'}  (logs {logs})", flush=True)
        if failed:
            rl = os.path.join(base, f"shift{n}_rerun")
            refailed, rs = suite(elf, failed, a.jobs, rl, {})
            for t in failed:
                if t in refailed:
                    plain.add(t)
                else:
                    timing_only.setdefault(t, []).append(n)
            print(f"  rerun without icount: {rs}; still failing: {' '.join(refailed) or '-'}", flush=True)
    print("SUMMARY: plain failures: " + (" ".join(sorted(plain)) or "none")
          + "; failed only under icount: " + (", ".join(f"{t} (shift {'/'.join(map(str, s))})" for t, s in sorted(timing_only.items())) or "none"))
    return 1 if (plain or timing_only) else 0


if __name__ == "__main__":
    sys.exit(main())
