#!/usr/bin/env python3
"""QEMU test: malformed DHCP and DNS replies (net/dhcp.vani, net/dns.vani),
2026-12-26.

Closes the gap qemu_netfuzz_test left open (it fuzzes sshd and tlsd, which
QEMU's user network can reach; DHCP and DNS replies need a raw peer). The
guest's usb-net is on a raw-Ethernet datagram socket and nothing else: this
script is the only other host -- DHCP server, DNS server (10.0.9.1 and
fe80::99) and ARP/NDP peer. Every case is built to reach the parser (right
transaction ID, UDP checksum, cookie, op; DNS: from the server asked, port
53, echoing the question); `netstat` counts the replies that reached it and
the test compares.

  - DHCP OFFERs: seeded random option areas, TLV lists with overlong and
    zero lengths, pad floods past the 64-option bound, END before the
    wanted option, option 53/54 with wrong lengths, mutated valid offers,
    UDP lengths claiming less/more than the frame; yiaddr 0, so none is
    taken -- every option walk runs on hostile input
  - then a valid OFFER, and malformed ACKs on every REQUEST: rejects first
    (wrong type, address 0, broken lengths), then one ACK the client takes
    with hostile lease/DNS/router/mask/NTP options; a short lease keeps the
    renewals coming. A last valid ACK: the lease must be the right one
  - DNS over IPv4 and IPv6: per lookup, replies with a wrong ID (parsed
    and ignored), then one with the right ID: compression loops, pointers
    past the end, record lengths past the end, label lengths 64-191,
    absurd counts, truncation, random tails, A records of 3/5 bytes; with
    no A record the guest asks AAAA, which gets the same treatment.
    Every 8th lookup gets a valid answer and must print it
  - no fault, the counters match, the guest still answers and resolves

Usage: python3 test/qemu_dhcpdns_fuzz_test.py build/dhruva.elf
"""
import os
import random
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
import qemu_mdns_test as mt  # noqa: E402  (csum, ip4, udp4, ip6, udp6, dns_name)

GUEST_PORT, HOST_PORT = 21544, 21545
HMAC = bytes.fromhex("020000000099")
SIP, YIP = "10.0.9.1", "10.0.9.15"
SLL = bytes.fromhex("fe800000000000000000000000000099")
BCAST = b"\xff" * 6
GOOD_A = "10.0.9.77"


def eth(dst, etype, payload):
    return dst + HMAC + struct.pack("!H", etype) + payload


def arp_reply(gmac, gip):
    a = struct.pack("!HHBBH6s4s6s4s", 1, 0x0800, 6, 4, 2, HMAC, socket.inet_aton(SIP), gmac, socket.inet_aton(gip))
    return eth(gmac, 0x0806, a)


def dhcp_msg(xid, chaddr, yiaddr, opts, op=2, cookie=b"\x63\x82\x53\x63"):
    fixed = struct.pack("!BBBBIHH4s4s4s4s", op, 1, 6, 0, xid, 0, 0, b"\0" * 4, socket.inet_aton(yiaddr),
                        socket.inet_aton(SIP), b"\0" * 4)
    return fixed + chaddr + b"\0" * 10 + b"\0" * 192 + cookie + opts


def dhcp_frame(gmac, msg, udp_len_delta=0, bad_csum=False):
    ulen = 8 + len(msg) + udp_len_delta
    u = struct.pack("!HHHH", 67, 68, ulen, 0) + msg
    # the checksum covers the datagram as its length field claims it (a
    # receiver checks what the header says, not what the frame carries)
    cov = u[:ulen] if ulen <= len(u) else u
    ph = socket.inet_aton(SIP) + socket.inet_aton("255.255.255.255") + struct.pack("!BBH", 0, 17, len(cov))
    c = mt.csum(ph + cov) or 0xFFFF
    if bad_csum:
        c ^= 0x5A5A
    u = u[:6] + struct.pack("!H", c) + u[8:]
    return eth(gmac, 0x0800, mt.ip4(SIP, "255.255.255.255", 17, u, ttl=64))


def opt(code, data):
    return bytes([code, len(data)]) + data


