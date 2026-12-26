#!/usr/bin/env python3
"""QEMU test: WireGuard with several peers, the board as responder (2026-12-25).

Two independent peers (test/wg_peer.py, written from the protocol):
  A  a server the board dials (endpoint 10.0.2.2:PORT_A), allowed 10.66.0.0/24
  B  configured WITHOUT an endpoint (`-`): it dials the board through a QEMU
     UDP forward to the board's listen port; allowed 10.77.0.0/24
Checks:
  - two peers in `wg`; `wg listen` stored
  - A: the board initiates, ping through A
  - B: B's initiation is answered (a next keypair), its first data message
    promotes it; the endpoint is learned; ping from the board
    to 10.77.0.1 goes to B, to 10.66.0.1 to A (longest-prefix routing)
  - B pings the board through the tunnel (inbound, responder session)
  - B rekeys; a packet still in flight on the old session is received
    (previous keypair) and answered on the new one
  - a replayed initiation from B is refused (no new handshake); an
    initiation from an unknown static key is counted as "for no peer"
  - cryptokey routing per peer: B may not speak for A's range
  - a fifth peer is refused (4 at most); `wg peer remove` frees a slot
  - cookies (protocol 5.4.7): `wg cookie on` -> B's initiation gets a cookie
    reply first, its retry with mac2 is answered; A under load -> the board
    takes A's cookie and retries with mac2
  - both peers come back after a reboot

Usage: python3 test/qemu_wg_multi_test.py build/dhruva.elf
"""
import base64
import os
import re
import shutil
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
import wg_peer as wg  # noqa: E402
import devkey_provision as dp  # noqa: E402

PORT_A = 51840            # peer A (the board dials it)
FWD_B = 51841             # 127.0.0.1:FWD_B -> the board's UDP 51830 (peer B dials in)
PORT_B = 51842            # peer B's own socket
BOARD_PORT = 51830


