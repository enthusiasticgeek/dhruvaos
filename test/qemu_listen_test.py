#!/usr/bin/env python3
"""QEMU test: playing a stream from the PC (`audio listen`), 2026-12-31.

The voice assistant's way back: the PC sends DAU1 datagrams
(test/audio_send.py) and the board plays them through the 3.5 mm jack
(QEMU's audio-out path counts played frames from the clock). IPv4 through a
slirp UDP forward (127.0.0.1:PORT4 -> guest 5006); IPv6 with crafted frames
from a link-local address on a raw segment (as qemu_coap_test.py).
  - off by default; `audio listen 5006`
  - 2 s of tone: every frame played, no gaps, nothing late, no underrun;
    the output is given back after the stream (`audio tone` works)
  - every 7th datagram lost: the gaps play as silence, all 32000 frames
    still played (real time kept)
  - two datagrams swapped: the late one lands in its place, nothing dropped
  - `from 10.0.2.99`: datagrams from anyone else are dropped and counted
  - the same over IPv6
  - a user without CAP_NET_ADMIN cannot open the port
  - no panic, fault or watchdog verdict

Usage: python3 test/qemu_listen_test.py build/dhruva.elf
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
import qemu_mdns_test as mt  # noqa: E402
import audio_send  # noqa: E402

PORT4 = 15506
GUEST_PORT, HOST_PORT = 21554, 21555
HMAC = bytes.fromhex("020000000079")
HLL = bytes.fromhex("fe800000000000000000000000000079")
STAT = re.compile(r"datagrams (\d+), frames played (\d+), silence for gaps (\d+), late dropped (\d+), restarts (\d+), "
                  r"underruns (\d+), malformed (\d+), other senders (\d+), output busy (\d+)")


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
    tmp = tempfile.mkdtemp(prefix="listen_")
    sd = os.path.join(tmp, "sd.img")
    with open(sd, "wb") as f:
        f.truncate(64 * 1024 * 1024)
    q = subprocess.Popen([p4.QEMU_BIN, "-M", p4.MACHINE, "-nographic", "-kernel", elf,
                          "-drive", f"file={sd},if=sd,format=raw,cache=writethrough",
                          "-device", "usb-net,netdev=b0",
                          "-netdev", "hubport,id=b0,hubid=0",
                          "-netdev", f"user,id=u0,ipv4=on,ipv6=on,hostfwd=udp:127.0.0.1:{PORT4}-:5006",
                          "-netdev", "hubport,id=b1,hubid=0,netdev=u0",
                          "-netdev", f"dgram,id=d0,local.type=inet,local.host=127.0.0.1,local.port={GUEST_PORT},"
                                     f"remote.type=inet,remote.host=127.0.0.1,remote.port={HOST_PORT}",
                          "-netdev", "hubport,id=b2,hubid=0,netdev=d0"],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    g = Guest.__new__(Guest)
    g.q, g.buf, g.lock = q, b"", threading.Lock()
    threading.Thread(target=g._read, daemon=True).start()

    def status():
        out = g.cmd("audio listen", "output busy", 10)
        m = STAT.search(out)
        return (tuple(int(x) for x in m.groups()) if m else None), out

    def settle(sec=6):
        """wait until the stream is over and the output given back ("waiting")"""
        end = time.time() + sec
        while time.time() < end:
            st, out = status()
            if ", waiting" in out:
                return st, out
            time.sleep(0.5)
        return status()

    def delta(a, b):
        return tuple(y - x for x, y in zip(a, b))

    tone = audio_send.tone(440, 2.0, 16000)
    try:
        check(g.wait(0, "recovery scan complete", 180), "guest up")
        for _ in range(30):
            if "BOUND" in g.cmd("ifconfig", "ip=", 8):
                break
            time.sleep(1)
        out = g.cmd("audio listen", "output busy", 10)
        check("audio listen: off" in out, "off by default", out)
        out = g.cmd("audio listen 5006", "\n", 10) + g.cmd("", "zz", 1)
        check("on UDP 5006, waiting" in out and "ok" in out, "`audio listen 5006`", out)
        s0, _ = status()

        n = audio_send.send(f"127.0.0.1:{PORT4}", tone, 16000)
        s1, out = settle()
        d = delta(s0, s1) if s0 and s1 else None
        check(d is not None and d[0] == n == 100 and d[1] == 32000 and d[2] == 0 and d[3] == 0 and s1[5] == 0,
              f"2 s of tone over IPv4: {n} datagrams, all 32000 frames played, no gaps, nothing late, no underrun ({d}, underruns {s1[5] if s1 else None})", out)
        out = g.cmd("audio tone 440 200", "underruns", 15)
        check("played 8820 frames" in out, "the output is given back after the stream: `audio tone` plays", out)

        n = audio_send.send(f"127.0.0.1:{PORT4}", tone, 16000, drop=7)
        s2, out = settle()
        d = delta(s1, s2) if s1 and s2 else None
        check(d is not None and d[0] == n == 86 and d[1] == 32000 and d[2] == 14 * 320 and d[3] == 0,
              f"every 7th datagram lost: {n} arrive, the 14 gaps ({14 * 320} frames) play as silence, still 32000 frames ({d})", out)

        n = audio_send.send(f"127.0.0.1:{PORT4}", tone, 16000, swap=50)
        s3, out = settle()
        d = delta(s2, s3) if s2 and s3 else None
        check(d is not None and d[0] == 100 and d[1] == 32000 and d[2] == 0 and d[3] == 0,
              f"datagrams 50 and 51 swapped: the late one lands in its place, no silence, nothing dropped ({d})", out)

        g.cmd("audio listen stop", "ok", 10)
        out = g.cmd("audio listen 5006 from 10.0.2.99", "\n", 10) + g.cmd("", "zz", 1)
        check("from 10.0.2.99" in out, "`audio listen 5006 from 10.0.2.99`", out)
        audio_send.send(f"127.0.0.1:{PORT4}", tone[:8000], 16000)
        time.sleep(1)
        st, out = status()
        check(st is not None and st[0] == 0 and st[1] == 0 and st[7] == 25, f"from another sender: nothing played, 25 datagrams counted as other senders ({st})", out)
        g.cmd("audio listen stop", "ok", 10)
        g.cmd("audio listen 5006", "ok", 10)

        # IPv6 from a link-local address on the raw segment
        out = g.cmd("ip6", "MTU", 10)
        mll = re.search(r"link-local (fe80:[0-9a-f:]+)", out)
        bmac = None
        if mll:
            bll = socket.inet_pton(socket.AF_INET6, mll.group(1))
            for f in seg.since(0):
                if len(f) > 14 and f[12:14] == b"\x86\xdd" and f[22:38] == bll:
                    bmac = f[6:12]
                    break
            if bmac is None:
                mm = re.search(r"([0-9A-Fa-f]{2}(:[0-9A-Fa-f]{2}){5})", g.cmd("ifconfig", "ip=", 8))
                bmac = bytes.fromhex(mm.group(1).replace(":", "")) if mm else b"\xff" * 6
            s4, _ = status()
            t0 = time.monotonic()
            sent = 0
            for i, (dg, cnt) in enumerate(audio_send.datagrams(tone[:16000], 16000)):
                due = t0 + i * 0.02
                if due > time.monotonic():
                    time.sleep(due - time.monotonic())
                u = mt.udp6(HLL, bll, 40006, 5006, dg)
                seg.send(bmac + HMAC + struct.pack("!H", 0x86DD) + mt.ip6(HLL, bll, 17, u, hl=64))
                sent += 1
            s5, out = settle()
            d = delta(s4, s5) if s4 and s5 else None
            check(d is not None and d[0] == sent == 50 and d[1] == 16000 and d[2] == 0 and d[3] == 0,
                  f"1 s over IPv6 from a link-local address: {sent} datagrams, 16000 frames played, no gaps ({d})", out)
        else:
            check(False, "the board's IPv6 link-local address", out)

        g.cmd("useradd bob 1001", "ok", 30)
        g.cmd("su bob", "ok (", 30)
        out = g.cmd("audio listen 5007", "\n", 10) + g.cmd("", "zz", 1)
        g.cmd("exit", "\n", 10)
        check("needs CAP_NET_ADMIN" in out, "a user without CAP_NET_ADMIN cannot open a listening port", out)
        full = g.since(0)
        bad = [x for x in ("panic", "FATAL", "WATCHDOG:", "Data Abort", "Prefetch Abort") if x in full]
        check(not bad, f"no panic, fault or watchdog verdict ({bad or 'none'})")
    finally:
        seg.run = False
        if os.environ.get("GUESTLOG_LIVE"):
            with open(os.environ["GUESTLOG_LIVE"], "w") as lf:
                lf.write(g.since(0))
        q.kill()
        q.wait()
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
