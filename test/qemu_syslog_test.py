#!/usr/bin/env python3
"""QEMU test: remote syslog (net/syslog.vani), RFC 5424 over UDP, IPv4 and IPv6, 2026-12-25.

Two UDP listeners on the PC (127.0.0.1:15514 and [::1]:15515), reached by the
guest through slirp as 10.0.2.2 and [fec0::2]. Checks:
  - off by default
  - `syslog 10.0.2.2:15514` + `syslog test`: a user.notice test message, and
    the kernel-log line `syslog test` writes arrives as kern.crit
  - every datagram parses as RFC 5424 (PRI, version 1, timestamp "-" before
    the clock is set, else RFC 3339 UTC; hostname, app name, NILVALUE
    PROCID/MSGID/SD, MSG)
  - security events arrive as authpriv: a password change (notice, <85>),
    a capability refusal (warning, <84>)
  - the same over IPv6 (`syslog [fec0::2]:15515`)
  - `syslog off`: nothing more is sent; the setting is kept across a reboot

Usage: python3 test/qemu_syslog_test.py build/dhruva.elf
"""
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import phase4_milestone as p4  # noqa: E402
from qemu_shared_stress_test import Guest  # noqa: E402

PORT4, PORT6 = 15514, 15515
RFC5424 = re.compile(r"^<(\d{1,3})>1 (-|\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6}Z) (\S+) (\S+) - - - (.*)$", re.S)


class Collector:
    def __init__(self):
        self.msgs = []
        self.lock = threading.Lock()
        self.run = True
        self.s4 = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.s4.bind(("127.0.0.1", PORT4))
        self.s6 = socket.socket(socket.AF_INET6, socket.SOCK_DGRAM)
        self.s6.bind(("::1", PORT6))
        for s, fam in ((self.s4, 4), (self.s6, 6)):
            threading.Thread(target=self._rx, args=(s, fam), daemon=True).start()

    def _rx(self, s, fam):
        s.settimeout(0.5)
        while self.run:
            try:
                d, _ = s.recvfrom(4096)
            except socket.timeout:
                continue
            with self.lock:
                self.msgs.append((fam, d.decode(errors="replace")))

    def mark(self):
        with self.lock:
            return len(self.msgs)

    def since(self, m):
        with self.lock:
            return list(self.msgs[m:])

    def wait(self, m, pred, sec):
        end = time.time() + sec
        while time.time() < end:
            for fam, t in self.since(m):
                if pred(fam, t):
                    return fam, t
            time.sleep(0.2)
        return None


