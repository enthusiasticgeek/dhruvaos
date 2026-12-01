#!/usr/bin/env python3
"""Deploy a kernel to the real board over WiFi and bring it back up.

    python3 test/realhw_deploy_net.py build/dhruva_real_hw.img

Steps, each confirmed in ~/dhruva_uart.log (the always-on logger is the
only serial reader; commands are sent with realhw_probe.py's send-only
mode):
  1. `kernelupload net` on the board, wait for "waiting for the uploader"
  2. test/kernel_upload_net.py <img> --activate, require "OK slot=? activated"
  3. `reboot`, wait for "background device0 probe complete" after stage0's
     "verified, jumping"
  4. `wifi join`, wait for "BOUND ip="
Exits non-zero (and says where) on the first step that does not confirm.
The board must be up with WiFi joined before step 1.
"""
import os
import subprocess
import sys
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOG = os.path.expanduser("~/dhruva_uart.log")
HOST = "192.168.1.239"


def send(cmd):
    subprocess.run([sys.executable, os.path.join(REPO, "test", "realhw_probe.py"), cmd, "0"],
                   check=True, capture_output=True)


def log_size():
    return os.path.getsize(LOG)


def wait_for(offset, needles, timeout, after=None):
    end = time.time() + timeout
    while time.time() < end:
        with open(LOG, "rb") as f:
            f.seek(offset)
            data = f.read().decode(errors="replace")
        if after is not None:
            i = data.find(after)
            data = data[i:] if i >= 0 else ""
        for n in needles:
            if n in data:
                return n, data
        time.sleep(1)
    return None, ""


def main():
    img = sys.argv[1]
    t0 = time.time()
    off = log_size()
    send("kernelupload net")
    hit, _ = wait_for(off, ["waiting for the uploader"], 20)
    if not hit:
        sys.exit("step 1: board did not arm kernelupload net")
    r = subprocess.run([sys.executable, os.path.join(REPO, "test", "kernel_upload_net.py"), HOST, img, "--activate"],
                       capture_output=True, text=True, timeout=600)
    tail = (r.stdout + r.stderr).strip().splitlines()[-1:] or [""]
    print("upload:", tail[0])
    if r.returncode != 0 or "activated" not in r.stdout + r.stderr:
        sys.exit("step 2: upload not committed/activated")
    time.sleep(2)
    off = log_size()
    send("reboot")
    hit, data = wait_for(off, ["background device0 probe complete"], 240, after="verified, jumping")
    if not hit:
        sys.exit("step 3: board did not finish booting")
    for line in data.splitlines():
        if "loading len=" in line or "active_slot=" in line:
            print("boot:", line.strip())
    time.sleep(3)
    off = log_size()
    send("wifi join")
    hit, data = wait_for(off, ["BOUND ip=", "FAIL", "failed"], 120)
    if hit != "BOUND ip=":
        sys.exit("step 4: wifi join did not bind")
    print(f"deployed and back on WiFi in {time.time() - t0:.0f} s")


if __name__ == "__main__":
    main()
