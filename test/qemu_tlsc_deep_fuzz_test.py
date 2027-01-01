#!/usr/bin/env python3
"""QEMU test: the TLS client against a server that holds a TRUSTED certificate (2026-12-23).

qemu_clientfuzz_test's hostile TLS server has no CA key, so the board stops
at the certificate signature check and nothing after it is ever exercised.
Here the fake server is a real TLS 1.3 server (X25519, ChaCha20-Poly1305,
Ed25519) whose certificate IS signed by the CA the board trusts (`mqtt ca`),
so a malicious-but-trusted broker -- or a stolen broker key -- is simulated:

  baseline   a correct handshake + MQTT CONNACK/PUBACK: the board must
             report the publish acknowledged (proves the server is right)
  cert       validly signed certificates with no / two Ed25519 keys
  verify     CertificateVerify with a wrong scheme, wrong length, truncated,
             a flipped signature bit, a signature by another key
  finished   a wrong-length or wrong Finished
  framing    handshake messages with lying 24-bit lengths, unknown types,
             random mutations, inner content type
             0 / alert, padding-only records, oversized records
  split      the flight split across records -- LEGAL TLS: must succeed
  app        after the handshake: garbage records (bad tag), a valid record
             carrying malformed MQTT, a record of 2^14 + 256 bytes

Every mutation is applied to the PLAINTEXT and then encrypted correctly, so
it passes the AEAD check and reaches the board's parsers. After each case
the console must answer; at the end there must be no fault. FUZZ_SEED /
FUZZ_N override the seed and the number of random framing cases.

Usage: python3 test/qemu_tlsc_deep_fuzz_test.py build/dhruva.elf
"""
import hashlib
import hmac
import os
import random
import socket
import struct
import sys
import tempfile
import shutil
import threading
import time

from cryptography.hazmat.primitives.asymmetric import ed25519, x25519
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from cryptography.hazmat.primitives import serialization

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "test"))
from qemu_shared_stress_test import Guest  # noqa: E402
from qemu_netfuzz_test import FAULTS, mutate  # noqa: E402
from qemu_clientfuzz_test import remlen  # noqa: E402

PORT = 18894


# ---- TLS 1.3 key schedule (RFC 8446 section 7) -------------------------------
def hkdf_extract(salt, ikm):
    return hmac.new(salt, ikm, hashlib.sha256).digest()


def hkdf_expand_label(secret, label, context, length):
    full = b"tls13 " + label
    info = struct.pack(">H", length) + bytes([len(full)]) + full + bytes([len(context)]) + context
    out, t, i = b"", b"", 1
    while len(out) < length:
        t = hmac.new(secret, t + info + bytes([i]), hashlib.sha256).digest()
        out += t
        i += 1
    return out[:length]


def derive_secret(secret, label, transcript):
    return hkdf_expand_label(secret, label, hashlib.sha256(transcript).digest(), 32)


class Keys:
    def __init__(self, secret):
        self.key = hkdf_expand_label(secret, b"key", b"", 32)
        self.iv = hkdf_expand_label(secret, b"iv", b"", 12)
        self.seq = 0

    def nonce(self):
        n = bytes(4) + struct.pack(">Q", self.seq)
        self.seq += 1
        return bytes(a ^ b for a, b in zip(self.iv, n))

    def seal(self, inner):
        hdr = b"\x17\x03\x03" + struct.pack(">H", len(inner) + 16)
        return hdr + ChaCha20Poly1305(self.key).encrypt(self.nonce(), inner, hdr)

    def open(self, hdr, body):
        return ChaCha20Poly1305(self.key).decrypt(self.nonce(), body, hdr)


def hs(t, body):
    return bytes([t]) + struct.pack(">I", len(body))[1:] + body


# ---- certificates (DER by hand, signed by our CA) ----------------------------
def der(tag, body):
    n = len(body)
    if n < 0x80:
        ln = bytes([n])
    elif n < 0x100:
        ln = b"\x81" + bytes([n])
    else:
        ln = b"\x82" + struct.pack(">H", n)
    return bytes([tag]) + ln + body


