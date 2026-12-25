#!/usr/bin/env python3
"""QEMU test: IPv4 address conflict detection (RFC 5227) in the DHCP client
(net/dhcp.vani), 2026-12-25.

The guest's usb-net sits on a QEMU hub with slirp (DHCP server, the PC) and a
raw-Ethernet datagram socket: this script, a second host on the segment
(02:00:00:00:00:78). Checks:
  - `acd selftest`: the conflict rules and the DHCPDECLINE layout
  - the first lease: the guest probes it (ARP, sender 0.0.0.0) before use;
    this script answers the first probe as the address's owner; the guest
    declines (a DHCPDECLINE frame: type 4, option 50 = the address, option
    54 = the server), says who has it, and asks again 10 s later
  - the second attempt: 3 unanswered probes 1-2 s apart (PROBE_MIN/MAX),
    then BOUND and 2 announcements (sender = target = the address) ~2 s apart
  - defence: another MAC claims the address: logged, one announcement back,
    a second claim within 10 s gets none (DEFEND_INTERVAL), the address is
    kept; `acd` counts both kinds of conflict
  - `acd off` / `acd on`

Usage: python3 test/qemu_acd_test.py build/dhruva.elf
"""
import os
import re
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import phase4_milestone as p4  # noqa: E402
from qemu_shared_stress_test import Guest  # noqa: E402

GUEST_PORT, HOST_PORT = 21534, 21535
HMAC = bytes.fromhex("020000000078")
BCAST = b"\xff" * 6


def arp(op, smac, sip, tmac, tip):
    return struct.pack("!HHBBH6s4s6s4s", 1, 0x0800, 6, 4, op, smac, socket.inet_aton(sip), tmac, socket.inet_aton(tip))


def parse_arp(f):
    """(op, sender mac, sender ip, target ip, eth src) or None"""
    if len(f) < 42 or f[12:14] != b"\x08\x06":
        return None
    op, smac, sip, tip = struct.unpack("!6xH6s4s6x4s", f[14:42])
    return op, smac, socket.inet_ntoa(sip), socket.inet_ntoa(tip), f[6:12]


def parse_dhcp(f):
    """(message type, options dict) of a DHCP client->server frame, or None"""
    if len(f) < 42 + 240 or f[12:14] != b"\x08\x00" or f[23] != 17:
        return None
    ihl = (f[14] & 15) * 4
    u = 14 + ihl
    if struct.unpack("!H", f[u + 2:u + 4])[0] != 67:
        return None
    d = f[u + 8:]
    if d[236:240] != b"\x63\x82\x53\x63":
        return None
    opts, p = {}, 240
    while p < len(d) and d[p] != 255:
        if d[p] == 0:
            p += 1
            continue
        opts[d[p]] = d[p + 2:p + 2 + d[p + 1]]
        p += 2 + d[p + 1]
    return opts.get(53, b"\0")[0], opts


class Seg:
    def __init__(self):
        self.s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.s.bind(("127.0.0.1", HOST_PORT))
        self.frames = []
        self.lock = threading.Lock()
        self.run = True
        self.answer_probes = 1      # answer this many probes as the owner
        self.answered = []
        threading.Thread(target=self._rx, daemon=True).start()

    def _rx(self):
        self.s.settimeout(0.5)
        while self.run:
            try:
                f, _ = self.s.recvfrom(4096)
            except socket.timeout:
                continue
            with self.lock:
                self.frames.append((time.time(), f))
            a = parse_arp(f)
            if a and a[0] == 1 and a[2] == "0.0.0.0" and self.answer_probes > 0:
                self.answer_probes -= 1
                self.answered.append(a[3])
                self.send(a[4] + HMAC + b"\x08\x06" + arp(2, HMAC, a[3], a[1], "0.0.0.0"))

    def send(self, frame):
        self.s.sendto(frame, ("127.0.0.1", GUEST_PORT))

    def mark(self):
        with self.lock:
            return len(self.frames)

    def since(self, m):
        with self.lock:
            return list(self.frames[m:])


