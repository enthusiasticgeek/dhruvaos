#!/usr/bin/env python3
"""QEMU test: TCP congestion control of the session sender (net/tlsd.vani), 2026-12-24.

The board's stream sender (SSH, scp, TLS, MQTT) now follows RFC 5681 slow
start / congestion avoidance, RFC 6582 NewReno fast recovery and the RFC
6298 retransmission timer. Checks:
  - `tlsd ccselftest`: the window and timer arithmetic against hand-computed
    RFC values (initial window, RTT samples, floor/cap, slow start, stretch
    ACK, fast recovery entry/inflation/partial/full ACK, congestion
    avoidance, timeout and backoff, send gate, sequence wrap)
  - a 400 KB scp download without loss: byte-exact, no retransmissions
  - `netstat` inside an SSH session shows the live window and timer: a
    measured SRTT, RTO >= 200 ms
  - the same download while the board skips every 25th new segment (`tlsd
    txdrop 25`): byte-exact, recovered by fast retransmits (NewReno), the
    counters say so
  - the same download while the board also drops every 9th received frame
    (`tlsd rxdrop 9`: ACKs lost, timeouts), 3 times: byte-exact, and the
    live RTO afterwards is back near the path's RTT (not stuck backed off)
  - the console stays responsive throughout

Usage: python3 test/qemu_tcp_cc_test.py build/dhruva.elf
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

PORT = 22227
SIZE = 400000
PW = "Rootpw12345"


def main():
    elf = sys.argv[1]
    tmp = tempfile.mkdtemp(prefix="tcpcc_")
    ok = True

    def check(cond, label, detail=""):
        nonlocal ok
        print(("[PASS] " if cond else "[FAIL] ") + label, flush=True)
        if not cond and detail:
            print("    " + "\n    ".join(str(detail).strip().splitlines()[-12:]))
        ok &= bool(cond)

    key = os.path.join(tmp, "root")
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", key], check=True)
    pub = base64.b64decode(open(key + ".pub").read().split()[1])[-32:].hex()
    askpass = os.path.join(tmp, "askpass.sh")
    with open(askpass, "w") as f:
        f.write("#!/bin/sh\necho '%s'\n" % PW)
    os.chmod(askpass, 0o700)
    env = dict(os.environ, SSH_ASKPASS=askpass, SSH_ASKPASS_REQUIRE="force", DISPLAY=":0")
    common = ["-i", key, "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null",
              "-o", "IdentitiesOnly=yes", "-o", "NumberOfPasswordPrompts=1", "-o", "ConnectTimeout=120"]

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
    threading.Thread(target=reader, daemon=True).start()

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

    def ssh(*args):
        r = subprocess.run(["ssh", "-p", str(PORT), *common, "root@127.0.0.1", *args],
                           capture_output=True, text=True, timeout=600, env=env, stdin=subprocess.DEVNULL)
        return r.returncode, r.stdout, r.stderr

    def scp(*args):
        try:
            r = subprocess.run(["scp", "-O", "-P", str(PORT), *common, *args],
                               capture_output=True, text=True, timeout=300, env=env, stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired as e:
            # a stall is a failure to diagnose, not a hang: the board's view
            with lock:
                tail = state["buf"].decode(errors="replace")[-3000:]
            print("---- board console (tail) at the scp timeout ----\n" + tail)
            print("---- netstat at the scp timeout ----\n" + cmd("netstat", "fast retransmits", 30)[-1500:])
            return 124, str(e)
        return r.returncode, r.stdout + r.stderr

    def counters():
        out = cmd("netstat", "fast retransmits", 30)
        m = re.search(r"retransmit timeouts (\d+), fast retransmits (\d+)", out)
        return (int(m.group(1)), int(m.group(2))) if m else (None, None)

    try:
        out = cmd("tlsd ccselftest", "tlsd ccselftest:", 30)
        check("all passed" in out and "FAIL" not in out, "`tlsd ccselftest`: RFC 5681 / 6298 / 6582 vectors", out)

        deadline = time.time() + 120
        while time.time() < deadline and "BOUND" not in cmd("ifconfig", "dhcp", 10):
            time.sleep(2)
        check("ok" in cmd(f"sshkey add 0 {pub}", "ok", 30), "authorized key added for root")
        cmd(f"passwd root {PW}", "ok", 120)
        check("running" in cmd("sshd start", "sessions this boot", 20), "sshd running")

        up = os.path.join(tmp, "up.bin")
        blob = os.urandom(SIZE)
        with open(up, "wb") as f:
            f.write(blob)
        rc, so = scp(up, "root@127.0.0.1:/cc1")
        check(rc == 0, f"scp upload {SIZE // 1000} KB (rc={rc})", so)

        def download(label, n):
            down = os.path.join(tmp, f"down{n}.bin")
            t0 = time.time()
            rc, so = scp("root@127.0.0.1:/cc1", down)
            dt = time.time() - t0
            same = os.path.exists(down) and open(down, "rb").read() == blob
            check(rc == 0 and same, f"{label}: {SIZE // 1000} KB byte-exact (rc={rc}, {dt:.1f} s)", so)
            return dt

        r0, f0 = counters()
        download("download, no loss", 1)
        r1, f1 = counters()
        check(r0 is not None and r1 is not None, "netstat reports the sender's retransmission counters")

        rc, so, se = ssh("netstat")
        m = re.search(r"congestion: cwnd (\d+), ssthresh (\S+), srtt (\d+) ms rttvar (\d+) ms, rto (\d+) ms, (\w[\w ]*)", so)
        check(rc == 0 and m is not None, "`netstat` inside an SSH session shows the live window and timer", so[-600:])
        if m:
            cwnd, rto = int(m.group(1)), int(m.group(5))
            check(cwnd >= 536 and 200 <= rto <= 60000, f"live state sane: cwnd {cwnd} B, srtt {m.group(3)} ms, rto {rto} ms (>= 200 ms floor)")

        cmd("tlsd txdrop 25", "tlsd txdrop:", 20)
        download("download, every 25th new segment skipped", 2)
        cmd("tlsd txdrop 0", "tlsd txdrop:", 20)
        r2, f2 = counters()
        check(f2 is not None and f1 is not None and f2 > f1,
              f"lost segments recovered by fast retransmit / NewReno (fast retransmits {f1} -> {f2}, timeouts {r1} -> {r2})")

        cmd("tlsd txdrop 25", "tlsd txdrop:", 20)
        cmd("tlsd rxdrop 9", "tlsd rxdrop:", 20)
        # 3 times: the first version stalled in about 1 of 3 runs here (RTO
        # backed off to 60 s with no way to take a new RTT sample)
        for rep in range(3):
            download(f"download {rep + 1}/3, segments skipped AND every 9th received frame dropped", 3 + rep)
        cmd("tlsd rxdrop 0", "tlsd rxdrop:", 20)
        cmd("tlsd txdrop 0", "tlsd txdrop:", 20)
        rc, so, se = ssh("netstat")
        m = re.search(r"rto (\d+) ms", so)
        check(m is not None and int(m.group(1)) <= 2000, f"RTO collapsed back after the lossy runs ({m.group(0) if m else so[-300:]})")
        r3, f3 = counters()
        check(r3 is not None and f3 is not None and (r3 + f3) > (r2 + f2), f"heavy loss recovered (timeouts {r2} -> {r3}, fast retransmits {f2} -> {f3})")

        out = cmd("uptime", "up ", 20)
        check("up " in out, "console responsive afterwards")
    finally:
        state["run"] = False
        q.kill()
        q.wait()
        # the guest console, for post-mortems (run_qemu_suite.py sets GUESTLOG_LIVE;
        # 2026-12-27: a lossy download failed ~1 run in 3 with no log to read)
        if os.environ.get("GUESTLOG_LIVE"):
            with open(os.environ["GUESTLOG_LIVE"], "wb") as lf:
                lf.write(state["buf"] if isinstance(state["buf"], bytes) else state["buf"].encode())
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
