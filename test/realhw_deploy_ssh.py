#!/usr/bin/env python3
"""Deploy a kernel to the real board over the network only -- no serial.

    python3 test/realhw_deploy_ssh.py build/dhruva_real_hw.img [--host 192.168.1.239]
    python3 test/realhw_deploy_ssh.py build/dhruva_real_hw.img --host 'fe80::...%wlan0' --host-key-alias 192.168.1.239

For a board in the field: WiFi (or the wired port) reachable, no console.
  1. `ssh root@board kernelslot status`         -- the board is up; which slot runs
  2. `ssh root@board kernelupload net reboot`   -- the session ends, the board
                                                  waits for the uploader
  3. test/kernel_upload_net.py <img> --activate -- signed upload into the other
                                                  slot; "OK slot=? activated"
  4. the board reboots by itself into the new slot, ON TRIAL: it must reach
     the network (DHCP + router) within the trial window, else it makes the
     old slot active again and reboots into it (services/update.vani)
  5. SSH back in and wait for `kernelslot status` to say "boot: confirmed"
     on the new slot -- or report that the board went back to the old one
Root logs in with key + password (SSH_ASKPASS script, as the other tools).
"""
import argparse
import os
import re
import socket
import subprocess
import sys
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CFG = os.path.expanduser("~/.config/dhruva")


def ssh(a, *cmd, timeout=180):
    env = dict(os.environ, SSH_ASKPASS=a.askpass, SSH_ASKPASS_REQUIRE="force", DISPLAY=":0")
    c = ["ssh", "-i", a.key, "-o", "IdentitiesOnly=yes", "-o", f"UserKnownHostsFile={a.known_hosts}",
         "-o", "ConnectTimeout=60", "-o", "NumberOfPasswordPrompts=1",
         *(["-o", f"HostKeyAlias={a.host_key_alias}"] if getattr(a, "host_key_alias", None) else []),
         f"root@{a.host}", *cmd]
    try:
        r = subprocess.run(c, capture_output=True, text=True, timeout=timeout, env=env, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return 124, ""
    out = "\n".join(l for l in (r.stdout + r.stderr).replace("\r", "").splitlines() if not l.lower().startswith("warning"))
    return r.returncode, out


def port_open(host, port=22, t=3.0):
    try:
        with socket.create_connection((host, port), timeout=t):
            return True
    except OSError:
        return False


def slot_of(status):
    m = re.search(r"active_slot=([AB])", status)
    return m.group(1) if m else None


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("image")
    ap.add_argument("--host", default="192.168.1.239")
    ap.add_argument("--key", default=os.path.join(CFG, "ssh_ed25519"))
    ap.add_argument("--askpass", default=os.path.join(CFG, "askpass.sh"))
    ap.add_argument("--known-hosts", default=os.path.join(CFG, "known_hosts"))
    # 2026-12-23: deploy over IPv6, e.g. --host fe80::b52a:3cb0:1c57:15f0%wlan0:
    # the board's key is stored under its IPv4 name -- look it up by that
    ap.add_argument("--host-key-alias", default=None, help="known_hosts name of the board's key (e.g. 192.168.1.239 when --host is an IPv6 address)")
    ap.add_argument("--confirm-timeout", type=int, default=1200, help="seconds to wait for the trial to confirm (or revert)")
    a = ap.parse_args()
    t0 = time.time()

    rc, st = ssh(a, "kernelslot status")
    old = slot_of(st)
    if rc != 0 or not old:
        sys.exit(f"step 1: no `kernelslot status` over SSH (rc={rc}): {st[-300:]}")
    new = "B" if old == "A" else "A"
    print(f"step 1: board up on slot {old}; the new kernel goes to slot {new}")

    rc, out = ssh(a, "kernelupload net reboot")
    if "this session ends now" not in out:
        sys.exit(f"step 2: the board did not take `kernelupload net reboot`: {out[-300:]}")
    print("step 2: the board waits for the uploader")
    time.sleep(2)

    r = subprocess.run([sys.executable, os.path.join(REPO, "test", "kernel_upload_net.py"), a.host, a.image, "--activate"],
                       capture_output=True, text=True, timeout=7500)
    last = (r.stdout + r.stderr).strip().splitlines()[-1:] or [""]
    print("step 3: upload:", last[0])
    if r.returncode != 0 or "activated" not in r.stdout + r.stderr:
        sys.exit("step 3: upload not committed/activated -- the board keeps running its current kernel")

    # the board reboots by itself: wait for SSH to go away, then come back
    end = time.time() + 60
    while time.time() < end and port_open(a.host):
        time.sleep(1)
    # 2026-12-28: decide on the loop's own result. A second probe right
    # after the first found sshd still busy with that probe's connection
    # (one session at a time, 30 s for the client's version line) and
    # reported "did not come back" ~70 s after the upload, the board fine
    end = time.time() + 300
    back = False
    while time.time() < end and not back:
        back = port_open(a.host)
        if not back:
            time.sleep(3)
    if not back:
        sys.exit("step 4: SSH did not come back within 5 min -- if the trial kernel cannot reach the network the board "
                 "goes back to the old kernel by itself after the trial window; try again later")
    print(f"step 4: SSH back after {time.time() - t0:.0f} s")

    end = time.time() + a.confirm_timeout
    st = ""
    while time.time() < end:
        rc, st = ssh(a, "kernelslot status", timeout=120)
        cur = slot_of(st)
        if rc == 0 and cur == new and "boot: confirmed" in st:
            print(f"step 5: slot {new} confirmed (trial boot reached the network) -- deployed in {time.time() - t0:.0f} s")
            return 0
        if rc == 0 and cur == old:
            sys.exit(f"step 5: the board is back on slot {old}: the new kernel did not pass its trial boot")
        time.sleep(10)
    sys.exit(f"step 5: not confirmed within {a.confirm_timeout} s: {st[-400:]}")


if __name__ == "__main__":
    sys.exit(main())