def boot(elf, sd):
    q = subprocess.Popen([p4.QEMU_BIN, "-M", p4.MACHINE, "-nographic", "-kernel", elf,
                          "-drive", f"file={sd},if=sd,format=raw,cache=writethrough",
                          "-device", "usb-net,netdev=n0",
                          "-netdev", "user,id=n0,ipv4=on,ipv6=on"],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    g = Guest.__new__(Guest)
    g.q, g.buf, g.lock = q, b"", threading.Lock()
    threading.Thread(target=g._read, daemon=True).start()
    return g


def main():
    elf = sys.argv[1]
    ok = True

    def check(cond, label, detail=""):
        nonlocal ok
        print(("[PASS] " if cond else "[FAIL] ") + label, flush=True)
        if not cond and detail:
            print("    " + "\n    ".join(str(detail).strip().splitlines()[-12:]))
        ok &= bool(cond)

    col = Collector()
    tmp = tempfile.mkdtemp(prefix="syslog_")
    sd = os.path.join(tmp, "sd.img")
    with open(sd, "wb") as f:
        f.truncate(64 * 1024 * 1024)
    g = boot(elf, sd)
    try:
        check(g.wait(0, "recovery scan complete", 180), "guest up")
        for _ in range(30):
            if "BOUND" in g.cmd("ifconfig", "ip=", 8):
                break
            time.sleep(1)
        out = g.cmd("syslog", "syslog:", 10)
        check("syslog: off" in out, "off by default", out)

        # IPv4
        m = col.mark()
        out = g.cmd("syslog 10.0.2.2:15514", "syslog:", 15)
        check("to 10.0.2.2:15514" in out, "`syslog 10.0.2.2:15514` set", out)
        out = g.cmd("syslog test", "syslog test:", 20)
        check("queued" in out, "`syslog test` queued", out)
        t = col.wait(m, lambda f, x: f == 4 and "syslog test message from the board" in x, 15)
        check(t is not None, "the test message arrives over IPv4", col.since(m))
        if t:
            mm = RFC5424.match(t[1])
            check(mm is not None and mm.group(1) == "13" and mm.group(3) == "dhruvaos" and mm.group(4) == "dhruvaos",
                  f"RFC 5424: <13> user.notice, version 1, RFC 3339 timestamp (or '-' before the clock is set), host and app ({t[1][:90]})")
        k = col.wait(m, lambda f, x: f == 4 and "syslog test (operator)" in x, 30)
        check(k is not None, "the kernel-log line is forwarded", col.since(m))
        if k:
            mk = RFC5424.match(k[1])
            check(mk is not None and mk.group(1) == "2" and mk.group(4) == "kernel", f"kernel line: <2> kern.crit, app 'kernel' ({k[1][:90]})")

        m = col.mark()
        g.cmd("passwd root Rootpw12345", "ok", 120)
        p = col.wait(m, lambda f, x: "PASSWD_CHANGE" in x, 30)
        check(p is not None and RFC5424.match(p[1]) and RFC5424.match(p[1]).group(1) == "85" and RFC5424.match(p[1]).group(4) == "security",
              f"a password change arrives as authpriv.notice <85>, app 'security' ({p[1][:100] if p else None})", col.since(m))
        g.cmd("useradd bob 1001", "ok", 30)
        g.cmd("su bob", "ok (", 30)
        g.cmd("reboot", "\n", 10)
        g.cmd("exit", "\n", 10)
        c = col.wait(m, lambda f, x: "CAP_DENIED" in x, 30)
        check(c is not None and RFC5424.match(c[1]) and RFC5424.match(c[1]).group(1) == "84",
              f"a capability refusal arrives as authpriv.warning <84> ({c[1][:100] if c else None})", col.since(m))
        bad = [x for _, x in col.since(0) if not RFC5424.match(x)]
        check(not bad, f"every datagram so far parses as RFC 5424 ({len(col.since(0))} received)", bad[:3])

        # IPv6
        m = col.mark()
        out = g.cmd("syslog [fec0::2]:15515", "syslog:", 15)
        check("to [fec0::2]:15515" in out, "`syslog [fec0::2]:15515` set", out)
        out = g.cmd("syslog test", "syslog test:", 20)
        t6 = col.wait(m, lambda f, x: f == 6 and "syslog test message from the board" in x, 15)
        check(t6 is not None and RFC5424.match(t6[1]) is not None, "the test message arrives over IPv6, RFC 5424", f"board: {out.strip()[-200:]}\ncollector: {col.since(m)}")
        k6 = col.wait(m, lambda f, x: f == 6 and "syslog test (operator)" in x, 30)
        check(k6 is not None, "kernel-log lines go over IPv6 too")
        out = g.cmd("syslog", "send failures", 10)
        check(re.search(r"sent \d+, lost \(a log ring wrapped first\) 0, send failures 0", out) is not None, "`syslog` status: sent, nothing lost, no failures", out)

        # kept across a reboot; then off
        g.cmd("shutdown", "SAFE TO POWER OFF", 60)
        g.q.kill()
        g.q.wait()
        g = boot(elf, sd)
        up = False
        for _ in range(60):   # a clean shutdown -> Tier 1 boot: no "recovery scan" line
            if "up " in g.cmd("uptime", "up ", 5):
                up = True
                break
            time.sleep(2)
        check(up, "guest up again")
        out = g.cmd("syslog", "syslog:", 10)
        check("to [fec0::2]:15515" in out, "the setting is kept across a reboot", out)
        out = g.cmd("syslog off", "syslog:", 10)
        check("syslog: off" in out, "`syslog off`", out)
        m = col.mark()
        g.cmd("passwd root Otherpw12345", "ok", 120)
        time.sleep(8)
        check(not [x for _, x in col.since(m) if "PASSWD_CHANGE" in x], "nothing is sent once it is off")
    finally:
        col.run = False
        g.q.kill()
        g.q.wait()
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