def boot(elf, sd):
    q = subprocess.Popen([p4.QEMU_BIN, "-M", p4.MACHINE, "-nographic", "-kernel", elf,
                          "-drive", f"file={sd},if=sd,format=raw,cache=writethrough",
                          "-device", "usb-net,netdev=n0",
                          "-netdev", f"user,id=n0,hostfwd=udp:127.0.0.1:{FWD_B}-:{BOARD_PORT}"],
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
            print("    " + "\n    ".join(str(detail).strip().splitlines()[-10:]))
        ok &= bool(cond)

    tmp = tempfile.mkdtemp(prefix="wgm_")
    sd = os.path.join(tmp, "sd.img")
    with open(sd, "wb") as f:
        f.truncate(64 * 1024 * 1024)
    secret = dp.save_secret(tmp, False)
    g = boot(elf, sd)
    peers = []

    def qsend(c, pattern, timeout):
        o = g.cmd(c, "\x00never", 1)
        end = time.time() + timeout
        while not re.search(pattern, o) and time.time() < end:
            o += g.cmd("", "\x00never", 1)
        return o

    def wg_status():
        out = g.cmd("wg", "dropped", 10)
        time.sleep(0.8)                      # the remaining peers' lines
        return out + g.cmd("", "\x00never", 1)

    try:
        check(g.wait(0, "recovery scan complete", 180), "guest up")
        for _ in range(30):
            if "BOUND" in g.cmd("ifconfig", "ip=", 8):
                break
            time.sleep(1)
        check(dp.provision(qsend, secret) == 0, "device key (QEMU stand-in)")
        out = g.cmd("wg genkey", "public key", 60)
        m = re.search(r"public key ([A-Za-z0-9+/]{43}=)", out)
        board_pub = base64.b64decode(m.group(1)) if m else b"\0" * 32
        a_priv, b_priv = os.urandom(32), os.urandom(32)
        A = wg.Peer(PORT_A, a_priv, board_pub, "10.66.0.1")
        B = wg.Peer(PORT_B, b_priv, board_pub, "10.77.0.1")
        peers += [A, B]
        a64 = base64.b64encode(wg.pub(a_priv)).decode()
        b64 = base64.b64encode(wg.pub(b_priv)).decode()
        g.cmd("wg address 10.66.0.2/16", "wg:", 20)
        out = g.cmd(f"wg listen {BOARD_PORT}", "wg:", 20)
        check(f"listening on UDP {BOARD_PORT}" in out, "`wg listen`: the board's UDP port", out)
        g.cmd(f"wg peer {a64} 10.0.2.2:{PORT_A} 10.66.0.0/24 5", "wg:", 20)
        out = g.cmd(f"wg peer {b64} - 10.77.0.0/24", "wg:", 20)
        check(out.count("\n  peer ") == 2 and "none (it dials in)" in out, "two peers; B without an endpoint", out)
        g.cmd("wg up", "wg:", 20)
        end = time.time() + 30
        while time.time() < end and A.handshakes == 0:
            time.sleep(0.5)
        check(A.handshakes >= 1, f"A: the board initiates (handshakes {A.handshakes})")
        out = g.cmd("ping 10.66.0.1", "reply from", 60)
        check("reply from 10.66.0.1" in out and A.echo_icmp >= 1, "ping 10.66.0.1 goes through A", out)

        # B dials in
        B.initiate(("127.0.0.1", FWD_B))
        end = time.time() + 20
        while time.time() < end and B.responses == 0:
            time.sleep(0.3)
        check(B.responses == 1 and not B.bad, f"B's initiation is answered by the board (responder) ({B.bad[:2]})")
        time.sleep(1.5)
        st = wg_status()
        check("(answered)" in st and "learned 10.0.2.2" in st, "B's session confirmed by its first data message; its endpoint learned", st)
        b0 = B.echo_icmp
        out = g.cmd("ping 10.77.0.1", "reply from", 60)
        check("reply from 10.77.0.1" in out and B.echo_icmp > b0, "ping 10.77.0.1 goes through B (longest-prefix routing to the responder session)", out)
        # B pings the board, through the tunnel
        r0 = len(B.inner)
        echo = wg.ip4(socket.inet_aton("10.77.0.1"), socket.inet_aton("10.66.0.2"), 1,
                      b"\x08\x00" + struct.pack("!H", wg.csum(b"\x08\x00\x00\x00\x00\x07\x00\x01inbound")) + b"\x00\x07\x00\x01inbound")
        B.send_inner(echo)
        got = None
        end = time.time() + 15
        while time.time() < end and got is None:
            for pk in B.inner[r0:]:
                if len(pk) >= 28 and pk[9] == 1 and pk[20] == 0 and pk[24:26] == b"\x00\x07":
                    got = pk
            time.sleep(0.3)
        check(got is not None, "B pings the board through the tunnel: the echo reply comes back to B")

        # 2026-12-26: a full-size packet (1409..1420 bytes: padded only up to
        # the MTU, so not a multiple of 16, as Linux sends it) is received.
        # Found on the real board: every such message was dropped as "unknown
        # type or length", and SSH through the tunnel stalled.
        r3 = len(B.inner)
        big = b"\x00\x09\x00\x01" + b"F" * (1409 - 20 - 8)
        echo3 = wg.ip4(socket.inet_aton("10.77.0.1"), socket.inet_aton("10.66.0.2"), 1,
                       b"\x08\x00" + struct.pack("!H", wg.csum(b"\x08\x00\x00\x00" + big)) + big)
        assert len(echo3) == 1409
        B.send_inner(echo3)
        got3 = None
        end = time.time() + 15
        while time.time() < end and got3 is None:
            for pk in B.inner[r3:]:
                if len(pk) >= 28 and pk[9] == 1 and pk[20] == 0 and pk[24:26] == b"\x00\x09":
                    got3 = pk
            time.sleep(0.3)
        tl3 = struct.unpack("!H", got3[2:4])[0] if got3 else None
        check(got3 is not None and tl3 == 1409 and len(got3) == 1420,
              f"a 1409-byte packet (padded to the MTU, not to 16) is received and echoed: IP length {tl3}, plaintext {len(got3) if got3 else None} (padded only up to the MTU)")

        # 2026-12-26: a rekey keeps the old session receivable (WireGuard's
        # previous keypair). Found on the real board against Linux: packets
        # in flight on the replaced session were dropped as "for no peer".
        # B rekeys (its first message on the new session promotes it), then
        # sends a ping on the OLD session: the board must take it, and answer
        # on the new one.
        with B.lock:
            old_sess, old_ctr = B.session, B.send_ctr
        r1 = B.responses
        B.initiate(("127.0.0.1", FWD_B))
        end = time.time() + 15
        while time.time() < end and B.responses == r1:
            time.sleep(0.3)
        time.sleep(1.0)
        new_sess = B.session
        check(B.responses == r1 + 1 and new_sess is not None and new_sess[0] != old_sess[0], "B rekeys: a new session (the board answered)")
        nd0 = re.search(r"messages for no peer, dropped (\d+)", wg_status())
        nd0 = int(nd0.group(1)) if nd0 else 0
        r2 = len(B.inner)
        echo2 = wg.ip4(socket.inet_aton("10.77.0.1"), socket.inet_aton("10.66.0.2"), 1,
                       b"\x08\x00" + struct.pack("!H", wg.csum(b"\x08\x00\x00\x00\x00\x08\x00\x01inflight")) + b"\x00\x08\x00\x01inflight")
        with B.lock:
            new_ctr = B.send_ctr
            B.session, B.send_ctr = old_sess, old_ctr + 100
        B.send_inner(echo2)                      # on the previous session
        with B.lock:
            B.session, B.send_ctr = new_sess, new_ctr
        got2 = None
        end = time.time() + 15
        while time.time() < end and got2 is None:
            for pk in B.inner[r2:]:
                if len(pk) >= 28 and pk[9] == 1 and pk[20] == 0 and pk[24:26] == b"\x00\x08":
                    got2 = pk
            time.sleep(0.3)
        st = wg_status()
        nd1 = re.search(r"messages for no peer, dropped (\d+)", st)
        nd1 = int(nd1.group(1)) if nd1 else 0
        check(got2 is not None and nd1 == nd0 and "previous session still received" in st,
              f"a packet in flight on the replaced session is still received, and answered on the new one (no-peer drops {nd0} -> {nd1})", st)

        # a replayed initiation: same timestamp -> refused
        def hs_of(text, which):
            mm = re.findall(r"handshakes (\d+) \(initiations \d+, answered (\d+)\)", text)
            return mm[which] if len(mm) > which else None
        before = hs_of(wg_status(), 1)
        ts_old = wg.tai64n(1000, 0)     # older than the one B used
        B.initiate(("127.0.0.1", FWD_B), ts=ts_old)
        time.sleep(3)
        after = hs_of(wg_status(), 1)
        check(before is not None and after == before, f"a replayed (not newer) initiation from B is refused ({before} -> {after})")
        # an unknown static key
        X = wg.Peer(PORT_B + 10, os.urandom(32), board_pub, "10.88.0.1")
        peers.append(X)
        X.initiate(("127.0.0.1", FWD_B))
        time.sleep(3)
        st = wg_status()
        check(re.search(r"messages for no peer, dropped [1-9]", st) is not None and X.responses == 0, "an initiation from an unknown key: no answer, counted as for no peer", st)
        # cryptokey routing: B may not speak for A's range
        d0 = re.findall(r"dropped (\d+)", wg_status())
        B.send_inner(wg.ip4(socket.inet_aton("10.66.0.1"), socket.inet_aton("10.66.0.2"), 1, b"\x08\x00\xf7\xff\x00\x00\x00\x00"))
        time.sleep(2)
        d1 = re.findall(r"dropped (\d+)", wg_status())
        check(len(d0) >= 2 and len(d1) >= 2 and int(d1[1]) == int(d0[1]) + 1, f"B sending as A's range is dropped (cryptokey routing per peer) ({d0[:2]} -> {d1[:2]})")

        # cookies (protocol 5.4.7), the board as RESPONDER under load: B's
        # initiation gets a cookie reply first; B retries with mac2 and is answered
        out = g.cmd("wg cookie on", "wg cookie:", 10)
        check("every initiation needs a cookie round" in out, "`wg cookie on`", out)
        r0, c0 = B.responses, B.cookies_received
        B.initiate(("127.0.0.1", FWD_B))
        end = time.time() + 10
        while time.time() < end and B.cookies_received == c0:
            time.sleep(0.2)
        check(B.cookies_received == c0 + 1 and B.responses == r0, "under load: B's initiation gets a cookie reply, not an answer")
        B.initiate(("127.0.0.1", FWD_B))                 # now with mac2 from the cookie
        end = time.time() + 10
        while time.time() < end and B.responses == r0:
            time.sleep(0.2)
        check(B.responses == r0 + 1, "B's retry with mac2 (the cookie) is answered")
        out = g.cmd("wg cookie", "wg cookie:", 10)
        check(re.search(r"sent [1-9]", out) is not None, "`wg cookie` counts the cookie reply sent", out)
        g.cmd("wg cookie auto", "wg cookie:", 10)
        # the board as INITIATOR to a peer under load: A answers only with a cookie
        A.require_cookie = True
        h0 = A.handshakes
        g.cmd(f"wg peer {a64} 10.0.2.2:{PORT_A} 10.66.0.0/24 5", "wg:", 20)   # forces a new session
        end = time.time() + 30
        while time.time() < end and A.handshakes == h0:
            time.sleep(0.5)
        st = wg_status()
        check(A.cookies_sent >= 1 and A.handshakes > h0 and re.search(r"cookie replies: sent \d+ \(under load\), received [1-9]", st) is not None,
              f"A under load: the board takes A's cookie and its next initiation carries mac2 (cookies {A.cookies_sent}, handshakes {h0} -> {A.handshakes})", st)
        A.require_cookie = False

        # slots: 4 at most; remove frees one
        k3, k4, k5 = (base64.b64encode(wg.pub(os.urandom(32))).decode() for _ in range(3))
        g.cmd(f"wg peer {k3} - 10.90.0.0/24", "wg:", 20)
        g.cmd(f"wg peer {k4} - 10.91.0.0/24", "wg:", 20)
        out = g.cmd(f"wg peer {k5} - 10.92.0.0/24", "wg", 20)
        check("4 peers already" in out, "a fifth peer is refused", out)
        out = g.cmd(f"wg peer remove {k4}", "wg:", 20)
        after_echo = out.split("\n", 1)[1] if "\n" in out else ""      # the console echoes the command (with the key)
        check("peer removed" in after_echo and k4 not in after_echo, "`wg peer remove`", out)
        out = g.cmd(f"wg peer {k5} - 10.92.0.0/24", "wg:", 20)
        check(k5 in out, "the freed slot takes a new peer", out)

        # reboot: peers and the listen port come back
        g.cmd("shutdown", "SAFE TO POWER OFF", 60)
        g.q.kill()
        g.q.wait()
        g = boot(elf, sd)
        for _ in range(60):
            if "up " in g.cmd("uptime", "up ", 5):
                break
            time.sleep(2)
        check(dp.provision(qsend, secret) == 0, "same device key after the reboot")
        h0 = A.handshakes
        end = time.time() + 90
        while time.time() < end and A.handshakes == h0:
            time.sleep(1)
        st = wg_status()
        check(st.count("\n  peer ") == 4 and f"listening on UDP {BOARD_PORT}" in st and A.handshakes > h0,
              f"after a reboot: 4 peers, the listen port, the tunnel to A back (handshakes {h0} -> {A.handshakes})", st)
        B.initiate(("127.0.0.1", FWD_B))
        end = time.time() + 20
        r1 = B.responses
        while time.time() < end and B.responses == r1:
            time.sleep(0.3)
        check(B.responses > r1, "B dials in again after the reboot")
    finally:
        for p in peers:
            p.close()
        g.q.kill()
        g.q.wait()
        shutil.rmtree(tmp, ignore_errors=True)
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
