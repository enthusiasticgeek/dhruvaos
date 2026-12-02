#!/usr/bin/env python3
"""Latency + deadline behaviour under a heavy WiFi/TLS/SD load.

    python3 test/realhw_load_bench.py build/dhruva_real_hw.img

Starts the latency probe (kernel/app/rtprobe.vani), then runs one full
`kernelupload net` of the given image WITHOUT --activate (the inactive
slot is rewritten and verified, nothing changes for the next boot):
WiFi RX at full rate, TLS 1.3 decrypt, SHA-256, SD writes. Then prints
`latency show` and the deadline lines of `diagnose`.
"""
import os
import subprocess
import sys
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOG = os.path.expanduser("~/dhruva_uart.log")
HOST = "192.168.1.239"


def send(cmd):
    subprocess.run([sys.executable, os.path.join(REPO, "test", "realhw_probe.py"), cmd, "0"], check=True,
                   capture_output=True)


def wait_for(off, needle, timeout):
    end = time.time() + timeout
    while time.time() < end:
        with open(LOG, "rb") as f:
            f.seek(off)
            data = f.read().decode(errors="replace")
        if needle in data:
            return data
        time.sleep(1)
    return None


def grab(cmd, until, keep):
    off = os.path.getsize(LOG)
    send(cmd)
    data = wait_for(off, until, 30) or ""
    return [l for l in data.replace("\r", "").splitlines() if any(k in l for k in keep)]


def main():
    img = sys.argv[1]
    send("latency start 10")
    time.sleep(2)
    off = os.path.getsize(LOG)
    send("kernelupload net")
    if not wait_for(off, "waiting for the uploader", 20):
        sys.exit("board did not arm kernelupload net")
    t0 = time.time()
    r = subprocess.run([sys.executable, os.path.join(REPO, "test", "kernel_upload_net.py"), HOST, img],
                       capture_output=True, text=True, timeout=600)
    print("upload:", ((r.stdout + r.stderr).strip().splitlines() or [""])[-1], f"({time.time() - t0:.0f} s)")
    time.sleep(3)
    for l in grab("latency show", ">=2ms", ["latency probe:", "worst late", "hrtimer", "FIQ tick", "<", ">="]):
        print(l)
    send("latency stop")
    for l in grab("diagnose", "uart tx queue", ["deadline", "cpu freq", "tickless", "timer tick cost"]):
        print(l[:170])


if __name__ == "__main__":
    main()
