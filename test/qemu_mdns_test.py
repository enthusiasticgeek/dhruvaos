#!/usr/bin/env python3
"""mDNS / DNS-SD and IGMP / MLD on a real Ethernet segment (2026-12-24).

QEMU's user network (slirp) drops multicast, so the board's USB NIC sits on
a QEMU hub with two other ports: slirp (DHCP, IPv6 router advertisements)
and a `dgram` socket that carries raw Ethernet frames to this script over
local UDP. The script is then a second host on the same segment: it sees
every frame the board sends and injects its own -- over IPv4 and IPv6.

Checked: IGMPv3 / MLDv2 reports for the mDNS groups when joining; probing
and announcing `qemu-mdns.local`; answers to A, AAAA, PTR (DNS-SD) and SRV
questions over both families, with additional records; a one-shot (legacy)
query answered by unicast with its ID; IGMPv3, IGMPv2 and MLDv2 queries
answered with the right report version; a conflicting answer renames the
board; `mdns selftest`; `mdns off` sends goodbyes (TTL 0).

Usage: python3 test/qemu_mdns_test.py build/dhruva.elf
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

GUEST_PORT, HOST_PORT = 21524, 21525
HMAC = bytes.fromhex("020000000077")          # this script's MAC on the segment
HIP = "10.0.2.77"
HLL = bytes.fromhex("fe800000000000000000000000000077")


def csum(b):
    if len(b) % 2:
        b += b"\0"
    s = sum(struct.unpack("!%dH" % (len(b) // 2), b))
    while s >> 16:
        s = (s & 0xFFFF) + (s >> 16)
    return (~s) & 0xFFFF


def ip4(src, dst, proto, payload, ttl=255, opts=b""):
    ihl = 5 + len(opts) // 4
    h = struct.pack("!BBHHHBBH4s4s", 0x40 | ihl, 0, 20 + len(opts) + len(payload), 0, 0, ttl, proto, 0,
                    socket.inet_aton(src), socket.inet_aton(dst)) + opts
    h = h[:10] + struct.pack("!H", csum(h)) + h[12:]
    return h + payload


def udp4(src, dst, sport, dport, data):
    u = struct.pack("!HHHH", sport, dport, 8 + len(data), 0) + data
    ph = socket.inet_aton(src) + socket.inet_aton(dst) + struct.pack("!BBH", 0, 17, len(u))
    c = csum(ph + u) or 0xFFFF
    return u[:6] + struct.pack("!H", c) + u[8:]


def mc_mac4(dst):
    a = socket.inet_aton(dst)
    return bytes([1, 0, 0x5E, a[1] & 0x7F, a[2], a[3]])


def eth(dst, etype, payload):
    return dst + HMAC + struct.pack("!H", etype) + payload


def ip6(src, dst, nh, payload, hl=255, hbh=None):
    if hbh is not None:
        payload = bytes([nh, 0]) + hbh + payload
        nh = 0
    return struct.pack("!IHBB", 0x60000000, len(payload), nh, hl) + src + dst + payload


def l4_6(src, dst, nh, l4):
    ph = src + dst + struct.pack("!IxxxB", len(l4), nh)
    return csum(ph + l4)


def udp6(src, dst, sport, dport, data):
    u = struct.pack("!HHHH", sport, dport, 8 + len(data), 0) + data
    c = l4_6(src, dst, 17, u) or 0xFFFF
    return u[:6] + struct.pack("!H", c) + u[8:]


def dns_name(name):
    out = b""
    for lab in name.rstrip(".").split("."):
        out += bytes([len(lab)]) + lab.encode()
    return out + b"\0"


def dns_query(qs, qid=0, answers=b"", an=0, flags=0):
    body = b"".join(dns_name(n) + struct.pack("!HH", t, c) for n, t, c in qs)
    return struct.pack("!HHHHHH", qid, flags, len(qs), an, 0, 0) + body + answers


def read_name(m, p):
    labels, jumps, end = [], 0, None
    while True:
        ln = m[p]
        if ln == 0:
            p += 1
            break
        if ln & 0xC0 == 0xC0:
            if end is None:
                end = p + 2
            p = ((ln & 0x3F) << 8) | m[p + 1]
            jumps += 1
            if jumps > 20:
                raise ValueError("loop")
            continue
        labels.append(m[p + 1:p + 1 + ln].decode(errors="replace"))
        p += 1 + ln
    return ".".join(labels).lower(), (end if end is not None else p)


def parse_dns(m):
    qid, flags, qd, an, ns, ar = struct.unpack("!HHHHHH", m[:12])
    p = 12
    qs = []
    for _ in range(qd):
        n, p = read_name(m, p)
        t, c = struct.unpack("!HH", m[p:p + 4])
        p += 4
        qs.append((n, t, c))
    rrs = []
    for sec, cnt in (("an", an), ("ns", ns), ("ar", ar)):
        for _ in range(cnt):
            n, p = read_name(m, p)
            t, c, ttl, rl = struct.unpack("!HHIH", m[p:p + 10])
            rd = m[p + 10:p + 10 + rl]
            if t == 12:
                rd = read_name(m, p + 10)[0]
            elif t == 33:
                rd = (struct.unpack("!HHH", rd[:6]), read_name(m, p + 16)[0])
            rrs.append((sec, n, t, c, ttl, rd))
            p += 10 + rl
    return {"id": qid, "flags": flags, "qs": qs, "rrs": rrs}


class Seg:
    """This script's end of the segment: every frame the board sends."""
    def __init__(self):
        self.s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.s.bind(("127.0.0.1", HOST_PORT))
        self.frames = []
        self.lock = threading.Lock()
        self.run = True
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

    def send(self, frame):
        self.s.sendto(frame, ("127.0.0.1", GUEST_PORT))

    def mark(self):
        with self.lock:
            return len(self.frames)

    def since(self, m):
        with self.lock:
            return [f for _, f in self.frames[m:]]

    def wait(self, m, pred, sec):
        end = time.time() + sec
        while time.time() < end:
            for f in self.since(m):
                r = pred(f)
                if r:
                    return r
            time.sleep(0.1)
        return None


