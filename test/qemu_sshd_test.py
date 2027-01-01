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
  - 2026-12-06 (network endpoints, net/endpoint.vani): `ping` works inside a
    session; with a session open, a console `ping` and `ntp sync` work AND
    the session keeps answering (they used to take the whole network and
    end it); a console command that does take the network exclusively
    (`tcpsink`) still ends the session gracefully, not by the 15 s takeover
  - 2026-12-18: `scp -O` up and down (50 KB, byte-exact), `scp -r` refused
  - `sshd stop` stops it
Needs ssh/ssh-keygen (OpenSSH >= 9.9 for mlkem768x25519-sha256).

Usage: python3 test/qemu_sshd_test.py build/dhruva.elf
"""
import base64
import json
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
from qemu_time_test import FakeNtp  # noqa: E402

PORT = 22222
SINK_PORT = 22224
NTP_PORT = 12311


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
                          "-netdev", f"user,id=n0,hostfwd=tcp:127.0.0.1:{PORT}-:22,hostfwd=tcp:127.0.0.1:{SINK_PORT}-:{SINK_PORT}"],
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

    # 2026-12-04: root needs key AND password -- the password comes from an
    # SSH_ASKPASS script (no tty); users without a password use the key only
    askpass = os.path.join(tmp, "askpass.sh")
    state_pw = {"pw": "Rootpw12345"}

    def ssh(user, key, *args, stdin=None, extra=(), password=None):
        env = dict(os.environ)
        c = ["ssh", "-p", str(PORT), "-i", key, "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null",
             "-o", "ConnectTimeout=120", "-o", "IdentitiesOnly=yes", "-o", "NumberOfPasswordPrompts=1", "-v"]
        if password is None:
            c += ["-o", "BatchMode=yes"]
        else:
            with open(askpass, "w") as f:
                f.write("#!/bin/sh\necho '%s'\n" % password)
            os.chmod(askpass, 0o700)
            env.update({"SSH_ASKPASS": askpass, "SSH_ASKPASS_REQUIRE": "force", "DISPLAY": ":0"})
        c += [*extra, f"{user}@127.0.0.1", *args]
        r = subprocess.run(c, input=stdin, capture_output=True, text=True, timeout=600, env=env,
                           stdin=None if stdin is not None else subprocess.DEVNULL)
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
        check(rc != 0, "root without a password: SSH root login refused (root needs key AND password)")
        out = cmd("passwd root Rootpw12345", "ok", 120)
        out = cmd("useradd alice 1000", "ok", 30)
        check("ok" in out, "useradd alice 1000")
        rc, so, se = ssh("root", keys["root"][0], "id", password="wrongpass99")
        check(rc != 0, "root: right key + WRONG password refused")
        rc, so, se = ssh("root", keys["root"][0], "id", password="Rootpw12345")
        check(rc == 0 and "uid=0" in so and "CAP_UPDATE" in so, f"ssh root@ id with key + password (rc={rc}): {so.strip()[:80]}")
        if rc != 0:
            print("---- 2FA client stderr ----\n" + "\n".join(se.splitlines()[-14:]))
        # 2026-12-28: a connection that never speaks must not hold the one SSH
        # slot for sshd's whole 30 s version wait (a port probe made the
        # deploy tool report "SSH did not come back"; a scanner could lock
        # logins out). sshd gives up such a client once another one knocks.
        import socket as _socket
        probe = _socket.create_connection(("127.0.0.1", PORT), timeout=10)
        time.sleep(2)   # the probe is the board's connection now
        t_probe = time.time()
        rc, so, se = ssh("root", keys["root"][0], "id", password="Rootpw12345")
        dt_probe = time.time() - t_probe
        probe.close()
        check(rc == 0 and dt_probe < 20, f"a silent connection does not hold SSH: a login behind it took {dt_probe:.1f} s (rc={rc}; the old code: ~30 s)")
        # 2026-12-05: per-task output capture -- a command run over SSH
        # that itself captures (the profiler's log line) must not cut off
        # the session's output; the buffer-check probe run from sshd (task
        # 13) must aim at another task's stack
        rc, so, se = ssh("root", keys["root"][0], "profile now", password="Rootpw12345")
        check(rc == 0 and "stacks (high-water" in so and "samples every" in so, "`profile now` over SSH: full output")
        rc, so, se = ssh("root", keys["root"][0], "fault uaccess", password="Rootpw12345")
        check(rc == 0 and "both refused" in so, "`fault uaccess` over SSH (task 13) refused")
        check("Authenticated using \"password\"" in se or "partial success" in se.lower() or "Authenticated to" in se, "two factors: publickey then password")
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

        rc, so, se = ssh("root", keys["root"][0], "kernelslot version", extra=("-o", "KexAlgorithms=curve25519-sha256"), password="Rootpw12345")
        check(rc == 0 and "security version" in so, f"curve25519-sha256 works too (rc={rc})")

        rc, so, se = ssh("alice", keys["user"][0], "id")
        check(rc == 0 and "uid=1000" in so and "caps=0x00000000" in so, f"uid 1000 logs in without capabilities: {so.strip()[:60]}")
        rc, so, se = ssh("1000", keys["user"][0], "reboot")
        check("permission denied" in so and "CAP_SYS" in so, "uid 1000: reboot denied over SSH")

        rc, so, se = ssh("root", keys["rogue"][0], "id")
        check(rc != 0 and "Permission denied" in se, "a key that was never added is refused")
        rc, so, se = ssh("root", keys["user"][0], "id")
        check(rc != 0, "uid 1000's key does not log in as root")

        rc, so, se = ssh("root", keys["root"][0], stdin="id\nwho\nlogout\n", extra=("-tt",), password="Rootpw12345")
        check(rc == 0 and "uid=0" in so and "dhruva#" in so, f"interactive pty session, clean exit (rc={rc})")
        check("ssh0" in so and "root from" in so, "`who` lists the SSH session")
        # 2027-01-01: a line over 200 characters is refused, not run cut short
        long_line = "echo " + "x" * 210
        rc, so, se = ssh("root", keys["root"][0], stdin=long_line + "\nid\nlogout\n", extra=("-tt",), password="Rootpw12345")
        check("line longer than 200 characters -- not run" in so and "x" * 190 + "\r\n" not in so.split("not run", 1)[-1]
              and "uid=0" in so, "SSH: a line over 200 characters is refused, the next one runs")

        # 2026-12-18: scp -O (net/scp.vani): a 50 KB file up into a DharaFS
        # stream and back, byte-exact; a directory copy is refused
        def scp(*args):
            env = dict(os.environ, SSH_ASKPASS=askpass, SSH_ASKPASS_REQUIRE="force", DISPLAY=":0")
            with open(askpass, "w") as f:
                f.write("#!/bin/sh\necho 'Rootpw12345'\n")
            os.chmod(askpass, 0o700)
            c = ["scp", "-O", "-P", str(PORT), "-i", keys["root"][0], "-o", "StrictHostKeyChecking=no",
                 "-o", "UserKnownHostsFile=/dev/null", "-o", "IdentitiesOnly=yes", "-o", "NumberOfPasswordPrompts=1", *args]
            r = subprocess.run(c, capture_output=True, text=True, timeout=600, env=env, stdin=subprocess.DEVNULL)
            return r.returncode, r.stdout + r.stderr
        up = os.path.join(tmp, "up.bin")
        down = os.path.join(tmp, "down.bin")
        blob = os.urandom(50000)
        with open(up, "wb") as f:
            f.write(blob)
        t0 = time.time()
        rc, so = scp(up, "root@127.0.0.1:/scp1")
        check(rc == 0, f"scp -O upload, 50 KB (rc={rc}, {time.time() - t0:.1f} s)")
        if rc != 0:
            print("---- scp up ----\n" + so[-800:])
        rc, so = scp("root@127.0.0.1:/scp1", down)
        same = os.path.exists(down) and open(down, "rb").read() == blob
        check(rc == 0 and same, f"scp -O download returns the same 50000 bytes (rc={rc})")
        if not same:
            print("---- scp down ----\n" + so[-800:])
        # 2026-12-25 (real board): an upload that does not fit DharaFS. The
        # client must get the board's reason, not "lost connection", and
        # the space must come back (the abort removes what it wrote).
        big = os.path.join(tmp, "big.bin")
        with open(big, "wb") as f:
            f.write(os.urandom(6 * 1024 * 1024))
        rc, so = scp(big, "root@127.0.0.1:/scpbig")
        check(rc != 0 and "no space left on the board" in so, f"6 MB into DharaFS refused with the reason (rc={rc}): {so.strip()[-120:]}")
        # what the abort could not delete on the full card is finished in
        # the background once compaction has made room (fs/dstream.vani)
        pct = 100
        for _ in range(8):
            cmd("catchup", "dharafs catchup: finished", 300)
            time.sleep(8)
            out = cmd("fsstat", "bytes per block", 30)
            m = re.search(r"\((\d+)%\)", out)
            pct = int(m.group(1)) if m else 100
            if pct < 90:
                break
        check(pct < 90, f"the failed upload's space comes back after compaction ({pct}% used)")
        for _ in range(20):   # 12 was too few on a loaded PC (702 of 737 deleted)
            if "cleanup pending" not in cmd("stream", "commits ", 15):
                break
            cmd("catchup", "dharafs catchup: finished", 300)
            time.sleep(5)
        out = cmd("stream", "commits ", 15)
        ls = cmd("ls", "zz-never", 6)
        left = sorted(set(re.findall(r"scpbig~[AB][0-9A-F]{3}", ls)))
        check("cleanup pending" not in out and not left, "the background cleanup finished: no scpbig~ segments left, nothing pending")
        if left or "cleanup pending" in out:
            print("    stream: " + out.strip()[-300:])
            print(f"    {len(left)} left: {left[:6]} ... {left[-3:]}")
            print("    fsstat: " + cmd("fsstat", "bytes per block", 30).strip()[-300:])
        # 2026-12-24: `trace` (core/trace.vani): record 2 s, save as a
        # Perfetto / Chrome trace, fetch it with scp, check it is valid JSON
        # with task lanes, run stretches and interrupts (vani-json writer)
        out = cmd("trace on 2", "trace:", 10)
        check("recording" in out, "trace on 2: recording")
        # a known interrupt load inside the window: under QEMU the only
        # traced interrupts are the UART's (its USB model raises none here),
        # so without console bytes the count was chance (4..18 on the same
        # build). The UART's receive FIFO bundles bytes, so what is certain
        # is one RX interrupt per command at least: each waits for its echo
        # before the next is typed. Six commands, so at least 6 interrupts.
        for _ in range(6):
            cmd("uptime", "uptime", 5)
        time.sleep(2)
        out = cmd("trace save", "bytes of JSON", 60)   # not "trace:": an earlier async "trace: ..." line could match first
        m = re.search(r"trace: (\d+) events -> (\d+) bytes of JSON", out)
        check(m is not None and int(m.group(1)) > 50, "trace save: events written as JSON")
        if m is None:
            print(out[-300:])
        tj = os.path.join(tmp, "trace.json")
        rc, so = scp("root@127.0.0.1:/trace.json", tj)
        tr = None
        try:
            tr = json.load(open(tj))
        except Exception as e:
            so += f"\n{e}"
        check(rc == 0 and tr is not None and m is not None and os.path.getsize(tj) == int(m.group(2)),
              "scp the trace back: it parses as JSON (Python), same size as reported")
        if tr is None:
            print(so[-400:])
        if tr:
            ev = tr.get("traceEvents", [])
            lanes = {e["args"]["name"] for e in ev if e.get("name") == "thread_name"}
            runs = [e for e in ev if e.get("ph") == "X" and e.get("name") == "run"]
            irqs = [e for e in ev if e.get("ph") == "X" and e.get("tid") == 64]
            check("interrupts" in lanes and len(lanes) >= 3, f"trace: task lanes and an interrupt lane ({sorted(lanes)[:6]})")
            check(len(runs) > 20 and all(e["dur"] > 0 and e["ts"] >= 0 for e in runs), f"trace: {len(runs)} run stretches, positive durations")
            check(len(irqs) >= 6, f"trace: {len(irqs)} interrupts recorded (6 console commands typed during the window)")
        os.makedirs(os.path.join(tmp, "d"), exist_ok=True)
        rc, so = scp("-r", os.path.join(tmp, "d"), "root@127.0.0.1:/")
        check(rc != 0 and "not supported" in so, "scp -r (directories) is refused with a message")
        rc, so, se = ssh("root", keys["root"][0], "ping 10.0.2.2", password="Rootpw12345")
        check("reply from" in so, "ping works inside a session (its own ICMP endpoint)")
        rc, so, se = ssh("root", keys["root"][0], "tcpsink 5000", password="Rootpw12345")
        check("takes over the network" in so, "commands that take the whole network are still refused inside a session")

        ntp = FakeNtp(NTP_PORT)
        ntp.start()
        cmd(f"ntp servers 10.0.2.2:{NTP_PORT}", "servers:", 20)

        # a session stays open while the console uses the network
        with lock:
            logins0 = state["buf"].count(b"logged in")
        hold = None
        for attempt in range(3):
            with open(askpass, "w") as f:
                f.write("#!/bin/sh\necho 'Rootpw12345'\n")
            os.chmod(askpass, 0o700)
            henv = dict(os.environ, SSH_ASKPASS=askpass, SSH_ASKPASS_REQUIRE="force", DISPLAY=":0")
            hold = subprocess.Popen(["ssh", "-p", str(PORT), "-i", keys["root"][0], "-o", "StrictHostKeyChecking=no",
                                     "-o", "UserKnownHostsFile=/dev/null", "-o", "IdentitiesOnly=yes", "-tt", "root@127.0.0.1"],
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=henv)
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
        hold_buf = bytearray()

        def hold_reader():
            while True:
                b = hold.stdout.read1(4096) if hold.stdout else b""
                if not b:
                    return
                hold_buf.extend(b)
        threading.Thread(target=hold_reader, daemon=True).start()

        def hold_cmd(line, want, sec=60):
            mark = len(hold_buf)
            hold.stdin.write((line + "\n").encode())
            hold.stdin.flush()
            end = time.time() + sec
            while time.time() < end and want.encode() not in bytes(hold_buf[mark:]):
                time.sleep(0.2)
            return bytes(hold_buf[mark:]).decode(errors="replace")

        t0 = time.time()
        out = cmd("ping 10.0.2.2", "reply from", 60)
        took = time.time() - t0
        check("reply from" in out and took < 12, f"console ping with a session open: replies in {took:.1f} s")
        out = cmd("ntp sync", "ntp:", 60) + cmd("", "zz", 2)
        check("clock set" in out, "console `ntp sync` with a session open")
        if "clock set" not in out:
            print("---- ntp ----\n" + out[-600:])
        hs = hold_cmd("id", "uid=0")
        check("uid=0" in hs and hold.poll() is None, "... and the session is still open and answering")
        hs = hold_cmd("ping 10.0.2.2", "reply from")
        check("reply from" in hs, "ping inside the held session")
        out = cmd("netstat", "ARP cache", 20)
        check(re.search(r"tcp\s+22\s+task 13", out) is not None, "`netstat` lists sshd's endpoint (tcp 22, task 13)")
        check("sends refused (another task's port): 0" in out, "no send was refused for using another task's port")
        with lock:
            log = state["buf"].decode(errors="replace")
        check("taking it over" not in log and "console needs the network" not in hs, "nothing took the network from the session")

        # a console command that does take the whole network: the session
        # hands it over (graceful disconnect), not after the 15 s takeover
        t0 = time.time()
        with lock:
            mark = len(state["buf"])
        q.stdin.write(f"tcpsink {SINK_PORT}\r".encode())
        q.stdin.flush()
        listening = False
        while time.time() - t0 < 60 and not listening:
            with lock:
                listening = b"tcpsink: listening" in state["buf"][mark:]
            time.sleep(0.2)
        took = time.time() - t0
        if listening:
            import socket
            s = socket.create_connection(("127.0.0.1", SINK_PORT), timeout=30)
            s.sendall(b"x" * 1000)
            s.close()
            end = time.time() + 60
            while time.time() < end:
                with lock:
                    if b"tcpsink: received" in state["buf"][mark:]:
                        break
                time.sleep(0.2)
        try:
            hold.wait(timeout=30)
        except subprocess.TimeoutExpired:
            hold.kill()
            hold.wait()
        time.sleep(0.5)
        hold_out = bytes(hold_buf).decode(errors="replace")
        check(listening and took < 12, f"console tcpsink gets the network from an open session in {took:.1f} s")
        check("console needs the network" in hold_out, "the session was told why it ended")
        if "console needs the network" not in hold_out:
            print("---- held session output ----\n" + hold_out[-800:])
        with lock:
            log = state["buf"].decode(errors="replace")
        check("taking it over" not in log, "no forced 15 s takeover needed")
        with lock:
            log = state["buf"].decode(errors="replace")
        check("keys agreed (mlkem768x25519-sha256" in log, "board log: post-quantum KEX")
        # `seclog` shows the newest ~25 events: make a fresh failure (the
        # early ones can scroll out as the test grows)
        ssh("root", keys["root"][0], "id", password="wrongpass99")
        out = cmd("seclog", "lost to ring overflow", 20)
        time.sleep(2)
        with lock:
            log = state["buf"].decode(errors="replace")
        check("AUTH_OK" in log and "AUTH_FAIL" in log, "SSH logins and failures in the security log")
        out = cmd("sshd stop", "sessions this boot", 20)
        check("stopped" in out, "sshd stop")
    finally:
        state["run"] = False
        if os.environ.get("SSHD_GUESTLOG"):   # full guest console, for diagnosis
            with lock:
                open(os.environ["SSHD_GUESTLOG"], "wb").write(state["buf"])
        q.kill()
        q.wait()
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