def good_opts(mtype, lease):
    return (opt(53, bytes([mtype])) + opt(54, socket.inet_aton(SIP)) + opt(51, struct.pack("!I", lease)) +
            opt(1, socket.inet_aton("255.255.255.0")) + opt(3, socket.inet_aton(SIP)) +
            opt(6, socket.inet_aton(SIP)) + b"\xff")


def fuzz_opts(rng, mtype):
    """a hostile option area; returns bytes"""
    k = rng.randrange(10)
    if k == 0:                                   # random bytes
        return bytes(rng.randrange(256) for _ in range(rng.randrange(0, 300)))
    if k == 1:                                   # random TLVs, last one overlong
        b = b""
        for _ in range(rng.randrange(1, 12)):
            c = rng.choice([1, 3, 6, 42, 51, 53, 54, rng.randrange(1, 255)])
            b += bytes([c, rng.randrange(0, 12)]) + bytes(rng.randrange(256) for _ in range(rng.randrange(0, 12)))
        return b + bytes([53, 200, mtype])
    if k == 2:                                   # pad flood past the 64-option bound
        return b"\0" * rng.randrange(60, 250) + opt(53, bytes([mtype])) + opt(54, socket.inet_aton(SIP))
    if k == 3:                                   # END before what is wanted
        return b"\xff" + opt(53, bytes([mtype])) + opt(54, socket.inet_aton(SIP))
    if k == 4:                                   # 53/54 with wrong lengths
        return bytes([53, rng.choice([0, 2, 255])]) + bytes([mtype]) + bytes([54, rng.choice([0, 3, 5, 255])]) + socket.inet_aton(SIP)
    if k == 5:                                   # a length byte as the last byte
        return opt(53, bytes([mtype])) + bytes([54])
    if k == 6:                                   # mutated valid options
        b = bytearray(good_opts(mtype, 3600))
        for _ in range(rng.randrange(1, 6)):
            b[rng.randrange(len(b))] = rng.randrange(256)
        return bytes(b)
    if k == 7:                                   # 64+ tiny options before 53
        return b"".join(opt(rng.randrange(1, 50), b"") for _ in range(rng.randrange(64, 120))) + opt(53, bytes([mtype]))
    if k == 8:                                   # huge option swallowing the rest
        return bytes([rng.randrange(1, 255), 255]) + bytes(rng.randrange(256) for _ in range(rng.randrange(0, 100)))
    return b""                                   # no options at all


def fuzz_ack_opts(rng):
    """an ACK the client takes (53=5, 51 sane first) followed by hostile options"""
    head = opt(53, b"\x05") + opt(51, struct.pack("!I", 8))
    tail = rng.choice([
        bytes([6, 3]) + b"\x0a\x00\x09", bytes([6, 255]) + socket.inet_aton(SIP), bytes([1, 0]), bytes([3, 7]) + b"\x01" * 7,
        bytes([42, 4]), b"\0" * 200 + opt(6, socket.inet_aton(SIP)), bytes(rng.randrange(256) for _ in range(rng.randrange(0, 200))),
        opt(6, b"\x00\x00\x00\x00") + opt(3, b"\xff\xff\xff\xff") + opt(1, b"\x00\x00\x00\x00"),
    ])
    return head + tail


# ---- DNS -------------------------------------------------------------------

# kinds whose answer record is invalid and must never be used: record
# length past the end (2), reserved label lengths 64-191 (3), truncated
# inside the record (5), an A/AAAA record of the wrong length (7). The
# others carry an in-bounds, well-formed record behind odd names or counts,
# which a parser may accept (it need not decompress an answer's name).
MUST_REFUSE = {2, 3, 5, 7}

def dns_bad(rng, query, qid):
    """a hostile reply to `query` (bytes of the guest's query), ID `qid`"""
    q = query[12:]                       # question as asked
    hdr = lambda an, fl=0x8180, qd=1, ns=0, ar=0: struct.pack("!HHHHHH", qid, fl, qd, an, ns, ar)
    k = rng.randrange(12)
    return k, _dns_bad(k, q, hdr, rng)


