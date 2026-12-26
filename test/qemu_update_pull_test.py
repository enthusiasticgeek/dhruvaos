#!/usr/bin/env python3
"""QEMU test: `update pull` -- a kernel update the board pulls over HTTPS,
described by a signed SUIT manifest (services/update_pull.vani), 2026-12-25.

HTTPS servers run on this machine (Python ssl, certificates from a
throwaway CA made by test/tls_pki.py) on 127.0.0.1 and ::1; the guest
reaches them as 10.0.2.2 and fec0::2 (QEMU user networking). Manifests
are made by test/suit_manifest.py (the operator tool), images are
DKU1 containers as test/kernel_upload_net.py sends them.

Checks:
  - nothing installed yet: `update status` says none
  - a good manifest (sequence 5) over IPv4: the image lands in slot B,
    which is activated; `update status` remembers 5
  - the same manifest again: up to date (no download, nothing written)
  - refused, the running kernel untouched: a manifest signed by another
    key; a manifest changed after signing (digest mismatch); a manifest
    for another device class; a manifest naming an image the server does
    not serve (the container's digest differs); a manifest with a
    directive the board does not run (copy); an http:// URL; a 404; a
    server whose certificate is from a CA the board does not trust; an
    image signed by an untrusted key behind a correctly signed manifest
  - a good manifest (sequence 7) over IPv6: slot A
  - a good manifest (sequence 8) by host name: `updates.test`, answered by
    a DNS responder on the raw segment (the board's `net dns` server), in
    both the manifest URL and the image URL inside it
  - no SD transfer without the DharaFS mutex, no mutex misuse

Usage: python3 test/qemu_update_pull_test.py build/dhruva.elf
"""
import hashlib
import http.server
import os
import re
import select
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
import threading
import time
import uuid

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "test"))
import phase4_milestone as p4  # noqa: E402
import kernel_sign  # noqa: E402
import suit_manifest as sm  # noqa: E402
import qemu_mdns_test as mt  # noqa: E402  (raw-segment helpers)

PORT, ROGUE_PORT = 18443, 18444
GUEST_PORT, HOST_PORT = 21564, 21565       # the raw segment (a DNS responder for `updates.test`)
DNS_IP = "192.168.77.53"                   # off QEMU's subnet: the query goes to the router's MAC, onto the hub
FILES = {}          # path -> bytes, served by every server
HITS = []           # (port, path) requests seen


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def do_GET(self):
        HITS.append((self.server.server_address[1], self.path))
        body = FILES.get(self.path)
        if body is None:
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


class Server6(http.server.ThreadingHTTPServer):
    address_family = socket.AF_INET6


