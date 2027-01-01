#!/usr/bin/env python3
"""QEMU test: post-quantum preshared keys for WireGuard (`wg pq`,
net/wgpq.vani), 2027-01-01.

The board against test/wgpq_peer.py (the PC side: ML-KEM-768 from OpenSSL
3.5, independent of the board's code) and test/wg_peer.py (a WireGuard
peer). Set up the way a board reachable only over the network is: the
board's ML-KEM public key fetched with scp, the PC's sent with scp --
no preshared key typed anywhere. Checks:
  - `wg pq selftest`: keys from seeds, all four messages and the PSK match
    the PC implementation's known answers; a changed bit is refused
  - `wg pq on` refuses without a key of its own / a peer key, and says why
  - `wg pq key` writes /wgpq.pub; its fingerprint over scp matches
  - `wg pq peer` takes the PC's key (sent with scp); fingerprints match
  - a PC with the wrong board key: message 2 refused, and WireGuard stays
    DOWN (no handshake without a post-quantum key)
  - the right PC: the exchange completes, the PSK is installed on both
    sides, the WireGuard handshake with it completes, ping through the
    tunnel
  - `wg pq interval 30`: a second exchange gives a different PSK and a new
    WireGuard handshake with it; the tunnel keeps working
  - the peer key file changed behind the config's back: refused
  - after a reboot: keys reloaded, a new exchange, WireGuard back up
  - IPv6: endpoint [fec0::2], the exchange and the WireGuard handshake
    over IPv6 (the first WireGuard-over-IPv6 check)

Usage: python3 test/qemu_wgpq_test.py build/dhruva.elf
"""
import base64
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
import devkey_provision as dp  # noqa: E402
import wg_peer as wg  # noqa: E402
import wgpq_peer as pq  # noqa: E402

WG_PORT, PQ_PORT, SSH_PORT = 51834, 51835, 2237