def main():
    elf = sys.argv[1]
    ok = True

    def check(cond, label, detail=""):
        nonlocal ok
        print(("[PASS] " if cond else "[FAIL] ") + label, flush=True)
        if not cond and detail:
            print("    " + "\n    ".join(str(detail).strip().splitlines()[-14:]))
        ok &= bool(cond)

    seg = Seg()
    tmp = tempfile.mkdtemp(prefix="acd_")
    sd = os.path.join(tmp, "sd.img")
    with open(sd, "wb") as f:
        f.truncate(64 * 1024 * 1024)
    q = subprocess.Popen([p4.QEMU_BIN, "-M", p4.MACHINE, "-nographic", "-kernel", elf,
                          "-drive", f"file={sd},if=sd,format=raw,cache=writethrough",
                          "-device", "usb-net,netdev=b0",
                          "-netdev", "hubport,id=b0,hubid=0",
                          "-netdev", "user,id=u0,ipv4=on",
                          "-netdev", "hubport,id=b1,hubid=0,netdev=u0",
                          "-netdev", f"dgram,id=d0,local.type=inet,local.host=127.0.0.1,local.port={GUEST_PORT},"
                                     f"remote.type=inet,remote.host=127.0.0.1,remote.port={HOST_PORT}",
                          "-netdev", "hubport,id=b2,hubid=0,netdev=d0"],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    g = Guest.__new__(Guest)
    g.q, g.buf, g.lock = q, b"", threading.Lock()
    threading.Thread(target=g._read, daemon=True).start()
    try:
        check(g.wait(0, "recovery scan complete", 180), "guest up")
        out = g.cmd("acd selftest", "acd selftest:", 20)
        check("all passed" in out, "`acd selftest`: RFC 5227 conflict rules, DHCPDECLINE layout", out)

        # the first lease is answered as taken
        check(g.wait(0, "is already used by", 120), "the first lease: a probe answered -> conflict", g.since(0)[-800:])
        log = g.since(0)
        m = re.search(r"DHCP: checking that (\S+) is free", log)
        ip = m.group(1) if m else "10.0.2.15"
        check(m is not None and seg.answered and seg.answered[0] == ip, f"the guest probed {ip} before using it")
        check(f"{ip} is already used by 02:00:00:00:00:78 -- declined" in log, "the conflict names the other host, the lease is declined", log[-600:])
        check(g.wait(0, "asking for another address", 60), "a new request after the decline", g.since(0)[-300:])
        check(g.wait(0, "BOUND ip=", 90), "the second attempt binds", g.since(0)[-500:])
        time.sleep(5)   # the second announcement
        # the whole sequence may run during boot, before this script looks:
        # judge it by the frames' own timestamps
        frames = seg.since(0)
        t_d = next((t for t, f in frames if parse_dhcp(f) and parse_dhcp(f)[0] == 4), None)
        decl = next((parse_dhcp(f)[1] for t, f in frames if parse_dhcp(f) and parse_dhcp(f)[0] == 4), None)
        check(decl is not None and decl.get(50) == socket.inet_aton(ip) and 54 in decl and 12 not in decl,
              "a DHCPDECLINE went out: type 4, requested address, server identifier, no host name", decl)
        before = log.split("checking that")[1] if "checking that" in log else ""
        check("BOUND ip=" not in before.split("declined")[0], "the declined address was never used (no BOUND before the decline)")
        t_disc = next((t for t, f in frames if t_d and t > t_d and parse_dhcp(f) and parse_dhcp(f)[0] == 1), None)
        check(t_d is not None and t_disc is not None and t_disc - t_d >= 9, f"the next DISCOVER only ~10 s after the decline ({(t_disc - t_d) if t_d and t_disc else None})")
        after = [(t, parse_arp(f)) for t, f in frames if t_disc and t > t_disc and parse_arp(f)]
        probes = [(t, a) for t, a in after if a[0] == 1 and a[2] == "0.0.0.0"]
        ann = [(t, a) for t, a in after if a[2] == a[3] != "0.0.0.0"]
        check(len(probes) == 3, f"3 probes before binding ({len(probes)})")
        gaps = [round(probes[i + 1][0] - probes[i][0], 2) for i in range(len(probes) - 1)]
        check(len(gaps) == 2 and all(0.8 <= x <= 2.6 for x in gaps), f"probes 1-2 s apart (PROBE_MIN/MAX; seen {gaps})")
        bip = ann[0][1][2] if ann else ip
        check(len(ann) == 2, f"2 announcements after binding ({len(ann)}, address {bip})")
        if len(ann) == 2:
            check(1.5 <= ann[1][0] - ann[0][0] <= 3.0, f"announcements ~2 s apart ({ann[1][0] - ann[0][0]:.1f} s)")
            check(probes and probes[-1][0] < ann[0][0], "announced only after the probes")
        gmac = ann[0][1][1] if ann else (probes[0][1][1] if probes else None)

        # defence. sshd reads the wired NIC in the background (as on the
        # board); without it frames wait for the DHCP client's next poll
        out = g.cmd("sshd start", "sessions this boot", 20)
        check("running" in out, "sshd running (the background reader of the wired NIC)", out)
        time.sleep(1)
        mk = seg.mark()
        mlog = g.mark()
        seg.send(BCAST + HMAC + b"\x08\x06" + arp(1, HMAC, bip, b"\0" * 6, "10.0.2.2"))
        check(g.wait(mlog, "-- defended (announcement sent), address kept", 15), "another MAC claiming our address: logged and defended", g.since(mlog)[-300:])
        time.sleep(1.5)
        seg.send(BCAST + HMAC + b"\x08\x06" + arp(1, HMAC, bip, b"\0" * 6, "10.0.2.2"))
        time.sleep(2.5)
        defs = [f for _, f in seg.since(mk) if parse_arp(f) and parse_arp(f)[1] == gmac and parse_arp(f)[2] == parse_arp(f)[3] == bip]
        check(len(defs) == 1, f"one defence per 10 s (DEFEND_INTERVAL): {len(defs)} announcement(s) for 2 claims")
        out = g.cmd("ifconfig", "ip=", 10)
        check("BOUND" in out and bip in out, "the address is kept", out)
        mm = None
        for _ in range(15):   # the background reader may lag behind with three QEMUs busy
            out = g.cmd("acd", "conflicts while bound", 10)
            mm = re.search(r"declined \(in use while probing\): (\d+), conflicts while bound \(defended\): (\d+)", out)
            if mm and mm.group(2) == "2":
                break
            time.sleep(1)
        check(mm is not None and mm.group(1) == "1" and mm.group(2) == "2", f"`acd` counts them ({mm.group(0) if mm else out[-200:]})", out)

        out = g.cmd("acd off", "acd:", 10)
        check("off (new addresses are used without probing)" in out, "`acd off` switches probing off", out)
        out = g.cmd("acd on", "acd:", 10)
        check("acd: address conflict detection (RFC 5227) on" in out, "`acd on` again", out)
    finally:
        seg.run = False
        q.kill()
        q.wait()
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