def serve(addr, port, cert, key, six=False):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    ctx.load_cert_chain(cert, key)
    srv = (Server6 if six else http.server.ThreadingHTTPServer)((addr, port), Handler)
    srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def main() -> int:
    elf = sys.argv[1]
    tmp = tempfile.mkdtemp(prefix="upull_")
    py = [sys.executable, "-I"]
    run = lambda *a: subprocess.run(list(a), check=True, capture_output=True, text=True).stdout
    pki, other = os.path.join(tmp, "pki"), os.path.join(tmp, "other")
    run(*py, f"{REPO}/test/tls_pki.py", "init", "--dir", pki)
    run(*py, f"{REPO}/test/tls_pki.py", "server", "updates", "--dir", pki)
    run(*py, f"{REPO}/test/tls_pki.py", "init", "--dir", other)
    run(*py, f"{REPO}/test/tls_pki.py", "server", "rogue", "--dir", other)
    ca_pub = run(*py, f"{REPO}/test/tls_pki.py", "ca-pubkey", "--dir", pki).strip()
    key_p, rogue_p = os.path.join(tmp, "ksig.pem"), os.path.join(tmp, "rogue.pem")
    ksig_pub = re.search(r"([0-9a-f]{64})", run(*py, f"{REPO}/test/kernel_sign.py", "keygen", "--key", key_p)).group(1)
    run(*py, f"{REPO}/test/kernel_sign.py", "keygen", "--key", rogue_p)
    key, rogue = kernel_sign.load_key(key_p), kernel_sign.load_key(rogue_p)
    cert, ckey = os.path.join(pki, "server_updates_cert.pem"), os.path.join(pki, "server_updates_key.pem")
    servers = [serve("127.0.0.1", PORT, cert, ckey), serve("::1", PORT, cert, ckey, six=True),
               serve("127.0.0.1", ROGUE_PORT, os.path.join(other, "server_rogue_cert.pem"), os.path.join(other, "server_rogue_key.pem"))]

    svn = int(open(os.path.join(REPO, "kernel", "SECURITY_VERSION")).read().strip())

    def image(n):
        d = bytearray(os.urandom(n))
        d[0x40:0x50] = b"DHRVIDNT" + struct.pack("<II", 1, svn)    # identity block (anti-rollback)
        return bytes(d)

    def dku(img, signer=key):
        sig = signer.sign(kernel_sign.signed_message(img))
        return b"DKU1" + struct.pack("<II", len(img), 0) + hashlib.sha256(img).digest() + sig + img

    def publish(path, seq, img, uri, signer=key, **kw):
        FILES[path] = sm.envelope(signer, seq, hashlib.sha256(img).digest(), len(img), uri, **kw)

    mt.GUEST_PORT, mt.HOST_PORT = GUEST_PORT, HOST_PORT
    seg = mt.Seg()
    dns_seen = []

    def dns_responder():
        # answers A queries for updates.test (-> 10.0.2.2, QEMU's host) sent to DNS_IP
        done = 0
        while seg.run:
            fr = seg.since(done)
            done += len(fr)
            for f in fr:
                if len(f) < 42 or f[12:14] != b"\x08\x00" or f[23] != 17 or f[30:34] != socket.inet_aton(DNS_IP):
                    continue
                ihl = (f[14] & 15) * 4
                u = 14 + ihl
                if struct.unpack("!H", f[u + 2:u + 4])[0] != 53:
                    continue
                q = f[u + 8:]
                name, p = mt.read_name(q, 12)
                dns_seen.append(name)
                if name.lower().rstrip(".") != "updates.test":
                    continue
                ans = q[:2] + b"\x81\x80" + b"\x00\x01\x00\x01\x00\x00\x00\x00" + q[12:p + 4] \
                    + b"\xc0\x0c\x00\x01\x00\x01\x00\x00\x00\x3c\x00\x04" + socket.inet_aton("10.0.2.2")
                udp = mt.udp4(DNS_IP, socket.inet_ntoa(f[26:30]), 53, struct.unpack("!H", f[u:u + 2])[0], ans)
                seg.send(f[6:12] + f[0:6] + b"\x08\x00" + mt.ip4(DNS_IP, socket.inet_ntoa(f[26:30]), 17, udp, ttl=64))
            time.sleep(0.05)
    threading.Thread(target=dns_responder, daemon=True).start()

    sd = os.path.join(tmp, "sd.img")
    with open(sd, "wb") as f:
        f.truncate(64 * 1024 * 1024)
    seed = os.path.join(tmp, "seed.img")
    open(seed, "wb").write(os.urandom(4096))
    run(*py, f"{REPO}/test/kernel_slot_layout.py", sd, "seed", seed, "--slot", "a")
    q = subprocess.Popen([p4.QEMU_BIN, "-M", p4.MACHINE, "-nographic", "-kernel", elf,
                          "-drive", f"file={sd},if=sd,format=raw,cache=writethrough",
                          "-device", "usb-net,netdev=b0", "-netdev", "hubport,id=b0,hubid=0",
                          "-netdev", "user,id=u0,ipv4=on,ipv6=on", "-netdev", "hubport,id=b1,hubid=0,netdev=u0",
                          "-netdev", f"dgram,id=d0,local.type=inet,local.host=127.0.0.1,local.port={GUEST_PORT},"
                                     f"remote.type=inet,remote.host=127.0.0.1,remote.port={HOST_PORT}",
                          "-netdev", "hubport,id=b2,hubid=0,netdev=d0"],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    buf = p4._wait_for_boot_ready(q, p4.BOOT_READY_TIMEOUT_S)
    buf = p4._wait_for_recovery_complete(q, buf, p4.BOOT_READY_TIMEOUT_S)
    state = {"buf": buf}

    def pump(sec, until=None, since=0):
        end = time.time() + sec
        while time.time() < end:
            r, _, _ = select.select([q.stdout], [], [], 0.3)
            if r:
                ch = q.stdout.read1(4096)
                if not ch:
                    return False
                state["buf"] += ch
                if until and until in state["buf"][since:]:
                    return True
        return False

    def cmd(line, until, sec=30):
        mark = len(state["buf"])
        q.stdin.write((line + "\r").encode())
        q.stdin.flush()
        if not pump(sec, until, mark):
            print("TIMEOUT waiting for", until, "after", line)
        return state["buf"][mark:].decode(errors="replace")

    def pull(url, sec=240):
        out = cmd(f"update pull {url}", b"update pull: ", sec)
        # wait for the final word: installed / up to date / REFUSED / a connect failure
        mark = len(state["buf"]) - len(out.encode())
        end = time.time() + sec
        while time.time() < end:
            txt = state["buf"][mark:].decode(errors="replace")
            if re.search(r"installed and activated|up to date --|REFUSED --|TCP connect to", txt):
                break
            pump(1)
        pump(2)
        return state["buf"][mark:].decode(errors="replace")

    def status():
        out = cmd("update status", b"last installed manifest sequence", 15)
        mark = len(state["buf"])
        pump(3, b"\n", mark)
        pump(1)
        return out + state["buf"][mark:].decode(errors="replace")

    def slots():
        out = cmd("kernelslot status", b"slot B:", 15)
        pump(2)
        m = re.search(r"preferred_slot=([AB])", out)
        return (m.group(1) if m else "?"), out

    results = []

    def check(name, cond, detail=""):
        results.append((name, bool(cond), detail))
        print(("[PASS] " if cond else "[FAIL] ") + name, flush=True)
        if not cond and detail:
            print("    " + "\n    ".join(detail.strip().splitlines()[-14:]))

    try:
        pump(120, b"background device0 probe complete")
        for _ in range(10):
            if "BOUND" in cmd("ifconfig", b"BOUND", 15):
                break

        def more(sec):
            m0 = len(state["buf"]); pump(sec)
            return state["buf"][m0:].decode(errors="replace")
        import qemu_devkey_stub
        qemu_devkey_stub.provision_stub(cmd, more=more)        # secrets (the CA key) need a device key
        cmd(f"kernelsig setkey {ksig_pub}", b"trusted kernel-signing key set", 30)
        out = cmd(f"update ca {ca_pub}", b"ca", 30)
        pump(2)
        out = status()
        check("`update status`: nothing installed yet", "sequence none" in out, out)
        base = f"https://10.0.2.2:{PORT}"

        # 1. a good manifest over IPv4 -> slot B, activated
        img5 = image(200 * 1024 + 33)
        FILES["/k5.dku"] = dku(img5)
        publish("/m5.suit", 5, img5, f"{base}/k5.dku")
        out = pull(f"{base}/m5.suit")
        pref, st = slots()
        check("a signed manifest (sequence 5) over IPv4: image fetched, verified, slot B activated",
              "installed and activated" in out and "manifest OK" in out and pref == "B", out + st)
        out = status()
        check("`update status` remembers sequence 5", re.search(r"installed 1, .*sequence 5", out) is not None, out)

        # 2. the same manifest again: up to date, no image download
        HITS.clear()
        out = pull(f"{base}/m5.suit")
        check("the same manifest again: up to date, the image is not fetched",
              "up to date" in out and all(p != "/k5.dku" for _, p in HITS), out + str(HITS))

        def refused(name, url, why, expect_no_image=None):
            HITS.clear()
            before, _ = slots()
            out = pull(url)
            after, st = slots()
            ok = "REFUSED" in out and re.search(why, out) is not None and after == before
            if expect_no_image:
                ok = ok and all(p != expect_no_image for _, p in HITS)
            check(name, ok, out + st)

        img6 = image(64 * 1024 + 5)
        FILES["/k6.dku"] = dku(img6)
        publish("/rogue.suit", 6, img6, f"{base}/k6.dku", signer=rogue)
        refused("a manifest signed by another key", f"{base}/rogue.suit", r"not from the board's trusted", "/k6.dku")
        good6 = sm.envelope(key, 6, hashlib.sha256(img6).digest(), len(img6), f"{base}/k6.dku")
        i = good6.find(b"/k6.dku")
        FILES["/tampered.suit"] = good6[:i] + b"/k7.dku" + good6[i + 7:]           # the URL changed after signing
        refused("a manifest changed after signing (digest mismatch)", f"{base}/tampered.suit", r"does not match its digest")
        publish("/otherclass.suit", 6, img6, f"{base}/k6.dku", cls=uuid.uuid4())
        refused("a manifest for another device class", f"{base}/otherclass.suit", r"another kind of board", "/k6.dku")
        publish("/othervendor.suit", 6, img6, f"{base}/k6.dku", vendor=uuid.uuid4())
        refused("a manifest for another vendor", f"{base}/othervendor.suit", r"another vendor", "/k6.dku")
        publish("/wrongimg.suit", 6, image(64 * 1024 + 5), f"{base}/k6.dku")          # names a different image
        refused("the served image is not the one the manifest names", f"{base}/wrongimg.suit", r"not the one the signed manifest names")
        publish("/copy.suit", 6, img6, f"{base}/k6.dku", install_extra=[22, 15])
        refused("a manifest with a directive the board does not run (copy)", f"{base}/copy.suit", r"SUIT error -5", "/k6.dku")
        FILES["/k6bad.dku"] = dku(img6, signer=rogue)
        publish("/badimg.suit", 6, img6, f"{base}/k6bad.dku")
        refused("a correctly signed manifest, but the image signed by an untrusted key", f"{base}/badimg.suit", r"signature not valid")
        refused("an http:// URL", f"http://10.0.2.2:{PORT}/m5.suit", r"only https://")
        refused("a missing file (404)", f"{base}/nothing-here.suit", r"HTTP 404")
        refused("a server certificate from a CA the board does not trust", f"https://10.0.2.2:{ROGUE_PORT}/m5.suit", r"TLS")
        out = status()
        check("refusals counted; the installed sequence is still 5", re.search(r"refused [1-9]\d*, server unreachable 0; last installed manifest sequence 5", out) is not None, out)

        # 3. IPv6: sequence 7 -> slot A
        b6 = f"https://[fec0::2]:{PORT}"
        img7 = image(150 * 1024 + 1)
        FILES["/k7.dku"] = dku(img7)
        publish("/m7.suit", 7, img7, f"{b6}/k7.dku")
        out = pull(f"{b6}/m7.suit")
        pref, st = slots()
        v6hits = [p for port, p in HITS]
        check("a signed manifest (sequence 7) over IPv6: slot A activated", "installed and activated" in out and pref == "A", out + st)

        # 4. by host name (DNS)
        cmd(f"net dns {DNS_IP}", b"DNS servers set", 30)
        bn = f"https://updates.test:{PORT}"
        img8 = image(90 * 1024 + 9)
        FILES["/k8.dku"] = dku(img8)
        publish("/m8.suit", 8, img8, f"{bn}/k8.dku")
        out = pull(f"{bn}/m8.suit")
        pref, st = slots()
        check("a signed manifest (sequence 8) by host name: resolved with `net dns`, slot B activated",
              "updates.test is 10.0.2.2" in out and "installed and activated (sequence 8)" in out and pref == "B", out + st + str(dns_seen))
        refused("a name that does not resolve", f"https://nowhere.test:{PORT}/m8.suit", r"did not resolve")

        out = cmd("tasks", b"mutex 3", 20)
        check("no SD transfer without the DharaFS mutex (lock assertion)", "lock assert" not in out, out[-400:])
        check("no mutex unlocked by a non-owner", "lock misuse" not in out, out[-400:])
    finally:
        q.kill()
        seg.run = False
        if os.environ.get("UPULL_GUEST_LOG"):      # the board's console, e.g. for the tutorial's transcripts
            with open(os.environ["UPULL_GUEST_LOG"], "wb") as f:
                f.write(state["buf"])
        for s in servers:
            s.shutdown()
        shutil.rmtree(tmp, ignore_errors=True)

    ok = all(g for _, g, _ in results) and len(results) == 20
    print("PASS" if ok else f"FAIL ({sum(1 for _, g, _ in results if g)}/{len(results)})")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
