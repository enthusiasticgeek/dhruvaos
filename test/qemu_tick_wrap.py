#!/usr/bin/env python3
"""Tick-counter wrap test (2026-12-27): build the kernel with the scheduler
tick counter starting just below a wrap point (CONFIG_TICK_START) and run
QEMU tests against it, so every deadline, stamp and timeout crosses the
wrap in the first ~30 s instead of after 24.8 days (2^31 ms: signed
comparisons) or 49.7 days (2^32 ms: unsigned wrap, checked `+` traps).

Usage: python3 test/qemu_tick_wrap.py [--starts 2147453648,4294937296] [-j 3] [tests...]
  (no tests = the whole suite; builds go to a temp dir, build/ is untouched)
"""
import argparse
import os
import re
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("tests", nargs="*")
    ap.add_argument("--starts", default=f"{2**31 - 30000},{2**32 - 30000}")
    ap.add_argument("-j", "--jobs", type=int, default=3)
    a = ap.parse_args()
    base = tempfile.mkdtemp(prefix="tickwrap_")
    conf_src = open(os.path.join(ROOT, "config", "rpi1.conf")).read()
    bad = []
    for start in [int(x) for x in a.starts.split(",")]:
        d = os.path.join(base, f"start{start}")
        os.makedirs(d)
        conf = os.path.join(d, "rpi1.conf")
        with open(conf, "w") as f:
            f.write(conf_src + f"\nCONFIG_TICK_START={start}   # qemu_tick_wrap.py\n")
        env = dict(os.environ, CONFIG=conf, BUILD_DIR=os.path.join(d, "build"))
        b = subprocess.run(["./build.sh"], cwd=ROOT, env=env, capture_output=True, text=True)
        elf = os.path.join(d, "build", "dhruva.elf")
        if b.returncode != 0 or not os.path.exists(elf):
            print(f"start {start}: BUILD FAILED (rc {b.returncode})\n" + b.stdout[-1500:], flush=True)
            bad.append(f"build@{start}")
            continue
        out = subprocess.run([sys.executable, os.path.join(HERE, "run_qemu_suite.py"), "--elf", elf,
                              "--logs", os.path.join(d, "logs"), "-j", str(a.jobs)] + a.tests,
                             cwd=ROOT, capture_output=True, text=True).stdout
        failed = re.findall(r"^(?:FAIL|TIMEOUT)\s+(\S+)", out, re.M)
        summary = (re.findall(r"^\d+/\d+ passed.*$", out, re.M) or ["?"])[-1]
        print(f"start {start} (0x{start:08X}): {summary}; failed: {' '.join(failed) or '-'}  (logs {d}/logs)", flush=True)
        bad += [f"{t}@{start}" for t in failed]
    # genconfig writes kernel/config/config_gen.vani in the tree: put the
    # normal configuration back so the next ordinary build is not a wrap build
    subprocess.run([sys.executable, os.path.join(ROOT, "tools", "genconfig.py"), os.path.join(ROOT, "config", "rpi1.conf")], cwd=ROOT)
    print("SUMMARY: " + ("all passed" if not bad else "failed: " + " ".join(bad)))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