ED_ALG = bytes.fromhex("300506032b6570")


def spki(pub):
    return der(0x30, ED_ALG + der(0x03, b"\x00" + pub))


def name(cn):
    return der(0x30, der(0x31, der(0x30, der(0x06, bytes.fromhex("550403")) + der(0x0C, cn.encode()))))


def cert(ca_priv, keys):
    validity = der(0x30, der(0x17, b"250101000000Z") + der(0x17, b"350101000000Z"))
    tbs = der(0x30, der(0xA0, der(0x02, b"\x02")) + der(0x02, b"\x01\x23") + ED_ALG + name("test-ca") + validity
              + name("broker") + b"".join(spki(k) for k in keys))
    sig = ca_priv.sign(tbs)
    return der(0x30, tbs + ED_ALG + der(0x03, b"\x00" + sig))


def raw(pub_key):
    return pub_key.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)


# ---- one server connection ---------------------------------------------------
def recv_record(c):
    h = b""
    while len(h) < 5:
        x = c.recv(5 - len(h))
        if not x:
            return None, None
        h += x
    n = struct.unpack(">H", h[3:5])[0]
    body = b""
    while len(body) < n:
        x = c.recv(n - len(body))
        if not x:
            return None, None
        body += x
    return h, body


def serve(c, case, ca_priv, rnd, log):
    """case: dict of what to break. Returns quietly; the board's reaction is judged by the test."""
    c.settimeout(15)
    h, ch_body = recv_record(c)
    if h is None or h[0] != 0x16:
        log.append("no ClientHello")
        return
    ch = ch_body                                     # one record: the whole ClientHello
    p = 4 + 2 + 32
    sid = ch[p + 1:p + 1 + ch[p]]
    p += 1 + ch[p]
    p += 2 + struct.unpack(">H", ch[p:p + 2])[0]     # cipher suites
    p += 1 + ch[p]                                   # compression
    ext_end = p + 2 + struct.unpack(">H", ch[p:p + 2])[0]
    p += 2
    client_x = None
    while p + 4 <= ext_end:
        et, el = struct.unpack(">HH", ch[p:p + 4])
        if et == 51:
            q, qe = p + 6, p + 4 + el
            while q + 4 <= qe:
                g, kl = struct.unpack(">HH", ch[q:q + 4])
                if g == 0x001D:
                    client_x = ch[q + 4:q + 4 + kl]
                q += 4 + kl
        p += 4 + el
    if client_x is None:
        log.append("no x25519 share")
        return
    sk = x25519.X25519PrivateKey.generate()
    shared = sk.exchange(x25519.X25519PublicKey.from_public_bytes(client_x))
    exts = struct.pack(">HHH", 43, 2, 0x0304) + struct.pack(">HHHH", 51, 36, 0x001D, 32) + raw(sk.public_key())
    sh = hs(2, b"\x03\x03" + os.urandom(32) + bytes([len(sid)]) + sid + b"\x13\x03\x00" + struct.pack(">H", len(exts)) + exts)
    c.sendall(b"\x16\x03\x03" + struct.pack(">H", len(sh)) + sh + b"\x14\x03\x03\x00\x01\x01")
    tr = ch + sh
    early = hkdf_extract(b"\x00" * 32, b"\x00" * 32)
    hsec = hkdf_extract(derive_secret(early, b"derived", b""), shared)
    s_hs = derive_secret(hsec, b"s hs traffic", tr)
    c_hs = derive_secret(hsec, b"c hs traffic", tr)
    sk_hs = Keys(s_hs)
    ck_hs = Keys(c_hs)

    srv = ed25519.Ed25519PrivateKey.generate()
    keys = [raw(srv.public_key())]
    if case.get("cert") == "nokey":
        keys = []
    if case.get("cert") == "twokeys":
        keys = [raw(srv.public_key()), raw(ed25519.Ed25519PrivateKey.generate().public_key())]
    der_cert = cert(ca_priv, keys)
    ee = hs(8, b"\x00\x00")
    cm = hs(11, b"\x00" + struct.pack(">I", len(der_cert) + 5)[1:] + struct.pack(">I", len(der_cert))[1:] + der_cert + b"\x00\x00")
    tr2 = tr + ee + cm
    signer = srv if case.get("verify") != "otherkey" else ed25519.Ed25519PrivateKey.generate()
    sig = signer.sign(b"\x20" * 64 + b"TLS 1.3, server CertificateVerify\x00" + hashlib.sha256(tr2).digest())
    v = case.get("verify")
    if v == "flip":
        sig = bytes([sig[0] ^ 1]) + sig[1:]
    scheme = 0x0807 if v != "scheme" else 0x0403
    siglen = len(sig) if v != "len" else rnd.choice([0, 63, 65, 0xFFFF])
    cv = hs(15, struct.pack(">HH", scheme, siglen) + sig)
    if v == "trunc":
        cv = cv[:rnd.randrange(1, len(cv))]
    tr3 = tr2 + cv
    fk = hkdf_expand_label(s_hs, b"finished", b"", 32)
    vd = hmac.new(fk, hashlib.sha256(tr3).digest(), hashlib.sha256).digest()
    f = case.get("finished")
    if f == "wrong":
        vd = bytes([vd[0] ^ 0x80]) + vd[1:]
    fin = hs(20, vd if f != "len" else vd[:rnd.choice([0, 12, 31])])
    flight = ee + cm + cv + fin
    fr = case.get("framing")
    if fr == "random":
        records = [mutate(flight, rnd, rnd.randrange(1, 10))]
    elif fr == "split":
        cut = sorted(rnd.sample(range(1, len(flight)), 3))
        records = [flight[:cut[0]], flight[cut[0]:cut[1]], flight[cut[1]:cut[2]], flight[cut[2]:]]
    elif fr == "lie":
        lied = bytearray(flight)
        lied[1:4] = struct.pack(">I", rnd.choice([0xFFFFFF, 0x4000, 0, 3]))[1:]
        records = [bytes(lied)]
    elif fr == "unknown":
        records = [hs(rnd.choice([0, 3, 99, 254]), os.urandom(rnd.randrange(0, 40))) + flight]
    else:
        records = [ee, cm, cv, fin]
    inner_type = 22
    for r in records:
        if fr == "innertype":
            inner_type = rnd.choice([0, 21, 23, 99])
        if fr == "padonly":
            c.sendall(sk_hs.seal(b"\x00" * rnd.randrange(1, 64)))
        if fr == "oversize":
            c.sendall(sk_hs.seal(r + bytes([inner_type]) + b"\x00" * (16384 + 300)))
            continue
        c.sendall(sk_hs.seal(r + bytes([inner_type])))
    # a handshake split across records is LEGAL TLS (RFC 8446 5.1): that case
    # continues to the full exchange and must succeed
    if any(case.get(k) for k in ("cert", "verify", "finished")) or (case.get("framing") not in (None, "split")):
        time.sleep(1.5)
        return
    # client Finished
    while True:
        h, body = recv_record(c)
        if h is None:
            log.append("client closed before Finished")
            return
        if h[0] == 0x17:
            break
    try:
        ck_hs.open(h, body)
    except Exception:  # noqa: BLE001
        log.append("client Finished did not decrypt")
        return
    tr4 = tr3 + fin
    master = hkdf_extract(derive_secret(hsec, b"derived", b""), b"\x00" * 32)
    sk_ap = Keys(derive_secret(master, b"s ap traffic", tr4))
    ck_ap = Keys(derive_secret(master, b"c ap traffic", tr4))
    app = case.get("app")
    # CONNECT
    h, body = recv_record(c)
    if h is None:
        log.append("no CONNECT")
        return
    try:
        ck_ap.open(h, body)
    except Exception:  # noqa: BLE001
        log.append("CONNECT did not decrypt")
        return
    if app == "badtag":
        rec = sk_ap.seal(b"\x20\x02\x00\x00\x17")
        c.sendall(rec[:-1] + bytes([rec[-1] ^ 1]))
        time.sleep(1.5)
        return
    if app == "mqtt":
        c.sendall(sk_ap.seal(mutate(b"\x20\x02\x00\x00", rnd) + bytes([0x30 | 2]) + remlen(3) + b"\xff\xff\x00" + b"\x17"))
        time.sleep(1.5)
        return
    if app == "oversize":
        c.sendall(sk_ap.seal(b"\x00" * (16384 + 256) + b"\x17"))
        time.sleep(1.5)
        return
    c.sendall(sk_ap.seal(b"\x20\x02\x00\x00\x17"))               # CONNACK
    h, body = recv_record(c)                                     # PUBLISH (QoS 1)
    if h is None:
        log.append("no PUBLISH")
        return
    inner = ck_ap.open(h, body)
    pkt = inner[:-1]
    tl = struct.unpack(">H", pkt[2:4])[0]
    pid = pkt[4 + tl:6 + tl]
    c.sendall(sk_ap.seal(b"\x40\x02" + pid + b"\x17"))          # PUBACK
    time.sleep(1.0)
    log.append("baseline: full handshake, CONNACK, PUBACK")


