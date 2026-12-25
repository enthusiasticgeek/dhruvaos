#!/usr/bin/env python3
"""QEMU test: the CoAP server (net/coap.vani, RFC 7252), 2026-12-25.

IPv4 through a slirp UDP forward (127.0.0.1:15683 -> guest 5683); IPv6 with
crafted frames on a raw segment (as test/qemu_mdns_test.py), from a
link-local address. A small client written here from RFC 7252 checks:
  - off by default; `coap on`
  - discovery: GET /.well-known/core -> 2.05, Content-Format 40, the links
  - GET /sensors/temp (a number), /sys/uptime (grows), /sys/info,
    /sys/status (a deterministic CBOR map, Content-Format 60; Accept)
  - CON gets a piggybacked ACK (same message ID and token); NON a NON with
    the same token
  - a duplicate CON (same message ID) gets the identical response
  - errors: 4.04 unknown path, 4.05 POST/PUT, 4.02 unknown critical option,
    5.05 Proxy-Uri, 4.06 an Accept it cannot meet
  - an empty CON (CoAP ping) -> RST; a malformed CON -> RST
  - the same discovery over IPv6; multicast discovery on 224.0.1.187
    (answered as NON, unicast; nothing for a missing resource)
  - if aiocoap is importable: aiocoap's client reads /.well-known/core and
    /sensors/temp (an independent implementation)
  - `coap off`: no answers

Usage: python3 test/qemu_coap_test.py build/dhruva.elf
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
import qemu_mdns_test as mt  # noqa: E402  (raw-segment helpers: ip6, udp6, eth)

PORT4 = 15683
GUEST_PORT, HOST_PORT = 21544, 21545
HMAC = bytes.fromhex("020000000079")
HLL = bytes.fromhex("fe800000000000000000000000000079")


def opt_bytes(opts):
    """[(number, value bytes)] -> encoded options (sorted, delta-encoded)"""
    out, last = b"", 0
    for num, val in sorted(opts, key=lambda x: x[0]):
        d, ln = num - last, len(val)
        last = num

        def ext(x):
            if x < 13:
                return x, b""
            if x < 269:
                return 13, bytes([x - 13])
            return 14, struct.pack("!H", x - 269)
        dn, de = ext(d)
        lnn, le = ext(ln)
        out += bytes([(dn << 4) | lnn]) + de + le + val
    return out


def msg(typ, code, mid, token=b"", opts=(), payload=b""):
    m = bytes([0x40 | (typ << 4) | len(token), code]) + struct.pack("!H", mid) + token + opt_bytes(list(opts))
    if payload:
        m += b"\xff" + payload
    return m


def path_opts(path):
    return [(11, seg.encode()) for seg in path.strip("/").split("/") if seg]


def parse(m):
    if len(m) < 4:
        return None
    tkl = m[0] & 15
    r = {"ver": m[0] >> 6, "type": (m[0] >> 4) & 3, "code": m[1], "mid": struct.unpack("!H", m[2:4])[0],
         "token": m[4:4 + tkl], "opts": [], "payload": b""}
    p, num = 4 + tkl, 0
    while p < len(m):
        if m[p] == 0xFF:
            r["payload"] = m[p + 1:]
            break
        d, ln = m[p] >> 4, m[p] & 15
        p += 1
        if d == 13:
            d = 13 + m[p]; p += 1
        elif d == 14:
            d = 269 + struct.unpack("!H", m[p:p + 2])[0]; p += 2
        if ln == 13:
            ln = 13 + m[p]; p += 1
        elif ln == 14:
            ln = 269 + struct.unpack("!H", m[p:p + 2])[0]; p += 2
        num += d
        r["opts"].append((num, m[p:p + ln]))
        p += ln
    return r


def cbor_dec(b, i=0):
    """A minimal RFC 8949 decoder (unsigned/negative ints, text, maps) that
    also checks the deterministic rules: shortest heads, keys in bytewise
    order of their encodings. Returns (value, next index)."""
    ib = b[i]; mt, ai = ib >> 5, ib & 31; i += 1
    if ai < 24:
        v = ai
    else:
        n = {24: 1, 25: 2, 26: 4, 27: 8}[ai]
        v = int.from_bytes(b[i:i + n], "big"); i += n
        assert v >= {1: 24, 2: 256, 4: 65536, 8: 1 << 32}[n], "non-shortest head"
    if mt == 0:
        return v, i
    if mt == 1:
        return -1 - v, i
    if mt == 3:
        return b[i:i + v].decode(), i + v
    if mt == 5:
        d, last = {}, None
        for _ in range(v):
            k0 = i
            k, i = cbor_dec(b, i)
            enc = b[k0:i]
            assert last is None or enc > last, "map keys out of order"
            last = enc
            d[k], i = cbor_dec(b, i)
        return d, i
    raise ValueError(f"major type {mt}")


def cf(r):
    v = [val for n, val in r["opts"] if n == 12]
    return int.from_bytes(v[0], "big") if v else None


def code_str(c):
    return f"{c >> 5}.{c & 31:02d}"


class Seg(mt.Seg):
    pass


def main():
    elf = sys.argv[1]
    ok = True

    def check(cond, label, detail=""):
        nonlocal ok
        print(("[PASS] " if cond else "[FAIL] ") + label, flush=True)
        if not cond and detail:
            print("    " + "\n    ".join(str(detail).strip().splitlines()[-10:]))
        ok &= bool(cond)

    mt.GUEST_PORT, mt.HOST_PORT = GUEST_PORT, HOST_PORT
    seg = mt.Seg()
    tmp = tempfile.mkdtemp(prefix="coap_")
    sd = os.path.join(tmp, "sd.img")
    with open(sd, "wb") as f:
        f.truncate(64 * 1024 * 1024)
    q = subprocess.Popen([p4.QEMU_BIN, "-M", p4.MACHINE, "-nographic", "-kernel", elf,
                          "-drive", f"file={sd},if=sd,format=raw,cache=writethrough",
                          "-device", "usb-net,netdev=b0",
                          "-netdev", "hubport,id=b0,hubid=0",
                          "-netdev", f"user,id=u0,ipv4=on,ipv6=on,hostfwd=udp:127.0.0.1:{PORT4}-:5683",
                          "-netdev", "hubport,id=b1,hubid=0,netdev=u0",
                          "-netdev", f"dgram,id=d0,local.type=inet,local.host=127.0.0.1,local.port={GUEST_PORT},"
                                     f"remote.type=inet,remote.host=127.0.0.1,remote.port={HOST_PORT}",
                          "-netdev", "hubport,id=b2,hubid=0,netdev=d0"],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    g = Guest.__new__(Guest)
    g.q, g.buf, g.lock = q, b"", threading.Lock()
    threading.Thread(target=g._read, daemon=True).start()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(4)

    def req(m, expect=True):
        sock.sendto(m, ("127.0.0.1", PORT4))
        try:
            d, _ = sock.recvfrom(2048)
            return d
        except socket.timeout:
            return None

    mid = random.randint(1, 30000)

    def get(path, typ=0, opts=(), code=1, token=None):
        nonlocal mid
        mid += 1
        tok = token if token is not None else os.urandom(4)
        d = req(msg(typ, code, mid, tok, list(opts) + path_opts(path)))
        return (parse(d) if d else None), mid, tok, d

    try:
        check(g.wait(0, "recovery scan complete", 180), "guest up")
        for _ in range(30):
            if "BOUND" in g.cmd("ifconfig", "ip=", 8):
                break
            time.sleep(1)
        out = g.cmd("sshd start", "sessions this boot", 20)   # the background reader of the wired NIC
        out = g.cmd("coap", "coap:", 10)
        check("coap: off" in out, "off by default", out)
        r, _, _, _ = get(".well-known/core")
        check(r is None, "no answer while off")
        out = g.cmd("coap on", "coap:", 10)
        check("serving on UDP 5683" in out, "`coap on`", out)
        time.sleep(2)

        r, m1, t1, raw = get(".well-known/core")
        check(r is not None and r["code"] == 0x45 and cf(r) == 40, f"discovery: 2.05, Content-Format 40 ({code_str(r['code']) if r else None})", raw)
        links = r["payload"].decode() if r else ""
        check("</sensors/temp>" in links and 'rt="temperature-c"' in links and "</sys/uptime>" in links and "</sys/status>;ct=60" in links, f"the resource links: {links[:90]}")
        check(r is not None and r["type"] == 2 and r["mid"] == m1 and r["token"] == t1, "CON -> piggybacked ACK, same message ID and token")

        r, _, _, _ = get("sensors/temp")
        tv = r["payload"].decode() if r else ""
        check(r is not None and r["code"] == 0x45 and re.fullmatch(r"-?\d+\.\d{3}", tv) is not None and cf(r) == 0, f"/sensors/temp: a temperature ({tv} C)")
        r, _, _, _ = get("sys/status")
        try:
            st, end = cbor_dec(r["payload"]) if r else (None, 0)
            good = (r["code"] == 0x45 and cf(r) == 60 and end == len(r["payload"]) and list(st) == ["os", "host", "temp_mc", "uptime_s"]
                    and st["os"] == "DhruvaOS" and isinstance(st["temp_mc"], int) and st["uptime_s"] > 0)
        except Exception as e:
            st, good = repr(e), False
        check(good, f"/sys/status: a deterministic CBOR map, Content-Format 60 ({st})", r["payload"].hex() if r else None)
        r, _, _, _ = get("sys/status", opts=[(17, bytes([0]))])
        check(r is not None and r["code"] == 0x86, "Accept: text for the CBOR resource -> 4.06")
        r, _, _, _ = get("sys/status", opts=[(17, bytes([60]))])
        check(r is not None and r["code"] == 0x45 and cf(r) == 60, "Accept: application/cbor (60) -> 2.05")
        r1, _, _, _ = get("sys/uptime")
        time.sleep(2.2)
        r2, _, _, _ = get("sys/uptime")
        u1 = int(r1["payload"]) if r1 else -1
        u2 = int(r2["payload"]) if r2 else -1
        check(u2 > u1 >= 0, f"/sys/uptime grows ({u1} -> {u2} s)")
        r, _, _, _ = get("sys/info")
        check(r is not None and b"DhruvaOS" in r["payload"], f"/sys/info: {r['payload'][:60] if r else None}")

        # NON
        r, mn, tn, _ = get("sys/uptime", typ=1)
        check(r is not None and r["type"] == 1 and r["token"] == tn and r["code"] == 0x45, "NON request -> NON response with the same token")

        # duplicate CON: identical response, not run twice
        mid += 1
        dm = msg(0, 1, mid, b"\x07\x07", path_opts("sys/uptime"))
        a1 = req(dm)
        time.sleep(1.5)
        a2 = req(dm)
        check(a1 is not None and a1 == a2, "a duplicate CON (same message ID) gets the identical response (the request is not run again)")

        r, _, _, _ = get("no/such")
        check(r is not None and r["code"] == 0x84, f"unknown path -> 4.04 ({code_str(r['code']) if r else None})")
        r, _, _, _ = get("sensors/temp", code=2)
        check(r is not None and r["code"] == 0x85, f"POST -> 4.05 ({code_str(r['code']) if r else None})")
        r, _, _, _ = get("sensors/temp", code=3)
        check(r is not None and r["code"] == 0x85, "PUT -> 4.05 (nothing is writable)")
        r, _, _, _ = get("sensors/temp", opts=[(2047, b"x")])
        check(r is not None and r["code"] == 0x82, f"an unknown critical option -> 4.02 ({code_str(r['code']) if r else None})")
        r, _, _, _ = get("sensors/temp", opts=[(2048, b"x")])
        check(r is not None and r["code"] == 0x45, "an unknown elective option is ignored")
        r, _, _, _ = get("", opts=[(35, b"coap://example.com/x")])
        check(r is not None and r["code"] == 0xA5, f"Proxy-Uri -> 5.05 ({code_str(r['code']) if r else None})")
        r, _, _, _ = get("sensors/temp", opts=[(17, bytes([50]))])
        check(r is not None and r["code"] == 0x86, f"Accept: JSON for a text resource -> 4.06 ({code_str(r['code']) if r else None})")

        mid += 1
        d = req(msg(0, 0, mid))
        pr = parse(d) if d else None
        check(pr is not None and pr["type"] == 3 and pr["mid"] == mid, "an empty CON (CoAP ping) -> RST")
        mid += 1
        d = req(bytes([0x40, 1]) + struct.pack("!H", mid) + bytes([0xF5, 0, 0, 0]))   # option delta 15: a format error
        pr = parse(d) if d else None
        check(pr is not None and pr["type"] == 3 and pr["mid"] == mid, "a malformed CON -> RST")
        check(req(bytes([0x80, 1, 0, 1])) is None, "a version-2 message is ignored")

        # IPv6 over the raw segment
        out = g.cmd("ip6", "MTU", 10)
        mll = re.search(r"link-local (fe80:[0-9a-f:]+)", out)
        if mll:
            bll = socket.inet_pton(socket.AF_INET6, mll.group(1))
            bmac = None
            for f in seg.since(0):
                if len(f) > 14 and f[12:14] == b"\x86\xdd" and f[22:38] == bll:
                    bmac = f[6:12]
                    break
            if bmac is None:
                out2 = g.cmd("ifconfig", "ip=", 8)
                mm = re.search(r"([0-9A-Fa-f]{2}(:[0-9A-Fa-f]{2}){5})", out2)
                bmac = bytes.fromhex(mm.group(1).replace(":", "")) if mm else b"\xff" * 6
            mid += 1
            cm = msg(0, 1, mid, b"\x66\x06", path_opts(".well-known/core"))
            u = mt.udp6(HLL, bll, 40001, 5683, cm)
            fr = bmac + HMAC + struct.pack("!H", 0x86DD) + mt.ip6(HLL, bll, 17, u, hl=64)
            mk = seg.mark()
            seg.send(fr)
            got = None
            end = time.time() + 8
            while time.time() < end and got is None:
                for f in seg.since(mk):
                    if len(f) > 62 and f[12:14] == b"\x86\xdd" and f[20] == 17 and f[38:54] == HLL and struct.unpack("!H", f[56:58])[0] == 40001:
                        got = parse(f[62:])
                time.sleep(0.2)
            check(got is not None and got["code"] == 0x45 and got["mid"] == mid and b"</sensors/temp>" in got["payload"],
                  "discovery over IPv6 (from a link-local address): 2.05 with the links")
        else:
            check(False, "the board's IPv6 link-local address", out)

        # (the injecting host is 192.168.77.79, outside slirp's 10.0.2.0/24:
        # a frame from a slirp-subnet address makes slirp re-source its
        # forwarded datagrams from that address, and the board's replies
        # then die in slirp as port unreachable)
        # multicast discovery: a NON GET to the All-CoAP-Nodes group 224.0.1.187
        # from a host on the segment; the answer comes unicast, as NON, after a
        # short random delay. A request for a resource the board lacks gets no
        # answer at all from a group (RFC 7252 8.1).
        def mc_get(path, mid_):
            cm = msg(1, 1, mid_, b"\x4d\x43", path_opts(path))
            u = mt.udp4("192.168.77.79", "224.0.1.187", 40002, 5683, cm)
            fr = bytes.fromhex("01005e0001bb") + HMAC + struct.pack("!H", 0x0800) + mt.ip4("192.168.77.79", "224.0.1.187", 17, u, ttl=1)
            mk = seg.mark()
            seg.send(fr)
            end = time.time() + 4
            while time.time() < end:
                for f in seg.since(mk):
                    if len(f) > 42 and f[12:14] == b"\x08\x00" and f[23] == 17 and f[30:34] == socket.inet_aton("192.168.77.79") and struct.unpack("!H", f[36:38])[0] == 40002:
                        return parse(f[42:])
                time.sleep(0.2)
            return None
        mid += 1
        mr = mc_get(".well-known/core", mid)
        check(mr is not None and mr["type"] == 1 and mr["code"] == 0x45 and b"</sensors/temp>" in mr["payload"],
              "multicast discovery (224.0.1.187): a NON 2.05 with the links, unicast back")
        mid += 1
        check(mc_get("no/such", mid) is None, "a group request for a missing resource gets no answer (no 4.04 to a group)")

        # an independent client, when available
        try:
            import asyncio
            import aiocoap
            async def ai():
                ctx = await aiocoap.Context.create_client_context()
                rr = await ctx.request(aiocoap.Message(code=aiocoap.GET, uri=f"coap://127.0.0.1:{PORT4}/.well-known/core")).response
                rt = await ctx.request(aiocoap.Message(code=aiocoap.GET, uri=f"coap://127.0.0.1:{PORT4}/sensors/temp")).response
                await ctx.shutdown()
                return rr, rt
            rr, rt = asyncio.run(ai())
            check(str(rr.code).startswith("2.05") and b"</sensors/temp>" in rr.payload and str(rt.code).startswith("2.05"),
                  f"aiocoap (an independent client) reads discovery and the temperature ({rt.payload.decode()} C)")
        except ImportError:
            print("[INFO] aiocoap not installed: the independent-client check is skipped")
        except Exception as e:
            check(False, f"aiocoap (an independent client): {e!r}", g.cmd("coap", "resets", 10) + g.cmd("tasks", "storage:", 15)[-1500:])

        out = g.cmd("coap", "resets", 10)
        check(re.search(r"requests \d+, duplicates answered from the cache [1-9]", out) is not None, "`coap` counts requests and the duplicate", out)
        g.cmd("coap off", "coap:", 10)
        time.sleep(1)
        r, _, _, _ = get(".well-known/core")
        check(r is None, "`coap off`: no answers")
    finally:
        seg.run = False
        q.kill()
        q.wait()
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
