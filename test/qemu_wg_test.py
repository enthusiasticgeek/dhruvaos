#!/usr/bin/env python3
"""QEMU test: the WireGuard client (net/wg.vani) against an independent peer, 2026-12-25.

test/wg_peer.py is a WireGuard responder written from the protocol
description in Python (`cryptography` + hashlib; its X25519 checked against
the real `wg pubkey`). It listens on 127.0.0.1:51830, which the guest reaches
through slirp as 10.0.2.2:51830. Checks:
  - `wg selftest`: every handshake and data step against fixed vectors
  - without a device key the private key is refused (secrets are encrypted)
  - `wg genkey` / `wg address` / `wg peer` / `wg up`: the handshake
    completes with the peer (its MAC, AEAD and timestamp checks all pass)
  - ping through the tunnel: the board pings the peer's tunnel address
    10.66.0.1, the peer answers inside the tunnel (both directions sealed)
  - an unchanged service through the tunnel: `syslog 10.66.0.1:514`; the
    peer decrypts an RFC 5424 message from the board's tunnel address
  - persistent keepalive arrives
  - a replayed data message, a forged one and one from outside the peer's
    allowed range are dropped and counted
  - the setting is kept across a reboot and the tunnel comes back up
  - `wg down`: no more handshakes

Usage: python3 test/qemu_wg_test.py build/dhruva.elf
"""
import base64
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
import devkey_provision as dp  # noqa: E402
import wg_peer as wg  # noqa: E402

PORT = 51830


