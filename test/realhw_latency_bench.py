#!/usr/bin/env python3
"""Wake-up latency benchmark on the real board (kernel/app/rtprobe.vani).

    python3 test/realhw_latency_bench.py [seconds_per_phase]

Phase 1 idle: `latency start 10`, wait, `latency show`.
Phase 2 print load: `latency reset`, then `diagnose` (~4 KB of output)
every 3 s, `latency show`. Prints both reports (read from the logger).
"""
import os
import subprocess
import sys
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOG = os.path.expanduser("~/dhruva_uart.log")


def send(cmd):
    subprocess.run([sys.executable, os.path.join(REPO, "test", "realhw_probe.py"), cmd, "0"], check=True,
                   capture_output=True)


def report(cmd):
    off = os.path.getsize(LOG)
    send(cmd)
    time.sleep(4)
    with open(LOG, "rb") as f:
        f.seek(off)
        lines = f.read().decode(errors="replace").replace("\r", "").splitlines()
    out, keep = [], False
    for l in lines:
        if l.startswith("latency probe:"):
            keep = True
            out = []
        if keep:
            out.append(l)
            if l.strip().startswith(">=2ms"):
                break
    return "\n".join(out)


def main():
    secs = float(sys.argv[1]) if len(sys.argv) > 1 else 30
    send("latency start 10")
    time.sleep(secs)
    print("== idle ==")
    print(report("latency show"))
    send("latency reset")
    end = time.time() + secs
    while time.time() < end:
        send("diagnose")
        time.sleep(3)
    time.sleep(2)
    print("== print load (diagnose every 3 s) ==")
    print(report("latency show"))
    send("latency stop")


if __name__ == "__main__":
    main()
