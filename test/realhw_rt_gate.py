#!/usr/bin/env python3
"""Real-time regression gate on the real board (2026-12-21).

QEMU is not cycle-accurate, so latency limits are checked on the board:
the wake-up latency probe (kernel/app/rtprobe.vani, `latency`) runs idle and
then under console load (`diagnose` every 3 s), and every metric is compared
with its limit in test/rt_thresholds.json. Exit 1 if any limit is exceeded.

    python3 test/realhw_rt_gate.py [seconds_per_phase]          # check
    python3 test/realhw_rt_gate.py [seconds_per_phase] --record  # print a
        thresholds file from this run (measured worst x margin) to stdout

Uses test/realhw_probe.py and the UART logger (~/dhruva_uart.log), like the
other realhw_* tools; never run it during `kernelupload` / stage0 net.
"""
import json
import os
import re
import subprocess
import sys
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOG = os.path.expanduser("~/dhruva_uart.log")
THRESH = os.path.join(REPO, "test", "rt_thresholds.json")


def send(cmd):
    subprocess.run([sys.executable, os.path.join(REPO, "test", "realhw_probe.py"), cmd, "0"], check=True,
                   capture_output=True)


def report(cmd):
    off = os.path.getsize(LOG)
    send(cmd)
    time.sleep(4)
    with open(LOG, "rb") as f:
        f.seek(off)
        text = f.read().replace(b"\x00", b"").decode(errors="replace").replace("\r", "")
    i = text.rfind("latency probe:")
    return text[i:] if i >= 0 else ""


def parse(rep):
    m = {}
    g = re.search(r"samples (\d+), wake lateness us: avg (\d+) min (\d+) max (\d+)", rep)
    if g:
        m["samples"], m["wake_avg_us"], m["wake_max_us"] = int(g.group(1)), int(g.group(2)), int(g.group(4))
    g = re.search(r"IRQ handler worst us:.*?whole (\d+)", rep)
    if g:
        m["irq_whole_us"] = int(g.group(1))
    g = re.search(r"masked worst us: crit section (\d+).*?uart puts (\d+)", rep)
    if g:
        m["masked_crit_us"], m["masked_uart_us"] = int(g.group(1)), int(g.group(2))
    g = re.search(r"FIQ tick gaps >= 2 ticks: (\d+), worst (\d+) us", rep)
    if g:
        m["tick_gaps"], m["tick_gap_worst_us"] = int(g.group(1)), int(g.group(2))
    g = re.search(r">=2ms (\d+)", rep)
    if g:
        m["wake_over_2ms"] = int(g.group(1))
    return m


def run_phase(secs, load):
    send("latency reset")
    send("latency start 10")
    end = time.time() + secs
    while time.time() < end:
        if load:
            send("diagnose")
        time.sleep(3)
    rep = report("latency show")
    send("latency stop")
    return rep, parse(rep)


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    record = "--record" in sys.argv
    secs = float(args[0]) if args else 30
    results = {}
    for name, load in (("idle", False), ("print_load", True)):
        rep, m = run_phase(secs, load)
        print(f"== {name} ==\n{rep.strip()}\n")
        results[name] = m
    if record:
        out = {}
        for phase, m in results.items():
            lim = {}
            for k, v in m.items():
                if k == "samples":
                    lim["samples_min"] = max(1, int(v * 0.8))
                elif k in ("tick_gaps", "wake_over_2ms"):
                    lim[k] = v + 2
                else:
                    lim[k] = int(v * 1.5) + 20
            out[phase] = lim
        print(json.dumps(out, indent=2, sort_keys=True))
        return 0
    limits = json.load(open(THRESH))
    ok = True
    for phase, m in results.items():
        for k, lim in limits.get(phase, {}).items():
            if k == "samples_min":
                v = m.get("samples")
                bad = v is None or v < lim
            else:
                v = m.get(k)
                bad = v is None or v > lim
            print(("[FAIL] " if bad else "[PASS] ") + f"{phase}.{k} = {v} (limit {lim})")
            ok &= not bad
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