def _dns_bad(k, q, hdr, rng):
    if k == 0:                            # compression loop at the answer name
        p = 12 + len(q)
        return hdr(1) + q + bytes([0xC0 | (p >> 8), p & 0xFF]) + struct.pack("!HHIH", 1, 1, 60, 4) + b"\x0a\x00\x09\x4d"
    if k == 1:                            # pointer past the end
        return hdr(1) + q + b"\xc3\xff" + struct.pack("!HHIH", 1, 1, 60, 4) + b"\x0a\x00\x09\x4d"
    if k == 2:                            # rdlength past the end
        return hdr(1) + q + b"\xc0\x0c" + struct.pack("!HHIH", 1, 1, 60, 400) + b"\x0a\x00\x09\x4d"
    if k == 3:                            # reserved label lengths 64-191
        return hdr(1) + q + bytes([rng.randrange(64, 192)]) + b"abc\0" + struct.pack("!HHIH", 1, 1, 60, 4) + b"\x0a\x00\x09\x4d"
    if k == 4:                            # absurd counts
        return hdr(0xFFFF, ns=0xFFFF, ar=0xFFFF) + q + b"\xc0\x0c" + struct.pack("!HHIH", 1, 1, 60, 4) + b"\x0a\x00\x09\x4d"
    if k == 5:                            # truncated inside the answer
        r = hdr(1) + q + b"\xc0\x0c" + struct.pack("!HHIH", 1, 1, 60, 4) + b"\x0a\x00\x09\x4d"
        return r[:rng.randrange(len(hdr(1)) + len(q), len(r))]
    if k == 6:                            # random tail
        return hdr(rng.randrange(1, 6)) + q + bytes(rng.randrange(256) for _ in range(rng.randrange(0, 400)))
    if k == 7:                            # A / AAAA with a wrong rdlength
        t = struct.unpack("!H", q[-4:-2])[0]
        rl = rng.choice([3, 5, 15, 17, 0])
        return hdr(1) + q + b"\xc0\x0c" + struct.pack("!HHIH", t, 1, 60, rl) + b"\x0a" * rl
    if k == 8:                            # a long chain of pointers
        r = hdr(1) + q
        base = len(r)
        for i in range(60):
            r += bytes([0xC0 | ((base + 2 * (i + 1)) >> 8), (base + 2 * (i + 1)) & 0xFF])
        return r + b"\0" + struct.pack("!HHIH", 1, 1, 60, 4) + b"\x0a\x00\x09\x4d"
    if k == 9:                            # name of 300 bytes of labels
        return hdr(1) + q + (b"\x3f" + b"a" * 63) * 5 + b"\0" + struct.pack("!HHIH", 1, 1, 60, 4) + b"\x0a\x00\x09\x4d"
    if k == 10:                           # CNAME pointing at itself, no address
        p = 12 + len(q)
        return hdr(1) + q + b"\xc0\x0c" + struct.pack("!HHIH", 5, 1, 60, 2) + bytes([0xC0 | (p >> 8), p & 0xFF])
    return hdr(0, fl=0x8183) + q          # NXDOMAIN


def dns_good(query, qid):
    q = query[12:]
    return struct.pack("!HHHHHH", qid, 0x8180, 1, 1, 0, 0) + q + b"\xc0\x0c" + struct.pack("!HHIH", 1, 1, 60, 4) + socket.inet_aton(GOOD_A)