def boot(elf, sd):
    q = subprocess.Popen([p4.QEMU_BIN, "-M", p4.MACHINE, "-nographic", "-kernel", elf,
                          "-drive", f"file={sd},if=sd,format=raw,cache=writethrough",
                          "-device", "usb-net,netdev=n0",
                          "-netdev", f"user,id=n0,ipv4=on,ipv6=on,hostfwd=tcp:127.0.0.1:{SSH_PORT}-:22"],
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

    tmp = tempfile.mkdtemp(prefix="wgpq_")
    sd = os.path.join(tmp, "sd.img")
    with open(sd, "wb") as f:
        f.truncate(64 * 1024 * 1024)
    key = os.path.join(tmp, "id")
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", key], check=True)
    key_hex = base64.b64decode(open(key + ".pub").read().split()[1])[-32:].hex()
    secret = dp.save_secret(tempfile.mkdtemp(prefix="wgpqdk_"), False)

    # root over SSH needs its key AND its password (two factors): the
    # password comes from an SSH_ASKPASS script, as in qemu_sshd_test
    askpass = os.path.join(tmp, "askpass.sh")
    with open(askpass, "w") as f:
        f.write("#!/bin/sh\necho 'Rootpw12345'\n")
    os.chmod(askpass, 0o700)

    def scp(*args):
        env = dict(os.environ, SSH_ASKPASS=askpass, SSH_ASKPASS_REQUIRE="force", DISPLAY=":0")
        c = ["scp", "-O", "-P", str(SSH_PORT), "-i", key, "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null",
             "-o", "IdentitiesOnly=yes", "-o", "NumberOfPasswordPrompts=1", "-o", "ConnectTimeout=120", *args]
        r = subprocess.run(c, capture_output=True, text=True, timeout=300, stdin=subprocess.DEVNULL, env=env)
        return r.returncode, r.stdout + r.stderr

    g = boot(elf, sd)

    def c(cmd, marker="\n", t=20):
        return g.cmd(cmd, marker, t) + g.cmd("", "zz", 0.5)

    def qsend(cm, pattern, timeout):
        m = g.mark()
        g.q.stdin.write((cm + "\r").encode())
        g.q.stdin.flush()
        end = time.time() + timeout
        while time.time() < end and not re.search(pattern, g.since(m)):
            time.sleep(0.2)
        return g.since(m)

    def wait_up():
        assert g.wait(0, "recovery scan complete", 180)
        for _ in range(40):
            if "BOUND" in g.cmd("ifconfig", "ip=", 8):
                break
            time.sleep(1)
        g.cmd("sshd start", "sessions this boot", 20)   # the background reader of the wired NIC, and scp

    peer = resp = None
    psks = []
    try:
        wait_up()
        check(True, "guest up")
        out = c("wg pq selftest", "wg pq selftest:", 120)
        check("wg pq selftest: PASS" in out and out.count("  ok    ") == 9, "`wg pq selftest`: 9 known answers from the PC implementation (OpenSSL ML-KEM)", out)
        out = c("wg pq on", "wg pq", 20)
        check("no key of our own" in out, "`wg pq on` without a key says so", out)
        check(dp.provision(qsend, secret) == 0, "QEMU stand-in device key provisioned")
        out = c(f"sshkey add 0 {key_hex}", "ok", 30)
        check("ok" in out, "root's SSH key added (for scp)", out)
        out = c("passwd root Rootpw12345", "ok", 120)
        check("ok" in out, "root password set (SSH: key + password)", out)
        out = c("wg pq key", "fingerprint", 60)
        m = re.search(r"fingerprint ((?:[0-9A-F]{4} ?){8})", out)
        check(m is not None and "/wgpq.pub" in out, "`wg pq key`: /wgpq.pub written, fingerprint printed", out)
        board_fp = m.group(1).strip().lower() if m else ""
        bpub = os.path.join(tmp, "board.pub")
        rc, so = scp("root@127.0.0.1:/wgpq.pub", bpub)
        board_ek = open(bpub, "rb").read() if rc == 0 else b""
        check(rc == 0 and len(board_ek) == 1184 and pq.fingerprint(board_ek) == board_fp,
              f"scp fetches /wgpq.pub; the PC computes the same fingerprint (rc={rc})", so)
        out = c("wg pq on", "wg pq", 20)
        check("no peer key" in out, "`wg pq on` without a peer key says so", out)
        # the PC's key, up with scp
        seed = os.urandom(64)
        pc = pq.KemKey(seed)
        ppub = os.path.join(tmp, "pc.pub")
        with open(ppub, "wb") as f:
            f.write(pc.ek)
        rc, so = scp(ppub, "root@127.0.0.1:/pc.pub")
        check(rc == 0, f"scp sends the PC's public key (rc={rc})", so)
        out = c(f"wg pq peer 0 /pc.pub {PQ_PORT}", "compare", 30)
        m = re.search(r"fingerprint ((?:[0-9A-F]{4} ?){8})", out)
        check(m is not None and m.group(1).strip().lower() == pq.fingerprint(pc.ek) and f"UDP {PQ_PORT}" in out,
              "`wg pq peer 0`: the board shows the PC's fingerprint", out)
        # WireGuard: key, address, peer (its PSK is whatever wgpq agrees)
        out = c("wg genkey", "public key", 60)
        mk = re.search(r"public key ([A-Za-z0-9+/]{43}=)", out)
        board_pub = base64.b64decode(mk.group(1)) if mk else b"\0" * 32
        srv_priv = os.urandom(32)
        peer = wg.Peer(WG_PORT, srv_priv, board_pub, "10.66.0.1", psk=os.urandom(32))
        c("wg address 10.66.0.2/24", "wg:")
        c(f"wg peer {base64.b64encode(wg.pub(srv_priv)).decode()} 10.0.2.2:{WG_PORT} 10.66.0.0/24 5", "wg:")
        # a PC holding the WRONG board key first
        wrong = pq.KemKey(os.urandom(64)).ek
        resp = pq.Responder(seed, wrong, psks.append, PQ_PORT, "127.0.0.1", log=lambda m: None)
        out = c("wg pq on", "WireGuard with this peer", 60)
        check("held down until the first exchange" in out, "`wg pq on`: WireGuard held down until the first exchange", out)
        c("wg up", "wg:")
        time.sleep(12)
        out = c("wg pq", "WireGuard with this peer", 20)
        check(("message 2 refused" in out or "given up" in out) and not psks and peer.handshakes == 0,
              f"a PC with the wrong board key: message 2 refused, no key, no WireGuard handshake (handshakes {peer.handshakes})", out)
        resp.close()
        # the right PC

        def on_psk(p):
            psks.append(p)
            peer.psk = p
        resp = pq.Responder(seed, board_ek, on_psk, PQ_PORT, "127.0.0.1", log=lambda m: None)
        c("wg pq now", "wg pq")
        end = time.time() + 40
        while time.time() < end and peer.handshakes == 0:
            time.sleep(0.5)
        out = c("wg pq", "WireGuard with this peer", 20)
        check(len(psks) == 1 and "exchanges 1" in out and "post-quantum preshared key installed" in out,
              "the exchange completes: one new key on both sides", out)
        check(peer.handshakes >= 1 and not peer.bad, f"the WireGuard handshake completes with the post-quantum key (handshakes {peer.handshakes}, errors {peer.bad[:2]})")
        out = c("ping 10.66.0.1", "reply from", 60)
        check("reply from 10.66.0.1" in out, "ping through the tunnel", out)
        m = re.search(r"\((\d+) ms of ML-KEM here\)", out + c("wg pq", "WireGuard with this peer"))
        print(f"    ML-KEM work on the board per exchange: {m.group(1) if m else '?'} ms (QEMU)")
        # rotation
        hs1 = peer.handshakes
        out = c("wg pq interval 30", "wg pq")
        end = time.time() + 60
        while time.time() < end and len(psks) < 2:
            time.sleep(1)
        end = time.time() + 20
        while time.time() < end and peer.handshakes == hs1:
            time.sleep(0.5)
        check(len(psks) >= 2 and psks[-1] != psks[0] and peer.handshakes > hs1,
              f"a second exchange 30 s later: a different key and a new WireGuard handshake ({len(psks)} keys, handshakes {hs1} -> {peer.handshakes})")
        out = c("ping 10.66.0.1", "reply from", 60)
        check("reply from 10.66.0.1" in out and not peer.bad, "the tunnel keeps working on the new key", out)
        # the peer file changed behind the config's back
        c("wg pq off", "wg pq")
        c("write /config/wgpq_peer.pub tampered", "\n")
        out = c("wg pq on", "wg pq", 20)
        check("changed since" in out or "not an ML-KEM" in out, "a changed /config/wgpq_peer.pub is refused", out)
        rc, so = scp(ppub, "root@127.0.0.1:/pc.pub")
        c(f"wg pq peer 0 /pc.pub {PQ_PORT}", "compare", 30)
        c("wg pq on", "WireGuard with this peer", 30)
        # reboot: everything comes back by itself
        n0 = len(psks)
        hs2 = peer.handshakes
        g.cmd("shutdown", "SAFE TO POWER OFF", 60)
        g.q.kill()
        g.q.wait()
        g = boot(elf, sd)
        up = False
        for _ in range(90):
            if "up " in g.cmd("uptime", "up ", 5):
                up = True
                break
            time.sleep(2)
        check(up, "guest up again")
        # QEMU's stand-in OTP does not outlive the QEMU process (a real board's
        # does): the same device key again, as qemu_wg_test does; `wg pq`
        # retries loading its keys until they are readable
        check(dp.provision(qsend, secret) == 0, "same device key after the reboot")
        for _ in range(60):
            if "BOUND" in g.cmd("ifconfig", "ip=", 8):
                break
            time.sleep(2)
        g.cmd("sshd start", "sessions this boot", 20)
        end = time.time() + 90
        while time.time() < end and (len(psks) == n0 or peer.handshakes == hs2):
            time.sleep(1)
        out = c("wg pq", "WireGuard with this peer", 20)
        check(len(psks) > n0 and peer.handshakes > hs2 and "post-quantum preshared key installed" in out,
              f"after a reboot: keys reloaded, a new exchange, WireGuard back up ({len(psks) - n0} new key(s))", out)
        # IPv6
        resp.close()
        peer.move(WG_PORT, "::1", socket.AF_INET6)
        resp = pq.Responder(seed, board_ek, on_psk, PQ_PORT, "::1", socket.AF_INET6, log=lambda m: None)
        c(f"wg peer {base64.b64encode(wg.pub(srv_priv)).decode()} [fec0::2]:{WG_PORT} 10.66.0.0/24 5", "wg:")
        n1, hs3 = len(psks), peer.handshakes
        c("wg pq now", "wg pq")
        end = time.time() + 60
        while time.time() < end and (len(psks) == n1 or peer.handshakes == hs3):
            time.sleep(1)
        check(len(psks) > n1 and peer.handshakes > hs3, f"IPv6 endpoint: the exchange and the WireGuard handshake over IPv6 ({len(psks) - n1} key(s), handshakes {hs3} -> {peer.handshakes})",
              c("wg pq", "WireGuard with this peer"))
        out = c("ping 10.66.0.1", "reply from", 60)
        check("reply from 10.66.0.1" in out, "ping through the tunnel over IPv6", out)
        full = g.since(0)
        bad = [x for x in ("panic", "FATAL", "WATCHDOG:", "Data Abort", "Prefetch Abort") if x in full]
        check(not bad, f"no panic, fault or watchdog verdict ({bad or 'none'})")
    finally:
        if os.environ.get("GUESTLOG_LIVE"):
            with open(os.environ["GUESTLOG_LIVE"], "w") as lf:
                lf.write(g.since(0))
        for x in (resp, peer):
            try:
                if x:
                    x.close()
            except Exception:
                pass
        g.q.kill()
        g.q.wait()
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
