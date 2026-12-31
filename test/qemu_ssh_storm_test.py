#!/usr/bin/env python3
"""QEMU test: SSH connection storm (2026-12-28).

sshd serves one session at a time; since 649ad91 a client that has sent
NOTHING is given up once another one knocks (the firewall records the
turned-away SYN, net/filter.vani FW_KNOCK). This storms that logic:
  1. rounds of silent probes (bare TCP connects that never speak) opened
     together, then a real login: every login gets in, well inside the old
     30 s per probe
  2. a live session answering commands while probes knock at it the whole
     time: it is never dropped (only silent clients are given up) and
     answers every command
  3. no panic, fault or watchdog verdict on the console

Usage: python3 test/qemu_ssh_storm_test.py build/dhruva.elf
"""
import os
import select
import socket
import subprocess
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import phase4_milestone as p4  # noqa: E402

PORT = 22941
ROUNDS = 4
PROBES = 3


def main():
    elf = sys.argv[1]
    ok = True

    def check(cond, label, detail=""):
        nonlocal ok
        print(("[PASS] " if cond else "[FAIL] ") + label, flush=True)
        if not cond and detail:
            print("    " + "\n    ".join(str(detail).strip().splitlines()[-10:]))
        ok &= bool(cond)

    tmp = tempfile.mkdtemp(prefix="sshstorm_")
    key = os.path.join(tmp, "k")
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", key], check=True)
    pub = open(key + ".pub").read().strip()
    sd = os.path.join(tmp, "sd.img")
    with open(sd, "wb") as f:
        f.truncate(64 * 1024 * 1024)
    q = subprocess.Popen([p4.QEMU_BIN, "-M", p4.MACHINE, "-nographic", "-kernel", elf,
                          "-drive", f"file={sd},if=sd,format=raw,cache=writethrough",
                          "-device", "usb-net,netdev=n0",
                          "-netdev", f"user,id=n0,hostfwd=tcp:127.0.0.1:{PORT}-:22"],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    st = {"buf": b"", "run": True}
    lock = threading.Lock()

    def reader():
        while st["run"]:
            r, _, _ = select.select([q.stdout], [], [], 0.2)
            if r:
                ch = q.stdout.read1(4096)
                if not ch:
                    return
                with lock:
                    st["buf"] += ch
    threading.Thread(target=reader, daemon=True).start()

    def cmd(line, until, sec=30):
        with lock:
            mark = len(st["buf"])
        q.stdin.write((line + "\r").encode())
        q.stdin.flush()
        end = time.time() + sec
        while time.time() < end:
            with lock:
                if until.encode() in st["buf"][mark:]:
                    break
            time.sleep(0.1)
        time.sleep(0.3)
        with lock:
            return st["buf"][mark:].decode(errors="replace")

    def ssh(*args, stdin=None, timeout=120):
        c = ["ssh", "-p", str(PORT), "-i", key, "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null",
             "-o", "ConnectTimeout=90", "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes", "alice@127.0.0.1", *args]
        return subprocess.run(c, input=stdin, capture_output=True, text=True, timeout=timeout,
                              stdin=None if stdin is not None else subprocess.DEVNULL)

    try:
        t0 = time.time()
        while time.time() - t0 < 180:
            with lock:
                if b"recovery scan complete" in st["buf"]:
                    break
            time.sleep(0.5)
        t0 = time.time()
        while time.time() - t0 < 120 and "BOUND" not in cmd("ifconfig", "dhcp", 10):
            time.sleep(2)
        cmd("useradd alice 1000", "ok", 30)
        out = cmd(f"sshkey add 1000 {pub}", "ok", 30)
        check("ok" in out, "key added for uid 1000")
        cmd("sshd start", "sessions this boot", 20)
        r = ssh("id")
        check(r.returncode == 0 and "uid=1000" in r.stdout, f"a plain login works ({r.stdout.strip()[:60]})", r.stderr)

        # 1: silent probes opened together, then a real login, each round
        worst = 0.0
        fails = 0
        for k in range(ROUNDS):
            probes = [socket.create_connection(("127.0.0.1", PORT), timeout=10) for _ in range(PROBES)]
            time.sleep(1)
            t = time.time()
            r = ssh("id")
            dt = time.time() - t
            worst = max(worst, dt)
            if r.returncode != 0 or "uid=1000" not in r.stdout:
                fails += 1
                print(f"    round {k + 1}: rc={r.returncode} {r.stderr.strip()[-120:]}")
            for p in probes:
                p.close()
            time.sleep(2)
        check(fails == 0 and worst < PROBES * 20, f"{ROUNDS} rounds of {PROBES} silent probes + a login: all logged in, slowest {worst:.1f} s "
                                                  f"(one probe used to cost 30 s)")

        # 2: a live session keeps answering while probes knock all the time
        stop = {"v": False}
        knocks = {"n": 0}

        def knocker():
            while not stop["v"]:
                try:
                    s = socket.create_connection(("127.0.0.1", PORT), timeout=5)
                    knocks["n"] += 1
                    time.sleep(1.5)
                    s.close()
                except OSError:
                    time.sleep(0.5)
        th = threading.Thread(target=knocker, daemon=True)
        sess = subprocess.Popen(["ssh", "-p", str(PORT), "-i", key, "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null",
                                 "-o", "ConnectTimeout=90", "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes", "-tt", "alice@127.0.0.1"],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        time.sleep(8)          # logged in
        th.start()
        answers = 0
        for i in range(8):
            sess.stdin.write(b"uptime\r")
            sess.stdin.flush()
            time.sleep(2.5)
        sess.stdin.write(b"logout\r")
        sess.stdin.flush()
        try:
            so, _ = sess.communicate(timeout=60)
        except subprocess.TimeoutExpired:
            sess.kill()
            so, _ = sess.communicate()
        stop["v"] = True
        th.join(timeout=10)
        text = so.decode(errors="replace")
        answers = text.count("up 0")
        check(answers >= 8 and knocks["n"] >= 3, f"a live session answered {answers} of 8 commands while {knocks['n']} silent clients knocked (never dropped)", text[-400:])
        with lock:
            out = st["buf"].decode(errors="replace")
        bad = [x for x in ("panic", "FATAL", "WATCHDOG:", "Data Abort", "Prefetch Abort") if x in out]
        check(not bad, f"no panic, fault or watchdog verdict ({bad or 'none'})")
    finally:
        st["run"] = False
        q.kill()
        q.wait()
        if os.environ.get("GUESTLOG_LIVE"):
            with open(os.environ["GUESTLOG_LIVE"], "wb") as lf:
                lf.write(st["buf"])
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