def boot(elf, sd):
    q = subprocess.Popen([p4.QEMU_BIN, "-M", p4.MACHINE, "-nographic", "-kernel", elf,
                          "-drive", f"file={sd},if=sd,format=raw,cache=writethrough",
                          "-device", "usb-net,netdev=n0", "-netdev", "user,id=n0"],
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

    tmp = tempfile.mkdtemp(prefix="wg_")
    sd = os.path.join(tmp, "sd.img")
    with open(sd, "wb") as f:
        f.truncate(64 * 1024 * 1024)
    secret = dp.save_secret(tempfile.mkdtemp(prefix="wgdk_"), False)
    g = boot(elf, sd)

    def qsend(c, pattern, timeout):
        m = g.mark()
        g.q.stdin.write((c + "\r").encode())
        g.q.stdin.flush()
        end = time.time() + timeout
        while time.time() < end and not re.search(pattern, g.since(m)):
            time.sleep(0.2)
        return g.since(m)

    peer = None
    try:
        check(g.wait(0, "recovery scan complete", 180), "guest up")
        for _ in range(30):
            if "BOUND" in g.cmd("ifconfig", "ip=", 8):
                break
            time.sleep(1)
        # sshd reads the wired NIC in the background (as on the board, where it
        # runs); without it a datagram waits until some command reads the network
        out = g.cmd("sshd start", "sessions this boot", 20)
        check("running" in out, "sshd running (the background reader of the wired NIC)", out)
        out = g.cmd("wg selftest", "wg selftest:", 60)
        check("all passed" in out, "`wg selftest`: handshake and data vectors from an independent implementation", out)

        out = g.cmd("wg genkey", "wg", 30)
        check("a device key is needed" in out, "without a device key the private key is refused (secrets are stored encrypted)", out)
        check(dp.provision(qsend, secret) == 0, "QEMU stand-in device key provisioned")
        out = g.cmd("wg genkey", "public key", 60)
        m = re.search(r"public key ([A-Za-z0-9+/]{43}=)", out)
        check(m is not None, "`wg genkey`: a new key, public key printed", out)
        board_pub = base64.b64decode(m.group(1)) if m else b"\0" * 32

        srv_priv = os.urandom(32)
        peer = wg.Peer(PORT, srv_priv, board_pub, "10.66.0.1")
        srv_b64 = base64.b64encode(wg.pub(srv_priv)).decode()
        g.cmd("wg address 10.66.0.2/24", "wg:", 20)
        out = g.cmd(f"wg peer {srv_b64} 10.0.2.2:{PORT} 10.66.0.0/24 5", "wg:", 20)
        check("allowed 10.66.0.0/24" in out and "keepalive every 5 s" in out, "`wg peer`: endpoint, allowed range, keepalive", out)
        out = g.cmd("wg up", "wg:", 20)
        end = time.time() + 30
        while time.time() < end and peer.handshakes == 0:
            time.sleep(0.5)
        check(peer.handshakes >= 1 and not peer.bad, f"the handshake completes with the independent peer (handshakes {peer.handshakes}, errors {peer.bad[:2]})")
        time.sleep(2)
        out = g.cmd("wg", "dropped", 10)
        check("handshake" in out and "s ago" in out, "`wg` shows the session", out)

        out = g.cmd("ping 10.66.0.1", "reply from", 60)
        check("reply from 10.66.0.1" in out and peer.echo_icmp >= 1, f"ping through the tunnel: the peer answered inside it ({peer.echo_icmp} echo requests)", out)

        m0 = len(peer.inner)
        g.cmd("syslog 10.66.0.1:514", "syslog:", 20)
        g.cmd("syslog test", "syslog test:", 20)
        sl = None
        end = time.time() + 30
        while time.time() < end and sl is None:
            for p in peer.inner[m0:]:
                if len(p) > 28 and p[9] == 17 and struct.unpack("!H", p[22:24])[0] == 514 and b"syslog test message" in p:
                    sl = p
            time.sleep(0.5)
        check(sl is not None and socket.inet_ntoa(sl[12:16]) == "10.66.0.2" and re.search(rb"<13>1 ", sl) is not None,
              "an unchanged service through the tunnel: syslog's RFC 5424 message, from the board's tunnel address")
        g.cmd("syslog off", "syslog:", 20)

        k0 = peer.keepalives
        time.sleep(12)
        check(peer.keepalives > k0, f"persistent keepalives arrive ({peer.keepalives - k0} in 12 s at 5 s)")

        # hostile input from the peer's side: replay, forgery, outside the allowed range
        s0 = len(peer.sent_data)
        g.cmd("ping 10.66.0.1", "reply from", 60)
        sent = peer.sent_data[s0:]
        data = [d for d, a in sent if len(d) > 32]
        def dropped():
            o = g.cmd("wg", "dropped", 10)
            mm = re.search(r"dropped (\d+)", o)
            return int(mm.group(1)) if mm else -1
        check(len(data) > 0, f"captured the peer's data messages ({len(data)})")
        if data:
            d0 = dropped()
            peer.sock.sendto(data[0], sent[0][1])                                       # replayed
            time.sleep(2)
            d1 = dropped()
            check(d1 == d0 + 1, f"a replayed data message is dropped ({d0} -> {d1})")
            forged = bytearray(data[-1]); forged[-1] ^= 1
            peer.sock.sendto(bytes(forged), sent[0][1])                                 # forged tag
            time.sleep(2)
            d2 = dropped()
            check(d2 == d1 + 1, f"a forged data message is dropped ({d1} -> {d2})")
            outside = wg.ip4(socket.inet_aton("192.168.9.9"), socket.inet_aton("10.66.0.2"), 1, b"\x08\x00\xf7\xff\x00\x00\x00\x00")
            peer.send_inner(outside)                                                    # not from the allowed range
            time.sleep(2)
            d3 = dropped()
            check(d3 == d2 + 1, f"an authentic packet from outside the allowed range is dropped (cryptokey routing) ({d2} -> {d3})")
        out = g.cmd("ping 10.66.0.1", "reply from", 60)
        check("reply from 10.66.0.1" in out, "the tunnel still works afterwards", out)

        # 2026-12-25: the optional preshared key (Noise IKpsk2)
        def handshakes():
            o = g.cmd("wg", "dropped", 10)
            mm = re.search(r"handshakes (\d+)", o)
            return int(mm.group(1)) if mm else -1
        psk = os.urandom(32)
        psk_b64 = base64.b64encode(psk).decode()
        hs0 = handshakes()
        out = g.cmd(f"wg psk {psk_b64}", "wg:", 30)
        check("preshared key set" in out and ", preshared key" in out, "`wg psk`: stored (encrypted), shown in `wg`", out)
        time.sleep(14)                                   # the peer still has none: no handshake can complete
        check(handshakes() == hs0, f"a preshared key the peer does not share: no handshake completes ({hs0} -> {handshakes()})")
        peer.psk = psk
        end = time.time() + 30
        while time.time() < end and handshakes() == hs0:
            time.sleep(1)
        check(handshakes() > hs0, f"the same preshared key on both sides: the handshake completes ({hs0} -> {handshakes()})")
        out = g.cmd("ping 10.66.0.1", "reply from", 60)
        check("reply from 10.66.0.1" in out, "ping through the tunnel with the preshared key", out)

        # 2026-12-25: roaming -- the server continues from another port; once an
        # authenticated packet arrives from there the board answers there
        if data:                                         # a forged message from yet another port must not move the endpoint
            fs = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            fs.bind(("127.0.0.1", PORT + 2))
            forged2 = bytearray(data[-1]); forged2[-1] ^= 1
            fs.sendto(bytes(forged2), sent[0][1])
            fs.close()
            time.sleep(2)
            out = g.cmd("wg", "dropped", 10)
            check("roamed" not in out, "a forged message from another port does not move the endpoint", out)
        peer.move(PORT + 1)
        echo = wg.ip4(socket.inet_aton("10.66.0.1"), socket.inet_aton("10.66.0.2"), 1,
                      b"\x08\x00" + struct.pack("!H", wg.csum(b"\x08\x00\x00\x00\x12\x34\x00\x01roam")) + b"\x12\x34\x00\x01roam")
        peer.send_inner(echo)                            # one authenticated packet from the new port
        k1 = peer.keepalives
        end = time.time() + 15
        while time.time() < end and peer.keepalives == k1:
            time.sleep(0.5)
        check(peer.keepalives > k1, f"roaming: after one authenticated packet from a new port, the board's keepalives arrive there ({peer.keepalives - k1})")
        out = g.cmd("wg", "dropped", 10)
        check(re.search(r"roamed 1 time\(s\), now at 10\.0\.2\.2:%d" % (PORT + 1), out) is not None, "`wg` reports the roam and the new endpoint", out)
        peer.move(PORT)                                  # back where the stored configuration points, for the reboot below

        # kept across a reboot (the preshared key too: the tunnel only comes back with it)
        g.cmd("shutdown", "SAFE TO POWER OFF", 60)
        g.q.kill()
        g.q.wait()
        h0 = peer.handshakes
        g = boot(elf, sd)
        up = False
        for _ in range(60):
            if "up " in g.cmd("uptime", "up ", 5):
                up = True
                break
            time.sleep(2)
        check(up, "guest up again")
        check(dp.provision(qsend, secret) == 0, "same device key after the reboot")
        g.cmd("sshd start", "sessions this boot", 20)
        end = time.time() + 90
        while time.time() < end and peer.handshakes == h0:
            time.sleep(1)
        out = g.cmd("wg", "dropped", 10)
        check("wg: up" in out and peer.handshakes > h0, f"after a reboot the tunnel comes back by itself (handshakes {h0} -> {peer.handshakes})", out)
        out = g.cmd("ping 10.66.0.1", "reply from", 60)
        check("reply from 10.66.0.1" in out, "ping through the tunnel after the reboot", out)

        g.cmd("wg down", "wg:", 20)
        h1 = peer.handshakes
        time.sleep(10)
        check(peer.handshakes == h1, "`wg down`: no more handshakes")
    finally:
        if peer:
            peer.close()
        g.q.kill()
        g.q.wait()
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
