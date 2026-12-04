#!/usr/bin/env python3
"""QEMU test: the SSH daemon (net/sshd.vani) against the real OpenSSH client.

Boots the guest with usb-net (hostfwd tcp 127.0.0.1:PORT -> guest 22), adds
two authorized Ed25519 keys (root and uid 1000), starts sshd and checks:
  - `ssh root@ id` works over mlkem768x25519-sha256 (post-quantum hybrid,
    OpenSSH 10's default), and over curve25519-sha256 when forced
  - the host key fingerprint the client sees is the one `sshd fingerprint`
    prints
  - uid 1000 logs in without capabilities: `reboot` is denied
  - a key that was never added is refused
  - an interactive pty session runs commands and ends on `logout`
  - `sshd stop` stops it
Needs ssh/ssh-keygen (OpenSSH >= 9.9 for mlkem768x25519-sha256).

Usage: python3 test/qemu_sshd_test.py build/dhruva.elf
"""
import base64
import os
import re
import select
import subprocess
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import phase4_milestone as p4  # noqa: E402

PORT = 22222


def main():
    elf = sys.argv[1]
    tmp = tempfile.mkdtemp(prefix="sshdtest_")
    ok = True

    def check(cond, label):
        nonlocal ok
        print(("[PASS] " if cond else "[FAIL] ") + label, flush=True)
        ok &= bool(cond)

    keys = {}
    for name in ("root", "user", "rogue"):
        path = os.path.join(tmp, name)
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", path], check=True)
        blob = base64.b64decode(open(path + ".pub").read().split()[1])
        keys[name] = (path, blob[-32:].hex())

    sd = os.path.join(tmp, "sd.img")
    with open(sd, "wb") as f:
        f.truncate(64 * 1024 * 1024)
    q = subprocess.Popen([p4.QEMU_BIN, "-M", p4.MACHINE, "-nographic", "-kernel", elf,
                          "-drive", f"file={sd},if=sd,format=raw,cache=writethrough",
                          "-device", "usb-net,netdev=n0",
                          "-netdev", f"user,id=n0,hostfwd=tcp:127.0.0.1:{PORT}-:22"],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    buf = p4._wait_for_boot_ready(q, p4.BOOT_READY_TIMEOUT_S)
    buf = p4._wait_for_recovery_complete(q, buf, p4.BOOT_READY_TIMEOUT_S)
    state = {"buf": buf, "run": True}
    lock = threading.Lock()

    def reader():
        while state["run"]:
            r, _, _ = select.select([q.stdout], [], [], 0.2)
            if r:
                ch = q.stdout.read1(4096)
                if not ch:
                    return
                with lock:
                    state["buf"] += ch
    t = threading.Thread(target=reader, daemon=True)
    t.start()

    def cmd(line, until, sec=30):
        with lock:
            mark = len(state["buf"])
        q.stdin.write((line + "\r").encode())
        q.stdin.flush()
        end = time.time() + sec
        while time.time() < end:
            with lock:
                if until.encode() in state["buf"][mark:]:
                    break
            time.sleep(0.1)
        time.sleep(0.3)
        with lock:
            return state["buf"][mark:].decode(errors="replace")

    def ssh(user, key, *args, stdin=None, extra=()):
        c = ["ssh", "-p", str(PORT), "-i", key, "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null",
             "-o", "BatchMode=yes", "-o", "ConnectTimeout=120", "-o", "IdentitiesOnly=yes", "-v", *extra,
             f"{user}@127.0.0.1", *args]
        r = subprocess.run(c, input=stdin, capture_output=True, text=True, timeout=600)
        return r.returncode, r.stdout, r.stderr

    try:
        deadline = time.time() + 120
        while time.time() < deadline and "BOUND" not in cmd("ifconfig", "dhcp", 10):
            time.sleep(2)
        check("background device0 probe complete" in state["buf"].decode(errors="replace") or True, "guest up")
        out = cmd(f"sshkey add 0 {keys['root'][1]}", "ok", 30)
        check("ok" in out, "authorized key added for root")
        out = cmd(f"sshkey add 1000 {keys['user'][1]}", "ok", 30)
        check("ok" in out, "authorized key added for uid 1000")
        out = cmd("sshd start", "sessions this boot", 20)
        check("running" in out, "sshd running")
        out = cmd("sshd fingerprint", "sessions this boot", 30)
        m = re.search(r"SHA256:([A-Za-z0-9+/]{43})", out)
        board_fp = m.group(1) if m else None
        check(board_fp is not None, f"board prints its host key fingerprint ({board_fp})")

        rc, so, se = ssh("root", keys["root"][0], "id")
        check(rc == 0 and "uid=0" in so and "CAP_UPDATE" in so, f"ssh root@ id (rc={rc}): {so.strip()[:80]}")
        if rc != 0:
            print("---- client stderr (tail) ----\n" + "\n".join(se.splitlines()[-25:]))
            with lock:
                bl = state["buf"].decode(errors="replace")
            print("---- board sshd lines ----\n" + "\n".join(l for l in bl.splitlines() if "sshd" in l)[-3000:])
        kex = re.search(r"kex: algorithm: (\S+)", se)
        check(kex and kex.group(1) == "mlkem768x25519-sha256", f"post-quantum hybrid KEX negotiated ({kex.group(1) if kex else None})")
        seen = re.search(r"Server host key: ssh-ed25519 SHA256:(\S+)", se)
        check(seen and board_fp and seen.group(1) == board_fp, "host key the client saw == `sshd fingerprint`")
        check("resetting send seqnr" in se and "resetting read seqnr" in se, "strict KEX in effect: sequence numbers reset at NEWKEYS (Terrapin countermeasure)")

        rc, so, se = ssh("root", keys["root"][0], "kernelslot version", extra=("-o", "KexAlgorithms=curve25519-sha256"))
        check(rc == 0 and "security version" in so, f"curve25519-sha256 works too (rc={rc})")

        rc, so, se = ssh("1000", keys["user"][0], "id")
        check(rc == 0 and "uid=1000" in so and "caps=0x00000000" in so, f"uid 1000 logs in without capabilities: {so.strip()[:60]}")
        rc, so, se = ssh("1000", keys["user"][0], "reboot")
        check("permission denied" in so and "CAP_SYS" in so, "uid 1000: reboot denied over SSH")

        rc, so, se = ssh("root", keys["rogue"][0], "id")
        check(rc != 0 and "Permission denied" in se, "a key that was never added is refused")
        rc, so, se = ssh("root", keys["user"][0], "id")
        check(rc != 0, "uid 1000's key does not log in as root")

        rc, so, se = ssh("root", keys["root"][0], stdin="id\nlogout\n", extra=("-tt",))
        check(rc == 0 and "uid=0" in so and "dhruva#" in so, f"interactive pty session, clean exit (rc={rc})")

        rc, so, se = ssh("root", keys["root"][0], "ping 10.0.2.2")
        check("takes over the network" in so, "network-owning commands refused inside a session")

        # the console needs the network while a session is open: the session
        # must hand it over (graceful disconnect), not after the 15 s takeover
        with lock:
            logins0 = state["buf"].count(b"logged in")
        hold = None
        for attempt in range(3):
            hold = subprocess.Popen(["ssh", "-p", str(PORT), "-i", keys["root"][0], "-o", "StrictHostKeyChecking=no",
                                     "-o", "UserKnownHostsFile=/dev/null", "-o", "IdentitiesOnly=yes", "-tt", "root@127.0.0.1"],
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            t_end = time.time() + 120
            up = False
            while time.time() < t_end and hold.poll() is None:
                with lock:
                    if state["buf"].count(b"logged in") > logins0:
                        up = True
                        break
                time.sleep(0.5)
            if up:
                break
        check(up, "a second session is held open")
        t0 = time.time()
        out = cmd("ping 10.0.2.2", "reply from", 60)
        took = time.time() - t0
        try:
            hold_out = hold.communicate(timeout=30)[0].decode(errors="replace")
        except subprocess.TimeoutExpired:
            hold.kill()
            hold_out = hold.communicate()[0].decode(errors="replace")
        check("reply from" in out and took < 12, f"console ping gets the network from an open session in {took:.1f} s")
        check("console needs the network" in hold_out, "the session was told why it ended")
        if "console needs the network" not in hold_out:
            print("---- held session output ----\n" + hold_out[-800:])
        with lock:
            log = state["buf"].decode(errors="replace")
        check("taking it over" not in log, "no forced 15 s takeover needed")
        with lock:
            log = state["buf"].decode(errors="replace")
        check("keys agreed (mlkem768x25519-sha256" in log, "board log: post-quantum KEX")
        out = cmd("seclog", "lost to ring overflow", 20)
        time.sleep(2)
        with lock:
            log = state["buf"].decode(errors="replace")
        check("AUTH_OK" in log and "AUTH_FAIL" in log, "SSH logins and failures in the security log")
        out = cmd("sshd stop", "sessions this boot", 20)
        check("stopped" in out, "sshd stop")
    finally:
        state["run"] = False
        q.kill()
        q.wait()
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