def mdns4(f):
    """an IPv4 mDNS message from the board: (dst ip, dport, parsed) or None"""
    if len(f) < 42 or f[12:14] != b"\x08\x00" or f[23] != 17 or f[6:12] == HMAC:
        return None
    ihl = (f[14] & 15) * 4
    u = 14 + ihl
    sport, dport = struct.unpack("!HH", f[u:u + 4])
    if sport != 5353:
        return None
    try:
        return (socket.inet_ntoa(f[30:34]), dport, parse_dns(f[u + 8:]), f[22])
    except Exception:
        return None


def mdns6(f):
    if len(f) < 62 or f[12:14] != b"\x86\xdd" or f[20] != 17 or f[6:12] == HMAC:
        return None
    sport, dport = struct.unpack("!HH", f[54:58])
    if sport != 5353:
        return None
    try:
        return (f[38:54], dport, parse_dns(f[62:]), f[21])
    except Exception:
        return None


def igmp(f):
    """an IGMP message from the board: (type, dst, groups) or None"""
    if len(f) < 34 or f[12:14] != b"\x08\x00" or f[23] != 2 or f[6:12] == HMAC:
        return None
    ihl = (f[14] & 15) * 4
    g = f[14 + ihl:]
    t = g[0]
    if t == 0x22:
        n = struct.unpack("!H", g[6:8])[0]
        recs = [(g[8 + i * 8], socket.inet_ntoa(g[12 + i * 8:16 + i * 8])) for i in range(n)]
        return (t, socket.inet_ntoa(f[30:34]), recs, f[22], ihl)
    if t in (0x16, 0x17):
        return (t, socket.inet_ntoa(f[30:34]), [(0, socket.inet_ntoa(g[4:8]))], f[22], ihl)
    return None


def mld(f):
    """an MLD message from the board: (type, groups) or None"""
    if len(f) < 70 or f[12:14] != b"\x86\xdd" or f[6:12] == HMAC:
        return None
    if f[20] != 0 or f[54] != 58:          # Hop-by-Hop, then ICMPv6
        return None
    i = f[62:]
    t = i[0]
    if t == 143:
        n = struct.unpack("!H", i[6:8])[0]
        return (t, [(i[8 + k * 20], i[12 + k * 20:28 + k * 20].hex()) for k in range(n)], f[21])
    if t in (131, 132):
        return (t, [(0, i[8:24].hex())], f[21])
    return None