class Peer:
    def __init__(self, seed):
        self.rng = random.Random(seed)
        self.s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.s.bind(("127.0.0.1", HOST_PORT))
        self.lock = threading.Lock()
        self.run = True
        self.gmac = None
        self.gll = None
        self.xid = None
        self.discovers = 0
        self.requests = 0
        self.phase = "offer-fuzz"
        self.offer_cases = 0          # cases built to reach the option parser
        self.ack_cases = 0
        self.unreachable = 0          # cases built NOT to (bad checksum, short)
        self.taken_acks = 0
        self.dns_queries = []         # (time, v6, qtype, query bytes)
        self.dns_mode = "fuzz"        # fuzz | good
        self.dns_cases = 0
        self.cur_kinds = []           # (qtype, kind) of right-ID replies in the current lookup
        threading.Thread(target=self._rx, daemon=True).start()

    def send(self, f):
        self.s.sendto(f, ("127.0.0.1", GUEST_PORT))

    def _rx(self):
        self.s.settimeout(0.5)
        while self.run:
            try:
                f, _ = self.s.recvfrom(4096)
            except socket.timeout:
                continue
            try:
                self.on_frame(f)
            except Exception as e:      # a broken frame must not kill the peer
                print(f"    peer: {e!r}", flush=True)

    def on_frame(self, f):
        if len(f) < 14:
            return
        et = struct.unpack("!H", f[12:14])[0]
        if et == 0x0806 and len(f) >= 42:
            op, smac, sip, tip = struct.unpack("!6xH6s4s6x4s", f[14:42])
            if op == 1 and socket.inet_ntoa(tip) == SIP and socket.inet_ntoa(sip) != "0.0.0.0":
                self.send(arp_reply(smac, socket.inet_ntoa(sip)))
            return
        if et == 0x86DD and len(f) >= 54:
            self.on_ip6(f)
            return
        if et != 0x0800 or len(f) < 42 or f[23] != 17:
            return
        ihl = (f[14] & 15) * 4
        u = 14 + ihl
        sport, dport = struct.unpack("!HH", f[u:u + 4])
        data = f[u + 8:]
        if dport == 67 and len(data) >= 240:
            self.gmac = f[6:12]
            self.on_dhcp(data)
        elif dport == 53:
            self.on_dns(False, f[26:30], sport, data)

    def on_ip6(self, f):
        nh = f[20]
        src, dst = f[22:38], f[38:54]
        l4 = f[54:]
        if nh == 58 and l4 and l4[0] == 135 and len(l4) >= 24 and l4[8:24] == SLL:   # NS for us
            self.gll = src if src != b"\0" * 16 else self.gll
            na = struct.pack("!BBHI", 136, 0, 0, 0x60000000) + SLL + b"\x02\x01" + HMAC
            na = na[:2] + struct.pack("!H", mt.l4_6(SLL, src, 58, na)) + na[4:]
            self.send(eth(f[6:12], 0x86DD, mt.ip6(SLL, src, 58, na)))
        elif nh == 17 and dst == SLL and len(l4) >= 8:
            sport, dport = struct.unpack("!HH", l4[:4])
            if dport == 53:
                self.gmac = f[6:12]
                self.on_dns(True, src, sport, l4[8:])

    # -- DHCP --
    def on_dhcp(self, d):
        xid = struct.unpack("!I", d[4:8])[0]
        opts = d[240:]
        mtype = opts[2] if len(opts) > 2 and opts[0] == 53 else None
        if mtype is None:
            p = 0
            while p + 1 < len(opts) and opts[p] != 255:
                if opts[p] == 53:
                    mtype = opts[p + 2]
                    break
                p += 1 if opts[p] == 0 else 2 + opts[p + 1]
        chaddr = d[28:34]
        with self.lock:
            self.xid = xid
            g = self.gmac
            ph = self.phase
        if mtype == 1:
            self.discovers += 1
            if ph == "offer-fuzz":
                self.offer_burst(g, xid, chaddr)
            else:
                self.send(dhcp_frame(g, dhcp_msg(xid, chaddr, YIP, good_opts(2, 8))))
        elif mtype == 3:
            self.requests += 1
            if ph in ("ack-fuzz",):
                self.ack_burst(g, xid, chaddr)
            elif ph == "final":
                self.send(dhcp_frame(g, dhcp_msg(xid, chaddr, YIP, good_opts(5, 3600))))

    def offer_burst(self, g, xid, chaddr):
        for _ in range(60):
            k = self.rng.randrange(20)
            if k == 0:      # bad UDP checksum: dropped before the parser
                self.send(dhcp_frame(g, dhcp_msg(xid, chaddr, "0.0.0.0", fuzz_opts(self.rng, 2)), bad_csum=True))
                self.unreachable += 1
            elif k == 1:    # UDP length claiming more than the frame
                self.send(dhcp_frame(g, dhcp_msg(xid, chaddr, "0.0.0.0", fuzz_opts(self.rng, 2)), udp_len_delta=self.rng.randrange(1, 400)))
                self.unreachable += 1
            elif k == 2:    # message shorter than 240 bytes
                m = dhcp_msg(xid, chaddr, "0.0.0.0", b"")[:self.rng.randrange(0, 240)]
                self.send(dhcp_frame(g, m))
                self.unreachable += 1
            else:
                m = dhcp_msg(xid, chaddr, "0.0.0.0", fuzz_opts(self.rng, 2))
                # UDP length claiming less than sent (still >= 240): the walk must stop at it
                delta = -self.rng.randrange(0, max(1, len(m) - 240)) if k == 3 and len(m) > 241 else 0
                self.send(dhcp_frame(g, m, udp_len_delta=delta))
                self.offer_cases += 1
            time.sleep(0.008)

    def ack_burst(self, g, xid, chaddr):
        for _ in range(10):
            k = self.rng.randrange(4)
            if k == 0:
                m = dhcp_msg(xid, chaddr, "0.0.0.0", good_opts(5, 8))        # address 0
            elif k == 1:
                m = dhcp_msg(xid, chaddr, YIP, fuzz_opts(self.rng, self.rng.choice([0, 4, 7, 8, 200])))
            elif k == 2:
                m = dhcp_msg(xid, chaddr, "0.0.0.0", fuzz_opts(self.rng, 5))
            else:
                m = dhcp_msg(xid, chaddr, YIP, bytes([53, 1]))               # type with no room for its value
            self.send(dhcp_frame(g, m))
            self.ack_cases += 1
            time.sleep(0.008)
        # then one the client takes, with hostile options after the sane ones
        self.send(dhcp_frame(g, dhcp_msg(xid, chaddr, YIP, fuzz_ack_opts(self.rng))))
        self.ack_cases += 1
        self.taken_acks += 1

    # -- DNS --
    def on_dns(self, v6, src, sport, q):
        if len(q) < 12:
            return
        qid = struct.unpack("!H", q[:2])[0]
        qtype = struct.unpack("!H", q[-4:-2])[0]
        self.dns_queries.append((time.time(), v6, qtype, q))

        def reply(payload):
            if v6:
                u = mt.udp6(SLL, src, 53, sport, payload)
                self.send(eth(self.gmac, 0x86DD, mt.ip6(SLL, src, 17, u, hl=64)))
            else:
                u = mt.udp4(SIP, socket.inet_ntoa(src), 53, sport, payload)
                self.send(eth(self.gmac, 0x0800, mt.ip4(SIP, socket.inet_ntoa(src), 17, u, ttl=64)))

        if self.dns_mode == "good":
            reply(dns_good(q, qid))
            return
        if qtype == 1:          # A: the parser reads replies with any ID
            for _ in range(4):
                reply(dns_bad(self.rng, q, (qid + 1 + self.rng.randrange(0xFFFE)) & 0xFFFF)[1])
                self.dns_cases += 1
                time.sleep(0.01)
        k, r = dns_bad(self.rng, q, qid)
        self.cur_kinds.append((qtype, k))
        reply(r)
        self.dns_cases += 1