CASES = ([{"name": "baseline"}]
         + [{"name": f"cert {k}", "cert": k} for k in ("nokey", "twokeys")]
         + [{"name": f"verify {k}", "verify": k} for k in ("scheme", "len", "trunc", "flip", "otherkey")]
         + [{"name": f"finished {k}", "finished": k} for k in ("wrong", "len")]
         + [{"name": f"framing {k}", "framing": k} for k in ("split", "lie", "unknown", "innertype", "padonly", "oversize")]
         + [{"name": f"app {k}", "app": k} for k in ("badtag", "mqtt", "oversize")]
         + [{"name": "baseline again"}])


def main():
    elf = sys.argv[1]
    seed = int(os.environ.get("FUZZ_SEED", str(int(time.time()) & 0xFFFFFF)))
    n_rand = int(os.environ.get("FUZZ_N", "8"))    # ~30 s per refused case (handshake timeout); FUZZ_N=40 for a deep run
    rnd = random.Random(seed)
    cases = CASES[:-1] + [{"name": f"framing random {i}", "framing": "random"} for i in range(n_rand)] + CASES[-1:]
    print(f"seed {seed}: {len(cases)} cases", flush=True)
    ok = True

    def check(cond, label, detail=""):
        nonlocal ok
        print(("[PASS] " if cond else "[FAIL] ") + label, flush=True)
        if not cond and detail:
            print("   ", "\n    ".join(str(detail).strip().splitlines()[-12:]))
        ok &= bool(cond)

    ca = ed25519.Ed25519PrivateKey.generate()
    ls = socket.socket()
    ls.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    ls.bind(("127.0.0.1", PORT))
    ls.listen(2)
    logs = []

    # 2027-01-01: the server serves the case the board is on now, not the
    # next one in the list. Pairing by order broke when one connection
    # never arrived (a lost SYN under a -j 3 suite, seed 3664080): every
    # later attempt got the previous case's server, and the legal
    # "framing split" server answered the "framing lie" attempt, which
    # then read as a hostile case accepted.
    state = {"cur": cases[0]}

    def server():
        while True:
            try:
                c, _ = ls.accept()
            except OSError:
                return
            case = state["cur"]
            log = []
            try:
                serve(c, case, ca, rnd, log)
            except Exception as e:  # noqa: BLE001
                log.append(f"server: {e!r}")
            finally:
                c.close()
            logs.append((case["name"], log))
    threading.Thread(target=server, daemon=True).start()

    tmp = tempfile.mkdtemp(prefix="tlsdeep_")
    sd = os.path.join(tmp, "sd.img")
    with open(sd, "wb") as f:
        f.truncate(64 * 1024 * 1024)
    import subprocess
    import phase4_milestone as p4
    q = subprocess.Popen([p4.QEMU_BIN, "-M", p4.MACHINE, "-nographic", "-kernel", elf,
                          "-drive", f"file={sd},if=sd,format=raw,cache=writethrough",
                          "-device", "usb-net,netdev=n0", "-netdev", "user,id=n0"],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    g = Guest.__new__(Guest)
    g.q, g.buf, g.lock = q, b"", threading.Lock()
    threading.Thread(target=g._read, daemon=True).start()
    try:
        check(g.wait(0, "recovery scan complete", 180), "guest up")
        for _ in range(30):
            if "BOUND" in g.cmd("ifconfig", "BOUND", 10):
                break
            time.sleep(2)
        out = g.cmd("mqtt ca " + raw(ca.public_key()).hex(), "mqtt ca:", 20)
        check("trusted CA key set" in out, "the board trusts the test CA", out)
        outs = {}
        retried = []

        def attempt():
            m = g.mark()
            g.q.stdin.write(f"mqtt pub 10.0.2.2:{PORT} tls q1 fuzz/deep x\r".encode())
            g.q.stdin.flush()
            end = time.time() + 40
            last_len, last_change = g.mark(), time.time()
            while time.time() < end:
                n = g.mark()
                if n != last_len:
                    last_len, last_change = n, time.time()
                elif "mqtt:" in g.since(m) and time.time() - last_change > 3:
                    break
                time.sleep(0.2)
            return m, g.since(m)

        console_dead = False
        for case in cases:
            state["cur"] = case
            m, out = attempt()
            # a connection that never reached the server tested nothing: one
            # more try of the same case (counted and printed, not hidden)
            if "TCP connect" in out and "failed" in out:
                retried.append(case["name"])
                m, out = attempt()
            outs[case["name"]] = out
            if "alive" not in g.cmd("echo alive", "alive", 15):
                check(False, f"console answers after case '{case['name']}'", g.since(m)[-1200:])
                console_dead = True
                break
        if retried:
            print(f"    TCP connect retried once for: {retried}")
        check("acknowledged by the broker (QoS 1)" in outs.get("baseline", ""), "baseline: handshake with the trusted-CA server and an acknowledged publish (the fake server is correct)", outs.get("baseline", "")[-800:])
        check("acknowledged by the broker (QoS 1)" in outs.get("baseline again", ""), "baseline after every hostile case: still works", outs.get("baseline again", "")[-800:])
        for name, out in outs.items():
            if name.startswith("baseline") or name == "framing split":
                continue
            if "acknowledged" in out:
                check(False, f"'{name}' was accepted as a good connection", out[-600:])
        check(all("acknowledged" not in o for n, o in outs.items() if not n.startswith("baseline") and n != "framing split"), f"none of the {len(outs) - 3} hostile cases was accepted")
        check("acknowledged by the broker (QoS 1)" in outs.get("framing split", ""), "a handshake flight split across records (legal TLS) completes and publishes", outs.get("framing split", "")[-600:])
        check("no single Ed25519 key" in outs.get("cert nokey", "") and "no single Ed25519 key" in outs.get("cert twokeys", ""),
              "a validly signed certificate with no / two keys is refused", outs.get("cert nokey", "")[-400:])
        # each targeted case must fail AT ITS OWN STAGE -- a case refused earlier
        # would mean the stage it targets was never exercised
        stage = {"verify scheme": "is not ed25519", "verify flip": "signature INVALID", "verify otherkey": "signature INVALID",
                 "finished wrong": "server Finished does not verify", "finished len": "server Finished does not verify"}
        for name, want in stage.items():
            check(want in outs.get(name, ""), f"'{name}' refused at its own stage ({want})", outs.get(name, "")[-500:])
        for name, out in outs.items():
            last = [l for l in out.splitlines() if l.startswith("mqtt:") or l.startswith("tls")]
            print(f"    {name}: {last[-1][:120] if last else '(no mqtt: line)'}")
        f = [x for x in FAULTS if x in g.since(0)]
        check(not f, f"no fault in the guest log ({', '.join(f) if f else 'none'})", g.since(0)[-1500:] if f else "")
    finally:
        q.kill()
        q.wait()
        ls.close()
        shutil.rmtree(tmp, ignore_errors=True)
    for n, log in logs:
        if log:
            print(f"    server [{n}]: {'; '.join(log)}")
    print("tlsc deep fuzz:", "PASS" if ok else "FAIL", f"(seed {seed})")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