def main():
    elf = sys.argv[1]
    ok = True

    def check(cond, label, detail=""):
        nonlocal ok
        print(("[PASS] " if cond else "[FAIL] ") + label, flush=True)
        if not cond and detail:
            print("   ", "\n    ".join(str(detail).strip().splitlines()[-14:]))
        ok &= bool(cond)

    seg = Seg()
    tmp = tempfile.mkdtemp(prefix="mdns_")
    sd = os.path.join(tmp, "sd.img")
    with open(sd, "wb") as f:
        f.truncate(64 * 1024 * 1024)
    q = subprocess.Popen([p4.QEMU_BIN, "-M", p4.MACHINE, "-nographic", "-kernel", elf,
                          "-drive", f"file={sd},if=sd,format=raw,cache=writethrough",
                          "-device", "usb-net,netdev=b0",
                          "-netdev", "hubport,id=b0,hubid=0",
                          "-netdev", "user,id=u0,ipv4=on,ipv6=on",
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
        for _ in range(20):
            if "BOUND" in g.cmd("ifconfig", "BOUND", 8):
                break
        # sshd reads the wired NIC in the background (as on the board, where
        # it is on); without it frames wait for task_e's next pass
        out = g.cmd("sshd start", "sessions this boot", 20)
        check("running" in out, "sshd running (the background reader of the wired NIC)", out)
        # 2026-12-24: under QEMU mDNS is off until `mdns on` -- slirp sends
        # guest multicast out of the PC's network, and test guests took the
        # real board's name on the home LAN. This guest also uses its own
        # name, so even its announcements cannot clash with a board.
        out = g.cmd("mdns", "mdns:", 8)
        check("mdns: off" in out, "QEMU: mDNS off by default (nothing announced on the PC's network)", out)
        out = g.cmd("hostname qemu-mdns", "\n", 8) + g.cmd("mdns on", "mdns:", 8)
        out = ""
        for _ in range(30):
            out = g.cmd("mdns", "mdns:", 8)
            if "answering" in out:
                break
            time.sleep(1)
        check("qemu-mdns.local -- answering" in out, "mdns: qemu-mdns.local answering (probed, announced)", out)
        ip_out = g.cmd("ifconfig", "BOUND", 8)
        m = re.search(r"(10\.0\.2\.\d+)", ip_out)
        board_ip = m.group(1) if m else "10.0.2.15"
        frames = seg.since(0)

        # joining: IGMPv3 report for 224.0.0.251 (to 224.0.0.22, TTL 1, Router Alert), MLDv2 with ff02::fb
        rep = next((r for r in map(igmp, frames) if r and r[0] == 0x22 and any(gr == "224.0.0.251" for _, gr in r[2])), None)
        check(rep is not None and rep[1] == "224.0.0.22" and rep[3] == 1 and rep[4] == 24,
              "IGMPv3 report for 224.0.0.251 when joining (to 224.0.0.22, TTL 1, Router Alert)", rep)
        m6 = next((r for r in map(mld, frames) if r and r[0] == 143 and any(gr == "ff0200000000000000000000000000fb" for _, gr in r[1])), None)
        check(m6 is not None and m6[2] == 1, "MLDv2 report for ff02::fb (Hop-by-Hop Router Alert, hop limit 1)", m6)
        check(m6 is not None and any(gr.startswith("ff0200000000000000000001ff") for _, gr in m6[1]),
              "MLDv2 report also lists a solicited-node group (neighbor discovery behind snooping switches)", m6)
        is_probe = lambda r: r and r[2]["flags"] == 0 and any(qn == "qemu-mdns.local" for qn, _, _ in r[2]["qs"])
        probes = [r for r in map(mdns4, frames) if is_probe(r)]
        probes6 = [r for r in map(mdns6, frames) if is_probe(r)]
        # probing starts once either family can send; each probe goes out on every family ready then
        check(max(len(probes), len(probes6)) >= 3 and all(r[3] == 255 for r in probes + probes6) and (probes6 or probes)[0][2]["qs"][0][2] & 0x8000,
              f"3 probes for qemu-mdns.local (IPv4 {len(probes)}, IPv6 {len(probes6)}; the first with the unicast-response bit, TTL/hop limit 255)", (probes + probes6)[:1])
        check(probes and any(rr[2] == 1 for rr in probes[-1][2]["rrs"] if rr[0] == "ns"), "probes carry our records in the authority section (for the tie-break)", probes[-1:])
        ann = [r for r in map(mdns4, frames) if r and r[2]["flags"] & 0x8000 and r[0] == "224.0.0.251"]
        a_rec = [rr for r in ann for rr in r[2]["rrs"] if rr[2] == 1 and rr[1] == "qemu-mdns.local"]
        check(len(ann) >= 2 and a_rec and socket.inet_ntoa(a_rec[0][5]) == board_ip and a_rec[0][3] == 0x8001,
              f"announced: A qemu-mdns.local = {board_ip} (cache-flush), at least twice", ann[:1])
        ann6 = [r for r in map(mdns6, frames) if r and r[2]["flags"] & 0x8000]
        check(len(ann6) >= 1, "announced over IPv6 too (to ff02::fb)", len(ann6))

        # a query from this host over IPv4: A, with AAAA as additional records
        mk = seg.mark()
        msg = dns_query([("qemu-mdns.local", 1, 1)])
        seg.send(eth(mc_mac4("224.0.0.251"), 0x0800, ip4(HIP, "224.0.0.251", 17, udp4(HIP, "224.0.0.251", 5353, 5353, msg))))
        r = seg.wait(mk, lambda f: (lambda x: x if x and x[2]["flags"] & 0x8000 and any(rr[2] == 1 for rr in x[2]["rrs"] if rr[0] == "an") else None)(mdns4(f)), 5)
        check(r is not None and r[0] == "224.0.0.251", "IPv4 query A qemu-mdns.local: multicast answer", r)
        if r:
            ans = [rr for rr in r[2]["rrs"] if rr[0] == "an" and rr[2] == 1]
            addl6 = [rr for rr in r[2]["rrs"] if rr[0] == "ar" and rr[2] == 28]
            check(ans and socket.inet_ntoa(ans[0][5]) == board_ip and ans[0][4] == 120, f"answer A {board_ip}, TTL 120", ans)
            check(len(addl6) >= 1, "AAAA records as additional records", r[2]["rrs"])
        # over IPv6: AAAA
        mk = seg.mark()
        msg = dns_query([("QEMU-Mdns.local", 28, 1)])         # case-insensitive
        grp6 = bytes.fromhex("ff0200000000000000000000000000fb")
        seg.send(eth(bytes.fromhex("3333000000fb"), 0x86DD, ip6(HLL, grp6, 17, udp6(HLL, grp6, 5353, 5353, msg))))
        r = seg.wait(mk, lambda f: (lambda x: x if x and x[2]["flags"] & 0x8000 and any(rr[2] == 28 for rr in x[2]["rrs"] if rr[0] == "an") else None)(mdns6(f)), 5)
        check(r is not None and r[0] == grp6, "IPv6 query AAAA QEMU-Mdns.local (any case): multicast answer to ff02::fb", r)
        if r:
            aaaa = [rr[5].hex() for rr in r[2]["rrs"] if rr[0] == "an" and rr[2] == 28]
            check(any(a.startswith("fe80") for a in aaaa) and any(a.startswith("fec0") for a in aaaa),
                  "AAAA: the link-local and the SLAAC (fec0::) address", aaaa)
        # DNS-SD: browse for SSH servers, resolve the instance
        time.sleep(1.1)
        mk = seg.mark()
        msg = dns_query([("_ssh._tcp.local", 12, 1)])
        seg.send(eth(mc_mac4("224.0.0.251"), 0x0800, ip4(HIP, "224.0.0.251", 17, udp4(HIP, "224.0.0.251", 5353, 5353, msg))))
        r = seg.wait(mk, lambda f: (lambda x: x if x and any(rr[2] == 12 for rr in x[2]["rrs"]) else None)(mdns4(f)), 5)
        ptr = [rr for rr in (r[2]["rrs"] if r else []) if rr[2] == 12]
        srv = [rr for rr in (r[2]["rrs"] if r else []) if rr[2] == 33]
        check(ptr and ptr[0][5] == "qemu-mdns._ssh._tcp.local", "DNS-SD browse _ssh._tcp.local: PTR -> qemu-mdns._ssh._tcp.local", r)
        check(srv and srv[0][5][0][2] == 22 and srv[0][5][1] == "qemu-mdns.local", "SRV (additional): port 22 on qemu-mdns.local", srv)
        # a one-shot query from port 40000: unicast to us, its ID, the question, TTL <= 10
        mk = seg.mark()
        msg = dns_query([("qemu-mdns.local", 1, 1)], qid=0xBEEF)
        seg.send(eth(mc_mac4("224.0.0.251"), 0x0800, ip4(HIP, "224.0.0.251", 17, udp4(HIP, "224.0.0.251", 40000, 5353, msg))))
        r = seg.wait(mk, lambda f: (lambda x: x if x and x[1] == 40000 else None)(mdns4(f)), 5)
        check(r is not None and r[0] == HIP and r[2]["id"] == 0xBEEF and r[2]["qs"] and all(rr[4] <= 10 for rr in r[2]["rrs"]),
              "one-shot query (port 40000): unicast reply with its ID and question, TTL <= 10", r)

        # IGMP queries: v3 general query -> v3 report; v2 query -> v2 report
        mk = seg.mark()
        q3 = struct.pack("!BBH4sBBH", 0x11, 10, 0, b"\0\0\0\0", 2, 125, 0)       # max resp 1 s
        q3 = q3[:2] + struct.pack("!H", csum(q3)) + q3[4:]
        seg.send(eth(mc_mac4("224.0.0.1"), 0x0800, ip4(HIP, "224.0.0.1", 2, q3, ttl=1, opts=b"\x94\x04\0\0")))
        r = seg.wait(mk, lambda f: (lambda x: x if x and x[0] == 0x22 else None)(igmp(f)), 4)
        check(r is not None and any(gr == "224.0.0.251" for _, gr in r[2]) and r[2][0][0] == 2,
              "IGMPv3 general query: v3 report, MODE_IS_EXCLUDE 224.0.0.251, within the 1 s max response", r)
        mk = seg.mark()
        q2 = struct.pack("!BBH4s", 0x11, 10, 0, b"\0\0\0\0")
        q2 = q2[:2] + struct.pack("!H", csum(q2)) + q2[4:]
        seg.send(eth(mc_mac4("224.0.0.1"), 0x0800, ip4(HIP, "224.0.0.1", 2, q2, ttl=1, opts=b"\x94\x04\0\0")))
        r = seg.wait(mk, lambda f: (lambda x: x if x and x[0] == 0x16 else None)(igmp(f)), 4)
        check(r is not None and r[1] == "224.0.0.251", "IGMPv2 query: v2 report sent to the group itself (compatibility mode)", r)
        # MLDv2 general query from a link-local router (Hop-by-Hop Router Alert, hop limit 1)
        mk = seg.mark()
        allnodes = bytes.fromhex("ff020000000000000000000000000001")
        mq = struct.pack("!BBHHH16sBBH", 130, 0, 0, 1000, 0, b"\0" * 16, 2, 125, 0)
        mq = mq[:2] + struct.pack("!H", l4_6(HLL, allnodes, 58, mq)) + mq[4:]
        seg.send(eth(bytes.fromhex("333300000001"), 0x86DD, ip6(HLL, allnodes, 58, mq, hl=1, hbh=b"\x05\x02\x00\x00\x01\x00")))
        r = seg.wait(mk, lambda f: (lambda x: x if x and x[0] == 143 else None)(mld(f)), 4)
        check(r is not None and any(gr == "ff0200000000000000000000000000fb" and t == 2 for t, gr in r[1]),
              "MLDv2 general query (with Router Alert): MODE_IS_EXCLUDE ff02::fb", r)
        out = g.cmd("mcast", "malformed", 8)
        check("224.0.0.251" in out and "ff02::fb" in out and "IGMPv2 querier" in out, "`mcast` lists the groups, the IGMPv2 querier", out)

        out = g.cmd("mdns selftest", "mdns selftest: all passed", 20) + g.cmd("", "zz", 1)
        check("all passed" in out and "FAIL" not in out, "mdns selftest: crafted messages through the receive path", out[-1500:])
        for _ in range(10):
            if "answering" in g.cmd("mdns", "mdns:", 5):
                break
            time.sleep(1)

        # a conflict: another host answers for qemu-mdns.local with its own address
        resp = struct.pack("!HHHHHH", 0, 0x8400, 0, 1, 0, 0) + dns_name("qemu-mdns.local") + struct.pack("!HHIH", 1, 0x8001, 120, 4) + socket.inet_aton(HIP)
        mk = g.mark()
        seg.send(eth(mc_mac4("224.0.0.251"), 0x0800, ip4(HIP, "224.0.0.251", 17, udp4(HIP, "224.0.0.251", 5353, 5353, resp))))
        check(g.wait(mk, "now qemu-mdns-2.local", 10), "a conflicting answer renames the board: qemu-mdns-2.local", g.since(mk))
        check(f"claimed by {HIP}: an A record with another address ({HIP})" in g.since(mk),
              "the conflict names its sender and the record", g.since(mk))

        # 2026-12-24: our own records coming back from our own address are
        # never a conflict (the real board renamed itself twice next to WiFi
        # events)
        for _ in range(10):
            if "answering" in g.cmd("mdns", "mdns:", 5):
                break
            time.sleep(1)
        own = struct.pack("!HHHHHH", 0, 0x8400, 0, 1, 0, 0) + dns_name("qemu-mdns-2.local") + struct.pack("!HHIH", 1, 0x8001, 120, 4) + socket.inet_aton(board_ip)
        mk = g.mark()
        seg.send(eth(mc_mac4("224.0.0.251"), 0x0800, ip4(board_ip, "224.0.0.251", 17, udp4(board_ip, "224.0.0.251", 5353, 5353, own))))
        time.sleep(3)
        check("now qemu-mdns-3.local" not in g.since(mk), "our own A record from our own address: no conflict, no rename", g.since(mk)[-300:])

        # 2026-12-24: RFC 826 merge -- a host that ARPs the board is cached
        nmac, nip = bytes.fromhex("020000000079"), "10.0.2.79"
        arpq = struct.pack("!HHBBH", 1, 0x0800, 6, 4, 1) + nmac + socket.inet_aton(nip) + b"\0" * 6 + socket.inet_aton(board_ip)
        mk = seg.mark()
        seg.send(eth(b"\xff" * 6, 0x0806, arpq))
        rep = seg.wait(mk, lambda f: f if len(f) >= 42 and f[12:14] == b"\x08\x06" and f[20:22] == b"\x00\x02" and f[38:42] == socket.inet_aton(nip) else None, 5)
        check(rep is not None and rep[0:6] == nmac, "ARP request from a new host answered (to its MAC)", rep)
        out = g.cmd("netstat", "TCP connections", 10)
        check(f"{nip} -> 02:00:00:00:00:79" in out, "RFC 826 merge: the asking host is in the board's ARP cache", out[-400:])

        for _ in range(10):
            if "answering" in g.cmd("mdns", "mdns:", 5):
                break
            time.sleep(1)
        # off: goodbye (TTL 0) for what was announced
        mk = seg.mark()
        out = g.cmd("mdns off", "mdns:", 8)
        r = seg.wait(mk, lambda f: (lambda x: x if x and x[2]["rrs"] and all(rr[4] == 0 for rr in x[2]["rrs"]) else None)(mdns4(f)), 5)
        check(r is not None, "mdns off: goodbye announcement (TTL 0)", r)
        check("mdns: off" in out, "mdns off reported", out)
        out = g.cmd("mdns on", "mdns:", 8)
        check("mdns:" in out, "mdns on again", out)
    finally:
        seg.run = False
        q.kill()
        q.wait()
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