def main():
    elf = sys.argv[1]
    seed = int(os.environ.get("FUZZ_SEED", "20261226"))
    ok = True

    def check(cond, label, detail=""):
        nonlocal ok
        print(("[PASS] " if cond else "[FAIL] ") + label, flush=True)
        if not cond and detail:
            print("    " + "\n    ".join(str(detail).strip().splitlines()[-14:]))
        ok &= bool(cond)

    def counters(g):
        out = g.cmd("netstat", "DNS replies parsed:", 20)
        m = re.search(r"DHCP replies parsed: (\d+) \(acted on (\d+)\); DNS replies parsed: (\d+) \(answers used (\d+)\)", out)
        return tuple(int(x) for x in m.groups()) if m else None

    print(f"seed {seed}", flush=True)
    peer = Peer(seed)
    tmp = tempfile.mkdtemp(prefix="dhcpdnsfz_")
    sd = os.path.join(tmp, "sd.img")
    with open(sd, "wb") as f:
        f.truncate(64 * 1024 * 1024)
    q = subprocess.Popen([p4.QEMU_BIN, "-M", p4.MACHINE, "-nographic", "-kernel", elf,
                          "-drive", f"file={sd},if=sd,format=raw,cache=writethrough",
                          "-device", "usb-net,netdev=d0",
                          "-netdev", f"dgram,id=d0,local.type=inet,local.host=127.0.0.1,local.port={GUEST_PORT},"
                                     f"remote.type=inet,remote.host=127.0.0.1,remote.port={HOST_PORT}"],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    g = Guest.__new__(Guest)
    g.q, g.buf, g.lock = q, b"", threading.Lock()
    threading.Thread(target=g._read, daemon=True).start()
    try:
        check(g.wait(0, "recovery scan complete", 180), "guest up")
        # 1. hostile OFFERs, none acceptable
        end = time.time() + 240
        while peer.discovers < 5 and time.time() < end:
            time.sleep(1)
        time.sleep(3)
        c1 = counters(g)
        check(c1 is not None and c1[1] == 0, f"{peer.offer_cases} hostile OFFERs over {peer.discovers} DISCOVERs: none taken", c1)
        check(c1 is not None and c1[0] == peer.offer_cases,
              f"every one reached the option parser (parsed {c1[0] if c1 else None} of {peer.offer_cases}; "
              f"{peer.unreachable} built not to: bad checksum, short, UDP length past the frame)", c1)
        check(q.poll() is None, "the guest is still running")
        # 2. a valid OFFER, hostile ACKs on every REQUEST (short lease: renewals)
        peer.phase = "ack-fuzz"
        end = time.time() + 300
        while peer.taken_acks < 12 and time.time() < end:
            time.sleep(1)
        check(peer.taken_acks >= 12, f"{peer.taken_acks} REQUESTs answered with 10 rejects + 1 hostile ACK each ({peer.ack_cases} ACKs)")
        peer.phase = "final"
        bound = None
        for _ in range(60):
            out = g.cmd("ifconfig", "ip=", 10)
            if f"ip={YIP}" in out and "BOUND" in out:
                bound = out
                break
            time.sleep(3)
        check(bound is not None, "a last valid ACK: the guest is BOUND to the right address", g.since(0)[-600:])
        c2 = counters(g)
        check(c2 is not None and c2[0] - c1[0] >= peer.ack_cases, f"the ACKs reached the parser ({c2[0] - c1[0] if c2 else None} of {peer.ack_cases}+)", c2)
        # 3. DNS over IPv4 then IPv6
        before = counters(g)
        good = 0
        wrong = []                    # a must-refuse reply that produced an answer
        accepted = {}
        for i in range(48):
            v6 = i >= 24
            srv = "[fe80::99]" if v6 else SIP
            peer.dns_mode = "good" if i % 8 == 7 else "fuzz"
            peer.cur_kinds = []
            out = g.cmd(f"nslookup fz{i}.example {srv}", "nslookup:", 20)
            time.sleep(0.2)
            out += g.cmd("", "\x00never", 0.5)
            if peer.dns_mode == "good":
                good += 1 if f"nslookup: {GOOD_A}" in out else 0
                continue
            a_kinds = [k for t, k in peer.cur_kinds if t == 1]
            if f"nslookup: {GOOD_A}" in out and a_kinds:
                accepted[a_kinds[0]] = accepted.get(a_kinds[0], 0) + 1
                if a_kinds[0] in MUST_REFUSE:
                    wrong.append((i, a_kinds[0]))
        nv4 = sum(1 for x in peer.dns_queries if not x[1])
        nv6 = sum(1 for x in peer.dns_queries if x[1])
        naaaa = sum(1 for x in peer.dns_queries if x[2] == 28)
        check(nv4 > 0 and nv6 > 0, f"queries arrived over IPv4 ({nv4}) and IPv6 ({nv6}); AAAA follow-ups {naaaa}", g.since(0)[-500:])
        check(good == 6, f"every 8th lookup (valid answer) printed {GOOD_A} ({good}/6)", g.since(0)[-500:])
        check(not wrong, f"no invalid answer record was used (answers taken from in-bounds records only, by kind: {accepted})", wrong)
        after = counters(g)
        parsed = after[2] - before[2] if after and before else None
        check(parsed is not None and parsed >= peer.dns_cases * 0.95,
              f"{peer.dns_cases} hostile DNS replies, {parsed} reached a record parser", (before, after))
        # 4. still healthy
        out = g.cmd("uptime", "up ", 10)
        check("up " in out, "the guest answers its console", out)
        log = g.since(0)
        check(not re.search(r"FATAL|data abort|prefetch abort|undefined instruction|SENTINEL", log), "no fault, no abort", log[-800:])
        peer.dns_mode = "good"
        out = g.cmd(f"nslookup final.example {SIP}", "nslookup:", 20)
        check(f"nslookup: {GOOD_A}" in out, "a normal lookup still works afterwards", out)
    finally:
        peer.run = False
        q.kill()
        q.wait()
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
